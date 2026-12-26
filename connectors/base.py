"""连接器抽象 — 协议优先 + 插件化。每个硬件协议一个插件, 按需安装。

ConnectorBase 与 DeviceDriver 同构 (open/poll/close)，poll 输出 Sample。
v4.9.0 扩展统一实时采集适配器契约：能力声明、配置校验、设备发现、
凭据引用解析（secret_ref -> secret_store）、扩展 Sample（unit/quality/seq/source_ts）
与健康诊断快照；保持所有既有连接器向后兼容。
"""
from __future__ import annotations

import abc
import logging
import math
import time
from dataclasses import dataclass

from connectors.contract import CONTRACT_VERSION, AdapterCapabilities
from core.devices.driver import Sample

logger = logging.getLogger(__name__)


class ConnectorError(Exception):
    pass


@dataclass(frozen=True)
class PluginInfo:
    name: str
    category: str  # plc / iot / vision / cmm / gage / edge
    description: str
    available: bool
    create: callable
    capabilities: AdapterCapabilities = AdapterCapabilities()
    install_hint: str = ""


class ConnectorBase(abc.ABC):
    """连接器基类。config 为 dict(插件自定义), 名称标识数据源 topic。"""

    CONTRACT_VERSION: str = CONTRACT_VERSION
    CAPABILITIES: AdapterCapabilities = AdapterCapabilities()

    def __init__(self, name: str, config: dict | None = None):
        self.name = name
        self.config = dict(config or {})

    @classmethod
    def validate_config(cls, config: dict) -> list[str]:
        """校验配置字典，返回错误描述列表（空列表表示合法）。"""
        if not isinstance(config, dict):
            return ["config 必须为字典"]
        return []

    @classmethod
    def discover_endpoints(cls, timeout_s: float = 2.0) -> list[dict]:
        """可选设备/端点发现，不支持时返回空列表。"""
        _ = timeout_s
        return []

    @abc.abstractmethod
    def open(self) -> None: ...

    @abc.abstractmethod
    def poll(self) -> list[Sample]: ...

    def close(self) -> None:
        raise NotImplementedError

    def is_connected(self) -> bool:
        """返回当前连接是否处于活跃状态（供健康诊断和重连判定使用）。"""
        return True

    def diagnostics(self) -> dict:
        """返回无敏感信息的诊断快照。"""
        return {
            "name": self.name,
            "connected": bool(self.is_connected()),
            "contract_version": self.CONTRACT_VERSION,
            "capabilities": self.CAPABILITIES.as_dict(),
        }

    def resolve_secret(self, key: str, default: str = "") -> str:
        """安全读取连接器凭据：secret_refs[key]（限 conn_*）-> <key>_enc -> 旧明文回退。"""
        has_valid_ref = False
        refs = self.config.get("secret_refs")
        if isinstance(refs, dict):
            ref_name = str(refs.get(key) or "").strip()
            if ref_name:
                from config.settings import get_secret, is_secret_key
                if not (ref_name.startswith("conn_") and is_secret_key(ref_name)):
                    logger.warning("拒绝非法连接器凭据引用: %s", ref_name)
                    return default
                has_valid_ref = True
                val = str(get_secret(ref_name, "") or "")
                if val:
                    return val
                logger.warning("连接器凭据引用未解析到值: %s", ref_name)
        enc_val = self.config.get(f"{key}_enc")
        if isinstance(enc_val, str) and enc_val:
            try:
                from core.secret_store import decrypt_secret
                decrypted = decrypt_secret(enc_val)
                if decrypted:
                    return decrypted
            except Exception as exc:
                from connectors.sanitize import sanitize_error_text
                logger.warning("连接器密文凭据 %s 解密失败: %s", key, sanitize_error_text(exc))
                return default
        if has_valid_ref:
            # 显式配置了合法 secret_ref 但为空时，不回退到可能残留的旧明文
            return default
        plain = self.config.get(key)
        if isinstance(plain, str) and plain:
            return plain
        return default

    def _sample(
        self,
        channel: str,
        value: float,
        ts: float | None = None,
        *,
        unit: str = "",
        quality: str = "good",
        seq: int | None = None,
        source_ts: float | None = None,
    ) -> Sample:
        fval = float(value)
        fts = float(ts) if ts is not None else time.time()
        if not math.isfinite(fval):
            raise ValueError(f"非有限采样值被拒绝: {channel}={value!r}")
        if not math.isfinite(fts):
            raise ValueError(f"非有限时间戳被拒绝: {channel}={ts!r}")
        if source_ts is not None:
            fsrc = float(source_ts)
            if not math.isfinite(fsrc):
                raise ValueError(f"非有限源时间戳被拒绝: {channel}={source_ts!r}")
            source_ts = fsrc
        return Sample(
            self.name,
            channel,
            fval,
            fts,
            unit=str(unit or ""),
            quality=quality,
            seq=seq,
            source_ts=source_ts,
        )
