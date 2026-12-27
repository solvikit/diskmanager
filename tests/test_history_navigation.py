"""R7: раздел «История проверок» в главном окне.

- меню содержит «История проверок» вторым пунктом (SEC_HISTORY);
- navigate_to_history(check_id) открывает раздел и выделяет запись;
- двойной щелчок в CheckHistoryPanel → open_requested(id) → раздел;
- repeat_requested(device, kind) ведёт в нужный раздел по repeat_target.
"""

from __future__ import annotations

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:  # pragma: no cover - PyQt6 not installed
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    from ui import main_window as mw

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _snap(path="/dev/sda", serial="SN1", **kw):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path, model="WD Blue 1TB", serial=serial,
        health_status="Good", capacity_bytes=256_000_000_000,
        device_type="HDD", transport="SATA", temperature_c=33.0,
        last_updated_ts=time.monotonic() - 60.0, **kw)


def _make_window(tmp_path, with_history=True):
    from core.device_state_store import DeviceStateStore
    from core.history_store import HistoryStore
    from ui.main_window import DiskDiagnosticsCenterWindow

    store = DeviceStateStore()
    store._devices["/dev/sda"] = _snap()
    hist = None
    if with_history:
        hist = HistoryStore(db_path=tmp_path / "h.db")
        hist.open()
    return DiskDiagnosticsCenterWindow(store, history_store=hist), hist


def _insert_check(db_path, serial="SN1", device="/dev/sda",
                  kind="surface_scan", result="passed"):
    import json
    import sqlite3

    conn = sqlite3.connect(str(db_path))
    # serial_for() читает серийник из smart_snapshots — нужен снимок
    conn.execute(
        """INSERT INTO smart_snapshots
           (device, timestamp, health_status, serial)
           VALUES (?, '2026-12-20T11:00:00+00:00', 'Good', ?)""",
        (device, serial))
    conn.execute(
        """INSERT INTO device_checks
           (serial, device, kind, started_at, result, poh, host_id,
            source, dedupe, metrics_json)
           VALUES (?, ?, ?, ?, ?, NULL, '', 'app', NULL, ?)""",
        (serial, device, kind, "2026-12-20T12:00:00+00:00", result,
         json.dumps({})))
    conn.commit()
    cid = conn.execute("SELECT max(id) FROM device_checks").fetchone()[0]
    conn.close()
    return cid


def test_history_is_second_section():
    from ui.main_window import _get_sections, SEC_HISTORY

    labels = [label for _idx, label in _get_sections()]
    assert labels[1] == "История проверок"
    idxs = [i for i, _ in _get_sections()]
    assert idxs[1] == SEC_HISTORY


def test_navigate_to_history_opens_view(tmp_path):
    from ui.main_window import SEC_HISTORY
    from ui.views.check_history_view import CheckHistoryView

    win, _hist = _make_window(tmp_path)
    try:
        win.navigate_to_history()
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_HISTORY
        assert isinstance(win._stack.widget(SEC_HISTORY), CheckHistoryView)
    finally:
        win.close()
        win.deleteLater()


def test_navigate_to_history_selects_check(tmp_path):
    from ui.main_window import SEC_HISTORY

    win, hist = _make_window(tmp_path)
    try:
        cid = _insert_check(hist._db_path)
        win.navigate_to_history(check_id=cid)
        QApplication.processEvents()
        view = win._stack.widget(SEC_HISTORY)
        # выбранная строка в списке — наша запись
        item = view._list.currentItem()
        from PyQt6.QtCore import Qt
        assert item is not None
        assert item.data(Qt.ItemDataRole.UserRole) == cid
    finally:
        win.close()
        win.deleteLater()


def test_panel_double_click_emits_id(tmp_path):
    """CheckHistoryPanel: двойной щелчок по строке → open_requested(id)."""
    from ui.widgets.check_history_panel import CheckHistoryPanel
    from PyQt6.QtCore import Qt

    win, hist = _make_window(tmp_path)
    try:
        cid = _insert_check(hist._db_path)
        panel = CheckHistoryPanel(hist)
        got = []
        panel.open_requested.connect(got.append)
        panel.set_device("/dev/sda")
        panel.refresh()
        # найти строку с нашим id
        found = False
        for r in range(panel._table.rowCount()):
            cell = panel._table.item(r, 0)
            if cell is not None \
                    and cell.data(Qt.ItemDataRole.UserRole) == cid:
                panel._table.cellDoubleClicked.emit(r, 0)
                found = True
                break
        assert found
        assert got == [cid]
        panel.deleteLater()
    finally:
        win.close()
        win.deleteLater()


def test_repeat_routes_by_kind(tmp_path):
    """repeat_requested: full_check→экран проверки, benchmark→тест скорости,
    fs_repair→восстановление, remap→обслуживание."""
    from ui.main_window import (
        SEC_BENCHMARK, SEC_HISTORY, SEC_MAINTENANCE, SEC_RECOVERY,
        SEC_SUMMARY,
    )
    from ui.views.check_history_view import CheckHistoryView
    from ui.views.full_check_view import FullCheckView

    win, _hist = _make_window(tmp_path)
    try:
        view = CheckHistoryView(win._history_store, win._store)
        view.repeat_requested.connect(win._on_history_repeat)

        view.repeat_requested.emit("/dev/sda", "full_check")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_SUMMARY
        assert isinstance(win._stack.widget(SEC_SUMMARY), FullCheckView)

        view.repeat_requested.emit("/dev/sda", "benchmark")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_BENCHMARK

        view.repeat_requested.emit("/dev/sda", "fs_repair")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_RECOVERY
        # Регрессия ревью: «Повторить» fs_repair должен открыть экран
        # ремонта ФС, а не просто хаб — action_key был «fs_repair»,
        # а _on_recovery_action знает только «fsck».
        assert win._fs_repair_view is not None

        view.repeat_requested.emit("/dev/sda", "remap")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_MAINTENANCE

        view.deleteLater()
    finally:
        win.close()
        win.deleteLater()


def test_history_view_wired_in_main_window(tmp_path):
    """Раздел истории создаётся с repeat_requested → _on_history_repeat."""
    from ui.main_window import SEC_HISTORY
    from ui.views.check_history_view import CheckHistoryView

    win, _hist = _make_window(tmp_path)
    try:
        win.navigate_to_history()
        QApplication.processEvents()
        view = win._stack.widget(SEC_HISTORY)
        assert isinstance(view, CheckHistoryView)
        assert view._history is win._history_store
        assert view._devices is win._store
    finally:
        win.close()
        win.deleteLater()
