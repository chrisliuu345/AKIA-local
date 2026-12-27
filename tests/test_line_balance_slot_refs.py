"""Click the two skill buttons and drop the tab reference.

Runs only on the fix worktree. It is not part of tests/test_skill_ui.py.
"""

import gc
import weakref

from PySide6.QtWidgets import QApplication

from ui.tabs.line_balance_tab import LineBalanceTab


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_skill_buttons_record_each_phase_once(capfd):
    _app()
    tab = LineBalanceTab()
    calls = []
    tab._record_skill_result = calls.append
    tab.btn_skill_baseline.click()
    tab.btn_skill_remeasure.click()
    assert calls == ["baseline", "re_measure"]
    captured = capfd.readouterr()
    assert "Traceback" not in captured.out
    assert "Traceback" not in captured.err


def test_balance_buttons_record_each_phase_once(capfd):
    _app()
    tab = LineBalanceTab()
    calls = []
    tab._record_standard_balance = calls.append
    tab.btn_balance_baseline.click()
    tab.btn_balance_retest.click()
    assert calls == ["baseline", "re_measure"]
    captured = capfd.readouterr()
    assert "Traceback" not in captured.out
    assert "Traceback" not in captured.err


def test_tab_weakref_drops_after_gc():
    _app()
    tab = LineBalanceTab()
    ref = weakref.ref(tab)
    del tab
    gc.collect()
    assert ref() is None
