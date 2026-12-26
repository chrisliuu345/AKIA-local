"""连接配置档案（ConnectionProfile）与安全凭据引用管理（v4.9.0 Phase 1，无 Qt）。"""
from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from core.sanitize import sanitize_error_text, strip_secrets_from_config
from core.streaming.limits import ResourceLimits

logger = logging.getLogger(__name__)

PROFILE_SCHEMA_VERSION = "1"


def new_profile_id() -> str:
    return f"conn-{uuid.uuid4().hex[:8]}"


@dataclass
class ConnectionProfile:
    """持久化连接配置档案 — 凭据仅保存 secret_refs 引用名，不落盘明文。"""

    profile_id: str = field(default_factory=new_profile_id)
    plugin: str = ""
    name: str = ""
    enabled: bool = True
    config: dict = field(default_factory=dict)
    secret_refs: dict[str, str] = field(default_factory=dict)
    mapping_id: str = ""
    resource_limits: ResourceLimits = field(default_factory=ResourceLimits)
    notes: str = ""
    schema_version: str = PROFILE_SCHEMA_VERSION

    def __post_init__(self) -> None:
        self.profile_id = str(self.profile_id or "").strip() or new_profile_id()
        self.plugin = str(self.plugin or "").strip()
        self.name = str(self.name or self.plugin or self.profile_id).strip()
        self.enabled = bool(self.enabled)
        self.config = dict(self.config or {})
        self.secret_refs = {
            str(k): str(v) for k, v in (self.secret_refs or {}).items() if str(k) and str(v)
        }
        self.mapping_id = str(self.mapping_id or "").strip()
        if isinstance(self.resource_limits, dict):
            self.resource_limits = ResourceLimits.from_dict(self.resource_limits)
        self.notes = str(self.notes or "")

    def to_runtime_spec(self) -> dict:
        """转换为 connectors.registry.create_drivers 兼容规格字典。"""
        cfg = dict(self.config)
        # 强制单一事实源：运行时 config["name"] 必须与 profile.name 一致
        cfg["name"] = self.name
        if self.secret_refs:
            cfg["secret_refs"] = dict(self.secret_refs)
        return {
            "profile_id": self.profile_id,
            "plugin": self.plugin,
            "name": self.name,
            "enabled": self.enabled,
            "config": cfg,
            "mapping_id": self.mapping_id,
            "resource_limits": self.resource_limits.as_dict(),
        }

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "profile_id": self.profile_id,
            "plugin": self.plugin,
            "name": self.name,
            "enabled": self.enabled,
            "config": dict(self.config),
            "secret_refs": dict(self.secret_refs),
            "mapping_id": self.mapping_id,
            "resource_limits": self.resource_limits.as_dict(),
            "notes": self.notes,
        }

    def export_sanitized(self) -> dict:
        """导出可分享的脱敏连接模板（剔除明文/密文凭据，仅保留 secret_refs 占位）。"""
        data = self.to_dict()
        data["config"] = strip_secrets_from_config(data["config"])
        return data

    @classmethod
    def from_dict(cls, data: dict) -> ConnectionProfile:
        if not isinstance(data, dict):
            raise ValueError("ConnectionProfile 数据必须为字典")
        raw_cfg = data.get("config")
        cfg = dict(raw_cfg) if isinstance(raw_cfg, dict) else {}
        return cls(
            profile_id=str(data.get("profile_id") or ""),
            plugin=str(data.get("plugin") or data.get("type") or ""),
            name=str(data.get("name") or cfg.get("name") or ""),
            enabled=bool(data.get("enabled", True)),
            config=cfg,
            secret_refs=dict(data.get("secret_refs") or {}),
            mapping_id=str(data.get("mapping_id") or ""),
            resource_limits=ResourceLimits.from_dict(data.get("resource_limits")),
            notes=str(data.get("notes") or ""),
            schema_version=str(data.get("schema_version") or PROFILE_SCHEMA_VERSION),
        )


def secret_ref_key(profile_id: str, field_name: str) -> str:
    """生成写入 config.settings 密钥库的规范键名（后缀满足 is_secret_key）。"""
    safe_pid = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in profile_id)
    safe_field = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in field_name)
    return f"conn_{safe_pid}_{safe_field}_secret"


def store_profile_secret(profile: ConnectionProfile, field_name: str,
                         secret_value: str | None) -> str | None:
    """将连接器凭据写入加密密钥库并在档案中记录 secret_refs。

    ``secret_value`` 为 None 或空串时删除该密钥引用并清理 config 残留；
    强制校验引用名归属当前 profile_id 且满足 is_secret_key，防止跨档案覆写或明文落盘。
    """
    from config.settings import is_secret_key, save_config

    safe_pid = "".join(ch if ch.isalnum() or ch in ("_", "-") else "_" for ch in profile.profile_id)
    prefix = f"conn_{safe_pid}_"
    existing_ref = str(profile.secret_refs.get(field_name) or "").strip()
    if existing_ref.startswith(prefix) and is_secret_key(existing_ref):
        ref = existing_ref
    else:
        ref = secret_ref_key(profile.profile_id, field_name)
    profile.config.pop(field_name, None)
    profile.config.pop(f"{field_name}_enc", None)
    if not secret_value:
        save_config({ref: None})
        profile.secret_refs.pop(field_name, None)
        return None
    save_config({ref: str(secret_value)})
    profile.secret_refs[field_name] = ref
    return ref


def load_profiles() -> list[ConnectionProfile]:
    """从 user_config.json 读取连接配置档案。

    仅当 ``connector_profiles`` 缺失（``None``）时回退兼容旧 ``connectors`` 配置；
    显式保存空列表 ``[]`` 表示清空档案，不得复活旧连接器。
    """
    from config.settings import get_setting

    raw_profiles = get_setting("connector_profiles", None)
    if isinstance(raw_profiles, list):
        out: list[ConnectionProfile] = []
        for item in raw_profiles:
            if not isinstance(item, dict):
                continue
            try:
                prof = ConnectionProfile.from_dict(item)
                if prof.plugin:
                    out.append(prof)
            except Exception as exc:
                logger.warning("忽略损坏的连接档案: %s", sanitize_error_text(exc))
        return out
    # 仅在未迁移（raw_profiles is None）时回退兼容旧版 connectors 配置
    legacy = get_setting("connectors", []) or []
    if isinstance(legacy, dict):
        legacy = list(legacy.values())
    result: list[ConnectionProfile] = []
    for item in legacy:
        if isinstance(item, str) and item.strip():
            result.append(ConnectionProfile(plugin=item.strip(), name=item.strip()))
        elif isinstance(item, dict):
            plugin = str(item.get("plugin") or item.get("type") or "").strip()
            if not plugin:
                continue
            try:
                result.append(ConnectionProfile.from_dict(item))
            except Exception as exc:
                logger.warning("忽略损坏的旧版连接器配置: %s", sanitize_error_text(exc))
    return result


def save_profiles(profiles: list[ConnectionProfile]) -> None:
    """原子保存连接配置档案至 user_config.json（嵌套敏感键自动加密）。"""
    from config.settings import save_config

    payload = [p.to_dict() for p in profiles]
    save_config({"connector_profiles": payload})


def export_profiles_template(profiles: list[ConnectionProfile], path: str | Path) -> Path:
    """导出脱敏连接档案模板文件。"""
    from core.atomic_io import atomic_write_text

    target = Path(path)
    doc = {
        "schema_version": PROFILE_SCHEMA_VERSION,
        "profiles": [p.export_sanitized() for p in profiles],
    }
    atomic_write_text(str(target), json.dumps(doc, indent=2, ensure_ascii=False))
    return target
