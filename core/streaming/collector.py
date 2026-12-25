"""采集编排 — 后台线程轮询 drivers → 总线发布 + SQLite 入库。

单线程串行轮询所有驱动（每驱动错误隔离），poll_interval 控制延迟上限；
验收: 设备→存储延迟 <500ms（Mock 高频下实测通常 <100ms）。
"""
import contextlib
import math
import threading
import time
import logging

from connectors.contract import ResourceLimits
from connectors.sanitize import sanitize_error_text
from core.devices.driver import DeviceDriver
from core.storage.timeseries import StreamingStatus, TimeseriesStore
from core.streaming.bus import StreamBus

logger = logging.getLogger(__name__)


class IngestRunner:
    def __init__(self, bus: StreamBus, store: TimeseriesStore,
                 drivers: list[DeviceDriver], poll_interval: float = 0.05,
                 raw_retention_s: float | None = None,
                 rollup_retention_s: float | None = None,
                 maintain_interval_s: float = 300.0, health=None,
                 auto_reconnect: bool = True, event_sink=None,
                 offline_buffer=None, quality_guard=None,
                 mapping_templates: dict | None = None,
                 driver_mappings: dict[str, str] | None = None,
                 resource_limits: ResourceLimits | None = None,
                 replay_batch_size: int = 500):
        self.bus = bus
        self.store = store
        self.drivers = drivers
        self.poll_interval = poll_interval
        self.raw_retention_s = raw_retention_s
        self.rollup_retention_s = rollup_retention_s
        self.maintain_interval_s = max(1.0, float(maintain_interval_s))
        self.health = health                 # connectors.health.HealthRegistry | None
        self.auto_reconnect = auto_reconnect
        self.event_sink = event_sink         # Callable[[list[MeasurementEvent]], None] | None
        self.offline_buffer = offline_buffer  # core.streaming.offline_buffer.OfflineBuffer | None
        self.quality_guard = quality_guard    # core.streaming.quality_guard.StreamQualityGuard | None
        self.mapping_templates = dict(mapping_templates or {})
        self.driver_mappings = dict(driver_mappings or {})
        self.resource_limits = resource_limits or ResourceLimits()
        self.replay_batch_size = max(1, int(replay_batch_size))
        self.status = StreamingStatus()
        self.last_maintenance: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_maintain = 0.0
        self._rate_dropped: dict[str, int] = {}
        self._driver_locks_guard = threading.Lock()
        self._driver_locks: dict[str, threading.Lock] = {}
        # 下游存储故障退避与上游驱动健康解耦，避免数据库短暂锁表触发驱动重连停采
        self._store_fail_count: dict[str, int] = {}
        self._store_backoff_until: dict[str, float] = {}

    def _lock_for(self, name: str) -> threading.Lock:
        with self._driver_locks_guard:
            lk = self._driver_locks.get(name)
            if lk is None:
                lk = threading.Lock()
                self._driver_locks[name] = lk
            return lk

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        for d in self.drivers:
            name = self._driver_name(d)
            try:
                d.open()
                if self.health is not None:
                    self.health.register(name)
            except Exception as exc:
                logger.warning("driver open failed: %s (%s)", name, sanitize_error_text(exc))
                if self.health is not None:
                    self.health.mark_error(name, "open 失败")
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="ingest-runner")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3)
        if self._thread and self._thread.is_alive():
            logger.warning("ingest-runner thread still alive after stop timeout; skip driver close")
            return
        for d in self.drivers:
            name = self._driver_name(d)
            try:
                d.close()
            except Exception:
                logger.exception("driver close failed: %s", name)
            if self.health is not None:
                self.health.mark_stopped(name)

    @staticmethod
    def _driver_name(driver) -> str:
        return str(getattr(driver, "name", None) or driver.__class__.__name__)

    def reconnect(self, name: str) -> bool:
        """手动重连（连接器健康页按钮）— 持单驱动锁重开并复位退避与 last_error。"""
        driver = next((d for d in self.drivers if self._driver_name(d) == name), None)
        if driver is None:
            return False
        with self._lock_for(name):
            if self.health is not None:
                self.health.reset(name)
            try:
                with contextlib.suppress(Exception):
                    driver.close()
                driver.open()
            except Exception as e:
                if self.health is not None:
                    self.health.mark_error(name, f"手动重连失败: {sanitize_error_text(e)}")
                return False
        return True

    def is_running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def _mark_store_failure(self, name: str, err_detail: str) -> None:
        fails = self._store_fail_count.get(name, 0) + 1
        self._store_fail_count[name] = fails
        delay = min(10.0, 0.05 * (2 ** (fails - 1)))
        self._store_backoff_until[name] = time.time() + delay
        if self.health is not None:
            self.health.update_extra(name, store_error=err_detail, store_degraded=True)

    def _clear_store_failure(self, name: str) -> None:
        if name in self._store_fail_count or name in self._store_backoff_until:
            self._store_fail_count.pop(name, None)
            self._store_backoff_until.pop(name, None)
            if self.health is not None:
                self.health.update_extra(name, store_error="", store_degraded=False)

    def _deliver_samples(
        self,
        driver,
        name: str,
        samples: list,
        *,
        meta_by_ch: dict[str, dict] | None = None,
        guard_res=None,
    ) -> tuple[bool, str]:
        if not samples:
            return True, ""
        try:
            self.store.insert_samples(samples)
        except Exception as e:
            return False, sanitize_error_text(e)
        # 仅在存储写入成功后才广播/汇报/发测量事件，防止下游重复见点
        with contextlib.suppress(Exception):
            self.bus.publish(name, samples)
        with contextlib.suppress(Exception):
            self.status.report(samples)
        self._emit_measurement_events(
            driver, samples, meta_by_ch=meta_by_ch, guard_res=guard_res)
        return True, ""

    def _loop(self) -> None:
        while not self._stop.is_set():
            started = time.time()
            for d in self.drivers:
                name = self._driver_name(d)
                with self._lock_for(name):
                    if self.health is not None:
                        self.health.register(name)
                        if not self.health.should_poll(name):
                            continue          # 退避窗口内跳过（v3.8.0-⑦）
                        if not self._maybe_reconnect(d, name):
                            continue
                    try:
                        samples = d.poll()
                    except Exception as e:
                        detail = sanitize_error_text(e)
                        logger.warning("driver poll failed: %s (%s)", name, detail)
                        if self.health is not None:
                            self.health.mark_error(name, "poll 异常")
                            self.health.update_extra(name, last_error_detail=detail)
                        continue
                try:
                    clean_samples = [
                        s for s in (samples or [])
                        if isinstance(s.value, (int, float))
                        and not isinstance(s.value, bool)
                        and isinstance(s.ts, (int, float))
                        and not isinstance(s.ts, bool)
                        and math.isfinite(s.value) and math.isfinite(s.ts)
                    ]
                    dropped_nonfinite = len(samples or []) - len(clean_samples)
                    if dropped_nonfinite > 0:
                        logger.warning(
                            "driver %s dropped %d non-finite samples", name, dropped_nonfinite)
                    max_batch = self.resource_limits.max_samples_per_poll
                    if len(clean_samples) > max_batch:
                        excess = len(clean_samples) - max_batch
                        self._rate_dropped[name] = self._rate_dropped.get(name, 0) + excess
                        clean_samples = clean_samples[:max_batch]
                    # 先经质量护栏去重/检测，再做映射避免被丢弃的脏点污染元数据
                    guard_res = None
                    if self.quality_guard is not None and clean_samples:
                        guard_res = self.quality_guard.inspect(clean_samples)
                        clean_samples = guard_res.accepted
                    meta_by_ch: dict[str, dict] = {}
                    mapped_samples = self._apply_mapping(name, clean_samples, meta_by_ch)
                except Exception as e:
                    detail = sanitize_error_text(e)
                    logger.warning("driver sample pipeline failed: %s (%s)", name, detail)
                    if self.health is not None:
                        self.health.mark_error(name, "样本处理异常")
                        self.health.update_extra(name, last_error_detail=detail)
                    continue

                now_ts = time.time()
                store_in_backoff = now_ts < self._store_backoff_until.get(name, 0.0)
                if store_in_backoff and self.offline_buffer is not None:
                    if mapped_samples:
                        with contextlib.suppress(Exception):
                            self.offline_buffer.enqueue(mapped_samples, meta_by_ch=meta_by_ch)
                    if self.health is not None:
                        self._sync_health_extra(name, d)
                    continue

                replayed_n, replay_ok = self._replay_offline_buffer(d, name)
                if not replay_ok and self.offline_buffer is not None:
                    if mapped_samples:
                        with contextlib.suppress(Exception):
                            self.offline_buffer.enqueue(mapped_samples, meta_by_ch=meta_by_ch)
                    if self.health is not None:
                        self._sync_health_extra(name, d)
                    continue

                delivered_live = 0
                if mapped_samples:
                    ok, err_detail = self._deliver_samples(
                        d, name, mapped_samples, meta_by_ch=meta_by_ch, guard_res=guard_res)
                    if not ok:
                        logger.warning("driver ingest sink failed: %s (%s)", name, err_detail)
                        if self.offline_buffer is not None:
                            with contextlib.suppress(Exception):
                                self.offline_buffer.enqueue(mapped_samples, meta_by_ch=meta_by_ch)
                            self._mark_store_failure(name, err_detail)
                            if self.health is not None:
                                self._sync_health_extra(name, d)
                            continue
                        if self.health is not None:
                            self.health.mark_error(name, f"入库异常: {err_detail}")
                            self._sync_health_extra(name, d)
                        continue
                    delivered_live = len(mapped_samples)
                    self._clear_store_failure(name)

                if self.health is not None:
                    self.health.mark_ok(name, delivered_live + replayed_n)
                    self._sync_health_extra(name, d)
            self._maybe_maintain(started)
            interval = self.poll_interval - (time.time() - started)
            if interval > 0:
                self._stop.wait(interval)

    def _apply_mapping(self, driver_name: str, samples: list,
                       meta_by_ch: dict[str, dict]) -> list:
        if not samples or not self.mapping_templates:
            return samples
        mid = self.driver_mappings.get(driver_name, "")
        tpl = self.mapping_templates.get(mid) or self.mapping_templates.get("default")
        if tpl is None:
            return samples
        out = []
        for s in samples:
            mapped, meta = tpl.apply_sample(s)
            out.append(mapped)
            existing = meta_by_ch.get(mapped.channel)
            if existing is None:
                meta_by_ch[mapped.channel] = dict(meta)
            elif meta.get("suspect_reason") and not existing.get("suspect_reason"):
                existing["suspect_reason"] = meta["suspect_reason"]
        return out

    def _replay_offline_buffer(self, driver, device_name: str) -> tuple[int, bool]:
        """恢复后按 batch_size 限速回放断网缓冲样本，两阶段 peek/ack 防丢失。"""
        if self.offline_buffer is None:
            return 0, True
        try:
            if hasattr(self.offline_buffer, "peek_batch_with_meta"):
                ids, buffered, meta_by_ch = self.offline_buffer.peek_batch_with_meta(
                    limit=self.replay_batch_size, device=device_name)
            else:
                ids, buffered = self.offline_buffer.peek_batch(
                    limit=self.replay_batch_size, device=device_name)
                meta_by_ch = {}
        except Exception:
            logger.exception("offline buffer peek failed: %s", device_name)
            return 0, True
        if not buffered:
            return 0, True
        ok, err_detail = self._deliver_samples(
            driver, device_name, buffered, meta_by_ch=meta_by_ch)
        if not ok:
            self._mark_store_failure(device_name, err_detail)
            return 0, False
        self._clear_store_failure(device_name)
        try:
            self.offline_buffer.ack_batch(ids)
        except Exception as exc:
            logger.warning(
                "offline buffer ack failed after delivery: %s (%s)",
                device_name, sanitize_error_text(exc),
            )
        return len(buffered), True

    def _sync_health_extra(self, name: str, driver) -> None:
        if self.health is None:
            return
        extra: dict = {}
        is_conn = getattr(driver, "is_connected", None)
        if callable(is_conn):
            with contextlib.suppress(Exception):
                extra["connected"] = bool(is_conn())
        if name in self._rate_dropped:
            extra["rate_dropped"] = self._rate_dropped[name]
        if self.quality_guard is not None:
            qstats = self.quality_guard.stats(name)
            extra.update(qstats)
        if self.offline_buffer is not None:
            bstats = self.offline_buffer.stats(name)
            extra["buffered_records"] = bstats["buffered_records"]
            extra["dropped_records"] = bstats["dropped_records"]
        if extra:
            self.health.update_extra(name, **extra)

    def _emit_measurement_events(self, driver, samples, *,
                                 meta_by_ch: dict[str, dict] | None = None,
                                 guard_res=None) -> None:
        """把一轮 poll 样本转为批量 MeasurementEvent（O(通道数)）并交给 sink。

        sink 异常不阻断采集主链路；事件仅存摘要与 raw_ref，不复制原始数据。
        """
        if self.event_sink is None or not samples:
            return
        try:
            from core.measurement_event import MeasurementEvent

            name = self._driver_name(driver)
            meta_map = meta_by_ch or {}
            by_ch: dict[str, list] = {}
            for s in samples:
                by_ch.setdefault(s.channel, []).append(s)
            events: list[MeasurementEvent] = []
            for ch, ch_samples in by_ch.items():
                meta = meta_map.get(ch, {})
                reasons: list[str] = []
                if meta.get("suspect_reason"):
                    reasons.append(str(meta["suspect_reason"]))
                if guard_res is not None and guard_res.clock_skew_suspect:
                    reasons.extend(guard_res.suspect_reasons)
                if any(s.quality in ("uncertain", "bad", "stale") for s in ch_samples) and not reasons:
                    reasons.append("包含非 good 质量标记样本")
                validity = "suspect" if reasons else "valid"
                ev = MeasurementEvent.from_samples(
                    ch_samples,
                    source_kind="connector",
                    source_id=name,
                    source_name=name,
                    characteristic_id=str(meta.get("characteristic_id") or ""),
                    lot_id=str(meta.get("lot_id") or ""),
                    shift=str(meta.get("shift") or ""),
                    validity=validity,
                    validity_reason="; ".join(dict.fromkeys(reasons)) if reasons else "",
                )
                if guard_res is not None and guard_res.max_clock_skew_s > ev.clock_skew_s:
                    ev.clock_skew_s = round(float(guard_res.max_clock_skew_s), 3)
                events.append(ev)
            if events:
                self.event_sink(events)
        except Exception:  # 事件旁路失败不得影响采集/入库主链路
            logger.exception("measurement event sink failed: %s",
                             self._driver_name(driver))

    def _maybe_reconnect(self, driver, name: str) -> bool:
        """退避到期后的自动重连 — 仅在上一轮失败且未恢复时执行。

        返回是否可以继续轮询该驱动（重连失败 → False，等下一个退避窗口）。
        """
        if not self.auto_reconnect or self.health is None:
            return True
        state = self.health.get(name)
        if state is None or not state.last_error:
            return True
        with contextlib.suppress(Exception):
            driver.close()
        try:
            driver.open()
        except Exception as e:
            msg = sanitize_error_text(e)
            logger.warning("auto reconnect failed: %s (%s)", name, msg)
            self.health.mark_error(name, f"自动重连失败: {msg}")
            return False
        return True

    def _maybe_maintain(self, now: float) -> None:
        """周期降采样 + 保留期清理（v3.8.0-⑥）；未配置保留期时跳过。"""
        if self.raw_retention_s is None and self.rollup_retention_s is None:
            return
        if now - self._last_maintain < self.maintain_interval_s:
            return
        self._last_maintain = now
        try:
            self.last_maintenance = self.store.maintain(
                self.raw_retention_s, self.rollup_retention_s, now=now)
        except Exception:
            logger.exception("timeseries maintenance failed")
