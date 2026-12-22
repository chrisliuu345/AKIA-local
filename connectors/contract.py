"""统一实时采集适配器契约定义（v4.9.0 Phase 1，无 Qt 依赖）。

所有内置及第三方实时采集连接器共享此契约：
- 能力声明（AdapterCapabilities）
- 资源边界（ResourceLimits）
- 配置校验辅助（端口、超时、协议白名单、禁止 URL 明文凭据）
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from urllib.parse import urlparse

from connectors.sanitize import url_has_embedded_credentials

CONTRACT_VERSION = "1"


class ConfigValidationError(ValueError):
    """连接器配置校验失败（携带完整错误条目列表）。"""

    def __init__(self, errors: list[str]):
        self.errors = list(errors)
        super().__init__("; ".join(self.errors))


@dataclass(frozen=True)
class AdapterCapabilities:
    """适配器能力声明 — 供 UI、注册表与一致性工具读取。"""

    supports_discovery: bool = False
    supports_push: bool = False
    supports_auth: bool = False
    supports_tls: bool = False
    supports_source_ts: bool = False
    supports_quality: bool = True
    required_packages: tuple[str, ...] = ()
    install_hint: str = ""

    def as_dict(self) -> dict:
        data = asdict(self)
        data["required_packages"] = list(self.required_packages)
        return data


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
        return cls(
            max_samples_per_poll=int(
                data.get("max_samples_per_poll", defaults.max_samples_per_poll)
            ),
            max_queue_size=int(data.get("max_queue_size", defaults.max_queue_size)),
            max_line_bytes=int(data.get("max_line_bytes", defaults.max_line_bytes)),
            poll_interval_s=float(data.get("poll_interval_s", defaults.poll_interval_s)),
            offline_buffer_max_records=int(
                data.get("offline_buffer_max_records", defaults.offline_buffer_max_records)
            ),
            offline_buffer_max_bytes=int(
                data.get("offline_buffer_max_bytes", defaults.offline_buffer_max_bytes)
            ),
        )


def validate_port(value, field_name: str = "port") -> str | None:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return f"{field_name} 必须为整数"
    if not (1 <= port <= 65535):
        return f"{field_name} 超出合法范围 1..65535: {port}"
    return None


def validate_timeout(value, field_name: str = "timeout",
                     min_s: float = 0.1, max_s: float = 120.0) -> str | None:
    try:
        t = float(value)
    except (TypeError, ValueError):
        return f"{field_name} 必须为数字"
    if not (min_s <= t <= max_s):
        return f"{field_name} 超出范围 {min_s}..{max_s}s: {t}"
    return None


def validate_url(url: str, *, allowed_schemes: tuple[str, ...],
                 field_name: str = "url") -> list[str]:
    errors: list[str] = []
    text = str(url or "").strip()
    if not text:
        return [f"缺少 {field_name}"]
    if url_has_embedded_credentials(text):
        errors.append(f"{field_name} 禁止嵌入明文凭据，请使用 secret_ref")
    try:
        parsed = urlparse(text)
    except ValueError:
        return errors + [f"{field_name} 格式非法"]
    scheme = (parsed.scheme or "").lower()
    if scheme not in allowed_schemes:
        errors.append(f"{field_name} 仅允许协议 {list(allowed_schemes)}，收到 {scheme!r}")
    if not parsed.hostname:
        errors.append(f"{field_name} 缺少主机名")
    return errors
