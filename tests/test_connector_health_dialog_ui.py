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
