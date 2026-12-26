"""无 Qt 实时采集运行时装配工厂（v4.9.1，单一档案源 + 0 值保留 + 失败回滚清理）。"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class StreamingRuntimeHandle:
    """采集运行时资源句柄，便于测试与宿主进程统一启停释放。"""

    health: Any
    runner: Any = None
    store: Any = None
    offline_buffer: Any = None
    started: bool = False

    def stop(self) -> None:
        if self.runner is not None:
            with contextlib.suppress(Exception):
                self.runner.stop()
        if self.offline_buffer is not None:
            with contextlib.suppress(Exception):
                self.offline_buffer.close()
        if self.store is not None:
            with contextlib.suppress(Exception):
                self.store.close()
        self.started = False


def _setting_or_default(get_setting_fn, key: str, default):
    val = get_setting_fn(key, None)
    if val is None or val == "":
        return default
    return val


def build_streaming_runtime(
    stream_bus,
    *,
    event_sink=None,
    start: bool = True,
) -> StreamingRuntimeHandle | None:
    """按连接配置档案构建并可选启动采集运行时（无 Qt 依赖）。

    - 仅以 ``load_profiles()`` 为单一来源；全部档案停用或显式清空时返回 ``None``，
      不会回退复活旧版 ``connectors`` 配置。
    - 数值配置按 ``val is None or val == ""`` 判断默认值，保留合法 ``0`` / ``0.0``。
    - 装配或启动中途异常时自动关闭已打开的 SQLite 句柄并停止线程。
    """
    from config.settings import get_setting
    from connectors.health import HealthRegistry
    from connectors.mapping import load_mapping_templates
    from connectors.profiles import load_profiles
    from connectors.registry import create_drivers, specs_from_settings
    from core.storage.timeseries import TimeseriesStore, default_store_path
    from core.streaming.collector import IngestRunner
    from core.streaming.limits import ResourceLimits
    from core.streaming.offline_buffer import OfflineBuffer
    from core.streaming.quality_guard import StreamQualityGuard

    enabled_profiles = [p for p in load_profiles() if p.enabled]
    if not enabled_profiles:
        return None
    specs = specs_from_settings([p.to_runtime_spec() for p in enabled_profiles])
    if not specs:
        return None

    drivers, errors = create_drivers(specs)
    health = HealthRegistry(
        base_backoff_s=float(_setting_or_default(get_setting, "connector_backoff_base_s", 1.0)),
        max_backoff_s=float(_setting_or_default(get_setting, "connector_backoff_max_s", 60.0)),
    )
    driver_mappings: dict[str, str] = {}
    for spec in specs:
        sname = str(spec.get("name"))
        health.register(sname, kind="connector")
        if spec.get("mapping_id"):
            driver_mappings[sname] = str(spec["mapping_id"])
    for name, message in errors:
        health.mark_error(name, f"初始化失败: {message}")
    if not drivers:
        return StreamingRuntimeHandle(health=health, started=False)

    store = None
    obuf = None
    runner = None
    try:
        raw_db_path = _setting_or_default(get_setting, "ts_db_path", "")
        db_path = Path(raw_db_path) if raw_db_path else default_store_path()
        store = TimeseriesStore(db_path)
        raw_days = float(_setting_or_default(get_setting, "ts_raw_retention_days", 0.0))
        rollup_days = float(_setting_or_default(get_setting, "ts_rollup_retention_days", 0.0))
        limits = ResourceLimits(
            offline_buffer_max_records=int(
                _setting_or_default(get_setting, "connector_buffer_max_records", 50_000)
            ),
            offline_buffer_max_bytes=int(
                _setting_or_default(get_setting, "connector_buffer_max_bytes", 32 * 1024 * 1024)
            ),
        )
        obuf = OfflineBuffer(
            db_path.parent / "offline_buffer.db",
            max_records=limits.offline_buffer_max_records,
            max_bytes=limits.offline_buffer_max_bytes,
        )
        guard = StreamQualityGuard(
            out_of_order_window_s=float(
                _setting_or_default(get_setting, "connector_ooo_window_s", 60.0)
            ),
            clock_skew_warn_s=float(
                _setting_or_default(get_setting, "connector_clock_skew_warn_s", 5.0)
            ),
        )
        runner = IngestRunner(
            stream_bus,
            store,
            drivers,
            raw_retention_s=(raw_days * 86400) if raw_days > 0 else None,
            rollup_retention_s=(rollup_days * 86400) if rollup_days > 0 else None,
            health=health,
            event_sink=event_sink,
            offline_buffer=obuf,
            quality_guard=guard,
            mapping_templates=load_mapping_templates(),
            driver_mappings=driver_mappings,
            resource_limits=limits,
        )
        if start:
            runner.start()
        return StreamingRuntimeHandle(
            health=health,
            runner=runner,
            store=store,
            offline_buffer=obuf,
            started=bool(start),
        )
    except Exception:
        if runner is not None:
            with contextlib.suppress(Exception):
                runner.stop()
        if obuf is not None:
            with contextlib.suppress(Exception):
                obuf.close()
        if store is not None:
            with contextlib.suppress(Exception):
                store.close()
        raise
