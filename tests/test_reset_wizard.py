"""Reset wizard tests (W3.3): проверки на шаге 2 по полному набору затрагиваемых
устройств, лестница со стопом на первом успехе и защитными abort'ами,
USB-диски получают совет вместо мастера, op-mode и отмена."""

from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel

_app = QApplication.instance() or QApplication(sys.argv)

_MISSING = object()


def _mk_wizard(*, kind="hdd", via_usb=False, mounts_map=None,
               affected=None, busy=False, manual=True, op_mode_mgr=None,
               responds=None, run_reset=None, extra=None):
    """mounts_map: {"/dev/sdb": [mounts] | None} — None = «проверка не удалась»,
    отсутствующий ключ = «проверено, монтирований нет»."""
    from ui.wizards.reset_wizard import ResetWizard

    mounts_map = dict(mounts_map or {})
    responds_iter = iter(responds if responds is not None else [True])
    calls: list[str] = []

    def _unmount(dev):
        for d, lst in list(mounts_map.items()):
            if lst:
                mounts_map[d] = [m for m in lst if m.get("device") != dev]
        return True

    def _list_mounts(dev):
        lst = mounts_map.get(dev, _MISSING)
        if lst is _MISSING:
            return []
        if lst is None:
            return None
        return list(lst)

    def _run_reset(key):
        calls.append(key)
        if run_reset is not None:
            return run_reset(key)
        return {"ok": True}

    def _responds():
        try:
            return next(responds_iter)
        except StopIteration:
            return True

    providers = {
        "affected_devices": lambda: list(affected) if affected is not None else ["/dev/sdb"],
        "list_mounts": _list_mounts,
        "unmount": _unmount,
        "is_system_disk": lambda m: any(
            mm.get("mountpoint") in {"/", "/boot", "/boot/efi", "/home", "/usr", "/var"}
            for mm in m),
        "disk_busy": lambda: busy,
        "run_reset": _run_reset,
        "disk_responds": _responds,
    }
    if manual is not None:
        providers["manual_ok"] = lambda: manual
    providers.update(extra or {})

    wiz = ResetWizard(
        "/dev/sdb",
        kind=kind,
        via_usb=via_usb,
        model="TestDisk",
        providers=providers,
        op_mode_mgr=op_mode_mgr,
    )
    wiz._test_calls = calls
    wiz._test_mounts = mounts_map
    return wiz


def _all_labels(widget):
    return [w.text() for w in widget.findChildren(QLabel)]


def _close(w):
    w.close()
    w.deleteLater()


def _finish_checks(w):
    """Дождаться фонового probe шага «Проверки» и доставить сигналы."""
    checks = w._steps[1]
    t = getattr(checks, "_probe_thread", None)
    if t is not None:
        t.join(10)
    QApplication.processEvents()


# ---------------------------------------------------------------------------
# Лестница и шаги
# ---------------------------------------------------------------------------

def test_usb_wizard_shows_cable_advice():
    w = _mk_wizard(via_usb=True)
    w.show()
    QApplication.processEvents()
    assert len(w._steps) == 1
    texts = " ".join(_all_labels(w._steps[0]))
    assert "USB" in texts or "кабел" in texts
    _close(w)


def test_sata_wizard_has_five_steps():
    w = _mk_wizard()
    assert len(w._steps) == 5
    assert [s.title for s in w._steps] == [
        "Что случилось", "Проверки", "Подтверждение", "Перезапуск", "Итог",
    ]
    _close(w)


def test_next_blocked_while_partitions_mounted():
    w = _mk_wizard(
        mounts_map={"/dev/sdb": [{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}]})
    w.show()
    QApplication.processEvents()
    w.next_button.click()  # шаг 1 -> 2
    QApplication.processEvents()
    assert w.step_index == 1
    _finish_checks(w)
    assert not w.next_button.isEnabled()
    _close(w)


def test_next_enabled_after_unmount():
    w = _mk_wizard(
        mounts_map={"/dev/sdb": [{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}]})
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    checks.unmount_button.click()
    _finish_checks(w)  # unmount → новый probe
    assert w.next_button.isEnabled()
    _close(w)


def test_mount_check_failure_blocks():
    # Ошибка проверки монтирований ≠ «разделы отключены».
    w = _mk_wizard(mounts_map={"/dev/sdb": None})
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    assert w.step_index == 1
    assert not w.next_button.isEnabled()
    _close(w)


def test_busy_disk_blocks_next():
    w = _mk_wizard(busy=True)
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    assert w.step_index == 1
    assert not w.next_button.isEnabled()
    _close(w)


def test_next_blocked_while_probe_running():
    # Пока probe не завершён — «Далее» недоступна (отзывчивость важнее скорости).
    gate = threading.Event()

    def slow_affected():
        gate.wait(5)
        return ["/dev/sdb"]

    w = _mk_wizard(extra={"affected_devices": slow_affected})
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    QApplication.processEvents()
    try:
        assert w.step_index == 1
        assert not w.next_button.isEnabled()  # probe ещё идёт
    finally:
        gate.set()
        _finish_checks(w)
    assert w.next_button.isEnabled()
    _close(w)


# ---------------------------------------------------------------------------
# Соседние устройства на порту/контроллере
# ---------------------------------------------------------------------------

def test_other_disks_shown_and_require_consent():
    w = _mk_wizard(affected=["/dev/sdb", "/dev/sdc", "/dev/sdd"])
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    texts = " ".join(_all_labels(checks))
    assert "sdc" in texts and "sdd" in texts
    assert not w.next_button.isEnabled()
    checks.consent_port.setChecked(True)
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    _close(w)


def test_neighbor_mount_blocks_and_unmount_button_clears():
    w = _mk_wizard(
        affected=["/dev/sdb", "/dev/sdc"],
        mounts_map={"/dev/sdc": [{"device": "/dev/sdc1", "mountpoint": "/media/Данные"}]},
    )
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    texts = " ".join(_all_labels(checks))
    assert "Данные" in texts
    assert not w.next_button.isEnabled()
    checks.unmount_button.click()
    _finish_checks(w)
    checks.consent_port.setChecked(True)
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    _close(w)


def test_neighbor_system_mount_blocks_hard():
    w = _mk_wizard(
        affected=["/dev/sdb", "/dev/sdc"],
        mounts_map={"/dev/sdc": [{"device": "/dev/sdc2", "mountpoint": "/home"}]},
    )
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    checks.consent_port.setChecked(True)  # consent не обходит системный диск
    QApplication.processEvents()
    assert not w.next_button.isEnabled()
    _close(w)


def test_system_mount_of_neighbor_shows_no_unmount_button():
    # Системный монт соседа: кнопки «Отключить разделы» нет вовсе.
    unmounted: list[str] = []
    w = _mk_wizard(
        affected=["/dev/sdb", "/dev/sdc"],
        mounts_map={
            "/dev/sdb": [{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}],
            "/dev/sdc": [{"device": "/dev/sdc2", "mountpoint": "/home"}],
        },
        extra={"unmount": lambda dev: unmounted.append(dev) or True},
    )
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    assert checks.unmount_button is None
    assert unmounted == []
    assert not w.next_button.isEnabled()
    _close(w)


def test_unmount_all_never_touches_system_mounts():
    # Защитный фильтр в самом _unmount_all: системные монты пропускаются.
    unmounted: list[str] = []
    w = _mk_wizard(
        affected=["/dev/sdb", "/dev/sdc"],
        mounts_map={
            "/dev/sdb": [{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}],
            "/dev/sdc": [{"device": "/dev/sdc2", "mountpoint": "/boot/efi"}],
        },
        extra={"unmount": lambda dev: unmounted.append(dev) or True},
    )
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    checks._unmount_all()
    _finish_checks(w)
    assert unmounted == ["/dev/sdb1"]
    _close(w)


# ---------------------------------------------------------------------------
# Подтверждение
# ---------------------------------------------------------------------------

def test_confirm_step_requires_consent():
    w = _mk_wizard()
    w.show()
    QApplication.processEvents()
    w.next_button.click()  # -> проверки
    _finish_checks(w)
    assert w.next_button.isEnabled()
    w.next_button.click()  # -> подтверждение
    QApplication.processEvents()
    assert w.step_index == 2
    assert not w.next_button.isEnabled()
    confirm = w._steps[2]
    confirm.consent_box.setChecked(True)
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    _close(w)


# ---------------------------------------------------------------------------
# Лестница: стоп на первом ответе, abort'ы
# ---------------------------------------------------------------------------

def test_ladder_stops_at_first_answer():
    w = _mk_wizard(responds=[False, True])
    run = w._steps[3]
    run._work()
    assert w._test_calls == ["sg_reset", "ata_host_reset"]
    assert run._answered is True
    _close(w)


def test_ladder_full_failure():
    w = _mk_wizard(responds=[False, False, False, False])
    run = w._steps[3]
    run._work()
    assert w._test_calls == ["sg_reset", "ata_host_reset", "sata_soft_plug"]
    assert run._answered is False
    _close(w)


def test_nvme_ladder_runs_nvme_steps():
    w = _mk_wizard(kind="nvme", responds=[True])
    run = w._steps[3]
    run._work()
    assert w._test_calls == ["nvme_reset"]
    assert run._answered is True
    _close(w)


def test_preflight_rechecks_before_each_step():
    # После первой команды диск «стал занят» — вторую команду не выполняем.
    def flip(key):
        st["busy"] = True
        return {"ok": True}

    st = {"busy": False}
    w = _mk_wizard(responds=[False, False, False], run_reset=flip,
                   extra={"disk_busy": lambda: st["busy"]})
    run = w._steps[3]
    run._work()
    assert w._test_calls == ["sg_reset"]
    assert run._abort_reason is not None
    _close(w)


def test_mounted_error_from_helper_aborts_ladder():
    w = _mk_wizard(responds=[False] * 4,
                   run_reset=lambda key: {"error": "device_mounted"})
    run = w._steps[3]
    run._work()
    assert w._test_calls == ["sg_reset"]
    assert run._abort_reason == "device_mounted"
    _close(w)


def test_stop_during_preflight_skips_command():
    # «Отмена», пришедшая пока шёл preflight — команду не выполняем.
    w = _mk_wizard(responds=[False] * 4)
    run = w._steps[3]

    def stop_in_preflight():
        run._stop.set()
        return {"ok": True}

    w._steps[3]._p["preflight"] = stop_in_preflight
    run._work()
    assert w._test_calls == []
    _close(w)


def test_stop_after_command_skips_smart_check():
    # «Отмена» после команды — SMART-проверку не выполняем.
    responded_calls: list[bool] = []

    def reset_and_stop(key):
        run._stop.set()
        return {"ok": True}

    w = _mk_wizard(responds=[True], run_reset=reset_and_stop,
                   extra={"disk_responds": lambda: responded_calls.append(True) or True})
    run = w._steps[3]
    run._work()
    assert w._test_calls == ["sg_reset"]
    assert responded_calls == []  # проверка ответа пропущена
    _close(w)


def test_busy_unknown_blocks_ladder():
    # Занятость «неизвестна» — лестница не стартует.
    w = _mk_wizard(responds=[True],
                   extra={"disk_busy": lambda: None})
    run = w._steps[3]
    run._work()
    assert w._test_calls == []
    assert run._abort_reason == "busy_unknown"
    _close(w)


def test_busy_unknown_blocks_checks_step():
    w = _mk_wizard(extra={"disk_busy": lambda: None})
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    texts = " ".join(_all_labels(checks))
    assert "не удалось проверить" in texts.lower()
    # общий случай (опрос не прошёл) — про повтор попытки, без намёков на сессию
    assert "повторите проверку позже" in texts
    assert not w.next_button.isEnabled()
    _close(w)


def test_busy_unconfirmed_session_text():
    """«Неизвестно» по неподтверждённой сессии recovery — свой текст
    с указанием раздела и пути разблокировки."""
    w = _mk_wizard(extra={"disk_busy": lambda: None,
                          "busy_note": lambda: "unconfirmed"})
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    _finish_checks(w)
    checks = w._steps[1]
    texts = " ".join(_all_labels(checks))
    assert "не удалось проверить" in texts.lower()
    assert "Восстановление данных" in texts
    assert "администратор" in texts
    assert not w.next_button.isEnabled()
    _close(w)


def test_auto_mode_blocks_ladder(tmp_path):
    from core.op_mode import OpMode, OpModeManager
    mgr = OpModeManager(tmp_path / "cfg.ini", initial_mode=OpMode.AUTO)
    w = _mk_wizard(manual=None, op_mode_mgr=mgr, responds=[True])
    run = w._steps[3]
    run._work()
    assert w._test_calls == []
    assert run._abort_reason == "manual_required"
    _close(w)


def test_manual_mode_allows_ladder(tmp_path):
    from core.op_mode import OpMode, OpModeManager
    mgr = OpModeManager(tmp_path / "cfg.ini", initial_mode=OpMode.MANUAL)
    w = _mk_wizard(manual=None, op_mode_mgr=mgr, responds=[True])
    run = w._steps[3]
    run._work()
    assert w._test_calls == ["sg_reset"]
    _close(w)


# ---------------------------------------------------------------------------
# Поток/отмена
# ---------------------------------------------------------------------------

def test_back_blocked_while_run_in_progress():
    gate = threading.Event()
    done = threading.Event()

    def slow(key):
        gate.wait(5)
        done.set()
        return {"ok": True}

    w = _mk_wizard(responds=[True], run_reset=slow)
    w.show()
    QApplication.processEvents()
    run = w._steps[3]
    w.go_to(3)  # on_enter запускает поток
    QApplication.processEvents()
    try:
        assert run.is_running()
        # второй on_enter не плодит потоки
        first_thread = run._thread
        run.on_enter()
        assert run._thread is first_thread
        # «Назад» заблокирована
        assert not w.back_button.isEnabled()
    finally:
        gate.set()
        done.wait(5)
        run._thread.join(5)
        QApplication.processEvents()
    _close(w)


def test_cancel_while_running_stops_ladder():
    gate = threading.Event()

    def slow(key):
        gate.wait(5)
        return {"ok": True}

    w = _mk_wizard(responds=[False] * 4, run_reset=slow)
    w.show()
    QApplication.processEvents()
    run = w._steps[3]
    w.go_to(3)
    QApplication.processEvents()
    assert run.is_running()
    # «Отмена» ставит stop и не закрывает мгновенно
    w.reject()
    QApplication.processEvents()
    assert run._stop.is_set()
    gate.set()
    run._thread.join(5)
    # таймер добивает закрытие после завершения текущей команды
    for _ in range(50):
        QApplication.processEvents()
        time.sleep(0.02)
    assert w._test_calls == ["sg_reset"]  # дальше первого шага не пошли
    _close(w)


def test_progress_updated_via_signal():
    w = _mk_wizard(responds=[False] * 4)
    run = w._steps[3]
    run._work()
    assert run.progress.value() == 3
    _close(w)


def test_result_step_failure_advice():
    w = _mk_wizard(responds=[False, False, False, False])
    run = w._steps[3]
    run._work()
    result = w._steps[4]
    result.fill(run._results, run._answered, run._abort_reason)
    texts = " ".join(_all_labels(result))
    assert "кабел" in texts  # «Проверьте кабель, питание, другой порт»
    _close(w)


def test_result_step_shows_abort_reason():
    w = _mk_wizard(responds=[False] * 4,
                   run_reset=lambda key: {"error": "device_mounted"})
    run = w._steps[3]
    run._work()
    result = w._steps[4]
    result.fill(run._results, run._answered, run._abort_reason)
    texts = " ".join(_all_labels(result))
    assert "подключ" in texts.lower() or "остановлен" in texts.lower()
    _close(w)


# ---------------------------------------------------------------------------
# Чистые функции sysfs/SMART
# ---------------------------------------------------------------------------

def _mk_sysfs_block(tmp_path: Path) -> Path:
    """Фейковый /sys/block: sda+sdb на host0, sdc на host1."""
    sys_block = tmp_path / "block"
    sys_block.mkdir()
    for dev, host in (("sda", "host0"), ("sdb", "host0"), ("sdc", "host1")):
        target = tmp_path / "devices" / "pci" / host / f"target{host[-1]}:0:0" / f"{host[-1]}:0:0:0"
        target.mkdir(parents=True, exist_ok=True)
        link_dir = sys_block / dev
        link_dir.mkdir()
        (link_dir / "device").symlink_to(target)
    return sys_block


def test_affected_devices_same_host(tmp_path):
    from ui.wizards.reset_wizard import _affected_devices
    sys_block = _mk_sysfs_block(tmp_path)
    affected = _affected_devices("/dev/sda", sys_block=sys_block)
    assert "/dev/sda" in affected and "/dev/sdb" in affected
    assert "/dev/sdc" not in affected


def test_affected_devices_nvme_namespaces(tmp_path):
    from ui.wizards.reset_wizard import _affected_devices
    nvme_class = tmp_path / "class" / "nvme"
    for ns in ("nvme0n1", "nvme0n2"):
        (nvme_class / "nvme0" / ns).mkdir(parents=True)
    (nvme_class / "nvme1" / "nvme1n1").mkdir(parents=True)
    affected = _affected_devices("/dev/nvme0n1", nvme_class=nvme_class)
    assert sorted(affected) == ["/dev/nvme0n1", "/dev/nvme0n2"]


def test_affected_devices_fallback_self(tmp_path):
    from ui.wizards.reset_wizard import _affected_devices
    # host не резолвится → только само устройство
    sys_block = tmp_path / "block"
    (sys_block / "sda").mkdir(parents=True)
    affected = _affected_devices("/dev/sda", sys_block=sys_block)
    assert affected == ["/dev/sda"]


def test_smart_responded():
    from ui.wizards.reset_wizard import _smart_responded
    # Ошибка открытия устройства (exit_status bit1) — не ответил
    assert _smart_responded({"smartctl": {"exit_status": 2},
                             "device": {"name": "/dev/sda"}}) is False
    # bit0 (ошибка разбора) — не ответил
    assert _smart_responded({"smartctl": {"exit_status": 1},
                             "model_name": "ST1000"}) is False
    # bit2 (ошибка отдельной команды/checksum) с валидными данными — ответил
    assert _smart_responded({"smartctl": {"exit_status": 4},
                             "model_name": "ST1000"}) is True
    # Нормальный SMART — ответил
    assert _smart_responded({"smartctl": {"exit_status": 0},
                             "model_name": "ST1000"}) is True
    # «диск отваливается» (bit3 — disk failing) всё ещё «ответил»
    assert _smart_responded({"smartctl": {"exit_status": 8},
                             "model_name": "ST1000"}) is True
    # Просто JSON без данных устройства — не ответил
    assert _smart_responded({"smartctl": {"exit_status": 0}}) is False
    # Ошибка helper — не ответил
    assert _smart_responded({"error": "timeout"}) is False
    assert _smart_responded("garbage") is False


def test_scan_busy_tri_state_and_no_recovery_call(monkeypatch):
    """_scan_busy: exception/timeout/error → None; recovery-status НЕ вызывается."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    calls: list[str] = []
    monkeypatch.setattr(
        ph, "recovery_status_via_helper",
        lambda *a, **k: calls.append("recovery") or {"ok": True, "running": False})

    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda *a, **k: calls.append("scan") or {"ok": True, "running": True})
    assert rw._scan_busy() is True

    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda *a, **k: calls.append("scan") or {"error": "helper_timeout"})
    assert rw._scan_busy() is None

    def _raise(*a, **k):
        calls.append("scan")
        raise OSError("timeout")

    monkeypatch.setattr(ph, "surface_scan_status_via_helper", _raise)
    assert rw._scan_busy() is None

    assert "recovery" not in calls  # потребляющий exit_code вызов не делаем


# ---------------------------------------------------------------------------
# recovery-busy: helper-side liveness (P1) — флаг + recovery-process-check
# ---------------------------------------------------------------------------

def test_recovery_busy_flag_true_short_circuits(monkeypatch):
    """Локальный флаг True → занят, helper даже не спрашиваем."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    calls: list[str] = []
    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: calls.append("check") or {"ok": True})
    assert rw._recovery_busy(lambda: True) is True
    assert not calls


def test_recovery_busy_flag_raises_is_unknown():
    from ui.wizards import reset_wizard as rw

    def _raise():
        raise RuntimeError("gui flag broken")

    assert rw._recovery_busy(_raise) is None


def test_recovery_busy_process_alive_after_restart(monkeypatch):
    """Флаг False («перезапуск GUI» или ошибка опроса), но процесс жив → занят.
    Провайдер обязан спросить helper, а не доверять только флагу."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: {"ok": True, "running": True, "pid": 4242})
    assert rw._recovery_busy(lambda: False) is True


def test_recovery_busy_confirmed_idle(monkeypatch):
    """Сессии нет или exit_code записан → завершение подтверждено → свободен."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    for payload in (
        {"ok": True, "running": False, "confirmed": True, "note": "no_session"},
        {"ok": True, "running": False, "confirmed": True, "note": "finished"},
    ):
        monkeypatch.setattr(
            ph, "recovery_process_check_via_helper",
            lambda *a, _p=payload, **k: _p)
        assert rw._recovery_busy(lambda: False) is False


def test_recovery_busy_unconfirmed_is_unknown(monkeypatch):
    """Процесс умер без записи exit_code → confirmed=False → неизвестно (None)."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: {"ok": True, "running": False,
                         "confirmed": False, "note": "unconfirmed"})
    assert rw._recovery_busy(lambda: False) is None


def test_recovery_busy_helper_error_is_unknown(monkeypatch):
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: {"error": "helper_timeout"})
    assert rw._recovery_busy(lambda: False) is None

    def _raise(*a, **k):
        raise OSError("boom")

    monkeypatch.setattr(ph, "recovery_process_check_via_helper", _raise)
    assert rw._recovery_busy(lambda: False) is None


def test_recovery_busy_never_calls_consuming_status(monkeypatch):
    """Потребляющий exit_code вызов recovery-status по-прежнему не используется."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    calls: list[str] = []
    monkeypatch.setattr(
        ph, "recovery_status_via_helper",
        lambda *a, **k: calls.append("status") or {"ok": True})
    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: calls.append("check") or {
            "ok": True, "running": False, "confirmed": True})
    assert rw._recovery_busy(lambda: False) is False
    assert "status" not in calls
    assert "check" in calls


def test_combine_busy_recovery_tri_state():
    """recovery_busy: True→True, None→None, False→смотрим scan_busy."""
    from ui.wizards import reset_wizard as rw

    assert rw._combine_busy(
        {"recovery_busy": lambda: True, "scan_busy": lambda: False}) is True
    assert rw._combine_busy(
        {"recovery_busy": lambda: None, "scan_busy": lambda: False}) is None
    assert rw._combine_busy(
        {"recovery_busy": lambda: False, "scan_busy": lambda: True}) is True
    assert rw._combine_busy(
        {"recovery_busy": lambda: False, "scan_busy": lambda: None}) is None
    assert rw._combine_busy(
        {"recovery_busy": lambda: False, "scan_busy": lambda: False}) is False

    def _raise():
        raise OSError("dead")

    assert rw._combine_busy(
        {"recovery_busy": _raise, "scan_busy": lambda: False}) is None


def test_default_providers_busy_alive_after_restart(monkeypatch):
    """Wiring: recovery_active=False, helper видит живой процесс → disk_busy."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: {"ok": True, "running": True, "pid": 4242})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda *a, **k: {"ok": True, "running": False})
    p = rw._default_providers("/dev/sdb", recovery_active=lambda: False)
    assert p["disk_busy"]() is True


def test_default_providers_busy_unconfirmed_blocks(monkeypatch):
    """Wiring: неподтверждённое завершение → disk_busy None → блок."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: {"ok": True, "running": False, "confirmed": False})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda *a, **k: {"ok": True, "running": False})
    p = rw._default_providers("/dev/sdb", recovery_active=lambda: False)
    assert p["disk_busy"]() is None


# ---------------------------------------------------------------------------
# probe-поток на удалённом виджете (P3)
# ---------------------------------------------------------------------------

def _mk_checks_step(extra=None):
    from ui.wizards.reset_wizard import _ChecksStep

    providers = {
        "affected_devices": lambda: ["/dev/sdb"],
        "list_mounts": lambda dev: [],
        "unmount": lambda dev: True,
        "is_system_disk": lambda m: False,
        "disk_busy": lambda: False,
    }
    providers.update(extra or {})
    return _ChecksStep("/dev/sdb", providers)


def test_probe_emit_after_widget_deleted():
    """probe_done.emit() на удалённом _ChecksStep не должен кидать RuntimeError."""
    from PyQt6 import sip

    step = _mk_checks_step()
    sip.delete(step)               # C++ объект уничтожен — как при закрытии мастера
    assert sip.isdeleted(step)
    step._probe()                  # emit на мёртвом виджете — молча пропускаем


@pytest.mark.filterwarnings(
    "error::pytest.PytestUnhandledThreadExceptionWarning")
def test_close_wizard_during_probe_no_error():
    """reject() во время фонового probe — быстро (<2с), без join'а в UI-потоке."""
    from PyQt6 import sip

    gate = threading.Event()

    def slow_affected():
        gate.wait(10)
        return ["/dev/sdb"]

    w = _mk_wizard(extra={"affected_devices": slow_affected})
    w.show()
    QApplication.processEvents()
    w.next_button.click()          # шаг «Проверки» → probe запущен, висит на gate
    checks = w._steps[1]
    assert checks._probe_running

    # Событийная проверка, не по времени: reject() вернулся, пока gate ещё
    # держит probe-поток — UI не ждал его завершения.
    w.reject()
    assert not gate.is_set()

    sip.delete(checks)             # шаг уничтожен, пока поток ещё работает
    gate.set()                     # отпускаем — поток доработает на мёртвом шаге
    checks._probe_thread.join(10)  # молчаливое завершение, без RuntimeError
    w.deleteLater()
    QApplication.processEvents()


def test_recovery_busy_cached_ttl(monkeypatch):
    """recovery_busy-кэш 1.5с: подтверждённый результат не дёргает helper
    повторно — иначе preflight каждого шага = лишний pkexec-вызов."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    calls: list[str] = []
    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: calls.append("check") or {
            "ok": True, "running": False, "confirmed": True})
    p = rw._default_providers("/dev/sdb", recovery_active=lambda: False)
    busy = p["recovery_busy"]
    assert busy() is False
    assert busy() is False           # второй вызов — из кэша
    assert len(calls) == 1

    # TTL истёк → повторный опрос helper
    real_mono = rw.time.monotonic
    monkeypatch.setattr(rw.time, "monotonic", lambda: real_mono() + 2.0)
    assert busy() is False
    assert len(calls) == 2


def test_recovery_busy_unconfirmed_not_cached(monkeypatch):
    """None (не удалось подтвердить) не кэшируется — повторный вызов
    перепроверяет, а не прилипает к stale-неизвестности."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    calls: list[str] = []
    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: calls.append("check") or {
            "ok": True, "running": False, "confirmed": False})
    p = rw._default_providers("/dev/sdb", recovery_active=lambda: False)
    busy = p["recovery_busy"]
    assert busy() is None
    assert busy() is None
    assert len(calls) == 2


def test_recovery_busy_cache_cleared_on_flag_change(monkeypatch):
    """Смена флага True→False сбрасывает TTL-кэш: устаревший False не
    маскирует новое состояние (и наоборот)."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    calls: list[str] = []
    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: calls.append("check") or {
            "ok": True, "running": False, "confirmed": True})
    flag = {"active": False}
    p = rw._default_providers(
        "/dev/sdb", recovery_active=lambda: flag["active"])
    busy = p["recovery_busy"]
    assert busy() is False
    assert busy() is False                    # кэш
    assert len(calls) == 1

    flag["active"] = True                     # сессия открылась
    assert busy() is True
    flag["active"] = False                    # сессия закрылась → кэш сброшен
    assert busy() is False
    assert len(calls) == 2                    # helper спрошен заново


def test_recovery_busy_cache_epoch_invalidation(monkeypatch):
    """Epoch-инвалидация: флаг прошёл ASK→True→ASK МЕЖДУ опросами —
    устаревший кэш отброшен, helper спрошен заново."""
    from ui.wizards import reset_wizard as rw
    from core import privileged_helper as ph

    calls: list[str] = []
    monkeypatch.setattr(
        ph, "recovery_process_check_via_helper",
        lambda *a, **k: calls.append("check") or {
            "ok": True, "running": False, "confirmed": True})
    flag = {"active": False, "epoch": 0}
    p = rw._default_providers(
        "/dev/sdb",
        recovery_active=lambda: (flag["active"], flag["epoch"]))
    busy = p["recovery_busy"]
    assert busy() is False
    assert busy() is False                     # из кэша
    assert len(calls) == 1

    # сессия открылась и закрылась МЕЖДУ опросами busy()
    flag["active"] = True
    flag["epoch"] += 1
    flag["active"] = False
    flag["epoch"] += 1
    assert busy() is False
    assert len(calls) == 2                     # helper спрошен заново


def test_real_resolvers_walk_sysfs_ancestors(tmp_path, monkeypatch):
    """Резолверы реальной топологии: Path.parents нельзя складывать
    с кортежем — старый TypeError молча ловился и NVMe/SATA-эскалация
    всегда отвечала *_not_found при валидном sysfs."""
    import core.disk_device as dd

    nvme_target = tmp_path / "pci0000:00" / "0000:00:02.2" / "nvme" / "nvme0"
    nvme_target.mkdir(parents=True)
    scsi_target = (tmp_path / "pci0000:00" / "0000:00:03.0" / "ata9"
                   / "host8" / "target8:0:0" / "8:0:0:0" / "block" / "sdb")
    scsi_target.mkdir(parents=True)

    real_exists, real_resolve = Path.exists, Path.resolve

    def fake_exists(self):
        if str(self) in ("/sys/class/nvme/nvme0", "/sys/block/sdb"):
            return True
        return real_exists(self)

    def fake_resolve(self):
        if str(self) == "/sys/class/nvme/nvme0":
            return nvme_target
        if str(self) == "/sys/block/sdb":
            return scsi_target
        return real_resolve(self)

    monkeypatch.setattr(Path, "exists", fake_exists)
    monkeypatch.setattr(Path, "resolve", fake_resolve)

    dev = dd.DiskDevice({})
    assert dev.resolve_pci_bdf("/dev/nvme0n1") == "0000:00:02.2"
    host, target = dev.resolve_scsi_host_target("/dev/sdb")
    assert host == "host8"
    assert target == "target8:0:0"
