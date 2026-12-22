"""连接器健康与采集档案页（v3.8.0-⑦；v4.9.0 扩展诊断指标、能力声明与连接档案）。

数据来源:
- connectors.health.HealthRegistry 快照（采集线程实时写入，含缓冲/丢弃/乱序/时钟偏差）
- connectors.registry 插件清单（能力声明、可用性与安装指引）
- connectors.profiles 连接配置档案（静态校验、端点发现、脱敏模板导出）
"""
from __future__ import annotations

import time

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
)

from connectors.health import STATUS_COLORS, STATUS_LABELS
from core.i18n import i18n
from ui.theme import BUTTON_PRIMARY_STRETCH, BUTTON_SECONDARY

_HEALTH_COLUMNS = (
    "数据源", "类型", "状态", "连续失败", "累计样本",
    "缓冲/丢弃", "乱序/重复", "时钟偏差", "最近成功", "最近错误", "下次重试",
)
_PLUGIN_COLUMNS = ("插件", "类别", "可用", "能力", "安装指引", "说明")
_PROFILE_COLUMNS = ("档案名称", "插件", "启用", "映射模板", "凭据引用", "配置校验")


def _fmt_ts(ts: float) -> str:
    if not ts:
        return "—"
    return time.strftime("%H:%M:%S", time.localtime(ts))


def _fmt_capabilities(caps) -> str:
    if caps is None:
        return "—"
    tags = []
    if getattr(caps, "supports_discovery", False):
        tags.append("发现")
    if getattr(caps, "supports_push", False):
        tags.append("推送")
    if getattr(caps, "supports_auth", False):
        tags.append("鉴权")
    if getattr(caps, "supports_tls", False):
        tags.append("TLS")
    if getattr(caps, "supports_source_ts", False):
        tags.append("源时间戳")
    return " / ".join(tags) if tags else "轮询"


class ConnectorHealthDialog(QDialog):
    """连接健康度 — 运行时诊断 + 插件能力/依赖 + 连接档案校验与导出。"""

    def __init__(self, registry=None, runner=None, parent=None,
                 auto_refresh_ms: int = 3000):
        super().__init__(parent)
        self.registry = registry
        self.runner = runner
        self.setWindowTitle(i18n.tr("connector_health.title"))
        self.resize(1020, 520)
        self._setup_ui()
        self.refresh()
        if auto_refresh_ms:
            self._timer = QTimer(self)
            self._timer.setInterval(auto_refresh_ms)
            self._timer.timeout.connect(self.refresh)
            self._timer.start()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.tabs = QTabWidget()
        self.health_table = self._make_table(list(_HEALTH_COLUMNS))
        self.plugin_table = self._make_table(list(_PLUGIN_COLUMNS))
        self.profile_table = self._make_table(list(_PROFILE_COLUMNS))
        self.tabs.addTab(self.health_table, i18n.tr("connector_health.tab_runtime"))
        self.tabs.addTab(self.plugin_table, i18n.tr("connector_health.tab_plugins"))
        self.tabs.addTab(self.profile_table, i18n.tr("connector_health.tab_profiles"))
        layout.addWidget(self.tabs, 1)

        bar = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color: #737373; font-size: 11px;")
        bar.addWidget(self.status_label)
        bar.addStretch()
        for key, slot in (
            ("connector_health.refresh", self.refresh),
            ("connector_health.reconnect", self._on_reconnect),
            ("connector_health.validate", self._on_validate_profiles),
            ("connector_health.discover", self._on_discover_endpoints),
            ("connector_health.export_template", self._on_export_template),
        ):
            btn = QPushButton(i18n.tr(key))
            btn.setStyleSheet(BUTTON_SECONDARY)
            btn.clicked.connect(slot)
            bar.addWidget(btn)
        close_btn = QPushButton(i18n.tr("connector_health.close"))
        close_btn.setStyleSheet(BUTTON_PRIMARY_STRETCH)
        close_btn.clicked.connect(self.accept)
        bar.addWidget(close_btn)
        layout.addLayout(bar)

    @staticmethod
    def _make_table(headers: list[str]) -> QTableWidget:
        table = QTableWidget()
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setVisible(False)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        table.horizontalHeader().setStretchLastSection(True)
        return table

    # ---------- 刷新 ----------
    def refresh(self):
        self._refresh_health()
        self._refresh_plugins()
        self._refresh_profiles()

    def _refresh_health(self):
        snapshot = self.registry.snapshot() if self.registry is not None else {}
        self.health_table.setRowCount(0)
        now = time.time()
        for name, state in sorted(snapshot.items()):
            row = self.health_table.rowCount()
            self.health_table.insertRow(row)
            retry_in = max(0.0, float(state.get("next_retry_ts", 0.0)) - now)
            extra = state.get("extra") or {}
            buffered = int(extra.get("buffered_records", 0) or 0)
            dropped = int(extra.get("dropped_records", 0) or 0) + int(extra.get("rate_dropped", 0) or 0)
            ooo = int(extra.get("out_of_order", 0) or 0)
            dups = int(extra.get("duplicates", 0) or 0)
            skew = float(extra.get("max_clock_skew_s", 0.0) or 0.0)
            skew_warn = bool(extra.get("clock_skew_warning", False))
            values = (
                name,
                state.get("kind", "connector"),
                STATUS_LABELS.get(state.get("status", ""), state.get("status", "")),
                str(state.get("consecutive_errors", 0)),
                str(state.get("samples", 0)),
                f"{buffered}/{dropped}" if (buffered or dropped) else "0/0",
                f"{ooo}/{dups}" if (ooo or dups) else "0/0",
                f"{skew:.1f}s" if skew > 0 else "—",
                _fmt_ts(state.get("last_ok_ts", 0.0)),
                state.get("last_error", "") or "—",
                f"{retry_in:.1f}s" if retry_in > 0 else "—",
            )
            color = QColor(STATUS_COLORS.get(state.get("status", ""), "#d8dce2"))
            for col, text in enumerate(values):
                item = QTableWidgetItem(str(text))
                item.setData(Qt.UserRole, name)
                if col in (0, 2):
                    item.setForeground(color)
                elif (col == 5 and dropped > 0) or (col == 7 and skew_warn):
                    item.setForeground(QColor("#E00000"))
                self.health_table.setItem(row, col, item)
        if not snapshot:
            self.status_label.setText(i18n.tr("connector_health.empty"))
        else:
            bad = sum(1 for s in snapshot.values()
                      if s.get("status") in ("error", "degraded"))
            self.status_label.setText(
                i18n.tr("connector_health.summary").format(n=len(snapshot), bad=bad))

    def _refresh_plugins(self):
        try:
            from connectors.registry import discover
            infos = discover()
        except Exception:
            infos = {}
        self.plugin_table.setRowCount(0)
        for name, info in sorted(infos.items()):
            row = self.plugin_table.rowCount()
            self.plugin_table.insertRow(row)
            values = (
                name,
                info.category,
                "✓" if info.available else "✗",
                _fmt_capabilities(getattr(info, "capabilities", None)),
                getattr(info, "install_hint", "") or "—",
                info.description,
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(str(text))
                item.setData(Qt.UserRole, name)
                if col == 2:
                    item.setForeground(QColor("#3E9B68" if info.available
                                              else "#E00000"))
                self.plugin_table.setItem(row, col, item)

    def _refresh_profiles(self) -> tuple[int, int]:
        try:
            from connectors.profiles import load_profiles
            from connectors.registry import validate_connector_config
            profiles = load_profiles()
        except Exception:
            profiles = []
            validate_connector_config = None
        self.profile_table.setRowCount(0)
        ok_count = 0
        for prof in profiles:
            row = self.profile_table.rowCount()
            self.profile_table.insertRow(row)
            errs = (
                validate_connector_config(prof.plugin, prof.to_runtime_spec()["config"])
                if callable(validate_connector_config)
                else []
            )
            if not errs:
                ok_count += 1
            check_text = "✓ 通过" if not errs else "; ".join(errs)
            values = (
                prof.name,
                prof.plugin,
                "启用" if prof.enabled else "停用",
                prof.mapping_id or "—",
                f"{len(prof.secret_refs)} 项" if prof.secret_refs else "无",
                check_text,
            )
            for col, text in enumerate(values):
                item = QTableWidgetItem(str(text))
                item.setData(Qt.UserRole, prof.profile_id)
                if col == 5:
                    item.setForeground(QColor("#3E9B68" if not errs else "#E00000"))
                self.profile_table.setItem(row, col, item)
        return len(profiles), ok_count

    # ---------- 槽 ----------
    def _selected_names(self) -> list[str]:
        rows = self.health_table.selectionModel().selectedRows()
        names = []
        for idx in rows:
            item = self.health_table.item(idx.row(), 0)
            if item is not None:
                names.append(item.data(Qt.UserRole) or item.text())
        return names

    def _on_reconnect(self):
        names = self._selected_names()
        if not names:
            self.status_label.setText(i18n.tr("connector_health.select_hint"))
            return
        if self.runner is None:
            self.status_label.setText(i18n.tr("connector_health.no_runner"))
            return
        done = sum(1 for name in names if self.runner.reconnect(str(name)))
        self.refresh()
        self.status_label.setText(i18n.tr("connector_health.reconnected").format(n=done))

    def _on_validate_profiles(self):
        total, ok_count = self._refresh_profiles()
        self.tabs.setCurrentWidget(self.profile_table)
        if total == 0:
            self.status_label.setText(i18n.tr("connector_health.profiles_empty"))
        else:
            self.status_label.setText(
                i18n.tr("connector_health.profiles_summary").format(n=total, ok=ok_count)
            )

    def _on_discover_endpoints(self):
        from connectors.registry import discover
        selected_plugin = ""
        rows = self.plugin_table.selectionModel().selectedRows()
        if rows:
            item = self.plugin_table.item(rows[0].row(), 0)
            if item is not None:
                selected_plugin = str(item.data(Qt.UserRole) or item.text())
        infos = discover()
        found = []
        targets = [infos[selected_plugin]] if selected_plugin in infos else list(infos.values())
        for info in targets:
            fn = getattr(info.create, "discover_endpoints", None)
            if callable(fn):
                try:
                    found.extend(fn(timeout_s=1.0) or [])
                except Exception:
                    continue
        if not found:
            self.status_label.setText(i18n.tr("connector_health.discover_none"))
        else:
            self.status_label.setText(
                i18n.tr("connector_health.discover_found").format(n=len(found))
            )

    def _on_export_template(self):
        from connectors.profiles import export_profiles_template, load_profiles

        profiles = load_profiles()
        if not profiles:
            self.status_label.setText(i18n.tr("connector_health.profiles_empty"))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("connector_health.export_template"),
            "connector_profiles_template.json", "JSON (*.json)",
        )
        if not path:
            return
        export_profiles_template(profiles, path)
        self.status_label.setText(i18n.tr("connector_health.template_exported"))
