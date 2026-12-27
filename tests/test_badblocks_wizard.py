"""Badblocks wizard gating tests (W3.2): Далее по проверкам, ПРОВЕРКА-подтверждение."""

from __future__ import annotations

import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel

_app = QApplication.instance() or QApplication(sys.argv)


def _wait_for(predicate, timeout=3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        QApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.02)
    QApplication.processEvents()
    return predicate()


def _mk_wizard(mounts, *, stop_timeout=2.0, **overrides):
    from ui.wizards.badblocks_wizard import BadblocksWizard

    state = {"mounts": list(mounts), "running": False}
    calls = {"start": 0, "status": 0, "stop": 0, "stop_pids": []}

    def _unmount(dev):
        state["mounts"] = [m for m in state["mounts"] if m.get("device") != dev]
        return True

    def _start():
        calls["start"] += 1
        state["running"] = True
        return {"ok": True, "pid": 1}

    def _status():
        calls["status"] += 1
        if state["running"]:
            return {"ok": True, "running": True, "pid": 1, "percent": 10.0}
        return {"ok": True, "running": False, "note": "finished",
                "exit_code": 0, "bad_blocks": 0}

    def _stop(expect_pid=None):
        calls["stop"] += 1
        calls["stop_pids"].append(expect_pid)
        state["running"] = False
        return {"ok": True}

    providers = {
        "list_mounts": lambda: list(state["mounts"]),
        "unmount": _unmount,
        "is_system_disk": lambda m: False,
        "disk_responds": lambda: True,
        "has_backup": lambda: False,
        "start_scan": _start,
        "status_scan": _status,
        "stop_scan": _stop,
    }
    providers.update(overrides)
    w = BadblocksWizard(
        "/dev/sdb",
        "SN1",
        model="TestDisk",
        size_bytes=256 * 1024 * 1024 * 1024,
        providers=providers,
        manual_required=False,
        poll_interval=0.05,
        stop_timeout=stop_timeout,
    )
    w._test_calls = calls
    w._test_state = state
    return w


def _go_to_run_step(w):
    """Пройти шаги 1-3 и оказаться на шаге проверки (index 3)."""
    w.show()
    QApplication.processEvents()
    w.next_button.click()  # -> проверки
    QApplication.processEvents()
    checks = w._steps[1]
    checks.consent_box.setChecked(True)
    QApplication.processEvents()
    w.next_button.click()  # -> подтверждение
    QApplication.processEvents()
    w._steps[2].confirm_edit.setText("ПРОВЕРКА")
    QApplication.processEvents()
    w.next_button.click()  # -> проверка (запуск)
    QApplication.processEvents()


def test_next_blocked_while_partitions_mounted():
    w = _mk_wizard([{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}])
    w.show()
    QApplication.processEvents()
    w.next_button.click()  # -> шаг 2
    QApplication.processEvents()
    assert w.step_index == 1
    assert not w.next_button.isEnabled()
    w.close()
    w.deleteLater()


def test_next_enabled_after_unmount_and_consent():
    w = _mk_wizard([{"device": "/dev/sdb1", "mountpoint": "/media/Архив"}])
    w.show()
    QApplication.processEvents()
    w.next_button.click()
    QApplication.processEvents()
    checks = w._steps[1]
    checks.consent_box.setChecked(True)
    QApplication.processEvents()
    assert not w.next_button.isEnabled()  # только согласия мало
    checks.unmount_button.click()
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    w.close()
    w.deleteLater()


def test_confirm_step_requires_word():
    w = _mk_wizard([])
    w.show()
    QApplication.processEvents()
    w.next_button.click()  # -> проверки
    QApplication.processEvents()
    checks = w._steps[1]
    checks.consent_box.setChecked(True)
    QApplication.processEvents()
    w.next_button.click()  # -> подтверждение
    QApplication.processEvents()
    assert w.step_index == 2
    assert w.next_button.text() == "Начать проверку"
    assert not w.next_button.isEnabled()
    confirm = w._steps[2]
    confirm.confirm_edit.setText("проверка ")  # регистр/пробелы не важны
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    w.close()
    w.deleteLater()


# ---------------------------------------------------------------------------
# run-step lifecycle: single start, back blocked, graceful stop
# ---------------------------------------------------------------------------

def test_back_blocked_while_run_active():
    w = _mk_wizard([])
    _go_to_run_step(w)
    assert w.step_index == 3
    assert not w.back_button.isEnabled()  # «Назад» во время проверки запрещён
    w._test_state["running"] = False     # проверка завершилась -> итог
    assert _wait_for(lambda: w.step_index == 4)
    w.close()
    w.deleteLater()


def test_run_step_starts_once():
    w = _mk_wizard([])
    _go_to_run_step(w)
    w._test_state["running"] = False
    assert _wait_for(lambda: w.step_index == 4)
    # «Назад» к шагу проверки после завершения не должен перезапускать её
    w.go_to(3)
    QApplication.processEvents()
    run = w._steps[3]
    run.on_enter()
    QApplication.processEvents()
    assert w._test_calls["start"] == 1
    w.close()
    w.deleteLater()


def test_stop_waits_for_confirmed_finish():
    """«Остановить» не синтезирует «остановлено»: ждём реальный running=False."""
    w = _mk_wizard([], stop_timeout=5.0)
    calls = w._test_calls
    state = w._test_state

    def delayed_finish():
        calls["status"] += 1
        # после запроса остановки отвечаем running ещё несколько опросов,
        # затем — подтверждённое завершение
        if calls["stop"] and calls["status"] < 6:
            return {"ok": True, "running": True, "pid": 1, "percent": 55.0}
        return {"ok": True, "running": False, "note": "finished",
                "exit_code": -15, "bad_blocks": 0, "stop_requested": True}

    w._steps[3]._p["status_scan"] = delayed_finish
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # «Остановить»
    assert _wait_for(lambda: w.step_index == 4)
    run = w._steps[3]
    assert run.result is not None
    assert run.result.get("note") == "finished"
    assert run.result.get("stop_requested") is True
    head = w._steps[4].head.text()
    assert "остановлена" in head
    assert "✓" not in head
    w.close()
    w.deleteLater()


def test_stop_timeout_is_not_reported_as_stopped():
    """Нет подтверждённого завершения за таймаут — не говорим «остановлено»
    и не синтезируем running:false — проверка фактически идёт."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls

    def still_running():
        calls["status"] += 1
        return {"ok": True, "running": True, "pid": 1, "percent": 80.0}

    w._steps[3]._p["status_scan"] = still_running
    w._steps[3]._p["stop_scan"] = lambda _pid=None: {"ok": True}
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # «Остановить»
    assert _wait_for(lambda: w.step_index == 4)
    run = w._steps[3]
    assert run.result.get("note") == "stop_timeout"
    assert run.result.get("running") is not False  # фактически проверка жива
    head = w._steps[4].head.text()
    assert "останавливается" in head
    assert "остановлена" not in head
    assert "✓" not in head
    w.close()
    w.deleteLater()


def test_stop_auth_denied_shows_error_not_stopped():
    """Отказ авторизации при «Остановить»: итог показывает ошибку остановки,
    а не «остановлено»/«останавливается» — проверка продолжается."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls

    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"ok": True, "running": True, "pid": 1, "percent": 80.0}
    )
    w._steps[3]._p["stop_scan"] = lambda _pid=None: {"error": "helper_auth_denied"}
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # «Остановить» — отказано
    assert _wait_for(lambda: w.step_index == 4)
    run = w._steps[3]
    assert run.result.get("note") == "stop_timeout"
    assert run.result.get("running") is True
    assert run.result.get("error") == "helper_auth_denied"
    head = w._steps[4].head.text()
    assert "не удалось остановить" in head.lower()
    assert "✓" not in head
    w.close()
    w.deleteLater()


def test_stop_retry_after_auth_denied():
    """Промежуточный итог (running=True, note=stop_timeout) — не финал:
    опрос продолжается и «Остановить» доступна для повтора, когда статус
    подтверждает, что идёт всё та же проверка."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls
    state = w._test_state

    def _status():
        calls["status"] += 1
        if state["running"]:
            return {"ok": True, "running": True, "pid": 1, "percent": 80.0}
        return {"ok": True, "running": False, "note": "finished",
                "exit_code": -15, "bad_blocks": 0, "stop_requested": True}

    attempts = iter([{"error": "helper_auth_denied"}, {"ok": True}])

    def _stop(expect_pid=None):
        calls["stop"] += 1
        calls["stop_pids"].append(expect_pid)
        res = next(attempts, {"ok": True})
        if res.get("ok"):
            state["running"] = False
        return res

    w._steps[3]._p["status_scan"] = _status
    w._steps[3]._p["stop_scan"] = _stop
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # первая остановка — отказано
    assert _wait_for(lambda: w.step_index == 4)
    assert "не удалось остановить" in w._steps[4].head.text().lower()
    # назад к журналу — проверка жива, «Остановить» доступна снова
    w.back_button.click()
    QApplication.processEvents()
    assert w.step_index == 3
    assert w.next_button.text() == "Остановить"
    w.next_button.click()  # повторная остановка — успешна
    assert _wait_for(lambda: w.step_index == 4)
    assert calls["stop"] == 2
    head = w._steps[4].head.text()
    assert "остановлена" in head
    w.close()
    w.deleteLater()


def test_result_back_forward_does_not_stop_foreign_run():
    """Итог → Назад → Далее: завершённый шаг проверки не должен показывать
    «Остановить» и слать stop — это убило бы чужую проверку."""
    w = _mk_wizard([])
    _go_to_run_step(w)
    w._test_state["running"] = False
    assert _wait_for(lambda: w.step_index == 4)
    # назад к журналу завершённой проверки
    w.back_button.click()
    QApplication.processEvents()
    assert w.step_index == 3
    assert w.next_button.text() != "Остановить"
    # «Далее» просто ведёт к итогу — stop_scan не вызывается
    w.next_button.click()
    QApplication.processEvents()
    assert w.step_index == 4
    assert w._test_calls["stop"] == 0
    w.close()
    w.deleteLater()


def test_unknown_status_does_not_end_run():
    """Ошибка опроса статуса = «неизвестно», опрос продолжается."""
    w = _mk_wizard([])
    calls = w._test_calls
    state = w._test_state

    def flaky_status():
        calls["status"] += 1
        if calls["status"] <= 2:
            return {"error": "helper_timeout"}  # отказ pkexec — не завершение
        if calls["status"] == 3:
            return {"ok": True, "running": True, "pid": 1, "percent": 1.0}
        return {"ok": True, "running": False, "note": "finished",
                "exit_code": 0, "bad_blocks": 0}

    w._steps[3]._p["status_scan"] = flaky_status
    _go_to_run_step(w)
    assert _wait_for(lambda: w.step_index == 4)
    assert calls["status"] > 2, "опрос должен продолжаться после ошибок статуса"
    assert w._steps[3].result.get("note") == "finished"
    w.close()
    w.deleteLater()


# ---------------------------------------------------------------------------
# result step: failed/stale runs must not show «✓ чисто»
# ---------------------------------------------------------------------------

def test_result_distinguishes_failure_states():
    w = _mk_wizard([])
    result = w._steps[4]

    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 127, "bad_blocks": 0})
    assert "ошибк" in result.head.text().lower()
    assert "✓" not in result.head.text()

    result.fill({"ok": True, "running": False, "note": "stale_session",
                 "exit_code": None, "bad_blocks": 0})
    assert "✓" not in result.head.text()
    assert "прервана" in result.head.text()

    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 0})
    assert "✓" in result.head.text()

    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 3})
    assert "3" in result.head.text()
    assert "✓" not in result.head.text()
    w.close()
    w.deleteLater()


# ---------------------------------------------------------------------------
# intermediate result is not final: retry, foreign-run safety, dialog close
# ---------------------------------------------------------------------------

def test_back_blocked_with_intermediate_result():
    """stop_timeout → итог показан, но проверка жива — «Назад» к ChecksStep
    («Отключить разделы») должен быть закрыт."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls
    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"ok": True, "running": True, "pid": 1, "percent": 80.0}
    )
    w._steps[3]._p["stop_scan"] = lambda _pid=None: {"ok": True}
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # «Остановить» → timeout → промежуточный итог
    assert _wait_for(lambda: w.step_index == 4)
    w.back_button.click()
    QApplication.processEvents()
    assert w.step_index == 3
    assert not w.back_button.isEnabled()  # дальше — нельзя, проверка жива
    w.close()
    w.deleteLater()


def test_foreign_pid_run_is_not_stopped():
    """status называет pid другого запуска — stop не шлём, итог «прервана»."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls

    def foreign_status():
        calls["status"] += 1
        return {"ok": True, "running": True, "pid": 999, "percent": 50.0}

    w._steps[3]._p["status_scan"] = foreign_status
    w._steps[3]._p["stop_scan"] = lambda _pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1) or {"ok": True})
    _go_to_run_step(w)
    # чужой pid уже в основном опросе → прерываемся сами, «прервана»
    assert _wait_for(lambda: w.step_index == 4)
    assert calls["stop"] == 0, "чужую проверку останавливать нельзя"
    assert w._steps[3].result.get("note") == "stale_session"
    w.close()
    w.deleteLater()


def test_stop_sent_despite_status_failure():
    """status отказал/не отвечает — stop всё равно шлём, но С expect-pid:
    хелпер сверяет сессию и убьёт только наш прогон."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls
    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"error": "helper_timeout"})
    w._steps[3]._p["stop_scan"] = lambda expect_pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1)
        or calls.__setitem__("stop_expect", expect_pid)
        or {"ok": True})
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # «Остановить» при отказавшем status
    assert _wait_for(lambda: calls["stop"] >= 1)
    assert calls.get("stop_expect") == 1  # pid из start_scan
    w.close()
    w.deleteLater()


def test_result_page_refreshes_when_run_finishes_later():
    """Промежуточный итог обновляется сам: поток продолжает опрос и
    доводит финальный результат до страницы итога."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls
    state = w._test_state

    def _status():
        calls["status"] += 1
        if state["running"]:
            return {"ok": True, "running": True, "pid": 1, "percent": 80.0}
        return {"ok": True, "running": False, "note": "finished",
                "exit_code": -15, "bad_blocks": 0, "stop_requested": True}

    w._steps[3]._p["status_scan"] = _status
    w._steps[3]._p["stop_scan"] = lambda _pid=None: {"ok": True}
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # «Остановить» → timeout → промежуточный итог
    assert _wait_for(lambda: w.step_index == 4)
    assert "останавливается" in w._steps[4].head.text()
    state["running"] = False  # проверка всё же завершилась
    assert _wait_for(lambda: "остановлена" in w._steps[4].head.text())
    w.close()
    w.deleteLater()


def test_dialog_close_stops_polling_thread():
    """Закрытие диалога гасит фоновый опрос — поток не живёт часами."""
    w = _mk_wizard([])
    w._steps[3]._p["status_scan"] = lambda: {
        "ok": True, "running": True, "pid": 1, "percent": 50.0}
    w._steps[3]._p["stop_scan"] = lambda _pid=None: {"ok": True}
    _go_to_run_step(w)
    run = w._steps[3]
    assert _wait_for(lambda: run._thread is not None and run._thread.is_alive())
    w.close()
    assert _wait_for(lambda: not run._thread.is_alive()), \
        "опрос должен прекратиться после закрытия диалога"
    w.deleteLater()


def test_stop_click_with_foreign_pid_sends_nothing():
    """Клик «Остановить», а status уже зовёт чужой pid — stop не уходит."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls
    state = w._test_state
    state["foreign"] = False

    def _status():
        calls["status"] += 1
        pid = 999 if state["foreign"] else 1
        return {"ok": True, "running": True, "pid": pid, "percent": 50.0}

    w._steps[3]._p["status_scan"] = _status
    _go_to_run_step(w)
    QApplication.processEvents()
    state["foreign"] = True   # сессию занял другой запуск до клика
    w.next_button.click()
    assert _wait_for(lambda: w.step_index == 4)
    assert calls["stop"] == 0
    assert w._steps[3].result.get("note") == "stale_session"
    w.close()
    w.deleteLater()


def test_reclick_stop_resends_during_wait():
    """Повторный «Остановить» в окне ожидания подтверждения — переотправка
    с тем же expect-pid, а не тихое игнорирование."""
    w = _mk_wizard([], stop_timeout=2.0)
    calls = w._test_calls
    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"ok": True, "running": True, "pid": 1, "percent": 50.0})
    w._steps[3]._p["stop_scan"] = lambda expect_pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1)
        or calls["stop_pids"].append(expect_pid)
        or {"ok": True})
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # первая остановка
    assert _wait_for(lambda: calls["stop"] == 1)
    w.next_button.click()  # повтор — переотправка, не игнор
    assert _wait_for(lambda: calls["stop"] == 2)
    assert calls["stop_pids"] == [1, 1]  # тот же expect-pid
    w.close()
    w.deleteLater()


def test_cancel_during_stop_wait_exits_thread():
    """Закрытие диалога в окне ожидания подтверждения — поток гасится."""
    w = _mk_wizard([], stop_timeout=30.0)
    calls = w._test_calls
    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"ok": True, "running": True, "pid": 1, "percent": 50.0})
    w._steps[3]._p["stop_scan"] = lambda _pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1) or {"ok": True})
    _go_to_run_step(w)
    run = w._steps[3]
    w.next_button.click()
    assert _wait_for(lambda: calls["stop"] == 1)
    w.close()
    assert _wait_for(lambda: not run._thread.is_alive()), \
        "ожидание подтверждения должно прерваться при закрытии"
    w.deleteLater()


def test_cancel_during_start_scan_stops_orphan():
    """Закрытие ДО подтверждения старта — неосознанное (окно авторизации
    могло остаться): worker гасит сироту stop'ом с expect-pid."""
    w = _mk_wizard([])
    calls = w._test_calls
    run = w._steps[3]

    def _start():
        calls["start"] += 1
        run.cancel()                # «закрытие» во время pkexec
        return {"ok": True, "pid": 1}

    w._steps[3]._p["start_scan"] = _start
    w._steps[3]._p["status_scan"] = lambda: {
        "ok": True, "running": True, "pid": 1}
    _go_to_run_step(w)
    assert _wait_for(lambda: calls["stop"] == 1)
    assert calls["stop_pids"] == [1]
    w.close()
    w.deleteLater()


def test_cancel_during_start_scan_retries_once_on_auth_denied():
    """Отказ авторизации при гашении сироты — ровно один повтор,
    затем молчаливый выход без навязчивых диалогов."""
    w = _mk_wizard([])
    calls = w._test_calls
    run = w._steps[3]

    def _start():
        calls["start"] += 1
        run.cancel()
        return {"ok": True, "pid": 1}

    w._steps[3]._p["start_scan"] = _start
    w._steps[3]._p["stop_scan"] = lambda _pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1)
        or {"error": "helper_auth_denied"})
    _go_to_run_step(w)
    assert _wait_for(
        lambda: run._thread is None or not run._thread.is_alive())
    assert calls["stop"] == 2, "ожидался ровно один повтор"
    w.close()
    w.deleteLater()


def test_cancel_after_confirmed_start_keeps_run():
    """Закрытие ПОСЛЕ подтверждённого старта — проверка продолжается:
    опрос гасится, но stop не отправляется."""
    w = _mk_wizard([])
    calls = w._test_calls
    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"ok": True, "running": True, "pid": 1, "percent": 50.0})
    w._steps[3]._p["stop_scan"] = lambda _pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1) or {"ok": True})
    _go_to_run_step(w)
    run = w._steps[3]
    assert _wait_for(lambda: calls["status"] > 0)  # старт подтверждён
    w.close()
    assert _wait_for(lambda: not run._thread.is_alive())
    assert calls["stop"] == 0, \
        "закрытие после подтверждённого старта не останавливает проверку"
    w.deleteLater()


def test_finish_tolerates_dead_wizard_runtimeerror():
    """C++-объект мастера удалён до _finish — RuntimeError проглатывается."""
    w = _mk_wizard([])
    run = w._steps[3]

    class _DeadSignal:
        def emit(self):
            raise RuntimeError("wrapped C/C++ object has been deleted")

    class _DeadWizard:
        run_finished = _DeadSignal()

    run._wizard = _DeadWizard()
    run._finish()  # must not raise
    w.close()
    w.deleteLater()


def test_no_stop_when_own_pid_unknown():
    """start_scan не вернул pid — без expect-pid слепой stop не отправляем."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls
    w._steps[3]._p["start_scan"] = lambda: {"ok": True}  # pid нет
    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"ok": True, "running": True, "percent": 50.0})
    w._steps[3]._p["stop_scan"] = lambda _pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1) or {"ok": True})
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()  # «Остановить»
    assert _wait_for(lambda: w.step_index == 4)
    assert calls["stop"] == 0, "без своего pid слепой stop не отправляем"
    w.close()
    w.deleteLater()


def test_wait_loop_exits_on_foreign_pid():
    """В окне ожидания подтверждения чужой pid — выход «прервана», а не
    сжигание всего таймаута."""
    w = _mk_wizard([], stop_timeout=30.0)
    calls = w._test_calls

    def _status():
        calls["status"] += 1
        pid = 999 if calls["stop"] else 1   # после stop — чужая сессия
        return {"ok": True, "running": True, "pid": pid, "percent": 50.0}

    w._steps[3]._p["status_scan"] = _status
    w._steps[3]._p["stop_scan"] = lambda _pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1) or {"ok": True})
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()
    assert _wait_for(lambda: w.step_index == 4, timeout=5.0), \
        "выход должен быть по foreign-pid, а не по таймауту"
    assert w._steps[3].result.get("note") == "stale_session"
    w.close()
    w.deleteLater()


def test_click_in_timeout_gap_is_not_lost():
    """Клик «Остановить» в зазоре между истечением таймаута и сбросом
    флага — не теряется: повторная отправка идёт."""
    w = _mk_wizard([], stop_timeout=0.3)
    calls = w._test_calls
    run = w._steps[3]
    w._steps[3]._p["status_scan"] = lambda: (
        calls.__setitem__("status", calls["status"] + 1)
        or {"ok": True, "running": True, "pid": 1, "percent": 50.0})
    w._steps[3]._p["stop_scan"] = lambda _pid=None: (
        calls.__setitem__("stop", calls["stop"] + 1) or {"ok": True})
    _go_to_run_step(w)
    QApplication.processEvents()
    w.next_button.click()
    assert _wait_for(lambda: calls["stop"] == 1)

    import threading
    real_clear = threading.Event.clear
    bumped = []

    def spy_clear(self):
        if self is run._stop and not bumped:
            bumped.append(1)
            run._stop_req += 1   # «клик» в зазоре перед сбросом флага
            run._stop.set()
        return real_clear(self)

    import unittest.mock as _um
    with _um.patch.object(threading.Event, "clear", spy_clear):
        assert _wait_for(lambda: calls["stop"] >= 2), \
            "клик в зазоре перед clear() не должен теряться"
    w.close()
    w.deleteLater()


def test_result_warns_when_import_pending():
    """import_pending в итоге — предупреждение, а не тихая потеря блоков."""
    w = _mk_wizard([])
    result = w._steps[4]
    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 2})
    base = result._box_host.count()
    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 2, "import_pending": True})
    assert result._box_host.count() > base, "ожидалось предупреждение"
    w.close()
    w.deleteLater()


def test_result_explains_import_failed():
    """import_failed при старте — понятное объяснение, а не голый код."""
    w = _mk_wizard([])
    result = w._steps[4]
    result.fill({"ok": False, "error": "import_failed"})
    body = result.body.text().lower()
    assert "очист" in body or "сохран" in body
    assert "import_failed" not in body  # не голый код ошибки
    w.close()
    w.deleteLater()


def _box_texts(step) -> str:
    """Весь видимый текст risk-box'ов на странице итога."""
    parts = []
    for i in range(step._box_host.count()):
        w = step._box_host.itemAt(i).widget()
        if w is not None:
            parts.extend(lab.text() for lab in w.findChildren(QLabel))
    return "\n".join(parts)


def test_result_pending_does_not_claim_imported():
    """import_pending: нельзя одновременно говорить «уже записаны на
    карту» и «пока не записан» — первое утверждение подавляется."""
    w = _mk_wizard([])
    result = w._steps[4]
    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 2, "import_pending": True})
    assert "уже записаны" not in _box_texts(result)
    assert "уже записаны" not in result.body.text()
    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 2})
    assert "уже записаны" in _box_texts(result)  # без pending — честно
    w.close()
    w.deleteLater()


def test_clear_button_shown_on_pending_and_calls_provider():
    """import_pending → кнопка «Очистить состояние проверки» → confirm →
    вызов clear_scan → кнопка скрыта, итог обновлён."""
    cleared = []
    w = _mk_wizard([], clear_scan=lambda: cleared.append(1) or {"ok": True})
    result = w._steps[4]
    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 2, "import_pending": True})
    assert not result.clear_button.isHidden()
    result._confirm_clear = lambda: True
    result.clear_button.click()
    assert cleared == [1]
    assert result.clear_button.isHidden()
    assert "очищено" in _box_texts(result).lower()
    w.close()
    w.deleteLater()


def test_clear_button_shown_on_import_failed():
    """Вечный import_failed при старте — кнопка очистки доступна."""
    cleared = []
    w = _mk_wizard([], clear_scan=lambda: cleared.append(1) or {"ok": True})
    result = w._steps[4]
    result.fill({"ok": False, "error": "import_failed"})
    assert not result.clear_button.isHidden()
    result._confirm_clear = lambda: True
    result.clear_button.click()
    assert cleared == [1]
    w.close()
    w.deleteLater()


def test_clear_button_respects_declined_confirm():
    """Отказ в confirm-диалоге — clear_scan не вызывается."""
    cleared = []
    w = _mk_wizard([], clear_scan=lambda: cleared.append(1) or {"ok": True})
    result = w._steps[4]
    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 1, "import_pending": True})
    result._confirm_clear = lambda: False
    result.clear_button.click()
    assert cleared == []
    w.close()
    w.deleteLater()


def test_clear_button_hidden_without_clearable_state():
    """Обычный успешный итог — кнопки очистки нет."""
    w = _mk_wizard([], clear_scan=lambda: {"ok": True})
    result = w._steps[4]
    result.fill({"ok": True, "running": False, "note": "finished",
                 "exit_code": 0, "bad_blocks": 0})
    assert result.clear_button.isHidden()
    w.close()
    w.deleteLater()


def test_manual_off_before_start_refuses_scan():
    """manual_ok перепроверяется перед start_scan: режим, выключенный после
    precheck, не даёт запустить запись на диск."""
    holder = {}

    def _manual():
        w = holder.get("w")
        # precheck пропускает (step_index<3), рабочий поток — нет
        return w is None or w.step_index < 3

    w = _mk_wizard([], manual_ok=_manual)
    holder["w"] = w
    _go_to_run_step(w)
    step = w._steps[3]
    if step._thread is not None:
        step._thread.join(timeout=6)
    QApplication.processEvents()
    assert w._test_calls["start"] == 0
    assert step.result.get("error") == "manual_mode_off"
    w.deleteLater()


def test_foreign_terminal_result_not_adopted():
    """A завершилась → B успела пройти до следующего опроса A: терминальный
    статус с чужим pid не должен стать результатом мастера A."""
    state = {"running": True}

    def _status():
        # Сессию занял другой прогон (pid=999) и он уже завершился.
        return {"ok": True, "running": False, "note": "finished",
                "exit_code": 0, "bad_blocks": 5, "pid": 999}

    w = _mk_wizard([], status_scan=_status)
    step = w._steps[3]
    step._run_pid = 111
    st = _status()
    assert step._is_foreign_terminal(st) is True
    # Тот же статус без pid (старый формат) — принимаем как свой.
    assert step._is_foreign_terminal({k: v for k, v in st.items()
                                      if k != "pid"}) is False
    w.deleteLater()
