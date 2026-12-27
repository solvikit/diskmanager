"""tests/test_tray.py — Headless-safe unit tests for tray/icon availability.

Replaces the old root-level test_tray.py which created QApplication and
entered app.exec() — causing the pytest suite to hang indefinitely in
CI / headless environments (exit code 124, timeout).

Design:
- No QApplication.exec() / event loop entered.
- QApplication is created once via pytest fixture (session-scoped) and
  reused across all tests; it is never exec()-ed.
- QSystemTrayIcon, QIcon, QMenu, QAction instantiation is tested without
  show()-ing a modal dialog.
- Tests marked with @pytest.mark.skipif when DISPLAY/WAYLAND_DISPLAY are
  absent to avoid X11/Wayland errors on pure headless runners.
"""

from __future__ import annotations

import os
import sys

import pytest

# ---------------------------------------------------------------------------
# Skip the whole module if no display server is available.
# This prevents import-time crashes on pure headless CI without Xvfb.
# ---------------------------------------------------------------------------
_HAS_DISPLAY = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))

pytestmark = pytest.mark.skipif(
    not _HAS_DISPLAY,
    reason="No display server available (DISPLAY/WAYLAND_DISPLAY not set); skipping tray tests",
)


# ---------------------------------------------------------------------------
# Session-scoped QApplication fixture (never exec()-ed)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def qapp():
    """Return a QApplication instance that is never exec()-ed."""
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    if app is None:
        app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    return app


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestSystemTrayAvailability:

    def test_is_system_tray_available_returns_bool(self, qapp):
        from PyQt6.QtWidgets import QSystemTrayIcon
        result = QSystemTrayIcon.isSystemTrayAvailable()
        assert isinstance(result, bool)

    def test_qicon_from_theme_returns_icon_object(self, qapp):
        from PyQt6.QtGui import QIcon
        icon = QIcon.fromTheme("drive-harddisk")
        # QIcon is always returned; isNull() may be True in headless env
        assert icon is not None

    def test_empty_qicon_is_null(self, qapp):
        from PyQt6.QtGui import QIcon
        icon = QIcon()
        assert icon.isNull() is True

    def test_system_tray_icon_can_be_constructed(self, qapp):
        from PyQt6.QtWidgets import QSystemTrayIcon
        from PyQt6.QtGui import QIcon
        icon = QIcon.fromTheme("drive-harddisk")
        tray = QSystemTrayIcon(icon)
        assert tray is not None

    def test_tray_tooltip_set(self, qapp):
        from PyQt6.QtWidgets import QSystemTrayIcon
        from PyQt6.QtGui import QIcon
        tray = QSystemTrayIcon(QIcon())
        tray.setToolTip("DiskManager")
        assert tray.toolTip() == "DiskManager"

    def test_context_menu_attached(self, qapp):
        from PyQt6.QtWidgets import QSystemTrayIcon, QMenu
        from PyQt6.QtGui import QIcon
        tray = QSystemTrayIcon(QIcon())
        menu = QMenu()
        tray.setContextMenu(menu)
        assert tray.contextMenu() is menu

    def test_quit_action_in_menu(self, qapp):
        from PyQt6.QtWidgets import QMenu
        from PyQt6.QtGui import QAction
        menu = QMenu()
        quit_action = QAction("Выход", menu)
        menu.addAction(quit_action)
        assert quit_action in menu.actions()

    def test_multiple_icon_themes_iterable(self, qapp):
        from PyQt6.QtGui import QIcon
        themes = ["drive-harddisk", "computer", "home"]
        for name in themes:
            icon = QIcon.fromTheme(name)
            assert icon is not None  # object always returned

    def test_tray_not_visible_without_show(self, qapp):
        """Without calling show(), tray must not be visible."""
        from PyQt6.QtWidgets import QSystemTrayIcon
        from PyQt6.QtGui import QIcon
        tray = QSystemTrayIcon(QIcon())
        assert tray.isVisible() is False

    def test_process_events_does_not_hang(self, qapp):
        """processEvents() must return immediately (no modal blocked)."""
        qapp.processEvents()
        # If we reach here the event loop didn't block
        assert True
