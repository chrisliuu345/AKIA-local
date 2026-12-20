"""SPS 控制图分析页 — 含图表嵌入
"""
import contextlib
import threading

from typing import Any
import pandas as pd

from core.numeric_cache import cached_numeric

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QSpinBox, QDoubleSpinBox, QGroupBox, QFormLayout,
    QTableWidget, QTableWidgetItem, QSplitter, QHeaderView,
    QCheckBox, QMessageBox, QListWidget, QListWidgetItem,
)
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont

from analysis.spc import xbar_r, xbar_s, imr, p_chart, np_chart, c_chart, u_chart, cusum, ewma, laney, hotelling
from output.chart_engine import create_control_chart
from core.gauge_gate import evaluate_gauge_gate
from core.i18n import i18n
from core.streaming.live_spc import LiveSPC
from ui.tabs.base_tab import BaseAnalysisTab
from ui.theme import BUTTON_SECONDARY, BUTTON_PRIMARY_STRETCH
from ui.font_config import get_ui_font


class SPCTab(BaseAnalysisTab):

    def __init__(self, parent=None):
        self._project_context = None
        self._gauge_monitor = None
        self._cp_monitoring_list: list = []
        self.characteristic_id = ""
        self.last_gauge_gate: dict[str, Any] = {}
        super().__init__(parent)
        self._setup_ui()

    def set_project_context(self, ctx):
        self._project_context = ctx
        self.refresh_gauge_status()

    def set_gauge_monitor(self, monitor):
        self._gauge_monitor = monitor
        self.refresh_gauge_status()

    def _resolve_characteristic(self):
        ctx = self._project_context
        if ctx is None:
            return None
        col = self.col_combo.currentText().strip() if hasattr(self, "col_combo") else ""
        if not col:
            return None
        return ctx.find_characteristic_by_column(col)

    def evaluate_current_gauge_gate(self) -> dict[str, Any]:
        ctx = self._project_context
        qc = self._resolve_characteristic()
        if ctx is None or qc is None:
            self.characteristic_id = ""
            return {}
        self.characteristic_id = qc.id
        bundle = ctx.get_characteristic_bundle(qc.id, gauge_monitor=self._gauge_monitor)
        return evaluate_gauge_gate(bundle).to_dict()

    def refresh_gauge_status(self) -> dict[str, Any]:
        gate = self.evaluate_current_gauge_gate()
        self.last_gauge_gate = gate
        if not hasattr(self, "gauge_gate_label"):
            return gate
        if not gate:
            self.gauge_gate_label.setVisible(False)
            return gate
        status = gate.get("status", "unverified")
        if status == "degraded":
            reasons = "；".join(gate.get("degraded_reasons") or [])
            self.gauge_gate_label.setText(f"{i18n.tr('gauge_gate.degraded')}（{reasons}）")
            self.gauge_gate_label.setStyleSheet("color: #E00000; font-weight: 600;")
        elif status == "marginal":
            warnings = "；".join(gate.get("warnings") or [])
            self.gauge_gate_label.setText(f"{i18n.tr('gauge_gate.marginal')}（{warnings}）")
            self.gauge_gate_label.setStyleSheet("color: #D4A017;")
        elif status == "pass":
            self.gauge_gate_label.setText(i18n.tr("gauge_gate.pass"))
            self.gauge_gate_label.setStyleSheet("color: #3E9B68;")
        else:
            self.gauge_gate_label.setText(i18n.tr("gauge_gate.unverified"))
            self.gauge_gate_label.setStyleSheet("color: #888888;")
        self.gauge_gate_label.setVisible(True)
        return gate

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)

        self.title_label = QLabel(i18n.tr("spc.title"))
        self.title_label.setFont(QFont(get_ui_font(), 18, QFont.DemiBold))
        layout.addWidget(self.title_label)
        layout.addSpacing(4)

        splitter = QSplitter(Qt.Vertical)

        top = QWidget()
        top_layout = QHBoxLayout(top)
        top_layout.setSpacing(10)
        top_layout.setContentsMargins(0, 0, 0, 0)

        config_group = QGroupBox(i18n.tr("spc.config"))
        config_layout = QFormLayout(config_group)
        config_layout.setContentsMargins(10, 10, 10, 10)

        self.chart_type_combo = QComboBox()
        self.chart_type_combo.addItems(["XBar-R", "XBar-S", "I-MR", "P Chart", "NP Chart", "C Chart", "U Chart", "CUSUM", "EWMA", "Laney P'", "Laney U'", "Hotelling T²"])
        config_layout.addRow(i18n.tr("spc.chart_type"), self.chart_type_combo)

        self.col_combo = QComboBox()
        self.col_combo.currentTextChanged.connect(lambda *_: self.refresh_gauge_status())
        config_layout.addRow(i18n.tr("spc.measure_col"), self.col_combo)

        self.sheet_combo = QComboBox()
        self.sheet_combo.setMinimumWidth(140)
        self.sheet_combo.currentTextChanged.connect(self._on_sheet_changed)
        config_layout.addRow("Sheet:", self.sheet_combo)

        self.subgroup_spin = QSpinBox()
        self.subgroup_spin.setRange(1, 25)
        self.subgroup_spin.setValue(5)
        self.row_subgroup = QWidget()
        sg_layout = QHBoxLayout(self.row_subgroup)
        sg_layout.setContentsMargins(0, 0, 0, 0)
        sg_layout.addWidget(QLabel(i18n.tr("spc.subgroup_size")))
        sg_layout.addWidget(self.subgroup_spin)
        config_layout.addRow(self.row_subgroup)

        self.usl_spin = QDoubleSpinBox()
        self.usl_spin.setRange(-1e9, 1e9)
        self.usl_spin.setDecimals(4)
        self.row_usl = QWidget()
        us_layout = QHBoxLayout(self.row_usl)
        us_layout.setContentsMargins(0, 0, 0, 0)
        us_layout.addWidget(QLabel(i18n.tr("spc.usl")))
        us_layout.addWidget(self.usl_spin)
        config_layout.addRow(self.row_usl)

        self.lsl_spin = QDoubleSpinBox()
        self.lsl_spin.setRange(-1e9, 1e9)
        self.lsl_spin.setDecimals(4)
        self.row_lsl = QWidget()
        ls_layout = QHBoxLayout(self.row_lsl)
        ls_layout.setContentsMargins(0, 0, 0, 0)
        ls_layout.addWidget(QLabel(i18n.tr("spc.lsl")))
        ls_layout.addWidget(self.lsl_spin)
        config_layout.addRow(self.row_lsl)

        self.spec_check = QCheckBox("启用规格限 (USL/LSL)")
        self.spec_check.setToolTip("勾选后在控制图上显示规格限；未勾选时 USL/LSL 值不参与分析")
        self.spec_check.stateChanged.connect(self._on_spec_toggled)
        config_layout.addRow(self.spec_check)
        self.row_usl.setVisible(False)
        self.row_lsl.setVisible(False)

        self.cusum_k_spin = QDoubleSpinBox()
        self.cusum_k_spin.setRange(0.1, 10)
        self.cusum_k_spin.setValue(0.5)
        self.cusum_k_spin.setSingleStep(0.1)
        self.cusum_h_spin = QDoubleSpinBox()
        self.cusum_h_spin.setRange(1, 20)
        self.cusum_h_spin.setValue(5.0)
        self.cusum_h_spin.setSingleStep(0.5)
        self.row_cusum = QWidget()
        self.row_cusum.setVisible(False)
        cusum_layout = QHBoxLayout(self.row_cusum)
        cusum_layout.setContentsMargins(0, 0, 0, 0)
        cusum_layout.addWidget(QLabel("CUSUM k:"))
        cusum_layout.addWidget(self.cusum_k_spin)
        cusum_layout.addWidget(QLabel("  h:"))
        cusum_layout.addWidget(self.cusum_h_spin)
        config_layout.addRow(self.row_cusum)

        self.ewma_lam_spin = QDoubleSpinBox()
        self.ewma_lam_spin.setRange(0.01, 1.0)
        self.ewma_lam_spin.setValue(0.2)
        self.ewma_lam_spin.setSingleStep(0.05)
        self.ewma_L_spin = QDoubleSpinBox()
        self.ewma_L_spin.setRange(1.0, 5.0)
        self.ewma_L_spin.setValue(3.0)
        self.ewma_L_spin.setSingleStep(0.5)
        self.row_ewma = QWidget()
        self.row_ewma.setVisible(False)
        ewma_layout = QHBoxLayout(self.row_ewma)
        ewma_layout.setContentsMargins(0, 0, 0, 0)
        ewma_layout.addWidget(QLabel("EWMA \u03bb:"))
        ewma_layout.addWidget(self.ewma_lam_spin)
        ewma_layout.addWidget(QLabel("  L:"))
        ewma_layout.addWidget(self.ewma_L_spin)
        config_layout.addRow(self.row_ewma)

        self.laney_alpha_spin = QDoubleSpinBox()
        self.laney_alpha_spin.setRange(0.0001, 0.1)
        self.laney_alpha_spin.setValue(0.0027)
        self.laney_alpha_spin.setSingleStep(0.0001)
        self.laney_alpha_spin.setDecimals(4)
        self.row_laney = QWidget()
        self.row_laney.setVisible(False)
        laney_layout = QHBoxLayout(self.row_laney)
        laney_layout.setContentsMargins(0, 0, 0, 0)
        laney_layout.addWidget(QLabel("Laney \u03b1:"))
        laney_layout.addWidget(self.laney_alpha_spin)
        config_layout.addRow(self.row_laney)

        self.hotelling_cols_list = QListWidget()
        self.hotelling_cols_list.setMaximumHeight(120)
        self.hotelling_cols_list.setSelectionMode(QListWidget.NoSelection)
        self.hotelling_select_all = QCheckBox("全选")
        self.hotelling_select_all.stateChanged.connect(self._on_hotelling_select_all)
        self.row_hotelling = QWidget()
        self.row_hotelling.setVisible(False)
        hotelling_layout = QHBoxLayout(self.row_hotelling)
        hotelling_layout.setContentsMargins(0, 0, 0, 0)
        hotelling_layout.addWidget(QLabel("分析变量:"))
        hotelling_layout.addWidget(self.hotelling_cols_list)
        hotelling_layout.addWidget(self.hotelling_select_all)
        config_layout.addRow(self.row_hotelling)

        self.chart_type_combo.currentTextChanged.connect(self._on_chart_type_changed)

        self.standard_btn = QPushButton("保存规格限/控制限为标准")
        self.standard_btn.setCursor(Qt.PointingHandCursor)
        self.standard_btn.clicked.connect(self.save_standard)
        config_layout.addRow(self.standard_btn)

        self.live_group = QGroupBox(i18n.tr("spc.live_group"))
        live_layout = QFormLayout(self.live_group)
        live_layout.setContentsMargins(10, 10, 10, 10)
        self.live_check = QCheckBox(i18n.tr("spc.live_mode"))
        self.live_check.setStyleSheet("")
        self.live_check.toggled.connect(self._on_live_toggled)
        live_layout.addRow(self.live_check)
        self.live_dev_combo = QComboBox()
        self.live_dev_combo.setMinimumWidth(140)
        self.live_dev_combo.currentTextChanged.connect(self._on_live_device_changed)
        live_layout.addRow(i18n.tr("spc.live_device"), self.live_dev_combo)
        self.live_chan_combo = QComboBox()
        self.live_chan_combo.setMinimumWidth(140)
        live_layout.addRow(i18n.tr("spc.live_channel"), self.live_chan_combo)
        self.live_win_spin = QSpinBox()
        self.live_win_spin.setRange(10, 200)
        self.live_win_spin.setValue(30)
        self.live_win_spin.setSuffix(" 点")
        live_layout.addRow(i18n.tr("spc.live_window"), self.live_win_spin)
        self.live_status = QLabel("—")
        self.live_status.setWordWrap(True)
        self.live_status.setStyleSheet("font-size: 11px;")
        live_layout.addRow(self.live_status)

        self.run_btn = QPushButton(i18n.tr("spc.run_btn"))
        self.run_btn.setFont(QFont(get_ui_font(), 12))
        self.run_btn.setMinimumHeight(44)
        self.run_btn.setCursor(Qt.PointingHandCursor)
        self.run_btn.setStyleSheet(BUTTON_PRIMARY_STRETCH)
        self.run_btn.clicked.connect(self.run_and_display)
        config_layout.addRow(self.run_btn)

        self.save_png_btn = QPushButton(i18n.tr("spc.save_png"))
        self.save_png_btn.setFont(QFont(get_ui_font(), 12))
        self.save_png_btn.setMinimumHeight(40)
        self.save_png_btn.setCursor(Qt.PointingHandCursor)
        self.save_png_btn.setStyleSheet(BUTTON_SECONDARY)
        self.save_png_btn.clicked.connect(self._on_save_png)
        config_layout.addRow(self.save_png_btn)

        self.root_cause_btn = QPushButton(i18n.tr("spc.root_cause"))
        self.root_cause_btn.setFont(QFont(get_ui_font(), 12))
        self.root_cause_btn.setMinimumHeight(40)
        self.root_cause_btn.setCursor(Qt.PointingHandCursor)
        self.root_cause_btn.setStyleSheet(BUTTON_SECONDARY)
        self.root_cause_btn.setEnabled(False)
        self.root_cause_btn.setToolTip("运行分析且存在判异点后可用")
        self.root_cause_btn.clicked.connect(self._on_root_cause)
        config_layout.addRow(self.root_cause_btn)

        self.export_btn = QPushButton(i18n.tr("spc.export_btn"))
        self.export_btn.setFont(QFont(get_ui_font(), 12))
        self.export_btn.setMinimumHeight(44)
        self.export_btn.setCursor(Qt.PointingHandCursor)
        self.export_btn.setStyleSheet(BUTTON_PRIMARY_STRETCH)
        self.export_btn.clicked.connect(self.export_clicked.emit)
        config_layout.addRow(self.export_btn)

        top_layout.addWidget(config_group)
        top_layout.addWidget(self.live_group)

        # CP 监控清单 — 由 控制计划 → SPC 链路写入，默认隐藏不占用布局
        self.cp_group = QGroupBox("CP 监控清单")
        self.cp_group.setMaximumWidth(420)
        cp_layout = QVBoxLayout(self.cp_group)
        cp_layout.setContentsMargins(10, 10, 10, 10)
        self.cp_summary = QLabel("尚未从控制计划导入监控项")
        self.cp_summary.setWordWrap(True)
        self.cp_summary.setStyleSheet("font-size: 11px;")
        cp_layout.addWidget(self.cp_summary)
        self.cp_table = QTableWidget(0, 6)
        self.cp_table.setHorizontalHeaderLabels(
            ["工序", "特性", "规格", "控制方法", "样本量", "频率"])
        self.cp_table.horizontalHeader().setStretchLastSection(True)
        self.cp_table.setAlternatingRowColors(True)
        self.cp_table.setMinimumHeight(160)
        cp_layout.addWidget(self.cp_table)
        self.cp_group.setVisible(False)
        top_layout.addWidget(self.cp_group)


        
        self.data_table = QTableWidget()
        self.data_table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.data_table.horizontalHeader().setStretchLastSection(True)
        self.data_table.horizontalHeader().setMinimumSectionSize(70)
        self.data_table.setAlternatingRowColors(True)
        self.data_table.horizontalHeader().sectionClicked.connect(self._on_header_clicked)
        self.data_table.setSelectionBehavior(QTableWidget.SelectColumns)
        top_layout.addWidget(self.data_table, 1)

        splitter.addWidget(top)

        bottom = QWidget()
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(0, 0, 0, 0)
        bottom_layout.setSpacing(6)

        self.result_label = QLabel(i18n.tr("spc.result"))
        self.result_label.setFont(QFont(get_ui_font(), 13))
        bottom_layout.addWidget(self.result_label)

        self.gauge_gate_label = QLabel("")
        self.gauge_gate_label.setWordWrap(True)
        self.gauge_gate_label.setVisible(False)
        bottom_layout.addWidget(self.gauge_gate_label)

        self.mount_results(bottom_layout)
        splitter.addWidget(bottom)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)

        layout.addWidget(splitter)

    def set_data(self, df: pd.DataFrame, parsed_info: dict[str, Any]):
        self.df = df
        self.parsed_info = parsed_info
        self.col_combo.clear()
        self.col_combo.addItems(list(df.columns))
        self.hotelling_cols_list.clear()
        for col in df.columns:
            item = QListWidgetItem(col)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
            self.hotelling_cols_list.addItem(item)
        self._populate_preview_table(df)

    def import_from_cp(self, spc_items: list) -> int:
        """从控制计划导入 SPC 监控清单（主窗口链路调用）。返回清单条数。"""
        self._cp_monitoring_list = [dict(it) for it in (spc_items or [])]
        self._refresh_cp_table()
        return len(self._cp_monitoring_list)

    def _refresh_cp_table(self):
        """刷新 CP 监控清单表格与可见状态"""
        items = getattr(self, "_cp_monitoring_list", []) or []
        keys = ("process", "characteristic", "tolerance",
                "method", "sample_size", "frequency")
        self.cp_table.setRowCount(len(items))
        for i, item in enumerate(items):
            for j, key in enumerate(keys):
                self.cp_table.setItem(i, j, QTableWidgetItem(str(item.get(key, ""))))
        if items:
            self.cp_group.setTitle(f"CP 监控清单 ({len(items)})")
            self.cp_summary.setText(
                f"来自控制计划：{len(items)} 项待监控（选择对应数据列后运行分析）")
            self.cp_group.setVisible(True)
        else:
            self.cp_group.setTitle("CP 监控清单")
            self.cp_summary.setText("尚未从控制计划导入监控项")
            self.cp_group.setVisible(False)

    def load_from_context(self):
        """从项目上下文恢复 CP 监控清单（打开 .qap 后调用）"""
        if self._project_context is None:
            return
        snapshot = self._project_context.get_analysis_snapshot("spc_monitoring") or {}
        items = snapshot.get("items") or []
        if items:
            self.import_from_cp(items)

    def _on_chart_type_changed(self, chart_type: str):
        is_cusum = chart_type == "CUSUM"
        is_ewma = chart_type == "EWMA"
        is_laney = chart_type in ("Laney P'", "Laney U'")
        is_hotelling = chart_type == "Hotelling T²"
        is_std = not is_cusum and not is_ewma and not is_laney and not is_hotelling
        self.row_subgroup.setVisible(is_std)
        self._update_spec_visibility()
        self.row_cusum.setVisible(is_cusum)
        self.row_ewma.setVisible(is_ewma)
        self.row_laney.setVisible(is_laney)
        self.row_hotelling.setVisible(is_hotelling)

    def _on_spec_toggled(self, state):
        """W42: 规格限复选框切换"""
        self._update_spec_visibility()

    def _update_spec_visibility(self):
        """根据图表类型和复选框状态决定规格限行可见性"""
        chart_type = self.chart_type_combo.currentText()
        is_std = chart_type not in ("CUSUM", "EWMA", "Laney P'", "Laney U'")
        show = is_std and self.spec_check.isChecked()
        self.row_usl.setVisible(show)
        self.row_lsl.setVisible(show)

    def set_stream_source(self, bus):
        """外部(P3/P5)注入数据流总线 — 无总线时禁用实时模式。"""
        self._bus = bus
        self._live_spc = None
        self._live_queue = []
        self._live_lock = threading.Lock()
        self._live_unsub = None
        self._last_channel = ""
        self._live_timer = QTimer(self)
        self._live_timer.setInterval(500)
        self._live_timer.timeout.connect(self._live_poll)
        self.destroyed.connect(lambda *_: self._live_teardown())
        if bus is None:
            self.live_check.setEnabled(False)
            self.live_check.setToolTip(i18n.tr("spc.live_no_source"))
            self.live_status.setText(i18n.tr("spc.live_no_source"))

    def _on_live_toggled(self, checked: bool):
        if checked:
            self._live_start()
        else:
            self._live_stop()

    def _live_start(self):
        if self._bus is None:
            self.live_status.setText(i18n.tr("spc.live_no_source"))
            return
        chart_type = self.chart_type_combo.currentText()
        if chart_type not in ("I-MR", "XBar-R"):
            self.live_status.setText(i18n.tr("spc.live_unsupported_chart"))
            self.live_check.setChecked(False)
            return
        self.live_dev_combo.clear()
        self.live_dev_combo.addItems(self._bus.topics())
        if self.live_dev_combo.count() == 0:
            self.live_status.setText(i18n.tr("spc.live_no_source"))
            self.live_check.setChecked(False)
            return
        self._live_teardown()
        self._plant_cfg = None  # 每次启动重读产线规格（编辑 plant.json 后即时生效）
        mode = "imr" if chart_type == "I-MR" else "xbar"
        self._live_spc = LiveSPC(
            "live", mode=mode,
            subgroup_size=self.subgroup_spin.value(),
            window=self.live_win_spin.value(),
        )
        self._live_queue = []
        self._live_unsub = self._bus.subscribe(
            self.live_dev_combo.currentText(), self._live_enqueue)
        self._live_timer.start()
        self.live_status.setText(i18n.tr("spc.live_started"))

    def _live_teardown(self):
        """清理订阅与定时器（不动复选框状态）。"""
        self._live_timer.stop()
        if self._live_unsub:
            self._live_unsub()
            self._live_unsub = None
        self._live_spc = None

    def shutdown_stream(self):
        """退出清理 — 由 MainWindow._shutdown_runtime() 统一调用"""
        if getattr(self, "_live_timer", None) is None:
            return
        with contextlib.suppress(Exception):
            self._live_teardown()

    def _live_stop(self):
        self._live_teardown()
        self._live_queue = []
        self.live_status.setText(i18n.tr("spc.live_stopped"))

    def _live_enqueue(self, samples: list):
        if not samples:
            return
        with self._live_lock:
            self._live_queue.extend(samples)

    def _on_live_device_changed(self, device: str):
        # 通道列表在收到首个批量后更新。切换设备必须退订旧主题，否则新设备不出点。
        self.live_chan_combo.clear()
        self._last_channel = ""
        if self._live_unsub is None or self._bus is None or self._live_spc is None:
            return
        self._live_unsub()
        self._live_unsub = None
        self._live_spc.reset()
        with self._live_lock:
            self._live_queue = []
        if device:
            self._live_unsub = self._bus.subscribe(device, self._live_enqueue)

    def _live_poll(self):
        if self._live_spc is None:
            return
        with self._live_lock:
            batch = self._live_queue
            self._live_queue = []
        if not batch:
            return
        device = self.live_dev_combo.currentText()
        channels = sorted({s.channel for s in batch if s.device == device})
        if self.live_chan_combo.count() == 0 and channels:
            self.live_chan_combo.addItems(channels)
        preferred = self.live_chan_combo.currentText()
        chan = preferred if preferred in channels else channels[0] if channels else None
        if not chan:
            return
        if chan != self._last_channel:
            self._live_spc.reset()
            self._last_channel = chan
        values = [s.value for s in batch if s.channel == chan]
        usl, lsl = self._live_spec(device, chan)
        self._live_spc.usl, self._live_spc.lsl = usl, lsl
        frame = self._live_spc.feed(values)
        self._render_chart(
            frame.as_chart_data(
                "imr" if self.chart_type_combo.currentText() == "I-MR" else "xbar"),
            self.chart_type_combo.currentText())
        n_nelson = sum(1 for e in frame.events if e.kind == "nelson")
        n_oos = sum(1 for e in frame.events if e.kind == "oos")
        color = "#3E9B68" if not frame.ooc and not frame.oos else "#E00000"
        self.live_status.setStyleSheet(f"font-size: 11px; color: {color};")
        text = (f"{chan} · {len(frame.data)} {i18n.tr('spc.live_pts')} · "
                f"CL={frame.cl:.2f} UCL={frame.ucl:.2f} LCL={frame.lcl:.2f} · ")
        if usl is not None or lsl is not None:
            text += (f"USL={usl if usl is not None else '—'} "
                     f"LSL={lsl if lsl is not None else '—'} · ")
        if n_nelson or n_oos:
            text += f"{i18n.tr('spc.live_ooc')} {n_nelson} · {i18n.tr('spc.live_oos')} {n_oos}"
        else:
            text += i18n.tr("spc.live_ok")
        self.live_status.setText(text)

    def _live_spec(self, device: str, channel: str):
        """plant.json 中该设备/通道的规格限 → 实时图 USL/LSL 参考线。"""
        try:
            from core.plant import PlantConfig
            cfg = getattr(self, "_plant_cfg", None)
            if cfg is None:
                cfg = PlantConfig.load()
                self._plant_cfg = cfg
        except Exception:
            return None, None
        for line in cfg.lines:
            for st in line.stations:
                if st.device == device and (not st.channels or channel in st.channels):
                    return st.usl, st.lsl
        return None, None

    def validate_params(self) -> tuple:
        if self.df is None:
            return False, "请先导入数据文件"
        chart_type = self.chart_type_combo.currentText()
        
        if chart_type == "Hotelling T²":
            selected_cols = self._get_hotelling_columns()
            if len(selected_cols) < 2:
                return False, "Hotelling T² 需要至少选择 2 个分析变量"
            return True, ""
        
        col = self.col_combo.currentText()
        if not col:
            return False, "请选择测量列（可点击右侧表格列标题快速选择）"
        try:
            data = cached_numeric(self.df, col).dropna()
        except KeyError:
            return False, f"列 '{col}' 在当前数据表中不存在，请点击右侧表格列标题重新选择"
        if len(data) < 2:
            return False, f"测量列 '{col}' 有效数据不足（仅{len(data)}行），至少需要2行"
        if chart_type in ("XBar-R", "XBar-S", "NP Chart"):
            subgroup_size = self.subgroup_spin.value()
            if len(data) < subgroup_size * 2:
                return False, f"子组分析需要至少 {subgroup_size * 2} 行数据，当前有效数据 {len(data)} 行"
        return True, ""

    def save_standard(self, reason: str = ""):
        """把当前规格限/控制限记录为标准版本（B3-2）。"""
        from PySide6.QtWidgets import QInputDialog, QMessageBox

        ctx = self._project_context
        if ctx is None:
            QMessageBox.warning(self, "无项目上下文", "请先保存/加载一个 .qap 项目")
            return []
        result = self.current_result or {}
        params = result.get("params", {}) or {}
        col = str(params.get("column") or self.col_combo.currentText()).strip()
        chart_type = str(params.get("chart_type")
                         or self.chart_type_combo.currentText()).strip()
        if not col:
            QMessageBox.warning(self, "缺少对象", "请先选择分析列并运行一次分析")
            return []
        text = str(reason or "").strip()
        if not text:
            text, ok = QInputDialog.getText(self, "保存标准", "变更原因:")
            if not ok:
                return []
            text = str(text or "").strip()
        if not text:
            QMessageBox.warning(self, "缺少原因", "标准变更必须填写原因")
            return []

        created = []
        if self.spec_check.isChecked():
            before = len(ctx.standards)
            record = ctx.record_specification(
                col, usl=self.usl_spin.value(), lsl=self.lsl_spin.value(),
                target=None, change_reason=text, changed_by="user")
            if len(ctx.standards) > before:
                created.append(record)
        charts = (result.get("result") or {}) if isinstance(result, dict) else {}
        chart_items = [(key, chart) for key, chart in charts.items()
                       if isinstance(chart, dict)
                       and "ucl" in chart and "lcl" in chart]
        # 多图分析（如 XBar-R 的均值图 + 极差图）全部记录（B7-3）：
        # 主图沿用既有对象引用（向后兼容），其余子图加 ":<图表键>" 后缀区分
        qc = self._resolve_characteristic()
        for index, (chart_key, chart) in enumerate(chart_items):
            ref = (f"{col}:{chart_type}" if index == 0
                   else f"{col}:{chart_type}:{chart_key}")
            before = len(ctx.standards)
            record = ctx.record_control_limit(
                ref, cl=chart.get("cl"), ucl=chart.get("ucl"),
                lcl=chart.get("lcl"), chart_type=chart_type,
                subgroup_size=params.get("subgroup_size"),
                change_reason=text, changed_by="user")
            if len(ctx.standards) > before:
                created.append(record)
            if index == 0 and qc is not None:
                before_qc = len(ctx.standards)
                qc_rec = ctx.record_characteristic_control_limit(
                    qc.id, cl=chart.get("cl"), ucl=chart.get("ucl"),
                    lcl=chart.get("lcl"), chart_type=chart_type,
                    subgroup_size=params.get("subgroup_size"),
                    change_reason=text, changed_by="user")
                if len(ctx.standards) > before_qc:
                    created.append(qc_rec)
        self.standard_object_ref = col
        if created:
            QMessageBox.information(
                self, "标准已记录",
                "\n".join(f"{r.object_type}: {r.object_ref} · {r.record_id}"
                          for r in created))
        else:
            QMessageBox.information(self, "标准未变化",
                                    "与现行版本一致，或未启用规格限且无控制限结果")
        return created

    def run_and_display(self) -> dict[str, Any]:
        from ui.present import present_analysis
        return present_analysis(self, self._spc_job)

    def _get_hotelling_columns(self) -> list:
        """获取 Hotelling T² 选中的列"""
        selected = []
        for i in range(self.hotelling_cols_list.count()):
            item = self.hotelling_cols_list.item(i)
            if item.checkState() == Qt.Checked:
                selected.append(item.text())
        return selected

    def _on_hotelling_select_all(self, state):
        """全选/全不选 Hotelling 列"""
        check_state = Qt.Checked if state == 2 else Qt.Unchecked
        for i in range(self.hotelling_cols_list.count()):
            item = self.hotelling_cols_list.item(i)
            item.setCheckState(check_state)

    def run_analysis(self) -> dict[str, Any]:
        finished = self._spc_job()()
        self.current_result = finished
        return finished

    def _spc_job(self):
        from config.settings import get_setting

        col = self.col_combo.currentText()
        chart_type = self.chart_type_combo.currentText()
        subgroup_size = self.subgroup_spin.value()
        selected_cols = self._get_hotelling_columns()
        frame = self.df
        cusum_k = self.cusum_k_spin.value()
        cusum_h = self.cusum_h_spin.value()
        ewma_lam = self.ewma_lam_spin.value()
        ewma_l = self.ewma_L_spin.value()
        laney_alpha = self.laney_alpha_spin.value()
        spec_on = self.spec_check.isChecked()
        usl = self.usl_spin.value()
        lsl = self.lsl_spin.value()
        nelson = bool(get_setting("nelson_rules_enabled", True))

        def compute():
            return _compute_spc(
                frame, col, chart_type, subgroup_size, selected_cols,
                cusum_k, cusum_h, ewma_lam, ewma_l, laney_alpha,
                spec_on, usl, lsl, nelson)
        return compute

    def display_result(self, analysis: dict[str, Any] | None = None):
        if analysis is None:
            analysis = self.current_result
        result = analysis.get("result", {})
        chart_type = analysis.get("analysis_type", "")
        gate = self.refresh_gauge_status()
        if gate:
            analysis.setdefault("params", {})["characteristic_id"] = gate.get("characteristic_id", "")
            analysis["gauge_gate"] = gate
            if isinstance(result, dict):
                result["gauge_gate"] = gate

        self._render_chart(result, chart_type)

        lines = [f"=== {chart_type} 分析结果 ==="]
        summary = result.get("summary", {})
        if summary:
            lines.append("")
            lines.append("【摘要】")
            for k, v in summary.items():
                lines.append(f"  {k}: {v}")

        table_headers = ["项目", "值"]
        table_data = []

        if chart_type == "Hotelling T²":
            t2_chart = result.get("t2_chart", {})
            lines.append("\n【T² 控制图】")
            lines.append(f"  变量数: {result.get('num_variables', '')}")
            lines.append(f"  样本数: {result.get('num_samples', '')}")
            lines.append(f"  CL: {t2_chart.get('cl', '')}")
            lines.append(f"  UCL: {t2_chart.get('ucl', '')}")
            violations = t2_chart.get("violations", [])
            if violations:
                lines.append(f"\n判异点: {len(violations)} 个")
                for v in violations[:10]:
                    lines.append(f"  点{v.get('point', '')}: {v.get('desc', '')}")
            hotelling_test = result.get("hotelling_test", {})
            if hotelling_test:
                lines.append("\n【多元正态性检验】")
                lines.append(f"  偏度统计量: {hotelling_test.get('skewness_statistic', '')}")
                lines.append(f"  峰度统计量: {hotelling_test.get('kurtosis_statistic', '')}")
                lines.append(f"  结论: {hotelling_test.get('interpretation', '')}")
            table_data.append(["变量数", str(result.get('num_variables', ''))])
            table_data.append(["样本数", str(result.get('num_samples', ''))])
            table_data.append(["T² UCL", str(t2_chart.get('ucl', ''))])

        elif chart_type in ("XBar-R", "XBar-S", "I-MR"):
            xbar_key = "xbar_chart" if "xbar_chart" in result else "i_chart"
            chart = result.get(xbar_key, result)
            cl, ucl, lcl = chart.get('cl', ''), chart.get('ucl', ''), chart.get('lcl', '')
            lines.append(f"\n【主控制图】CL={cl}, UCL={ucl}, LCL={lcl}")
            table_data.append(["CL (中心线)", str(cl)])
            table_data.append(["UCL (上控制限)", str(ucl)])
            table_data.append(["LCL (下控制限)", str(lcl)])
            r_key = "r_chart" if "r_chart" in result else "mr_chart"
            r_chart = result.get(r_key, {})
            if r_chart:
                r_cl, r_ucl, r_lcl = r_chart.get('cl', ''), r_chart.get('ucl', ''), r_chart.get('lcl', '')
                lines.append(f"\n【极差控制图】CL={r_cl}, UCL={r_ucl}, LCL={r_lcl}")
                table_data.append(["R-CL (极差中心线)", str(r_cl)])
                table_data.append(["R-UCL (极差上控制限)", str(r_ucl)])
                table_data.append(["R-LCL (极差下控制限)", str(r_lcl)])
            violations = chart.get("violations", [])
            if violations:
                lines.append(f"\n判异点: {len(violations)} 个")
                for v in violations[:10]:
                    lines.append(f"  点{v.get('point', '')}: {v.get('desc', v.get('type', ''))}")

        elif "Chart" in chart_type or chart_type in ("CUSUM", "EWMA"):
            chart_key = {"CUSUM": "cusum_chart", "EWMA": "ewma_chart"}.get(chart_type, chart_type.lower() + "_chart")
            chart = result.get(chart_key, result)
            cl = chart.get("cl", "")
            ucl = chart.get("ucl", "")
            lcl = chart.get("lcl", "")
            if isinstance(ucl, list):
                ucl = ucl[-1] if ucl else ""
            if isinstance(lcl, list):
                lcl = lcl[-1] if lcl else ""
            lines.append(f"\nCL={cl}, UCL={ucl}, LCL={lcl}")
            table_data.append(["CL (中心线)", str(cl)])
            table_data.append(["UCL (上控制限)", str(ucl)])
            table_data.append(["LCL (下控制限)", str(lcl)])
            vios = result.get("violations", chart.get("violations", []))
            if vios:
                lines.append(f"\n判异点: {len(vios)} 个")
                for v in vios[:10]:
                    lines.append(f"  点{v.get('point', '')}: {v.get('desc', v.get('type', ''))}")

        if gate:
            lines.append("\n【量具门禁状态】")
            if gate.get("release_eligible") is False:
                lines.append(f"  ✗ {i18n.tr('gauge_gate.degraded')}")
                for reason in gate.get("degraded_reasons") or []:
                    lines.append(f"    - {reason}")
            else:
                lines.append(f"  状态: {gate.get('status', 'unverified')}（允许放行）")

        self.result_text.setPlainText("\n".join(lines))
        self.result_text.update()

        self.result_table.setRowCount(len(table_data))
        self.result_table.setColumnCount(2)
        self.result_table.setHorizontalHeaderLabels(table_headers)
        for i, (k, v) in enumerate(table_data):
            self.result_table.setItem(i, 0, QTableWidgetItem(k))
            self.result_table.setItem(i, 1, QTableWidgetItem(v))
        self.result_table.horizontalHeader().setStretchLastSection(True)

        self.root_cause_btn.setEnabled(bool(self._extract_violations(result)))

        self._switch_result_view(0)

    def _extract_violations(self, result: dict[str, Any]) -> list:
        t2_chart = result.get("t2_chart", {})
        if t2_chart and t2_chart.get("violations"):
            return t2_chart["violations"]
        for key in ("xbar_chart", "r_chart", "s_chart", "i_chart", "mr_chart",
                    "p_chart", "np_chart", "c_chart", "u_chart",
                    "cusum_chart", "ewma_chart"):
            chart = result.get(key)
            if isinstance(chart, dict) and chart.get("violations"):
                return chart["violations"]
        for key in ("laney_p_chart", "laney_u_chart"):
            chart = result.get(key)
            if isinstance(chart, dict):
                indices = chart.get("violation_indices", [])
                if indices:
                    return [{"point": i, "rule": "Laney", "desc": f"点 {i} 越界"} for i in indices]
        v = result.get("violations", [])
        return v if isinstance(v, list) else []

    def _on_root_cause(self):
        if self.df is None or self.current_result is None:
            QMessageBox.information(self, "根因分析", "请先运行 SPC 分析")
            return
        col = self.col_combo.currentText()
        result = self.current_result.get("result", {})
        violations = self._extract_violations(result)
        if not violations:
            QMessageBox.information(self, "根因分析", "当前分析结果无异常点，无法进行根因分析")
            return
        try:
            from ui.dialogs.root_cause_dialog import RootCauseDialog
            dlg = RootCauseDialog(
                self.df, col, violations,
                subgroup_size=self.subgroup_spin.value(),
                chart_type=self.chart_type_combo.currentText(),
                parent=self,
            )
            dlg.exec()
        except Exception as e:
            QMessageBox.warning(self, "根因分析", f"分析失败: {e}")

    def _render_chart(self, result: dict, chart_type: str):
        try:
            chart_data = result if result else {"chart_type": chart_type, "data": [], "cl": 0}
            chart_data.setdefault("chart_type", chart_type)
            fig = create_control_chart(chart_data, title=f"{chart_type} 控制图", options=self._chart_options)
            self._render_figure(fig)
            self._add_chart_toolbar()
            if getattr(self, "live_check", None) is not None and self.live_check.isChecked():
                from ui.widgets.chart_zoom import attach_wheel_zoom
                attach_wheel_zoom(self.canvas)
            self.set_chart_type(chart_type)
        except Exception as e:
            self._clear_canvas()
            err_label = QLabel(f"图表渲染失败: {e}")
            err_label.setStyleSheet("color: #E00000; padding: 12px;")
            err_label.setWordWrap(True)
            self.chart_layout.addWidget(err_label)

    def refresh_texts(self):
        self.title_label.setText(i18n.tr("spc.title"))
        self.run_btn.setText(i18n.tr("spc.run_btn"))
        self.result_label.setText(i18n.tr("spc.result"))
        self.root_cause_btn.setText(i18n.tr("spc.root_cause"))

    def _on_header_clicked(self, index: int):
        item = self.data_table.horizontalHeaderItem(index)
        if item is None:
            return
        col_name = item.text()
        combo_items = [self.col_combo.itemText(i) for i in range(self.col_combo.count())]
        if col_name in combo_items:
            self.col_combo.setCurrentText(col_name)
            self.data_table.selectColumn(index)


def _compute_spc(frame, col, chart_type, subgroup_size, selected_cols,
                 cusum_k, cusum_h, ewma_lam, ewma_l, laney_alpha,
                 spec_on, usl, lsl, nelson) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if chart_type == "Hotelling T²":
        result = hotelling.analyze(frame, selected_cols)
    else:
        data = cached_numeric(frame, col).dropna()
        if chart_type == "XBar-R":
            result = xbar_r.analyze(data, subgroup_size)
        elif chart_type == "XBar-S":
            result = xbar_s.analyze(data, subgroup_size)
        elif chart_type == "I-MR":
            result = imr.analyze(data)
        elif chart_type == "P Chart":
            result = p_chart.analyze(data, pd.Series([subgroup_size] * len(data)))
        elif chart_type == "NP Chart":
            result = np_chart.analyze(data, subgroup_size)
        elif chart_type == "C Chart":
            result = c_chart.analyze(data)
        elif chart_type == "U Chart":
            result = u_chart.analyze(data, pd.Series([subgroup_size] * len(data)))
        elif chart_type == "CUSUM":
            result = cusum.analyze(data, k=cusum_k, h=cusum_h)
        elif chart_type == "EWMA":
            result = ewma.analyze(data, lam=ewma_lam, L=ewma_l)
        elif chart_type == "Laney P'":
            sample_sizes = pd.Series([subgroup_size] * len(data))
            result = laney.laney_p_prime(data.values, sample_sizes.values, alpha=laney_alpha)
        elif chart_type == "Laney U'":
            sample_sizes = pd.Series([subgroup_size] * len(data))
            result = laney.laney_u_prime(data.values, sample_sizes.values, alpha=laney_alpha)
    if spec_on:
        result["usl"] = usl
        result["lsl"] = lsl
    if not nelson:
        for chart_key in ("xbar_chart", "r_chart", "s_chart", "i_chart", "mr_chart",
                          "p_chart", "np_chart", "c_chart", "u_chart",
                          "cusum_chart", "ewma_chart", "laney_p_chart", "laney_u_chart"):
            chart = result.get(chart_key, {})
            if isinstance(chart, dict):
                chart["violations"] = []
    return {
        "analysis_type": chart_type,
        "params": {"column": col, "subgroup_size": subgroup_size, "chart_type": chart_type},
        "result": result,
        "chart_data": result,
    }
