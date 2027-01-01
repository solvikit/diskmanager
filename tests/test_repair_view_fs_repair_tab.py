"""Integration tests for FS Repair tab in RepairView (TODO 10.11)."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QScrollArea

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


def test_repair_view_contains_fs_repair_tab():
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    store = DeviceStateStore()
    view = RepairView(store)
    try:
        labels = [view._tabs.tabText(i) for i in range(view._tabs.count())]
        assert "Восстановление" in labels
    finally:
        view.close()
        view.deleteLater()


def test_set_device_propagates_to_fs_repair_view():
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from ui.views.repair_view import RepairView

    store = DeviceStateStore()
    snap = DeviceSnapshot(path="/dev/sda", model="Disk", serial="SN1", device_type="HDD")
    store.publish_snapshot(snap)

    view = RepairView(store)
    try:
        view.set_device("/dev/sda")
        assert view._fs_repair_view._target_edit.text() == "/dev/sda"
    finally:
        view.close()
        view.deleteLater()


def test_fs_repair_view_has_scroll_area_for_compact_mode():
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        scrolls = view.findChildren(QScrollArea)
        assert len(scrolls) >= 1
        assert scrolls[0].widgetResizable() is True
        view.resize(720, 320)
        QApplication.processEvents()
        assert view._log.minimumHeight() <= 120
    finally:
        view.close()
        view.deleteLater()


def test_fs_repair_action_buttons_have_uniform_height():
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        buttons = [
            view._btn_detect,
            view._btn_check,
            view._btn_repair,
            view._btn_testdisk,
            view._btn_photorec,
        ]
        heights = {btn.minimumHeight() for btn in buttons}
        max_heights = {btn.maximumHeight() for btn in buttons}
        assert heights == {36}
        assert max_heights == {36}
    finally:
        view.close()
        view.deleteLater()


def test_structure_buttons_are_full_row_widgets():
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        # These buttons must start from the left edge of the form row
        # (spanning full row, not only the field column).
        assert view._btn_testdisk.x() <= 2
        assert view._btn_photorec.x() <= 2
    finally:
        view.close()
        view.deleteLater()


def test_detect_button_autoselects_partition_from_whole_disk_result():
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        calls = []

        def _fake_detect(target):
            calls.append(target)
            if target == "/dev/nvme0n1":
                return {
                    "ok": True,
                    "fs_type": "",
                    "partitions": [
                        {"device": "/dev/nvme0n1p2", "fs_type": "ext4", "mounted": True}
                    ],
                }
            return {"ok": True, "fs_type": "ext4", "mounted": True}

        view._manager.detect_fs = _fake_detect  # type: ignore[method-assign]
        view._target_edit.setText("/dev/nvme0n1")
        view._btn_detect.click()
        QApplication.processEvents()
        if view._worker is not None:
            view._worker.wait(5000)
            QApplication.processEvents()

        assert calls == ["/dev/nvme0n1", "/dev/nvme0n1p2"]
        assert view._target_edit.text() == "/dev/nvme0n1p2"
        assert view._fs_label.text() == "ext4"
    finally:
        view.close()
        view.deleteLater()


def test_action_buttons_invoke_handlers_on_click():
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        counters = {
            "detect": 0,
            "check": 0,
            "repair": 0,
            "testdisk": 0,
            "photorec": 0,
        }

        view._run_detect = lambda: counters.__setitem__("detect", counters["detect"] + 1)  # type: ignore[method-assign]
        view._run_safe_check = lambda: counters.__setitem__("check", counters["check"] + 1)  # type: ignore[method-assign]
        view._run_repair = lambda: counters.__setitem__("repair", counters["repair"] + 1)  # type: ignore[method-assign]
        view._run_testdisk = lambda: counters.__setitem__("testdisk", counters["testdisk"] + 1)  # type: ignore[method-assign]
        view._run_photorec = lambda: counters.__setitem__("photorec", counters["photorec"] + 1)  # type: ignore[method-assign]

        # reconnect signals to patched handlers
        view._btn_detect.clicked.disconnect()
        view._btn_check.clicked.disconnect()
        view._btn_repair.clicked.disconnect()
        view._btn_testdisk.clicked.disconnect()
        view._btn_photorec.clicked.disconnect()
        view._btn_detect.clicked.connect(view._run_detect)
        view._btn_check.clicked.connect(view._run_safe_check)
        view._btn_repair.clicked.connect(view._run_repair)
        view._btn_testdisk.clicked.connect(view._run_testdisk)
        view._btn_photorec.clicked.connect(view._run_photorec)

        view._btn_detect.click()
        view._btn_check.click()
        view._btn_repair.click()
        view._btn_testdisk.click()
        view._btn_photorec.click()

        assert counters == {
            "detect": 1,
            "check": 1,
            "repair": 1,
            "testdisk": 1,
            "photorec": 1,
        }
    finally:
        view.close()
        view.deleteLater()


def test_controller_reset_reachable_in_simple_mode(tmp_path):
    """controller:* keeps reset controls in Simple mode — it is the
    only in-app fix for a ControllerFault."""
    from unittest.mock import patch
    from core.app_config import AppConfig
    from core.device_state_store import DeviceStateStore
    from core.expert_mode_gate import ExpertModeGate
    from ui.views.repair_view import RepairView

    cfg = AppConfig(path=tmp_path / "config.ini")
    gate = ExpertModeGate(cfg)           # default: expert disabled
    assert not gate.enabled
    view = RepairView(DeviceStateStore(), expert_gate=gate)
    try:
        view.set_device("controller:ata1")
        assert view._hw_reset_box.isVisible() or not view._hw_reset_box.isHidden()
        # _run_hw_reset must not silently return for controller:* —
        # it reaches the mounted-guard dialog.
        with patch.object(view, "_is_manual_mode", return_value=True), \
             patch.object(view, "_controller_block_devices",
                          return_value=["/dev/sda"]), \
             patch("ui.views.repair_view.is_device_mounted", return_value=True), \
             patch("ui.views.repair_view._crit_q") as mb:
            view._run_hw_reset("ata-host-reset")
            mb.assert_called_once()  # mounted-guard dialog reached
        # Port with no disks behind it (typical ControllerFault) →
        # nothing is mounted → proceed to the confirmation dialog.
        with patch.object(view, "_is_manual_mode", return_value=True), \
             patch.object(view, "_controller_block_devices", return_value=[]), \
             patch("ui.views.repair_view._crit_q") as mb:
            view._run_hw_reset("ata-host-reset")
            mb.assert_called_once()
            assert "Hardware Reset" in str(mb.call_args)
        # sysfs resolution failed → state unknown → refuse.
        with patch.object(view, "_is_manual_mode", return_value=True), \
             patch.object(view, "_controller_block_devices", return_value=None), \
             patch("ui.views.repair_view._crit_q") as mb:
            view._run_hw_reset("ata-host-reset")
            mb.assert_called_once()
            assert "Hardware Reset" not in str(mb.call_args)
        # Non-controller resets stay expert-only even on controller:* paths.
        with patch.object(view, "_is_manual_mode", return_value=True), \
             patch("ui.views.repair_view._crit_q") as mb:
            view._run_hw_reset("sg-reset")
            mb.assert_not_called()
    finally:
        view.close()
        view.deleteLater()


def test_disk_reset_blocked_in_simple_mode(tmp_path):
    from unittest.mock import patch
    from core.app_config import AppConfig
    from core.device_state_store import DeviceStateStore
    from core.expert_mode_gate import ExpertModeGate
    from ui.views.repair_view import RepairView

    cfg = AppConfig(path=tmp_path / "config.ini")
    gate = ExpertModeGate(cfg)
    view = RepairView(DeviceStateStore(), expert_gate=gate)
    try:
        view.set_device("/dev/sda")
        assert not view._hw_reset_box.isVisible()
        with patch("ui.views.repair_view._crit_q") as mb:
            view._run_hw_reset("sg-reset")
            mb.assert_not_called()   # early return, silent
    finally:
        view.close()
        view.deleteLater()


def test_controller_block_devices_sysfs(tmp_path):
    """Real sysfs-tree resolution: ata-matching disks found, others skipped."""
    import os
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    # fake /sys/block: sda lives under an .../ata1/... path, sdb under ata2
    sys_block = tmp_path / "sys_block"
    sda_target = tmp_path / "dev" / "ata1" / "host0" / "block" / "sda"
    sdb_target = tmp_path / "dev" / "ata2" / "host1" / "block" / "sdb"
    sda_target.mkdir(parents=True)
    sdb_target.mkdir(parents=True)
    sys_block.mkdir()
    os.symlink(sda_target, sys_block / "sda")
    os.symlink(sdb_target, sys_block / "sdb")

    view = RepairView(DeviceStateStore())
    try:
        view._current_path = "controller:ata1"
        assert view._controller_block_devices(sys_block) == ["/dev/sda"]
        view._current_path = "controller:ata3"
        assert view._controller_block_devices(sys_block) == []
    finally:
        view.close()
        view.deleteLater()


def test_controller_block_devices_edge_cases(tmp_path):
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    view = RepairView(DeviceStateStore())
    try:
        # nonexistent sysfs root → resolution error → None (refuse)
        view._current_path = "controller:ata1"
        assert view._controller_block_devices(tmp_path / "no_such_dir") is None
        # malformed controller path → None
        view._current_path = "controller:"
        assert view._controller_block_devices(tmp_path) is None
        view._current_path = "controller:notata"
        assert view._controller_block_devices(tmp_path) is None
    finally:
        view.close()
        view.deleteLater()


def test_readonly_ops_do_not_require_risk_checkbox():
    """TestDisk /list и PhotoRec — read-only по источнику: они не должны
    требовать чекбокс/фразу FS-REPAIR, который относится к repair."""
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        view._target_edit.setText("/dev/sda1")
        view._photorec_output.setText("/tmp/out")
        view._is_removable_target = lambda _t: False  # type: ignore[method-assign]
        started = []
        view._start_op = lambda job, done: started.append(job)  # type: ignore[method-assign]

        assert not view._risk_checkbox.isChecked()
        view._run_testdisk()
        view._run_photorec()

        assert len(started) == 2
        assert "чекбокс" not in view._status.text()
    finally:
        view.close()
        view.deleteLater()


def test_repair_still_requires_risk_confirmation_and_scrolls_to_checkbox():
    from unittest.mock import patch

    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        view._target_edit.setText("/dev/sda1")
        started = []
        view._start_op = lambda job, done: started.append(job)  # type: ignore[method-assign]

        with patch.object(view._scroll, "ensureWidgetVisible") as mock_scroll:
            view._run_repair()

        assert started == []
        assert "чекбокс" in view._status.text()
        mock_scroll.assert_called_once_with(view._risk_checkbox)
    finally:
        view.close()
        view.deleteLater()


# -------------------------------------------------------------------
# Ревью: панель скана синхронизирована с целью и сериализацией
# -------------------------------------------------------------------

def _fs_view(store):
    from ui.views.fs_repair_view import FSRepairView

    return FSRepairView(store)


def test_scan_target_follows_detect_result(monkeypatch):
    """Detect-резолв раздела программно меняет поле — панель следует."""
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", serial="S", device_type="HDD")
    view = _fs_view(store)
    try:
        view._target_edit.setText("/dev/sda")
        view._apply_detect_result(({"ok": True, "fs_type": "ext4"}, "/dev/sda5"))
        assert view._scan_panel._device == "/dev/sda"
        view._apply_detect_result(({"ok": True, "fs_type": "ext4"}, "/dev/sda1"))
        assert view._scan_panel._device == "/dev/sda"
    finally:
        view.close()
        view.deleteLater()


def test_empty_target_clears_scan_panel(monkeypatch):
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", serial="S", device_type="HDD")
    view = _fs_view(store)
    try:
        view._target_edit.setText("/dev/sda")
        view._sync_scan_target()
        assert view._scan_panel._device == "/dev/sda"
        view._target_edit.setText("")
        view._sync_scan_target()
        assert view._scan_panel._device is None
        assert not view._scan_panel._btn_scan_start.isEnabled()
    finally:
        view.close()
        view.deleteLater()


def test_multi_pv_target_disables_scan(monkeypatch):
    """LVM-том на двух PV → проверка недоступна, кнопка погашена."""
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    store = DeviceStateStore()
    view = _fs_view(store)
    try:
        monkeypatch.setattr(
            "ui.views.fs_repair_view.base_block_devices",
            lambda d: ["/dev/sdb", "/dev/sdc"])
        view._target_edit.setText("/dev/dm-0")
        view._sync_scan_target()
        assert view._scan_panel._device is None
        assert not view._scan_panel._btn_scan_start.isEnabled()
        assert "несколько дисков" in view._scan_panel._scan_reason.text()
    finally:
        view.close()
        view.deleteLater()


def test_start_op_blocked_while_scan_runs():
    from core.device_state_store import DeviceStateStore

    view = _fs_view(DeviceStateStore())
    try:
        view._scan_panel._scan_running = True
        started = []
        view._worker = None
        view._start_op(lambda: {}, lambda r: started.append(r))
        assert started == []
        assert "проверки поверхности" in view._status.text()
    finally:
        view._scan_panel._scan_running = False
        view.close()
        view.deleteLater()


def test_scan_start_disabled_while_fs_op_runs():
    """Реальный путь: _start_op() запускает worker → старт скана гаснет."""
    from core.device_capabilities import Capability
    from core.device_state_store import DeviceStateStore

    view = _fs_view(DeviceStateStore())
    try:
        view._scan_panel.set_device("/dev/sda")
        view._scan_panel.set_capability(Capability(True))
        assert view._scan_panel._btn_scan_start.isEnabled()
        import threading

        release = threading.Event()
        worker_holder = {}
        view._start_op(lambda: release.wait(5) or {"ok": True}, lambda r: None)
        worker_holder["w"] = view._worker
        try:
            assert not view._scan_panel._btn_scan_start.isEnabled()
        finally:
            release.set()
    finally:
        w = worker_holder.get("w")
        if w is not None:
            w.wait(2000)
        view.close()
        view.deleteLater()


def test_fs_op_blocked_during_scan_start_pending():
    """Запрос старта отправлен, ответ ещё не пришёл — fs-опа не стартует."""
    from core.device_state_store import DeviceStateStore

    view = _fs_view(DeviceStateStore())
    try:
        view._scan_panel._scan_starting = True
        assert view._scan_panel.is_running()
        started = []
        view._start_op(lambda: {}, lambda r: started.append(r))
        assert started == []
        assert "проверки поверхности" in view._status.text()
    finally:
        view._scan_panel._scan_starting = False
        view.close()
        view.deleteLater()


def test_capability_update_respects_busy_host():
    """set_capability при занятом хосте не включает кнопку старта."""
    from core.device_capabilities import Capability
    from core.device_state_store import DeviceStateStore

    view = _fs_view(DeviceStateStore())
    try:
        view._scan_panel.set_device("/dev/sda")
        view._worker = _BusyWorker()
        view._scan_panel.set_capability(Capability(True))
        assert not view._scan_panel._btn_scan_start.isEnabled()
    finally:
        view._worker = None
        view.close()
        view.deleteLater()


def test_scan_start_refused_when_host_busy():
    """Клик по старту при занятом хосте — отказ до отправки запроса."""
    import core.privileged_helper as ph
    from unittest.mock import patch
    from core.device_capabilities import Capability
    from core.device_state_store import DeviceStateStore

    from PyQt6.QtWidgets import QMessageBox
    from ui.widgets import surface_scan_panel as panel_mod

    calls = []
    with patch.object(ph, "surface_scan_start_via_helper",
                      lambda *a, **kw: calls.append(1)), \
            patch.object(panel_mod, "_confirm_q",
                         lambda *a, **kw: QMessageBox.StandardButton.Yes):
        view = _fs_view(DeviceStateStore())
        try:
            view._scan_panel.set_device("/dev/sda")
            view._scan_panel.set_capability(Capability(True))
            view._worker = _BusyWorker()
            view._scan_panel._on_scan_start()
            assert calls == []
            assert "Дождитесь" in view._scan_panel._scan_status.text()
        finally:
            view._worker = None
            view.close()
            view.deleteLater()


class _BusyWorker:
    def isRunning(self):
        return True


def test_sync_requests_status_after_device_change(monkeypatch):
    """Подхват идущей проверки после смены диска (как в Диагностике)."""
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", serial="S", device_type="HDD")
    view = _fs_view(store)
    try:
        calls = []
        monkeypatch.setattr(
            view._scan_panel, "_check_scan_status_once",
            lambda: calls.append(1))
        view._target_edit.setText("/dev/sda")
        view._sync_scan_target()
        assert calls == [1]
    finally:
        view.close()
        view.deleteLater()


def test_photorec_suggests_image_for_removable():
    """PhotoRec на съёмном носителе → совет снять образ, команда не уходит."""
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        view._target_edit.setText("/dev/sdc1")
        view._photorec_output.setText("/tmp/out")
        view._is_removable_target = lambda _t: True  # type: ignore[method-assign]
        started = []
        view._start_op = lambda job, done: started.append(job)  # type: ignore[method-assign]
        view._run_photorec()
        assert not started
        assert "образ" in view._status.text()
    finally:
        view.close()
        view.deleteLater()


def test_photorec_requires_output_dir():
    """Папку выбирает человек: без неё команда PhotoRec не уходит."""
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    store = DeviceStateStore()
    view = FSRepairView(store)
    try:
        view._target_edit.setText("/dev/sda1")
        view._photorec_output.setText("")
        view._is_removable_target = lambda _t: False  # type: ignore[method-assign]
        started = []
        view._start_op = lambda job, done: started.append(job)  # type: ignore[method-assign]
        view._run_photorec()
        assert not started
        assert "папку" in view._status.text().lower()
    finally:
        view.close()
        view.deleteLater()
