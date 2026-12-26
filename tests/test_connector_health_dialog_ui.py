"""v4.9.0 Phase 4 连接器健康与配置档案对话框离屏 UI 回归测试。"""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from connectors.health import HealthRegistry
from connectors.profiles import ConnectionProfile, save_profiles
from ui.dialogs.connector_health_dialog import ConnectorHealthDialog


def _app():
    return QApplication.instance() or QApplication([])


def test_connector_health_dialog_shows_v490_diagnostics_and_profiles(tmp_path, monkeypatch):
    import config.settings as settings

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {})

    save_profiles([
        ConnectionProfile(
            profile_id="p1",
            plugin="http_ingest",
            name="edge-1",
            config={"mode": "poll", "url": "http://127.0.0.1:8080/m"},
            mapping_id="m1",
        ),
        ConnectionProfile(
            profile_id="p2",
            plugin="modbus_rtu",
            name="bad-rtu",
            config={"port": ""},  # 非法配置用于验证告警展示
        ),
    ])

    _app()
    reg = HealthRegistry()
    reg.mark_ok("edge-1", samples=25)
    reg.update_extra(
        "edge-1",
        buffered_records=3,
        dropped_records=1,
        out_of_order=2,
        duplicates=4,
        max_clock_skew_s=12.5,
        clock_skew_warning=True,
    )

    dlg = ConnectorHealthDialog(registry=reg, runner=None, auto_refresh_ms=0)
    try:
        # 3 个页签：运行时状态 / 插件与依赖 / 连接档案与映射
        assert dlg.tabs.count() == 3

        # 运行时状态包含缓冲/丢弃、乱序/重复、时钟偏差列
        assert dlg.health_table.rowCount() == 1
        assert dlg.health_table.item(0, 5).text() == "3/1"
        assert dlg.health_table.item(0, 6).text() == "2/4"
        assert dlg.health_table.item(0, 7).text() == "12.5s"

        # 插件页签包含 modbus_rtu 和 http_ingest 且展示能力与安装指引
        plugin_names = [dlg.plugin_table.item(r, 0).text() for r in range(dlg.plugin_table.rowCount())]
        assert "http_ingest" in plugin_names
        assert "modbus_rtu" in plugin_names

        # 连接档案校验：1 通过 + 1 失败
        dlg._on_validate_profiles()
        assert dlg.profile_table.rowCount() == 2
        statuses = {
            dlg.profile_table.item(r, 0).text(): dlg.profile_table.item(r, 5).text()
            for r in range(dlg.profile_table.rowCount())
        }
        assert "通过" in statuses["edge-1"]
        assert "通过" not in statuses["bad-rtu"]
    finally:
        dlg.close()


def test_connector_health_dialog_timer_preserves_selection_and_nonblocking_discover(tmp_path, monkeypatch):
    from PySide6.QtCore import QThread
    from PySide6.QtWidgets import QFileDialog

    import config.settings as settings
    import connectors.profiles as profiles_mod
    import connectors.registry as registry_mod

    cfg_path = tmp_path / "user_config.json"
    monkeypatch.setattr(settings, "_USER_CONFIG_PATH", str(cfg_path))
    monkeypatch.setattr(settings, "_user_overrides", {})
    save_profiles([ConnectionProfile(profile_id="p1", plugin="http_ingest", name="edge-1", config={"mode": "poll", "url": "http://127.0.0.1:8080/m"})])

    app = _app()
    reg = HealthRegistry()
    reg.mark_ok("edge-1", samples=10)
    reg.mark_ok("edge-2", samples=20)
    dlg = ConnectorHealthDialog(registry=reg, runner=None, auto_refresh_ms=0)
    try:
        # 定时器原地刷新保留选中行与 pinned 状态提示
        dlg.health_table.selectRow(0)
        dlg._set_action_status("custom msg", pin_s=10.0)
        dlg._on_timer_refresh()
        assert dlg.health_table.selectionModel().selectedRows()[0].row() == 0
        assert dlg.status_label.text() == "custom msg"

        # 端点发现在后台线程执行并回显结果
        seen_off_main = []

        class _FakeConn:
            @classmethod
            def discover_endpoints(cls, timeout_s=1.0):
                _ = timeout_s
                seen_off_main.append(QThread.currentThread() is not app.thread())
                return [{"endpoint": "sim://port/1", "description": "demo"}]

        class _FakeInfo:
            name = "fake_disc"
            category = "sim"
            available = True
            install_hint = ""
            description = "demo"
            capabilities = None
            create = _FakeConn

        monkeypatch.setattr(registry_mod, "discover", lambda refresh=False: {"fake_disc": _FakeInfo()})
        dlg._on_discover_endpoints()
        assert seen_off_main == [True]
        assert "sim://port/1" in dlg.status_label.text()
        assert len(dlg._last_discovered_endpoints) == 1

        # 导出模板失败时不抛异常并提示错误
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **kw: (str(tmp_path / "out.json"), "JSON (*.json)"))

        def _fail_export(_profs, _path):
            raise OSError("disk full")

        monkeypatch.setattr(profiles_mod, "export_profiles_template", _fail_export)
        dlg._on_export_template()
        assert "disk full" in dlg.status_label.text()
    finally:
        dlg.close()
