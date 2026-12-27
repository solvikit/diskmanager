"""tests/test_full_check_runner.py — машина состояний FullCheckRunner (F1).

Покрытие (по docs/FULL_CHECK_PLAN.md, разделы 6.1–6.3, 6.6):
  - start(keys): выбранные PENDING -> выполняются по порядку -> FINISHED;
  - невыбранный шаг -> SKIPPED, start() у него не вызывается;
  - pause() по pause_mode: "between" -> PAUSING->PAUSED, "resume" -> PAUSED,
    "restart" -> PENDING + progress=0;
  - resume() из PAUSED -> RUNNING, шаг "resume" стартует заново;
  - stop() -> cancel() текущего, остальные SKIPPED, verdict "incomplete";
  - start_only(key): запускается только он;
  - исключение в poll -> шаг ERROR, прогон продолжается;
  - неверные события возвращают False и не меняют состояние;
  - on_changed зовётся на каждый переход шага;
  - verdict(): ok / attention / problem / incomplete, поправка на риск прогноза.
"""

from __future__ import annotations

from core.full_check import (
    FullCheckRunner,
    RunState,
    StepContext,
    StepStatus,
)
from core.i18n import _


class FakeStep:
    """Шаг-заглушка: завершается после polls_to_finish вызовов poll()."""

    def __init__(self, key, pause_mode="between", polls_to_finish=1,
                 result_status=StepStatus.OK, log=None):
        self.key = key
        self.pause_mode = pause_mode
        self.polls_to_finish = polls_to_finish
        self.result_status = result_status
        self._log = log
        self.started = 0
        self.polled = 0
        self.paused = 0
        self.cancelled = 0
        self.fail_in_poll = False
        self.fail_in_pause = False

    def _note(self, what):
        if self._log is not None:
            self._log.append((what, self.key))

    def start(self, ctx, state):
        self.started += 1
        self._note("start")

    def poll(self, ctx, state):
        self.polled += 1
        if self.fail_in_poll:
            raise RuntimeError("boom")
        state.progress = min(100, int(self.polled / self.polls_to_finish * 100))
        if self.polled >= self.polls_to_finish:
            state.status = self.result_status
            state.summary = "готово"

    def pause(self, ctx, state):
        self.paused += 1
        if self.fail_in_pause:
            raise RuntimeError("pause boom")
        self._note("pause")

    def cancel(self, ctx, state):
        self.cancelled += 1
        self._note("cancel")


def make_ctx():
    return StepContext(
        device="/dev/sda",
        serial="SN1",
        snap=None,
        run_async=lambda fn, cb: cb(fn()),
        now=lambda: 1000.0,
    )


def make_runner(steps, **kwargs):
    return FullCheckRunner(list(steps), make_ctx(), **kwargs)


def run_ticks(runner, n=20):
    for _ in range(n):
        runner.tick()


# ---------------------------------------------------------------------------
# start / базовый прогон
# ---------------------------------------------------------------------------

class TestStart:
    def test_start_runs_selected_in_order_and_finishes(self):
        log = []
        a = FakeStep("a", log=log)
        b = FakeStep("b", log=log)
        r = make_runner([a, b])
        assert r.start(["a", "b"]) is True
        assert r.state == RunState.RUNNING
        assert a.started == 1                     # первый шаг стартует сразу
        run_ticks(r)
        assert r.state == RunState.FINISHED
        assert r.states["a"].status == StepStatus.OK
        assert r.states["b"].status == StepStatus.OK
        starts = [key for what, key in log if what == "start"]
        assert starts == ["a", "b"]

    def test_unselected_step_is_skipped_and_never_started(self):
        a = FakeStep("a")
        b = FakeStep("b")
        c = FakeStep("c")
        r = make_runner([a, b, c])
        r.start(["a", "b"])
        run_ticks(r)
        assert r.state == RunState.FINISHED
        assert r.states["c"].status == StepStatus.SKIPPED
        assert c.started == 0
        assert c.polled == 0

    def test_start_only_runs_just_that_step(self):
        a = FakeStep("a")
        b = FakeStep("b")
        c = FakeStep("c")
        r = make_runner([a, b, c])
        assert r.start_only("b") is True
        run_ticks(r)
        assert r.state == RunState.FINISHED
        assert b.started == 1
        assert a.started == 0
        assert c.started == 0
        assert r.states["b"].status == StepStatus.OK

    def test_start_only_unknown_key_returns_false(self):
        r = make_runner([FakeStep("a")])
        assert r.start_only("zzz") is False
        assert r.state == RunState.IDLE


# ---------------------------------------------------------------------------
# pause / resume
# ---------------------------------------------------------------------------

class TestPauseResume:
    def test_pause_between_waits_for_step_end(self):
        a = FakeStep("a", pause_mode="between", polls_to_finish=2)
        b = FakeStep("b")
        r = make_runner([a, b])
        r.start(["a", "b"])
        r.tick()                                # a.polled == 1, ещё RUNNING
        assert r.pause() is True
        assert r.state == RunState.PAUSING
        r.tick()                                # a завершается -> PAUSED
        assert r.state == RunState.PAUSED
        assert r.states["a"].status == StepStatus.OK
        assert b.started == 0                   # следующий не стартовал
        assert r.resume() is True
        assert r.state == RunState.RUNNING
        run_ticks(r)
        assert b.started == 1
        assert r.state == RunState.FINISHED

    def test_pause_resume_mode_pauses_step_and_restarts(self):
        a = FakeStep("a", pause_mode="resume", polls_to_finish=2)
        r = make_runner([a])
        r.start(["a"])
        r.tick()
        assert r.pause() is True
        assert a.paused == 1
        assert r.state == RunState.PAUSED
        assert r.states["a"].status == StepStatus.PAUSED
        run_ticks(r)                            # в PAUSED тики ничего не делают
        assert a.polled == 1
        assert r.resume() is True
        assert a.started == 2                   # start() вызван снова
        assert r.states["a"].status == StepStatus.RUNNING
        run_ticks(r)
        assert r.state == RunState.FINISHED

    def test_pause_restart_mode_resets_step(self):
        a = FakeStep("a", pause_mode="restart", polls_to_finish=2)
        b = FakeStep("b")
        r = make_runner([a, b])
        r.start(["a", "b"])
        r.tick()
        assert r.pause() is True
        assert a.paused == 1
        assert r.state == RunState.PAUSED
        st = r.states["a"]
        assert st.status == StepStatus.PENDING
        assert st.progress == 0
        assert r.resume() is True
        run_ticks(r)
        assert a.started == 2                   # начался заново
        assert r.state == RunState.FINISHED

    def test_pause_without_running_step_pauses_immediately(self):
        a = FakeStep("a")
        r = make_runner([a])
        r.start(["a"])
        r.states["a"].status = StepStatus.OK    # шаг завершился, текущего нет
        assert r.pause() is True
        assert r.state == RunState.PAUSED


# ---------------------------------------------------------------------------
# stop
# ---------------------------------------------------------------------------

class TestStop:
    def test_stop_cancels_current_and_skips_pending(self):
        a = FakeStep("a", polls_to_finish=5)
        b = FakeStep("b")
        c = FakeStep("c")
        r = make_runner([a, b, c])
        r.start(["a", "b", "c"])
        r.tick()
        assert r.stop() is True
        assert a.cancelled == 1
        assert r.state == RunState.STOPPED
        assert r.states["b"].status == StepStatus.SKIPPED
        assert r.states["c"].status == StepStatus.SKIPPED
        assert r.states["a"].status == StepStatus.SKIPPED
        assert r.verdict() == "incomplete"

    def test_stop_from_paused_cancels_paused_step(self):
        a = FakeStep("a", pause_mode="resume", polls_to_finish=5)
        b = FakeStep("b")
        r = make_runner([a, b])
        r.start(["a", "b"])
        r.tick()
        r.pause()
        assert r.state == RunState.PAUSED
        assert r.stop() is True
        assert a.cancelled == 1
        assert r.states["a"].status == StepStatus.SKIPPED
        assert r.states["b"].status == StepStatus.SKIPPED
        assert r.state == RunState.STOPPED
        assert r.verdict() == "incomplete"


# ---------------------------------------------------------------------------
# ошибки шагов
# ---------------------------------------------------------------------------

class TestStepFailure:
    def test_poll_exception_marks_error_and_continues(self):
        a = FakeStep("a")
        a.fail_in_poll = True
        b = FakeStep("b")
        r = make_runner([a, b])
        r.start(["a", "b"])
        r.tick()
        assert r.states["a"].status == StepStatus.ERROR
        assert r.states["a"].summary == _("Не удалось выполнить")
        assert b.started == 1                   # прогон продолжается
        run_ticks(r)
        assert r.state == RunState.FINISHED
        assert r.verdict() == "incomplete"

    def test_start_exception_marks_error_and_continues(self):
        class BadStart(FakeStep):
            def start(self, ctx, state):
                raise RuntimeError("no rights")

        a = BadStart("a")
        b = FakeStep("b")
        r = make_runner([a, b])
        r.start(["a", "b"])
        assert r.states["a"].status == StepStatus.ERROR
        run_ticks(r)
        assert b.started == 1
        assert r.state == RunState.FINISHED


# ---------------------------------------------------------------------------
# неверные события
# ---------------------------------------------------------------------------

class TestInvalidEvents:
    def test_invalid_events_return_false(self):
        a = FakeStep("a", polls_to_finish=3)
        r = make_runner([a])
        assert r.resume() is False              # IDLE
        assert r.pause() is False               # IDLE
        assert r.stop() is False                # IDLE
        assert r.reset() is False               # IDLE
        r.start(["a"])
        assert r.resume() is False              # RUNNING
        assert r.start(["a"]) is False          # RUNNING
        assert r.start_only("a") is False       # RUNNING
        assert r.reset() is False               # RUNNING
        assert r.state == RunState.RUNNING
        r.pause()
        assert r.pause() is False               # уже PAUSING
        r.stop()
        assert r.stop() is False                # STOPPED
        assert r.start(["a"]) is False          # STOPPED
        assert r.resume() is False              # STOPPED
        assert r.state == RunState.STOPPED

    def test_reset_after_finish_returns_to_idle(self):
        a = FakeStep("a")
        r = make_runner([a])
        r.start(["a"])
        run_ticks(r)
        assert r.state == RunState.FINISHED
        assert r.reset() is True
        assert r.state == RunState.IDLE
        assert r.states["a"].status == StepStatus.PENDING
        assert r.states["a"].summary == ""
        assert r.start(["a"]) is True           # можно прогнать ещё раз


# ---------------------------------------------------------------------------
# on_changed
# ---------------------------------------------------------------------------

class TestOnChanged:
    def test_on_changed_fires_on_each_transition(self):
        events = []
        a = FakeStep("a")
        b = FakeStep("b")
        r = make_runner([a, b], on_changed=events.append)
        r.start(["a", "b"])
        run_ticks(r, n=5)
        # переходы: state->RUNNING, a->RUNNING, a->OK, b->RUNNING, b->OK, ->FINISHED
        assert events == [None, "a", "a", "b", "b", None]

    def test_on_changed_none_when_absent(self):
        r = make_runner([FakeStep("a")])        # без колбэка — не падает
        r.start(["a"])
        run_ticks(r)
        assert r.state == RunState.FINISHED


# ---------------------------------------------------------------------------
# verdict
# ---------------------------------------------------------------------------

class TestVerdict:
    def test_all_ok_gives_ok(self):
        r = make_runner([FakeStep("a"), FakeStep("b")])
        r.start(["a", "b"])
        run_ticks(r)
        assert r.verdict() == "ok"

    def test_warn_gives_attention(self):
        r = make_runner([FakeStep("a"), FakeStep("b", result_status=StepStatus.WARN)])
        r.start(["a", "b"])
        run_ticks(r)
        assert r.verdict() == "attention"

    def test_fail_gives_problem(self):
        r = make_runner([FakeStep("a", result_status=StepStatus.WARN),
                         FakeStep("b", result_status=StepStatus.FAIL)])
        r.start(["a", "b"])
        run_ticks(r)
        assert r.verdict() == "problem"

    def test_error_gives_incomplete(self):
        a = FakeStep("a")
        a.fail_in_poll = True
        r = make_runner([a, FakeStep("b")])
        r.start(["a", "b"])
        run_ticks(r)
        assert r.verdict() == "incomplete"

    def test_high_prognosis_risk_turns_ok_into_attention(self):
        class ProgStep(FakeStep):
            def poll(self, ctx, state):
                super().poll(ctx, state)
                if state.status == StepStatus.OK:
                    state.metrics["risk"] = "High"

        r = make_runner([FakeStep("a"), ProgStep("prognosis")])
        r.start(["a", "prognosis"])
        run_ticks(r)
        assert r.verdict() == "attention"

    def test_skipped_and_unavailable_not_counted(self):
        a = FakeStep("a")
        b = FakeStep("b")
        r = make_runner([a, b])
        r.states["b"].status = StepStatus.UNAVAILABLE
        r.start(["a"])
        run_ticks(r)
        assert r.verdict() == "ok"
        assert r.states["b"].status == StepStatus.UNAVAILABLE


# ---------------------------------------------------------------------------
# регрессии ревью этапа 2: verdict/PAUSING/pause-failure
# ---------------------------------------------------------------------------

class TestVerdictPriority:
    def test_fail_beats_error_incomplete(self):
        """Шаг FAIL + шаг ERROR → «problem», а не «incomplete»."""
        a = FakeStep("a", result_status=StepStatus.FAIL)
        b = FakeStep("b")
        b.fail_in_poll = True                        # poll бросает → ERROR
        r = make_runner([a, b])
        r.start(["a", "b"])
        run_ticks(r)
        assert r.states["b"].status == StepStatus.ERROR
        assert r.verdict() == "problem"

    def test_fail_beats_stopped_incomplete(self):
        """Завершённый FAIL + ранняя остановка → «problem»."""
        a = FakeStep("a", result_status=StepStatus.FAIL)
        b = FakeStep("b", polls_to_finish=100)       # долгий — успеем остановить
        r = make_runner([a, b])
        r.start(["a", "b"])
        run_ticks(r, 5)                              # a закончился FAIL
        r.stop()
        assert r._stopped_by_user
        assert r.verdict() == "problem"


class TestPausingLastStep:
    def test_pause_between_on_last_step_finishes_run(self):
        """Пауза на последнем шаге: после конца шага — FINISHED, а не PAUSED."""
        a = FakeStep("a", pause_mode="between", polls_to_finish=2)
        r = make_runner([a])
        r.start(["a"])
        r.tick()                                     # poll 1/2
        assert r.pause() is True
        assert r.state == RunState.PAUSING
        run_ticks(r, 5)                              # шаг завершился, pending нет
        assert r.state == RunState.FINISHED


class TestPauseFailure:
    def test_failed_pause_keeps_step_running(self):
        """Исключение в step.pause() → шаг остаётся RUNNING, прогон не на паузе."""
        a = FakeStep("a", pause_mode="resume", polls_to_finish=100)
        a.fail_in_pause = True
        r = make_runner([a])
        r.start(["a"])
        r.tick()
        assert r.pause() is True
        assert r.state == RunState.RUNNING
        assert r.states["a"].status == StepStatus.RUNNING
        assert r.states["a"].summary


# ---------------------------------------------------------------------------
# F11: итог прогона в историю (record_result)
# ---------------------------------------------------------------------------

class TestRecordResult:
    """FINISHED/STOPPED → record_check один раз с metrics по 5.3."""

    def test_finished_records_once(self):
        from core.full_check import record_result
        calls = []
        r = make_runner([FakeStep("a"), FakeStep("b")],
                        record=lambda *a, **k: calls.append((a, k)) or True)
        r.start(["a", "b"])
        run_ticks(r)
        assert r.state == RunState.FINISHED
        assert len(calls) == 1
        args, kw = calls[0]
        assert args[0] == "/dev/sda"
        assert args[1] == "full_check"
        assert args[2] == "passed"              # все OK → verdict ok → passed
        steps = kw["metrics"]["steps"]
        assert steps["a"]["status"] == "ok"
        assert steps["a"]["summary"] == "готово"
        assert kw["metrics"]["verdict"] == "ok"
        assert kw["metrics"]["stopped_by_user"] is False
        assert "duration_s" in kw["metrics"]

    def test_stopped_records_aborted(self):
        calls = []
        r = make_runner([FakeStep("a", polls_to_finish=100)],
                        record=lambda *a, **k: calls.append((a, k)) or True)
        r.start(["a"])
        r.tick()
        assert r.stop() is True
        assert r.state == RunState.STOPPED
        assert len(calls) == 1
        args, kw = calls[0]
        assert args[2] == "aborted"
        assert kw["metrics"]["stopped_by_user"] is True
        assert kw["metrics"]["verdict"] == "incomplete"

    def test_problem_maps_to_failed(self):
        calls = []
        r = make_runner([FakeStep("a", result_status=StepStatus.FAIL)],
                        record=lambda *a, **k: calls.append((a, k)) or True)
        r.start(["a"])
        run_ticks(r)
        assert calls[0][0][2] == "failed"
        assert calls[0][1]["metrics"]["verdict"] == "problem"

    def test_attention_maps_to_warning(self):
        calls = []
        r = make_runner([FakeStep("a", result_status=StepStatus.WARN)],
                        record=lambda *a, **k: calls.append((a, k)) or True)
        r.start(["a"])
        run_ticks(r)
        assert calls[0][0][2] == "warning"

    def test_no_record_callback_is_silent(self):
        """runner без record — прогон работает, записи нет и ошибок нет."""
        r = make_runner([FakeStep("a")])
        r.start(["a"])
        run_ticks(r)
        assert r.state == RunState.FINISHED

    def test_record_exception_does_not_break_runner(self):
        def boom(*a, **k):
            raise RuntimeError("db down")
        r = make_runner([FakeStep("a")], record=boom)
        r.start(["a"])
        run_ticks(r)
        assert r.state == RunState.FINISHED

    def test_record_result_defaults_to_record_check(self):
        """record=None → ленивый импорт core.check_recorder.record_check."""
        from core.full_check import record_result
        calls = []
        r = make_runner([FakeStep("a")])
        r.start(["a"])
        run_ticks(r)
        import core.check_recorder as cr
        orig = cr.record_check
        cr.record_check = lambda *a, **k: calls.append((a, k)) or True
        try:
            ok = record_result(r)
        finally:
            cr.record_check = orig
        assert ok is True
        assert calls[0][0][1] == "full_check"

    def test_start_only_does_not_record(self):
        """«Только этот» шаг — не полная проверка: записи нет (ревью #3)."""
        calls = []
        r = make_runner([FakeStep("a"), FakeStep("b")],
                        record=lambda *a, **k: calls.append((a, k)) or True)
        r.start_only("b")
        run_ticks(r)
        assert r.state == RunState.FINISHED
        assert calls == []
        # а обычный прогон после этого — пишет
        assert r.reset() is True
        r.start(["a"])
        run_ticks(r)
        assert len(calls) == 1
