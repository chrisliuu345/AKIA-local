"""v4.9.0 Phase 2 断网缓冲、乱序/去重/时钟偏差与 IngestRunner 集成测试。"""
from __future__ import annotations

import sqlite3
import time

import pytest

from connectors.contract import ResourceLimits
from connectors.health import HealthRegistry
from connectors.mapping import ChannelMappingTemplate, ChannelRule
from core.devices.driver import DeviceDriver, Sample
from core.storage.timeseries import TimeseriesStore
from core.streaming.bus import StreamBus
from core.streaming.collector import IngestRunner
from core.streaming.offline_buffer import OfflineBuffer
from core.streaming.quality_guard import StreamQualityGuard


def test_offline_buffer_bounds_and_peek_ack(tmp_path):
    buf = OfflineBuffer(tmp_path / "buf.db", max_records=5, max_bytes=1024 * 1024)
    try:
        now = time.time()
        batch = [Sample("dev-1", "CH0", float(i), now + i, unit="mm", seq=i) for i in range(8)]
        buf.enqueue(batch)
        st = buf.stats("dev-1")
        assert st["buffered_records"] == 5
        assert st["dropped_records"] == 3

        ids, peeked = buf.peek_batch(limit=3, device="dev-1")
        assert len(ids) == 3
        assert [s.value for s in peeked] == [3.0, 4.0, 5.0]
        assert peeked[0].unit == "mm" and peeked[0].seq == 3

        # 未 ack 时再次 peek 返回相同数据
        ids2, _ = buf.peek_batch(limit=3, device="dev-1")
        assert ids2 == ids

        buf.ack_batch(ids)
        assert buf.stats("dev-1")["buffered_records"] == 2
    finally:
        buf.close()


def test_stream_quality_guard_dedup_out_of_order_and_clock_skew():
    fixed_now = 1_700_000_000.0
    guard = StreamQualityGuard(
        out_of_order_window_s=10.0,
        clock_skew_warn_s=5.0,
        clock_skew_suspect_s=300.0,
        now_fn=lambda: fixed_now,
    )
    samples = [
        Sample("d1", "CH0", 10.0, fixed_now, seq=1, source_ts=fixed_now - 1.0),
        Sample("d1", "CH0", 10.0, fixed_now, seq=1, source_ts=fixed_now - 1.0),       # 重复 seq
        Sample("d1", "CH0", 11.0, fixed_now - 3.0, seq=2, source_ts=fixed_now - 8.0), # 乱序(未超窗) + 时钟偏差告警(8s)
        Sample("d1", "CH0", 12.0, fixed_now - 30.0, seq=3, source_ts=fixed_now - 400.0),  # 迟到(>10s -> stale) + 时钟超容差(>300s)
    ]
    res = guard.inspect(samples)
    assert res.duplicate_count == 1
    assert res.out_of_order_count == 2
    assert res.late_count == 1
    assert res.clock_skew_warning is True
    assert res.clock_skew_suspect is True
    assert res.max_clock_skew_s == pytest.approx(400.0)
    assert len(res.accepted) == 3
    assert res.accepted[2].quality == "stale"

    st = guard.stats("d1")
    assert st["duplicates"] == 1
    assert st["out_of_order"] == 2
    assert st["clock_skew_warning"] is True


def test_timeseries_store_migrates_legacy_4col_table(tmp_path):
    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db))
    conn.execute(
        "CREATE TABLE measurements (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "device TEXT NOT NULL, channel TEXT NOT NULL, ts REAL NOT NULL, value REAL NOT NULL)"
    )
    conn.execute(
        "INSERT INTO measurements (device, channel, ts, value) VALUES (?, ?, ?, ?)",
        ("old-dev", "CH0", 100.0, 9.5),
    )
    conn.commit()
    conn.close()

    store = TimeseriesStore(db)
    try:
        old_rows = store.query("old-dev")
        assert len(old_rows) == 1
        assert old_rows[0].value == pytest.approx(9.5)
        assert old_rows[0].unit == ""
        assert old_rows[0].quality == "good"

        store.insert_samples([Sample("old-dev", "CH0", 10.2, 101.0, unit="mm", quality="uncertain")])
        rows = store.query("old-dev")
        assert len(rows) == 2
        assert rows[-1].unit == "mm"
        assert rows[-1].quality == "uncertain"
    finally:
        store.close()


def test_ingest_runner_offline_buffer_replay_mapping_and_events(tmp_path):
    class _BurstDriver(DeviceDriver):
        name = "edge-1"

        def __init__(self):
            self.batches = [
                [
                    Sample("edge-1", "D1", 100.0, time.time(), seq=1, source_ts=time.time() - 10.0),
                    Sample("edge-1", "D1", 100.0, time.time(), seq=1, source_ts=time.time() - 10.0),  # 重复
                ],
                [
                    Sample("edge-1", "D1", 105.0, time.time(), seq=2, source_ts=time.time() - 10.0),
                ],
            ]

        def open(self) -> None:
            pass

        def close(self) -> None:
            pass

        def poll(self) -> list[Sample]:
            return self.batches.pop(0) if self.batches else []

    class _FlakyStore(TimeseriesStore):
        def __init__(self, path):
            super().__init__(path)
            self.fail_once = True

        def insert_samples(self, samples):
            if self.fail_once:
                self.fail_once = False
                raise sqlite3.OperationalError("database is locked")
            return super().insert_samples(samples)

    store = _FlakyStore(tmp_path / "ts.db")
    buf = OfflineBuffer(tmp_path / "offline.db", max_records=100)
    guard = StreamQualityGuard(clock_skew_warn_s=5.0)
    health = HealthRegistry(base_backoff_s=0.01, max_backoff_s=0.02)
    tpl = ChannelMappingTemplate(
        mapping_id="m-edge",
        default_lot_id="LOT-88",
        default_shift="夜班",
        rules=[ChannelRule(device="edge-1", channel="D1", characteristic_id="qc-01", scale=0.1, target_unit="mm")],
    )
    events = []
    bus = StreamBus()
    runner = IngestRunner(
        bus,
        store,
        [_BurstDriver()],
        poll_interval=0.02,
        health=health,
        event_sink=events.extend,
        offline_buffer=buf,
        quality_guard=guard,
        mapping_templates={"m-edge": tpl},
        driver_mappings={"edge-1": "m-edge"},
        resource_limits=ResourceLimits(max_samples_per_poll=50),
    )
    runner.start()
    try:
        deadline = time.time() + 3.0
        while time.time() < deadline and (
            store.count("edge-1") < 2
            or buf.stats("edge-1")["buffered_records"] > 0
            or not events
            or health.snapshot().get("edge-1", {}).get("extra", {}).get("duplicates", 0) < 1
        ):
            time.sleep(0.03)
        rows = store.query("edge-1")
        assert len(rows) == 2
        assert sorted(round(r.value, 2) for r in rows) == [10.0, 10.5]
        assert rows[-1].unit == "mm"
        assert buf.stats("edge-1")["buffered_records"] == 0
        assert any(e.characteristic_id == "qc-01" and e.lot_id == "LOT-88" and e.shift == "夜班" for e in events)
        snap = health.snapshot()["edge-1"]
        assert snap["extra"]["duplicates"] == 1
        assert snap["extra"]["clock_skew_warning"] is True
    finally:
        runner.stop()
        buf.close()
        store.close()


def test_offline_replay_preserves_meta_and_store_failure_does_not_reconnect(tmp_path):
    class _CountingDriver(DeviceDriver):
        name = "drv-1"

        def __init__(self):
            self.opens = 0
            self.closes = 0
            self._emitted = False

        def open(self) -> None:
            self.opens += 1

        def close(self) -> None:
            self.closes += 1

        def poll(self) -> list[Sample]:
            if self._emitted:
                return []
            self._emitted = True
            return [Sample("drv-1", "D1", 10.0, time.time(), unit="mm", seq=1)]

    class _FailTwiceStore(TimeseriesStore):
        def __init__(self, path):
            super().__init__(path)
            self.failures_left = 2

        def insert_samples(self, samples):
            if self.failures_left > 0:
                self.failures_left -= 1
                raise sqlite3.OperationalError("store temporarily busy")
            return super().insert_samples(samples)

    store = _FailTwiceStore(tmp_path / "ts2.db")
    buf = OfflineBuffer(tmp_path / "buf2.db", max_records=100)
    health = HealthRegistry(base_backoff_s=0.01, max_backoff_s=0.02)
    tpl = ChannelMappingTemplate(
        mapping_id="m1",
        default_lot_id="LOT-REPLAY",
        default_shift="白班",
        rules=[ChannelRule(device="drv-1", channel="D1", characteristic_id="qc-r", scale=1.0, target_unit="mm")],
    )
    events = []
    drv = _CountingDriver()
    runner = IngestRunner(
        StreamBus(),
        store,
        [drv],
        poll_interval=0.02,
        health=health,
        event_sink=events.extend,
        offline_buffer=buf,
        mapping_templates={"m1": tpl},
        driver_mappings={"drv-1": "m1"},
    )
    runner.start()
    try:
        deadline = time.time() + 4.0
        while time.time() < deadline and (
            store.count("drv-1") < 1
            or not events
            or buf.stats("drv-1")["buffered_records"] > 0
            or health.snapshot().get("drv-1", {}).get("samples", 0) < 1
        ):
            time.sleep(0.03)
        assert store.count("drv-1") == 1
        assert buf.stats("drv-1")["buffered_records"] == 0
        # 补发事件必须携带原始映射 metadata
        assert any(e.characteristic_id == "qc-r" and e.lot_id == "LOT-REPLAY" for e in events)
        # 下游 store 失败不应触发上游驱动 close/open 重连
        assert drv.opens == 1
        assert drv.closes == 0
        # 补发样本应计入 health.samples
        assert health.snapshot()["drv-1"]["samples"] >= 1
    finally:
        runner.stop()
        buf.close()
        store.close()


def test_quality_guard_same_now_batch_future_clamp_and_bad_precedence():
    fixed_now = 1_700_000_000.0
    guard = StreamQualityGuard(
        out_of_order_window_s=10.0,
        clock_skew_warn_s=5.0,
        clock_skew_suspect_s=60.0,
        now_fn=lambda: fixed_now,
    )
    # 无 seq 且无 source_ts 时，同一批同 ts 同值的稳态样本不得被误去重
    same_batch = [
        Sample("d1", "CH0", 10.0, fixed_now),
        Sample("d1", "CH0", 10.0, fixed_now),
        Sample("d1", "CH0", 10.0, fixed_now),
    ]
    res1 = guard.inspect(same_batch)
    assert res1.duplicate_count == 0
    assert len(res1.accepted) == 3

    # 极端未来时间戳应被钳位到 host_now + clock_skew_suspect_s，不能毒化后续正常样本
    res2 = guard.inspect([Sample("d2", "CH0", 1.0, fixed_now + 10_000.0, source_ts=fixed_now + 10_000.0)])
    assert res2.clock_skew_suspect is True
    assert guard._channels[("d2", "CH0")].last_ts <= fixed_now + 60.0
    res3 = guard.inspect([Sample("d2", "CH0", 2.0, fixed_now + 55.0)])
    assert res3.accepted[0].quality == "good"
    assert res3.late_count == 0

    # quality="bad" 不得被迟到判定降级/覆盖为 "stale"
    guard.inspect([Sample("d3", "CH0", 1.0, fixed_now + 10.0)])
    res_bad = guard.inspect([Sample("d3", "CH0", 1.0, fixed_now - 50.0, quality="bad")])
    assert res_bad.accepted[0].quality == "bad"


def test_oee_live_and_timeseries_rollup_filter_bad_stale(tmp_path):
    from core.plant import Line, PlantConfig, Station
    from core.streaming.oee_live import LiveOEEComputer

    fixed_now = 1_700_000_000.0
    bus = StreamBus()
    plant = PlantConfig(lines=[Line(name="L1", stations=[Station(name="S1", device="d1", channels=["CH0"])])])
    oee = LiveOEEComputer(bus, plant, window_s=60.0, now_fn=lambda: fixed_now)
    try:
        bus.publish("d1", [
            Sample("d1", "CH0", 10.0, fixed_now - 10.0, quality="good"),
            Sample("d1", "CH0", 10.0, fixed_now - 120.0, quality="good"),  # 过期回放
            Sample("d1", "CH0", 10.0, fixed_now - 5.0, quality="bad"),
            Sample("d1", "CH0", 10.0, fixed_now - 4.0, quality="stale"),
        ])
        assert oee.snapshot()["L1"]["samples"] == 1
    finally:
        oee.stop()

    store = TimeseriesStore(tmp_path / "rollup.db")
    try:
        store.insert_samples([
            Sample("d1", "CH0", 10.0, 60.0, quality="good"),
            Sample("d1", "CH0", 20.0, 70.0, quality="good"),
            Sample("d1", "CH0", 999.0, 80.0, quality="bad"),
            Sample("d1", "CH0", 888.0, 90.0, quality="stale"),
        ])
        store.rollup(bucket_s=60, until_ts=200.0)
        pts = store.query_rollup("d1", "CH0")
        assert len(pts) == 1
        assert pts[0].n == 2
        assert pts[0].avg == pytest.approx(15.0)
    finally:
        store.close()


def test_offline_buffer_byte_limit_eviction(tmp_path):
    buf = OfflineBuffer(tmp_path / "bytes.db", max_records=10_000, max_bytes=4096)
    try:
        now = time.time()
        batch = [Sample("dev-b", f"CH{i}", float(i), now + i, unit="mm", seq=i) for i in range(60)]
        meta_by_ch = {
            f"CH{i}": {"characteristic_id": f"qc-{i:03d}-" + ("x" * 60), "lot_id": "LOT-BYTE"}
            for i in range(60)
        }
        buf.enqueue(batch, meta_by_ch=meta_by_ch)
        st = buf.stats("dev-b")
        assert st["estimated_bytes"] <= 4096
        assert st["dropped_records"] > 0
        assert st["buffered_records"] < 60
        _, kept = buf.peek_batch(limit=100, device="dev-b")
        assert kept and kept[-1].seq == 59
    finally:
        buf.close()
