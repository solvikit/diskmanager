"""Smoke tests: all main sections should open and render non-empty UI."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QWidget

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    from ui import main_window as mw

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _make_snapshot(path: str = "/dev/sda"):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path,
        model="SMOKE_DISK",
        serial="SMK001",
        capacity_bytes=256_000_000_000,
        device_type="SSD",
        transport="SATA",
        health_status="Good",
        temperature_c=33.0,
        smart_enabled=True,
    )


def test_all_sections_open_and_have_visual_content():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import (
        DiskDiagnosticsCenterWindow, _DISK_CONTEXT_SECTIONS,
        _ErrorView, _PlaceholderView, _get_sections,
    )

    store = DeviceStateStore()
    snap = _make_snapshot("/dev/sda")
    store._devices[snap.path] = snap

    win = DiskDiagnosticsCenterWindow(store)
    try:
        # Ensure a device is selected for disk-context sections.
        assert win._disk_list.count() >= 1
        win._disk_list.setCurrentRow(0)
        QApplication.processEvents()

        for idx, _label in _get_sections():
            win.navigate_to_section(idx)
            QApplication.processEvents()

            view = win._views.get(idx)
            assert view is not None, f"section {idx}: view is None"
            assert not isinstance(view, _ErrorView), f"section {idx}: error view rendered"
            assert not isinstance(view, _PlaceholderView), f"section {idx}: placeholder was not materialized"

            # Minimal visual presence check: at least one child QWidget exists.
            children = [w for w in view.findChildren(QWidget) if w is not view]
            assert len(children) > 0, f"section {idx}: no visual child widgets"

            # Stacked widget must point to the requested section.
            assert win._stack.currentIndex() == idx

            # For disk-context sections selected device should remain set.
            if idx in _DISK_CONTEXT_SECTIONS:
                assert win._current_device == "/dev/sda"

            # Sidebar selection should stay in sync.
            assert win._nav_list.currentRow() == idx

            # Disk list selected row should still point to /dev/sda.
            item = win._disk_list.item(win._disk_list.currentRow())
            assert item.data(Qt.ItemDataRole.UserRole) == "/dev/sda"
    finally:
        win.close()
        win.deleteLater()



@pytest.fixture
def _excepthook_trap(monkeypatch):
    """Fail the test if any section triggers an uncaught exception."""
    errors: list = []
    monkeypatch.setattr(sys, "excepthook",
                        lambda t, v, tb: errors.append((t, v)))
    return errors


def _store_with_devices():
    from core.device_state_store import DeviceStateStore
    store = DeviceStateStore()
    for path, health, temp in (
        ("/dev/sda", "Good", 33.0),
        ("/dev/sdb", "Caution", 45.0),
        ("/dev/nvme0n1", "Failed", 52.0),
    ):
        snap = _make_snapshot(path)
        snap.health_status = health
        snap.temperature_c = temp
        store._devices[path] = snap
    return store


def test_all_sections_no_uncaught_exceptions(_excepthook_trap):
    """Navigate every section; any uncaught exception fails the test."""
    from ui.main_window import DiskDiagnosticsCenterWindow, _get_sections

    store = _store_with_devices()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        win._disk_list.setCurrentRow(0)
        QApplication.processEvents()
        for idx, _label in _get_sections():
            win.navigate_to_section(idx)
            QApplication.processEvents()
        assert not _excepthook_trap, (
            f"uncaught exceptions during navigation: {_excepthook_trap}"
        )
    finally:
        win.close()
        win.deleteLater()


def test_all_sections_with_multiple_health_states():
    """Every section must render with Good/Caution/Failed devices present."""
    from ui.main_window import DiskDiagnosticsCenterWindow, _get_sections, _ErrorView

    store = _store_with_devices()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        for row in range(win._disk_list.count()):
            win._disk_list.setCurrentRow(row)
            QApplication.processEvents()
            for idx, _label in _get_sections():
                win.navigate_to_section(idx)
                QApplication.processEvents()
                view = win._views.get(idx)
                assert not isinstance(view, _ErrorView), (
                    f"row {row}, section {idx}: error view rendered"
                )
    finally:
        win.close()
        win.deleteLater()
