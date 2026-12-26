"""连接器健康与采集档案页（v3.8.0-⑦；v4.9.0 扩展诊断指标、能力声明与连接档案）。

数据来源:
- connectors.health.HealthRegistry 快照（采集线程实时写入，含缓冲/丢弃/乱序/时钟偏差）
- connectors.registry 插件清单（能力声明、可用性与安装指引）
- connectors.profiles 连接配置档案（静态校验、端点发现、脱敏模板导出）
"""
from __future__ import annotations

import time

from PySide6.QtCore import QItemSelectionModel, Qt, QTimer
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
from core.sanitize import sanitize_error_text
from ui.theme import BUTTON_PRIMARY_STRETCH, BUTTON_SECONDARY

_HEALTH_COLUMN_KEYS = (
    "connector_health.col_source",
    "connector_health.col_type",
    "connector_health.col_status",
    "connector_health.col_failures",
    "connector_health.col_samples",
    "connector_health.col_buffer_drop",
    "connector_health.col_ooo_dup",
    "connector_health.col_clock_skew",
    "connector_health.col_last_ok",
    "connector_health.col_last_error",
    "connector_health.col_next_retry",
)
_PLUGIN_COLUMN_KEYS = (
    "connector_health.col_plugin",
    "connector_health.col_category",
    "connector_health.col_available",
    "connector_health.col_capabilities",
    "connector_health.col_install_hint",
    "connector_health.col_description",
)
_PROFILE_COLUMN_KEYS = (
    "connector_health.col_profile_name",
    "connector_health.col_plugin",
    "connector_health.col_enabled",
    "connector_health.col_mapping",
    "connector_health.col_secret_refs",
    "connector_health.col_validation",
)


def _fmt_ts(ts: float) -> str:
    if not ts:
        return "—"
    return time.strftime("%H:%M:%S", time.localtime(ts))


def _fmt_capabilities(caps) -> str:
    if caps is None:
        return "—"
    tags = []
    if getattr(caps, "supports_discovery", False):
        tags.append(i18n.tr("connector_health.cap_discovery"))
    if getattr(caps, "supports_push", False):
        tags.append(i18n.tr("connector_health.cap_push"))
    if getattr(caps, "supports_auth", False):
        tags.append(i18n.tr("connector_health.cap_auth"))
    if getattr(caps, "supports_tls", False):
        tags.append(i18n.tr("connector_health.cap_tls"))
    if getattr(caps, "supports_source_ts", False):
        tags.append(i18n.tr("connector_health.cap_source_ts"))
    return " / ".join(tags) if tags else i18n.tr("connector_health.cap_poll")


def _scan_endpoints(targets: list[tuple[str, object]]) -> list[dict]:
    found: list[dict] = []
    for _name, fn in targets:
        try:
            items = fn(timeout_s=1.0) or []
            for item in items:
                found.append(item if isinstance(item, dict) else {"endpoint": str(item)})
        except Exception:
            continue
    return found


class ConnectorHealthDialog(QDialog):
    """连接健康度 — 运行时诊断 + 插件能力/依赖 + 连接档案校验与导出。"""

    def __init__(self, registry=None, runner=None, parent=None,
                 auto_refresh_ms: int = 3000):
        super().__init__(parent)
        self.registry = registry
        self.runner = runner
        self._discover_btn: QPushButton | None = None
        self._last_discovered_endpoints: list[dict] = []
        self._status_pinned_until: float = 0.0
        self.setWindowTitle(i18n.tr("connector_health.title"))
        self.resize(1020, 520)
        self._setup_ui()
        self.refresh()
        if auto_refresh_ms:
            self._timer = QTimer(self)
            self._timer.setInterval(auto_refresh_ms)
            self._timer.timeout.connect(self._on_timer_refresh)
            self._timer.start()

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)

        self.tabs = QTabWidget()
        self.health_table = self._make_table([i18n.tr(k) for k in _HEALTH_COLUMN_KEYS])
        self.plugin_table = self._make_table([i18n.tr(k) for k in _PLUGIN_COLUMN_KEYS])
        self.profile_table = self._make_table([i18n.tr(k) for k in _PROFILE_COLUMN_KEYS])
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
            if key == "connector_health.discover":
                self._discover_btn = btn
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

    def _set_action_status(self, text: str, pin_s: float = 6.0, tooltip: str = "") -> None:
        self.status_label.setText(text)
        self.status_label.setToolTip(tooltip)
        self._status_pinned_until = time.monotonic() + max(0.0, pin_s)

    # ---------- 刷新 ----------
    def refresh(self):
        self._refresh_health(update_status=True)
        self._refresh_plugins()
        self._refresh_profiles()

    def _on_timer_refresh(self):
        update_status = (
            time.monotonic() >= self._status_pinned_until
            and self.tabs.currentWidget() is self.health_table
        )
        self._refresh_health(update_status=update_status)

    def _refresh_health(self, update_status: bool = True):
        snapshot = self.registry.snapshot() if self.registry is not None else {}
        selected = set(self._selected_names())
        items = sorted(snapshot.items())
        new_keys = [name for name, _ in items]
        existing_keys = [
            (self.health_table.item(r, 0).data(Qt.UserRole) or self.health_table.item(r, 0).text())
            if self.health_table.item(r, 0) is not None
            else ""
            for r in range(self.health_table.rowCount())
        ]
        in_place = existing_keys == new_keys
        if not in_place:
            self.health_table.setRowCount(len(items))
        now = time.time()
        default_fg = QColor("#d8dce2")
        for row, (name, state) in enumerate(items):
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
                item = self.health_table.item(row, col)
                if item is None:
                    item = QTableWidgetItem(str(text))
                    self.health_table.setItem(row, col, item)
                else:
                    item.setText(str(text))
                item.setData(Qt.UserRole, name)
                if col in (0, 2):
                    item.setForeground(color)
                elif (col == 5 and dropped > 0) or (col == 7 and skew_warn):
                    item.setForeground(QColor("#E00000"))
                else:
                    item.setForeground(default_fg)
        if not in_place and selected:
            sel_model = self.health_table.selectionModel()
            if sel_model is not None:
                model = self.health_table.model()
                sel_model.clearSelection()
                for row, (name, _) in enumerate(items):
                    if name in selected:
                        sel_model.select(
                            model.index(row, 0),
                            QItemSelectionModel.Select | QItemSelectionModel.Rows,
                        )
        if update_status:
            self.status_label.setToolTip("")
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
            check_text = i18n.tr("connector_health.check_pass") if not errs else "; ".join(errs)
            secret_text = (
                i18n.tr("connector_health.secret_refs_count").format(n=len(prof.secret_refs))
                if prof.secret_refs
                else i18n.tr("connector_health.secret_refs_none")
            )
            values = (
                prof.name,
                prof.plugin,
                i18n.tr("connector_health.status_enabled") if prof.enabled
                else i18n.tr("connector_health.status_disabled"),
                prof.mapping_id or "—",
                secret_text,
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
            self._set_action_status(i18n.tr("connector_health.select_hint"))
            return
        if self.runner is None:
            self._set_action_status(i18n.tr("connector_health.no_runner"))
            return
        done = sum(1 for name in names if self.runner.reconnect(str(name)))
        self._refresh_health(update_status=False)
        self._set_action_status(i18n.tr("connector_health.reconnected").format(n=done))

    def _on_validate_profiles(self):
        total, ok_count = self._refresh_profiles()
        self.tabs.setCurrentWidget(self.profile_table)
        if total == 0:
            self._set_action_status(i18n.tr("connector_health.profiles_empty"))
        else:
            self._set_action_status(
                i18n.tr("connector_health.profiles_summary").format(n=total, ok=ok_count)
            )

    def _on_discover_endpoints(self):
        from connectors.registry import discover
        from ui.worker import run_in_worker

        selected_plugin = ""
        rows = self.plugin_table.selectionModel().selectedRows()
        if rows:
            item = self.plugin_table.item(rows[0].row(), 0)
            if item is not None:
                selected_plugin = str(item.data(Qt.UserRole) or item.text())
        infos = discover()
        info_list = [infos[selected_plugin]] if selected_plugin in infos else list(infos.values())
        targets = [
            (info.name, getattr(info.create, "discover_endpoints", None))
            for info in info_list
            if callable(getattr(info.create, "discover_endpoints", None))
        ]
        self._set_action_status(i18n.tr("connector_health.discovering"), pin_s=30.0)
        if self._discover_btn is not None:
            self._discover_btn.setEnabled(False)
        try:
            found = run_in_worker(self, _scan_endpoints, targets)
        except Exception as exc:
            self._set_action_status(
                i18n.tr("connector_health.discover_failed").format(err=sanitize_error_text(exc))
            )
            return
        finally:
            if self._discover_btn is not None:
                self._discover_btn.setEnabled(True)

        self._last_discovered_endpoints = list(found)
        if not found:
            self._set_action_status(i18n.tr("connector_health.discover_none"))
            return
        labels = [str(ep.get("endpoint") or ep) for ep in found]
        preview = ", ".join(labels[:3]) + ("…" if len(labels) > 3 else "")
        summary = i18n.tr("connector_health.discover_found").format(n=len(found))
        self._set_action_status(f"{summary}: {preview}", tooltip="\n".join(labels))

    def _on_export_template(self):
        from connectors.profiles import export_profiles_template, load_profiles

        profiles = load_profiles()
        if not profiles:
            self._set_action_status(i18n.tr("connector_health.profiles_empty"))
            return
        path, _ = QFileDialog.getSaveFileName(
            self, i18n.tr("connector_health.export_template"),
            "connector_profiles_template.json", "JSON (*.json)",
        )
        if not path:
            return
        try:
            export_profiles_template(profiles, path)
        except Exception as exc:
            self._set_action_status(
                i18n.tr("connector_health.export_failed").format(err=sanitize_error_text(exc))
            )
            return
        self._set_action_status(i18n.tr("connector_health.template_exported"))
