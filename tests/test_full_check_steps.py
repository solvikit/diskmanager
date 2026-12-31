"""tests/test_full_check_steps.py — лёгкие шаги полной проверки (F4).

По docs/FULL_CHECK_PLAN.md, F4: на каждый шаг — успех, предупреждение/провал,
ошибка зависимости. Для SelftestStep — ещё прогресс, предохранитель по
времени и abort на pause/cancel. Все зависимости подменяются; run_async
синхронный, время — фейковые часы.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core.full_check import StepContext, StepState, StepStatus
from core.full_check_steps import (
    ErrorLogStep,
    KernelLogStep,
    LatencyStep,
    PrognosisStep,
    SelftestStep,
    SmartStep,
)
from core.io_latency import LatencyResult


class Clock:
    """Управляемое ctx.now()."""

    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def make_ctx(snap=None, clock=None):
    return StepContext(
        device="/dev/sda",
        serial="SN1",
        snap=snap,
        run_async=lambda fn, cb: cb(fn()),   # синхронно — как в тестах раннера
        now=clock or Clock(),
    )


def make_state(key="x"):
    """Состояние шага в момент start()/poll() — раннер уже поставил RUNNING."""
    return StepState(key=key, status=StepStatus.RUNNING)


def snap(health="Good", ts=100.0, error_log=None, path="/dev/sda"):
    return SimpleNamespace(
        path=path, health_status=health, last_updated_ts=ts,
        error_log=error_log, serial="SN1", model="M",
    )


# ---------------------------------------------------------------------------
# SmartStep
# ---------------------------------------------------------------------------

class TestSmartStep:
    def test_ok_when_fresh_good(self):
        s = snap("Good", ts=100.0)
        step = SmartStep(refresh=lambda: setattr(s, "last_updated_ts", 200.0),
                         get_snap=lambda: s)
        ctx, st = make_ctx(), make_state("smart")
        step.start(ctx, st)
        step.poll(ctx, st)
        assert st.status == StepStatus.OK
        assert st.metrics["health"] == "Good"
        assert st.progress == 100

    def test_waits_until_ts_newer(self):
        s = snap("Caution", ts=100.0)
        refreshed = {"done": False}

        def refresh():
            refreshed["done"] = True

        clock = Clock()
        step = SmartStep(refresh=refresh, get_snap=lambda: s)
        ctx, st = make_ctx(clock=clock), make_state("smart")
        step.start(ctx, st)
        step.poll(ctx, st)                       # ts не изменился — ещё ждёт
        assert st.status == StepStatus.RUNNING or st.status == StepStatus.PENDING
        s.last_updated_ts = 150.0
        step.poll(ctx, st)
        assert st.status == StepStatus.WARN       # Caution → WARN
        assert refreshed["done"]

    def test_fail_on_bad_and_failed(self):
        for health in ("Bad", "Failed"):
            s = snap(health, ts=100.0)
            step = SmartStep(refresh=lambda: None, get_snap=lambda: s)
            ctx, st = make_ctx(), make_state("smart")
            step.start(ctx, st)
            s.last_updated_ts = 200.0
            step.poll(ctx, st)
            assert st.status == StepStatus.FAIL
            assert st.metrics["health"] == health

    def test_controller_fault_warns_about_cable(self):
        s = snap("ControllerFault", ts=100.0)
        step = SmartStep(refresh=lambda: None, get_snap=lambda: s)
        ctx, st = make_ctx(), make_state("smart")
        step.start(ctx, st)
        s.last_updated_ts = 200.0
        step.poll(ctx, st)
        assert st.status == StepStatus.WARN
        assert "кабел" in st.summary or "порт" in st.summary

    def test_timeout_warns_stale(self):
        """Монитор не обновил снимок за 60 с — берём что есть, WARN."""
        s = snap("Good", ts=100.0)
        clock = Clock()
        step = SmartStep(refresh=lambda: None, get_snap=lambda: s)
        ctx, st = make_ctx(clock=clock), make_state("smart")
        step.start(ctx, st)
        clock.advance(30)
        step.poll(ctx, st)
        assert st.status != StepStatus.WARN      # ещё ждём
        clock.advance(31)                        # 61 c — таймаут
        step.poll(ctx, st)
        assert st.status == StepStatus.WARN
        assert st.summary                        # «данные старые»

    def test_refresh_exception_propagates(self):
        """Ошибка зависимости: refresh падает — раннер поймает -> ERROR."""
        def bad_refresh():
            raise RuntimeError("monitor dead")

        step = SmartStep(refresh=bad_refresh,
                         get_snap=lambda: snap("Good"))
        with pytest.raises(RuntimeError):
            step.start(make_ctx(), make_state("smart"))


# ---------------------------------------------------------------------------
# ErrorLogStep
# ---------------------------------------------------------------------------

class TestErrorLogStep:
    def test_ok_when_no_errors(self):
        s = snap(error_log={"count": 0, "entries": []})
        step = ErrorLogStep(error_events=lambda dev: [])
        ctx, st = make_ctx(snap=s), make_state("error_log")
        step.start(ctx, st)
        assert st.status == StepStatus.OK
        assert st.metrics["count"] == 0

    def test_warn_when_count_or_entries(self):
        s = snap(error_log={"count": 3,
                            "entries": [{"error_number": 1}] * 3})
        step = ErrorLogStep(error_events=lambda dev: [])
        ctx, st = make_ctx(snap=s), make_state("error_log")
        step.start(ctx, st)
        assert st.status == StepStatus.WARN
        assert st.metrics["count"] == 3

    def test_warn_from_history_events(self):
        """error_log пуст, но в истории есть записи."""
        s = snap(error_log=None)
        step = ErrorLogStep(error_events=lambda dev: [{"x": 1}, {"x": 2}])
        ctx, st = make_ctx(snap=s), make_state("error_log")
        step.start(ctx, st)
        assert st.status == StepStatus.WARN
        assert st.metrics["count"] == 2

    def test_error_events_exception_propagates(self):
        def bad(dev):
            raise RuntimeError("db gone")

        step = ErrorLogStep(error_events=bad)
        with pytest.raises(RuntimeError):
            step.start(make_ctx(snap=snap()), make_state("error_log"))


# ---------------------------------------------------------------------------
# KernelLogStep
# ---------------------------------------------------------------------------

class TestKernelLogStep:
    def test_ok_when_empty(self):
        step = KernelLogStep(collect=lambda dev: [])
        ctx, st = make_ctx(), make_state("kernel_log")
        step.start(ctx, st)
        assert st.status == StepStatus.OK
        assert st.metrics["lines"] == 0

    def test_warn_with_first_line_in_summary(self):
        long_line = "ata1.00: error " + "x" * 200
        step = KernelLogStep(collect=lambda dev: [long_line, "second"])
        ctx, st = make_ctx(), make_state("kernel_log")
        step.start(ctx, st)
        assert st.status == StepStatus.WARN
        assert st.metrics["lines"] == 2
        assert st.summary == long_line[:80]

    def test_collect_exception_is_error(self):
        def bad(dev):
            raise RuntimeError("journalctl dead")

        step = KernelLogStep(collect=bad)
        ctx, st = make_ctx(), make_state("kernel_log")
        step.start(ctx, st)
        assert st.status == StepStatus.ERROR


# ---------------------------------------------------------------------------
# LatencyStep
# ---------------------------------------------------------------------------

class TestLatencyStep:
    def _step(self, res):
        return LatencyStep(measure=lambda dev, sampler, interval_s: res,
                           sampler=object())

    def test_fast_is_ok(self):
        step = self._step(LatencyResult("fast", 3.5, False))
        ctx, st = make_ctx(), make_state("latency")
        step.start(ctx, st)
        assert st.status == StepStatus.OK
        assert st.metrics["verdict"] == "fast"
        assert st.metrics["await_ms"] == 3.5

    def test_slow_is_warn(self):
        step = self._step(LatencyResult("slow", 250.0, True))
        ctx, st = make_ctx(), make_state("latency")
        step.start(ctx, st)
        assert st.status == StepStatus.WARN
        assert st.metrics["verdict"] == "slow"

    def test_unknown_is_ok_with_note(self):
        step = self._step(LatencyResult("unknown", None, None))
        ctx, st = make_ctx(), make_state("latency")
        step.start(ctx, st)
        assert st.status == StepStatus.OK
        assert st.metrics["verdict"] == "unknown"
        assert st.summary

    def test_measure_exception_is_error(self):
        def bad(dev, sampler, interval_s):
            raise RuntimeError("diskstats gone")

        step = LatencyStep(measure=bad, sampler=object())
        ctx, st = make_ctx(), make_state("latency")
        step.start(ctx, st)
        assert st.status == StepStatus.ERROR


# ---------------------------------------------------------------------------
# SelftestStep (short)
# ---------------------------------------------------------------------------

class SelftestEnv:
    """Подмена helper-вызовов самотеста."""

    def __init__(self):
        self.started = []
        self.status_calls = 0
        self.aborted = []
        self.next_status = {"ok": True, "running": True,
                            "percent_remaining": 100, "last_result": "",
                            "passed": None}
        self.start_result = {"ok": True, "error": None}

    def start_test(self, device, kind):
        self.started.append((device, kind))
        return self.start_result

    def status(self, device):
        self.status_calls += 1
        return dict(self.next_status)

    def abort(self, device):
        self.aborted.append(device)
        return {"ok": True}


class TestSelftestStep:
    def _step(self, env, kind="short", **kw):
        return SelftestStep(kind, start_test=env.start_test,
                            status=env.status, abort=env.abort, **kw)

    def test_passed_ok(self):
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        assert step.key == "selftest_short"
        assert step.pause_mode == "between"
        step.start(ctx, st)
        assert env.started == [("/dev/sda", "short")]
        assert st.status != StepStatus.ERROR
        clock.advance(10)
        step.poll(ctx, st)                       # running — тест точно идёт
        env.next_status = {"ok": True, "running": False,
                           "percent_remaining": 0,
                           "last_result": "Completed without error",
                           "passed": True}
        clock.advance(10)
        step.poll(ctx, st)
        assert st.status == StepStatus.OK
        assert st.progress == 100

    def test_failed_last_result_is_fail(self):
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        env.next_status = {"ok": True, "running": False,
                           "percent_remaining": 0,
                           "last_result": "self-test completed having "
                                          "the read element of the test failed",
                           "passed": False}
        clock.advance(10)
        step.poll(ctx, st)
        assert st.status == StepStatus.FAIL
        assert "failed" in st.summary
        assert st.metrics["last_result"]

    def test_progress_and_poll_interval(self):
        """Статус опрашивается раз в poll_interval_s; progress = 100 - rem."""
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env, poll_interval_s=10.0)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        step.poll(ctx, st)                        # 0 с — ещё рано
        assert env.status_calls == 0
        clock.advance(5)
        step.poll(ctx, st)                        # 5 с — рано
        assert env.status_calls == 0
        clock.advance(5)
        env.next_status["percent_remaining"] = 40
        step.poll(ctx, st)                        # 10 с — первый опрос
        assert env.status_calls == 1
        assert st.progress == 60
        assert st.status == StepStatus.RUNNING
        step.poll(ctx, st)                        # тот же тик — не дублируем
        assert env.status_calls == 1

    def test_start_error_is_no_access(self):
        env = SelftestEnv()
        env.start_result = {"error": "pkexec_not_found"}
        step = self._step(env)
        ctx, st = make_ctx(), make_state("selftest_short")
        step.start(ctx, st)
        assert st.status == StepStatus.ERROR
        assert "доступ" in st.summary
        assert st.metrics["error"] == "pkexec_not_found"

    def test_status_error_is_error(self):
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        env.next_status = {"error": "helper_timeout"}
        clock.advance(10)
        step.poll(ctx, st)
        assert st.status == StepStatus.ERROR

    def test_short_timeout_guard(self):
        """short дольше 15 мин -> ERROR «диск не ответил»."""
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        clock.advance(15 * 60 + 1)
        step.poll(ctx, st)
        assert st.status == StepStatus.ERROR
        assert "не ответил" in st.summary

    def test_long_timeout_is_estimate_x2(self):
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env, kind="long", estimated_s=300.0)
        assert step.key == "selftest_long"
        assert step.pause_mode == "restart"
        ctx, st = make_ctx(clock=clock), make_state("selftest_long")
        step.start(ctx, st)
        clock.advance(599)
        step.poll(ctx, st)                         # < 2×300 — ещё ждёт
        assert st.status == StepStatus.RUNNING
        clock.advance(2)
        step.poll(ctx, st)                         # > 600 — предохранитель
        assert st.status == StepStatus.ERROR

    def test_cancel_sends_abort(self):
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        step.cancel(ctx, st)
        assert env.aborted == ["/dev/sda"]
        step.cancel(ctx, st)                       # повторный — не шлём дважды
        assert env.aborted == ["/dev/sda"]

    def test_long_pause_sends_abort(self):
        """selftest_long (restart): pause -> abort (6.3)."""
        env = SelftestEnv()
        step = self._step(env, kind="long")
        ctx, st = make_ctx(), make_state("selftest_long")
        step.start(ctx, st)
        step.pause(ctx, st)
        assert env.aborted == ["/dev/sda"]

    def test_short_pause_is_noop(self):
        """selftest_short (between): pause раннером не вызывается; если всё
        же позвали — тест не трогаем."""
        env = SelftestEnv()
        step = self._step(env)
        ctx, st = make_ctx(), make_state("selftest_short")
        step.start(ctx, st)
        step.pause(ctx, st)
        assert env.aborted == []

    def test_passed_none_parses_last_result(self):
        """Без флага passed итог читается из last_result (старый smartmontools)."""
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        clock.advance(10)
        step.poll(ctx, st)                       # running — тест точно идёт
        env.next_status = {"ok": True, "running": False, "percent_remaining": 0,
                           "last_result": "The previous self-test routine "
                                          "completed without error",
                           "passed": None}
        clock.advance(10)
        step.poll(ctx, st)
        assert st.status == StepStatus.OK

    def test_passed_none_failure_text_is_fail(self):
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        env.next_status = {"ok": True, "running": False, "percent_remaining": 0,
                           "last_result": "Self-test completed having "
                                          "the read element of the test failed",
                           "passed": None}
        clock.advance(10)
        step.poll(ctx, st)
        assert st.status == StepStatus.FAIL

    def test_passed_none_empty_is_warn(self):
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        env.next_status = {"ok": True, "running": False, "percent_remaining": 0,
                           "last_result": "", "passed": None}
        clock.advance(10)
        step.poll(ctx, st)
        assert st.status == StepStatus.WARN


# ---------------------------------------------------------------------------
# PrognosisStep
# ---------------------------------------------------------------------------

class FakeHistory:
    def __init__(self):
        self.snap_calls = []
        self.appended = []

    def snapshots(self, device, limit=50):
        self.snap_calls.append((device, limit))
        return [{"timestamp": "2026-01-01"}]

    def append_prognosis(self, device, result):
        self.appended.append((device, result))


class TestPrognosisStep:
    def test_low_risk_ok_and_recorded(self):
        hist = FakeHistory()
        result = {"risk": "Low", "confidence": 80}
        step = PrognosisStep(history_store=hist,
                             compute=lambda snap, **kw: result)
        s = snap("Good", path="/dev/sda")
        ctx, st = make_ctx(snap=s), make_state("prognosis")
        step.start(ctx, st)
        assert st.status == StepStatus.OK
        assert st.metrics["risk"] == "Low"
        assert hist.snap_calls == [("/dev/sda", 50)]
        assert hist.appended == [("/dev/sda", result)]

    def test_moderate_warn_high_critical_fail(self):
        for risk, expected in (("Moderate", StepStatus.WARN),
                               ("High", StepStatus.FAIL),
                               ("Critical", StepStatus.FAIL),
                               ("Unknown", StepStatus.WARN)):
            step = PrognosisStep(
                compute=lambda snap, _r=risk, **kw: {"risk": _r})
            ctx, st = make_ctx(snap=snap()), make_state("prognosis")
            step.start(ctx, st)
            assert st.status == expected, risk
            assert st.metrics["risk"] == risk

    def test_compute_exception_propagates(self):
        def bad(snap, **kw):
            raise RuntimeError("engine dead")

        step = PrognosisStep(compute=bad)
        st = make_state("prognosis")
        step.start(make_ctx(snap=snap()), st)
        assert st.status == StepStatus.ERROR

    def test_llm_explanation_stored_in_metrics(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        cfg = SimpleNamespace(
            llm_enabled=True, llm_endpoint="http://127.0.0.1:11434",
            llm_model="m:1", llm_timeout_s=5, llm_mode="explain_only",
            conservativeness="medium", auto_recommend_safe_copy=True)
        hist = FakeHistory()
        step = PrognosisStep(app_cfg=cfg, history_store=hist,
                             compute=lambda snap, **kw: {"risk": "Low"})
        ctx, st = make_ctx(snap=snap()), make_state("prognosis")
        with patch("core.llm_explain.maybe_explain",
                   return_value="диск в порядке, ИИ"):
            step.start(ctx, st)
        assert st.metrics["llm_explanation"] == "диск в порядке, ИИ"
        # и в историю ушла запись с объяснением
        assert hist.appended[0][1]["llm_explanation"] == "диск в порядке, ИИ"

    def test_llm_none_no_metric(self):
        from unittest.mock import patch
        hist = FakeHistory()
        step = PrognosisStep(history_store=hist,
                             compute=lambda snap, **kw: {"risk": "Low"})
        ctx, st = make_ctx(snap=snap()), make_state("prognosis")
        with patch("core.llm_explain.maybe_explain", return_value=None):
            step.start(ctx, st)
        assert "llm_explanation" not in st.metrics


# ---------------------------------------------------------------------------
# Ревью Этапа 3: гонки и предохранители SelftestStep, async PrognosisStep
# ---------------------------------------------------------------------------

class DeferredExec:
    """run_async: работа выполняется сразу, колбэк — при flush()."""

    def __init__(self):
        self.jobs = []

    def __call__(self, fn, cb):
        self.jobs.append((cb, fn()))

    def flush(self):
        jobs, self.jobs = self.jobs, []
        for cb, res in jobs:
            cb(res)

    @property
    def pending(self):
        return len(self.jobs)


def make_deferred_ctx(clock=None):
    ex = DeferredExec()
    return (StepContext(device="/dev/sda", serial="SN1", snap=None,
                        run_async=ex, now=clock or Clock()), ex)


class TestSelftestRaceAndGuards:
    def _step(self, env, kind="short", **kw):
        return SelftestStep(kind, start_test=env.start_test,
                            status=env.status, abort=env.abort, **kw)

    def test_status_not_polled_before_start_confirmed(self):
        """pkexec ждёт пароль дольше интервала опроса: статус не опрашиваем,
        пока ответ старта не пришёл — иначе running=False + устаревший
        last_result закрыли бы шаг как OK без запуска теста."""
        env = SelftestEnv()
        clock = Clock()
        ctx, ex = make_deferred_ctx(clock)
        step = self._step(env)
        st = make_state("selftest_short")
        step.start(ctx, st)
        assert ex.pending == 1                      # колбэк старта висит
        clock.advance(step._poll_interval_s + 1)
        step.poll(ctx, st)
        assert env.status_calls == 0                # статус не опрашивали
        ex.flush()                                  # ответ старта пришёл
        clock.advance(step._poll_interval_s)
        step.poll(ctx, st)
        assert env.status_calls == 1

    def test_finish_without_seen_running_is_not_ok(self):
        """running=False + «Completed without error» на первом опросе —
        результат прошлого теста: честный OK давать нельзя."""
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)                         # синхронно — подтверждён
        env.next_status = {"ok": True, "running": False,
                           "last_result": "Completed without error",
                           "passed": True}
        clock.advance(10)
        step.poll(ctx, st)
        assert st.status == StepStatus.ERROR
        assert st.metrics.get("never_running") is True

    def test_timeout_sends_abort(self):
        """Предохранитель: ERROR по таймауту обязан прервать самотест."""
        env = SelftestEnv()
        clock = Clock()
        step = self._step(env)
        ctx, st = make_ctx(clock=clock), make_state("selftest_short")
        step.start(ctx, st)
        clock.advance(15 * 60 + 1)
        step.poll(ctx, st)
        assert st.status == StepStatus.ERROR
        assert env.aborted == ["/dev/sda"]

    def test_stale_callbacks_after_restart_ignored(self):
        """pause(long) → abort в полёте → новый start: запоздалые колбэки
        прошлого прогона не трогают состояние, старт идёт после abort."""
        env = SelftestEnv()
        clock = Clock()
        ctx, ex = make_deferred_ctx(clock)
        step = self._step(env, kind="long")
        st = make_state("selftest_long")
        step.start(ctx, st)
        ex.flush()                                  # _started №1
        clock.advance(step._poll_interval_s + 1)
        step.poll(ctx, st)                          # status-запрос №1 в полёте
        assert ex.pending == 1
        st.status = StepStatus.RUNNING              # раннер ещё держит шаг
        step.pause(ctx, st)                         # restart: abort отправлен
        assert ex.pending == 2                      # status_cb + abort_cb
        st.status = StepStatus.RUNNING
        step.start(ctx, st)                         # прогон №2
        ex.flush()                                  # stale status → игнор,
        ex.flush()                                  # abort_done → старт №2
        assert env.aborted == ["/dev/sda"]
        assert env.started == [("/dev/sda", "long"), ("/dev/sda", "long")]
        assert st.status == StepStatus.RUNNING
        assert env.status_calls == 1                # устаревший не повторял

    def test_stale_finish_not_ok_after_restart(self):
        """Запоздалый «тест завершён» от прошлого прогона не закрывает новый."""
        env = SelftestEnv()
        clock = Clock()
        ctx, ex = make_deferred_ctx(clock)
        step = self._step(env)
        st = make_state("selftest_short")
        step.start(ctx, st)
        ex.flush()
        clock.advance(step._poll_interval_s + 1)
        step.poll(ctx, st)
        env.next_status = {"ok": True, "running": False,
                           "last_result": "Completed without error",
                           "passed": True}
        step.cancel(ctx, st)
        st.status = StepStatus.RUNNING
        step.start(ctx, st)
        ex.flush()                                  # stale status + abort_done
        assert st.status == StepStatus.RUNNING      # не закрылся как OK


class TestPrognosisStepAsync:
    def test_runs_via_run_async(self):
        """Чтение истории и расчёт не должны блокировать UI-поток."""
        hist = FakeHistory()
        result = {"risk": "Low"}
        step = PrognosisStep(history_store=hist,
                             compute=lambda snap, **kw: result)
        ctx, ex = make_deferred_ctx()
        ctx.snap = snap("Good", path="/dev/sda")
        st = make_state("prognosis")
        step.start(ctx, st)
        assert ex.pending == 1                      # работа ушла в run_async
        assert st.status == StepStatus.RUNNING      # колбэк ещё не применён
        ex.flush()
        assert st.status == StepStatus.OK
        assert st.metrics["risk"] == "Low"

    def test_compute_exception_is_error_status(self):
        def bad(snap, **kw):
            raise RuntimeError("engine dead")

        step = PrognosisStep(compute=bad)
        ctx = make_ctx(snap=snap())
        st = make_state("prognosis")
        step.start(ctx, st)
        assert st.status == StepStatus.ERROR


# ---------------------------------------------------------------------------
# W5-f3: FlashF3Step — проверка флешки на подделку
# ---------------------------------------------------------------------------

from core.full_check_steps import FlashF3Step


class TestFlashF3Step:
    def _step(self, run_check):
        return FlashF3Step(run_check=run_check)

    def test_genuine_flash_ok(self):
        calls = {}
        def run_check(device, progress=None, cancel_event=None, **_kw):
            calls["device"] = device
            calls["cancel_event"] = cancel_event
            return {"ok": True, "fake": False,
                    "ok_sectors": 100, "lost_sectors": 0,
                    "ok_h": "1.0 GiB", "lost_h": "0.00 Byte",
                    "read_speed": "10 MB/s", "write_speed": "8 MB/s"}
        st = self._step(run_check)
        ctx, state = make_ctx(), make_state("flash_f3")
        st.start(ctx, state)
        assert calls["device"] == "/dev/sda"
        assert calls["cancel_event"] is not None   # отмена — через Event
        assert state.status == StepStatus.OK
        assert state.progress == 100
        assert state.metrics["lost_sectors"] == 0
        assert "подделк" not in state.summary.lower()

    def test_fake_flash_fail(self):
        st = self._step(lambda *a, **k: {"ok": True, "fake": True,
                                         "ok_sectors": 5, "lost_sectors": 95})
        state = make_state("flash_f3")
        st.start(make_ctx(), state)
        assert state.status == StepStatus.FAIL
        assert "теряет данные" in state.summary.lower()

    def test_worn_card_is_not_called_fake(self):
        """Порчу даёт и настоящая изношенная карта: причину не утверждаем."""
        st = self._step(lambda *a, **k: {"ok": True, "fake": True,
                                         "lost_h": "3.50 KB"})
        state = make_state("flash_f3")
        st.start(make_ctx(), state)
        assert "3.50 KB" in state.summary
        assert "поддельная" not in state.summary
        assert "износ" in state.summary and "ридер" in state.summary

    def test_unknown_verdict_warn(self):
        st = self._step(lambda *a, **k: {"ok": True, "fake": None})
        state = make_state("flash_f3")
        st.start(make_ctx(), state)
        assert state.status == StepStatus.WARN

    def test_error_result(self):
        st = self._step(lambda *a, **k: {"ok": False, "error": "f3_missing"})
        state = make_state("flash_f3")
        st.start(make_ctx(), state)
        assert state.status == StepStatus.ERROR
        assert state.summary

    def test_exception_in_check(self):
        def boom(*a, **k):
            raise RuntimeError("crash")
        st = self._step(boom)
        state = make_state("flash_f3")
        st.start(make_ctx(), state)
        assert state.status == StepStatus.ERROR

    def test_cancel_sets_event(self):
        ev_holder = {}
        def run_check(device, progress=None, cancel_event=None, **_kw):
            ev_holder["ev"] = cancel_event
            return {"ok": False, "error": "cancelled"}
        st = self._step(run_check)
        ctx, state = make_ctx(), make_state("flash_f3")
        st.start(ctx, state)
        # при синхронном run_async колбэк уже пришёл — имитируем «в процессе»
        state.status = StepStatus.RUNNING
        st.cancel(ctx, state)
        assert ev_holder["ev"].is_set()

    def test_pause_sets_event(self):
        ev_holder = {}
        st = self._step(lambda d, progress=None, cancel_event=None, **_kw:
                        ev_holder.setdefault("ev", cancel_event)
                        or {"ok": True, "fake": False})
        ctx, state = make_ctx(), make_state("flash_f3")
        st.start(ctx, state)
        state.status = StepStatus.RUNNING
        st.pause(ctx, state)
        assert ev_holder["ev"].is_set()

    def test_progress_updates_state(self):
        prog_cb = {}
        def run_check(device, progress=None, cancel_event=None, **_kw):
            prog_cb["fn"] = progress
            # эмулируем долгую проверку — результат позже
            return _Pending()
        class _Pending:
            pass
        st = self._step(run_check)
        ctx, state = make_ctx(), make_state("flash_f3")
        st.start(ctx, state)
        prog_cb["fn"]({"phase": "write", "done": 50, "total": 100})
        st.poll(ctx, state)
        assert state.progress > 0
