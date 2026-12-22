"""实时采集数据映射模板（通道 → 质量特性 / 批次 / 班次 / 缩放与单位换算，无 Qt）。"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

from core.devices.driver import Sample

MAPPING_SCHEMA_VERSION = "1"


@dataclass
class ChannelRule:
    """单条通道映射规则。"""

    device: str = "*"                 # 精确设备名或 "*" 通配
    channel: str = ""                 # 通道名
    characteristic_id: str = ""       # 绑定的 v4.8.0 QualityCharacteristic ID
    lot_id: str = ""                  # 静态批次号（空则回退模板默认值或运行时上下文）
    shift: str = ""                   # 静态班次（空则回退模板默认值或产线班次）
    scale: float = 1.0                # 线性缩放 y = value * scale + offset
    offset: float = 0.0
    source_unit: str = ""
    target_unit: str = ""
    min_valid: float | None = None    # 物理量程下限（越界标 uncertain，不改写原始值）
    max_valid: float | None = None    # 物理量程上限

    def matches(self, device: str, channel: str) -> bool:
        dev_ok = self.device in ("", "*", device)
        ch_ok = self.channel in ("", "*", channel)
        return dev_ok and ch_ok

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> ChannelRule:
        if not isinstance(data, dict):
            raise ValueError("ChannelRule 必须为字典")
        min_v = data.get("min_valid")
        max_v = data.get("max_valid")
        return cls(
            device=str(data.get("device") or "*"),
            channel=str(data.get("channel") or ""),
            characteristic_id=str(data.get("characteristic_id") or ""),
            lot_id=str(data.get("lot_id") or ""),
            shift=str(data.get("shift") or ""),
            scale=float(data.get("scale", 1.0)),
            offset=float(data.get("offset", 0.0)),
            source_unit=str(data.get("source_unit") or ""),
            target_unit=str(data.get("target_unit") or ""),
            min_valid=None if min_v is None else float(min_v),
            max_valid=None if max_v is None else float(max_v),
        )


@dataclass
class ChannelMappingTemplate:
    """可复用的通道映射模板 — 绑定到 ConnectionProfile.mapping_id。"""

    mapping_id: str = "default"
    name: str = "默认映射模板"
    rules: list[ChannelRule] = field(default_factory=list)
    default_lot_id: str = ""
    default_shift: str = ""
    schema_version: str = MAPPING_SCHEMA_VERSION

    def match_rule(self, device: str, channel: str) -> ChannelRule | None:
        # 精确匹配优先于通配符匹配
        best: ChannelRule | None = None
        best_score = -1
        for rule in self.rules:
            if not rule.matches(device, channel):
                continue
            score = (2 if rule.device == device else 0) + (2 if rule.channel == channel else 0)
            if score > best_score:
                best = rule
                best_score = score
        return best

    def apply_sample(self, sample: Sample) -> tuple[Sample, dict]:
        """应用缩放、单位和量程校验，返回 (新 Sample, 绑定元数据)。"""
        rule = self.match_rule(sample.device, sample.channel)
        if rule is None:
            return sample, {
                "characteristic_id": "",
                "lot_id": self.default_lot_id,
                "shift": self.default_shift,
                "suspect_reason": "",
            }
        scaled = sample.value * rule.scale + rule.offset
        unit = rule.target_unit or sample.unit or rule.source_unit
        quality = sample.quality
        suspect_reason = ""
        if not math.isfinite(scaled):
            scaled = sample.value
            quality = "uncertain"
            suspect_reason = "缩放换算溢出非有限值，已回退原值并标为 uncertain"
        elif rule.min_valid is not None and scaled < rule.min_valid:
            quality = "uncertain"
            suspect_reason = f"测点 {scaled:g} 低于量程下限 {rule.min_valid:g}"
        elif rule.max_valid is not None and scaled > rule.max_valid:
            quality = "uncertain"
            suspect_reason = f"测点 {scaled:g} 高于量程上限 {rule.max_valid:g}"
        mapped = Sample(
            device=sample.device,
            channel=sample.channel,
            value=scaled,
            ts=sample.ts,
            unit=unit,
            quality=quality,
            seq=sample.seq,
            source_ts=sample.source_ts,
        )
        return mapped, {
            "characteristic_id": rule.characteristic_id,
            "lot_id": rule.lot_id or self.default_lot_id,
            "shift": rule.shift or self.default_shift,
            "suspect_reason": suspect_reason,
        }

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "mapping_id": self.mapping_id,
            "name": self.name,
            "default_lot_id": self.default_lot_id,
            "default_shift": self.default_shift,
            "rules": [r.to_dict() for r in self.rules],
        }

    @classmethod
    def from_dict(cls, data: dict) -> ChannelMappingTemplate:
        if not isinstance(data, dict):
            raise ValueError("ChannelMappingTemplate 必须为字典")
        rules = [
            ChannelRule.from_dict(r)
            for r in (data.get("rules") or [])
            if isinstance(r, dict)
        ]
        return cls(
            mapping_id=str(data.get("mapping_id") or "default"),
            name=str(data.get("name") or "默认映射模板"),
            rules=rules,
            default_lot_id=str(data.get("default_lot_id") or ""),
            default_shift=str(data.get("default_shift") or ""),
            schema_version=str(data.get("schema_version") or MAPPING_SCHEMA_VERSION),
        )


def load_mapping_templates() -> dict[str, ChannelMappingTemplate]:
    from config.settings import get_setting

    raw = get_setting("connector_mappings", []) or []
    out: dict[str, ChannelMappingTemplate] = {}
    if isinstance(raw, dict):
        items = list(raw.values())
    else:
        items = list(raw) if isinstance(raw, list) else []
    for item in items:
        if isinstance(item, dict):
            tpl = ChannelMappingTemplate.from_dict(item)
            out[tpl.mapping_id] = tpl
    return out


def save_mapping_templates(templates: dict[str, ChannelMappingTemplate] | list[ChannelMappingTemplate]) -> None:
    from config.settings import save_config

    items = list(templates.values()) if isinstance(templates, dict) else list(templates)
    save_config({"connector_mappings": [t.to_dict() for t in items]})
