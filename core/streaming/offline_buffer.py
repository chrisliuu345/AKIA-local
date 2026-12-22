"""有界本地断网环形缓冲（v4.9.0 Phase 2，无 Qt 依赖）。

当下游写入临时不可用或上游恢复补发产生洪峰时，将 Sample 持久化到本地
SQLite WAL 环形表；严格受 max_records 与 max_bytes 双上限约束，超限时
淘汰最旧记录并计入 dropped_records，恢复后按两阶段 peek/ack 限速回放。
"""
from __future__ import annotations

import math
import sqlite3
import threading
import time
from pathlib import Path

from core.devices.driver import SAMPLE_QUALITIES, Sample


class OfflineBuffer:
    """线程安全的本地 SQLite 有界环形缓冲。"""

    def __init__(
        self,
        path: str | Path,
        *,
        max_records: int = 50_000,
        max_bytes: int = 32 * 1024 * 1024,
    ):
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self.max_records = max(1, int(max_records))
        self.max_bytes = max(4096, int(max_bytes))
        self._lock = threading.Lock()
        self._dropped_records = 0
        self._conn = sqlite3.connect(str(self._path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS buffered_samples (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                device     TEXT NOT NULL,
                channel    TEXT NOT NULL,
                ts         REAL NOT NULL,
                value      REAL NOT NULL,
                unit       TEXT NOT NULL DEFAULT '',
                quality    TEXT NOT NULL DEFAULT 'good',
                seq        INTEGER,
                source_ts  REAL,
                est_bytes  INTEGER NOT NULL,
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_buf_device_id "
            "ON buffered_samples (device, id ASC)"
        )
        self._conn.commit()

    @staticmethod
    def _estimate_bytes(s: Sample) -> int:
        # 粗估每条样本的 SQLite 行开销（字段字节 + 行头元数据）
        return 64 + len(s.device.encode("utf-8")) + len(s.channel.encode("utf-8")) + len(s.unit.encode("utf-8"))

    def enqueue(self, samples: list[Sample]) -> int:
        if not samples:
            return 0
        now = time.time()
        rows = []
        for s in samples:
            if not (math.isfinite(s.value) and math.isfinite(s.ts)):
                continue
            src_ts = float(s.source_ts) if (s.source_ts is not None and math.isfinite(s.source_ts)) else None
            rows.append((
                s.device, s.channel, float(s.ts), float(s.value),
                str(s.unit or ""),
                s.quality if s.quality in SAMPLE_QUALITIES else "good",
                s.seq, src_ts, self._estimate_bytes(s), now,
            ))
        if not rows:
            return 0
        with self._lock:
            self._conn.executemany(
                "INSERT INTO buffered_samples "
                "(device, channel, ts, value, unit, quality, seq, source_ts, est_bytes, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            self._enforce_bounds_locked()
            self._conn.commit()
        return len(rows)

    def _enforce_bounds_locked(self) -> None:
        total_n, total_b = self._conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(est_bytes), 0) FROM buffered_samples"
        ).fetchone()
        total_n = int(total_n or 0)
        total_b = int(total_b or 0)
        if total_n <= self.max_records and total_b <= self.max_bytes:
            return
        excess_n = max(0, total_n - self.max_records)
        if excess_n > 0:
            self._conn.execute(
                "DELETE FROM buffered_samples WHERE id IN ("
                "SELECT id FROM buffered_samples ORDER BY id ASC LIMIT ?)",
                (excess_n,),
            )
            self._dropped_records += excess_n
            total_b = int(
                self._conn.execute(
                    "SELECT COALESCE(SUM(est_bytes), 0) FROM buffered_samples"
                ).fetchone()[0]
                or 0
            )
        while total_b > self.max_bytes:
            # 按块淘汰最旧记录直到回落到 max_bytes 内
            victims = self._conn.execute(
                "SELECT id, est_bytes FROM buffered_samples ORDER BY id ASC LIMIT 256"
            ).fetchall()
            if not victims:
                break
            drop_ids = []
            freed = 0
            for rid, eb in victims:
                drop_ids.append(rid)
                freed += int(eb or 0)
                if total_b - freed <= self.max_bytes:
                    break
            placeholders = ",".join("?" for _ in drop_ids)
            self._conn.execute(
                f"DELETE FROM buffered_samples WHERE id IN ({placeholders})",
                drop_ids,
            )
            self._dropped_records += len(drop_ids)
            total_b -= freed

    def peek_batch(self, limit: int = 500, device: str | None = None) -> tuple[list[int], list[Sample]]:
        """按入队顺序读取最多 limit 条待补发样本，返回 (row_ids, samples)。"""
        lim = max(1, int(limit))
        sql = (
            "SELECT id, device, channel, ts, value, unit, quality, seq, source_ts "
            "FROM buffered_samples "
        )
        args: list = []
        if device:
            sql += "WHERE device = ? "
            args.append(device)
        sql += "ORDER BY id ASC LIMIT ?"
        args.append(lim)
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        ids: list[int] = []
        samples: list[Sample] = []
        for rid, dev, ch, ts, val, unit, qual, seq, src_ts in rows:
            ids.append(int(rid))
            samples.append(Sample(
                device=dev,
                channel=ch,
                value=float(val),
                ts=float(ts),
                unit=str(unit or ""),
                quality=qual if qual in SAMPLE_QUALITIES else "good",
                seq=None if seq is None else int(seq),
                source_ts=None if src_ts is None else float(src_ts),
            ))
        return ids, samples

    def ack_batch(self, row_ids: list[int]) -> int:
        if not row_ids:
            return 0
        placeholders = ",".join("?" for _ in row_ids)
        with self._lock:
            cur = self._conn.execute(
                f"DELETE FROM buffered_samples WHERE id IN ({placeholders})",
                [int(i) for i in row_ids],
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def stats(self, device: str | None = None) -> dict:
        with self._lock:
            if device:
                row = self._conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(est_bytes), 0) "
                    "FROM buffered_samples WHERE device = ?",
                    (device,),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(est_bytes), 0) FROM buffered_samples"
                ).fetchone()
            return {
                "buffered_records": int(row[0] or 0),
                "estimated_bytes": int(row[1] or 0),
                "dropped_records": int(self._dropped_records),
                "max_records": self.max_records,
                "max_bytes": self.max_bytes,
            }

    def close(self) -> None:
        with self._lock:
            self._conn.close()
