"""v4.9.0 Phase 1 统一采集适配器契约、连接档案与数据映射模板回归测试。"""
from __future__ import annotations

import json
import time

import pytest

from connectors.base import ConnectorBase
from connectors.contract import (
    CONTRACT_VERSION,
    AdapterCapabilities,
    ResourceLimits,
    validate_port,
    validate_timeout,
    validate_url,
)
from connectors.mapping import (
    ChannelMappingTemplate,
    ChannelRule,
    load_mapping_templates,
    save_mapping_templates,
)
from connectors.profiles import (
    ConnectionProfile,
    export_profiles_template,
    load_profiles,
    save_profiles,
    store_profile_secret,
)
from connectors.registry import specs_from_settings
from core.devices.driver import Sample


def test_sample_extension_backward_compatible_and_validates_quality():
    now = time.time()
    legacy = Sample("dev1", "CH0", 10.5, now)
    assert legacy.unit == ""
    assert legacy.quality == "good"
    assert legacy.seq is None
    assert legacy.source_ts is None

    rich = Sample("dev1", "CH0", 10.5, now, unit="mm", quality="uncertain", seq=7, source_ts=now - 1.0)
    assert rich.unit == "mm"
    assert rich.seq == 7
    assert rich.source_ts == pytest.approx(now - 1.0)

    with pytest.raises(ValueError, match="质量标记"):
        Sample("dev1", "CH0", 1.0, now, quality="invalid_flag")


def test_contract_helpers_and_resource_limits():
    assert validate_port(502) is None
    assert validate_port(0) is not None
    assert validate_port(70000) is not None
    assert validate_timeout(3.0) is None
    assert validate_timeout(-1) is not None
    assert validate_url("https://gateway.local:8443/v1", allowed_schemes=("http", "https")) == []
    errs = validate_url("ftp://user:pass@host/file", allowed_schemes=("http", "https"))
    assert len(errs) >= 2

    lim = ResourceLimits.from_dict({"max_samples_per_poll": 500, "offline_buffer_max_records": 1000})
    assert lim.max_samples_per_poll == 500
    assert lim.offline_buffer_max_records == 1000
    with pytest.raises(ValueError):
        ResourceLimits(max_samples_per_poll=0)


def test_profile_secret_ref_and_sanitized_export(tmp_path, monkeypatch):
    import config.settings as settings
    import core.secret_store as secret_store

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {})
    monkeypatch.setattr(secret_store, "encrypt_secret", lambda v: f"ENC({v})")
    monkeypatch.setattr(secret_store, "decrypt_secret", lambda v: v.removeprefix("ENC(").removesuffix(")"))

    prof = ConnectionProfile(
        profile_id="p-line1",
        plugin="mqtt_sub",
        name="line1-mqtt",
        config={"broker": "192.168.1.10", "topic": "plant/l1", "password": "old-plain"},
        mapping_id="map-l1",
    )
    ref = store_profile_secret(prof, "password", "super-secret-pwd")
    assert ref is not None
    assert "password" not in prof.config
    assert prof.secret_refs["password"] == ref
    save_profiles([prof])

    # 读取回来的档案仍不包含明文密码
    loaded = load_profiles()
    assert len(loaded) == 1
    assert loaded[0].profile_id == "p-line1"
    assert loaded[0].mapping_id == "map-l1"

    class _Dummy(ConnectorBase):
        CAPABILITIES = AdapterCapabilities(supports_auth=True, supports_tls=True)

        def open(self) -> None:
            pass

        def poll(self) -> list[Sample]:
            return []

    conn = _Dummy("line1-mqtt", loaded[0].to_runtime_spec()["config"])
    assert conn.resolve_secret("password") == "super-secret-pwd"
    assert conn.diagnostics()["contract_version"] == CONTRACT_VERSION

    # 脱敏模板导出不得含任何密文或明文
    tpl_path = export_profiles_template(loaded, tmp_path / "template.json")
    raw_text = tpl_path.read_text(encoding="utf-8")
    assert "super-secret-pwd" not in raw_text
    assert "ENC(" not in raw_text
    doc = json.loads(raw_text)
    assert doc["profiles"][0]["secret_refs"]["password"] == ref


def test_legacy_connectors_config_still_supported(tmp_path, monkeypatch):
    import config.settings as settings

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {
        "connectors": [
            "serial_gage",
            {"plugin": "modbus_tcp", "name": "plc-a", "config": {"host": "127.0.0.1"}},
        ]
    })
    profiles = load_profiles()
    assert [p.plugin for p in profiles] == ["serial_gage", "modbus_tcp"]
    specs = specs_from_settings([p.to_runtime_spec() for p in profiles])
    assert len(specs) == 2
    assert specs[1]["name"] == "plc-a"


def test_channel_mapping_template_scaling_units_and_bounds(tmp_path, monkeypatch):
    import config.settings as settings

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {})

    tpl = ChannelMappingTemplate(
        mapping_id="m1",
        name="孔径产线映射",
        default_lot_id="LOT-2026-01",
        default_shift="白班",
        rules=[
            ChannelRule(
                device="plc-1",
                channel="CH0",
                characteristic_id="qc-diam",
                scale=0.01,
                offset=10.0,
                source_unit="0.01mm",
                target_unit="mm",
                min_valid=9.0,
                max_valid=11.0,
            ),
        ],
    )
    save_mapping_templates([tpl])
    loaded = load_mapping_templates()["m1"]

    now = time.time()
    s_ok, meta_ok = loaded.apply_sample(Sample("plc-1", "CH0", 25.0, now))
    assert s_ok.value == pytest.approx(10.25)
    assert s_ok.unit == "mm"
    assert s_ok.quality == "good"
    assert meta_ok["characteristic_id"] == "qc-diam"
    assert meta_ok["lot_id"] == "LOT-2026-01"
    assert meta_ok["shift"] == "白班"
    assert meta_ok["suspect_reason"] == ""

    s_oob, meta_oob = loaded.apply_sample(Sample("plc-1", "CH0", 500.0, now))
    assert s_oob.value == pytest.approx(15.0)
    assert s_oob.quality == "uncertain"
    assert "量程上限" in meta_oob["suspect_reason"]
