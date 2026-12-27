"""Integration tests for diagnostics startup behavior in main window.

Scenario:
  - Window starts with empty DeviceStateStore.
  - First device snapshot arrives later.
  - Sidebar auto-selects first disk.
  - Diagnostics view is populated without manual disk click.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    """Make block-device presence deterministic for tests in this module."""
    from ui import main_window as mw

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _make_snapshot(path: str = "/dev/sda"):
    from core.device_state_store import DeviceSnapshot, SmartAttributeSnapshot

    return DeviceSnapshot(
        path=path,
        model="TEST_DISK_MODEL",
        serial="SN123",
        firmware="FW1",
        capacity_bytes=500_000_000_000,
        device_type="HDD",
        transport="SATA",
        health_status="Good",
        temperature_c=35.0,
        power_on_hours=1234,
        smart_enabled=True,
        smart_attributes=[
            SmartAttributeSnapshot(
                attr_id=5,
                name="Reallocated_Sector_Ct",
                value=100,
                worst=100,
                threshold=36,
                raw=0,
                failed=False,
            )
        ],
    )


def test_auto_selects_first_disk_when_added_after_window_init():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        assert win._disk_list.count() == 0
        assert win._disk_list.currentRow() == -1

        snap = _make_snapshot("/dev/sda")
        store._devices[snap.path] = snap
        win._on_device_added(snap.path)
        QApplication.processEvents()

        assert win._disk_list.count() == 1
        assert win._disk_list.currentRow() == 0
        assert win._current_device == "/dev/sda"
    finally:
        win.close()
        win.deleteLater()


def test_diagnostics_view_populated_without_manual_click():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_SUMMARY

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        assert win._nav_list.currentRow() == SEC_SUMMARY

        snap = _make_snapshot("/dev/sda")
        store._devices[snap.path] = snap
        win._on_device_added(snap.path)
        QApplication.processEvents()
        # Сводка — раздел про все диски: заголовок уровня раздела,
        # селектор диска скрыт (данные по каждому диску — в карточках).
        assert win._header_model.text() == "Сводка"
        assert win._disk_selector.isHidden()
    finally:
        win.close()
        win.deleteLater()


def test_summary_header_shows_section_label_not_disk_health():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_SUMMARY

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        good = _make_snapshot("/dev/sda")
        bad = _make_snapshot("/dev/sdb")
        bad.health_status = "Bad"
        store._devices[good.path] = good
        store._devices[bad.path] = bad
        win._on_device_added(good.path)
        win._on_device_added(bad.path)
        QApplication.processEvents()

        assert win._nav_list.currentRow() == SEC_SUMMARY
        assert win._header_model.text() == "Сводка"
        assert "2" in win._header_detail.text()
        # Бейдж справа не показывается — статусы дисков в карточках.
        assert win._header_health.text().strip() == ""
    finally:
        win.close()
        win.deleteLater()


def test_disk_details_in_summary_slot_shows_selector_and_device_header():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        snap = _make_snapshot("/dev/sda")
        store._devices[snap.path] = snap
        win._on_device_added(snap.path)
        QApplication.processEvents()

        win._show_disk_details("/dev/sda")
        QApplication.processEvents()
        assert not win._disk_selector.isHidden()
        # Диск-контекст: шапка скрыта, данные — в строке селектора.
        assert win._device_header.isHidden()
        assert "SN123" in win._disk_selector._kind.text()

        win._hide_disk_details()
        QApplication.processEvents()
        assert win._disk_selector.isHidden()
        assert not win._device_header.isHidden()
        assert win._header_model.text() == "Сводка"
    finally:
        win.close()
        win.deleteLater()


def test_help_section_header_is_not_tied_to_selected_disk():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_HELP

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        snap = _make_snapshot("/dev/sda")
        store._devices[snap.path] = snap
        win._on_device_added(snap.path)
        QApplication.processEvents()

        win.navigate_to_section(SEC_HELP)
        QApplication.processEvents()

        assert win._header_model.text() == "Справка DiskManager"
        assert "TEST_DISK_MODEL" not in win._header_model.text()
        assert "SN123" not in win._header_detail.text()
    finally:
        win.close()
        win.deleteLater()


def test_skips_non_present_device_on_add(monkeypatch):
    from core.device_state_store import DeviceStateStore
    from ui import main_window as mw
    from ui.main_window import DiskDiagnosticsCenterWindow

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: False)

    store = DeviceStateStore()
    snap = _make_snapshot("/dev/sdz")
    store._devices[snap.path] = snap
    win = DiskDiagnosticsCenterWindow(store)
    try:
        win._on_device_added("/dev/sdz")
        QApplication.processEvents()
        assert win._disk_list.count() == 0
    finally:
        win.close()
        win.deleteLater()


def test_cleanup_removes_all_disconnected_devices(monkeypatch):
    from core.device_state_store import DeviceStateStore
    from PyQt6.QtCore import Qt
    from ui import main_window as mw
    from ui.main_window import DiskDiagnosticsCenterWindow

    disconnected = {"/dev/sdb", "/dev/sdc"}
    monkeypatch.setattr(
        mw,
        "_is_present_block_device",
        lambda p: p not in disconnected,
    )

    store = DeviceStateStore()
    for path in ("/dev/sda", "/dev/sdb", "/dev/sdc"):
        store._devices[path] = _make_snapshot(path)

    win = DiskDiagnosticsCenterWindow(store)
    try:
        QApplication.processEvents()
        assert win._disk_list.count() == 1
        assert win._disk_list.item(0).data(Qt.ItemDataRole.UserRole) == "/dev/sda"
    finally:
        win.close()
        win.deleteLater()


def test_controller_synthetic_entry_is_kept_visible(monkeypatch):
    from core.device_state_store import DeviceStateStore
    from PyQt6.QtCore import Qt
    from ui import main_window as mw
    from ui.main_window import DiskDiagnosticsCenterWindow

    # Simulate that any /dev path is not present; controller:* must still be shown.
    monkeypatch.setattr(
        mw,
        "_is_present_block_device",
        lambda p: p.startswith("controller:"),
    )

    store = DeviceStateStore()
    snap = _make_snapshot("controller:ata8")
    snap.health_status = "ControllerFault"
    store._devices[snap.path] = snap

    win = DiskDiagnosticsCenterWindow(store)
    try:
        QApplication.processEvents()
        assert win._disk_list.count() == 1
        assert win._disk_list.item(0).data(Qt.ItemDataRole.UserRole) == "controller:ata8"
    finally:
        win.close()
        win.deleteLater()


def test_maintenance_section_enabled_for_all_disk_types():
    """W2.4: «Обслуживание» не отключается — содержимое меняется по типу диска."""
    from PyQt6.QtCore import Qt
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_MAINTENANCE

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        item = win._nav_list.item(SEC_MAINTENANCE)
        # Метод _update_maintenance_availability удалён: раздел доступен всегда.
        assert item.flags() & Qt.ItemFlag.ItemIsEnabled
        for dtype in ("HDD", "SSD", "NVMe", "Unknown"):
            snap = _make_snapshot("/dev/sda")
            snap.device_type = dtype
            store._devices[snap.path] = snap
            assert item.flags() & Qt.ItemFlag.ItemIsEnabled
    finally:
        win.close()
        win.deleteLater()
