"""Панель «История проверок»: строки, сравнение, итог по журналу ошибок."""
from __future__ import annotations

from types import SimpleNamespace

from PyQt6.QtWidgets import QApplication

import core.check_recorder as cr
from ui.widgets.check_history_panel import CheckHistoryPanel

_app = QApplication.instance() or QApplication([])


def _seed(count=6):
    cr._store.append_snapshot(SimpleNamespace(
        path="/dev/sda", serial="Z3", power_on_hours=20000, health_status="Good",
        temperature_c=30.0, smart_attributes=[], selftest_log=None,
        error_log={"count": count, "entries": []}))


def _texts(panel):
    t = panel._table
    return [[t.item(r, c).text() if t.item(r, c) else "" for c in range(4)]
            for r in range(t.rowCount())]


def test_empty_device_shows_hint():
    p = CheckHistoryPanel()
    p.set_device("/dev/sda")
    assert "Пока нет записей" in _texts(p)[0][3]


def test_rows_and_change_vs_previous():
    _seed()
    cr._store.append_check("Z3", "/dev/sda", "surface_scan", "passed", {"slow_blocks": 3})
    cr._store.append_check("Z3", "/dev/sda", "surface_scan", "failed", {"slow_blocks": 9})
    p = CheckHistoryPanel()
    p.set_device("/dev/sda")
    rows = _texts(p)
    assert rows[0][1] == "Проверка поверхности" and rows[0][2] == "есть ошибки"
    assert "slow_blocks: 3 → 9" in rows[0][3] and rows[1][3] == ""


def test_summary_says_growing_or_not():
    _seed(6)
    p = CheckHistoryPanel()
    p.set_device("/dev/sda")
    assert "не растёт" in p._summary.text()
    _seed(8)
    p.refresh()
    assert "РАСТЁТ" in p._summary.text() and "6" in p._summary.text() and "8" in p._summary.text()


def test_results_dict_has_warning():
    from ui.widgets.check_history_panel import _RESULTS
    assert "warning" in _RESULTS


def test_warning_result_shown_in_rows():
    _seed()
    cr._store.append_check("Z3", "/dev/sda", "surface_scan", "warning",
                           {"slow_blocks": 2})
    p = CheckHistoryPanel()
    p.set_device("/dev/sda")
    assert _texts(p)[0][2] == "есть замечания"
