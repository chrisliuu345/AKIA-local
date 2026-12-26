"""长时间实时采集资源上限定义（下沉至 core/streaming 以避免 core ↔ connectors 循环依赖）。"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass


def _strict_int(value, field_name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 必须为整数（不得为 bool）")
    if isinstance(value, float):
        raise ValueError(f"{field_name} 必须为整数")
    if isinstance(value, int):
        return value
    try:
        text = str(value).strip()
        if not text:
            raise ValueError(f"{field_name} 必须为整数")
        return int(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须为整数: {value!r}") from exc


def _strict_float(value, field_name: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} 必须为有限数字（不得为 bool）")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} 必须为有限数字: {value!r}") from exc
    if not math.isfinite(num):
        raise ValueError(f"{field_name} 必须为有限数字: {value!r}")
    return num


@dataclass(frozen=True)
class ResourceLimits:
    """单数据源长时间采集资源上限。"""

    max_samples_per_poll: int = 2000
    max_queue_size: int = 4096
    max_line_bytes: int = 65_536
    poll_interval_s: float = 0.05
    offline_buffer_max_records: int = 50_000
    offline_buffer_max_bytes: int = 32 * 1024 * 1024

    def __post_init__(self) -> None:
        for fname in (
            "max_samples_per_poll",
            "max_queue_size",
            "max_line_bytes",
            "offline_buffer_max_records",
            "offline_buffer_max_bytes",
        ):
            val = getattr(self, fname)
            if isinstance(val, bool) or not isinstance(val, int):
                raise ValueError(f"{fname} 必须为整数（不得为 bool）")
        if (
            isinstance(self.poll_interval_s, bool)
            or not isinstance(self.poll_interval_s, (int, float))
            or not math.isfinite(self.poll_interval_s)
        ):
            raise ValueError("poll_interval_s 必须为有限数字")
        if self.max_samples_per_poll < 1:
            raise ValueError("max_samples_per_poll 必须 >= 1")
        if self.max_queue_size < 1:
            raise ValueError("max_queue_size 必须 >= 1")
        if self.max_line_bytes < 256:
            raise ValueError("max_line_bytes 必须 >= 256")
        if self.poll_interval_s <= 0:
            raise ValueError("poll_interval_s 必须 > 0")
        if self.offline_buffer_max_records < 1:
            raise ValueError("offline_buffer_max_records 必须 >= 1")
        if self.offline_buffer_max_bytes < 4096:
            raise ValueError("offline_buffer_max_bytes 必须 >= 4096")

    def as_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> ResourceLimits:
        if not isinstance(data, dict):
            return cls()
        defaults = cls()

        def _get_int(key: str, default: int) -> int:
            raw = data.get(key)
            return default if raw is None else _strict_int(raw, key)

        def _get_float(key: str, default: float) -> float:
            raw = data.get(key)
            return default if raw is None else _strict_float(raw, key)

        return cls(
            max_samples_per_poll=_get_int("max_samples_per_poll", defaults.max_samples_per_poll),
            max_queue_size=_get_int("max_queue_size", defaults.max_queue_size),
            max_line_bytes=_get_int("max_line_bytes", defaults.max_line_bytes),
            poll_interval_s=_get_float("poll_interval_s", defaults.poll_interval_s),
            offline_buffer_max_records=_get_int(
                "offline_buffer_max_records", defaults.offline_buffer_max_records
            ),
            offline_buffer_max_bytes=_get_int(
                "offline_buffer_max_bytes", defaults.offline_buffer_max_bytes
            ),
        )
