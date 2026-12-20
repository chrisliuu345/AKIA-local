"""质量特性闭环与批次/班次视图 UI 回归测试（v4.8.0）。"""

import pandas as pd

from core.data_asset import export_data_asset, load_data_asset
from core.improvement_case import ImprovementCase
from core.measurement_event import MeasurementEvent
from core.measurement_store import MeasurementStore
from core.project_context import ProjectContext
from core.project_manager import ProjectManager
from core.sampling_plan import LotRecord, SamplingDecision
from core.sampling_state import SamplingStateManager
from ui._tab_registry import TAB_INDEX, TAB_REGISTRY
from ui.sidebar import CATEGORIES
from ui.tabs.capability_tab import CapabilityTab
from ui.tabs.control_plan_tab import ControlPlanTab
from ui.tabs.lot_shift_tab import LotShiftTab
from ui.tabs.msa_tab import MSATab
from ui.tabs.spc_tab import SPCTab


def test_lot_shift_registered_in_registry_and_sidebar():
    assert TAB_INDEX["lot_shift"] == 38
    assert any(entry[0] == 38 and entry[2] == "LotShiftTab" for entry in TAB_REGISTRY)
    sidebar_indices = {idx for grp in CATEGORIES for idx, _ in grp["items"]}
    assert 38 in sidebar_indices


def test_control_plan_and_capability_show_gauge_degradation():
    ctx = ProjectContext(project_name="UI-Gate")
    cp_tab = ControlPlanTab()
    cp_tab.set_project_context(ctx)

    row_dict = cp_tab.rows_as_dicts()[1]  # OP20 孔径
    row_key = ctx._cp_row_key(row_dict, 1)
    qc = ctx.bind_control_plan_characteristic(
        row_key,
        "QC-BORE",
        name="孔径",
        process="CNC加工",
        usl=8.02,
        lsl=7.98,
        target=8.00,
        data_source="孔径",
        change_reason="控制计划规格绑定",
    )
    ctx.record_characteristic_control_limit(
        qc.id, cl=8.00, ucl=8.015, lcl=7.985, chart_type="XBar-R", change_reason="控制限"
    )
    msa_tab = MSATab()
    msa_tab.set_project_context(ctx)
    msa_tab.current_result = {
        "analysis_type": "量具R&R (交叉)",
        "result": {
            "percentages": {"grr_pct_tv": 36.4, "grr_pct_tol": 32.0},
            "ndc": 2,
            "acceptance": {"status": "unacceptable", "message": "测量系统不可接受"},
        },
    }
    rec = msa_tab.bind_conclusion_to_characteristic(qc.id, reason="MSA 复核超标")
    assert rec is not None

    cp_tab.table.selectRow(1)
    cp_tab.refresh_characteristic_panel()
    assert "QC-BORE" in cp_tab.qc_summary_label.text()
    assert "36.40%" in cp_tab.qc_summary_label.text()
    assert "不得放行" in cp_tab.qc_gate_label.text()

    df = pd.DataFrame({"孔径": [8.00, 8.01, 7.99, 8.00, 8.01, 8.00, 7.99, 8.00, 8.01, 8.00]})
    cap_tab = CapabilityTab()
    cap_tab.set_data(df, {})
    cap_tab.set_project_context(ctx)
    analysis = cap_tab.run_analysis()
    cap_tab.display_result(analysis)
    assert cap_tab.last_gauge_gate["release_eligible"] is False
    assert "不得作为放行依据" in cap_tab.result_text.toPlainText()
    assert analysis["result"]["capability"]["cpk"] > 0

    spc_tab = SPCTab()
    spc_tab.set_data(df, {})
    spc_tab.set_project_context(ctx)
    spc_analysis = spc_tab.run_analysis()
    spc_tab.display_result(spc_analysis)
    assert spc_tab.last_gauge_gate["release_eligible"] is False
    assert "不得作为放行依据" in spc_tab.result_text.toPlainText()


def test_lot_shift_tab_displays_lot_and_shift_and_qap_qda_roundtrip(tmp_path):
    ctx = ProjectContext(project_name="LotUI")
    qc = ctx.bind_control_plan_characteristic(
        "OP10|尺寸", "QC-DIM", name="尺寸", data_source="尺寸", usl=10.2, lsl=9.8
    )
    ctx.record_msa_conclusion(qc.id, grr_pct_tv=8.5, ndc=8, acceptance_status="acceptable")

    sampling = SamplingStateManager()
    sampling.lots.append(LotRecord(
        lot_id="LOT-A1", shift="白班", supplier="S1", product="P1",
        characteristic_ids=["QC-DIM"], qty=200, inspected=32, defects=0, decision="accept",
    ))
    sampling.decisions.append(SamplingDecision(
        scope_key="S1|P1", lot_id="LOT-A1", shift="白班",
        characteristic_id="QC-DIM", method="random", n=32, aql=1.5, level="II",
    ))

    store = MeasurementStore()
    store.add(MeasurementEvent.from_manual(
        10.01, characteristic_id="QC-DIM", lot_id="LOT-A1", shift="白班"
    ))

    case_open = ImprovementCase(
        id="C-OPEN", title="白班波动跟踪", status="active",
        lot_id="LOT-A1", shift="白班", characteristic_id="QC-DIM",
    )
    case_closed = ImprovementCase(
        id="C-CLOSED", title="已关闭项", status="closed",
        lot_id="LOT-A1", shift="白班",
    )

    tab = LotShiftTab()
    tab.set_lot_shift_provider(lambda: {
        "project_context": ctx,
        "sampling_manager": sampling,
        "measurement_store": store,
        "analyses": {
            1: {
                "analysis_type": "SPC I-MR",
                "params": {"column": "尺寸", "lot_id": "LOT-A1", "shift": "白班"},
                "result": {"points": [10.0, 10.01], "violations": []},
            }
        },
        "cases": [case_open, case_closed],
        "gauge_monitor": None,
    })

    assert tab.lot_table.rowCount() == 1
    assert tab.decision_table.rowCount() == 1
    assert tab.measurement_table.rowCount() == 1
    assert tab.spc_table.rowCount() == 1
    assert tab.case_table.rowCount() == 1
    assert tab.case_table.item(0, 0).text() == "C-OPEN"
    assert tab.gate_table.rowCount() == 1

    # .qap 与 .qda 往返兼容验证
    qap_path = tmp_path / "lot_closure.qap"
    ProjectManager.save_project(
        str(qap_path),
        {"Sheet1": pd.DataFrame({"尺寸": [10.0, 10.01]})},
        {},
        {},
        project_context=ctx.to_dict(),
        cases=[case_open.to_dict(), case_closed.to_dict()],
        standards=ctx.standards,
        measurements=store,
        sampling=sampling,
    )
    loaded = ProjectManager.load_project(str(qap_path))
    restored_ctx = ProjectContext.from_dict(loaded["project_context"])
    assert restored_ctx.get_characteristic_bundle("QC-DIM")["msa_conclusion"]["grr_pct_tv"] == 8.5
    restored_sampling = SamplingStateManager.from_dict(loaded["sampling"])
    assert restored_sampling.lots[0].shift == "白班"
    assert restored_sampling.decisions[0].lot_id == "LOT-A1"

    qda_path = tmp_path / "lot_closure.qda"
    exported = export_data_asset(
        qda_path,
        raw_data={"Sheet1": pd.DataFrame({"尺寸": [10.0, 10.01]})},
        project_context=ctx,
        cases=[case_open.to_dict()],
        standards=ctx.standards,
        measurements=store,
        sampling=sampling,
    )
    assert exported["verify"]["ok"] is True
    imported = load_data_asset(qda_path)
    assert len(imported["assets"]["extensions"]["msa_conclusions"]) == 1
