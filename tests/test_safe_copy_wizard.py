"""Safe Copy wizard structure and same-device blocking (U8)."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time

from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication(sys.argv)


def _store_with_two_disks():
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    store = DeviceStateStore()
    for path, model, serial in (("/dev/sda", "Disk A", "SNA"), ("/dev/sdb", "Disk B", "SNB")):
        store.publish_snapshot(DeviceSnapshot(path=path, model=model, serial=serial))
    return store


def _view():
    from ui.views.safe_copy_view import SafeCopyView
    return SafeCopyView(_store_with_two_disks())


def test_wizard_three_step_boxes():
    v = _view()
    titles = [g.title() for g in v.findChildren(type(v._dst_combo.parent()))]
    groups = [w.title() for w in v.findChildren(__import__("PyQt6.QtWidgets", fromlist=["QGroupBox"]).QGroupBox)]
    assert any("Шаг 1" in t for t in groups)
    assert any("Шаг 2" in t for t in groups)
    assert any("Шаг 3" in t for t in groups)
    v.deleteLater()


def test_dest_excludes_selected_source():
    v = _view()
    # select sda as source
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    QApplication.processEvents()
    dst_items = {v._dst_combo.itemData(i) for i in range(v._dst_combo.count())}
    assert "/dev/sda" not in dst_items
    assert "/dev/sdb" in dst_items
    v.deleteLater()


def test_switching_source_updates_dest_list():
    v = _view()
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sdb":
            v._src_combo.setCurrentIndex(i)
    QApplication.processEvents()
    dst_items = {v._dst_combo.itemData(i) for i in range(v._dst_combo.count())}
    assert "/dev/sdb" not in dst_items
    assert "/dev/sda" in dst_items
    v.deleteLater()


def test_same_device_typed_text_blocked():
    """User types the source path into editable dest combo → start stays blocked."""
    v = _view()
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    v._dst_combo.setEditText("/dev/sda")
    QApplication.processEvents()
    assert "⛔" in v._dst_info.text()
    assert not v._btn_start.isEnabled()
    v.deleteLater()


def test_destroy_label_shows_target_details():
    v = _view()
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    for i in range(v._dst_combo.count()):
        if v._dst_combo.itemData(i) == "/dev/sdb":
            v._dst_combo.setCurrentIndex(i)
    QApplication.processEvents()
    lbl = v._dst_destroy_label
    assert lbl.isVisibleTo(v) or lbl.text()
    assert "Disk B" in lbl.text()
    assert "уничтожен" in lbl.text()
    v.deleteLater()


def test_destroy_label_file_target():
    v = _view()
    v._dst_combo.setEditText("/tmp/image.dd")
    QApplication.processEvents()
    assert "не изменятся" in v._dst_destroy_label.text()
    v.deleteLater()


def test_typed_image_path_survives_snapshot_refresh():
    """P1: publish_snapshot must not swap a typed file path for a disk."""
    from core.device_state_store import DeviceSnapshot

    store = _store_with_two_disks()
    from ui.views.safe_copy_view import SafeCopyView
    v = SafeCopyView(store)
    v._dst_combo.setEditText("/tmp/image.dd")
    QApplication.processEvents()
    assert v._dst_target() == "/tmp/image.dd"
    store.publish_snapshot(DeviceSnapshot(path="/dev/sda", model="A", serial="SNA",
                                        temperature_c=40.0))
    QApplication.processEvents()
    assert v._dst_target() == "/tmp/image.dd"
    v.deleteLater()


def test_selected_disk_survives_snapshot_refresh():
    """P2: a chosen disk stays selected after device list refresh."""
    store = _store_with_two_disks()
    from ui.views.safe_copy_view import SafeCopyView
    from core.device_state_store import DeviceSnapshot

    v = SafeCopyView(store)
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    for i in range(v._dst_combo.count()):
        if v._dst_combo.itemData(i) == "/dev/sdb":
            v._dst_combo.setCurrentIndex(i)
    QApplication.processEvents()
    store.publish_snapshot(DeviceSnapshot(path="/dev/sda", model="A", serial="SNA",
                                          temperature_c=41.0))
    QApplication.processEvents()
    assert v._dst_target() == "/dev/sdb"
    v.deleteLater()


def test_destination_change_resets_confirmations():
    """Confirmations filled for one target must not carry over to another."""
    v = _view()
    v._chk_risk.setChecked(True)
    v._recover_input.setText("RECOVER")
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    QApplication.processEvents()
    assert v._chk_risk.isChecked()  # src change ≠ dst change
    v._dst_combo.setEditText("/tmp/other.dd")
    QApplication.processEvents()
    assert not v._chk_risk.isChecked()
    assert v._recover_input.text() == ""
    v.deleteLater()


def test_mount_check_is_debounced():
    """P2: is_device_mounted must not run synchronously on each keystroke."""
    from unittest.mock import patch
    v = _view()
    with patch("core.mount_guard.is_device_mounted") as m:
        for i in range(v._dst_combo.count()):
            if v._dst_combo.itemData(i) == "/dev/sdb":
                v._dst_combo.setCurrentIndex(i)
        QApplication.processEvents()
        assert m.call_count == 0          # not called synchronously
        v._mount_timer.timeout.emit()     # simulate debounce firing
        deadline = time.monotonic() + 5
        while m.call_count == 0 and time.monotonic() < deadline:
            QApplication.processEvents()
            time.sleep(0.02)
        assert m.call_count == 1
        assert threading.current_thread() is not None
    v.deleteLater()


def test_mount_check_error_shows_neutral_text():
    """Error in is_device_mounted → 'не удалось проверить', not 'not mounted'."""
    from unittest.mock import patch
    v = _view()
    v.show()  # isVisible() gates the periodic re-check
    try:
        for i in range(v._dst_combo.count()):
            if v._dst_combo.itemData(i) == "/dev/sdb":
                v._dst_combo.setCurrentIndex(i)
        QApplication.processEvents()
        # simulate a failed check result
        v._mount_seq += 1
        v._on_mount_result(v._mount_seq, "/dev/sdb", None)
        QApplication.processEvents()
        assert "Не удалось проверить" in v._dst_destroy_label.text()
    finally:
        v.close()
        v.deleteLater()


def test_mount_revalidation_stops_when_hidden():
    v = _view()
    v.show()
    try:
        v._pending_mount_dst = "/dev/sdb"
        v._mount_timer.start(100)
        v.hide()
        assert not v._mount_timer.isActive()
        assert v._pending_mount_dst is None
    finally:
        v.close()
        v.deleteLater()


def test_mount_revalidation_resumes_in_terminal_states():
    """showEvent resumes _refresh_destroy_label in terminal states only."""
    from unittest.mock import patch
    from core.recovery_manager import RecoveryState

    for state, expected in (
        (RecoveryState.IDLE, True),
        (RecoveryState.COMPLETED, True),
        (RecoveryState.FAILED, True),
        (RecoveryState.FAST_COPY, False),
        (RecoveryState.PAUSED, False),
        (RecoveryState.PRECHECK, False),
    ):
        v = _view()
        v._current_state = state
        try:
            with patch.object(v, "_refresh_destroy_label") as m:
                from PyQt6.QtGui import QShowEvent
                v.showEvent(QShowEvent())
                assert m.called == expected, state
        finally:
            v.close()
            v.deleteLater()


def test_state_change_to_terminal_revalidates():
    from unittest.mock import patch
    from core.recovery_manager import RecoveryState

    v = _view()
    try:
        for state, expected in (
            (RecoveryState.FAILED, True),
            (RecoveryState.COMPLETED, True),
            (RecoveryState.FAST_COPY, False),
        ):
            with patch.object(v, "_refresh_destroy_label") as m:
                v._on_state_changed(state)
                assert m.called == expected, state
    finally:
        v.close()
        v.deleteLater()


def test_recovery_active_flag_paused_holds():
    """PAUSED держит занятость: «Продолжить» может в любой момент
    перезапустить процесс по этому диску."""
    from core.recovery_manager import RecoveryState

    v = _view()
    emitted: list[bool] = []
    v.recovery_active_changed.connect(lambda a: emitted.append(a))
    try:
        v._on_state_changed(RecoveryState.FAST_COPY)
        v._on_state_changed(RecoveryState.PAUSED)
        assert emitted == [True]              # пауза — всё ещё занято
        v._on_state_changed(RecoveryState.FAST_COPY)   # возобновление
        assert emitted == [True]              # резюме — флаг не дёргался
    finally:
        v.close()
        v.deleteLater()


def test_recovery_active_flag_failed_releases_flag():
    """FAILED освобождает флаг: пути FAILED→IDLE в UI нет, иначе мастер
    сброса заблокирован навсегда. Живой ли процесс — решает helper
    recovery-process-check (мёртв без exit_code → unconfirmed → блок)."""
    from core.recovery_manager import RecoveryState

    v = _view()
    emitted: list[bool] = []
    v.recovery_active_changed.connect(lambda a: emitted.append(a))
    try:
        v._on_state_changed(RecoveryState.FAST_COPY)
        v._on_state_changed(RecoveryState.FAILED)
        assert emitted == [True, False]       # FAILED — флаг снят
        v._on_state_changed(RecoveryState.IDLE)
        assert emitted == [True, False]       # повторного эмита нет
    finally:
        v.close()
        v.deleteLater()


def test_recovery_active_flag_completes_on_completed():
    """COMPLETED — завершено подтверждённо → свободно."""
    from core.recovery_manager import RecoveryState

    v = _view()
    emitted: list[bool] = []
    v.recovery_active_changed.connect(lambda a: emitted.append(a))
    try:
        for state in (
            RecoveryState.FAST_COPY,
            RecoveryState.PAUSED,
            RecoveryState.FAST_COPY,
            RecoveryState.COMPLETED,
            RecoveryState.IDLE,
        ):
            v._on_state_changed(state)
    finally:
        v.close()
        v.deleteLater()
    assert emitted == [True, False]


def test_recovery_active_flag_failed_restart_reengages():
    """FAILED→PRECHECK (повторный старт) снова включает флаг."""
    from core.recovery_manager import RecoveryState

    v = _view()
    emitted: list[bool] = []
    v.recovery_active_changed.connect(lambda a: emitted.append(a))
    try:
        v._on_state_changed(RecoveryState.FAST_COPY)
        v._on_state_changed(RecoveryState.FAILED)
        assert emitted == [True, False]
        v._on_state_changed(RecoveryState.PRECHECK)
        assert emitted == [True, False, True]
    finally:
        v.close()
        v.deleteLater()


def test_recovery_active_flag_precheck_failed_releases():
    """PRECHECK→FAILED — флаг снимается (быстрая ошибка до старта копии)."""
    from core.recovery_manager import RecoveryState

    v = _view()
    emitted: list[bool] = []
    v.recovery_active_changed.connect(lambda a: emitted.append(a))
    try:
        v._on_state_changed(RecoveryState.PRECHECK)
        assert emitted == [True]
        v._on_state_changed(RecoveryState.FAILED)
        assert emitted == [True, False]
    finally:
        v.close()
        v.deleteLater()


def test_recovery_active_flag_paused_failed_releases():
    """PAUSED→FAILED — флаг снимается; живой ли процесс — решает helper."""
    from core.recovery_manager import RecoveryState

    v = _view()
    emitted: list[bool] = []
    v.recovery_active_changed.connect(lambda a: emitted.append(a))
    try:
        v._on_state_changed(RecoveryState.FAST_COPY)
        v._on_state_changed(RecoveryState.PAUSED)
        assert emitted == [True]
        v._on_state_changed(RecoveryState.FAILED)
        assert emitted == [True, False]
    finally:
        v.close()
        v.deleteLater()


def test_failed_flag_released_but_live_process_blocks(monkeypatch):
    """Сквозная связка: FAILED снял локальный флаг, но живой процесс
    recovery всё равно блокирует мастер сброса — через helper check."""
    from core.recovery_manager import RecoveryState
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    v = _view()
    flag = {"active": False}
    v.recovery_active_changed.connect(lambda a: flag.__setitem__("active", a))
    try:
        v._on_state_changed(RecoveryState.FAST_COPY)
        v._on_state_changed(RecoveryState.FAILED)
        assert flag["active"] is False        # флаг снят — но это ещё не «свободно»
    finally:
        v.close()
        v.deleteLater()

    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: {"ok": True, "running": True, "pid": 1})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda *a, **k: {"ok": True, "running": False})
    p = rw._default_providers(
        "/dev/sdb", recovery_active=lambda: flag["active"])
    assert p["disk_busy"]() is True           # живой процесс → блок

    # а «умер без exit_code» → неизвестно → тоже блок
    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: {"ok": True, "running": False, "confirmed": False})
    p2 = rw._default_providers(
        "/dev/sdb", recovery_active=lambda: flag["active"])
    assert p2["disk_busy"]() is None


def test_retries_spin_overrides_profile(monkeypatch):
    """Спинбокс «Повторных попыток» пробрасывается в RecoveryRequest.max_retries;
    -1 («авто») оставляет выбор профилю."""
    from types import SimpleNamespace
    from unittest.mock import MagicMock
    from ui.views.safe_copy_view import SafeCopyView

    cfg = SimpleNamespace(manual_mode_only=False, triple_confirmation=True,
                          log_path="")
    v = SafeCopyView(_store_with_two_disks(), app_cfg=cfg)
    for i in range(v._src_combo.count()):
        if v._src_combo.itemData(i) == "/dev/sda":
            v._src_combo.setCurrentIndex(i)
    v._dst_combo.setEditText("/tmp/out.dd")
    v._chk_risk.setChecked(True)
    v._recover_input.setText("RECOVER")
    v._serial_input.setText("SNA")

    fake_worker = MagicMock()
    monkeypatch.setattr(
        "ui.views.safe_copy_view._PrecheckWorker",
        lambda *a, **k: fake_worker)

    v._retries_spin.setValue(7)
    v._on_start()
    assert v._pending_req is not None
    assert v._pending_req.max_retries == 7

    v._pending_req = None
    v._btn_start.setEnabled(True)
    v._retries_spin.setValue(-1)
    v._on_start()
    assert v._pending_req.max_retries == -1
    v.deleteLater()


def test_opensuperclone_is_not_offered():
    """OpenSuperClone не понимает ключи ddrescue и сразу падал — выбора быть не должно."""
    from PyQt6.QtWidgets import QComboBox

    v = _view()
    items = [c.itemText(i) for c in v.findChildren(QComboBox) for i in range(c.count())]
    assert not [t for t in items if "superclone" in t.lower()]
    assert v._retries_spin.isEnabled()
    v.deleteLater()
