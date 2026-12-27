"""
生产线平衡分析页 — 山积图 + 自动平衡建议
"""

from typing import Any

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QDoubleSpinBox, QGroupBox, QFormLayout, QSpinBox, QCheckBox,
    QTableWidget, QTableWidgetItem, QSplitter, QHeaderView,
    QMessageBox,
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from ui.widgets.chart_canvas import ChartCanvas
from matplotlib.figure import Figure
import matplotlib.pyplot as plt

from core.i18n import i18n
from ui.tabs.base_tab import BaseAnalysisTab
from ui.theme import BUTTON_PRIMARY_STRETCH, BUTTON_SECONDARY
from ui.theme import colors as theme_colors
from ui.font_config import get_ui_font
from core.data_objects import Process
from analysis.ie.chain import apply_confirmed_standard_times, bundle_balance
from analysis.ie.line_balance import LineBalanceEngine
from ui.worker import run_in_worker
from core.skill_matrix import SkillMatrix


class LineBalanceTab(BaseAnalysisTab):

    def __init__(self, parent=None):
        self.ie_processes: list[Process] = []
        self._skill_matrix: SkillMatrix | None = None
        self._skill_saver = None
        self._skill_record_step = None
        self._last_skill_plan = None
        self._project_context = None
        self._balance_record_step = None
        self._analysis_processes: list[Process] = []
        self._last_balance_bundle = None
        super().__init__(parent)
        self._setup_ui()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)

        self.title_label = QLabel(i18n.tr("ie.line_balance.title"))
        self.title_label.setFont(QFont(get_ui_font(), 18, QFont.DemiBold))
        layout.addWidget(self.title_label)
        layout.addSpacing(4)

        splitter = QSplitter(Qt.Vertical)

        top = QWidget()
        top_layout = QHBoxLayout(top)
        top_layout.setSpacing(10)
        top_layout.setContentsMargins(0, 0, 0, 0)

        config_group = QGroupBox("分析参数")
        config_layout = QFormLayout(config_group)
        config_layout.setContentsMargins(10, 10, 10, 10)

        self.takt_spin = QDoubleSpinBox()
        self.takt_spin.setRange(0, 1e7)
        self.takt_spin.setValue(0)
        self.takt_spin.setDecimals(1)
        self.takt_spin.setSuffix(" s")
        self.takt_spin.setSpecialValueText(" 自动 (瓶颈CT)")
        config_layout.addRow("目标节拍:", self.takt_spin)

        self.use_standard_check = QCheckBox(i18n.tr(
            "ie.line_balance.use_standard", "采用已确认标准工时"))
        self.use_standard_check.setToolTip(i18n.tr(
            "ie.line_balance.use_standard_tip",
            "勾选后，用项目里该工序现行标准工时替换导入的 CT，再计算平衡率"))
        config_layout.addRow(self.use_standard_check)
        self.standard_coverage_label = QLabel("")
        self.standard_coverage_label.setWordWrap(True)
        self.standard_coverage_label.setStyleSheet("color: #737373; font-size: 11px;")
        config_layout.addRow(self.standard_coverage_label)

        self.btn_analyze = QPushButton(i18n.tr("ie.run_btn"))
        self.btn_analyze.setStyleSheet(BUTTON_PRIMARY_STRETCH)
        self.btn_analyze.setCursor(Qt.PointingHandCursor)
        self.btn_analyze.setMinimumHeight(44)
        self.btn_analyze.setFont(QFont(get_ui_font(), 12))
        self.btn_analyze.clicked.connect(self._on_one_click_analyze)
        config_layout.addRow(self.btn_analyze)

        self.headcount_spin = QSpinBox()
        self.headcount_spin.setRange(0, 999)
        self.headcount_spin.setValue(0)
        self.headcount_spin.setSuffix(" 人")
        self.headcount_spin.setSpecialValueText(" 自动 (矩阵人数)")
        config_layout.addRow("可用人数:", self.headcount_spin)

        skills_row = QHBoxLayout()
        self.btn_skill_matrix = QPushButton("技能矩阵…")
        self.btn_skill_matrix.setStyleSheet(BUTTON_SECONDARY)
        self.btn_skill_matrix.setToolTip("人员×工序熟练度 + 工序最低等级（v4.4.0 B5）")
        self.btn_skill_matrix.clicked.connect(self._open_skill_matrix)
        self.btn_skill_schedule = QPushButton("技能约束排班")
        self.btn_skill_schedule.setStyleSheet(BUTTON_SECONDARY)
        self.btn_skill_schedule.clicked.connect(self._run_skill_schedule)
        skills_row.addWidget(self.btn_skill_matrix)
        skills_row.addWidget(self.btn_skill_schedule)
        config_layout.addRow(skills_row)

        case_row = QHBoxLayout()
        self.btn_skill_baseline = QPushButton("记入案例（基线）")
        self.btn_skill_baseline.setStyleSheet(BUTTON_SECONDARY)
        self.btn_skill_baseline.clicked.connect(
            self._on_skill_baseline_clicked)
        self.btn_skill_remeasure = QPushButton("记入案例（复测）")
        self.btn_skill_remeasure.setStyleSheet(BUTTON_SECONDARY)
        self.btn_skill_remeasure.clicked.connect(
            self._on_skill_remeasure_clicked)
        case_row.addWidget(self.btn_skill_baseline)
        case_row.addWidget(self.btn_skill_remeasure)
        config_layout.addRow(case_row)

        balance_case = QHBoxLayout()
        self.btn_balance_baseline = QPushButton(i18n.tr(
            "ie.line_balance.record_baseline", "标准工时平衡记入基线"))
        self.btn_balance_baseline.setStyleSheet(BUTTON_SECONDARY)
        self.btn_balance_baseline.clicked.connect(
            self._on_balance_baseline_clicked)
        self.btn_balance_retest = QPushButton(i18n.tr(
            "ie.line_balance.record_retest", "标准工时平衡记入复测"))
        self.btn_balance_retest.setStyleSheet(BUTTON_SECONDARY)
        self.btn_balance_retest.clicked.connect(
            self._on_balance_retest_clicked)
        balance_case.addWidget(self.btn_balance_baseline)
        balance_case.addWidget(self.btn_balance_retest)
        config_layout.addRow(balance_case)

        self.skill_status_label = QLabel("技能矩阵: 未接入")
        self.skill_status_label.setStyleSheet("color: #737373; font-size: 11px;")
        self.skill_status_label.setWordWrap(True)
        config_layout.addRow(self.skill_status_label)

        self.skill_result_table = QTableWidget(0, 4)
        self.skill_result_table.setHorizontalHeaderLabels(
            ["工序", "操作员", "开始(s)", "结束(s)"])
        self.skill_result_table.setMaximumHeight(150)
        self.skill_result_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.Stretch)
        config_layout.addRow(self.skill_result_table)

        top_layout.addWidget(config_group)



        preview_group = QGroupBox("工序数据预览")
        preview_layout = QVBoxLayout(preview_group)
        self.preview_table = QTableWidget()
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        preview_layout.addWidget(self.preview_table)
        self.preview_label = QLabel("")
        self.preview_label.setStyleSheet("color: #888; font-size: 11px;")
        preview_layout.addWidget(self.preview_label)
        top_layout.addWidget(preview_group, 1)

        splitter.addWidget(top)

        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)

        self.mount_results(bottom_layout, text=False, table=True, save_png=True)

        splitter.addWidget(bottom)
        splitter.setSizes([280, 520])
        layout.addWidget(splitter, 1)

    def set_raw_data(self, *args, **kwargs):
        pass

    def set_ie_data(self, processes: list[Process]):
        self.ie_processes = processes
        # 换了工序表，上一次的分析输入和证据包就不再对应当前数据。
        self._analysis_processes = []
        self._last_balance_bundle = None
        self.standard_coverage_label.setText("")
        self._populate_preview(processes)

    def _populate_preview(self, processes: list[Process]):
        cols = ["工序编号", "工序名称", "设备", "CT(s)", "人数", "前置工序"]
        self.preview_table.setColumnCount(len(cols))
        self.preview_table.setHorizontalHeaderLabels(cols)
        rows = min(50, len(processes))
        self.preview_table.setRowCount(rows)
        for i in range(rows):
            p = processes[i]
            vals = [p.process_id, p.process_name, p.equipment,
                    f"{p.cycle_time:.1f}", str(p.labor_count),
                    ",".join(p.predecessors)]
            for j, val in enumerate(vals):
                self.preview_table.setItem(i, j, QTableWidgetItem(val))
        with_ct = sum(1 for p in processes if p.cycle_time > 0)
        self.preview_label.setText(
            f"工序: {len(processes)} 个 | 含CT: {with_ct} 个 | "
            f"ΣCT: {sum(p.cycle_time for p in processes):.1f}s"
        )

    # ------------------------------------------------------------ 技能约束（v4.4.0 B5）
    def set_balance_context(self, context, record_step=None):
        """接入项目上下文，以及把标准工时线平衡记入案例和证据账本的回调。"""
        self._project_context = context
        self._balance_record_step = record_step

    def set_skill_context(self, matrix, save_callback=None, record_step=None):
        """接入技能矩阵、保存回调与"记入案例"回调。"""
        self._skill_matrix = matrix
        self._skill_saver = save_callback
        self._skill_record_step = record_step
        self._refresh_skill_status()

    def _refresh_skill_status(self) -> None:
        matrix = self._skill_matrix
        if matrix is None:
            self.skill_status_label.setText("技能矩阵: 未接入")
            return
        if not len(matrix):
            self.skill_status_label.setText(
                "技能矩阵: 空（点击「技能矩阵…」录入人员技能与工序要求）")
            return
        self.skill_status_label.setText(
            f"技能矩阵: {len(matrix)} 条 · 工序要求 {len(matrix.requirements)} 条"
            f" · 指纹 {matrix.fingerprint()[:20]}…")

    def _open_skill_matrix(self):
        if not callable(self._skill_saver):
            QMessageBox.information(self, "技能矩阵",
                                    "未接入主窗口，无法保存技能矩阵")
            return
        from ui.dialogs.skill_matrix_dialog import SkillMatrixDialog

        dialog = SkillMatrixDialog(self._skill_matrix or SkillMatrix(), self,
                                   on_save=self._skill_saver)
        dialog.exec()
        self._refresh_skill_status()

    def _run_skill_schedule(self):
        if not self.ie_processes:
            QMessageBox.warning(self, "无数据", "请先导入包含工序表的 Excel 文件")
            return
        matrix = self._skill_matrix
        if matrix is None or not len(matrix):
            QMessageBox.warning(self, "技能矩阵", "请先录入技能矩阵再排班")
            return
        takt = self.takt_spin.value() if self.takt_spin.value() > 0 else None
        try:
            plan = LineBalanceEngine.schedule_with_skills(
                self.ie_processes, takt, matrix,
                headcount=self.headcount_spin.value() or None)
        except ValueError as exc:
            QMessageBox.warning(self, "排班失败", str(exc))
            return
        self._last_skill_plan = plan
        self.current_result = {
            "analysis_type": "技能约束线平衡",
            "params": {"takt": plan.constraints.get("takt_s"),
                       "skill_fingerprint": plan.plan_ref,
                       "headcount_required": plan.constraints.get(
                           "headcount_required")},
            "result": plan.to_dict(),
        }
        table = self.skill_result_table
        table.setRowCount(len(plan.assignments))
        for row, item in enumerate(plan.assignments):
            values = (item["process_id"], item["operator"],
                      f"{item['start_s']:.1f}", f"{item['end_s']:.1f}")
            for column, value in enumerate(values):
                table.setItem(row, column, QTableWidgetItem(str(value)))
        rate_before = plan.balance_rate_before
        rate_after = plan.balance_rate_after
        self.skill_status_label.setText(
            f"排班: 工位 {plan.constraints.get('headcount_required')} · "
            f"平衡率 {rate_before:.2%} → "
            + (f"{rate_after:.2%}" if rate_after is not None else "不可行")
            + (f" · 不可行明细 {len(plan.unmet)} 条" if plan.unmet else "")
            + f" · 指纹 {plan.plan_ref[:20]}…")
        if plan.unmet:
            QMessageBox.warning(
                self, "技能约束排班（部分不可行）",
                "以下工位/约束未能满足：\n- " + "\n- ".join(plan.unmet[:6]))
        else:
            QMessageBox.information(self, "技能约束排班", "排班可行，已输出可执行建议")
        self.analysis_completed.emit()

    @staticmethod
    def _process_frame(processes: list[Process]):
        import pandas as pd

        return pd.DataFrame([{
            "process_id": p.process_id, "process_name": p.process_name,
            "cycle_time": p.cycle_time, "labor_count": p.labor_count,
            "predecessors": "、".join(p.predecessors or []),
        } for p in processes])

    def _on_skill_baseline_clicked(self, checked: bool = False) -> None:
        self._record_skill_result("baseline")

    def _on_skill_remeasure_clicked(self, checked: bool = False) -> None:
        self._record_skill_result("re_measure")

    def _record_skill_result(self, phase: str):
        if self._last_skill_plan is None:
            QMessageBox.information(self, "记入案例", "请先运行「技能约束排班」")
            return
        if not callable(self._skill_record_step):
            QMessageBox.information(self, "记入案例", "未接入主窗口，无法记入案例")
            return
        frame = self._process_frame(self.ie_processes)
        try:
            self._skill_record_step(phase, self._last_skill_plan.to_dict(), frame)
        except ValueError as exc:
            QMessageBox.warning(self, "记入案例失败", str(exc))
            return
        label = "基线" if phase == "baseline" else "复测"
        QMessageBox.information(
            self, "记入案例",
            f"技能约束排班已记入案例{label}（凭证含技能矩阵指纹）")

    def _show_standard_coverage(self, applied: list) -> None:
        if not self.use_standard_check.isChecked():
            self.standard_coverage_label.setText("")
            return
        uncovered = (self._last_balance_bundle or {}).get("uncovered_process_ids") or []
        total = len(applied) + len(uncovered)
        text = f"标准工时覆盖 {len(applied)}/{total} 道工序"
        if uncovered:
            text += f"；仍用导入 CT：{'、'.join(uncovered)}（不能记入基线/复测）"
        self.standard_coverage_label.setText(text)

    def _on_balance_baseline_clicked(self, checked: bool = False) -> None:
        self._record_standard_balance("baseline")

    def _on_balance_retest_clicked(self, checked: bool = False) -> None:
        self._record_standard_balance("re_measure")

    def _record_standard_balance(self, phase: str):
        bundle = self._last_balance_bundle or {}
        records = bundle.get("records") or []
        if not any(item.get("source") == "confirmed_standard_time" for item in records):
            QMessageBox.information(
                self, "记入案例",
                "请先勾选「采用已确认标准工时」并重新分析")
            return
        uncovered = bundle.get("uncovered_process_ids") or []
        if uncovered:
            # 混用导入 CT 的平衡率不能当作“标准工时基线”，否则前后对比口径不一。
            QMessageBox.warning(
                self, "记入案例",
                "以下工序没有现行标准工时，仍在使用导入的 CT：\n"
                + "、".join(uncovered)
                + "\n请先在工时研究中保存这些工序的标准工时，再记入案例。")
            return
        if not callable(self._balance_record_step):
            QMessageBox.information(self, "记入案例", "未接入主窗口，无法记入案例")
            return
        try:
            self._balance_record_step(phase, bundle)
        except ValueError as exc:
            QMessageBox.warning(self, "记入案例失败", str(exc))
            return
        label = "基线" if phase == "baseline" else "复测"
        QMessageBox.information(
            self, "记入案例",
            f"标准工时线平衡已记入案例{label}，并写入证据账本")

    def _on_one_click_analyze(self):
        if not self.ie_processes:
            QMessageBox.warning(self, "无数据", "请先导入包含工序表的 Excel 文件")
            return

        takt = self.takt_spin.value() if self.takt_spin.value() > 0 else None
        processes = list(self.ie_processes)
        applied: list[dict[str, Any]] = []
        if self.use_standard_check.isChecked():
            standards = getattr(self._project_context, "standards", None)
            if standards is None:
                QMessageBox.warning(self, "无项目上下文", "请先保存或加载一个项目，再采用标准工时")
                return
            processes, applied = apply_confirmed_standard_times(processes, standards)
            if not applied:
                QMessageBox.warning(
                    self, "无标准工时",
                    "当前工序没有现行标准工时。请先在工时研究中保存标准工时。")
                return
        result = run_in_worker(self, LineBalanceEngine().analyze, processes, takt)

        if result.get("error"):
            QMessageBox.warning(self, "分析失败", result["error"])
            return

        self._analysis_processes = processes
        self._last_balance_bundle = bundle_balance(processes, result, applied)
        self._show_standard_coverage(applied)
        self.current_result = {
            "analysis_type": "生产线平衡",
            "params": {"takt": result["takt"]},
            "result": result,
        }
        self._display_result(result)
        self.analysis_completed.emit()

    def _display_result(self, result: dict[str, Any]):
        self._fill_table(result)
        self._draw_yamazumi(result)

    def _fill_table(self, result: dict[str, Any]):
        cur = result["current"]
        bal = result["balanced"]
        stations = result["stations"]

        headers = ["类别", "项目", "值"]
        rows = [
            ["现状评估", "工位数（=工序数）", str(cur["station_count"])],
            ["现状评估", "ΣCT / 瓶颈CT", f"{cur['total_ct']}s / {cur['max_ct']}s"],
            ["现状评估", "瓶颈工序", f"{cur['bottleneck_name']} ({cur['bottleneck_id']})"],
            ["现状评估", "平衡率", f"{cur['balance_rate']:.1%}"],
            ["现状评估", "平衡损失率", f"{cur['balance_loss']:.1%}"],
            ["平衡建议", "目标节拍", f"{result['takt']}s"],
            ["平衡建议", "建议工位数", str(bal["station_count"])],
            ["平衡建议", "减少工位", str(bal["stations_reduced"])],
            ["平衡建议", "平衡后平衡率", f"{bal['balance_rate']:.1%}"],
            ["平衡建议", "平衡率提升", f"+{bal['rate_improvement']:.1%}"],
        ]
        for s in stations:
            rows.append([
                "工位分配", f"工位{s['station_id']}",
                (f"{' + '.join(s['process_names'])}  "
                f"[{s['total_time']}s, 利用率 {s['utilization']:.0%}"
                f"{', 超节拍!' if s['over_takt'] else ''}]"),
            ])
        for w in result.get("warnings", []):
            rows.append(["警告", "-", w])

        self.result_table.setColumnCount(3)
        self.result_table.setHorizontalHeaderLabels(headers)
        self.result_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, val in enumerate(row):
                self.result_table.setItem(i, j, QTableWidgetItem(str(val)))
        self.result_table.resizeColumnsToContents()

    def _draw_yamazumi(self, result: dict[str, Any]):
        self._clear_canvas()
        tc = theme_colors()
        plt.rcParams["axes.unicode_minus"] = False

        takt = result["takt"]
        stations = result["stations"]
        source = self._analysis_processes or self.ie_processes
        procs = [p for p in source if p.cycle_time > 0]

        fig = Figure(figsize=(11, 4.6), dpi=100)
        fig.set_facecolor(tc["bg_card"])
        fig.subplots_adjust(left=0.07, right=0.98, top=0.88, bottom=0.14, wspace=0.25)

        ax1 = fig.add_subplot(1, 2, 1)
        names = [p.process_name or p.process_id for p in procs]
        cts = [p.cycle_time for p in procs]
        cur = result["current"]
        colors = [tc["accent_bright"] if p.process_id == cur["bottleneck_id"]
                  else tc["accent"] for p in procs]
        ax1.bar(names, cts, color=colors, width=0.62)
        ax1.axhline(takt, color="#E00000", linestyle="--", linewidth=1.6,
                    label=f"节拍 {takt}s")
        ax1.set_title(f"现状：平衡率 {cur['balance_rate']:.1%}（{cur['station_count']} 工位）",
                      color=tc["text_primary"], fontsize=11)
        ax1.set_ylabel("CT (s)", color=tc["text_secondary"], fontsize=9)
        ax1.legend(fontsize=8, facecolor=tc["bg_card"], edgecolor=tc["border"],
                   labelcolor=tc["text_primary"])
        self._style_axis(ax1, tc, rotate=25)

        ax2 = fig.add_subplot(1, 2, 2)
        palette = ["#4F73DC", "#37519A", "#8EABEA", "#6E8CE2", "#B7C9F1",
                   "#2C4A96", "#C5D4F4", "#6E8CE2"]
        xlabels = []
        for s in stations:
            bottom = 0.0
            for k, (pname, ct) in enumerate(zip(s["process_names"], s["cts"], strict=True)):
                ax2.bar(f"工位{s['station_id']}", ct, bottom=bottom,
                        color=palette[k % len(palette)], width=0.55,
                        edgecolor=tc["bg_card"], linewidth=0.6)
                if ct >= takt * 0.12:
                    ax2.text(f"工位{s['station_id']}", bottom + ct / 2, pname,
                             ha="center", va="center", fontsize=8, color="#ffffff")
                bottom += ct
            ax2.text(f"工位{s['station_id']}", bottom + takt * 0.02,
                     f"{s['total_time']}s ({s['utilization']:.0%})",
                     ha="center", va="bottom", fontsize=8,
                     color=tc["text_primary"])
            xlabels.append(f"工位{s['station_id']}")
        ax2.axhline(takt, color="#E00000", linestyle="--", linewidth=1.6)
        bal = result["balanced"]
        ax2.set_title(f"平衡后：平衡率 {bal['balance_rate']:.1%}"
                      f"（{bal['station_count']} 工位, +{bal['rate_improvement']:.0%}）",
                      color=tc["text_primary"], fontsize=11)
        ax2.set_ylim(0, takt * 1.25)
        self._style_axis(ax2, tc, rotate=0)

        self.current_figure = fig
        self.canvas = ChartCanvas(fig)
        self.chart_layout.addWidget(self.canvas)
        self._switch_result_view(0)

    @staticmethod
    def _style_axis(ax, tc, rotate=0):
        ax.set_facecolor(tc["bg_card"])
        ax.tick_params(colors=tc["text_primary"], labelsize=9)
        if rotate:
            ax.tick_params(axis="x", rotation=rotate)
        for spine in ax.spines.values():
            spine.set_color(tc["border"])

    def refresh_texts(self):
        self.title_label.setText(i18n.tr("ie.line_balance.title"))
