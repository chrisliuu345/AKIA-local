"""SQLite 时序存储层 v1 — 设备→通道→时间序列，批量写入。

单文件 stdlib sqlite3 实现；PostgreSQL 后续以同方法签名接入。

v3.8.0-⑥ 新增保留策略: 原始点按分钟降采样到 measurements_1m（avg/min/max/
count，幂等重算），再按保留期清理原始点与聚合点，长期趋势仍可查询。
"""
import contextlib
import math
import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from core.devices.driver import SAMPLE_QUALITIES, Sample

# SQLite 的 LIMIT 为负数时表示不限制行数。
_QUERY_LIMIT_MAX = 100_000


def _bounded_limit(limit: int) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return 1
    if value < 1:
        return 1
    return min(value, _QUERY_LIMIT_MAX)


class TimeseriesStore:
    def __init__(self, path: str | Path):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._closed = False
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS measurements (
                id      INTEGER PRIMARY KEY AUTOINCREMENT,
                device  TEXT NOT NULL,
                channel TEXT NOT NULL,
                ts      REAL NOT NULL,
                value   REAL NOT NULL,
                unit    TEXT NOT NULL DEFAULT '',
                quality TEXT NOT NULL DEFAULT 'good'
            )
            """
        )
        self._ensure_optional_columns()
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_meas_dev_chan_ts "
            "ON measurements (device, channel, ts DESC)"
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS measurements_1m (
                device    TEXT NOT NULL,
                channel   TEXT NOT NULL,
                bucket_ts REAL NOT NULL,
                avg_v     REAL NOT NULL,
                min_v     REAL NOT NULL,
                max_v     REAL NOT NULL,
                n         INTEGER NOT NULL,
                PRIMARY KEY (device, channel, bucket_ts)
            )
            """
        )
        self._conn.commit()

    def _ensure_optional_columns(self) -> None:
        """向后兼容旧版 4 列 measurements 表：渐进补充 unit 与 quality 列。"""
        cols = {
            row[1]
            for row in self._conn.execute("PRAGMA table_info(measurements)").fetchall()
        }
        if "unit" not in cols:
            try:
                self._conn.execute(
                    "ALTER TABLE measurements ADD COLUMN unit TEXT NOT NULL DEFAULT ''"
                )
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise
        if "quality" not in cols:
            try:
                self._conn.execute(
                    "ALTER TABLE measurements ADD COLUMN quality TEXT NOT NULL DEFAULT 'good'"
                )
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    raise

    def insert_samples(self, samples: list[Sample]) -> int:
        if not samples:
            return 0
        rows = [
            (
                s.device,
                s.channel,
                float(s.ts),
                float(s.value),
                str(s.unit or ""),
                s.quality if s.quality in SAMPLE_QUALITIES else "good",
            )
            for s in samples
            if math.isfinite(s.value) and math.isfinite(s.ts)
        ]
        if not rows:
            return 0
        with self._lock:
            if self._closed:
                return 0
            self._conn.executemany(
                "INSERT INTO measurements (device, channel, ts, value, unit, quality) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._conn.commit()
            return len(rows)

    def query(self, device: str, channel: str | None = None,
              since_ts: float | None = None, limit: int = 1000) -> list[Sample]:
        where = "WHERE device = ?"
        args: list = [device]
        limit = _bounded_limit(limit)
        if channel:
            where += " AND channel = ?"
            args.append(channel)
        if since_ts:
            where += " AND ts >= ?"
            args.append(since_ts)
            sql = ("SELECT device, channel, ts, value, unit, quality FROM measurements "
                   f"{where} ORDER BY ts ASC LIMIT ?")
        else:
            # 未指定起点时返回最新的 limit 行，再按时间正序交给图表。
            sql = ("SELECT device, channel, ts, value, unit, quality FROM ("
                   "SELECT device, channel, ts, value, unit, quality FROM measurements "
                   f"{where} ORDER BY ts DESC LIMIT ?) ORDER BY ts ASC")
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [
            Sample(
                r[0], r[1], r[3], r[2],
                unit=str(r[4] or ""),
                quality=r[5] if r[5] in SAMPLE_QUALITIES else "good",
            )
            for r in rows
        ]

    def query_ref(self, raw_ref: str, limit: int = 100000) -> list[Sample]:
        """按 MeasurementEvent 的 ``timeseries://`` raw_ref 回读样本。"""
        from core.measurement_event import parse_timeseries_ref

        ref = parse_timeseries_ref(raw_ref)
        samples = self.query(ref["device"], ref["channel"] or None,
                             since_ts=ref["since_ts"], limit=limit)
        until = ref["until_ts"]
        if until is not None:
            samples = [sample for sample in samples if sample.ts <= until]
        return samples

    def count(self, device: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM measurements"
        args: list = []
        if device:
            sql += " WHERE device = ?"
            args.append(device)
        with self._lock:
            return int(self._conn.execute(sql, args).fetchone()[0])

    # ---------- v3.8.0-⑥ 降采样 / 保留策略 ----------
    def rollup(self, bucket_s: int = 60, until_ts: float | None = None) -> int:
        """把 [.., until_ts) 的原始点按 bucket_s 聚合写入 measurements_1m。

        只聚合完整桶（bucket 右边界 <= until_ts）；重复调用幂等（覆盖重算）。
        返回写入/更新的桶数。
        """
        bucket = max(1, int(bucket_s))
        until = float(until_ts if until_ts is not None else time.time())
        with self._lock:
            if self._closed:
                return 0
            cur = self._conn.execute(
                """
                INSERT INTO measurements_1m
                    (device, channel, bucket_ts, avg_v, min_v, max_v, n)
                SELECT device, channel, b, AVG(value), MIN(value), MAX(value),
                       COUNT(*)
                FROM (
                    SELECT device, channel, value,
                           CAST(ts / :bucket AS INTEGER) * :bucket AS b
                    FROM measurements
                    WHERE ts < :until AND quality NOT IN ('bad', 'stale')
                )
                WHERE b + :bucket <= :until
                GROUP BY device, channel, b
                ON CONFLICT (device, channel, bucket_ts) DO UPDATE SET
                    avg_v = excluded.avg_v, min_v = excluded.min_v,
                    max_v = excluded.max_v, n = excluded.n
                """,
                {"bucket": bucket, "until": until},
            )
            self._conn.commit()
            return int(cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0)

    def query_rollup(self, device: str, channel: str | None = None,
                     since_ts: float | None = None,
                     limit: int = 2000) -> list["RollupPoint"]:
        sql = ("SELECT device, channel, bucket_ts, avg_v, min_v, max_v, n "
               "FROM measurements_1m WHERE device = ?")
        args: list = [device]
        if channel:
            sql += " AND channel = ?"
            args.append(channel)
        limit = _bounded_limit(limit)
        if since_ts:
            sql += " AND bucket_ts >= ?"
            args.append(since_ts)
            sql += " ORDER BY bucket_ts ASC LIMIT ?"
        else:
            sql = ("SELECT device, channel, bucket_ts, avg_v, min_v, max_v, n FROM ("
                   + sql + " ORDER BY bucket_ts DESC LIMIT ?) ORDER BY bucket_ts ASC")
        args.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [RollupPoint(r[0], r[1], r[2], r[3], r[4], r[5], int(r[6]))
                for r in rows]

    def count_rollup(self, device: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM measurements_1m"
        args: list = []
        if device:
            sql += " WHERE device = ?"
            args.append(device)
        with self._lock:
            return int(self._conn.execute(sql, args).fetchone()[0])

    def prune_rollup(self, cutoff_ts: float) -> int:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM measurements_1m WHERE bucket_ts < ?", (cutoff_ts,))
            self._conn.commit()
            return int(cur.rowcount)

    def maintain(self, raw_retention_s: float | None = None,
                 rollup_retention_s: float | None = None,
                 bucket_s: int = 60, now: float | None = None) -> dict:
        """降采样 + 保留期清理（幂等，可周期调用）。

        raw_retention_s=None → 不清理原始点；rollup_retention_s=None → 不清理聚合。
        """
        now = float(now if now is not None else time.time())
        rolled = self.rollup(bucket_s=bucket_s, until_ts=now)
        pruned_raw = 0
        pruned_rollup = 0
        if raw_retention_s is not None:
            pruned_raw = self.prune_older_than(now - float(raw_retention_s))
        if rollup_retention_s is not None:
            pruned_rollup = self.prune_rollup(now - float(rollup_retention_s))
        return {"rolled_buckets": rolled, "pruned_raw": pruned_raw,
                "pruned_rollup": pruned_rollup}

    def prune_older_than(self, cutoff_ts: float) -> int:
        with self._lock:
            if self._closed:
                return 0
            cur = self._conn.execute("DELETE FROM measurements WHERE ts < ?", (cutoff_ts,))
            self._conn.commit()
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
                with contextlib.suppress(sqlite3.Error):
                    self._conn.close()


@dataclass
class RollupPoint:
    """分钟聚合点 — 长期趋势查询结果。"""
    device: str
    channel: str
    bucket_ts: float
    avg: float
    min: float
    max: float
    n: int

    def as_dict(self) -> dict:
        return {"t": self.bucket_ts, "ch": self.channel, "avg": self.avg,
                "min": self.min, "max": self.max, "n": self.n}


def default_store_path() -> Path:
    from core.legacy import migrate_legacy_file
    from core.runtime_paths import (
        default_data_dir, default_data_path, packaged_data_path,
    )

    target = default_data_dir() / "timeseries.db"
    legacy = packaged_data_path("timeseries.db")
    migrate_database = not target.exists() and legacy.exists() and target != legacy
    target = default_data_path("timeseries.db")
    if migrate_database:
        # SQLite 的最新提交可能仍在 WAL 中；仅复制主库会丢失这部分数据。
        for suffix in ("-wal", "-shm"):
            migrate_legacy_file(Path(f"{legacy}{suffix}"), Path(f"{target}{suffix}"))
    return target


class StreamingStatus:
    """采集运行状态统计（延迟、吞吐）— 供看板/告警复用。"""

    def __init__(self):
        self.samples_total = 0
        self.last_latency_ms = 0.0
        self.max_latency_ms = 0.0

    def report(self, samples: list[Sample], now: float | None = None) -> None:
        if not samples:
            return
        now = now or time.time()
        lat = max(now - s.ts for s in samples) * 1000.0
        self.last_latency_ms = lat
        self.max_latency_ms = max(self.max_latency_ms, lat)
        self.samples_total += len(samples)
