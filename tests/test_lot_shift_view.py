"""批次 / 班次综合视图聚合引擎测试（v4.8.0）。"""

from core.improvement_case import ImprovementCase
from core.lot_shift_view import build_lot_shift_view, list_available_scopes
from core.measurement_event import MeasurementEvent
from core.measurement_store import MeasurementStore
from core.project_context import ProjectContext
from core.sampling_plan import LotRecord, SamplingDecision
from core.sampling_state import SamplingStateManager


def _build_fixture():
    ctx = ProjectContext(project_name="LotShiftTest")
    qc = ctx.bind_control_plan_characteristic(
        "OP10|直径",
        "QC-DIA",
        name="直径",
        data_source="直径",
        usl=10.2,
        lsl=9.8,
        change_reason="初始规格",
    )
    ctx.record_msa_conclusion(
        qc.id,
        grr_pct_tv=35.0,
        ndc=3,
        acceptance_status="unacceptable",
        change_reason="量具磨损",
    )

    sampling = SamplingStateManager()
    sampling.lots.append(LotRecord(
        lot_id="LOT-2026-01",
        supplier="S1",
        product="P1",
        shift="白班",
        characteristic_ids=["QC-DIA"],
        qty=500,
        inspected=50,
        defects=1,
        decision="accept",
    ))
    sampling.lots.append(LotRecord(
        lot_id="LOT-2026-02",
        supplier="S1",
        product="P1",
        shift="夜班",
        characteristic_ids=["QC-DIA"],
        qty=500,
        inspected=50,
        defects=5,
        decision="reject",
    ))
    sampling.decisions.append(SamplingDecision(
        scope_key="S1|P1",
        lot_id="LOT-2026-01",
        shift="白班",
        characteristic_id="QC-DIA",
        method="random",
        n=50,
        aql=1.5,
        level="II",
    ))

    store = MeasurementStore()
    store.add(MeasurementEvent.from_manual(
        10.02, characteristic_id="QC-DIA", lot_id="LOT-2026-01", shift="白班"
    ))
    store.add(MeasurementEvent.from_manual(
        10.25, characteristic_id="QC-DIA", lot_id="LOT-2026-02", shift="夜班"
    ))

    open_case = ImprovementCase(
        id="CASE-01",
        title="白班直径偏大",
        status="active",
        lot_id="LOT-2026-01",
        shift="白班",
        characteristic_id="QC-DIA",
    )
    legacy_tag_case = ImprovementCase(
        id="CASE-02",
        title="旧标签关联案例",
        status="verifying",
        tags=["lot:LOT-2026-01", "shift:白班"],
    )
    closed_case = ImprovementCase(
        id="CASE-03",
        title="已关闭案例不应出现",
        status="closed",
        lot_id="LOT-2026-01",
        shift="白班",
    )

    analyses = {
        1: {
            "analysis_type": "SPC XBar-R 控制图",
            "params": {"column": "直径", "lot_id": "LOT-2026-01", "shift": "白班"},
            "result": {
                "points": [10.01, 10.02, 10.22],
                "violations": [{"index": 2, "rule": 1}],
                "ucl": 10.15,
                "cl": 10.00,
                "lcl": 9.85,
                "out_of_control": True,
            },
            "credential": {
                "release_eligible": False,
                "degraded_reasons": ["%GRR(TV)=35.00% 超出放行上限 30.0%"],
            },
        }
    }
    return ctx, sampling, store, analyses, [open_case, legacy_tag_case, closed_case]


class TestLotShiftView:
    def test_list_available_scopes(self):
        _, sampling, store, analyses, cases = _build_fixture()
        scopes = list_available_scopes(
            sampling_manager=sampling,
            measurement_store=store,
            cases=cases,
            analyses=analyses,
        )
        assert scopes["lots"] == ["LOT-2026-01", "LOT-2026-02"]
        assert scopes["shifts"] == ["夜班", "白班"]

    def test_lot_view_aggregates_sampling_events_spc_and_open_cases(self):
        ctx, sampling, store, analyses, cases = _build_fixture()
        view = build_lot_shift_view(
            "lot",
            "LOT-2026-01",
            project_context=ctx,
            sampling_manager=sampling,
            measurement_store=store,
            analyses=analyses,
            cases=cases,
        )
        assert len(view.sampling_lots) == 1
        assert len(view.sampling_decisions) == 1
        assert view.sampling_decisions[0]["standard_review"]["review_badge"] == "cross_checked_partial"
        assert len(view.measurement_events) == 1
        assert len(view.control_chart_points) == 1
        assert view.control_chart_points[0]["violation_count"] == 1
        # 包含新版字段与旧版 tags 匹配的未关闭案例，排除 closed 案例
        assert {c["id"] for c in view.open_cases} == {"CASE-01", "CASE-02"}
        # 量具门禁降级导致综合状态为 blocked
        assert view.overall_status == "blocked"
        assert any("量具门禁降级" in flag for flag in view.risk_flags)

    def test_shift_view_separates_day_and_night_shifts(self):
        ctx, sampling, store, analyses, cases = _build_fixture()
        night = build_lot_shift_view(
            "shift",
            "夜班",
            project_context=ctx,
            sampling_manager=sampling,
            measurement_store=store,
            analyses=analyses,
            cases=cases,
        )
        assert [lot["lot_id"] for lot in night.sampling_lots] == ["LOT-2026-02"]
        assert len(night.measurement_events) == 1
        assert night.open_cases == []
        assert night.overall_status == "blocked"
        assert any("拒收检验批" in flag for flag in night.risk_flags)
