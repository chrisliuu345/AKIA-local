"""批次 / 班次综合判定视图聚合引擎（v4.8.0）。

以批次（``lot_id``）或班次（``shift``）为作用域，统一汇总：
  1. 检验批与抽样决定（含转移状态与 AQL 标准复核标记）；
  2. 测量事件（来源、时间窗、统计摘要、有效性）；
  3. 关联控制图点与判异记录（SPC 分析快照 / 超限违规点）；
  4. 未关闭改善案例（兼容新版 ``lot_id``/``shift`` 字段与旧版 ``tags`` 回退）；
  5. 相关质量特性的量具门禁状态。

本模块无 Qt、无 ui 依赖（core 分层守卫）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.gauge_gate import GaugeGateConfig, evaluate_gauge_gate
from core.sampling_review import describe_plan_verification

VIEW_MODES = ("lot", "shift")
CLOSED_CASE_STATUSES = frozenset({"closed", "abandoned"})


def _norm(value: Any) -> str:
    return str(value or "").strip()


def _case_field(case: Any, key: str, default: Any = "") -> Any:
    if isinstance(case, dict):
        return case.get(key, default)
    return getattr(case, key, default)


def _case_matches_scope(case: Any, mode: str, scope_value: str) -> bool:
    target = _norm(scope_value)
    if not target:
        return True
    direct = _norm(_case_field(case, "lot_id" if mode == "lot" else "shift", ""))
    if direct == target:
        return True
    tags = _case_field(case, "tags", []) or []
    prefix = "lot:" if mode == "lot" else "shift:"
    for tag in tags:
        text = _norm(tag)
        if text == target or text == f"{prefix}{target}":
            return True
    return False


def _case_characteristic_id(case: Any) -> str:
    direct = _norm(_case_field(case, "characteristic_id", ""))
    if direct:
        return direct
    for tag in _case_field(case, "tags", []) or []:
        text = _norm(tag)
        if text.startswith(("qc:", "characteristic:")):
            return text.split(":", 1)[1].strip()
    return ""


def _extract_case_summary(case: Any) -> dict[str, Any]:
    return {
        "id": _norm(_case_field(case, "id", "")),
        "title": _norm(_case_field(case, "title", "")),
        "status": _norm(_case_field(case, "status", "active")),
        "owner": _norm(_case_field(case, "owner", "")),
        "product": _norm(_case_field(case, "product", "")),
        "lot_id": _norm(_case_field(case, "lot_id", "")),
        "shift": _norm(_case_field(case, "shift", "")),
        "characteristic_id": _case_characteristic_id(case),
        "evidence_required": bool(_case_field(case, "evidence_required", False)),
        "updated_at": _norm(_case_field(case, "updated_at", "")),
    }


def _extract_control_chart_entries(
    analyses: dict[Any, dict[str, Any]] | list[dict[str, Any]] | None,
    *,
    mode: str,
    scope_value: str,
    characteristic_ids: set[str],
    project_context=None,
) -> list[dict[str, Any]]:
    """从分析记录中提取与当前批次/班次及特性相关的控制图点与判异摘要。"""
    if isinstance(analyses, dict):
        items = list(analyses.values())
    elif isinstance(analyses, list):
        items = list(analyses)
    else:
        items = []

    char_columns: set[str] = set()
    if project_context is not None and characteristic_ids:
        for qc_id in characteristic_ids:
            qc = project_context.get_characteristic(qc_id)
            if qc is not None:
                for name in (qc.id, qc.name, qc.data_source):
                    if _norm(name):
                        char_columns.add(_norm(name))

    entries: list[dict[str, Any]] = []
    for record in items:
        if not isinstance(record, dict):
            continue
        atype = _norm(record.get("analysis_type", ""))
        params = dict(record.get("params") or {})
        result = dict(record.get("result") or {})
        is_spc = (
            "spc" in atype.lower()
            or "控制图" in atype
            or "xbar" in atype.lower()
            or "imr" in atype.lower()
            or "ewma" in atype.lower()
            or "cusum" in atype.lower()
            or "violations" in result
            or "ucl" in result
            or "xbar_ucl" in result
        )
        if not is_spc:
            continue

        rec_lot = _norm(params.get("lot_id") or result.get("lot_id") or "")
        rec_shift = _norm(params.get("shift") or result.get("shift") or "")
        rec_qc = _norm(params.get("characteristic_id") or result.get("characteristic_id") or "")
        rec_col = _norm(params.get("column") or params.get("value_col") or result.get("column") or "")

        scope_hit = (
            (mode == "lot" and rec_lot and rec_lot == scope_value)
            or (mode == "shift" and rec_shift and rec_shift == scope_value)
        )
        char_hit = bool(
            (rec_qc and rec_qc in characteristic_ids)
            or (rec_col and rec_col in char_columns)
        )
        # 若分析本身标注了其他批次/班次，则不混入当前作用域
        scope_conflict = (
            (mode == "lot" and rec_lot and rec_lot != scope_value)
            or (mode == "shift" and rec_shift and rec_shift != scope_value)
        )
        if scope_conflict or (not scope_hit and not char_hit):
            continue

        raw_points = (
            result.get("points")
            or result.get("values")
            or result.get("xbar")
            or result.get("means")
            or result.get("individuals")
            or []
        )
        point_count = len(raw_points) if isinstance(raw_points, (list, tuple)) else int(
            result.get("n_points") or result.get("n_subgroups") or 0
        )
        raw_violations = result.get("violations") or result.get("out_of_control_points") or []
        if isinstance(raw_violations, dict):
            violation_count = sum(
                len(v) if isinstance(v, (list, tuple)) else int(bool(v))
                for v in raw_violations.values()
            )
        elif isinstance(raw_violations, (list, tuple)):
            violation_count = len(raw_violations)
        else:
            violation_count = int(raw_violations or 0)

        out_of_control = bool(
            result.get("out_of_control")
            or violation_count > 0
            or result.get("is_in_control") is False
        )
        credential = dict(record.get("credential") or {})
        entries.append({
            "analysis_type": atype or "SPC",
            "characteristic_id": rec_qc or rec_col,
            "column": rec_col,
            "lot_id": rec_lot,
            "shift": rec_shift,
            "point_count": int(point_count),
            "violation_count": int(violation_count),
            "out_of_control": out_of_control,
            "ucl": result.get("ucl", result.get("xbar_ucl")),
            "cl": result.get("cl", result.get("xbar_cl")),
            "lcl": result.get("lcl", result.get("xbar_lcl")),
            "release_eligible": bool(credential.get("release_eligible", True)),
            "degraded_reasons": list(credential.get("degraded_reasons") or []),
        })
    return entries


def list_available_scopes(
    *,
    sampling_manager=None,
    measurement_store=None,
    cases=None,
    analyses=None,
) -> dict[str, list[str]]:
    """汇总当前项目内所有可用的批次号与班次名。"""
    lots: set[str] = set()
    shifts: set[str] = set()

    if sampling_manager is not None:
        for lot in getattr(sampling_manager, "lots", ()) or ():
            if _norm(getattr(lot, "lot_id", "")):
                lots.add(_norm(lot.lot_id))
            if _norm(getattr(lot, "shift", "")):
                shifts.add(_norm(lot.shift))
        for dec in getattr(sampling_manager, "decisions", ()) or ():
            if _norm(getattr(dec, "lot_id", "")):
                lots.add(_norm(dec.lot_id))
            if _norm(getattr(dec, "shift", "")):
                shifts.add(_norm(dec.shift))

    if measurement_store is not None:
        for event in getattr(measurement_store, "events", ()) or ():
            if _norm(getattr(event, "lot_id", "")):
                lots.add(_norm(event.lot_id))
            if _norm(getattr(event, "shift", "")):
                shifts.add(_norm(event.shift))

    for case in cases or ():
        if _norm(_case_field(case, "lot_id", "")):
            lots.add(_norm(_case_field(case, "lot_id", "")))
        if _norm(_case_field(case, "shift", "")):
            shifts.add(_norm(_case_field(case, "shift", "")))
        for tag in _case_field(case, "tags", []) or []:
            text = _norm(tag)
            if text.startswith("lot:") and text[4:].strip():
                lots.add(text[4:].strip())
            elif text.startswith("shift:") and text[6:].strip():
                shifts.add(text[6:].strip())

    raw_analyses = analyses.values() if isinstance(analyses, dict) else (analyses or ())
    for record in raw_analyses:
        if not isinstance(record, dict):
            continue
        params = dict(record.get("params") or {})
        result = dict(record.get("result") or {})
        lot_id = _norm(params.get("lot_id") or result.get("lot_id") or "")
        shift = _norm(params.get("shift") or result.get("shift") or "")
        if lot_id:
            lots.add(lot_id)
        if shift:
            shifts.add(shift)

    return {"lots": sorted(lots), "shifts": sorted(shifts)}


@dataclass
class LotShiftSummary:
    """批次/班次综合视图结构化结果。"""

    mode: str
    scope_value: str
    characteristic_filter: str = ""
    sampling_lots: list[dict[str, Any]] = field(default_factory=list)
    sampling_decisions: list[dict[str, Any]] = field(default_factory=list)
    measurement_events: list[dict[str, Any]] = field(default_factory=list)
    control_chart_points: list[dict[str, Any]] = field(default_factory=list)
    open_cases: list[dict[str, Any]] = field(default_factory=list)
    characteristic_gates: list[dict[str, Any]] = field(default_factory=list)
    risk_flags: list[str] = field(default_factory=list)
    overall_status: str = "clear"  # "clear" | "attention" | "blocked"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "scope_value": self.scope_value,
            "characteristic_filter": self.characteristic_filter,
            "counts": {
                "sampling_lots": len(self.sampling_lots),
                "sampling_decisions": len(self.sampling_decisions),
                "measurement_events": len(self.measurement_events),
                "control_chart_entries": len(self.control_chart_points),
                "open_cases": len(self.open_cases),
                "degraded_gates": sum(
                    1 for g in self.characteristic_gates if not g.get("release_eligible", True)
                ),
            },
            "sampling_lots": list(self.sampling_lots),
            "sampling_decisions": list(self.sampling_decisions),
            "measurement_events": list(self.measurement_events),
            "control_chart_points": list(self.control_chart_points),
            "open_cases": list(self.open_cases),
            "characteristic_gates": list(self.characteristic_gates),
            "risk_flags": list(self.risk_flags),
            "overall_status": self.overall_status,
        }


def build_lot_shift_view(
    mode: str,
    scope_value: str,
    *,
    project_context=None,
    sampling_manager=None,
    measurement_store=None,
    analyses=None,
    cases=None,
    gauge_monitor=None,
    gate_config: GaugeGateConfig | None = None,
    characteristic_id: str = "",
) -> LotShiftSummary:
    """构建指定批次或班次的综合判定视图。"""
    norm_mode = _norm(mode).lower()
    if norm_mode not in VIEW_MODES:
        raise ValueError(f"非法视图模式: {mode!r}（可选 {list(VIEW_MODES)}）")
    target = _norm(scope_value)
    if not target:
        raise ValueError("批次号或班次名不能为空")
    char_filter = _norm(characteristic_id)

    matched_lots: list[dict[str, Any]] = []
    matched_lot_ids: set[str] = set()
    matched_decisions: list[dict[str, Any]] = []
    involved_chars: set[str] = set()
    if char_filter:
        involved_chars.add(char_filter)

    if sampling_manager is not None:
        for lot in getattr(sampling_manager, "lots", ()) or ():
            lot_hit = (
                (norm_mode == "lot" and _norm(lot.lot_id) == target)
                or (norm_mode == "shift" and _norm(getattr(lot, "shift", "")) == target)
            )
            if not lot_hit:
                continue
            lot_chars = list(getattr(lot, "characteristic_ids", []) or [])
            if char_filter and lot_chars and char_filter not in lot_chars:
                continue
            item = lot.to_dict()
            matched_lots.append(item)
            matched_lot_ids.add(lot.lot_id)
            involved_chars.update(lot_chars)

        for dec in getattr(sampling_manager, "decisions", ()) or ():
            dec_lot = _norm(getattr(dec, "lot_id", ""))
            dec_shift = _norm(getattr(dec, "shift", ""))
            dec_char = _norm(getattr(dec, "characteristic_id", ""))
            hit = (
                (norm_mode == "lot" and (dec_lot == target or target in dec.source_ref))
                or (norm_mode == "shift" and (
                    dec_shift == target or (dec_lot and dec_lot in matched_lot_ids)
                ))
            )
            if not hit:
                continue
            if char_filter and dec_char and dec_char != char_filter:
                continue
            entry = dec.to_dict()
            entry["standard_review"] = describe_plan_verification(
                aql=dec.aql, level=dec.level, inspection_type="normal"
            )
            matched_decisions.append(entry)
            if dec_char:
                involved_chars.add(dec_char)

    matched_events: list[dict[str, Any]] = []
    if measurement_store is not None:
        for event in getattr(measurement_store, "events", ()) or ():
            ev_lot = _norm(getattr(event, "lot_id", ""))
            ev_shift = _norm(getattr(event, "shift", ""))
            ev_char = _norm(getattr(event, "characteristic_id", ""))
            hit = (
                (norm_mode == "lot" and ev_lot == target)
                or (norm_mode == "shift" and (
                    ev_shift == target or (ev_lot and ev_lot in matched_lot_ids)
                ))
            )
            if not hit:
                continue
            if char_filter and ev_char and ev_char != char_filter:
                continue
            matched_events.append({
                "event_id": event.event_id,
                "source_kind": event.source_kind,
                "source_name": event.source_name,
                "device": event.device,
                "channel": event.channel,
                "characteristic_id": ev_char,
                "lot_id": ev_lot,
                "shift": ev_shift,
                "ts_start": event.ts_start,
                "ts_end": event.ts_end,
                "validity": event.validity,
                "summary": dict(event.summary),
            })
            if ev_char:
                involved_chars.add(ev_char)

    open_cases: list[dict[str, Any]] = []
    for case in cases or ():
        status = _norm(_case_field(case, "status", "active")).lower()
        if status in CLOSED_CASE_STATUSES:
            continue
        if not _case_matches_scope(case, norm_mode, target):
            # 班次视图下，若案例绑定了属于该班次的批次也一并汇总
            case_lot = _norm(_case_field(case, "lot_id", ""))
            if not (norm_mode == "shift" and case_lot and case_lot in matched_lot_ids):
                continue
        summary = _extract_case_summary(case)
        if char_filter and summary["characteristic_id"] and summary["characteristic_id"] != char_filter:
            continue
        open_cases.append(summary)
        if summary["characteristic_id"]:
            involved_chars.add(summary["characteristic_id"])

    control_charts = _extract_control_chart_entries(
        analyses,
        mode=norm_mode,
        scope_value=target,
        characteristic_ids=involved_chars,
        project_context=project_context,
    )

    gates: list[dict[str, Any]] = []
    if project_context is not None:
        for qc_id in sorted(involved_chars):
            bundle = project_context.get_characteristic_bundle(
                qc_id, gauge_monitor=gauge_monitor
            )
            evaluation = evaluate_gauge_gate(bundle, config=gate_config)
            gates.append(evaluation.to_dict())

    risk_flags: list[str] = []
    if any(lot.get("decision") == "reject" for lot in matched_lots):
        risk_flags.append("存在拒收检验批")
    if any(entry.get("out_of_control") for entry in control_charts):
        risk_flags.append("存在控制图判异/超限点")
    if any(not gate.get("release_eligible", True) for gate in gates):
        risk_flags.append("存在量具门禁降级（仅供复核，不可放行）")
    if open_cases:
        risk_flags.append(f"存在 {len(open_cases)} 个未关闭改善案例")
    if any(ev.get("validity") in ("suspect", "invalid") for ev in matched_events):
        risk_flags.append("存在可疑或无效测量事件")

    if any(lot.get("decision") == "reject" for lot in matched_lots) or any(
            not gate.get("release_eligible", True) for gate in gates):
        overall = "blocked"
    elif risk_flags:
        overall = "attention"
    else:
        overall = "clear"

    return LotShiftSummary(
        mode=norm_mode,
        scope_value=target,
        characteristic_filter=char_filter,
        sampling_lots=matched_lots,
        sampling_decisions=matched_decisions,
        measurement_events=matched_events,
        control_chart_points=control_charts,
        open_cases=open_cases,
        characteristic_gates=gates,
        risk_flags=risk_flags,
        overall_status=overall,
    )


__all__ = [
    "CLOSED_CASE_STATUSES",
    "VIEW_MODES",
    "LotShiftSummary",
    "build_lot_shift_view",
    "list_available_scopes",
]
