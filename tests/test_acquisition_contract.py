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
    assert validate_port(True) is not None
    assert validate_port(502.5) is not None
    assert validate_timeout(3.0) is None
    assert validate_timeout(-1) is not None
    assert validate_timeout(True) is not None
    assert validate_timeout(float("nan")) is not None
    assert validate_url("https://gateway.local:8443/v1", allowed_schemes=("http", "https")) == []
    errs = validate_url("ftp://user:pass@host/file", allowed_schemes=("http", "https"))
    assert len(errs) >= 2
    assert any("端口" in e for e in validate_url("http://host:99999", allowed_schemes=("http",)))

    lim = ResourceLimits.from_dict({"max_samples_per_poll": 500, "offline_buffer_max_records": 1000})
    assert lim.max_samples_per_poll == 500
    assert lim.offline_buffer_max_records == 1000
    with pytest.raises(ValueError):
        ResourceLimits(max_samples_per_poll=0)
    with pytest.raises(ValueError):
        ResourceLimits(max_samples_per_poll=True)
    with pytest.raises(ValueError):
        ResourceLimits.from_dict({"poll_interval_s": float("nan")})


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


def test_channel_rule_strict_wildcard_tiebreak_and_quality_preservation():
    empty_ch = ChannelRule(device="*", channel="")
    assert not empty_ch.matches("d1", "CH0")
    assert ChannelRule(device="*", channel="*").matches("d1", "CH0")

    with pytest.raises(ValueError):
        ChannelRule(device="*", channel="CH0", min_valid=10.0, max_valid=5.0)
    with pytest.raises(ValueError):
        ChannelRule.from_dict({"device": "*", "channel": "CH0", "scale": True})

    tpl = ChannelMappingTemplate(
        mapping_id="tie",
        rules=[
            ChannelRule(device="*", channel="CH0", characteristic_id="wc-dev", min_valid=0.0, max_valid=10.0),
            ChannelRule(device="d1", channel="*", characteristic_id="exact-dev", min_valid=0.0, max_valid=10.0),
        ],
    )
    assert tpl.match_rule("d1", "CH0").characteristic_id == "exact-dev"
    tpl.rules.append(ChannelRule(device="d1", channel="CH0", characteristic_id="exact-both", min_valid=0.0, max_valid=10.0))
    assert tpl.match_rule("d1", "CH0").characteristic_id == "exact-both"

    now = time.time()
    s_bad, meta_bad = tpl.apply_sample(Sample("d1", "CH0", 99.0, now, quality="bad"))
    assert s_bad.quality == "bad"
    assert "量程上限" in meta_bad["suspect_reason"]
    s_stale, _ = tpl.apply_sample(Sample("d1", "CH0", -1.0, now, quality="stale"))
    assert s_stale.quality == "stale"


def test_profiles_single_source_name_consistency_and_corrupt_isolation(tmp_path, monkeypatch):
    import config.settings as settings

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {"connectors": ["serial_gage"]})

    # 显式保存空档案列表不得复活旧 connectors
    save_profiles([])
    assert load_profiles() == []

    # 旧版仅配置 config.name 时，profile.name 与 runtime spec 保持一致
    monkeypatch.setattr(settings, "_user_overrides", {
        "connectors": [{"type": "cmm_dmis", "config": {"name": "cmm1"}}],
    })
    legacy_loaded = load_profiles()
    assert len(legacy_loaded) == 1
    assert legacy_loaded[0].name == "cmm1"
    assert legacy_loaded[0].to_runtime_spec()["config"]["name"] == "cmm1"

    # 单条损坏档案与损坏映射不影响其余合法条目加载
    monkeypatch.setattr(settings, "_user_overrides", {
        "connector_profiles": [
            {"plugin": "http_ingest", "name": "bad", "resource_limits": {"max_samples_per_poll": -5}},
            {"plugin": "http_ingest", "name": "good", "config": {"mode": "poll", "url": "http://127.0.0.1:8080/m"}},
        ],
        "connector_mappings": [
            {"mapping_id": "bad-map", "rules": [{"channel": "CH0", "scale": "not-a-num"}]},
            {"mapping_id": "ok-map", "rules": [{"channel": "CH0", "scale": 1.0}]},
        ],
    })
    assert [p.name for p in load_profiles()] == ["good"]
    assert list(load_mapping_templates().keys()) == ["ok-map"]


def test_streaming_runtime_assembly_zero_config_rollback_and_no_cycle(tmp_path, monkeypatch):
    import ast
    from pathlib import Path

    import config.settings as settings
    from connectors.runtime import build_streaming_runtime
    from core.streaming.bus import StreamBus
    from core.streaming.collector import IngestRunner

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {
        "connector_profiles": [
            {"plugin": "http_ingest", "name": "disabled-1", "enabled": False, "config": {"mode": "poll", "url": "http://127.0.0.1:9999/m"}},
        ],
        "connectors": ["serial_gage"],
    })
    assert build_streaming_runtime(StreamBus(), start=False) is None

    db_path = tmp_path / "rt.db"
    monkeypatch.setattr(settings, "_user_overrides", {
        "connector_profiles": [
            {"plugin": "http_ingest", "name": "edge-0", "enabled": True, "config": {"mode": "poll", "url": "http://127.0.0.1:9999/m"}},
        ],
        "ts_db_path": str(db_path),
        "connector_ooo_window_s": 0,
        "connector_clock_skew_warn_s": 0,
    })
    handle = build_streaming_runtime(StreamBus(), start=False)
    assert handle is not None
    try:
        assert handle.runner.quality_guard.out_of_order_window_s == 0.0
        assert handle.runner.quality_guard.clock_skew_warn_s == 0.0
    finally:
        handle.stop()

    # 装配异常回滚：已打开的 TimeseriesStore 与 OfflineBuffer 必须被关闭
    created_stores = []
    created_bufs = []
    from core.storage.timeseries import TimeseriesStore
    from core.streaming.offline_buffer import OfflineBuffer

    orig_ts_init = TimeseriesStore.__init__
    orig_ob_init = OfflineBuffer.__init__

    def _track_ts(self, *a, **kw):
        orig_ts_init(self, *a, **kw)
        created_stores.append(self)

    def _track_ob(self, *a, **kw):
        orig_ob_init(self, *a, **kw)
        created_bufs.append(self)

    monkeypatch.setattr(TimeseriesStore, "__init__", _track_ts)
    monkeypatch.setattr(OfflineBuffer, "__init__", _track_ob)

    def _boom_start(self):
        raise RuntimeError("start failed")

    monkeypatch.setattr(IngestRunner, "start", _boom_start)
    with pytest.raises(RuntimeError, match="start failed"):
        build_streaming_runtime(StreamBus(), start=True)
    assert created_stores and created_stores[-1]._closed is True
    assert created_bufs and created_bufs[-1]._closed is True

    # AST 分层守卫：config 与 core/streaming 不得再反向导入 connectors
    root = Path(__file__).resolve().parent.parent
    for rel in ("config/settings.py", "core/streaming/collector.py", "core/streaming/alerts.py"):
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("connectors"), f"{rel} 不应导入 {node.module}"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("connectors"), f"{rel} 不应导入 {alias.name}"
