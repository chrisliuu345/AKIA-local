"""批次 / 班次综合判定视图页签（v4.8.0）。

在同一视图下按批次（``lot_id``）或班次（``shift``）汇总：
  - 抽样决定与检验批（含 AQL 标准复核状态）
  - 测量事件
  - 控制图点与判异记录
  - 未关闭改善案例
  - 涉及质量特性的量具门禁状态
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.i18n import i18n
from core.lot_shift_view import LotShiftSummary, build_lot_shift_view, list_available_scopes
from ui.font_config import get_ui_font
from ui.tabs.base_tab import BaseAnalysisTab
from ui.theme import BUTTON_SECONDARY


def _make_table(headers: list[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setAlternatingRowColors(True)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.horizontalHeader().setStretchLastSection(True)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
    return table


def _fill_table(table: QTableWidget, rows: list[list[str]]) -> None:
    table.setRowCount(len(rows))
    for r_idx, row in enumerate(rows):
        for c_idx, val in enumerate(row):
            table.setItem(r_idx, c_idx, QTableWidgetItem(str(val)))


class LotShiftTab(BaseAnalysisTab):
    """批次 / 班次综合判定视图页签。"""

    def __init__(self, parent=None):
        self._provider: Callable[[], dict[str, Any]] | None = None
        self.current_summary: LotShiftSummary | None = None
        super().__init__(parent)
        self._setup_ui()

    def set_lot_shift_provider(self, provider: Callable[[], dict[str, Any]]) -> None:
        self._provider = provider
        self.refresh_view()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.title_label = QLabel(i18n.tr("lot_shift.title"))
        self.title_label.setFont(QFont(get_ui_font(), 18, QFont.DemiBold))
        layout.addWidget(self.title_label)

        controls = QHBoxLayout()
        controls.setSpacing(8)

        controls.addWidget(QLabel(i18n.tr("lot_shift.mode")))
        self.mode_combo = QComboBox()
        self.mode_combo.addItem(i18n.tr("lot_shift.mode_lot"), "lot")
        self.mode_combo.addItem(i18n.tr("lot_shift.mode_shift"), "shift")
        self.mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        controls.addWidget(self.mode_combo)

        controls.addWidget(QLabel(i18n.tr("lot_shift.scope")))
        self.scope_combo = QComboBox()
        self.scope_combo.setMinimumWidth(160)
        self.scope_combo.currentIndexChanged.connect(self._on_selection_changed)
        controls.addWidget(self.scope_combo)

        controls.addWidget(QLabel(i18n.tr("lot_shift.char_filter")))
        self.char_combo = QComboBox()
        self.char_combo.setMinimumWidth(140)
        self.char_combo.addItem(i18n.tr("lot_shift.char_all"), "")
        self.char_combo.currentIndexChanged.connect(self._on_selection_changed)
        controls.addWidget(self.char_combo)

        self.refresh_btn = QPushButton(i18n.tr("lot_shift.refresh"))
        self.refresh_btn.setStyleSheet(BUTTON_SECONDARY)
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.clicked.connect(self._on_refresh_clicked)
        controls.addWidget(self.refresh_btn)
        controls.addStretch()
        layout.addLayout(controls)

        self.status_banner = QLabel(i18n.tr("lot_shift.empty"))
        self.status_banner.setWordWrap(True)
        layout.addWidget(self.status_banner)

        self.sections = QTabWidget()

        sampling_page = QWidget()
        sampling_layout = QVBoxLayout(sampling_page)
        self.lot_table = _make_table([
            "批次号", "班次", "供应商", "产品", "批量", "检验数", "不合格数", "判定", "方案引用",
        ])
        self.decision_table = _make_table([
            "决定ID", "批次", "班次", "方法", "样本量", "AQL", "水平", "标准复核状态", "时间",
        ])
        sampling_layout.addWidget(self.lot_table, 1)
        sampling_layout.addWidget(self.decision_table, 1)
        self.sections.addTab(sampling_page, i18n.tr("lot_shift.sec_sampling"))

        self.measurement_table = _make_table([
            "事件ID", "特性", "批次", "班次", "来源", "样本数", "均值", "标准差", "有效性", "时间",
        ])
        self.sections.addTab(self.measurement_table, i18n.tr("lot_shift.sec_measurements"))

        self.spc_table = _make_table([
            "控制图", "特性/列", "点数", "判异点数", "受控状态", "UCL / CL / LCL", "放行门禁",
        ])
        self.sections.addTab(self.spc_table, i18n.tr("lot_shift.sec_spc"))

        self.case_table = _make_table([
            "案例ID", "标题", "状态", "负责人", "特性", "批次", "班次", "D6数据门禁", "更新时间",
        ])
        self.sections.addTab(self.case_table, i18n.tr("lot_shift.sec_cases"))

        self.gate_table = _make_table([
            "质量特性", "门禁状态", "允许放行", "%GRR(TV)", "ndc", "在线量具", "降级原因 / 说明",
        ])
        self.sections.addTab(self.gate_table, i18n.tr("lot_shift.sec_gates"))

        layout.addWidget(self.sections, 1)

    def _snapshot(self) -> dict[str, Any]:
        if callable(self._provider):
            return dict(self._provider() or {})
        return {}

    def _on_mode_changed(self, _index: int = 0) -> None:
        self.refresh_view()

    def _on_selection_changed(self, _index: int = 0) -> None:
        self._render_current_scope()

    def _on_refresh_clicked(self) -> None:
        self.refresh_view()

    def refresh_view(self, *, select_mode: str = "", select_scope: str = "") -> LotShiftSummary | None:
        """重新扫描项目内的批次/班次列表与特性过滤项，并刷新聚合结果。"""
        snap = self._snapshot()
        if select_mode in ("lot", "shift"):
            idx = self.mode_combo.findData(select_mode)
            if idx >= 0:
                self.mode_combo.blockSignals(True)
                self.mode_combo.setCurrentIndex(idx)
                self.mode_combo.blockSignals(False)

        mode = str(self.mode_combo.currentData() or "lot")
        scopes = list_available_scopes(
            sampling_manager=snap.get("sampling_manager"),
            measurement_store=snap.get("measurement_store"),
            cases=snap.get("cases"),
            analyses=snap.get("analyses"),
        )
        items = scopes["lots"] if mode == "lot" else scopes["shifts"]

        previous_scope = select_scope or self.scope_combo.currentText().strip()
        self.scope_combo.blockSignals(True)
        self.scope_combo.clear()
        self.scope_combo.addItems(items)
        if previous_scope and previous_scope in items:
            self.scope_combo.setCurrentText(previous_scope)
        self.scope_combo.blockSignals(False)

        previous_char = str(self.char_combo.currentData() or "")
        self.char_combo.blockSignals(True)
        self.char_combo.clear()
        self.char_combo.addItem(i18n.tr("lot_shift.char_all"), "")
        ctx = snap.get("project_context")
        if ctx is not None:
            for qc in ctx.characteristics:
                label = f"{qc.id} · {qc.name}" if qc.name else qc.id
                self.char_combo.addItem(label, qc.id)
        if previous_char:
            cidx = self.char_combo.findData(previous_char)
            if cidx >= 0:
                self.char_combo.setCurrentIndex(cidx)
        self.char_combo.blockSignals(False)

        return self._render_current_scope(snap)

    def _render_current_scope(self, snap: dict[str, Any] | None = None) -> LotShiftSummary | None:
        data = snap if snap is not None else self._snapshot()
        mode = str(self.mode_combo.currentData() or "lot")
        scope_val = self.scope_combo.currentText().strip()
        char_filter = str(self.char_combo.currentData() or "").strip()

        if not scope_val:
            self.current_summary = None
            self.status_banner.setText(i18n.tr("lot_shift.empty"))
            self.status_banner.setStyleSheet("color: #888888;")
            for table in (
                self.lot_table, self.decision_table, self.measurement_table,
                self.spc_table, self.case_table, self.gate_table,
            ):
                _fill_table(table, [])
            return None

        summary = build_lot_shift_view(
            mode,
            scope_val,
            project_context=data.get("project_context"),
            sampling_manager=data.get("sampling_manager"),
            measurement_store=data.get("measurement_store"),
            analyses=data.get("analyses"),
            cases=data.get("cases"),
            gauge_monitor=data.get("gauge_monitor"),
            characteristic_id=char_filter,
        )
        self.current_summary = summary
        self._apply_summary(summary)
        return summary

    def _apply_summary(self, summary: LotShiftSummary) -> None:
        counts = summary.to_dict()["counts"]
        risks = "；".join(summary.risk_flags) if summary.risk_flags else "无阻塞项"
        mode_name = i18n.tr("lot_shift.mode_lot") if summary.mode == "lot" else i18n.tr("lot_shift.mode_shift")
        self.status_banner.setText(
            f"{mode_name} [{summary.scope_value}] · "
            f"检验批 {counts['sampling_lots']} / 抽样决定 {counts['sampling_decisions']} / "
            f"测量事件 {counts['measurement_events']} / 控制图 {counts['control_chart_entries']} / "
            f"未关闭案例 {counts['open_cases']} · 态势：{risks}"
        )
        if summary.overall_status == "blocked":
            self.status_banner.setStyleSheet("color: #E00000; font-weight: 600;")
        elif summary.overall_status == "attention":
            self.status_banner.setStyleSheet("color: #D4A017;")
        else:
            self.status_banner.setStyleSheet("color: #3E9B68;")

        _fill_table(self.lot_table, [
            [
                item.get("lot_id", ""),
                item.get("shift", ""),
                item.get("supplier", ""),
                item.get("product", ""),
                str(item.get("qty", 0)),
                str(item.get("inspected", 0)),
                str(item.get("defects", 0)),
                item.get("decision", ""),
                item.get("plan_ref", ""),
            ]
            for item in summary.sampling_lots
        ])

        _fill_table(self.decision_table, [
            [
                item.get("decision_id", ""),
                item.get("lot_id", ""),
                item.get("shift", ""),
                item.get("method", ""),
                str(item.get("n", "")),
                "" if item.get("aql") is None else str(item.get("aql")),
                item.get("level", ""),
                (item.get("standard_review") or {}).get("label", ""),
                item.get("sampled_at", ""),
            ]
            for item in summary.sampling_decisions
        ])

        _fill_table(self.measurement_table, [
            [
                ev.get("event_id", ""),
                ev.get("characteristic_id", ""),
                ev.get("lot_id", ""),
                ev.get("shift", ""),
                ev.get("source_name") or ev.get("source_kind", ""),
                str((ev.get("summary") or {}).get("n", "")),
                str((ev.get("summary") or {}).get("mean", "")),
                str((ev.get("summary") or {}).get("std", "")),
                ev.get("validity", ""),
                ev.get("ts_end", ""),
            ]
            for ev in summary.measurement_events
        ])

        _fill_table(self.spc_table, [
            [
                entry.get("analysis_type", ""),
                entry.get("characteristic_id") or entry.get("column", ""),
                str(entry.get("point_count", 0)),
                str(entry.get("violation_count", 0)),
                "判异" if entry.get("out_of_control") else "受控",
                f"{entry.get('ucl', '-')} / {entry.get('cl', '-')} / {entry.get('lcl', '-')}",
                "仅复核·不可放行" if not entry.get("release_eligible", True) else "正常",
            ]
            for entry in summary.control_chart_points
        ])

        _fill_table(self.case_table, [
            [
                c.get("id", ""),
                c.get("title", ""),
                c.get("status", ""),
                c.get("owner", ""),
                c.get("characteristic_id", ""),
                c.get("lot_id", ""),
                c.get("shift", ""),
                "是" if c.get("evidence_required") else "否",
                c.get("updated_at", ""),
            ]
            for c in summary.open_cases
        ])

        _fill_table(self.gate_table, [
            [
                g.get("characteristic_id", ""),
                g.get("status", ""),
                "是" if g.get("release_eligible", True) else "否（禁放行）",
                "" if g.get("grr_pct_tv") is None else f"{g['grr_pct_tv']:.2f}%",
                "" if g.get("ndc") is None else str(g["ndc"]),
                g.get("online_state", "") or "-",
                "；".join(g.get("degraded_reasons") or g.get("warnings") or []) or "-",
            ]
            for g in summary.characteristic_gates
        ])

    def refresh_texts(self) -> None:
        self.title_label.setText(i18n.tr("lot_shift.title"))
        self.refresh_btn.setText(i18n.tr("lot_shift.refresh"))
