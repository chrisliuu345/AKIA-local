"""质量特性量具门禁（v4.8.0）— 评估量具结论是否允许能力/SPC 结论作为放行依据。

设计不变量:
1. 纯计算模块，无 Qt、无 ui 依赖（core 分层守卫）；
2. 绝不改写任何既有统计计算数值（Cp/Cpk/Pp/Ppk/控制限等）；
3. 量具未达阈值时，能力/SPC 结论仍可复核展示，但 ``release_eligible=False``，
   并在 ``degraded_reasons`` 中写明全部降级依据，供凭证、账本与报告留痕；
4. 阈值从 ``config.settings`` 读取并支持覆盖，默认 ``require_msa_for_release=False``，
   不破坏既有无 MSA 的离线工作流。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from core.time_utils import now_iso

GATE_STATUSES = ("pass", "marginal", "degraded", "unverified")
RELEASE_BASIS_ALLOWED = "release_allowed"
RELEASE_BASIS_REVIEW_ONLY = "review_only"

_REJECTED_MSA_STATUSES = frozenset({
    "unacceptable", "fail", "failed", "reject", "rejected", "不合格", "不可接受",
})
_MARGINAL_MSA_STATUSES = frozenset({
    "marginal", "conditional", "warning", "边缘", "条件接受", "有条件接受",
})


def _to_pct(value: float | None) -> float | None:
    """将比率（0~1）或百分数（0~100）统一为百分数。"""
    if value is None:
        return None
    number = float(value)
    if not math.isfinite(number):
        return None
    return number * 100.0 if 0.0 <= number <= 1.0 else number


def _clean_float(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clean_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class GaugeGateConfig:
    """量具门禁阈值配置（百分数口径：10.0 表示 10%）。"""

    grr_acceptable_pct: float = 10.0
    grr_release_max_pct: float = 30.0
    ndc_min: int = 5
    require_msa_for_release: bool = False
    block_on_online_drift: bool = True

    def __post_init__(self) -> None:
        if self.grr_acceptable_pct <= 0 or self.grr_release_max_pct <= 0:
            raise ValueError("GR&R 阈值必须为正数")
        if self.grr_acceptable_pct > self.grr_release_max_pct:
            raise ValueError("GR&R 合格上限不能大于放行上限")
        if self.ndc_min < 1:
            raise ValueError("ndc 最低阈值必须 ≥ 1")

    def to_dict(self) -> dict[str, Any]:
        return {
            "grr_acceptable_pct": round(float(self.grr_acceptable_pct), 4),
            "grr_release_max_pct": round(float(self.grr_release_max_pct), 4),
            "ndc_min": int(self.ndc_min),
            "require_msa_for_release": bool(self.require_msa_for_release),
            "block_on_online_drift": bool(self.block_on_online_drift),
        }


def load_gauge_gate_config() -> GaugeGateConfig:
    """从全局配置读取量具门禁阈值。"""
    from config import settings

    acceptable = _to_pct(settings.get_effective(
        "msa_grr_acceptable", settings.MSA_GRR_ACCEPTABLE)) or 10.0
    release_max = _to_pct(settings.get_effective(
        "msa_grr_release_max", settings.MSA_GRR_RELEASE_MAX)) or 30.0
    if release_max < acceptable:
        release_max = acceptable
    ndc_min = int(settings.get_effective(
        "msa_ndc_threshold", settings.MSA_NDC_THRESHOLD) or 5)
    require_msa = bool(settings.get_effective(
        "gauge_gate_require_msa", settings.GAUGE_GATE_REQUIRE_MSA))
    block_drift = bool(settings.get_effective(
        "gauge_gate_block_online_drift", settings.GAUGE_GATE_BLOCK_ONLINE_DRIFT))
    return GaugeGateConfig(
        grr_acceptable_pct=acceptable,
        grr_release_max_pct=release_max,
        ndc_min=max(1, ndc_min),
        require_msa_for_release=require_msa,
        block_on_online_drift=block_drift,
    )


@dataclass(frozen=True)
class GaugeGateEvaluation:
    """某质量特性在当前/历史时刻的量具门禁评估结果。"""

    characteristic_id: str
    status: str
    release_eligible: bool
    release_basis: str
    degraded_reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    msa_record_id: str = ""
    gauge_id: str = ""
    grr_pct_tv: float | None = None
    grr_pct_tol: float | None = None
    ndc: int | None = None
    online_state: str = ""
    thresholds: dict[str, Any] = field(default_factory=dict)
    evaluated_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "characteristic_id": self.characteristic_id,
            "status": self.status,
            "release_eligible": self.release_eligible,
            "release_basis": self.release_basis,
            "degraded_reasons": list(self.degraded_reasons),
            "warnings": list(self.warnings),
            "msa_record_id": self.msa_record_id,
            "gauge_id": self.gauge_id,
            "grr_pct_tv": self.grr_pct_tv,
            "grr_pct_tol": self.grr_pct_tol,
            "ndc": self.ndc,
            "online_state": self.online_state,
            "thresholds": dict(self.thresholds),
            "evaluated_at": self.evaluated_at,
        }

    def summary_text(self) -> str:
        """面向界面的精简状态摘要。"""
        if self.status == "degraded":
            return f"量具门禁降级（仅供复核，不得放行）：{'；'.join(self.degraded_reasons)}"
        if self.status == "marginal":
            detail = "；".join(self.warnings) if self.warnings else "边缘可接受"
            return f"量具状态边缘可接受：{detail}"
        if self.status == "pass":
            parts = []
            if self.grr_pct_tv is not None:
                parts.append(f"%GRR={self.grr_pct_tv:.1f}%")
            if self.ndc is not None:
                parts.append(f"ndc={self.ndc}")
            suffix = f"（{', '.join(parts)}）" if parts else ""
            return f"量具状态合格{suffix}"
        if not self.release_eligible:
            return f"量具未验证（严格模式禁止放行）：{'；'.join(self.degraded_reasons)}"
        return "量具未验证（尚未绑定 MSA/GR&R 结论）"


def evaluate_gauge_gate(
    bundle: dict[str, Any] | None,
    config: GaugeGateConfig | None = None,
    *,
    evaluated_at: str = "",
) -> GaugeGateEvaluation:
    """根据特性绑定包评估量具门禁，返回只读判定结论。"""
    cfg = config or load_gauge_gate_config()
    data = dict(bundle or {})
    qc_id = str(data.get("characteristic_id", "") or "").strip()
    msa = dict(data.get("msa_conclusion") or {})
    msa_record_id = str(data.get("msa_record_id", "") or "").strip()
    online = dict(data.get("online_gauge") or {})
    gauge_id = str(data.get("gauge_id", "") or online.get("gauge_id", "") or "").strip()

    grr_tv = _clean_float(msa.get("grr_pct_tv"))
    grr_tol = _clean_float(msa.get("grr_pct_tol"))
    ndc = _clean_int(msa.get("ndc"))
    acceptance_status = str(msa.get("acceptance_status", "") or "").strip().lower()
    online_state = str(online.get("state", "") or "").strip().lower()

    degraded_reasons: list[str] = []
    warnings: list[str] = []

    has_msa = bool(msa) and any(
        val is not None and val != ""
        for val in (grr_tv, grr_tol, ndc, acceptance_status)
    )

    if has_msa:
        if grr_tv is not None:
            if grr_tv > cfg.grr_release_max_pct:
                degraded_reasons.append(
                    f"%GRR(TV)={grr_tv:.2f}% 超出放行上限 {cfg.grr_release_max_pct:.1f}%")
            elif grr_tv > cfg.grr_acceptable_pct:
                warnings.append(
                    f"%GRR(TV)={grr_tv:.2f}% 处于边缘区间（{cfg.grr_acceptable_pct:.1f}%~"
                    f"{cfg.grr_release_max_pct:.1f}%）")
        if grr_tol is not None:
            if grr_tol > cfg.grr_release_max_pct:
                degraded_reasons.append(
                    f"%GRR(公差)={grr_tol:.2f}% 超出放行上限 {cfg.grr_release_max_pct:.1f}%")
            elif grr_tol > cfg.grr_acceptable_pct:
                warnings.append(
                    f"%GRR(公差)={grr_tol:.2f}% 处于边缘区间（{cfg.grr_acceptable_pct:.1f}%~"
                    f"{cfg.grr_release_max_pct:.1f}%）")
        if ndc is not None and ndc < cfg.ndc_min:
            degraded_reasons.append(f"ndc={ndc} 低于门禁下限 {cfg.ndc_min}")
        if acceptance_status in _REJECTED_MSA_STATUSES and not degraded_reasons:
            msg = str(msa.get("acceptance_message", "") or "MSA 结论不可接受").strip()
            degraded_reasons.append(f"MSA 判定不合格：{msg}")
        elif acceptance_status in _MARGINAL_MSA_STATUSES and not warnings:
            warnings.append("MSA 判定为有条件接受")
    elif cfg.require_msa_for_release:
        degraded_reasons.append("严格模式已开启，但该特性缺少有效 MSA/GR&R 结论")

    if online_state == "drift":
        if cfg.block_on_online_drift:
            degraded_reasons.append(
                f"在线量具 {gauge_id or '(未命名)'} 处于漂移（drift）状态")
        else:
            warnings.append(f"在线量具 {gauge_id or '(未命名)'} 处于漂移（drift）状态")
    elif online_state == "watch":
        warnings.append(f"在线量具 {gauge_id or '(未命名)'} 处于关注（watch）状态")

    if degraded_reasons:
        status = "degraded"
        release_eligible = False
        release_basis = RELEASE_BASIS_REVIEW_ONLY
    elif not has_msa:
        status = "unverified"
        release_eligible = True
        release_basis = RELEASE_BASIS_ALLOWED
    elif warnings:
        status = "marginal"
        release_eligible = True
        release_basis = RELEASE_BASIS_ALLOWED
    else:
        status = "pass"
        release_eligible = True
        release_basis = RELEASE_BASIS_ALLOWED

    return GaugeGateEvaluation(
        characteristic_id=qc_id,
        status=status,
        release_eligible=release_eligible,
        release_basis=release_basis,
        degraded_reasons=tuple(degraded_reasons),
        warnings=tuple(warnings),
        msa_record_id=msa_record_id,
        gauge_id=gauge_id,
        grr_pct_tv=grr_tv,
        grr_pct_tol=grr_tol,
        ndc=ndc,
        online_state=online_state,
        thresholds=cfg.to_dict(),
        evaluated_at=evaluated_at or now_iso(),
    )


def extract_msa_metrics(result: dict[str, Any] | None) -> dict[str, Any]:
    """从 MSA 分析引擎结果字典中归一化提取 GR&R / ndc / 判定结论。"""
    payload = dict(result or {})
    percentages = dict(payload.get("percentages") or {})
    acceptance = dict(payload.get("acceptance") or {})
    grr_tv = _clean_float(
        percentages.get("grr_pct_tv")
        if percentages.get("grr_pct_tv") is not None
        else payload.get("grr_pct_tv")
    )
    grr_tol = _clean_float(
        percentages.get("grr_pct_tol")
        if percentages.get("grr_pct_tol") is not None
        else payload.get("grr_pct_tol")
    )
    ndc = _clean_int(
        payload.get("ndc")
        if payload.get("ndc") is not None
        else percentages.get("ndc")
    )
    raw_status = str(
        acceptance.get("status")
        or acceptance.get("level")
        or acceptance.get("verdict")
        or ""
    ).strip().lower()
    message = str(acceptance.get("message") or "").strip()
    if not raw_status and message:
        if "不可接受" in message or "不合格" in message:
            raw_status = "unacceptable"
        elif "条件" in message or "边缘" in message:
            raw_status = "marginal"
        elif "可接受" in message or "合格" in message:
            raw_status = "acceptable"
    return {
        "method": str(payload.get("analysis_type") or payload.get("method") or "Gage R&R"),
        "grr_pct_tv": grr_tv,
        "grr_pct_tol": grr_tol,
        "ndc": ndc,
        "acceptance_status": raw_status,
        "acceptance_message": message,
    }


__all__ = [
    "GATE_STATUSES",
    "RELEASE_BASIS_ALLOWED",
    "RELEASE_BASIS_REVIEW_ONLY",
    "GaugeGateConfig",
    "GaugeGateEvaluation",
    "evaluate_gauge_gate",
    "extract_msa_metrics",
    "load_gauge_gate_config",
]
