"""
MSA 测量系统分析页 — 含图表嵌入
"""

from typing import Any
import pandas as pd

from core.numeric_cache import cached_numeric
import numpy as np

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QDoubleSpinBox, QGroupBox, QFormLayout,
    QTableWidget, QSplitter, QHeaderView,
    QMenu, QMessageBox,
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont

from core.gauge_gate import extract_msa_metrics
from core.i18n import i18n
from ui.tabs.base_tab import BaseAnalysisTab
from ui.theme import BUTTON_SECONDARY, BUTTON_PRIMARY_STRETCH
from ui.font_config import get_ui_font
from core.formatting import format_pvalue
from output.chart_engine import create_histogram


class MSATab(BaseAnalysisTab):

    def __init__(self, parent=None):
        self._gauge_monitor = None
        self._gauge_submit = None
        self._project_context = None
        super().__init__(parent)
        self._setup_ui()

    def set_project_context(self, ctx):
        self._project_context = ctx
        self.refresh_characteristics()

    def refresh_characteristics(self):
        """刷新可选质量特性下拉列表。"""
        if not hasattr(self, "qc_combo"):
            return
        current = self.qc_combo.currentData()
        self.qc_combo.blockSignals(True)
        self.qc_combo.clear()
        self.qc_combo.addItem(i18n.tr("msa.qc_none"), "")
        if self._project_context is not None:
            for qc in self._project_context.characteristics:
                label = f"{qc.id} · {qc.name}" if qc.name else qc.id
                self.qc_combo.addItem(label, qc.id)
        if current:
            idx = self.qc_combo.findData(current)
            if idx >= 0:
                self.qc_combo.setCurrentIndex(idx)
        self.qc_combo.blockSignals(False)

    def _on_bind_qc_clicked(self) -> None:
        self.bind_conclusion_to_characteristic()

    def bind_conclusion_to_characteristic(self, qc_id: str = "", *, reason: str = ""):
        """把当前 MSA/GR&R 结论绑定到指定质量特性（写入标准版本与账本）。"""
        ctx = self._project_context
        if ctx is None:
            QMessageBox.warning(self, "无项目上下文", "请先保存/加载一个 .qap 项目")
            return None
        if not self.current_result:
            QMessageBox.warning(self, "尚无分析结果", "请先运行一次 MSA/GR&R 分析")
            return None
        target_qc = str(qc_id or self.qc_combo.currentData() or "").strip()
        if not target_qc:
            col = self.measure_col.currentText().strip() if hasattr(self, "measure_col") else ""
            matched = ctx.find_characteristic_by_column(col) if col else None
            target_qc = matched.id if matched is not None else ""
        if not target_qc:
            QMessageBox.warning(self, "未选择特性", "请先在「关联特性」中选择一个质量特性")
            return None
        metrics = extract_msa_metrics(self.current_result.get("result") or {})
        method = str(self.current_result.get("analysis_type") or metrics["method"])
        record = ctx.record_msa_conclusion(
            target_qc,
            method=method,
            grr_pct_tv=metrics["grr_pct_tv"],
            grr_pct_tol=metrics["grr_pct_tol"],
            ndc=metrics["ndc"],
            acceptance_status=metrics["acceptance_status"],
            acceptance_message=metrics["acceptance_message"],
            change_reason=reason or f"MSA ({method}) 结论绑定",
            changed_by="user",
        )
        win = self.window()
        if hasattr(win, "_refresh_characteristic_views"):
            win._refresh_characteristic_views()
        return record

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)

        self.title_label = QLabel(i18n.tr("msa.title"))
        self.title_label.setFont(QFont(get_ui_font(), 18, QFont.DemiBold))
        layout.addWidget(self.title_label)
        layout.addSpacing(4)

        splitter = QSplitter(Qt.Vertical)

        top = QWidget()
        top_layout = QHBoxLayout(top)
        top_layout.setSpacing(10)
        top_layout.setContentsMargins(0, 0, 0, 0)

        config_group = QGroupBox("分析配置")
        config_layout = QFormLayout(config_group)
        config_layout.setContentsMargins(10, 10, 10, 10)

        self.method_combo = QComboBox()
        self.method_combo.addItems(["量具R&R (交叉)", "量具R&R (嵌套)", "EMP 方法", "偏倚分析", "线性分析", "属性一致性分析", "Type 1 量具研究"])
        config_layout.addRow("分析方法:", self.method_combo)

        self.measure_col = QComboBox()
        config_layout.addRow("测量列:", self.measure_col)

        self.qc_combo = QComboBox()
        self.qc_combo.addItem(i18n.tr("msa.qc_none"), "")
        config_layout.addRow(i18n.tr("msa.qc_label"), self.qc_combo)

        self.bind_qc_btn = QPushButton(i18n.tr("msa.bind_btn"))
        self.bind_qc_btn.setStyleSheet(BUTTON_SECONDARY)
        self.bind_qc_btn.clicked.connect(self._on_bind_qc_clicked)
        config_layout.addRow(self.bind_qc_btn)

        self.gauge_online_btn = QPushButton("量具在线监控")
        self.gauge_online_btn.setStyleSheet(BUTTON_SECONDARY)
        self.gauge_online_btn.setToolTip(
            "标准件重复性/偏倚滚动监控与 MPC 图（v4.4.0 B2）")
        self.gauge_online_btn.clicked.connect(self._open_gauge_online)
        config_layout.addRow(self.gauge_online_btn)

        self.sheet_combo = QComboBox()
        self.sheet_combo.setMinimumWidth(140)
        self.sheet_combo.currentTextChanged.connect(self._on_sheet_changed)
        config_layout.addRow("Sheet:", self.sheet_combo)

        self.part_col = QComboBox()
        config_layout.addRow("零件列:", self.part_col)

        self.operator_col = QComboBox()
        config_layout.addRow("操作员列:", self.operator_col)

        self.tolerance_spin = QDoubleSpinBox()
        self.tolerance_spin.setRange(0, 1e9)
        self.tolerance_spin.setDecimals(4)
        self.tolerance_spin.setValue(1.0)
        config_layout.addRow("公差:", self.tolerance_spin)

        self.ref_spin = QDoubleSpinBox()
        self.ref_spin.setRange(0, 1e9)
        self.ref_spin.setDecimals(4)
        config_layout.addRow("参考值:", self.ref_spin)

        self.run_btn = QPushButton(i18n.tr("msa.run_btn"))
        self.run_btn.setFont(QFont(get_ui_font(), 12))
        self.run_btn.setMinimumHeight(44)
        self.run_btn.setCursor(Qt.PointingHandCursor)
        self.run_btn.setStyleSheet(BUTTON_PRIMARY_STRETCH)
        self.run_btn.clicked.connect(self.run_and_display)
        config_layout.addRow(self.run_btn)

        self.save_png_btn = QPushButton(i18n.tr("msa.save_png"))
        self.save_png_btn.setFont(QFont(get_ui_font(), 12))
        self.save_png_btn.setMinimumHeight(40)
        self.save_png_btn.setCursor(Qt.PointingHandCursor)
        self.save_png_btn.setStyleSheet(BUTTON_SECONDARY)
        self.save_png_btn.clicked.connect(self._on_save_png)
        config_layout.addRow(self.save_png_btn)

        self.export_btn = QPushButton(i18n.tr("msa.export_btn"))
        self.export_btn.setFont(QFont(get_ui_font(), 12))
        self.export_btn.setMinimumHeight(44)
        self.export_btn.setCursor(Qt.PointingHandCursor)
        self.export_btn.setStyleSheet(BUTTON_PRIMARY_STRETCH)
        self.export_btn.clicked.connect(self.export_clicked.emit)
        config_layout.addRow(self.export_btn)

        top_layout.addWidget(config_group)


        self.data_table = QTableWidget()
        self.data_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.data_table.horizontalHeader().setStretchLastSection(True)
        self.data_table.horizontalHeader().setMinimumSectionSize(70)
        self.data_table.setAlternatingRowColors(True)
        self.data_table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.data_table.setSelectionBehavior(QTableWidget.SelectColumns)
        self.data_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.data_table.customContextMenuRequested.connect(self._on_context_menu)
        top_layout.addWidget(self.data_table, 1)

        splitter.addWidget(top)

        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(6)

        self.result_label = QLabel(i18n.tr("msa.result"))
        self.result_label.setFont(QFont(get_ui_font(), 13))
        bottom_layout.addWidget(self.result_label)

        self.mount_results(bottom_layout)
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        layout.addWidget(splitter)

    # ------------------------------------------------------------ 量具在线（v4.4.0 B2）
    def set_gauge_context(self, monitor, submit_measurement=None):
        """接入主窗口的量具监控器与测量管线（四通道统一入口）。"""
        self._gauge_monitor = monitor
        self._gauge_submit = submit_measurement

    def _open_gauge_online(self):
        if self._gauge_monitor is None:
            QMessageBox.warning(self, "量具在线监控",
                                "未接入量具监控（请从主界面进入后使用）")
            return
        from ui.dialogs.gauge_online_dialog import GaugeOnlineDialog

        dialog = GaugeOnlineDialog(self._gauge_monitor, self,
                                   submit_measurement=self._gauge_submit)
        dialog.exec()

    def set_data(self, df: pd.DataFrame, parsed_info: dict[str, Any]):
        self.df = df
        self.parsed_info = parsed_info
        self.measure_col.clear()
        self.measure_col.addItems(list(df.columns))

        all_cols = list(df.columns)
        self.part_col.clear()
        self.part_col.addItems(all_cols)
        self.operator_col.clear()
        self.operator_col.addItems(all_cols)

        self._populate_preview_table(df)

    def validate_params(self) -> tuple:
        if self.df is None:
            return False, "请先导入数据文件"
        measure = self.measure_col.currentText()
        if not measure:
            return False, "请选择测量列（可点击右侧表格列标题快速选择）"
        method = self.method_combo.currentText()
        try:
            if "R&R" in method or "属性一致性" in method or "线性" in method:
                part = self.part_col.currentText()
                if part:
                    parts = self.df[part].dropna().unique()
                    if len(parts) < 2:
                        return False, f"零件列 '{part}' 至少需要2个不同零件，当前：{len(parts)}"
                elif "线性" in method:
                    return False, "线性分析需要选择零件列"
                elif "R&R" in method:
                    return False, "请选择零件列（可右键点击表格列标题设为零件列）"
            if "R&R" in method or "属性一致性" in method:
                operator = self.operator_col.currentText()
                if operator:
                    ops = self.df[operator].dropna().unique()
                    if len(ops) < 2:
                        return False, f"操作员列 '{operator}' 至少需要2个不同操作员，当前：{len(ops)}"
                elif "R&R" in method:
                    return False, "请选择操作员列（可右键点击表格列标题设为操作员列）"
        except KeyError as e:
            return False, f"列选择错误：{e} 在当前数据表中不存在，请点击表格列标题重新选择"
        if "Type 1" in method:
            reference = self.ref_spin.value()
            if reference == 0.0:
                return False, "Type 1 量具研究需要设置参考值（真值）"
            data = cached_numeric(self.df, measure).dropna()
            if len(data) < 5:
                return False, f"Type 1 量具研究至少需要 5 个观测值，当前 {len(data)}"
        return True, ""

    def run_and_display(self) -> dict[str, Any]:
        from ui.present import present_analysis
        return present_analysis(self, self._msa_job)

    def run_analysis(self) -> dict[str, Any]:
        finished = self._msa_job()()
        self.current_result = finished
        return finished

    def _msa_job(self):
        from analysis.msa import gage_rr, linearity_bias, attribute_agree, type1_study, emp

        method = self.method_combo.currentText()
        measure = self.measure_col.currentText()
        part = self.part_col.currentText()
        operator = self.operator_col.currentText()
        tolerance = self.tolerance_spin.value()
        reference = self.ref_spin.value()
        frame = self.df

        def compute():
            return _compute_msa(
                frame, method, measure, part, operator, tolerance, reference,
                gage_rr, linearity_bias, attribute_agree, type1_study, emp)
        return compute

    def display_result(self, analysis: dict[str, Any] | None = None):
        if analysis is None:
            analysis = self.current_result
        result = analysis.get("result", {})
        lines = [f"=== {analysis.get('analysis_type', 'MSA')} ===\n"]

        measure = analysis.get("params", {}).get("measurement", "")
        if self.df is not None and measure:
            try:
                raw = cached_numeric(self.df, measure).dropna().values
                self._render_chart(raw)
            except Exception:
                self._clear_canvas()

        vc = result.get("variance_components", {})
        if vc:
            lines.append("【方差分量】")
            for k, v in vc.items():
                lines.append(f"  {k}: {v}")
        pct = result.get("percentages", {})
        if pct:
            lines.append("\n【变异百分比】")
            for k, v in pct.items():
                lines.append(f"  {k}: {v}%")
        ndc = result.get("ndc", "")
        if ndc:
            lines.append(f"\n  NDC: {ndc}")
        acceptance = result.get("acceptance", {})
        if acceptance:
            lines.append("\n【判定】")
            lines.append(f"  {acceptance.get('message', '')} ({acceptance.get('level', '')})")
        if "kappa" in result:
            lines.append(f"\n  Kappa: {result.get('kappa', '')}")
            lines.append(f"  {result.get('kappa_interpretation', '')}")
            lines.append(f"  一致率: {result.get('agreement_rate', '')}%")
            if "effective_kappa" in result:
                lines.append(f"  有效 Kappa: {result.get('effective_kappa', '')}")
        if "discrimination_grade" in result:
            dg = result.get("discrimination_grade", {})
            lines.append("\n【分辨力分级】")
            lines.append(f"  等级: {dg.get('grade', '')} 级 ({dg.get('level', '')})")
            lines.append(f"  {dg.get('description', '')}")
        if "wheeler_criteria" in result:
            lines.append("\n【Wheeler 判异准则】")
            for c in result.get("wheeler_criteria", []):
                status = "✓" if c.get("status") == "pass" else "✗"
                lines.append(f"  {status} {c.get('name', '')}: {c.get('detail', '')}")
        if "uncertainty" in result:
            unc = result.get("uncertainty", {})
            lines.append("\n【不确定度预算 (GUM)】")
            lines.append(f"  合成不确定度: {unc.get('combined_uncertainty', '')}")
            lines.append(f"  扩展不确定度 (k={unc.get('coverage_factor', '')}): {unc.get('expanded_uncertainty', '')}")
            if unc.get("tolerance_ratio") is not None:
                lines.append(f"  公差比: {unc.get('tolerance_ratio', '')}")
            lines.append(f"  {unc.get('interpretation', '')}")
        if "mean_bias" in result:
            lines.append(f"\n  平均偏倚: {result.get('mean_bias', '')}")
            pv = result.get('p_value', '')
            pv_str = format_pvalue(pv) if isinstance(pv, (int, float)) else str(pv)
            lines.append(f"  p值: {pv_str}")
        cap = result.get("capability", {})
        if cap:
            lines.append("\n【Type 1 能力指标】")
            lines.append(f"  Cg: {cap.get('cg', '')}")
            lines.append(f"  Cgk: {cap.get('cgk', '')}")
            lines.append(f"  偏倚: {cap.get('bias', '')} ({cap.get('bias_pct', '')}%)")
            lines.append(f"  可接受: {'是' if cap.get('is_capable') else '否'}")
        bias_test = result.get("bias_test", {})
        if bias_test:
            lines.append("\n【偏倚 t 检验】")
            lines.append(f"  平均偏倚: {bias_test.get('mean_bias', '')}")
            pv = bias_test.get('p_value', '')
            pv_str = format_pvalue(pv) if isinstance(pv, (int, float)) else str(pv)
            lines.append(f"  p值: {pv_str}")
            lines.append(f"  结论: {bias_test.get('interpretation', '')}")

        self.result_text.setPlainText("\n".join(lines))
        self.result_text.update()
        self._switch_result_view(0)
        self.result_text.update()

    def _render_chart(self, raw_data: np.ndarray):
        try:
            fig = create_histogram(raw_data, title="测量数据分布", options=self._chart_options)
            self._render_figure(fig)
            self._add_chart_toolbar()
            self.set_chart_type("直方图")
        except Exception as e:
            self._clear_canvas()
            err_label = QLabel(f"图表渲染失败: {e}")
            err_label.setStyleSheet("color: #E00000; padding: 12px;")
            err_label.setWordWrap(True)
            self.chart_layout.addWidget(err_label)


    def _on_header_clicked(self, index: int):
        item = self.data_table.horizontalHeaderItem(index)
        if item is None:
            return
        col_name = item.text()
        combo_items = [self.measure_col.itemText(i) for i in range(self.measure_col.count())]
        if col_name in combo_items:
            self.measure_col.setCurrentText(col_name)
            self.data_table.selectColumn(index)

    def _on_context_menu(self, pos):
        vp = self.data_table.viewport()
        vp_pos = vp.mapFrom(self, pos)
        col = self.data_table.columnAt(vp_pos.x())
        if col < 0:
            return
        item = self.data_table.horizontalHeaderItem(col)
        if item is None:
            return
        col_name = item.text()
        is_numeric = col_name in [self.measure_col.itemText(i) for i in range(self.measure_col.count())]
        menu = QMenu(self)
        act_part = menu.addAction(f"{i18n.tr('msa.set_part')}: {col_name}")
        act_op = menu.addAction(f"{i18n.tr('msa.set_operator')}: {col_name}")
        if is_numeric:
            act_measure = menu.addAction(f"{i18n.tr('msa.set_measure')}: {col_name}")
        else:
            act_measure = None
        action = menu.exec(vp.mapToGlobal(vp_pos))
        if action == act_part:
            self.part_col.setCurrentText(col_name)
        elif action == act_op:
            self.operator_col.setCurrentText(col_name)
        elif act_measure and action == act_measure:
            self.measure_col.setCurrentText(col_name)

    def refresh_texts(self):
        self.title_label.setText(i18n.tr("msa.title"))
        self.run_btn.setText(i18n.tr("msa.run_btn"))
        self.result_label.setText(i18n.tr("msa.result"))


def _compute_msa(frame, method, measure, part, operator, tolerance, reference,
                 gage_rr, linearity_bias, attribute_agree, type1_study, emp) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if "R&R" in method and "交叉" in method:
        result = gage_rr.analyze_crossed(frame, measure, part, operator, tolerance)
    elif "R&R" in method and "嵌套" in method:
        result = gage_rr.analyze_nested(frame, measure, part, operator, tolerance)
    elif "EMP" in method:
        result = emp.analyze_crossed(frame, measure, part, operator, tolerance)
    elif "偏倚" in method:
        data = cached_numeric(frame, measure).dropna()
        result = linearity_bias.analyze_bias(data, reference)
    elif "线性" in method:
        result = linearity_bias.analyze_linearity(frame, measure, part)
    elif "属性一致性" in method:
        result = attribute_agree.analyze(frame, measure, part, operator)
    elif "Type 1" in method:
        data = cached_numeric(frame, measure).dropna()
        result = type1_study.analyze(data, reference, tolerance=tolerance)
    return {
        "analysis_type": method,
        "params": {"measurement": measure, "part": part, "operator": operator,
                   "tolerance": tolerance, "method": method},
        "result": result,
        "chart_data": result,
    }
