"""实时流数据质量护栏：乱序、重复样本与设备时钟偏差检测（v4.9.0 Phase 2，无 Qt）。"""
from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass, field

from core.devices.driver import Sample
from core.measurement_event import CLOCK_SKEW_TOLERANCE_S


@dataclass
class QualityGuardResult:
    accepted: list[Sample] = field(default_factory=list)
    duplicate_count: int = 0
    out_of_order_count: int = 0
    late_count: int = 0
    max_clock_skew_s: float = 0.0
    clock_skew_warning: bool = False
    clock_skew_suspect: bool = False
    suspect_reasons: list[str] = field(default_factory=list)


class _ChannelState:
    def __init__(self, dedup_window: int):
        self.last_ts: float | None = None
        self.last_seq: int | None = None
        self.seen_keys: deque[tuple] = deque(maxlen=dedup_window)
        self.seen_set: set[tuple] = set()
        self.dedup_window = dedup_window

    def reset_dedup(self) -> None:
        self.seen_keys.clear()
        self.seen_set.clear()

    def is_duplicate(self, key: tuple) -> bool:
        if key in self.seen_set:
            return True
        if len(self.seen_keys) >= self.dedup_window:
            oldest = self.seen_keys.popleft()
            self.seen_set.discard(oldest)
        self.seen_keys.append(key)
        self.seen_set.add(key)
        return False


class StreamQualityGuard:
    """线程安全的流式样本质量检测器。

    - 去重：基于 `(seq)`（存在时）或 `(round(ts, 6), round(value, 9))` 滑动窗口判重；
    - 乱序：`ts < last_ts` 计数，落后超过 `out_of_order_window_s` 将质量标为 `stale`；
    - 时钟偏差：`abs(source_ts - host_ts) > clock_skew_warn_s` 给出告警指标，
      超过 `clock_skew_suspect_s`（默认 300s）标为 `uncertain` 并产出 `suspect_reasons`。
    """

    def __init__(
        self,
        *,
        out_of_order_window_s: float = 60.0,
        clock_skew_warn_s: float = 5.0,
        clock_skew_suspect_s: float = CLOCK_SKEW_TOLERANCE_S,
        dedup_window: int = 512,
        max_channels: int = 4096,
        now_fn=None,
    ):
        self.out_of_order_window_s = max(0.0, float(out_of_order_window_s))
        self.clock_skew_warn_s = max(0.0, float(clock_skew_warn_s))
        self.clock_skew_suspect_s = max(self.clock_skew_warn_s, float(clock_skew_suspect_s))
        self.dedup_window = max(16, int(dedup_window))
        self.max_channels = max(16, int(max_channels))
        self._now = now_fn or time.time
        self._lock = threading.Lock()
        self._channels: OrderedDict[tuple[str, str], _ChannelState] = OrderedDict()
        self._device_stats: dict[str, dict] = {}

    def _stats_for(self, device: str) -> dict:
        return self._device_stats.setdefault(
            device,
            {
                "duplicates": 0,
                "out_of_order": 0,
                "late": 0,
                "max_clock_skew_s": 0.0,
                "clock_skew_warning": False,
            },
        )

    def inspect(self, samples: list[Sample]) -> QualityGuardResult:
        res = QualityGuardResult()
        if not samples:
            return res
        host_now = float(self._now())
        max_future_ts = host_now + self.clock_skew_suspect_s
        batch_occ: dict[tuple[str, str, int, int], int] = {}
        with self._lock:
            for s in samples:
                if not (math.isfinite(s.value) and math.isfinite(s.ts)):
                    continue
                dstat = self._stats_for(s.device)
                ch_key = (s.device, s.channel)
                ch_state = self._channels.get(ch_key)
                if ch_state is None:
                    if len(self._channels) >= self.max_channels:
                        self._channels.popitem(last=False)
                    ch_state = _ChannelState(self.dedup_window)
                    self._channels[ch_key] = ch_state
                else:
                    self._channels.move_to_end(ch_key)

                # 1. 重复样本检测（优先 seq 并兼容重启回绕；其次 source_ts；无两者时带批内序号防误杀稳态读数）
                if s.seq is not None:
                    if ch_state.last_seq is not None and ch_state.last_seq > 10 and s.seq <= 1:
                        ch_state.reset_dedup()
                    ch_state.last_seq = int(s.seq)
                    dedup_key = ("seq", int(s.seq))
                elif s.source_ts is not None and math.isfinite(s.source_ts):
                    dedup_key = ("stv", round(float(s.source_ts), 6), round(s.value, 9))
                else:
                    ts_k = round(s.ts, 6)
                    val_k = round(s.value, 9)
                    occ_key = (s.device, s.channel, ts_k, val_k)
                    occ = batch_occ.get(occ_key, 0)
                    batch_occ[occ_key] = occ + 1
                    dedup_key = ("tv", ts_k, val_k, occ)
                if ch_state.is_duplicate(dedup_key):
                    res.duplicate_count += 1
                    dstat["duplicates"] += 1
                    continue

                quality = s.quality
                # 2. 乱序与迟到窗口检测（钳位未来时间戳防止单点脏时间永久投毒 last_ts）
                capped_ts = min(float(s.ts), max_future_ts)
                if ch_state.last_ts is not None and s.ts < ch_state.last_ts:
                    res.out_of_order_count += 1
                    dstat["out_of_order"] += 1
                    lag = ch_state.last_ts - s.ts
                    if lag > self.out_of_order_window_s:
                        res.late_count += 1
                        dstat["late"] += 1
                        if quality != "bad":
                            quality = "stale"
                else:
                    ch_state.last_ts = max(ch_state.last_ts or capped_ts, capped_ts)

                # 3. 设备时钟偏差检测（对比设备 source_ts 与宿主机时钟）
                if s.source_ts is not None and math.isfinite(s.source_ts):
                    skew = abs(float(s.source_ts) - host_now)
                    if skew > res.max_clock_skew_s:
                        res.max_clock_skew_s = skew
                    if skew > dstat["max_clock_skew_s"]:
                        dstat["max_clock_skew_s"] = round(skew, 3)
                    if skew > self.clock_skew_warn_s:
                        res.clock_skew_warning = True
                        dstat["clock_skew_warning"] = True
                    if skew > self.clock_skew_suspect_s:
                        res.clock_skew_suspect = True
                        if quality == "good":
                            quality = "uncertain"
                        msg = (
                            f"设备 {s.device} 时钟偏差 {skew:.1f}s "
                            f"超过容差 {self.clock_skew_suspect_s:.0f}s"
                        )
                        if msg not in res.suspect_reasons:
                            res.suspect_reasons.append(msg)

                out_sample = (
                    Sample(
                        device=s.device,
                        channel=s.channel,
                        value=s.value,
                        ts=s.ts,
                        unit=s.unit,
                        quality=quality,
                        seq=s.seq,
                        source_ts=s.source_ts,
                    )
                    if quality != s.quality
                    else s
                )
                res.accepted.append(out_sample)
        return res

    def stats(self, device: str | None = None) -> dict:
        with self._lock:
            if device is not None:
                return dict(self._device_stats.get(device, {
                    "duplicates": 0,
                    "out_of_order": 0,
                    "late": 0,
                    "max_clock_skew_s": 0.0,
                    "clock_skew_warning": False,
                }))
            return {k: dict(v) for k, v in self._device_stats.items()}
