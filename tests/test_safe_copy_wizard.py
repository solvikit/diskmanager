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


@pytest.fixture(autouse=True)
def _no_real_mounts(monkeypatch):
    """Настоящие диски компьютера тестам не видны."""
    from ui.views import safe_copy_view as scv
    monkeypatch.setattr(scv, "get_mount_points", lambda _d: [])
    monkeypatch.setattr(scv, "_get_device_meta",
                        lambda d: {"model": "", "serial": f"LSBLK-{d[-3:]}"})
    monkeypatch.setattr(scv, "media_mark", lambda _d: "FS-1")
    monkeypatch.setattr(scv, "udisksctl_error",
                        lambda *a: pytest.fail("настоящее отключение диска"))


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


def test_card_source_picks_image_file(monkeypatch, tmp_path):
    """Карта: чужой диск сам не подставляется, файл выбирается кнопкой,
    нехватка места видна сразу."""
    from collections import namedtuple

    from core.device_state_store import DeviceSnapshot
    from ui.views import safe_copy_view as scv

    store = _store_with_two_disks()
    card = DeviceSnapshot(path="/dev/sdc", model="CF", serial="C",
                          device_type="Flash", capacity_bytes=32 * 10**9)
    store.publish_snapshot(card)
    v = scv.SafeCopyView(store)
    v.set_device("/dev/sda")
    assert v._dst_target().startswith("/dev/")
    v.set_device("/dev/sdc")
    assert v._dst_target() == ""
    store.publish_snapshot(card)
    assert v._dst_target() == ""

    usage = namedtuple("usage", "total used free")
    free = [64 * 10**9]
    monkeypatch.setattr(scv.shutil, "disk_usage", lambda _p: usage(0, 0, free[0]))
    target = str(tmp_path / "card.img")
    monkeypatch.setattr(scv.QFileDialog, "getSaveFileName",
                        lambda *a, **k: (target, ""))
    v._choose_image_file()
    assert v._dst_target() == target
    assert v._dst_unavailable_reason(target) == ""
    free[0] = 10**9
    assert "мало места" in v._dst_unavailable_reason(target)
    with open(target, "wb") as fh:      # старый образ места не прибавляет
        fh.write(b"x" * 4096)
    free[0] = 32 * 10**9 - 1
    assert "мало места" in v._dst_unavailable_reason(target)

    # Диск, выбранный человеком, обновление данных не сбрасывает.
    v._rb_disk.setChecked(True)
    assert v._dst_target() == ""
    v._dst_combo.setCurrentIndex(v._dst_combo.findData("/dev/sdb"))
    store.publish_snapshot(card)
    assert v._dst_target() == "/dev/sdb"
    v.deleteLater()


def _settle(v):
    """Дождаться опроса томов."""
    end = time.monotonic() + 5
    while v._probing and time.monotonic() < end:
        _app.processEvents()
        time.sleep(0.005)
    assert not v._probing


def test_card_to_file_offers_volumes_not_disks(monkeypatch, tmp_path):
    """Карта → файл: в списке тома, ничего не стирается, подтверждение короткое."""
    from collections import namedtuple

    from core.device_state_store import DeviceSnapshot
    from ui.views import safe_copy_view as scv

    vol, small = tmp_path / "DATA4", tmp_path / "SMALL"
    vol.mkdir()
    small.mkdir()
    seen = {}

    def _mounts(skip):
        seen["skip"] = [d for d in ("/dev/sdc1", "/dev/sdb1", "/dev/sdd1") if skip(d)]
        return [str(vol), str(small)]

    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(scv, "writable_mounts", _mounts)
    monkeypatch.setattr(scv.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(scv.shutil, "disk_usage", lambda p: usage(
        0, 0, 10**9 if "SMALL" in str(p) else 500 * 10**9))
    store = _store_with_two_disks()
    for dev in ("/dev/sdc", "/dev/sdd"):
        store.publish_snapshot(DeviceSnapshot(
            path=dev, model="CF", serial="C", device_type="Flash",
            capacity_bytes=32 * 10**9))
    v = scv.SafeCopyView(store, app_cfg=None)
    monkeypatch.setattr(v, "_is_manual_mode", lambda: True)
    v.set_device("/dev/sdc")
    _settle(v)
    assert v._rb_file.isChecked() and v._dst_target() == ""
    assert seen["skip"] == ["/dev/sdc1", "/dev/sdd1"]
    targets = [v._dst_combo.itemData(i) for i in range(v._dst_combo.count())]
    assert not [t for t in targets if t.startswith("/dev/")]
    assert "мало места" in v._dst_combo.itemText(2)
    assert not v._dst_combo.model().item(2).isEnabled()

    v._dst_combo.setCurrentIndex(1)
    target = v._dst_target()
    assert target.startswith(str(vol)) and target.endswith(".img")
    assert v._full_confirm.isHidden() and v._danger_label.isHidden()
    assert not v._btn_start.isEnabled()
    v._chk_risk.setChecked(True)
    assert v._btn_start.isEnabled()

    # Другая карта — имя файла составляется заново.
    v.set_device("/dev/sdd")
    assert v._dst_target() == ""
    v.set_device("/dev/sdc")
    _settle(v)
    v._dst_combo.setCurrentIndex(1)

    # Файл уже есть — он будет заменён, нужно полное подтверждение.
    open(target, "wb").close()
    v._chk_risk.setChecked(False)
    v._chk_risk.setChecked(True)
    assert not v._full_confirm.isHidden() and not v._btn_start.isEnabled()
    # Новый выбор из списка получает свободное имя.
    v._rb_disk.setChecked(True)
    assert v._dst_target() == "" and not v._full_confirm.isHidden()
    v._rb_file.setChecked(True)
    _settle(v)
    v._dst_combo.setCurrentIndex(1)
    assert v._dst_target().endswith("_2.img")

    # Вписанный в режиме файла диск короткого подтверждения не получает.
    v._dst_combo.setEditText("/dev/sdb")
    v._chk_risk.setChecked(True)
    assert not v._btn_start.isEnabled() and not v._full_confirm.isHidden()
    v.deleteLater()


def test_link_to_disk_needs_full_confirmation(tmp_path):
    v = _view()
    link = tmp_path / "card.img"
    link.symlink_to("/dev/does-not-exist")
    assert v._needs_full_confirm(str(link))
    assert not v._needs_full_confirm(str(tmp_path / "new.img"))
    v.deleteLater()


def test_silent_volume_does_not_block_window(monkeypatch, tmp_path):
    """Диск не отвечает — окно работает, остальные тома в списке."""
    from collections import namedtuple

    from ui.views import safe_copy_view as scv

    release = threading.Event()
    good, hung = tmp_path / "GOOD", tmp_path / "HUNG"
    good.mkdir()
    hung.mkdir()
    usage = namedtuple("usage", "total used free")

    def _usage(p):
        if "HUNG" in str(p):
            release.wait(5)
        return usage(0, 0, 500 * 10**9)

    monkeypatch.setattr(scv, "writable_mounts", lambda _s: [str(hung), str(good)])
    monkeypatch.setattr(scv.shutil, "disk_usage", _usage)
    v = _view()
    try:
        t0 = time.monotonic()
        v._rb_file.setChecked(True)
        assert time.monotonic() - t0 < 1
        end = time.monotonic() + 3
        while len(v._probing) > 1 and time.monotonic() < end:
            _app.processEvents()
            time.sleep(0.005)
        assert v._probing == {str(hung)}
        texts = [v._dst_combo.itemText(i) for i in range(v._dst_combo.count())]
        assert any("GOOD" in s for s in texts) and not any("HUNG" in s for s in texts)
    finally:
        release.set()
    _settle(v)
    v.deleteLater()


def test_file_appeared_during_password_is_kept(monkeypatch, tmp_path):
    from ui.views import safe_copy_view as scv

    started, shown = [], []
    monkeypatch.setattr(scv._PrecheckWorker, "start", lambda self: None)
    monkeypatch.setattr(scv.RecoveryManager, "start",
                        lambda self, req, **k: started.append(req))
    monkeypatch.setattr(scv, "_crit_q", lambda _p, _t, text: shown.append(text))
    v = _view()
    monkeypatch.setattr(v, "_is_manual_mode", lambda: True)
    monkeypatch.setattr(v, "_write_start_record", lambda req: None)
    target = tmp_path / "card.img"

    def _start():
        v._dst_combo.setEditText(str(target))
        v._chk_risk.setChecked(True)
        v._on_start()

    _start()
    target.write_text("чужое")
    v._on_precheck_done({"ok": True})
    assert not started and shown and target.read_text() == "чужое"

    target.unlink()
    _start()
    v._on_precheck_done({"ok": True})
    assert len(started) == 1 and target.stat().st_size == 0
    v._on_state_changed(scv.RecoveryState.FAILED)     # пароль не ввели
    assert not target.exists()
    v.deleteLater()


def test_helper_accepts_every_offered_mount_root():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parent.parent / "scripts/diskmanager-helper.py"
    spec = importlib.util.spec_from_file_location("dm_helper_dst", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    from ui.widgets.folder_dialog import _ROOTS
    for root in _ROOTS:
        assert helper._validate_destination(f"{root}no-such/DATA/card.img") == (True, "")
    assert not helper._validate_destination("/run/card.img")[0]
    assert not helper._validate_destination("/run/media/../card.img")[0]


def test_mounted_source_is_unmounted_after_consent(monkeypatch, tmp_path):
    from PyQt6.QtWidgets import QMessageBox

    from core.mount_guard import MountEntry
    from ui.views import safe_copy_view as scv

    calls, asked, results = [], [], []
    mounts = [MountEntry("/dev/sda1", "/media/u/CARD")]
    answer = [QMessageBox.StandardButton.No]
    errors = {"/dev/sda1": ""}
    monkeypatch.setattr(scv, "get_mount_points", lambda _d: mounts)
    monkeypatch.setattr(scv, "_confirm_q",
                        lambda _p, _t, text: asked.append(text) or answer[0])
    monkeypatch.setattr(scv, "udisksctl_error",
                        lambda act, part: calls.append((act, part)) or errors[part])
    monkeypatch.setattr(scv, "recovery_precheck_via_helper",
                        lambda *a, **k: calls.append("precheck") or {"ok": True})
    monkeypatch.setattr(scv._PrecheckWorker, "start", lambda self: self.run())
    monkeypatch.setattr(scv.SafeCopyView, "_on_precheck_done",
                        lambda self, res: results.append(res))
    v = _view()
    monkeypatch.setattr(v, "_is_manual_mode", lambda: True)
    monkeypatch.setattr(v, "_confirmation_valid", lambda: True)
    v._dst_combo.setEditText(str(tmp_path / "card.img"))

    v._on_start()
    assert "/media/u/CARD" in asked[0] and not calls and v._pending_req is None

    answer[0] = QMessageBox.StandardButton.Yes
    v._on_start()
    assert calls == [("unmount", "/dev/sda1"), "precheck"] and results[-1]["ok"]

    calls.clear()
    errors["/dev/sda1"] = "target is busy"
    v._on_start()
    assert "precheck" not in calls and "target is busy" in results[-1]["blockers"][0]

    # Системный диск не отключаем и не предлагаем.
    calls.clear()
    mounts[:] = [MountEntry("/dev/sda1", "/")]
    n = len(asked)
    v._on_start()
    assert calls == ["precheck"] and len(asked) == n
    v.deleteLater()


def test_changes_during_unmount_question_do_not_inherit_consent(monkeypatch, tmp_path):
    """Пока открыт вопрос, подменили диск назначения или создали файл."""
    from PyQt6.QtWidgets import QMessageBox

    from core.mount_guard import MountEntry
    from ui.views import safe_copy_view as scv

    monkeypatch.setattr(scv, "get_mount_points",
                        lambda _d: [MountEntry("/dev/sda1", "/media/u/CARD")])
    monkeypatch.setattr(scv._PrecheckWorker, "start", lambda self: None)
    v = _view()
    monkeypatch.setattr(v, "_is_manual_mode", lambda: True)
    monkeypatch.setattr(v, "_confirmation_valid", lambda: True)
    serials = {"/dev/sda": "SNA", "/dev/sdb": "SNB"}
    monkeypatch.setattr(scv, "_get_device_meta", lambda d: {"serial": serials[d]})

    def swap(*_a):
        serials["/dev/sdb"] = "OTHER"
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(scv, "_confirm_q", swap)
    monkeypatch.setattr(v, "_dst_target", lambda: "/dev/sdb")
    v._on_start()
    assert v._pending_req.expected_dst_serial == "SNB"

    image = tmp_path / "card.img"

    def appear(*_a):
        image.write_bytes(b"foreign")
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(scv, "_confirm_q", appear)
    monkeypatch.setattr(v, "_dst_target", lambda: str(image))
    v._pending_req = None
    v._on_start()
    assert v._pending_req is not None and v._new_image_confirmed
    v._pending_req = None
    v.deleteLater()


def test_smart_serial_differs_from_lsblk_and_swap_is_still_caught(monkeypatch, tmp_path):
    """Картридер: SMART говорит AU8461, lsblk — 058F00000001. Диск тот же."""
    from core.device_state_store import DeviceSnapshot
    from ui.views import safe_copy_view as scv

    live = {"/dev/sda": "740-100"}
    alerts, started = [], []
    monkeypatch.setattr(scv, "media_state", lambda d: live[d])
    monkeypatch.setattr(scv, "connection_id", lambda d: f"boot:{live[d]}")
    monkeypatch.setattr(scv, "_crit_q", lambda _p, title, text: alerts.append(text))
    monkeypatch.setattr(scv, "_get_device_meta", lambda _d: {"serial": "058F00000001"})
    monkeypatch.setattr(scv._PrecheckWorker, "start", lambda self: started.append(1))

    class _Stop(Exception):
        pass

    def manager(**_kw):
        raise _Stop

    monkeypatch.setattr(scv, "RecoveryManager", manager)
    v = _view()
    v._store.publish_snapshot(DeviceSnapshot(
        path="/dev/sda", model="Compact Flash", serial="AU8461", media_state="740-100"))
    monkeypatch.setattr(v, "_is_manual_mode", lambda: True)
    monkeypatch.setattr(v, "_confirmation_valid", lambda: True)
    monkeypatch.setattr(v, "_dst_target", lambda: str(tmp_path / "card.img"))
    answer = {"ok": True, "source_serial": "058F00000001", "destination_serial": ""}

    v._on_start()
    assert started == [1] and not alerts
    assert v._pending_req.expected_src_state == "740-100"
    assert v._session_media == {
        "source_smart_serial": "AU8461", "destination_smart_serial": "",
        "source_mark": "FS-1", "source_connection": "boot:740-100",
        "destination_connection": ""}
    with pytest.raises(_Stop):          # дошло до запуска копирования
        v._on_precheck_done(answer)
    assert not alerts

    # Карту сменили, пока вводили пароль.
    (tmp_path / "card.img").unlink(missing_ok=True)
    v._on_start()
    live["/dev/sda"] = "741-100"
    v._on_precheck_done(answer)
    assert len(alerts) == 1 and "/dev/sda" in alerts[0]

    # Карту сменили до «Старта», а экран показывает прежнюю.
    started.clear()
    v._on_start()
    assert len(alerts) == 2 and not started
    v.deleteLater()


def test_progress_box_shows_percent_and_total():
    """До первых данных — «0%», а не «0‰»; потом проценты и сколько из скольких."""
    from core.recovery_manager import RecoveryProgress, RecoveryState
    v = _view()
    assert v._progress_bar.text() == "0%"
    v._on_progress_updated(RecoveryProgress(
        state=RecoveryState.FAST_COPY, percent=8.27, rescued_bytes=2_669_000_000,
        bad_sector_bytes=0, bad_areas=0, read_errors=0,
        current_rate_bps=43_974_000, average_rate_bps=42_375_000,
        remaining_seconds=660, active_phase="FAST_COPY",
        total_bytes=32_279_000_000))
    assert v._progress_bar.text() == "8.3%"
    assert "2.67 GB / 32.28 GB" in v._lbl_rescued.text()
    assert "44.0 MB/s" in v._lbl_rate.text()
    assert "00:11:00" in v._lbl_eta.text()
    v._reset_progress()
    assert v._progress_bar.text() == "0%"
    assert v._lbl_rescued.text().endswith("—")
