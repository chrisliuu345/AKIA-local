"""v4.9.0 Phase 0 安全基线门禁测试 — 覆盖看板来源/鉴权/注入、嵌套密钥、NaN 护栏与缓冲上限。"""
from __future__ import annotations

import json
import math
import os
import socket
import time
import urllib.error
import urllib.request

import pytest

from connectors.base import ConnectorBase
from connectors.health import HealthRegistry
from connectors.plugins.cmm_dmis import Connector as CmmConnector
from connectors.plugins.modbus_tcp import Connector as ModbusTcpConnector
from connectors.plugins.mqtt_sub import Connector as MqttConnector
from connectors.plugins.opcua import Connector as OpcUaConnector
from connectors.plugins.serial_gage import Connector as SerialGageConnector
from connectors.sanitize import (
    is_nested_secret_key,
    sanitize_error_text,
    strip_secrets_from_config,
    url_has_embedded_credentials,
)
from core.devices.device import Esp32InputDevice
from core.devices.driver import DeviceDriver, Sample
from core.storage.timeseries import TimeseriesStore
from core.streaming.alerts import AlertEvent, make_webhook_handler
from core.streaming.bus import StreamBus
from core.streaming.collector import IngestRunner
from core.streaming.downtime import DowntimeTracker


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_sanitize_error_and_url_credentials():
    assert url_has_embedded_credentials("opc.tcp://admin:secret123@192.168.1.5:4840")
    assert not url_has_embedded_credentials("opc.tcp://192.168.1.5:4840")
    cleaned = sanitize_error_text(
        "failed connecting opc.tcp://alice:topsecret@10.0.0.1:4840 Authorization: Bearer abc.def.ghi token=xyz123"
    )
    assert "topsecret" not in cleaned
    assert "abc.def.ghi" not in cleaned
    assert "xyz123" not in cleaned
    assert is_nested_secret_key("password")
    assert is_nested_secret_key("hmac_secret")
    assert not is_nested_secret_key("password_enc")
    assert not is_nested_secret_key("secret_ref")
    stripped = strip_secrets_from_config(
        {"host": "10.0.0.1", "password": "p1", "token_enc": "enc", "secret_ref": "ref1"}
    )
    assert stripped == {"host": "10.0.0.1", "secret_ref": "ref1"}


def test_nested_connector_secrets_encrypted_and_url_creds_rejected(tmp_path, monkeypatch):
    import config.settings as settings
    import core.secret_store as secret_store

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {})
    monkeypatch.setattr(secret_store, "encrypt_secret", lambda v: f"ENC({v})")
    monkeypatch.setattr(secret_store, "decrypt_secret", lambda v: v.removeprefix("ENC(").removesuffix(")"))

    settings.save_config({
        "connectors": [
            {
                "plugin": "mqtt_sub",
                "name": "mqtt-1",
                "config": {"broker": "127.0.0.1", "topic": "plant/a", "password": "plain-password"},
            }
        ]
    })
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    saved_cfg = raw["connectors"][0]["config"]
    assert "password" not in saved_cfg
    assert saved_cfg["password_enc"] == "ENC(plain-password)"

    with pytest.raises(RuntimeError, match="明文凭据"):
        settings.save_config({
            "connectors": [
                {
                    "plugin": "opcua",
                    "name": "plc-1",
                    "config": {"endpoint": "opc.tcp://user:pass@127.0.0.1:4840"},
                }
            ]
        })


def test_nonfinite_sample_rejected_and_does_not_kill_ingest_runner(tmp_path):
    class _BadAndGoodDriver(DeviceDriver):
        name = "flaky"

        def __init__(self):
            self.calls = 0

        def open(self) -> None:
            pass

        def close(self) -> None:
            pass

        def poll(self) -> list[Sample]:
            self.calls += 1
            now = time.time()
            return [
                Sample("flaky", "CH0", float("nan"), now),
                Sample("flaky", "CH0", float("inf"), now),
                Sample("flaky", "CH0", 12.5, now),
            ]

    class _DummyConn(ConnectorBase):
        def open(self) -> None:
            pass

        def poll(self) -> list[Sample]:
            return []

    conn = _DummyConn("d1")
    with pytest.raises(ValueError):
        conn._sample("CH0", float("nan"))

    store = TimeseriesStore(tmp_path / "ts.db")
    bus = StreamBus()
    health = HealthRegistry()
    drv = _BadAndGoodDriver()
    runner = IngestRunner(bus, store, [drv], poll_interval=0.02, health=health)
    runner.start()
    try:
        deadline = time.time() + 2.0
        while time.time() < deadline and store.count("flaky") == 0:
            time.sleep(0.02)
        assert runner.is_running()
        assert store.count("flaky") >= 1
        assert all(math.isfinite(s.value) for s in store.query("flaky"))
    finally:
        runner.stop()
        store.close()


def test_stream_bus_recent_zero_returns_empty():
    bus = StreamBus()
    bus.publish("d1", [Sample("d1", "CH0", 1.0, time.time())])
    assert bus.recent("d1", 0) == []
    assert bus.recent("d1", -5) == []
    assert len(bus.recent("d1", 1)) == 1


def test_mqtt_bounds_and_root_wildcard_rejection():
    errs = MqttConnector.validate_config({"name": "m1", "broker": "127.0.0.1", "topic": "#"})
    assert any("根通配符" in e for e in errs)

    c2 = MqttConnector({"name": "m2", "broker": "127.0.0.1", "topic": "a/b", "max_channels": 3})

    class _Msg:
        def __init__(self, payload: bytes):
            self.payload = payload

    # 超大载荷丢弃
    c2._on_message(None, None, _Msg(b"{" + b"a" * 70_000 + b"}"))
    assert c2._latest == {}
    # 通道数上限截断
    big_dict = {f"k{i}": float(i) for i in range(20)}
    c2._on_message(None, None, _Msg(json.dumps(big_dict).encode("utf-8")))
    assert len(c2._latest) == 3


def test_serial_gage_and_cmm_dmis_buffer_and_path_guards(tmp_path):
    # Serial gage 超长无换行缓冲不会无限增长
    class _FakeSerial:
        is_open = True

        def __init__(self, chunks):
            self._chunks = list(chunks)

        def read(self, _n):
            return self._chunks.pop(0) if self._chunks else b""

    sg = SerialGageConnector({"name": "g1", "tty": "/dev/null"})
    sg._serial = _FakeSerial([b"A" * 70_000, b"12.34\n"])
    assert sg.poll() == []
    assert len(sg._buf) == 0
    samples = sg.poll()
    assert len(samples) == 1 and samples[0].value == pytest.approx(12.34)

    # CMM DMIS 拒绝目录等非常规文件，且畸形数字不中断整批解析
    cmm_dir = CmmConnector({"name": "c1", "source": "file", "path": str(tmp_path)})
    with pytest.raises(ValueError, match="常规文件"):
        cmm_dir.open()

    dmis = tmp_path / "sample.dmis"
    dmis.write_text("MEAS/POL,1, X,1.2.3,Y,4.56,Z,---\nMEAS/POL,2, X,10.0,Y,20.5,Z,-0.5\n", encoding="utf-8")
    cmm = CmmConnector({"name": "c2", "source": "file", "path": str(dmis)})
    cmm.open()
    try:
        out = cmm.poll()
        by_ch = {s.channel: s.value for s in out}
        assert by_ch["X"] == pytest.approx(10.0)
        assert by_ch["Y"] == pytest.approx(20.5)
        assert by_ch["Z"] == pytest.approx(-0.5)
    finally:
        cmm.close()


def test_opcua_and_modbus_config_validation():
    errs_scheme = OpcUaConnector.validate_config({"endpoint": "http://127.0.0.1:4840", "node_ids": {"CH0": "ns=2;i=1"}})
    assert any("opc.tcp" in e for e in errs_scheme)

    errs_cred = OpcUaConnector.validate_config({"endpoint": "opc.tcp://user:pass@127.0.0.1:4840", "node_ids": {"CH0": "ns=2;i=1"}})
    assert any("凭据" in e or "密码" in e for e in errs_cred)

    errs_mb = ModbusTcpConnector.validate_config({"host": "127.0.0.1", "port": 70000, "registers": {"CH0": 0}})
    assert any("port" in e and "1..65535" in e for e in errs_mb)
    errs_mb_bool = ModbusTcpConnector.validate_config({"host": "127.0.0.1", "port": True, "slave": False, "registers": {"CH0": 0}})
    assert len(errs_mb_bool) >= 2


def test_webhook_rejects_non_http_schemes():
    with pytest.raises(ValueError, match="http/https"):
        make_webhook_handler("file:///etc/passwd")
    handler = make_webhook_handler("https://example.com/hook")
    assert callable(handler)
    _ = AlertEvent(device="d", channel="c", kind="oos", desc="x", value=1.0, ts=time.time())


def test_esp32_input_device_sanitizes_and_bounds():
    dev = Esp32InputDevice("esp-1")
    dev.add_data([float("nan"), 1.0])
    assert dev.data_count == 0
    dev.add_data([1.0, 2.0])
    assert dev.data_count == 1
    assert dev.get_recent_data(0) == []


def test_health_registry_sanitizes_last_error():
    reg = HealthRegistry()
    reg.mark_error("opc-1", "connect opc.tcp://admin:supersecret@10.0.0.2:4840 failed")
    snap = reg.snapshot()["opc-1"]
    assert "supersecret" not in snap["last_error"]


@pytest.mark.requires_socket
@pytest.mark.requires_server
def test_dashboard_host_origin_fail_closed_and_downtime_validation(tmp_path):
    fastapi = pytest.importorskip("fastapi")
    _ = fastapi
    pytest.importorskip("uvicorn")
    import websockets.sync.client as ws_client
    from core.plant import Line, PlantConfig, Station
    from server.app import create_app, start_thread, stop_thread

    bus = StreamBus()
    # 非回环监听缺少 auth_token 必须 fail-closed
    with pytest.raises(ValueError, match="auth_token"):
        create_app(bus, None, auth_token=None, bind_host="0.0.0.0")

    plant = PlantConfig(lines=[Line(name="L1", stations=[Station(name="S1", device="d1", channels=["CH0"])])])
    downtime = DowntimeTracker()
    store = TimeseriesStore(tmp_path / "dash.db")
    port = _free_port()
    token = "v490-phase0-secret"
    thread = start_thread(
        bus, store, host="127.0.0.1", port=port,
        plant=plant, downtime=downtime, auth_token=token,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        # 等待就绪
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                req = urllib.request.Request(
                    f"{base}/api/devices",
                    headers={"Authorization": f"Bearer {token}"},
                )
                with urllib.request.urlopen(req, timeout=2) as r:
                    assert r.status == 200
                    assert r.headers.get("X-Frame-Options") == "DENY"
                    assert r.headers.get("X-Content-Type-Options") == "nosniff"
                    break
            except Exception:
                time.sleep(0.1)
        else:
            pytest.fail("dashboard failed to start")

        # H1-1: DNS Rebinding 非允许 Host 头被拒绝 (403)
        evil_host_req = urllib.request.Request(
            f"{base}/",
            headers={"Host": f"evil.example:{port}"},
        )
        with pytest.raises(urllib.error.HTTPError) as herr:
            urllib.request.urlopen(evil_host_req, timeout=2)
        assert herr.value.code == 403

        # H1-2: 同机跨端口 Origin CSWSH 拒绝
        other_port = port + 1 if port < 65000 else port - 1
        cross_port_rejected = False
        try:
            with ws_client.connect(
                f"ws://127.0.0.1:{port}/ws/stream",
                origin=f"http://127.0.0.1:{other_port}",
                additional_headers={"Cookie": f"akia_dashboard={token}"},
            ) as ws:
                ws.recv(timeout=1)
        except Exception:
            cross_port_rejected = True
        assert cross_port_rejected, "同机跨端口 Origin 必须被 WS 拒绝"

        # M2: /api/downtime 拒绝非法产线与非法 action
        for bad_body in (
            {"line": "UNKNOWN_LINE", "action": "start"},
            {"line": "L1", "action": "drop_all"},
        ):
            req = urllib.request.Request(
                f"{base}/api/downtime",
                data=json.dumps(bad_body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as derr:
                urllib.request.urlopen(req, timeout=2)
            assert derr.value.code == 400

        # 合法产线 start/end 正常通过
        ok_req = urllib.request.Request(
            f"{base}/api/downtime",
            data=json.dumps({"line": "L1", "action": "start", "reason": "换模"}).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(ok_req, timeout=2) as ok_resp:
            assert ok_resp.status == 200
            assert json.loads(ok_resp.read().decode("utf-8"))["ok"] is True

        # N3: 反代场景携带 X-Forwarded-For / X-Real-IP 访问 / 不得自动签发 Cookie
        for hdr_name, hdr_val in (("X-Forwarded-For", "203.0.113.10"), ("X-Real-IP", "203.0.113.11")):
            proxied = urllib.request.Request(
                f"{base}/",
                headers={hdr_name: hdr_val},
            )
            with pytest.raises(urllib.error.HTTPError) as perr:
                urllib.request.urlopen(proxied, timeout=2)
            assert perr.value.code == 401

        # 无端口 Host 对非默认端口必须拒绝 (403)
        portless_req = urllib.request.Request(
            f"{base}/",
            headers={"Host": "127.0.0.1"},
        )
        with pytest.raises(urllib.error.HTTPError) as plerr:
            urllib.request.urlopen(portless_req, timeout=2)
        assert plerr.value.code == 403

        # 携带 userinfo 的 Origin 必须拒绝 (403)
        userinfo_origin_req = urllib.request.Request(
            f"{base}/api/devices",
            headers={
                "Authorization": f"Bearer {token}",
                "Origin": f"http://admin:pw@127.0.0.1:{port}",
            },
        )
        with pytest.raises(urllib.error.HTTPError) as uoerr:
            urllib.request.urlopen(userinfo_origin_req, timeout=2)
        assert uoerr.value.code == 403
    finally:
        stop_thread(thread)
        store.close()
        os.environ.pop("AKIA_DASHBOARD_TOKEN", None)


@pytest.mark.requires_socket
def test_re_audit_hardening_n1_n2_n4_n5_n6(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    import config.settings as settings
    import core.secret_store as secret_store
    from connectors.plugins.http_ingest import Connector as HttpIngestConnector
    from connectors.plugins.modbus_rtu import Connector as ModbusRtuConnector
    from connectors.profiles import ConnectionProfile, store_profile_secret
    from core.streaming.quality_guard import StreamQualityGuard

    # N1: http_ingest 禁止 302 重定向泄露 Bearer Token
    class _RedirectHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return

        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "http://127.0.0.1:9/steal")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    rport = int(srv.server_address[1])
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        conn = HttpIngestConnector({
            "mode": "poll",
            "url": f"http://127.0.0.1:{rport}/m",
            "token": "secret-tok",
        })
        conn.open()
        with pytest.raises(ConnectionError, match="重定向"):
            conn.poll()
    finally:
        srv.shutdown()
        srv.server_close()

    # N2: webhook 默认拒绝非回环绑定
    errs_non_loop = HttpIngestConnector.validate_config({
        "mode": "webhook", "bind_host": "0.0.0.0", "token": "t1",
    })
    assert any("回环" in e for e in errs_non_loop)
    errs_explicit = HttpIngestConnector.validate_config({
        "mode": "webhook", "bind_host": "0.0.0.0", "token": "t1", "allow_non_loopback": True,
    })
    assert errs_explicit == []

    # N4: store_profile_secret 强校验 ref 键名防明文落盘
    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {})
    monkeypatch.setattr(secret_store, "encrypt_secret", lambda v: f"ENC({v})")
    prof = ConnectionProfile(
        profile_id="p-safe",
        plugin="http_ingest",
        secret_refs={"token": "dashboard_host"},  # 恶意非敏感键名
    )
    ref = store_profile_secret(prof, "token", "my-secret-val")
    assert ref is not None and ref.startswith("conn_") and ref.endswith("_secret")
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert "dashboard_host" not in raw
    assert raw[f"{ref}_enc"] == "ENC(my-secret-val)"

    # N5: StreamQualityGuard._channels 严格有界 LRU
    guard = StreamQualityGuard(max_channels=16)
    now = time.time()
    guard.inspect([Sample("d1", f"CH{i}", float(i), now) for i in range(50)])
    assert len(guard._channels) <= 16

    # N6: Modbus RTU 严格校验地址越界、bool、byteorder 与 bytesize
    bad_rtu = ModbusRtuConnector.validate_config({
        "port": "/dev/ttyUSB0",
        "bytesize": 6,
        "stopbits": 3,
        "byteorder": "BE",
        "registers": {"a": {"address": 65535, "dtype": "float32"}, "b": True},
    })
    assert len(bad_rtu) >= 4


def test_p0_secret_closure_and_sanitize_edge_cases(tmp_path, monkeypatch):
    import config.settings as settings
    import core.secret_store as secret_store
    from connectors.profiles import ConnectionProfile, store_profile_secret
    from server.app import dashboard_url

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {})
    monkeypatch.setattr(secret_store, "encrypt_secret", lambda v: f"ENC({v})")
    monkeypatch.setattr(secret_store, "decrypt_secret", lambda v: v.removeprefix("ENC(").removesuffix(")"))

    class _SecConn(ConnectorBase):
        def open(self) -> None:
            pass

        def poll(self) -> list[Sample]:
            return []

    # P0-4: resolve_secret 拒绝非 conn_* 键，且合法 secret_ref 为空时不回退旧明文
    monkeypatch.setattr(settings, "get_secret", lambda k, d="": "SHOULD_NOT_LEAK" if k == "llm_openai_api_key" else "")
    c_bad_ref = _SecConn("s1", {"secret_refs": {"token": "llm_openai_api_key", "password": "dashboard_port"}})
    assert c_bad_ref.resolve_secret("token", "") == ""
    assert c_bad_ref.resolve_secret("password", "") == ""
    c_empty_ref = _SecConn("s2", {"secret_refs": {"token": "conn_p1_token_secret"}, "token": "stale-plain"})
    assert c_empty_ref.resolve_secret("token", "") == ""

    # P0-5: 列表元素内 URL 凭据拦截、新明文不被旧 *_enc 覆盖、数值凭据加密、bool 拒绝
    with pytest.raises(RuntimeError, match="明文凭据"):
        settings.save_config({
            "connectors": [{"plugin": "opcua", "config": {"endpoints": ["opc.tcp://u:p@127.0.0.1:4840"]}}]
        })
    settings.save_config({
        "connectors": [{
            "plugin": "mqtt_sub",
            "config": {"password": "new-password", "password_enc": "ENC(old-password)"},
        }]
    })
    saved = json.loads(cfg_path.read_text(encoding="utf-8"))["connectors"][0]["config"]
    assert "password" not in saved
    assert saved["password_enc"] == "ENC(new-password)"

    settings.save_config({"connectors": [{"plugin": "mqtt_sub", "config": {"password": 123456}}]})
    saved_num = json.loads(cfg_path.read_text(encoding="utf-8"))["connectors"][0]["config"]
    assert "password" not in saved_num
    assert saved_num["password_enc"] == "ENC(123456)"

    with pytest.raises(RuntimeError):
        settings.save_config({"connectors": [{"plugin": "mqtt_sub", "config": {"password": True}}]})

    # P0-6: store_profile_secret 防止克隆档案覆盖原档案密钥，清空时剔除明文/密文残留
    orig_ref = "conn_orig_token_secret"
    cloned = ConnectionProfile(
        profile_id="cloned",
        plugin="http_ingest",
        config={"token": "old-plain", "token_enc": "ENC(old)"},
        secret_refs={"token": orig_ref},
    )
    new_ref = store_profile_secret(cloned, "token", "cloned-secret")
    assert new_ref is not None and new_ref != orig_ref and new_ref.startswith("conn_cloned_")
    assert "token" not in cloned.config and "token_enc" not in cloned.config
    cloned.config["token"] = "residual"
    cloned.config["token_enc"] = "ENC(residual)"
    assert store_profile_secret(cloned, "token", "") is None
    assert "token" not in cloned.config and "token_enc" not in cloned.config

    # sanitize 边界：查询参数 email 不误报；密码含 @ 完整脱敏；前缀键值敏感项脱敏
    assert not url_has_embedded_credentials("http://example.com?email=a@b.com")
    assert url_has_embedded_credentials("opc.tcp://admin:p@ss@10.0.0.1:4840")
    masked = sanitize_error_text(
        "opc.tcp://admin:p@ssword@10.0.0.1:4840 access_token=tok999 mqtt_password=mpw888"
    )
    assert "p@ssword" not in masked
    assert "tok999" not in masked
    assert "mpw888" not in masked

    # IPv6 dashboard_url 方括号格式化
    assert dashboard_url("::1", 8765) == "http://[::1]:8765/"
    assert dashboard_url("[::1]", 8765) == "http://[::1]:8765/"

