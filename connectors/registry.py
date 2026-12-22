"""数据连接器注册表 — 扫描 connectors/plugins/*.py 并探测可用性。"""

import importlib
import logging
from pathlib import Path

from connectors.base import PluginInfo
from connectors.contract import AdapterCapabilities
from connectors.plugins import PLUGIN_MODULES

logger = logging.getLogger(__name__)

PLUGINS_DIR = Path(__file__).parent / "plugins"
_CACHE: dict[str, PluginInfo] | None = None


def discover(refresh: bool = False) -> dict[str, PluginInfo]:
    """返回 {插件名: PluginInfo}。可选库缺失 → available=False 但不报错。"""
    global _CACHE
    if _CACHE is not None and not refresh:
        return _CACHE
    infos = {}
    for stem in _candidate_stems():
        mod_name = f"connectors.plugins.{stem}"
        meta = _load_meta(mod_name)
        if meta is None:
            continue
        infos[meta.name] = meta
    _CACHE = infos
    return infos


def _candidate_stems() -> list[str]:
    """插件模块名候选（去重保序）。

    源码运行：扫描 ``connectors/plugins/*.py``；冻结打包：源码不在磁盘上，
    回退到 ``PLUGIN_MODULES`` 静态清单（构建时经 --collect-submodules 收集，
    模块本身可导入）。两者并集保证任一形态下插件都可被发现。
    """
    stems: list[str] = []
    for path in sorted(PLUGINS_DIR.glob("*.py")):
        if path.name.startswith("_"):
            continue
        if path.stem not in stems:
            stems.append(path.stem)
    for stem in PLUGIN_MODULES:
        if stem not in stems:
            stems.append(str(stem))
    return stems


def _load_meta(mod_name: str) -> PluginInfo | None:
    try:
        mod = importlib.import_module(mod_name)
    except Exception as e:
        logger.warning("connector plugin %s failed to load: %s", mod_name, e)
        return None
    doc = getattr(mod, "PLUGIN", None)
    connector_cls = getattr(mod, "Connector", None)
    if not doc or connector_cls is None:
        return None
    caps = getattr(connector_cls, "CAPABILITIES", None)
    if not isinstance(caps, AdapterCapabilities):
        caps = AdapterCapabilities()
    install_hint = str(doc.get("install_hint") or caps.install_hint or "").strip()
    return PluginInfo(
        name=doc.get("name", mod_name.rsplit(".", 1)[-1]),
        category=doc.get("category", "other"),
        description=doc.get("description", ""),
        available=bool(getattr(connector_cls, "AVAILABLE", True)),
        create=connector_cls,
        capabilities=caps,
        install_hint=install_hint,
    )


def create_connector(plugin_name: str, config: dict | None = None):
    """按插件名实例化; 库缺失则抛带安装提示的 ImportError。"""
    info = discover().get(plugin_name)
    if info is None:
        raise ValueError(f"未知连接器插件: {plugin_name}")
    if not info.available:
        hint = f"（安装方式: {info.install_hint}）" if info.install_hint else ""
        raise ImportError(f"连接器插件 '{plugin_name}' 依赖库未安装{hint}")
    return info.create(config or {})


def validate_connector_config(plugin_name: str, config: dict | None = None) -> list[str]:
    """静态校验指定连接器插件的配置字典（不建立网络连接）。"""
    info = discover().get(plugin_name)
    if info is None:
        return [f"未知连接器插件: {plugin_name}"]
    validator = getattr(info.create, "validate_config", None)
    if callable(validator):
        return list(validator(config or {}))
    return []


def specs_from_settings(settings) -> list[dict]:
    """user_config.json 的 `connectors` 配置 → 规范化规格列表（v3.8.0-⑦）。

    支持两种写法:
        "connectors": ["modbus_tcp"]
        "connectors": [{"plugin": "mqtt_sub", "name": "line1",
                        "config": {"topic": "qa/line1"}}]
    """
    if not settings:
        return []
    if isinstance(settings, dict):
        settings = list(settings.values())
    specs: list[dict] = []
    for item in settings:
        if isinstance(item, str):
            specs.append({"plugin": item, "name": item, "config": {}})
            continue
        if not isinstance(item, dict):
            continue
        plugin = str(item.get("plugin") or item.get("type") or "").strip()
        if not plugin:
            continue
        config = item.get("config")
        config = dict(config) if isinstance(config, dict) else {}
        if isinstance(item.get("secret_refs"), dict) and item["secret_refs"]:
            config["secret_refs"] = dict(item["secret_refs"])
        name = str(item.get("name") or config.get("name") or plugin)
        spec = {
            "plugin": plugin,
            "name": name,
            "config": config,
            "enabled": bool(item.get("enabled", True)),
        }
        for extra_key in ("profile_id", "mapping_id", "resource_limits"):
            if extra_key in item and item[extra_key]:
                spec[extra_key] = item[extra_key]
        specs.append(spec)
    return [s for s in specs if s.get("enabled", True)]


def create_drivers(specs: list[dict]) -> tuple[list, list[tuple[str, str]]]:
    """规格 → 驱动实例。单项失败不影响其他数据源，返回 (drivers, errors)。"""
    drivers: list = []
    errors: list[tuple[str, str]] = []
    for spec in specs or []:
        name = str(spec.get("name") or spec.get("plugin") or "connector")
        try:
            config = dict(spec.get("config") or {})
            config.setdefault("name", name)
            drivers.append(create_connector(str(spec.get("plugin")), config))
        except Exception as e:
            from connectors.sanitize import sanitize_error_text
            msg = sanitize_error_text(e)
            logger.warning("connector %s 初始化失败: %s", name, msg)
            errors.append((name, msg))
    return drivers, errors
