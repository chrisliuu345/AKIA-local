"""v4.8.0 端到端闭环集成测试：量具门禁、报告、SDK、旧项目兼容与主窗口入口。"""

import io
import json
import zipfile

import pandas as pd

from core.agent.tools import AgentContext, build_default_registry
from core.project_context import ProjectContext
from core.project_manager import ProjectManager
from output.base_report_engine import BaseReportEngine
from ui._tab_registry import TAB_INDEX
from ui.main_window import MainWindow


def test_sdk_capability_preserves_cpk_and_attaches_gauge_gate():
    df = pd.DataFrame({
        "直径": [10.00, 10.01, 9.99, 10.02, 9.98, 10.00, 10.01, 9.99, 10.00, 10.01],
    })
    plain_ctx = AgentContext(data_frames={"Sheet1": df})
    plain_registry = build_default_registry(plain_ctx)
    plain = plain_registry.call(
        "run_capability",
        {"column": "直径", "usl": 10.1, "lsl": 9.9},
        plain_ctx,
    )
    assert plain.ok
    assert "gauge_gate" not in plain.data

    pctx = ProjectContext(project_name="SDKGate")
    qc = pctx.bind_control_plan_characteristic(
        "OP10|直径", "QC-D", name="直径", data_source="直径", usl=10.1, lsl=9.9
    )
    pctx.record_msa_conclusion(
        qc.id, grr_pct_tv=41.5, ndc=2, acceptance_status="unacceptable"
    )
    gated_ctx = AgentContext(data_frames={"Sheet1": df}, project_context=pctx)
    gated_registry = build_default_registry(gated_ctx)
    gated = gated_registry.call(
        "run_capability",
        {"column": "直径", "usl": 10.1, "lsl": 9.9, "characteristic_id": "QC-D"},
        gated_ctx,
    )
    assert gated.ok
    assert gated.data["cpk"] == plain.data["cpk"]
    assert gated.data["release_eligible"] is False
    assert gated.data["gauge_gate"]["status"] == "degraded"
    assert "不得放行" in gated.text


def test_report_engine_surfaces_degraded_gauge_gate():
    result = {
        "capability": {"cpk": 1.68, "grade": "A+"},
        "gauge_gate": {
            "release_eligible": False,
            "degraded_reasons": ["%GRR(TV)=38.00% 超出放行上限 30.0%"],
        },
    }
    conclusion = BaseReportEngine.extract_conclusion(result)
    key_res = BaseReportEngine.extract_key_result(result)
    assert "A+" in conclusion
    assert "仅复核不可放行" in conclusion
    assert "38.00%" in conclusion
    assert "不可放行" in key_res


def test_legacy_qap_1_8_without_v480_fields_loads_cleanly(tmp_path):
    legacy_path = tmp_path / "legacy_v18.qap"
    with zipfile.ZipFile(legacy_path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"version": "1.8", "sheet_count": 1}))
        buf = io.StringIO()
        pd.DataFrame({"x": [1.0, 2.0, 3.0]}).to_csv(buf, index=False)
        zf.writestr("data/Sheet1.csv", buf.getvalue())
        zf.writestr("analyses.json", json.dumps({}))
        zf.writestr("context.json", json.dumps({
            "project_name": "OldProject",
            "characteristics": [
                {"id": "QC-OLD", "name": "旧特性", "usl": 5.0, "lsl": 1.0}
            ],
        }))

    loaded = ProjectManager.load_project(str(legacy_path))
    ctx = ProjectContext.from_dict(loaded["project_context"])
    bundle = ctx.get_characteristic_bundle("QC-OLD")
    assert bundle["spec_limit"]["usl"] == 5.0
    assert bundle["msa_conclusion"] == {}


def test_main_window_records_degraded_credential_and_has_lot_shift_menu():
    win = MainWindow()
    try:
        qc = win.project_context.bind_control_plan_characteristic(
            "OP10|宽度", "QC-W", name="宽度", data_source="宽度", usl=20.2, lsl=19.8
        )
        win.project_context.record_msa_conclusion(
            qc.id, grr_pct_tv=35.0, ndc=3, acceptance_status="unacceptable"
        )
        win._store_analysis(
            TAB_INDEX["capability"],
            {
                "analysis_type": "正态过程能力",
                "params": {"column": "宽度", "characteristic_id": "QC-W"},
                "result": {"capability": {"cpk": 1.42, "grade": "A"}},
            },
        )
        stored = win.analyses[TAB_INDEX["capability"]]
        assert stored["credential"]["release_eligible"] is False
        assert stored["credential"]["degraded_reasons"]
        degraded_events = [
            e for e in win.ledger.events if e.event_type == "gauge_gate_degraded"
        ]
        assert len(degraded_events) == 1
        assert degraded_events[0].payload["characteristic_id"] == "QC-W"

        # 确认分析菜单包含「批次 / 班次视图」入口
        action_texts = []
        for menu in win.menuBar().findChildren(type(win.menuBar().addMenu(""))):
            for act in menu.actions():
                action_texts.append(act.text())
        assert "批次 / 班次视图" in action_texts
    finally:
        win.close()
