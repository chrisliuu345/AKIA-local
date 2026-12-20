"""质量特性绑定控制计划、规格限、控制限与 MSA 结论测试（v4.8.0）。"""

from core.evidence_ledger import EvidenceLedger
from core.gauge_study import GaugeMonitor, GaugeStudyPolicy
from core.project_context import ProjectContext, QualityCharacteristic


class TestCharacteristicBinding:
    def test_bind_cp_spec_ctrl_msa_and_bundle(self):
        ledger = EvidenceLedger()
        ctx = ProjectContext(project_name="V480")
        ctx.event_sink = lambda etype, refs, payload: ledger.append(
            etype, actor="engineer", object_refs=refs, payload=payload
        )
        ctx.set_control_plan([
            {
                "工序编号": "OP20",
                "工序名称": "CNC加工",
                "特性(产品/过程)": "孔径",
                "规格/公差": "8.0±0.02mm",
                "测量方法": "气动量仪",
                "样本量": "5",
                "抽样频率": "每小时",
                "控制方法": "XBar-R",
                "反应计划": "调整刀补",
            }
        ], change_reason="初始控制计划")

        qc = ctx.bind_control_plan_characteristic(
            "OP20|孔径",
            "QC-BORE",
            name="孔径",
            process="CNC加工",
            usl=8.02,
            lsl=7.98,
            target=8.00,
            unit="mm",
            data_source="孔径_mm",
            spc_method="XBar-R",
            gauge_id="G1:ch1",
            change_reason="绑定孔径规格",
        )
        ctx.record_characteristic_control_limit(
            qc.id,
            cl=8.00,
            ucl=8.015,
            lcl=7.985,
            chart_type="XBar-R",
            subgroup_size=5,
            change_reason="试产控制限",
        )
        msa_rec = ctx.record_msa_conclusion(
            qc.id,
            method="Gage R&R (交叉)",
            grr_pct_tv=12.5,
            grr_pct_tol=9.8,
            ndc=7,
            acceptance_status="marginal",
            acceptance_message="条件接受",
            gauge_id="G1:ch1",
            change_reason="年度 GR&R 复核",
        )

        monitor = GaugeMonitor()
        monitor.set_policy(GaugeStudyPolicy(
            gauge_id="G1:ch1", expected_value=8.0, window_n=5,
            drift_rule={"bias_limit": 0.01},
        ))
        monitor.ingest_values("G1:ch1", [8.001, 8.000, 7.999, 8.001, 8.000])

        bundle = ctx.get_characteristic_bundle(qc.id, gauge_monitor=monitor)
        assert bundle["characteristic_id"] == "QC-BORE"
        assert bundle["control_plan_row"]["工序编号"] == "OP20"
        assert bundle["spec_limit"]["usl"] == 8.02
        assert bundle["spec_limit"]["lsl"] == 7.98
        assert bundle["control_limit"]["ucl"] == 8.015
        assert bundle["msa_record_id"] == msa_rec.record_id
        assert bundle["msa_conclusion"]["grr_pct_tv"] == 12.5
        assert bundle["msa_conclusion"]["ndc"] == 7
        assert bundle["online_gauge"]["state"] == "ok"

        # 标准变更均写入哈希链账本
        std_events = [e for e in ledger.events if e.event_type == "standard_changed"]
        types = {e.payload["object_type"] for e in std_events}
        assert {"control_plan_row", "spec_limit", "control_limit", "msa_conclusion"} <= types

    def test_find_characteristic_by_column_and_roundtrip(self):
        ctx = ProjectContext(project_name="Roundtrip")
        ctx.add_characteristic(QualityCharacteristic(
            id="QC-01",
            name="外径",
            data_source="OD_col",
            cp_row_key="OP10|外径",
            gauge_id="CALIPER-01",
            usl=10.2,
            lsl=9.8,
        ))
        assert ctx.find_characteristic_by_column("OD_col").id == "QC-01"
        assert ctx.find_characteristic_by_column("外径").id == "QC-01"
        assert ctx.find_characteristic_by_column("QC-01").id == "QC-01"

        restored = ProjectContext.from_dict(ctx.to_dict())
        qc = restored.get_characteristic("QC-01")
        assert qc is not None
        assert qc.cp_row_key == "OP10|外径"
        assert qc.gauge_id == "CALIPER-01"
