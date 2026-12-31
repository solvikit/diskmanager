"""Экран «Восстановление ФС» закрыт, пока операция ещё идёт."""
import sys
import threading

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)


def test_closed_view_keeps_running_operation_alive():
    """Поток — не дочерний: иначе Qt аварийно завершает программу."""
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView
    from ui.widgets import surface_scan_panel

    view = FSRepairView(DeviceStateStore())
    release, replies = threading.Event(), []
    view._start_op(lambda: release.wait(5), replies.append)
    w = view._worker
    try:
        assert w.parent() is None      # понятный отказ вместо аварии ниже
        view.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert w.isRunning()
        assert w in surface_scan_panel._LIVE_PANEL_WORKERS
    finally:
        release.set()
        assert w.wait(5_000)
    app.processEvents()
    assert replies == []               # закрытый экран ответа не получает
    assert w not in surface_scan_panel._LIVE_PANEL_WORKERS
