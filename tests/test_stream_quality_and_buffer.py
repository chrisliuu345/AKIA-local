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
        while time.time() < deadline and store.count("edge-1") < 2:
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
