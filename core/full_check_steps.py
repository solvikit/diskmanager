"""core/full_check_steps.py — лёгкие шаги полной проверки (F4).

Шаги-обёртки над существующими функциями сбора данных по протоколу Step
из core/full_check.py (docs/FULL_CHECK_PLAN.md, F4). Всё блокирующее
(journalctl, замер latency, pkexec-вызовы) идёт через ctx.run_async —
шаг не ждёт в tick. Зависимости передаются в конструктор: в тестах
подменяются, в UI связываются с монитором и helper'ом (F7).

`collect_kernel_errors` импортируется лениво: device_listener тянет PyQt6,
а этот модуль должен грузиться и без GUI.
"""
from __future__ import annotations

import logging
import threading
from functools import partial
from typing import Any, Callable, Optional

from core.full_check import StepContext, StepState, StepStatus
from core.i18n import _
from core.io_latency import DiskstatsSampler, measure_latency
from core.privileged_helper import (
    selftest_abort_via_helper,
    selftest_status_via_helper,
    selftest_via_helper,
)
from core.prognosis_engine import compute_prognosis

logger = logging.getLogger(__name__)

_SMART_WAIT_S = 60.0                  # сколько ждём свежий last_updated_ts
_LINE_MAX = 80                        # обрезка строки журнала/статуса в summary
_SELFTEST_POLL_S = 10.0               # опрос статуса самотеста
_SELFTEST_SHORT_TIMEOUT_S = 15 * 60   # предохранитель short-самотеста
_SELFTEST_LONG_TIMEOUT_S = 24 * 3600  # [ASSUMED] предохранитель long без оценки

# Маркеры провала в last_result, когда helper не вернул passed
# (старый smartmontools). "without error" проверяется раньше — не маркер.
_SELFTEST_FAIL_MARKERS = ("fail", "error", "fatal", "electrical",
                          "servo", "damage")


def _snap_ts(snap: Any) -> float:
    ts = getattr(snap, "last_updated_ts", 0.0) if snap is not None else 0.0
    return float(ts) if isinstance(ts, (int, float)) else 0.0


def _active(state: StepState) -> bool:
    """Колбэк run_async имеет смысл только пока шаг ещё выполняется.

    При настоящем асинхронном executor'е ответ может прийти после того, как
    раннер перевёл шаг в SKIPPED/ERROR (cancel, предохранитель) — такой
    запоздалый результат не должен перезаписывать терминальный статус.
    PENDING не считается активным: это колбэк прошлого прогона.
    """
    return state.status == StepStatus.RUNNING


class SmartStep:
    """Состояние диска (SMART): просит монитор обновить снимок, ждёт новый ts.

    refresh — вызов request_refresh() монитора (он же запускает монитор,
    если тот ещё не работает — связывание на стороне UI, F7).
    get_snap — чтение текущего снимка из DeviceStateStore.
    """

    key = "smart"
    pause_mode = "between"

    def __init__(self, refresh: Callable[[], None],
                 get_snap: Callable[[], Any],
                 wait_s: float = _SMART_WAIT_S):
        self._refresh = refresh
        self._get_snap = get_snap
        self._wait_s = wait_s
        self._prev_ts = 0.0
        self._deadline = 0.0

    def start(self, ctx: StepContext, state: StepState) -> None:
        self._prev_ts = _snap_ts(self._get_snap())
        self._deadline = ctx.now() + self._wait_s
        self._refresh()

    def poll(self, ctx: StepContext, state: StepState) -> None:
        snap = self._get_snap()
        if _snap_ts(snap) <= self._prev_ts:
            if ctx.now() < self._deadline:
                return                                    # ждём обновления
            state.metrics["health"] = (
                getattr(snap, "health_status", "Unknown")
                if snap is not None else "Unknown")
            state.status = StepStatus.WARN
            state.summary = _("данные старые")
            state.progress = 100
            return
        self._finish(snap, state)

    def _finish(self, snap: Any, state: StepState) -> None:
        health = (getattr(snap, "health_status", "Unknown")
                  if snap is not None else "Unknown")
        state.metrics["health"] = health
        state.progress = 100
        if health == "Good":
            state.status = StepStatus.OK
            state.summary = _("SMART в порядке")
        elif health == "Caution":
            state.status = StepStatus.WARN
            state.summary = _("SMART: есть замечания")
        elif health in ("Bad", "Failed"):
            state.status = StepStatus.FAIL
            state.summary = _("SMART сообщает о неисправности")
        elif health == "ControllerFault":
            state.status = StepStatus.WARN
            state.summary = _("похоже на проблему кабеля или порта")
        else:                                             # Unknown и прочие
            state.status = StepStatus.WARN
            state.summary = _("состояние диска неизвестно")

    def pause(self, ctx: StepContext, state: StepState) -> None:
        pass                                              # between — не зовётся

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        pass                                              # прервать нечего


class ErrorLogStep:
    """Журнал ошибок диска: snap.error_log + записи HistoryStore.error_events."""

    key = "error_log"
    pause_mode = "between"

    def __init__(self,
                 error_events: Optional[Callable[[str], list]] = None):
        self._error_events = error_events                 # HistoryStore.error_events

    def start(self, ctx: StepContext, state: StepState) -> None:
        error_log = getattr(ctx.snap, "error_log", None)
        if not isinstance(error_log, dict):
            error_log = None
        count = error_log.get("count") if error_log else None
        n = count if isinstance(count, int) and not isinstance(count, bool) else 0
        entries = error_log.get("entries") if error_log else None
        if isinstance(entries, list):
            n = max(n, len(entries))
        if self._error_events is not None:
            events = self._error_events(ctx.device) or []  # исключение -> ERROR у раннера
            n = max(n, len(events))
        state.metrics["count"] = n
        state.progress = 100
        if n <= 0:
            state.status = StepStatus.OK
            state.summary = _("в журнале ошибок диска записей нет")
        else:
            state.status = StepStatus.WARN
            state.summary = _("в журнале ошибок диска записей: {n}").format(n=n)

    def poll(self, ctx: StepContext, state: StepState) -> None:
        pass                                              # завершается в start

    def pause(self, ctx: StepContext, state: StepState) -> None:
        pass

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        pass


class KernelLogStep:
    """Ошибки диска в системном журнале (journalctl/dmesg — через run_async)."""

    key = "kernel_log"
    pause_mode = "between"

    def __init__(self, collect: Optional[Callable[[str], list]] = None):
        self._collect = collect

    def start(self, ctx: StepContext, state: StepState) -> None:
        def work():
            try:
                collect = self._collect
                if collect is None:
                    from core.device_listener import collect_kernel_errors
                    collect = self._collect = collect_kernel_errors
                return collect(ctx.device)
            except Exception:
                logger.exception("KernelLogStep: collect failed")
                return None
        ctx.run_async(work, lambda lines: self._apply(lines, state))

    def _apply(self, lines: Optional[list], state: StepState) -> None:
        if not _active(state):
            return
        state.progress = 100
        if lines is None:
            state.status = StepStatus.ERROR
            state.summary = _("не удалось прочитать системный журнал")
            return
        state.metrics["lines"] = len(lines)
        if not lines:
            state.status = StepStatus.OK
            state.summary = _("в системном журнале ошибок диска нет")
        else:
            state.status = StepStatus.WARN
            state.summary = str(lines[0]).strip()[:_LINE_MAX]

    def poll(self, ctx: StepContext, state: StepState) -> None:
        pass

    def pause(self, ctx: StepContext, state: StepState) -> None:
        pass

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        pass


class LatencyStep:
    """Скорость отклика диска по /proc/diskstats (~5 с — через run_async)."""

    key = "latency"
    pause_mode = "between"

    def __init__(self,
                 measure: Optional[Callable[..., Any]] = None,
                 sampler: Optional[Any] = None,
                 interval_s: float = 5.0):
        self._measure = measure if measure is not None else measure_latency
        self._sampler = sampler if sampler is not None else DiskstatsSampler()
        self._interval_s = interval_s

    def start(self, ctx: StepContext, state: StepState) -> None:
        def work():
            try:
                return self._measure(ctx.device, self._sampler,
                                     interval_s=self._interval_s)
            except Exception:
                logger.exception("LatencyStep: measure failed")
                return None
        ctx.run_async(work, lambda res: self._apply(res, state))

    def _apply(self, res: Any, state: StepState) -> None:
        if not _active(state):
            return
        state.progress = 100
        if res is None:
            state.status = StepStatus.ERROR
            state.summary = _("не удалось измерить отклик диска")
            return
        verdict = getattr(res, "verdict", "unknown")
        await_ms = getattr(res, "await_ms", None)
        state.metrics["await_ms"] = await_ms
        state.metrics["verdict"] = verdict
        if verdict == "slow":
            state.status = StepStatus.WARN
            state.summary = self._fmt(_("диск отвечает медленно"), await_ms)
        elif verdict == "fast":
            state.status = StepStatus.OK
            state.summary = self._fmt(_("диск отвечает нормально"), await_ms)
        else:                                             # unknown → OK с пометкой
            state.status = StepStatus.OK
            state.summary = _("отклик не измерить — "
                              "за окно почти не было операций")

    @staticmethod
    def _fmt(text: str, await_ms: Any) -> str:
        if isinstance(await_ms, (int, float)):
            return _("{t} (~{ms} мс)").format(t=text, ms=round(await_ms))
        return text

    def poll(self, ctx: StepContext, state: StepState) -> None:
        pass

    def pause(self, ctx: StepContext, state: StepState) -> None:
        pass

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        pass


class SelftestStep:
    """SMART self-test через pkexec-helper; kind — "short" | "long".

    short (pause_mode="between"): ждём конца теста, пауза после шага;
    cancel → abort. long ("restart"): pause и cancel → abort, при
    продолжении тест начнётся сначала (план 6.3).
    """

    def __init__(self, kind: str = "short", *,
                 start_test: Optional[Callable[..., dict]] = None,
                 status: Optional[Callable[..., dict]] = None,
                 abort: Optional[Callable[..., dict]] = None,
                 helper_path: Optional[str] = None,
                 estimated_s: Optional[float] = None,
                 poll_interval_s: float = _SELFTEST_POLL_S,
                 timeout_s: Optional[float] = None):
        self.kind = kind
        self.key = "selftest_" + kind
        self.pause_mode = "between" if kind == "short" else "restart"
        self._start_test = start_test or partial(
            selftest_via_helper, helper_path=helper_path)
        self._status = status or partial(
            selftest_status_via_helper, helper_path=helper_path)
        self._abort = abort or partial(
            selftest_abort_via_helper, helper_path=helper_path)
        self._poll_interval_s = poll_interval_s
        if timeout_s is not None:
            self._timeout_s = timeout_s
        elif kind == "short":
            self._timeout_s = _SELFTEST_SHORT_TIMEOUT_S
        elif estimated_s:
            self._timeout_s = estimated_s * 2
        else:
            self._timeout_s = _SELFTEST_LONG_TIMEOUT_S
        self._next_poll_at = 0.0
        self._deadline = 0.0
        self._poll_in_flight = False
        self._abort_sent = False
        self._run_id = 0                 # номер прогона — отсев запоздалых колбэков
        self._start_confirmed = False    # pkexec может ждать пароль дольше опроса
        self._seen_running = False       # видели ли running=True у этой сессии
        self._abort_in_flight = False    # abort отправлен, ответа ещё нет
        self._pending_start = None       # отложенный старт за идущим abort

    def start(self, ctx: StepContext, state: StepState) -> None:
        now = ctx.now()
        self._run_id += 1
        run_id = self._run_id
        self._deadline = now + self._timeout_s
        self._next_poll_at = now + self._poll_interval_s
        self._poll_in_flight = False
        self._abort_sent = False
        self._start_confirmed = False
        self._seen_running = False
        state.summary = _("самотест запускается")

        def work():
            try:
                return self._start_test(ctx.device, self.kind)
            except Exception:
                logger.exception("SelftestStep: start failed")
                return {"error": "exception"}

        def begin():
            ctx.run_async(work, lambda res: self._started(res, state, run_id))

        if self._abort_in_flight:
            # прерывание прошлого прогона ещё идёт — иначе abort мог бы
            # добить свежий тест
            self._pending_start = begin
        else:
            begin()

    def _started(self, res: Any, state: StepState, run_id: int) -> None:
        if run_id != self._run_id or not _active(state):
            return
        if not isinstance(res, dict) or res.get("error"):
            state.metrics["error"] = (
                res.get("error") if isinstance(res, dict) else "no_result")
            state.status = StepStatus.ERROR
            state.summary = _("нет доступа")
            return
        self._start_confirmed = True
        state.summary = _("самотест идёт")

    def poll(self, ctx: StepContext, state: StepState) -> None:
        now = ctx.now()
        if now >= self._deadline:
            if self._start_confirmed:
                self._send_abort(ctx)     # тест идёт — прерываем, не грузим диск
            state.status = StepStatus.ERROR
            state.summary = _("диск не ответил")
            return
        if not self._start_confirmed:
            return                     # pkexec ещё может ждать пароль
        if self._poll_in_flight or now < self._next_poll_at:
            return                                        # опрос раз в poll_interval_s
        self._next_poll_at = now + self._poll_interval_s
        self._poll_in_flight = True
        run_id = self._run_id

        def work():
            try:
                return self._status(ctx.device)
            except Exception:
                logger.exception("SelftestStep: status failed")
                return {"error": "exception"}

        ctx.run_async(work, lambda res: self._status_done(res, state, run_id))

    def _status_done(self, res: Any, state: StepState, run_id: int) -> None:
        if run_id != self._run_id:
            return                       # колбэк прошлого прогона
        self._poll_in_flight = False
        if not _active(state):
            return
        if not isinstance(res, dict) or res.get("error"):
            state.metrics["error"] = (
                res.get("error") if isinstance(res, dict) else "no_result")
            state.status = StepStatus.ERROR
            state.summary = _("не удалось получить статус самотеста")
            return
        if res.get("running"):
            self._seen_running = True
            rem = res.get("percent_remaining")
            if isinstance(rem, (int, float)) and not isinstance(rem, bool):
                state.metrics["percent_remaining"] = rem
                state.progress = max(0, min(100, int(100 - rem)))
            state.summary = _("самотест идёт")
            return
        self._finish(res, state)

    def _finish(self, res: dict, state: StepState) -> None:
        last = str(res.get("last_result") or "")
        passed = res.get("passed")
        state.metrics["last_result"] = last[:200]
        state.metrics["passed"] = passed
        state.progress = 100
        low = last.lower()
        if not self._seen_running and (
                passed is True or "without error" in low
                or "no self-test" in low):
            # Ни разу не видели running=True, а в журнале «без ошибок» —
            # это результат прошлого самотеста: честный OK давать нельзя.
            state.metrics["never_running"] = True
            state.status = StepStatus.ERROR
            state.summary = _("самотест не запустился")
            return
        if passed is False and "abort" not in low:
            state.status = StepStatus.FAIL
            state.summary = last[:_LINE_MAX] or _(
                "самотест завершился с ошибкой")
        elif passed is True or "without error" in low or "no self-test" in low:
            state.status = StepStatus.OK
            state.summary = _("самотест пройден")
        elif "abort" in low:
            state.status = StepStatus.WARN
            state.summary = _("самотест прерван")
        elif any(m in low for m in _SELFTEST_FAIL_MARKERS):
            state.status = StepStatus.FAIL
            state.summary = last[:_LINE_MAX]
        elif last:
            state.status = StepStatus.WARN
            state.summary = last[:_LINE_MAX]
        else:
            state.status = StepStatus.WARN
            state.summary = _("результат самотеста неизвестен")

    def pause(self, ctx: StepContext, state: StepState) -> None:
        # runner зовёт pause только у restart-шагов (long): тест прерываем —
        # при продолжении он начнётся заново.
        if self.pause_mode == "restart":
            self._send_abort(ctx)

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        self._send_abort(ctx)

    def _send_abort(self, ctx: StepContext) -> None:
        if self._abort_sent:
            return
        self._abort_sent = True
        self._abort_in_flight = True

        def work():
            try:
                return self._abort(ctx.device)
            except Exception:
                logger.exception("SelftestStep: abort failed")
                return {"error": "exception"}

        def done(res: Any) -> None:
            self._abort_in_flight = False
            pending = self._pending_start
            self._pending_start = None
            if pending is not None:
                pending()               # старт нового прогона — за abort

        ctx.run_async(work, done)


class PrognosisStep:
    """Прогноз: compute_prognosis + запись в историю (как prognosis_recorder)."""

    key = "prognosis"
    pause_mode = "between"

    def __init__(self, history_store: Any = None, app_cfg: Any = None,
                 compute: Optional[Callable[..., dict]] = None):
        self._history = history_store
        self._app_cfg = app_cfg
        self._compute = compute if compute is not None else compute_prognosis

    def start(self, ctx: StepContext, state: StepState) -> None:
        snap = ctx.snap
        path = getattr(snap, "path", "") or ctx.device

        def work():
            try:
                history = (self._history.snapshots(path, limit=50)
                           if self._history is not None else None)
                result = self._compute(
                    snap,
                    conservativeness=getattr(self._app_cfg,
                                             "conservativeness", "medium"),
                    auto_recommend_safe_copy=getattr(
                        self._app_cfg, "auto_recommend_safe_copy", True),
                    history=history,
                )
                # LLM-слой строго текстовый: фоновый шаг — можно ждать.
                from core.llm_explain import maybe_explain
                llm_text = maybe_explain(self._app_cfg, snap, result)
                if llm_text:
                    result["llm_explanation"] = llm_text
                if self._history is not None:
                    self._history.append_prognosis(path, result)
                return result
            except Exception:
                logger.exception("PrognosisStep: compute failed")
                return None

        ctx.run_async(work, lambda res: self._apply(res, state))

    def _apply(self, res: Any, state: StepState) -> None:
        if not _active(state):
            return
        if not isinstance(res, dict):
            state.status = StepStatus.ERROR
            state.summary = _("не удалось рассчитать прогноз")
            return
        risk = str(res.get("risk", "Unknown"))
        state.metrics["risk"] = risk
        if isinstance(res.get("llm_explanation"), str):
            state.metrics["llm_explanation"] = res["llm_explanation"]
        state.progress = 100
        if risk == "Low":
            state.status = StepStatus.OK
            state.summary = _("риск отказа низкий")
        elif risk == "Moderate":
            state.status = StepStatus.WARN
            state.summary = _("риск отказа средний")
        elif risk == "High":
            state.status = StepStatus.FAIL
            state.summary = _("риск отказа высокий")
        elif risk == "Critical":
            state.status = StepStatus.FAIL
            state.summary = _("риск отказа критический")
        else:                                             # Unknown и прочие
            state.status = StepStatus.WARN
            state.summary = _("оценить риск не удалось")

    def poll(self, ctx: StepContext, state: StepState) -> None:
        pass

    def pause(self, ctx: StepContext, state: StepState) -> None:
        pass

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        pass


_F3_PHASES = {"write": 0, "read": 60, "cleanup": 95}   # доли шкалы прогресса


class FlashF3Step:
    """Проверка флешки на подделку через f3write/f3read (W5-f3).

    ``run_check_for_device`` ищет точку монтирования диска, пишет тестовые
    файлы и перечитывает — всё блокирующее идёт через ctx.run_async.
    Отмена — ``cancel_event``; шаг ``pause_mode="restart"``: прогон f3
    нельзя приостановить, только прервать и начать заново.
    """

    key = "flash_f3"
    pause_mode = "restart"

    def __init__(self, run_check: Optional[Callable[..., Any]] = None):
        self._run_check = run_check          # инъекция для тестов
        self._cancel: Optional[threading.Event] = None
        self._phase: dict = {}
        self._run_id = 0

    def start(self, ctx: StepContext, state: StepState) -> None:
        self._run_id += 1
        run_id = self._run_id
        self._cancel = threading.Event()
        self._phase = {}
        cancel = self._cancel

        def progress(kw: dict) -> None:
            if run_id == self._run_id and isinstance(kw, dict):
                self._phase = dict(kw)

        def work():
            fn = self._run_check
            if fn is None:
                from core import flash_check
                fn = flash_check.run_check_for_device
            try:
                return fn(ctx.device, progress=progress,
                          cancel_event=cancel,
                          media_state=getattr(ctx, "media_state", None))
            except Exception:
                logger.exception("FlashF3Step: check failed")
                return {"ok": False, "error": "exception"}

        state.summary = _("записываю тестовые файлы на флешку")
        ctx.run_async(work, lambda res: self._apply(res, state, run_id))

    def _apply(self, res: Any, state: StepState,
               run_id: Optional[int] = None) -> None:
        # run_id: «cancelled» старого прогона (pause → resume) не должен
        # портить итог нового — ревью #2.
        if (run_id is not None and run_id != self._run_id)                 or not _active(state):
            return
        if not isinstance(res, dict):
            state.status = StepStatus.ERROR
            state.summary = _("проверка флешки не удалась")
            return
        if not res.get("ok"):
            state.status = StepStatus.ERROR
            state.summary = self._error_text(str(res.get("error") or ""))
            return
        for k in ("ok_sectors", "lost_sectors"):
            v = res.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                state.metrics[k] = v
        fake = res.get("fake")
        state.progress = 100
        if fake is True:
            lost = res.get("lost_h") or ""
            state.status = StepStatus.FAIL
            state.summary = (
                _("носитель теряет данные: {lost}. Не храните на нём важное: "
                  "это износ, подделка или неисправный ридер")
                .format(lost=lost) if lost
                else _("Носитель теряет данные"))
        elif fake is False:
            state.status = StepStatus.OK
            ok_h = res.get("ok_h") or ""
            state.summary = (
                _("объём честный; проверено только свободное место: {ok}").format(ok=ok_h)
                if ok_h else _("объём честный"))
        else:
            state.status = StepStatus.WARN
            state.summary = _("не удалось определить, подлинная ли флешка")

    @staticmethod
    def _error_text(code: str) -> str:
        return {
            "not_mounted": _("флешка не подключена как диск"),
            "f3_missing": _("не найдена утилита f3 — проверка недоступна"),
            "cancelled": _("проверка прервана"),
            "mount_gone": _("флешку отключили во время проверки"),
            "mount_mismatch": _("флешку отключили во время проверки"),
            "no_space": _("на флешке нет свободного места для проверки"),
        }.get(code, _("проверка флешки не удалась"))

    def poll(self, ctx: StepContext, state: StepState) -> None:
        ph = self._phase
        done, total = ph.get("done"), ph.get("total")
        phase = str(ph.get("phase") or "")
        base = _F3_PHASES.get(phase, 0)
        span = 60 if phase == "write" else 35        # доли из _F3_PHASES
        pct = ph.get("percent")
        if pct is not None:
            state.progress = min(99, base + int(pct / 100 * span))
        elif isinstance(done, (int, float)) and total:
            state.progress = min(99, base + int(done / total * span))
        else:
            state.progress = base

    def pause(self, ctx: StepContext, state: StepState) -> None:
        if self._cancel is not None:
            self._cancel.set()

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        if self._cancel is not None:
            self._cancel.set()
