"""Remap wizard gating tests (W3.1): Далее по проверкам, РЕМОНТ-подтверждение."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication(sys.argv)


def _mk_wizard(mounts):
    from ui.wizards.remap_wizard import RemapWizard

    state = {"mounts": list(mounts)}

    def _unmount(dev):
        state["mounts"] = [m for m in state["mounts"] if m.get("device") != dev]
        return True

    return RemapWizard(
        "/dev/sdb",
        "SN1",
        [19, 20],
        model="TestDisk",
        manual_required=False,
        providers={
            "list_mounts": lambda: list(state["mounts"]),
            "unmount": _unmount,
            "is_system_disk": lambda m: False,
            "disk_responds": lambda: True,
            "has_backup": lambda: False,
            "lba_files": lambda lba: None,
            "run_remap": lambda lba: {"ok": True, "results": []},
        },
    )


def test_next_blocked_while_partitions_mounted():
    w = _mk_wizard([{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}])
    w.show()
    QApplication.processEvents()
    # шаг 1 -> шаг 2
    w.next_button.click()
    QApplication.processEvents()
    assert w.step_index == 1
    assert not w.next_button.isEnabled()  # разделы подключены
    w.close()
    w.deleteLater()


def test_next_enabled_after_unmount_and_consent():
    w = _mk_wizard([{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}])
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    QApplication.processEvents()
    checks = w._steps[1]
    # только согласие без отключения — недостаточно
    checks.consent_box.setChecked(True)
    QApplication.processEvents()
    assert not w.next_button.isEnabled()
    # отключаем разделы кнопкой шага
    checks.unmount_button.click()
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    w.close()
    w.deleteLater()


def test_confirm_step_requires_word():
    w = _mk_wizard([])  # разделы уже отключены
    w.show()
    QApplication.processEvents()
    w.next_button.click()  # -> проверки
    QApplication.processEvents()
    checks = w._steps[1]
    checks.consent_box.setChecked(True)
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    w.next_button.click()  # -> подтверждение
    QApplication.processEvents()
    assert w.step_index == 2
    assert w.next_button.text() == "Начать ремонт"
    assert not w.next_button.isEnabled()
    confirm = w._steps[2]
    confirm.confirm_edit.setText("ремонт ")  # регистр/пробелы не важны
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    w.close()
    w.deleteLater()


# ---------------------------------------------------------------------------
# Deep-review regressions (P1/P2)
# ---------------------------------------------------------------------------

import threading
import time


def _mk_run_wizard(run_remap, mounts=None):
    from ui.wizards.remap_wizard import RemapWizard

    state = {"mounts": list(mounts or [])}
    return RemapWizard(
        "/dev/sdb",
        "SN1",
        [19, 20],
        manual_required=False,
        providers={
            "list_mounts": lambda: list(state["mounts"]),
            "unmount": lambda dev: True,
            "is_system_disk": lambda m: False,
            "disk_responds": lambda: True,
            "has_backup": lambda: False,
            "lba_files": lambda lba: None,
            "run_remap": run_remap,
        },
    )


def _wait_step(w, index, timeout=5.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        QApplication.processEvents()
        if w.step_index == index:
            return True
        time.sleep(0.01)
    return False


def test_cancel_during_run_stops_queue():
    """P1: cancel while LBA 19 is being processed must not run LBA 20."""
    calls = []
    started = threading.Event()
    holder = {}

    def run_remap(lba):
        calls.append(lba)
        started.set()
        holder["w"]._run_step._stop.wait(5)
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    holder["w"] = w
    w.show()
    QApplication.processEvents()
    w.go_to(3)  # run step -> worker thread starts
    assert started.wait(3)
    w.reject()  # cancel -> must set _stop and wait for the thread
    QApplication.processEvents()
    t = w._run_step._thread
    if t is not None:
        t.join(timeout=6)
    assert calls == [19]
    w.deleteLater()


def test_reenter_run_step_no_second_thread():
    """P1: back/forward or re-enter during run must not spawn a 2nd worker."""
    release = threading.Event()

    def run_remap(lba):
        release.wait(3)
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    QApplication.processEvents()
    t1 = w._run_step._thread
    assert t1 is not None
    # «Назад» во время исполнения недоступна
    assert not w.back_button.isEnabled()
    # повторный вход на шаг не создаёт второй поток
    w.go_to(3)
    QApplication.processEvents()
    assert w._run_step._thread is t1
    release.set()
    w._run_step._stop.set()
    if w._run_step._thread:
        w._run_step._thread.join(timeout=3)
    w.close()
    w.deleteLater()


def test_result_shows_failure_on_helper_error():
    """P2: top-level helper error must not be shown as success."""
    def run_remap(lba):
        return {"ok": False, "error": "serial_mismatch"}

    w = _mk_run_wizard(run_remap)
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    assert _wait_step(w, 4)
    head = w._result_step.head.text()
    assert "✓" not in head
    w.close()
    w.deleteLater()


def test_result_shows_aborted_on_stop():
    """P2: pressing «Остановить» -> result shows interrupted, not success."""
    calls = []
    release = threading.Event()

    def run_remap(lba):
        calls.append(lba)
        release.wait(3)
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    QApplication.processEvents()
    # первый LBA уже обрабатывается — жмём «Остановить» (next на шаге 4)
    assert w.next_button.text() == "Остановить"
    w.next_button.click()
    release.set()
    assert _wait_step(w, 4)
    head = w._result_step.head.text()
    assert "✓" not in head
    w.close()
    w.deleteLater()


def test_cancel_does_not_freeze_ui_and_defers_close():
    """P1: slow uncooperative helper -> reject returns fast, real close deferred."""
    release = threading.Event()
    entered = threading.Event()

    def run_remap(lba):
        entered.set()
        release.wait(10)  # игнорирует _stop — медленный некооперативный вызов
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    finished_rc = []
    w.finished.connect(lambda rc: finished_rc.append(rc))
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    assert entered.wait(3)

    t0 = time.monotonic()
    w.reject()  # должен вернуться быстро, БЕЗ join в UI-потоке
    elapsed = time.monotonic() - t0
    assert elapsed < 1.0, f"reject froze UI for {elapsed:.2f}s"
    # окно НЕ скрыто (hide() завершил бы exec() преждевременно) и не закрыто
    assert w.isVisible()
    assert finished_rc == []
    release.set()
    # дожидаемся отложенного закрытия по завершении потока
    t0 = time.monotonic()
    while time.monotonic() - t0 < 6:
        QApplication.processEvents()
        if finished_rc:
            break
        time.sleep(0.02)
    assert finished_rc == [w.DialogCode.Rejected]
    w.deleteLater()


def test_result_counters_consistent_on_mixed_result():
    """P3: header and body must use the same counters (top-error counts as failed)."""
    def run_remap(lba):
        if lba == 19:
            return {"ok": True, "results": [{"lba": 19, "action": "remapped"}]}
        return {"ok": False, "error": "device_busy"}

    w = _mk_run_wizard(run_remap)
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    assert _wait_step(w, 4)
    head = w._result_step.head.text()
    body = w._result_step.body.text()
    assert "✓" not in head
    assert "1" in head  # один сектор не обработан
    assert "Не удалось: 1" in body or "не удалось: 1" in body.lower()
    assert "Отремонтировано резервными: 1" in body
    w.close()
    w.deleteLater()


def test_run_finished_after_cancel_does_not_restart_or_advance():
    """P2: run_finished при ожидающей отмене — не к итогу, второй поток не стартует."""
    calls = []
    release = threading.Event()
    entered = threading.Event()

    def run_remap(lba):
        entered.set()
        release.wait(5)
        calls.append(lba)
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    finished_rc = []
    w.finished.connect(lambda rc: finished_rc.append(rc))
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    assert entered.wait(3)
    w.reject()  # отмена: _cancel_pending, кнопки выключены, окно видимо
    release.set()
    # поток добьёт lba 19, выйдет по _stop и пошлёт run_finished
    t0 = time.monotonic()
    while time.monotonic() - t0 < 6:
        QApplication.processEvents()
        if finished_rc:
            break
        time.sleep(0.02)
    assert finished_rc == [w.DialogCode.Rejected]
    assert calls == [19]              # второй LBA не пошёл и поток не рестартовал
    assert w.step_index == 3          # к итогу НЕ переходили
    assert not w.back_button.isEnabled()
    assert not w.next_button.isEnabled()
    w.deleteLater()


# ---------------------------------------------------------------------------
# Re-review итерация 4: confirm-шаг (metadata/unknown owner), cancel hardening
# ---------------------------------------------------------------------------

def _mk_confirm_wizard(lba_files):
    from ui.wizards.remap_wizard import RemapWizard

    return RemapWizard(
        "/dev/sdb",
        "SN1",
        [19, 20],
        manual_required=False,
        providers={
            "list_mounts": lambda: [],
            "unmount": lambda dev: True,
            "is_system_disk": lambda m: False,
            "disk_responds": lambda: True,
            "has_backup": lambda: True,
            "lba_files": lba_files,
            "run_remap": lambda lba: {"ok": True, "results": []},
        },
    )


def _enter_confirm(w):
    w.show()
    QApplication.processEvents()
    w.go_to(2)
    QApplication.processEvents()
    step = w._steps[2]
    # Поиск затронутых файлов идёт в фоновом потоке — ждём его.
    if step._lookup_thread is not None:
        step._lookup_thread.join(timeout=10)
        QApplication.processEvents()
    return step


def _risk_texts(step):
    texts = []
    for i in range(step._risk_host.count()):
        w = step._risk_host.itemAt(i).widget()
        if w is not None:
            texts += [lab.text() for lab in w.findChildren(type(step._list))]
    return texts


def test_confirm_step_metadata_shows_danger_box():
    """owner=metadata: отдельный danger risk_box — ремап метаданных ФС опаснее файла."""
    w = _mk_confirm_wizard(
        lambda lba: [{"lba": lba, "path": None, "owner": "metadata"}])
    step = _enter_confirm(w)
    assert "служебными данными" in step._list.text()
    texts = _risk_texts(step)
    assert texts, "metadata sector должен давать предупреждение, а не тишину"
    assert any("файловой системы" in t or "файловую систему" in t for t in texts)
    w.close()
    if w._cancel_timer is not None:
        w._cancel_timer.stop()
    w.deleteLater()


def test_confirm_step_unknown_owner_is_not_free():
    """Неизвестный owner + path=None → «не удалось определить», не «свободное место»."""
    w = _mk_confirm_wizard(
        lambda lba: [{"lba": lba, "path": None, "owner": "journal_unknown"}])
    step = _enter_confirm(w)
    text = step._list.text()
    assert "не удалось определить" in text
    assert "свободное место" not in text
    w.close()
    w.deleteLater()


def test_confirm_step_mixed_item_formats():
    """str / dict path / dict free / dict unknown owner — все форматы вместе."""
    def lba_files(lba):
        if lba == 19:
            return [{"lba": 19, "path": "/home/a.txt"}, "b.txt"]
        return [{"lba": 20, "path": None},
                {"lba": 20, "path": None, "owner": "odd"}]

    w = _mk_confirm_wizard(lba_files)
    step = _enter_confirm(w)
    text = step._list.text()
    assert "a.txt" in text and "b.txt" in text
    assert "свободное место" in text
    assert "не удалось определить" in text
    w.close()
    w.deleteLater()


def test_cancel_pending_go_to_run_creates_no_thread():
    """_cancel_pending + повторный go_to(3) — поток не создаётся."""
    calls = []

    def run_remap(lba):
        calls.append(lba)
        return {"ok": True, "results": []}

    w = _mk_run_wizard(run_remap)
    w.show()
    QApplication.processEvents()
    w._cancel_pending = True
    w.go_to(3)
    QApplication.processEvents()
    assert w._run_step._thread is None
    assert calls == []
    w._cancel_pending = False
    w.close()
    w.deleteLater()


def test_second_reject_does_not_double_finish():
    """Esc после гибели потока: таймер отмены остановлен, finished — один раз."""
    release = threading.Event()
    entered = threading.Event()

    def run_remap(lba):
        entered.set()
        release.wait(5)
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    finished_rc = []
    w.finished.connect(lambda rc: finished_rc.append(rc))
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    assert entered.wait(3)
    w.reject()                       # поток жив → _cancel_pending + таймер
    release.set()
    if w._run_step._thread is not None:
        w._run_step._thread.join(timeout=5)
    w.reject()                       # поток мёртв: должен снять таймер и закрыть
    # Даём отложенному таймеру «выстрелить», если он не остановлен.
    t0 = time.monotonic()
    while time.monotonic() - t0 < 0.6:
        QApplication.processEvents()
        time.sleep(0.02)
    assert finished_rc == [w.DialogCode.Rejected]
    assert w._cancel_timer is None or not w._cancel_timer.isActive()
    w.deleteLater()


def test_completed_run_reject_logs_no_cancel(caplog):
    """Полный успешный прогон — «cancelled» в журнал не пишем."""
    import logging as _logging

    def run_remap(lba):
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    if w._run_step._thread is not None:
        w._run_step._thread.join(timeout=5)  # 2/2 отремонтировано, без stop
    QApplication.processEvents()
    with caplog.at_level(_logging.WARNING, logger="ui.wizards.remap_wizard"):
        w.reject()
        QApplication.processEvents()
    assert not any("cancelled" in r.getMessage() for r in caplog.records)
    w.deleteLater()


def test_partial_close_logs_outcome_once(caplog):
    """Частичный прогон + close(): ровно одна запись «N из M» в журнале."""
    import logging as _logging

    holder = {}

    def run_remap(lba):
        holder["w"]._run_step._stop.set()  # стоп после первого сектора
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    holder["w"] = w
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    if w._run_step._thread is not None:
        w._run_step._thread.join(timeout=5)  # обработан 1 из 2, stop взведён
    QApplication.processEvents()
    with caplog.at_level(_logging.WARNING, logger="ui.wizards.remap_wizard"):
        w.close()  # closeEvent → reject: лог должен быть один
        QApplication.processEvents()
    msgs = [r.getMessage() for r in caplog.records if "cancelled" in r.getMessage()]
    assert len(msgs) == 1, msgs
    assert "1 of 2" in msgs[0]
    w.deleteLater()


def test_reject_before_run_no_cancel_log(caplog):
    """Отмена на Intro/Checks (поток не стартовал) — в журнал ничего не пишем."""
    import logging as _logging

    w = _mk_run_wizard(lambda lba: {"ok": True, "results": []})
    w.show()
    QApplication.processEvents()
    with caplog.at_level(_logging.WARNING, logger="ui.wizards.remap_wizard"):
        w.reject()
        QApplication.processEvents()
    assert not any("cancelled" in r.getMessage() for r in caplog.records)
    w.deleteLater()


def test_double_reject_completed_run_no_log(caplog):
    """Повторный reject не должен перечитать взведённый _stop и писать cancelled."""
    import logging as _logging

    def run_remap(lba):
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    if w._run_step._thread is not None:
        w._run_step._thread.join(timeout=5)
    QApplication.processEvents()
    with caplog.at_level(_logging.WARNING, logger="ui.wizards.remap_wizard"):
        w.reject()
        w.reject()  # повторный: _stop уже взведён первым вызовом
        QApplication.processEvents()
    assert not any("cancelled" in r.getMessage() for r in caplog.records)
    w.deleteLater()


def test_manual_gate_blocks_checks_step():
    """Без ручного режима (нет op_mode_mgr, manual_required=True по
    умолчанию) мастер ремапа не пропускает дальше проверок."""
    from ui.wizards.remap_wizard import RemapWizard
    w = RemapWizard(
        "/dev/sdb",
        "SN1",
        [19, 20],
        providers={
            "list_mounts": lambda: [],
            "unmount": lambda dev: True,
            "is_system_disk": lambda m: False,
            "disk_responds": lambda: True,
            "has_backup": lambda: True,
            "lba_files": lambda lba: None,
            "run_remap": lambda lba: {"ok": True, "results": []},
        },
    )
    try:
        w.show()
        QApplication.processEvents()
        w.go_to(1)  # шаг «Проверки безопасности»
        QApplication.processEvents()
        checks = w._steps[1]
        assert checks._manual_ok is False
        assert checks.can_continue() is False
    finally:
        w.close()


class _ManualMgr:
    def is_manual(self):
        return True


def test_manual_gate_passes_in_manual_mode():
    """manual + op_mode_mgr.is_manual() → гейт пропускает."""
    from ui.wizards.remap_wizard import RemapWizard
    w = RemapWizard(
        "/dev/sdb",
        "SN1",
        [19, 20],
        op_mode_mgr=_ManualMgr(),
        providers={
            "list_mounts": lambda: [],
            "unmount": lambda dev: True,
            "is_system_disk": lambda m: False,
            "disk_responds": lambda: True,
            "has_backup": lambda: True,
            "lba_files": lambda lba: None,
            "run_remap": lambda lba: {"ok": True, "results": []},
        },
    )
    try:
        w.show()
        QApplication.processEvents()
        w.go_to(1)
        QApplication.processEvents()
        checks = w._steps[1]
        assert checks._manual_ok is True
        assert checks.can_continue() is True
    finally:
        w.close()


def test_run_step_rechecks_manual_mode():
    """manual_ok перепроверяется перед каждым сектором: выключение режима
    после precheck прерывает очередь — оставшиеся LBA не уходят на запись."""
    calls = []
    state = {"manual": True}

    def run_remap(lba):
        calls.append(lba)
        state["manual"] = False  # «трей» выключил режим после 1-го сектора
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_run_wizard(run_remap)
    w._run_step._p["manual_ok"] = lambda: state["manual"]
    w.show()
    QApplication.processEvents()
    w.go_to(3)
    t = w._run_step._thread
    if t is not None:
        t.join(timeout=6)
    QApplication.processEvents()
    assert calls == [19]
    assert any(isinstance(r.get("result"), dict)
               and r["result"].get("error") == "manual_mode_off"
               for r in w._run_step._results)
    w.deleteLater()


def test_default_lba_files_resolves_partition_and_calls_helper(monkeypatch):
    """Продовая проводка: lba_files по умолчанию находит раздел по sysfs
    и дёргает lba_to_file_via_helper — не заглушка-None."""
    import ui.wizards.remap_wizard as rw
    monkeypatch.setattr(rw, "_partition_for_lba", lambda d, l: "/dev/sdb1")
    seen = {}
    monkeypatch.setattr(
        rw.privileged_helper, "lba_to_file_via_helper",
        lambda part, lba: seen.update(part=part, lba=lba)
        or {"ok": True, "files": [{"lba": lba, "path": "/home/x/a.txt"}]})
    files = rw._lba_files_default("/dev/sdb", 123456)
    assert seen["part"] == "/dev/sdb1" and seen["lba"] == 123456
    assert files == [{"lba": 123456, "path": "/home/x/a.txt"}]


def test_default_lba_files_none_without_partition(monkeypatch):
    import ui.wizards.remap_wizard as rw
    monkeypatch.setattr(rw, "_partition_for_lba", lambda d, l: None)
    assert rw._lba_files_default("/dev/sdb", 1) is None


def test_confirm_step_stale_lookup_ignored():
    """Уход с шага/повторный вход отменяет прошлый поиск: поздний ответ
    старой генерации не перезаписывает список."""
    w = _mk_confirm_wizard(lambda lba: [])
    step = _enter_confirm(w)
    stale_gen = step._lookup_gen - 1
    step._apply_lookup({5: [{"path": "/old.txt"}]}, stale_gen)
    assert "/old.txt" not in step._list.text()
    w.close()
    if w._cancel_timer is not None:
        w._cancel_timer.stop()
    w.deleteLater()
