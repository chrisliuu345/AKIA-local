"""v4.9.0 Phase 3 新增接口（Modbus RTU + HTTP 轮询/安全 Webhook）到 v4.8.0 批次视图端到端测试。"""
from __future__ import annotations

import time
import urllib.error

import pytest

from connectors.health import HealthRegistry
from connectors.mapping import ChannelMappingTemplate, ChannelRule
from connectors.plugins.http_ingest import Connector as HttpIngestConnector
from connectors.plugins.modbus_rtu import Connector as ModbusRtuConnector
from connectors.registry import discover
from connectors.simulators import (
    LocalHttpDeviceSimulator,
    SimulatedModbusRtuClient,
    push_webhook_frame,
)
from core.lot_shift_view import build_lot_shift_view
from core.measurement_store import MeasurementStore
from core.project_context import ProjectContext, QualityCharacteristic
from core.sampling_state import SamplingStateManager
from core.storage.timeseries import TimeseriesStore
from core.streaming.bus import StreamBus
from core.streaming.collector import IngestRunner
from core.streaming.offline_buffer import OfflineBuffer
from core.streaming.quality_guard import StreamQualityGuard


def test_registry_discovers_new_plugins_with_capabilities():
    infos = discover(refresh=True)
    assert "modbus_rtu" in infos
    assert "http_ingest" in infos
    assert infos["http_ingest"].available is True
    assert infos["http_ingest"].capabilities.supports_push is True
    assert infos["http_ingest"].capabilities.supports_auth is True
    assert infos["modbus_rtu"].capabilities.supports_discovery is True


def test_modbus_rtu_and_http_poll_and_webhook_e2e_into_v480_lot_shift_view(tmp_path):
    # 1. Modbus RTU 模拟器（int16 温度 + float32 孔径）
    sim_rtu = SimulatedModbusRtuClient({0: 245})  # 24.5 °C
    sim_rtu.set_float32(2, 10.12)                 # 10.12 mm
    rtu_conn = ModbusRtuConnector(
        {
            "name": "rtu-line1",
            "port": "/dev/ttySIM0",
            "baudrate": 19200,
            "registers": {
                "temp": {"address": 0, "dtype": "int16", "scale": 0.1, "unit": "°C"},
                "diameter": {"address": 2, "dtype": "float32", "unit": "mm"},
            },
        },
        client_factory=lambda **_kw: sim_rtu,
    )

    # 2. HTTP 轮询模拟器
    http_sim = LocalHttpDeviceSimulator(token="poll-tok-99").start()
    poll_conn = HttpIngestConnector({
        "name": "edge-poll-1",
        "mode": "poll",
        "url": http_sim.url,
        "token": "poll-tok-99",
        "channels": {"diameter": "metrics.diameter"},
        "units": {"diameter": "mm"},
    })

    # 3. 安全本地 Webhook 接收器（强制 HMAC-SHA256 验签）
    hook_conn = HttpIngestConnector({
        "name": "edge-hook-1",
        "mode": "webhook",
        "bind_host": "127.0.0.1",
        "bind_port": 0,
        "path": "/ingest",
        "hmac_secret": "hmac-edge-key",
    })

    # 4. 构造 v4.8.0 质量特性、映射模板与采集管线
    ctx = ProjectContext()
    qc = QualityCharacteristic(
        id="qc-diam",
        name="内孔直径",
        data_source="diameter",
        unit="mm",
        usl=10.5,
        lsl=9.5,
        target=10.0,
    )
    ctx.add_characteristic(qc)

    mapping = ChannelMappingTemplate(
        mapping_id="m-line1",
        default_lot_id="LOT-V490-01",
        default_shift="白班",
        rules=[
            ChannelRule(device="*", channel="diameter", characteristic_id="qc-diam", target_unit="mm"),
        ],
    )

    meas_store = MeasurementStore()
    bus = StreamBus()
    ts_store = TimeseriesStore(tmp_path / "ts.db")
    buf = OfflineBuffer(tmp_path / "buf.db")
    guard = StreamQualityGuard(clock_skew_warn_s=5.0)
    health = HealthRegistry()

    runner = IngestRunner(
        bus,
        ts_store,
        [rtu_conn, poll_conn, hook_conn],
        poll_interval=0.03,
        health=health,
        event_sink=meas_store.extend,
        offline_buffer=buf,
        quality_guard=guard,
        mapping_templates={"m-line1": mapping},
        driver_mappings={
            "rtu-line1": "m-line1",
            "edge-poll-1": "m-line1",
            "edge-hook-1": "m-line1",
        },
    )
    runner.start()
    try:
        # 未带有效签名的 Webhook 请求必须被 401 拒绝
        hook_url = f"http://127.0.0.1:{hook_conn.bound_port}/ingest"
        with pytest.raises(urllib.error.HTTPError) as err:
            push_webhook_frame(hook_url, {"samples": [{"channel": "diameter", "value": 9.99}]}, hmac_secret="wrong")
        assert err.value.code == 401

        # 带合法 HMAC-SHA256 签名的边缘测量帧被接收
        status, body = push_webhook_frame(
            hook_url,
            {"samples": [{"channel": "diameter", "value": 10.04, "unit": "mm", "seq": 101, "source_ts": time.time()}]},
            hmac_secret="hmac-edge-key",
        )
        assert status == 200 and body["accepted"] == 1

        deadline = time.time() + 3.0
        while time.time() < deadline:
            sources = {e.source_id for e in meas_store.events}
            if {"rtu-line1", "edge-poll-1", "edge-hook-1"} <= sources:
                break
            time.sleep(0.04)

        sources = {e.source_id for e in meas_store.events}
        assert {"rtu-line1", "edge-poll-1", "edge-hook-1"} <= sources

        # 验证三路新接口测点全部出现在 v4.8.0 批次/班次综合视图中
        summary = build_lot_shift_view(
            "lot",
            "LOT-V490-01",
            project_context=ctx,
            sampling_manager=SamplingStateManager(),
            measurement_store=meas_store,
            analyses={},
            cases=[],
        )
        assert len(summary.measurement_events) >= 3
        assert {e["source_name"] for e in summary.measurement_events} >= {
            "rtu-line1",
            "edge-poll-1",
            "edge-hook-1",
        }
        assert any(e["characteristic_id"] == "qc-diam" for e in summary.measurement_events)
    finally:
        runner.stop()
        http_sim.stop()
        buf.close()
        ts_store.close()
