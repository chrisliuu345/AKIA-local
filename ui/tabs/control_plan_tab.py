"""控制计划 Tab — 工序→特性→规格→测量→控制方法的交互编辑表"""

from PySide6.QtWidgets import (
    QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QGroupBox,
    QTableWidget, QTableWidgetItem, QHeaderView,
    QFileDialog, QMessageBox, QInputDialog,
)
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont

from core.gauge_gate import evaluate_gauge_gate
from core.i18n import i18n
from ui.tabs.base_tab import BaseAnalysisTab
from ui.theme import BUTTON_PRIMARY_STRETCH, BUTTON_SECONDARY
from ui.theme import colors as theme_colors
from ui.font_config import get_ui_font


CP_HEADERS = [
    "工序编号", "工序名称", "特性(产品/过程)", "规格/公差",
    "测量方法", "样本量", "抽样频率", "控制方法", "反应计划",
]


class ControlPlanTab(BaseAnalysisTab):

    def __init__(self, parent=None):
        self._rows: list = []
        self._project_context = None
        self._gauge_monitor = None
        self._pending_reason = ""
        super().__init__(parent)
        # 单元格逐格提交 → 单个"编辑批次"只落一个标准版本（B7-3 节流）：
        # 连续编辑在 1.5s 静默后合并同步；批量操作（重建/导入/显式保存）直通。
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(1500)
        self._sync_timer.timeout.connect(self._flush_pending_sync)
        self._setup_ui()
        self._new_default()

    def set_project_context(self, ctx):
        self._project_context = ctx
        self.refresh_characteristic_panel()

    def set_gauge_monitor(self, monitor):
        self._gauge_monitor = monitor
        self.refresh_characteristic_panel()

    def _setup_ui(self):
        theme_colors()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)

        self.title_label = QLabel("控制计划 (Control Plan)")
        self.title_label.setFont(QFont(get_ui_font(), 18, QFont.DemiBold))
        layout.addWidget(self.title_label)
        layout.addSpacing(4)

        toolbar = QHBoxLayout()
        self.btn_add = QPushButton("+ 添加工序")
        self.btn_add.setStyleSheet(BUTTON_SECONDARY)
        self.btn_add.setCursor(Qt.PointingHandCursor)
        self.btn_add.clicked.connect(self._add_row)
        toolbar.addWidget(self.btn_add)

        self.btn_delete = QPushButton("删除选中行")
        self.btn_delete.setStyleSheet(BUTTON_SECONDARY)
        self.btn_delete.setCursor(Qt.PointingHandCursor)
        self.btn_delete.clicked.connect(self._delete_row)
        toolbar.addWidget(self.btn_delete)

        self.btn_gen_spc = QPushButton("生成SPC清单")
        self.btn_gen_spc.setStyleSheet(BUTTON_SECONDARY)
        self.btn_gen_spc.setCursor(Qt.PointingHandCursor)
        self.btn_gen_spc.setToolTip("将控制计划中的控制项生成 SPC 监控清单")
        self.btn_gen_spc.clicked.connect(self._generate_spc_list)
        toolbar.addWidget(self.btn_gen_spc)

        toolbar.addStretch()

        self.btn_standard = QPushButton("保存标准版本")
        self.btn_standard.setStyleSheet(BUTTON_SECONDARY)
        self.btn_standard.setCursor(Qt.PointingHandCursor)
        self.btn_standard.setToolTip("为控制计划条目记录带变更原因的标准版本")
        self.btn_standard.clicked.connect(self._save_standard_version)
        toolbar.addWidget(self.btn_standard)

        self.btn_export = QPushButton("导出Excel")
        self.btn_export.setStyleSheet(BUTTON_PRIMARY_STRETCH)
        self.btn_export.setCursor(Qt.PointingHandCursor)
        self.btn_export.clicked.connect(self._export)
        toolbar.addWidget(self.btn_export)

        layout.addLayout(toolbar)

        self.table = QTableWidget()
        self.table.setColumnCount(len(CP_HEADERS))
        self.table.setHorizontalHeaderLabels(CP_HEADERS)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.setMinimumHeight(300)
        self.table.cellChanged.connect(self._on_cell_changed)
        self.table.itemSelectionChanged.connect(self.refresh_characteristic_panel)
        layout.addWidget(self.table, 1)

        # v4.8.0：质量特性联动概览面板（规格限 / 控制限 / MSA 结论与量具门禁）
        qc_group = QGroupBox(i18n.tr("cp.qc_panel_title"))
        qc_layout = QVBoxLayout(qc_group)
        qc_layout.setContentsMargins(10, 10, 10, 10)
        qc_layout.setSpacing(6)

        qc_actions = QHBoxLayout()
        self.btn_bind_qc = QPushButton(i18n.tr("cp.qc_bind_btn"))
        self.btn_bind_qc.setStyleSheet(BUTTON_SECONDARY)
        self.btn_bind_qc.setCursor(Qt.PointingHandCursor)
        self.btn_bind_qc.clicked.connect(self._bind_selected_row_characteristic)
        qc_actions.addWidget(self.btn_bind_qc)

        self.btn_jump_msa = QPushButton(i18n.tr("cp.qc_jump_msa"))
        self.btn_jump_msa.setStyleSheet(BUTTON_SECONDARY)
        self.btn_jump_msa.clicked.connect(lambda: self._jump_to_tab("msa"))
        qc_actions.addWidget(self.btn_jump_msa)

        self.btn_jump_spc = QPushButton(i18n.tr("cp.qc_jump_spc"))
        self.btn_jump_spc.setStyleSheet(BUTTON_SECONDARY)
        self.btn_jump_spc.clicked.connect(lambda: self._jump_to_tab("spc"))
        qc_actions.addWidget(self.btn_jump_spc)

        self.btn_jump_cap = QPushButton(i18n.tr("cp.qc_jump_cap"))
        self.btn_jump_cap.setStyleSheet(BUTTON_SECONDARY)
        self.btn_jump_cap.clicked.connect(lambda: self._jump_to_tab("capability"))
        qc_actions.addWidget(self.btn_jump_cap)
        qc_actions.addStretch()
        qc_layout.addLayout(qc_actions)

        self.qc_summary_label = QLabel(i18n.tr("cp.qc_none"))
        self.qc_summary_label.setWordWrap(True)
        qc_layout.addWidget(self.qc_summary_label)

        self.qc_gate_label = QLabel("")
        self.qc_gate_label.setWordWrap(True)
        self.qc_gate_label.setVisible(False)
        qc_layout.addWidget(self.qc_gate_label)
        layout.addWidget(qc_group)

    def _new_default(self):
        self._rows = [
            ["OP10", "来料检验", "尺寸规格", "10±0.05mm",
             "卡尺", "5", "每批", "首件检验", "隔离+通知供应商"],
            ["OP20", "CNC加工", "孔径", "8.0±0.02mm",
             "气动量仪", "3", "每小时", "XBar-R控制图", "调整刀具补偿"],
            ["OP30", "热处理", "硬度", "58-62 HRC",
             "硬度计", "2", "每炉", "记录曲线", "调整温度/时间"],
            ["OP40", "最终检验", "外观", "无划伤/凹陷",
             "目视", "100%", "全检", "不合格品标识", "返工或报废"],
        ]
        self._rebuild_table()

    def _add_row(self):
        self._rows.append([f"OP{len(self._rows)*10+10}", "", "", "", "", "", "", "", ""])
        self._rebuild_table()

    def append_rows(self, rows: list) -> int:
        """追加控制计划行（供 FMEA → CP 链路调用）。返回实际追加行数。"""
        added = 0
        for row in rows:
            if not isinstance(row, (list, tuple)):
                continue
            normalized = [str(v) if v is not None else "" for v in row][:len(CP_HEADERS)]
            normalized += [""] * (len(CP_HEADERS) - len(normalized))
            self._rows.append(normalized)
            added += 1
        if added:
            self._rebuild_table()
        return added

    def rows_as_dicts(self) -> list:
        """当前控制计划行 → 列名到值的 dict 列表（写入项目上下文用）"""
        out = []
        for row in self._rows:
            padded = list(row) + [""] * (len(CP_HEADERS) - len(row))
            out.append({h: str(padded[i]) for i, h in enumerate(CP_HEADERS)})
        return out

    @staticmethod
    def rows_from_dicts(dicts: list) -> list:
        """项目上下文 dict 列表 → 控制计划行（兼容旧项目中的 list 行）"""
        rows = []
        for d in dicts or []:
            if isinstance(d, dict):
                rows.append([str(d.get(h, "")) for h in CP_HEADERS])
            elif isinstance(d, (list, tuple)):
                padded = [str(v) for v in d][:len(CP_HEADERS)]
                padded += [""] * (len(CP_HEADERS) - len(padded))
                rows.append(padded)
        return rows

    def _schedule_sync(self, change_reason: str = "控制计划条目编辑（自动保存）") -> None:
        """登记一次待同步（节流）：连续编辑合并为一条版本。"""
        self._pending_reason = change_reason
        self._sync_timer.start()

    def _flush_pending_sync(self) -> None:
        if not self._pending_reason:
            return
        reason, self._pending_reason = self._pending_reason, ""
        self._sync_context(change_reason=reason)

    def flush_pending_edits(self) -> None:
        """立即落库节流窗口内的编辑（项目保存 / 共享保存前由主窗口调用）。

        1.5s 节流窗口内直接保存会写出旧值（2026-10-15 审查实测），
        保存路径必须先冲刷；本方法即公开的冲刷入口。
        """
        self._flush_pending_sync()

    def _sync_context(self, change_reason: str = "控制计划条目更新"):
        """将当前行写入项目上下文（唯一事实源）"""
        self._sync_timer.stop()
        self._pending_reason = ""
        if self._project_context is not None:
            self._project_context.set_control_plan(
                self.rows_as_dicts(), change_reason=change_reason, changed_by="user")

    def _save_standard_version(self):
        if self._project_context is None:
            QMessageBox.warning(self, "无项目上下文", "请先保存/加载一个 .qap 项目")
            return
        reason, ok = QInputDialog.getText(self, "保存控制计划标准", "变更原因:")
        if not ok or not str(reason or "").strip():
            return
        before = len(self._project_context.standards)
        self._sync_context(change_reason=str(reason).strip())
        created = len(self._project_context.standards) - before
        if created:
            QMessageBox.information(self, "标准已记录",
                                    f"新增 {created} 条控制计划标准版本")
        else:
            QMessageBox.information(self, "标准未变化", "条目与现行版本一致")

    def load_from_context(self):
        """从项目上下文恢复行（打开 .qap 后调用）"""
        if self._project_context is None or not self._project_context.control_plan_rows:
            return
        rows = self.rows_from_dicts(self._project_context.control_plan_rows)
        if rows:
            self._rows = rows
            self._rebuild_table()

    def _delete_row(self):
        rows = set(i.row() for i in self.table.selectedIndexes())
        if not rows:
            return
        for r in sorted(rows, reverse=True):
            if r < len(self._rows):
                del self._rows[r]
        self._rebuild_table()

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出控制计划", "Control_Plan.xlsx", "Excel (*.xlsx)")
        if path:
            import pandas as pd
            df = pd.DataFrame(self._rows, columns=CP_HEADERS)
            df.to_excel(path, index=False)
            QMessageBox.information(self, "导出完成", f"已保存到 {path}")

    def _on_cell_changed(self, row: int, col: int):
        if row >= len(self._rows):
            return
        item = self.table.item(row, col)
        if item:
            while len(self._rows) <= row:
                self._rows.append([""] * len(CP_HEADERS))
            self._rows[row][col] = item.text().strip()
            self._schedule_sync()

    def _generate_spc_list(self):
        """从控制计划生成 SPC 监控清单"""
        spc_items = []
        for row in self._rows:
            control_method = row[7] if len(row) > 7 else ""
            if "控制图" in control_method or "SPC" in control_method.upper():
                spc_items.append({
                    "process": row[1] if len(row) > 1 else "",
                    "characteristic": row[2] if len(row) > 2 else "",
                    "tolerance": row[3] if len(row) > 3 else "",
                    "method": control_method,
                    "sample_size": row[5] if len(row) > 5 else "",
                    "frequency": row[6] if len(row) > 6 else "",
                })

        if not spc_items:
            QMessageBox.information(self, "生成SPC清单",
                                    "控制计划中没有包含控制图的监控项。\n"
                                    "请在控制方法列中填写如'XBar-R控制图'等SPC方法。")
            return

        lines = ["=== SPC 监控清单 ===\n"]
        for i, item in enumerate(spc_items, 1):
            lines.append(f"{i}. {item['process']} - {item['characteristic']}")
            lines.append(f"   规格: {item['tolerance']}")
            lines.append(f"   方法: {item['method']}")
            lines.append(f"   样本: {item['sample_size']}, 频率: {item['frequency']}")
            lines.append("")

        self.current_result = {
            "analysis_type": "CP → SPC",
            "params": {},
            "result": {"spc_items": spc_items, "source": "control_plan"},
            "chart_data": {},
        }

        if self._project_context is not None:
            self._project_context.set_analysis_snapshot(
                "spc_monitoring",
                {"items": spc_items, "source": "control_plan"},
            )

        main_win = self.window()
        imported = False
        if hasattr(main_win, '_import_spc_from_cp'):
            imported = bool(main_win._import_spc_from_cp(spc_items))
        self.analysis_completed.emit()

        if imported:
            QMessageBox.information(
                self, "生成完成",
                f"已生成 {len(spc_items)} 个 SPC 监控项，已在 SPC Tab 的"
                "「CP 监控清单」中显示。\n请在 SPC Tab 中选择对应列进行分析。")
        else:
            QMessageBox.warning(
                self, "生成完成",
                f"已生成 {len(spc_items)} 个 SPC 监控项，但未能同步到 SPC Tab。\n"
                "请手动打开 SPC Tab 后重试。")

    def _selected_row_index(self) -> int:
        row = self.table.currentRow()
        if 0 <= row < len(self._rows):
            return row
        return 0 if self._rows else -1

    def _jump_to_tab(self, tab_key: str) -> None:
        from ui._tab_registry import TAB_INDEX

        win = self.window()
        idx = TAB_INDEX.get(tab_key)
        if idx is not None and hasattr(win, "_switch_tab"):
            win._switch_tab(idx)

    def _bind_selected_row_characteristic(self):
        """把当前选中的控制计划行绑定到质量特性，并可录入/同步规格限与量具 ID。"""
        ctx = self._project_context
        if ctx is None:
            QMessageBox.warning(self, "无项目上下文", "请先保存/加载一个 .qap 项目")
            return None
        idx = self._selected_row_index()
        if idx < 0:
            return None
        row_dict = self.rows_as_dicts()[idx]
        row_key = ctx._cp_row_key(row_dict, idx)
        existing = ctx.find_characteristic_by_cp_row(row_dict, idx)
        default_id = existing.id if existing else f"QC-{idx + 1:03d}"
        qc_id, ok = QInputDialog.getText(
            self,
            i18n.tr("cp.qc_bind_btn"),
            "质量特性 ID（对应列/规格/控制限/MSA 绑定键）:",
            text=default_id,
        )
        if not ok or not str(qc_id or "").strip():
            return None
        default_col = (existing.data_source if existing else "") or row_dict.get("特性(产品/过程)", "")
        data_source, ok2 = QInputDialog.getText(
            self,
            i18n.tr("cp.qc_bind_btn"),
            "对应数据列名（留空使用特性名）:",
            text=default_col,
        )
        if not ok2:
            return None
        qc = ctx.bind_control_plan_characteristic(
            row_key,
            str(qc_id).strip(),
            name=row_dict.get("特性(产品/过程)", "") or str(qc_id).strip(),
            process=row_dict.get("工序名称", "") or row_dict.get("工序编号", ""),
            data_source=str(data_source or "").strip(),
            spc_method=row_dict.get("控制方法", ""),
            change_reason="控制计划绑定质量特性",
            changed_by="user",
        )
        self.refresh_characteristic_panel()
        return qc

    def get_selected_characteristic_bundle(self) -> dict | None:
        """返回当前选中控制计划行对应的特性聚合包（供界面展示与测试断言）。"""
        ctx = self._project_context
        if ctx is None or not self._rows:
            return None
        idx = self._selected_row_index()
        if idx < 0:
            return None
        row_dict = self.rows_as_dicts()[idx]
        qc = ctx.find_characteristic_by_cp_row(row_dict, idx)
        if qc is None:
            return None
        return ctx.get_characteristic_bundle(qc.id, gauge_monitor=self._gauge_monitor)

    def refresh_characteristic_panel(self) -> None:
        """刷新选中控制计划行的规格限、控制限与量具/MSA 结论展示。"""
        if not hasattr(self, "qc_summary_label"):
            return
        ctx = self._project_context
        if ctx is None or not self._rows:
            self.qc_summary_label.setText(i18n.tr("cp.qc_none"))
            self.qc_gate_label.setVisible(False)
            return
        bundle = self.get_selected_characteristic_bundle()
        if bundle is None:
            self.qc_summary_label.setText(i18n.tr("cp.qc_unbound"))
            self.qc_gate_label.setVisible(False)
            return

        qc_dict = bundle.get("characteristic") or {}
        spec = bundle.get("spec_limit") or {}
        ctrl = bundle.get("control_limit") or {}
        msa = bundle.get("msa_conclusion") or {}

        spec_text = (
            f"USL={spec.get('usl')} / LSL={spec.get('lsl')} / Target={spec.get('target')}"
            if spec else "未设置"
        )
        ctrl_text = (
            f"UCL={ctrl.get('ucl')} / CL={ctrl.get('cl')} / LCL={ctrl.get('lcl')}"
            f"（{ctrl.get('chart_type', '')}）"
            if ctrl else "未设置"
        )
        if msa:
            msa_parts = [msa.get("method", "MSA")]
            if msa.get("grr_pct_tv") is not None:
                msa_parts.append(f"%GRR={msa['grr_pct_tv']:.2f}%")
            if msa.get("ndc") is not None:
                msa_parts.append(f"ndc={msa['ndc']}")
            if msa.get("acceptance_message"):
                msa_parts.append(str(msa["acceptance_message"]))
            msa_text = " · ".join(msa_parts)
        else:
            msa_text = "尚无 MSA/GR&R 结论"

        self.qc_summary_label.setText(
            f"特性：{bundle['characteristic_id']}（{qc_dict.get('name', '')} · 列={qc_dict.get('data_source') or '-'}）\n"
            f"规格限：{spec_text}\n"
            f"控制限：{ctrl_text}\n"
            f"最近 MSA：{msa_text}"
        )

        gate = evaluate_gauge_gate(bundle)
        self.qc_gate_label.setText(gate.summary_text())
        if gate.status == "degraded":
            self.qc_gate_label.setStyleSheet("color: #E00000; font-weight: 600;")
        elif gate.status == "marginal":
            self.qc_gate_label.setStyleSheet("color: #D4A017;")
        elif gate.status == "pass":
            self.qc_gate_label.setStyleSheet("color: #3E9B68;")
        else:
            self.qc_gate_label.setStyleSheet("color: #888888;")
        self.qc_gate_label.setVisible(True)

    def _rebuild_table(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self._rows))
        for i, row in enumerate(self._rows):
            for j, val in enumerate(row):
                self.table.setItem(i, j, QTableWidgetItem(str(val)))
        self.table.blockSignals(False)
        self._sync_context()
        self.refresh_characteristic_panel()
