"""core/full_check.py — модель и машина состояний полной проверки диска.

Чистая логика без Qt (см. docs/FULL_CHECK_PLAN.md, разделы 5–6): UI дёргает
runner.tick() по таймеру, всё блокирующее шаг делает через ctx.run_async.
Запись в историю — задача F11, здесь только verdict().
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Protocol

from core import mount_guard
from core.health_gatekeeper import GatekeeperVerdict, evaluate as _gatekeeper_evaluate
from core import disk_report
from core.i18n import _

logger = logging.getLogger(__name__)

_BOOT_ID: Optional[str] = None


def boot_id() -> str:
    """ID текущей загрузки: diskseq в media_state имеет смысл только
    внутри одной загрузки — через ребут сверять его нельзя."""
    global _BOOT_ID
    if _BOOT_ID is None:
        try:
            _BOOT_ID = Path("/proc/sys/kernel/random/boot_id") \
                .read_text().strip()
        except OSError:
            _BOOT_ID = ""
    return _BOOT_ID


class StepStatus(str, Enum):
    PENDING = "pending"          # выбран, ждёт
    RUNNING = "running"
    PAUSED = "paused"            # остановлен с возможностью продолжить
    OK = "ok"
    WARN = "warn"                # выполнен, есть замечания
    FAIL = "fail"                # выполнен, найдена проблема
    ERROR = "error"              # не удалось выполнить (нет прав, helper не ответил)
    SKIPPED = "skipped"          # не выбран или пропущен пользователем
    UNAVAILABLE = "unavailable"  # запрещён правилами раздела 3 плана


@dataclass
class StepState:
    key: str
    status: StepStatus = StepStatus.PENDING
    progress: int = 0                            # 0..100
    summary: str = ""                            # одна фраза для пользователя
    metrics: dict = field(default_factory=dict)  # числа для истории и сравнения
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    resume: dict = field(default_factory=dict)   # для surface: {"lba": int}


class Step(Protocol):
    key: str
    pause_mode: str            # "between" | "resume" | "restart"

    def start(self, ctx: "StepContext", state: StepState) -> None: ...
    def poll(self, ctx: "StepContext", state: StepState) -> None: ...
    def pause(self, ctx: "StepContext", state: StepState) -> None: ...
    def cancel(self, ctx: "StepContext", state: StepState) -> None: ...


@dataclass
class StepContext:
    device: str
    serial: str
    snap: Any                         # DeviceSnapshot на момент старта
    run_async: Callable[[Callable[[], Any], Callable[[Any], None]], None]
    now: Callable[[], float] = time.time


class RunState(str, Enum):
    IDLE = "idle"
    RUNNING = "running"
    PAUSING = "pausing"        # ждём конца шага pause_mode="between"
    PAUSED = "paused"
    FINISHED = "finished"
    STOPPED = "stopped"        # остановлен пользователем


class FullCheckRunner:
    """Прогон шагов полной проверки для одного диска.

    Состояния: IDLE -> RUNNING -> (PAUSING) -> PAUSED -> RUNNING -> …
    -> FINISHED | STOPPED. Неверное событие возвращает False и ничего не делает.
    """

    def __init__(self, steps: list[Step], ctx: StepContext,
                 on_changed: Optional[Callable[[Optional[str]], None]] = None,
                 on_persist: Optional[Callable[[dict], None]] = None,
                 record: Optional[Callable[..., bool]] = None):
        self.ctx = ctx
        self.on_changed = on_changed
        self.on_persist = on_persist
        self._record = record               # F11: record_check или None
        self._single = False
        self._steps = list(steps)
        self._selected: set[str] = set()
        self._stopped_by_user = False
        self.started_at: Optional[float] = None
        self._active_s = 0.0                # время работы без пауз
        self._active_since: Optional[float] = None
        self.state = RunState.IDLE
        self._reset_states()

    # -- внутреннее -------------------------------------------------------

    def _reset_states(self) -> None:
        self.states = {s.key: StepState(key=s.key) for s in self._steps}

    def _current(self) -> Optional[tuple[Step, StepState]]:
        for step in self._steps:
            st = self.states[step.key]
            if st.status == StepStatus.RUNNING:
                return step, st
        return None

    def _next_pending(self) -> Optional[tuple[Step, StepState]]:
        for step in self._steps:
            st = self.states[step.key]
            if st.status == StepStatus.PENDING and step.key in self._selected:
                return step, st
        return None

    def _emit_changed(self, key: Optional[str]) -> None:
        if self.on_changed is None:
            return
        try:
            self.on_changed(key)
        except Exception:
            logger.exception("full_check: on_changed callback failed")

    def _set_state(self, state: RunState) -> None:
        if self.state != state:
            active = state in (RunState.RUNNING, RunState.PAUSING)
            if active and self._active_since is None:
                self._active_since = self.ctx.now()
            elif not active:
                self._active_s = self.active_seconds()
                self._active_since = None
            self.state = state
            self._emit_changed(None)

    def active_seconds(self) -> float:
        """Сколько прогон работал — без пауз и времени, пока программа закрыта."""
        if self._active_since is None:
            return self._active_s
        return self._active_s + max(0.0, self.ctx.now() - self._active_since)

    def _save_state(self) -> None:
        if self.on_persist is None:
            return
        try:
            self.on_persist(self.snapshot())
        except Exception:
            logger.exception("full_check: on_persist callback failed")

    def _step_failed(self, st: StepState) -> None:
        st.status = StepStatus.ERROR
        st.summary = _("Не удалось выполнить")
        logger.exception("full_check: step %r failed", st.key)

    def _start_step(self, step: Step, st: StepState) -> None:
        st.status = StepStatus.RUNNING
        if st.started_at is None:
            st.started_at = self.ctx.now()
        self._emit_changed(st.key)
        try:
            step.start(self.ctx, st)
        except Exception:
            self._step_failed(st)
        if st.status != StepStatus.RUNNING:
            st.finished_at = self.ctx.now()       # завершился синхронно
            self._emit_changed(st.key)

    def _advance(self) -> None:
        nxt = self._next_pending()
        if nxt is None:
            self._finish()
            return
        step, st = nxt
        self._start_step(step, st)
        self._save_state()

    def _finish(self, stopped: bool = False) -> None:
        if stopped:
            self._stopped_by_user = True
        self._set_state(RunState.STOPPED if stopped else RunState.FINISHED)
        self._save_state()
        # «Только этот» (start_only) — не полная проверка: вместо
        # суммарной строки full_check пишем итог самого шага, если он
        # говорит о носителе (поддельная карта должна запомниться).
        if self._record is not None:
            if not self._single:
                record_result(self, self._record)
            else:
                for key in self._selected & _SINGLE_STEP_RECORDABLE:
                    st = self.states[key]
                    result = {"ok": "passed", "warn": "warning",
                              "fail": "failed"}.get(st.status.value)
                    # f3 с warn — «не удалось определить» (fake=None):
                    # информационный итог, не «карта с ошибками».
                    if key == "flash_f3" and result == "warning":
                        result = "info"
                    if result:
                        try:
                            self._record(
                                self.ctx.device, key, result,
                                metrics=dict(st.metrics),
                                dedupe_key="{}:{}:{}".format(
                                    key, self.ctx.device, self.started_at))
                        except Exception:
                            logger.exception(
                                "full_check: single-step record failed")

    # -- события ------------------------------------------------------------

    def start(self, keys: Iterable[str]) -> bool:
        """Выбранные шаги -> PENDING, прочие -> SKIPPED; первый шаг start()."""
        if self.state != RunState.IDLE:
            return False
        self._selected = set(keys)
        for step in self._steps:
            st = self.states[step.key]
            if st.status == StepStatus.UNAVAILABLE:
                continue                          # запрещён правилами — не оживляем
            st.status = (StepStatus.PENDING if step.key in self._selected
                         else StepStatus.SKIPPED)
        self._stopped_by_user = False
        self._single = False
        self.started_at = self.ctx.now()
        self._set_state(RunState.RUNNING)
        self._advance()
        return True

    def start_only(self, key: str) -> bool:
        """Запустить один шаг, статусы остальных не трогать."""
        if self.state != RunState.IDLE or key not in self.states:
            return False
        self._selected = {key}
        st = self.states[key]
        if st.status != StepStatus.UNAVAILABLE:
            st.status = StepStatus.PENDING
        self._stopped_by_user = False
        self._single = True                  # одиночный шаг — не full_check
        self.started_at = self.ctx.now()
        self._set_state(RunState.RUNNING)
        self._advance()
        return True

    def tick(self) -> None:
        """Один шаг цикла; UI зовёт по таймеру. Сам ничего не ждёт."""
        if self.state not in (RunState.RUNNING, RunState.PAUSING):
            return
        cur = self._current()
        if cur is not None:
            step, st = cur
            try:
                step.poll(self.ctx, st)
            except Exception:
                self._step_failed(st)
            if st.status == StepStatus.RUNNING:
                return                            # ещё работает
            st.finished_at = self.ctx.now()
            self._emit_changed(st.key)
        if self.state == RunState.PAUSING:
            if self._next_pending() is None:
                self._finish()                  # пауза на последнем шаге → итог
            else:
                self._set_state(RunState.PAUSED)
                self._save_state()
            return
        self._advance()

    def pause(self) -> bool:
        """Пауза по pause_mode текущего шага (6.3)."""
        if self.state != RunState.RUNNING:
            return False
        cur = self._current()
        if cur is None:
            self._set_state(RunState.PAUSED)
            self._save_state()
            return True
        step, st = cur
        if step.pause_mode == "between":
            self._set_state(RunState.PAUSING)     # дождаться конца шага в tick
        elif step.pause_mode == "resume":
            if not self._pause_step(step, st):
                st.summary = _("Не удалось приостановить")
                self._emit_changed(st.key)
                self._save_state()
                return True                     # шаг остался RUNNING
            st.status = StepStatus.PAUSED
            self._emit_changed(st.key)
            self._set_state(RunState.PAUSED)
        elif step.pause_mode == "restart":
            if not self._pause_step(step, st):
                st.summary = _("Не удалось приостановить")
                self._emit_changed(st.key)
                self._save_state()
                return True
            st.status = StepStatus.PENDING
            st.progress = 0
            self._emit_changed(st.key)
            self._set_state(RunState.PAUSED)
        else:
            logger.warning("full_check: unknown pause_mode %r of step %r",
                           step.pause_mode, st.key)
            self._set_state(RunState.PAUSING)
        self._save_state()
        return True

    def _pause_step(self, step: Step, st: StepState) -> bool:
        try:
            step.pause(self.ctx, st)
            return True
        except Exception:
            logger.exception("full_check: pause of step %r failed", st.key)
            return False

    def resume(self) -> bool:
        """Продолжить после паузы: шаг PAUSED стартует снова (он читает resume)."""
        if self.state != RunState.PAUSED:
            return False
        for step in self._steps:
            st = self.states[step.key]
            if st.status == StepStatus.PAUSED:
                self._start_step(step, st)
                break
        self._set_state(RunState.RUNNING)
        self._save_state()
        return True

    def stop(self) -> bool:
        """Остановить прогон: cancel() текущего, остальные -> SKIPPED."""
        if self.state in (RunState.IDLE, RunState.FINISHED, RunState.STOPPED):
            return False
        for step in self._steps:
            st = self.states[step.key]
            if st.status in (StepStatus.RUNNING, StepStatus.PAUSED):
                try:
                    step.cancel(self.ctx, st)
                except Exception:
                    logger.exception("full_check: cancel of step %r failed",
                                     st.key)
                if st.status in (StepStatus.RUNNING, StepStatus.PAUSED):
                    st.status = StepStatus.SKIPPED
                self._emit_changed(st.key)
            elif st.status == StepStatus.PENDING:
                st.status = StepStatus.SKIPPED
                self._emit_changed(st.key)
        self._finish(stopped=True)
        return True

    def undone(self) -> list[str]:
        """Выбранные шаги, которые пропущены или закончились ошибкой."""
        return [k for k, st in self.states.items() if k in self._selected
                and st.status in (StepStatus.SKIPPED, StepStatus.ERROR)]

    def continue_run(self, keys: Iterable[str]) -> bool:
        """После FINISHED/STOPPED доделать шаги keys: выбранные, но не
        выполненные (SKIPPED) или с ошибкой. Готовые результаты остаются."""
        if self.state not in (RunState.FINISHED, RunState.STOPPED):
            return False
        undone = self.undone()
        todo = set(keys).intersection(undone)
        if not todo:
            return False
        for key in undone:
            if key in todo:
                self.states[key] = StepState(
                    key=key, resume=dict(self.states[key].resume))
            else:
                self._mark_not_possible(self.states[key])
        self._stopped_by_user = False
        self.started_at = self.ctx.now()     # новая запись истории (dedupe)
        self._set_state(RunState.RUNNING)
        self._advance()
        return True

    @staticmethod
    def _mark_not_possible(st: StepState) -> None:
        # ERROR, а не пропуск: иначе итог «в порядке» скрыл бы невыполненное.
        st.status = StepStatus.ERROR
        st.summary = _("Сейчас этот шаг выполнить нельзя")

    def restore(self, snapshot: dict) -> bool:
        """IDLE -> PAUSED по снимку full_check_state.load() (6.7).

        ok/warn/fail не повторяются, остальные выбранные шаги ждут resume().
        """
        saved = snapshot.get("steps")
        if self.state != RunState.IDLE or not isinstance(saved, dict):
            return False
        done = {StepStatus.OK.value, StepStatus.WARN.value,
                StepStatus.FAIL.value}
        idle = {StepStatus.SKIPPED.value, StepStatus.UNAVAILABLE.value}
        saved = {k: v for k, v in saved.items()
                 if k in self.states and isinstance(v, dict)
                 and v.get("status") in {s.value for s in StepStatus}}
        selected = snapshot.get("selected")
        if not isinstance(selected, list):    # снимок прежней версии
            selected = [k for k, v in saved.items() if v["status"] not in idle]
        selected = {k for k in saved if k in selected}
        if not selected:
            return False
        modes = {s.key: s.pause_mode for s in self._steps}
        for key, st in self.states.items():
            rec = saved.get(key, {})
            if key not in selected:
                if st.status != StepStatus.UNAVAILABLE:
                    st.status = StepStatus.SKIPPED
                continue
            if rec["status"] in done:
                st.status = StepStatus(rec["status"])
                st.summary = str(rec.get("summary") or "")
                st.metrics = dict(rec.get("metrics") or {})
                st.progress = 100
                st.started_at = rec.get("started_at")
                st.finished_at = rec.get("finished_at")
                continue
            if st.status == StepStatus.UNAVAILABLE:
                self._mark_not_possible(st)
                continue
            st.resume = dict(rec.get("resume") or {})
            if rec["status"] == StepStatus.PAUSED.value:
                st.status = StepStatus.PAUSED
                st.progress = int(rec.get("progress") or 0)
            else:
                st.status = StepStatus.PENDING
                if modes[key] == "resume" and rec.get("started_at"):
                    # Программа закрылась посреди шага: точное место шаг
                    # ищет сам среди результатов новее этого времени.
                    st.resume["since"] = rec["started_at"]
        self._selected = selected
        # Идентичность носителя прогона — в снимок и при восстановлении:
        # прогон пишется под серийником ридера, а карта к тому моменту
        # может оказаться другой — сравниваем при continue. Снимок без
        # меток (до 2г) НЕ затирает свежеснятые — иначе возобновлённый f3
        # потерял бы проверку подмены носителя.
        if snapshot.get("media_state") or snapshot.get("media_mark"):
            self.ctx.media_state = snapshot.get("media_state")
            self.ctx.media_mark = snapshot.get("media_mark")
        self._single = bool(snapshot.get("single"))
        self._stopped_by_user = False
        self.started_at = snapshot.get("started_at")
        self._active_s = float(snapshot.get("active_s") or 0.0)
        self._set_state(RunState.PAUSED)
        return True

    def reset(self) -> bool:
        """После FINISHED/STOPPED — вернуться в IDLE с новыми StepState."""
        if self.state not in (RunState.FINISHED, RunState.STOPPED):
            return False
        self._reset_states()
        self._selected = set()
        self._stopped_by_user = False
        self._single = False
        self.started_at = None
        self._active_s = 0.0
        self._set_state(RunState.IDLE)
        return True

    # -- итог ----------------------------------------------------------------

    def verdict(self) -> str:
        """"ok" | "attention" | "problem" | "incomplete" (6.6, без записи в историю).

        Отступление от порядка 6.6: FAIL важнее incomplete — найденная
        проблема не должна прятаться за «проверка не закончена».
        """
        statuses = [self.states[key].status for key in self._selected
                    if self.states[key].status
                    not in (StepStatus.SKIPPED, StepStatus.UNAVAILABLE)]
        if StepStatus.FAIL in statuses:
            return "problem"
        if self._stopped_by_user or StepStatus.ERROR in statuses:
            return "incomplete"
        result = "attention" if StepStatus.WARN in statuses else "ok"
        if result == "ok":
            prog = self.states.get("prognosis")
            if (prog is not None
                    and prog.metrics.get("risk") in ("High", "Critical")):
                result = "attention"
        return result

    def snapshot(self) -> dict:
        """Снимок прогона для on_persist (формат файла незавершённой проверки — F9)."""
        return {
            "device": self.ctx.device,
            "serial": self.ctx.serial,
            "started_at": self.started_at,
            "state": self.state.value,
            "selected": sorted(self._selected),
            "media_state": getattr(self.ctx, "media_state", None),
            "media_mark": getattr(self.ctx, "media_mark", None),
            "boot_id": boot_id(),
            "single": self._single,
            "active_s": self.active_seconds(),
            "steps": {
                key: {
                    "status": st.status.value,
                    "summary": st.summary,
                    "metrics": dict(st.metrics),
                    "resume": dict(st.resume),
                    "progress": st.progress,
                    "started_at": st.started_at,
                    "finished_at": st.finished_at,
                }
                for key, st in self.states.items()
            },
        }


# ===========================================================================
# Доступность шагов и оценка времени (F6, план раздел 3)
# ===========================================================================

#: Лёгкие шаги — не нагружают диск, разрешены всегда (правило 2).
LIGHT_STEPS = frozenset({"smart", "error_log", "kernel_log", "latency", "prognosis"})

#: Тяжёлые шаги — читают/пишут весь диск или долго его гоняют.
HEAVY_STEPS = frozenset({"surface", "selftest_long", "benchmark", "flash_f3"})

#: Флешке и карте без данных SMART эти шаги не показываются.
_NO_SMART_HIDDEN = frozenset({"smart", "error_log", "selftest_short",
                              "selftest_long", "prognosis"})

#: Шаги встроенного самотеста диска.
SELFTEST_STEPS = frozenset({"selftest_short", "selftest_long"})

#: Минимум свободного места для benchmark (как в benchmark_manager.validate_target_path).
BENCHMARK_FREE_GB = 2.0

#: Скорости чтения поверхности для оценки, байт/с (десятичные МБ/с: 1 ТБ HDD → ~8333 с).
_SURFACE_SPEED_BPS = {"hdd": 120_000_000, "ssd": 400_000_000, "nvme": 400_000_000,
                      "flash": 40_000_000}  # [ASSUMED] карта через ридер
_SURFACE_SPEED_DEFAULT = _SURFACE_SPEED_BPS["hdd"]

#: Скорость f3write/f3read для оценки flash_f3, байт/с.
_FLASH_F3_SPEED_BPS = 20_000_000


@dataclass
class Availability:
    """Можно ли запускать шаг и что сказать пользователю.

    reason — текст серым рядом с галочкой (при allowed=False) либо пункт
    в окне предупреждения (при needs_confirm=True).

    hidden=True — шаг не показывать вовсе (правило 6: f3 на не-флешке).
    needs_confirm=True — шаг разрешён, но при старте предупредить (правило 9).
    """
    allowed: bool
    reason: str = ""
    hidden: bool = False
    needs_confirm: bool = False


def _step_title(key: str) -> str:
    """Название шага для сообщений gatekeeper'а (таблица шагов плана)."""
    return {
        "smart": _("Состояние диска (SMART)"),
        "error_log": _("Журнал ошибок диска"),
        "kernel_log": _("Ошибки в системном журнале"),
        "latency": _("Скорость отклика"),
        "selftest_short": _("Короткий самотест"),
        "surface": _("Проверка поверхности"),
        "selftest_long": _("Длинный самотест"),
        "benchmark": _("Тест скорости"),
        "flash_f3": _("Проверка флешки на подделку"),
        "prognosis": _("Прогноз"),
    }.get(key, key)


# -- зависимости по умолчанию; в тестах подменяются через AvailabilityContext --

def is_system_disk(snap: Any) -> bool:
    """Диск несёт системные точки монтирования.

    Тот же критерий, что у helper'а _system_mount_block: блокируем, если
    смонтирована системная точка (/ , /boot, /home, ...). Реализация — через
    core.mount_guard: MountEntry.is_system.
    """
    try:
        return any(e.is_system for e in mount_guard.get_mount_points(snap.path))
    except Exception:
        return False


def _default_is_removable(snap: Any) -> bool:
    """«Съёмная флешка»: /sys/block/<name>/removable == "1".

    Отдельного признака флешки в DeviceSnapshot нет ([UNVERIFIED] в плане);
    поля removable тоже нет — читаем sysfs. Файл недоступен -> False.
    """
    name = Path(getattr(snap, "path", "") or "").name
    if not name:
        return False
    try:
        return (Path("/sys") / "block" / name / "removable").read_text().strip() == "1"
    except OSError:
        return False


def _default_supports_selftest(snap: Any) -> bool:
    """Умеет ли диск проверять себя сам.

    Явного поля «поддерживает самотест» ни в DeviceSnapshot, ни в
    DeviceCapabilities нет ([UNVERIFIED] в плане). Берём
    ``snap.supports_selftest``, если оно появится; иначе ``smart_enabled``
    как прокси (без SMART самотест точно не запустится); если и его нет —
    считаем True: по плану правило тогда пропускается, а неподдерживаемый
    самотест сам завершится ошибкой.
    """
    flag = getattr(snap, "supports_selftest", None)
    if flag is None:
        flag = getattr(snap, "smart_enabled", True)
    return bool(flag)


def _default_benchmark_target(snap: Any) -> tuple[bool, str]:
    """(ok, err): есть ли на диске смонтированный раздел с местом >= 2 ГБ.

    Текст ошибки — из validate_target_path, как требует правило 7.
    benchmark_manager импортируется лениво: модуль тянет PyQt6, а
    full_check.py остаётся Qt-free.
    """
    from core.benchmark_manager import validate_target_path  # lazy: PyQt6
    try:
        mounts = mount_guard.get_mount_points(snap.path)
    except Exception:
        mounts = []
    if not mounts:
        return False, _("Диск не подключён: некуда записать тестовый файл. "
                        "Откройте его в файловом менеджере, и проверку "
                        "можно будет выбрать.")
    last_err = ""
    for entry in mounts:
        ok, err = validate_target_path(entry.mountpoint,
                                       required_free_gb=BENCHMARK_FREE_GB)
        if ok:
            return True, ""
        if err:
            last_err = err
    return False, last_err or _(
        "Нет раздела со свободным местом не меньше {gb:.0f} ГБ."
    ).format(gb=BENCHMARK_FREE_GB)


def _default_is_mounted(snap: Any) -> bool:
    try:
        return bool(mount_guard.get_mount_points(snap.path))
    except Exception:
        return False


def is_flash(snap: Any) -> bool:
    """Флешка или карта: скорость на ней меряем только чтением."""
    return getattr(snap, "device_type", "") == "Flash"


def _default_gatekeeper(health_status: str, op_name: str):
    return _gatekeeper_evaluate(health_status, op_name=op_name)


@dataclass
class AvailabilityContext:
    """Зависимости availability() — все подменяемые в тестах.

    Каждая функция принимает snap (DeviceSnapshot или его подмену) и должна
    возвращать значение без исключений; реализации по умолчанию
    консервативно возвращают «нет/False» при любой ошибке.
    """
    is_system_disk: Callable[[Any], bool] = is_system_disk
    is_removable: Callable[[Any], bool] = _default_is_removable
    supports_selftest: Callable[[Any], bool] = _default_supports_selftest
    benchmark_target: Callable[[Any], tuple] = _default_benchmark_target
    is_mounted: Callable[[Any], bool] = _default_is_mounted
    gatekeeper: Callable[[str, str], Any] = _default_gatekeeper


def availability(snap: Any, step_key: str,
                 ctx: Optional[AvailabilityContext] = None) -> Availability:
    """Можно ли запускать шаг step_key по снимку snap.

    Чистая функция: правила раздела 3 плана, первое сработавшее решает.
    ctx=None — зависимости по умолчанию (sysfs, /proc/mounts, gatekeeper).
    """
    ctx = ctx or AvailabilityContext()

    # 1. Нет снимка — запрещено всё, включая лёгкие шаги.
    if snap is None:
        return Availability(
            False, _("Нет данных о диске. Подождите обновления."))

    # 2. Лёгкие шаги — всегда (кроме недоступных флешке без SMART).
    health = getattr(snap, "health_status", "") or ""
    # Картридер часто отвечает невнятно: статус Unknown вместо NoSmart.
    flash_no_data = (health == "Unknown"
                     and getattr(snap, "device_type", "") == "Flash")
    if (health == "NoSmart" or flash_no_data) and step_key in _NO_SMART_HIDDEN:
        return Availability(False, hidden=True)
    if step_key in LIGHT_STEPS:
        return Availability(True)

    # 3. Диск на грани отказа — тяжёлые и короткий самотест запрещены.
    if health in ("Bad", "Failed") \
            and step_key in HEAVY_STEPS | SELFTEST_STEPS:
        return Availability(
            False, _("Диск может отказать. Сначала скопируйте данные."))

    # 4. Подозрение на кабель/контроллер — тяжёлые запрещены.
    if health == "ControllerFault" and step_key in HEAVY_STEPS:
        return Availability(False, _("Сначала проверьте кабель или порт."))

    # 5. Поверхность системного диска читать целиком нельзя.
    if step_key == "surface" and ctx.is_system_disk(snap):
        return Availability(
            False, _("Это системный диск, его нельзя читать целиком, "
                     "пока система с него работает."))

    # 6. f3 — только для съёмных флешек; на остальных дисках шаг скрыт.
    #    Пишет файлы, поэтому флешка должна быть подключена.
    if step_key == "flash_f3":
        if not ctx.is_removable(snap):
            return Availability(False, hidden=True)
        if not ctx.is_mounted(snap):
            return Availability(
                False, _("Флешка или карта не подключена. Откройте её "
                         "в файловом менеджере, и проверку можно будет "
                         "выбрать."))

    # 7. benchmark — нужен смонтированный раздел со свободным местом;
    #    флешку и карту меряем чтением устройства, раздел не нужен.
    if step_key == "benchmark" and not is_flash(snap):
        ok, err = ctx.benchmark_target(snap)
        if not ok:
            return Availability(False, err)

    # 8. Диск без поддержки самотеста.
    if step_key in SELFTEST_STEPS and not ctx.supports_selftest(snap):
        return Availability(False, _("Диск не умеет проверять себя сам."))

    # 9. Износ без критики — разрешён, но старт через предупреждение.
    try:
        decision = ctx.gatekeeper(health, _step_title(step_key))
    except Exception:
        decision = None
    if (decision is not None
            and getattr(decision, "verdict", None) == GatekeeperVerdict.CONFIRM):
        return Availability(
            True,
            _("Диск уже с признаками износа, тяжёлые проверки нагрузят его."),
            needs_confirm=True)

    # 10. Остальное разрешено.
    return Availability(True)


# -- оценка времени ---------------------------------------------------------

def _selftest_minutes(snap: Any, kind: str) -> Optional[int]:
    """Прогнозная длительность самотеста в минутах, если она известна.

    [UNVERIFIED] В DeviceSnapshot сейчас нет polling_minutes из smartctl
    (selftest_log — это журнал прошлых тестов, не прогноз). Если поля
    ``selftest_<kind>_minutes`` или словарь ``selftest_minutes`` появятся —
    читаем их, иначе None и вызывающий берёт запасное значение.
    """
    val = getattr(snap, f"selftest_{kind}_minutes", None)
    if isinstance(val, (int, float)) and val > 0:
        return int(val)
    d = getattr(snap, "selftest_minutes", None)
    if isinstance(d, dict):
        val = d.get(kind)
        if isinstance(val, (int, float)) and val > 0:
            return int(val)
    return None


def _surface_seconds(snap: Any) -> Optional[int]:
    """Оценка surface: capacity / скорость чтения (HDD 120, SSD/NVMe 400 МБ/с)."""
    capacity = getattr(snap, "capacity_bytes", 0) or 0
    if capacity <= 0:
        return None
    dtype = str(getattr(snap, "device_type", "") or "").strip().lower()
    speed = _SURFACE_SPEED_BPS.get(dtype, _SURFACE_SPEED_DEFAULT)
    return int(capacity / speed)


def estimate_step_seconds(key: str, snap: Any) -> Optional[int]:
    """Грубая оценка длительности шага в секундах.

    None — оценить нечем (нет размера диска / свободного места) или ключ
    неизвестен.
    """
    fixed = {"smart": 15, "error_log": 5, "kernel_log": 5, "prognosis": 5,
             "latency": 10,
             "benchmark": 120 if is_flash(snap) else 300}
    if key in fixed:
        return fixed[key]
    if key == "selftest_short":
        minutes = _selftest_minutes(snap, "short") if snap is not None else None
        return minutes * 60 if minutes else 120
    if key == "selftest_long":
        minutes = _selftest_minutes(snap, "long") if snap is not None else None
        if minutes:
            return minutes * 60
        return _surface_seconds(snap)          # иначе как surface
    if key == "surface":
        return _surface_seconds(snap)
    if key == "flash_f3":
        if snap is None:
            return None
        # free_bytes в DeviceSnapshot нет — берём его, если появится,
        # иначе оцениваем по ёмкости диска (верхняя граница свободного места).
        free = getattr(snap, "free_bytes", None) \
            or getattr(snap, "capacity_bytes", 0) or 0
        if free <= 0:
            return None
        return int(free / _FLASH_F3_SPEED_BPS * 2)   # запись + чтение
    return None


def estimate_total_seconds(keys: Iterable[str], snap: Any) -> Optional[int]:
    """Сумма оценок выбранных шагов. Шаги без оценки пропускаются;
    None — если не оценился ни один."""
    total = 0
    seen = False
    for key in keys:
        est = estimate_step_seconds(key, snap)
        if est is None:
            continue
        total += est
        seen = True
    return total if seen else None


def fmt_remaining(seconds: float) -> str:
    """«осталось около …» в человеческих единицах.

    Перенесено из ui/widgets/surface_scan_panel.py — единая копия.
    """
    minutes = seconds / 60.0
    if minutes < 1.5:
        return _("около минуты")
    if minutes < 90:
        return _("~{n} мин").format(n=round(minutes))
    return _("~{n} ч").format(n=round(minutes / 60))


# ---------------------------------------------------------------------------
# F11: итог прогона в историю проверок (план F раздел 5.3)
# ---------------------------------------------------------------------------

# Одиночные шаги, чей итог пишется в историю (start_only): только те,
# что реально испытывают носитель.
_SINGLE_STEP_RECORDABLE = {"flash_f3"}

_VERDICT_TO_RESULT = {
    "ok": "passed",
    "attention": "warning",
    "problem": "failed",
    "incomplete": "aborted",
}


def record_result(runner: FullCheckRunner, record=None) -> bool:
    """Записать итог прогона в историю (одна строка full_check на прогон).

    ``record`` — функция вида ``record_check(device, kind, result,
    metrics=..., dedupe_key=...)``; None — берётся ``record_check``
    (ленивый импорт, чтобы модуль не тянул историю в чистой логике).
    """
    if record is None:
        from core.check_recorder import record_check as record
    verdict = runner.verdict()
    metrics = {
        "verdict": verdict,
        "steps": {
            key: {"status": st.status.value, "summary": st.summary,
                  **{k: v for k, v in st.metrics.items()
                     if isinstance(v, (int, float))
                     or k in ("llm_explanation", "test")}}
            for key, st in runner.states.items()
        },
        "duration_s": int(runner.active_seconds()),
        "stopped_by_user": runner._stopped_by_user,
        # список, а не словарь: _flat/diff_latest не должны сравнивать паспорт
        "passport": [disk_report.passport(runner.ctx.snap)],
    }
    result = _VERDICT_TO_RESULT.get(verdict, "aborted")
    # Повторный _finish того же started_at не плодит строки; «Продолжить»
    # после остановки ставит новое started_at — у него своя итоговая запись.
    dedupe = f"full_check:{runner.ctx.device}:{runner.started_at}"
    try:
        return bool(record(runner.ctx.device, "full_check", result,
                           metrics=metrics, dedupe_key=dedupe))
    except Exception:
        logger.exception("record_result: record_check failed")
        return False
