"""ui/views/full_check_view.py — экран «Полная проверка» (F7).

Экран одного прогона ``core.full_check.FullCheckRunner``: список шагов
с галочками, пояснения тяжёлых шагов, встроенная карта проверки
поверхности (``Collapsible`` + ``SurfaceScanPanel``) и нижняя панель
«Осталось …» + кнопки по состоянию раннера (таблица F7).

Раннер и таймер ``tick`` принадлежат ``runner_host``'у (MainWindow по
F10): у него живут атрибуты ``full_check_runner`` / ``full_check_timer`` /
``monitor``, чтобы прогон переживал уход с экрана. ``runner_host=None`` —
view держит раннер и таймер сам (тесты, диалоги).

Незаконченная проверка (F9/6.7): при выборе диска view читает
``full_check_state`` и предлагает «Продолжить» / «Начать заново».
"""
from __future__ import annotations

import datetime
import logging
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core import check_explain, check_report
from core import device_capabilities
from core import full_check_state as fcs
from core import mount_guard
from core.device_state_store import DeviceSnapshot
from core.benchmark_manager import (
    BenchmarkWorker,
    is_cache_bound_fs,
    validate_target_path,
)
from core.full_check import (
    Availability,
    AvailabilityContext,
    BENCHMARK_FREE_GB,
    FullCheckRunner,
    RunState,
    StepContext,
    StepState,
    StepStatus,
    availability,
    boot_id,
    estimate_step_seconds,
    fmt_remaining,
    is_flash,
)
from core.benchmark_norms import judge as _bench_judge, transport_class
from core.full_check_steps import (
    FlashF3Step,
    ErrorLogStep,
    KernelLogStep,
    LatencyStep,
    PrognosisStep,
    SelftestStep,
    SmartStep,
)
from core.health_gatekeeper import evaluate as gk_evaluate
from core.i18n import _
from core.media_identity import media_capture, media_state
from core.maintenance_manager import CallWorker
from ui import report_actions
from ui.theme_helpers import semantic, secondary_button_qss
from ui.widgets.collapsible import Collapsible
from ui.widgets.slow_blocks_box import SlowBlocksBox
from ui.widgets.surface_scan_panel import SurfaceScanPanel

logger = logging.getLogger(__name__)

_TICK_MS = 1_000

#: Шаги, отмеченные по умолчанию (таблица раздела 2 плана): лёгкие
#: + короткий самотест. Тяжёлые (surface/selftest_long/benchmark/flash_f3)
#: отмечены нет. Ключ вне таблицы (не из плана) считается лёгким — отмечен.
_DEFAULT_CHECKED = frozenset({
    "smart", "error_log", "kernel_log", "latency",
    "selftest_short", "prognosis",
})

#: Порядок строк — таблица раздела 2 плана.
_STEP_ORDER = (
    "smart", "error_log", "kernel_log", "latency", "selftest_short",
    "surface", "selftest_long", "benchmark", "flash_f3", "prognosis",
)


def _step_title(key: str) -> str:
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


def _heavy_explain(key: str, est_text: str, flash: bool = False) -> str:
    """Пояснение под тяжёлым шагом (тексты раздела 2 плана, дословно)."""
    t = est_text or _("несколько часов")
    if key == "surface":
        text = _("Читает весь диск и ищет медленные и нечитаемые места. "
                 "Ничего не записывает. Займёт {t}, всё это время "
                 "диск работает на полную.").format(t=t)
        # У флешки шаги выше сам носитель не проверяют.
        return text if flash else text + " " + _(
            "Для первой проверки достаточно шагов выше.")
    if key == "selftest_long":
        return _("Диск сам проверяет всю свою поверхность. Займёт {t}. "
                 "Приостановить нельзя: при паузе тест прервётся и потом "
                 "начнётся сначала.").format(t=t)
    if key == "benchmark" and flash:
        return _("Измеряет скорость чтения. Ничего не записывает, "
                 "открывать карту в файловом менеджере не нужно. "
                 "Спросит пароль администратора.")
    if key == "benchmark":
        return _("Измеряет скорость чтения и записи. Создаёт на диске "
                 "временный файл около 2 ГБ и потом удаляет его. Нужен "
                 "подключённый раздел со свободным местом.")
    if key == "flash_f3":
        return _("Только для флешек. Заполняет свободное место файлами, "
                 "сверяет их и удаляет. Показывает, не подделка ли флешка "
                 "(меньше заявленного объёма).") + " " + _(
                     "Система может предупредить, что на флешке кончается "
                     "место. Это нормально: после проверки тестовые файлы "
                     "удаляются.")
    return ""


# Иконка и цвет статуса — как у check_row из ui/widgets/wizard.py.
_ICON_BY_STATUS = {
    StepStatus.PENDING: ("•", "muted"),
    StepStatus.RUNNING: ("⟳", "info"),
    StepStatus.PAUSED: ("⏸", "warn"),
    StepStatus.OK: ("✓", "ok"),
    StepStatus.WARN: ("⚠", "warn"),
    StepStatus.FAIL: ("✗", "error"),
    StepStatus.ERROR: ("✗", "error"),
    StepStatus.SKIPPED: ("—", "muted"),
    StepStatus.UNAVAILABLE: ("·", "muted"),
}

_TERMINAL = (StepStatus.OK, StepStatus.WARN, StepStatus.FAIL, StepStatus.ERROR)

# Живые CallWorker (QThread), пережившие свой view: удалить работающий
# поток — «QThread: Destroyed while thread is still running» = abort.
# Держим ссылку, пока done не снимет.
_retired_workers: list = []


def _retire_worker(w) -> None:
    _retired_workers.append(w)

    def _drop(*_a):
        try:
            _retired_workers.remove(w)
        except ValueError:
            pass
        w.deleteLater()

    w.done.connect(_drop)


def _fmt_elapsed(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return "{m}:{s:02d}".format(m=seconds // 60, s=seconds % 60)


def _verdict_texts(verdict: str) -> str:
    return {
        "ok": _("Диск в порядке"),
        "attention": _("Есть замечания"),
        "problem": _("Скопируйте важные данные"),
        "incomplete": _("Проверка не закончена"),
    }.get(verdict, verdict)


def _verdict_tone(verdict: str) -> str:
    return {"ok": "ok", "attention": "warn",
            "problem": "error", "incomplete": "warn"}.get(verdict, "muted")


class SurfaceStep:
    """Шаг «Проверка поверхности» — адаптер SurfaceScanPanel под протокол Step.

    Панель сама ведёт опрос скана и читает файл результата; шаг только
    запускает/снимает прогресс/останавливает. pause_mode="resume" —
    продолжает с места по resume.lba.
    """

    key = "surface"
    pause_mode = "resume"

    def __init__(self, panel: SurfaceScanPanel):
        self._panel = panel
        self._start_after_stop = False

    def start(self, ctx: StepContext, state: StepState) -> None:
        # «Пауза» и сразу «Продолжить»: прежний скан ещё останавливается —
        # запустит poll(), когда придёт ответ.
        self._start_after_stop = self._panel.is_stopping()
        if self._start_after_stop:
            return
        # Пустой resume — новая проверка: старый прерванный файл не трогаем,
        # иначе начало диска осталось бы непроверенным.
        resume = state.resume
        lba = resume.get("lba")
        if resume and self._panel.can_stop():
            return              # скан пережил закрытие программы — следим дальше
        since = resume.get("since")
        if since is not None and self._panel.result_touched_since(since):
            if self._panel.is_finished():
                return          # закончился без нас — poll() возьмёт итог
            lba = self._panel.resume_point() or lba
        state.summary = _("проверка поверхности запускается")
        # Без диалога: пользователь уже предупреждён окном F8 и явно
        # запустил проверку — второй QMessageBox был бы двойным.
        self._panel.start_scan(lba, confirm=False)
        if not self._panel.is_running() and not self._panel.is_finished():
            state.status = StepStatus.ERROR
            state.summary = _("проверка поверхности не запустилась")

    def poll(self, ctx: StepContext, state: StepState) -> None:
        # Панель гоняет свой таймер только пока видима (hideEvent его
        # останавливает): check_status — single-flight разовый опрос,
        # чтобы прогресс шёл и при свёрнутой карте.
        nudge = getattr(self._panel, "check_status", None)
        if nudge is not None:
            try:
                nudge()
            except Exception:
                logger.exception("SurfaceStep: check_status failed")
        if self._start_after_stop:
            self.start(ctx, state)
            return
        state.progress = self._panel.progress_percent()
        if self._panel.is_finished():
            res = self._panel.result_summary() or {}
            for k, v in res.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    state.metrics[k] = v
            state.progress = 100
            bad = int(res.get("bad") or 0)
            slow = int(res.get("slow") or 0)
            if bad:
                state.status = StepStatus.FAIL
                state.summary = _("нечитаемых мест: {n}").format(n=bad)
            elif slow:
                state.status = StepStatus.WARN
                state.summary = _("медленных мест: {n}").format(n=slow)
            else:
                state.status = StepStatus.OK
                state.summary = _("плохих и медленных мест не найдено")
        elif not self._panel.is_running():
            self._keep_place(state)
            state.status = StepStatus.ERROR
            state.summary = (_("проверка поверхности прервалась")
                             if state.progress else
                             _("проверка поверхности не запустилась"))
        elif state.progress:
            state.summary = ""          # «запускается» → «идёт…»

    def pause(self, ctx: StepContext, state: StepState) -> None:
        if not self._panel.can_stop():
            # Скан ещё запускается: остановить нечего, а «пауза» при живом
            # скане была бы неправдой — раннер оставит шаг идущим.
            raise RuntimeError("surface scan is not confirmed yet")
        state.resume = {"lba": self._panel.resume_point()}
        self._panel.stop_scan()

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        self._keep_place(state)
        self._panel.stop_scan()

    def _keep_place(self, state: StepState) -> None:
        """Место для «Продолжить». Без прогресса файл — от прежней проверки."""
        lba = self._panel.resume_point() if state.progress else None
        if lba is not None:
            state.resume = {"lba": lba}


def _pick_benchmark_dir(snap) -> Optional[str]:
    """Точка монтирования раздела этого диска с местом >= 2 ГБ или None.

    Предпочитает ФС с прямым доступом к диску: на FUSE/tmpfs/overlay
    fio --direct=1 молча игнорируется и цифры чтения получаются из
    page cache, а не с диска. Если подходят только кэш-зависимые
    точки — возвращает первую из них: BenchmarkStep тогда уйдёт в
    raw-режим (честное чтение блочного устройства через helper).
    """
    if snap is None:
        return None
    try:
        mounts = mount_guard.get_mount_points(snap.path)
    except Exception:
        return None
    cached_first = None
    for entry in mounts:
        try:
            ok, _err = validate_target_path(
                entry.mountpoint, required_free_gb=BENCHMARK_FREE_GB)
        except Exception:
            continue
        if not ok:
            continue
        try:
            if is_cache_bound_fs(entry.mountpoint):
                if cached_first is None:
                    cached_first = entry.mountpoint
                continue
        except Exception:
            pass
        return entry.mountpoint
    return cached_first


class BenchmarkStep:
    """Шаг «Тест скорости» — адаптер BenchmarkWorker (QThread) под Step.

    Воркер сам гоняет fio в своём потоке; сигналы складывают итог в
    поля шага, а poll() переносит их в StepState. pause_mode="restart":
    fio умеет только прерваться — после паузы бенчмарк начнётся заново.
    Итог проверки записывается так же, как BenchmarkView._record_report.
    """

    key = "benchmark"
    pause_mode = "restart"

    def __init__(self, *, get_snap, pick_dir=None, worker_cls=None,
                 record=None, parent=None, helper_path=None):
        self._get_snap = get_snap
        self._pick_dir = pick_dir or _pick_benchmark_dir
        self._worker_cls = worker_cls or BenchmarkWorker
        self._record = record
        self._parent = parent
        self._helper_path = helper_path
        self._worker = None
        self._report = None          # benchmark_finished / _aborted
        self._aborted = False
        self._failed = None          # (code, message)
        self._read_only = False      # флешка/карта: только чтение устройства
        self._raw_mode = False       # целевая ФС кэш-зависима → честный
                                     # замер блочного устройства

    # -- протокол Step --------------------------------------------------

    def start(self, ctx: StepContext, state: StepState) -> None:
        old_worker, self._worker = self._worker, None
        if old_worker is not None:
            try:
                old_worker.request_abort()
            except Exception as _exc:
                logger.debug("start: %s", _exc)
        self._report = None
        self._failed = None
        self._aborted = False
        snap = ctx.snap if ctx.snap is not None else self._get_snap()
        self._read_only = is_flash(snap)
        target = "" if self._read_only else self._pick_dir(snap)
        if not target and not self._read_only:
            state.status = StepStatus.ERROR
            state.summary = _("нет раздела с местом для тестового файла")
            return
        try:
            self._raw_mode = self._read_only or is_cache_bound_fs(target)
        except Exception:
            self._raw_mode = False
        # Старые карты бывают меньше обычного 1 ГБ тестовой области.
        extra = {"fio_file_size": "64M"} if self._read_only else {}
        health = str(getattr(snap, "health_status", "") or "")
        decision = gk_evaluate(health, op_name="Benchmark")
        worker = self._worker_cls(
            device=ctx.device, health_status=health,
            target_dir="" if self._raw_mode else target,
            gatekeeper_decision=decision,
            raw_device=ctx.device if self._raw_mode else None,
            helper_path=self._helper_path if self._raw_mode else None,
            parent=self._parent, **extra)
        # Привязка к воркеру: запоздалые сигналы предыдущего прогона
        # (pause → resume) не должны портить состояние нового — ревью #2.
        worker.benchmark_progress.connect(
            lambda *a, w=worker: self._on_progress(state, w, *a))
        worker.benchmark_finished.connect(
            lambda rep, w=worker: self._set_outcome(w, "finished", rep))
        worker.benchmark_aborted.connect(
            lambda rep, w=worker: self._set_outcome(w, "aborted", rep))
        worker.benchmark_failed.connect(
            lambda code, msg, w=worker:
                self._set_outcome(w, "failed", (code, msg)))
        self._worker = worker
        state.summary = _("запускаю тест скорости")
        worker.start()

    def poll(self, ctx: StepContext, state: StepState) -> None:
        if self._failed is not None:
            code, msg = self._failed
            state.status = StepStatus.ERROR
            state.summary = str(msg or code)[:80]
            self._retire()
            return
        if self._report is None:
            return
        report, self._report = self._report, None
        aborted = self._aborted or bool(report.get("aborted"))
        self._record_report(report)
        self._retire()
        if aborted:
            state.status = StepStatus.SKIPPED
            state.summary = _("прервано пользователем")
            return
        state.progress = 100
        for r in report.get("results") or []:
            if r.get("error"):
                continue
            for k in ("read_mbps", "write_mbps", "read_iops",
                      "write_iops", "latency_us"):
                v = r.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    state.metrics[k] = v
            state.metrics["test"] = str(r.get("label") or "")
            break
        mbps = float(state.metrics.get("read_mbps") or 0.0)
        if report.get("partial_failures"):
            state.status = StepStatus.WARN
            rows = report.get("results") or []
            errors = [e for r in rows
                      for e in (r.get("error"), r.get("write_error")) if e]
            failed = [r for r in rows
                      if r.get("error") or r.get("write_error")]
            names = ", ".join(str(r.get("label") or "?") for r in failed)
            if not failed:
                state.summary = _("часть тестов завершилась ошибкой")
            elif all(e == "fio timeout" for e in errors):
                state.summary = _("не уложились во время замеры: {names} — "
                                  "на медленном носителе так бывает").format(
                                      names=names)
            else:
                state.summary = _("замеры завершились ошибкой: {names}").format(
                    names=names)
            return
        if self._read_only and mbps > 0:
            # Нормы USB 3 — для дисков: исправная карта медленнее их.
            state.status = StepStatus.OK
            state.summary = _("чтение {mbps} МБ/с; обычная скорость зависит "
                              "от карты и ридера").format(mbps=f"{mbps:.0f}")
            return
        snap = ctx.snap if ctx.snap is not None else self._get_snap()
        kind = str(getattr(snap, "device_type", "") or "")
        raw_tr = str(getattr(snap, "transport", "") or "")
        tr = transport_class(ctx.device, kind, raw_tr) or raw_tr
        verdict, text = _bench_judge(kind, tr, mbps, mib=True)
        if verdict in ("slow", "suspicious"):
            state.status = StepStatus.WARN
        else:                                     # ok | unknown
            state.status = StepStatus.OK
        suffix = _(" (прямой замер устройства)") if self._raw_mode else ""
        state.summary = (
            _("{mbps} МБ/с — {verdict}").format(mbps=f"{mbps:.0f}",
                                               verdict=text)
            if mbps > 0 else text) + suffix

    def pause(self, ctx: StepContext, state: StepState) -> None:
        if self._worker is not None:
            self._worker.request_abort()

    def cancel(self, ctx: StepContext, state: StepState) -> None:
        if self._worker is not None:
            self._worker.request_abort()

    # -- внутреннее -----------------------------------------------------

    def _set_outcome(self, worker, what: str, payload) -> None:
        if worker is not self._worker:
            return                         # сигнал старого воркера
        if what == "failed":
            self._failed = payload
        else:
            self._report = payload
            self._aborted = what == "aborted"

    def _on_progress(self, state: StepState, worker, stage, percent, iops,
                     read_mbps, write_mbps, temperature) -> None:
        if worker is not self._worker:
            return                         # прогресс старого воркера
        if state.status != StepStatus.RUNNING:
            return
        try:
            state.progress = int(percent)
        except (TypeError, ValueError):
            return
        for k, v in (("read_mbps", read_mbps), ("write_mbps", write_mbps),
                     ("iops", iops)):
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                state.metrics[k] = v

    def _record_report(self, report: dict) -> None:
        """Тот же формат, что у BenchmarkView._record_report (W5)."""
        device = report.get("device")
        # Запись не мерили — не пишем в историю «0 МБ/с». Прочие нули
        # оставляем: чтение медленнее 0,01 МБ/с округляется до нуля.
        keys = ("read_mbps", "read_iops", "latency_us")
        if not report.get("write_skipped"):
            keys += ("write_mbps", "write_iops")
        metrics = {
            r["label"]: {k: r.get(k) for k in keys}
            for r in report.get("results", [])
            if r.get("label") and not r.get("error")
        }
        if not device or not metrics:
            return
        outcome = ("aborted" if report.get("aborted")
                   else "partial" if report.get("partial_failures")
                   else "info")
        rec = self._record
        if rec is None:
            try:
                from core.check_recorder import record_check as rec
            except Exception:
                return
        try:
            rec(device, "benchmark", outcome, metrics)
        except Exception:
            logger.exception("BenchmarkStep: record failed")

    def _retire(self) -> None:
        w, self._worker = self._worker, None
        if w is not None:
            try:
                w.deleteLater()
            except (AttributeError, RuntimeError):
                pass


class _StepRow(QFrame):
    """Одна строка шага: галочка, название, статус, прогресс, время,
    «Только этот»; под строкой — причина недоступности и пояснение."""

    only_requested = pyqtSignal(str)

    def __init__(self, key: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.key = key
        self._allowed = True
        self._est_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 4, 6, 4)
        lay.setSpacing(2)

        top = QHBoxLayout()
        top.setSpacing(8)
        self.checkbox = QCheckBox()
        self.checkbox.setAccessibleName(_step_title(key))
        top.addWidget(self.checkbox, 0)

        self.title_label = QLabel(_step_title(key))
        top.addWidget(self.title_label, 1)

        self.status_icon = QLabel("")
        self.status_icon.setFixedWidth(22)
        self.status_icon.setStyleSheet("font-weight: 700; font-size: 15px;")
        top.addWidget(self.status_icon, 0)

        self.status_label = QLabel("")
        top.addWidget(self.status_label, 0)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setFixedHeight(12)
        self.progress.setMaximumWidth(160)
        self.progress.setVisible(False)
        top.addWidget(self.progress, 0)

        self.time_label = QLabel("")
        self.time_label.setStyleSheet(f"color: {semantic('muted')};")
        top.addWidget(self.time_label, 0)

        self.only_button = QPushButton(_("Только этот"))
        self.only_button.setAccessibleName(
            _("Запустить только шаг «{t}»").format(t=_step_title(key)))
        self.only_button.clicked.connect(
            lambda _c=False, k=key: self.only_requested.emit(k))
        top.addWidget(self.only_button, 0)
        lay.addLayout(top)

        self.reason_label = QLabel("")
        self.reason_label.setWordWrap(True)
        self.reason_label.setStyleSheet(
            f"color: {semantic('warn')}; font-size: 11px;"
            " margin-left: 24px;")
        self.reason_label.setVisible(False)
        lay.addWidget(self.reason_label)

        self.explain_label = QLabel("")
        self.explain_label.setWordWrap(True)
        self.explain_label.setStyleSheet(
            f"color: {semantic('muted')}; font-size: 11px;"
            " margin-left: 24px;")
        self.explain_label.setVisible(False)
        lay.addWidget(self.explain_label)

    # ------------------------------------------------------------------

    def set_availability(self, av: Availability) -> None:
        """Серый текст причины и выключенная галочка для запрещённого шага."""
        self._allowed = av.allowed
        self.setVisible(not av.hidden)
        if not av.allowed and av.reason:
            self.reason_label.setText(av.reason)
            self.reason_label.setVisible(True)
        else:
            self.reason_label.setText("")
            self.reason_label.setVisible(False)

    def set_estimate(self, seconds: Optional[int], flash: bool = False) -> None:
        self._est_text = fmt_remaining(seconds) if seconds else ""
        explain = _heavy_explain(self.key, self._est_text, flash)
        self.explain_label.setText(explain)
        self.explain_label.setVisible(bool(explain))

    def set_state(self, st: StepState, locked: bool) -> None:
        """Обновить статус-иконку/текст/прогресс/время по StepState."""
        icon, role = _ICON_BY_STATUS.get(st.status, ("•", "muted"))
        self.status_icon.setText(icon)
        self.status_icon.setStyleSheet(
            f"color: {semantic(role)}; font-weight: 700; font-size: 15px;")

        if st.status == StepStatus.RUNNING:
            text = st.summary or _("идёт…")
        elif st.status == StepStatus.PAUSED:
            text = _("пауза")
        elif st.status == StepStatus.PENDING:
            text = _("ждёт")
        elif st.status == StepStatus.SKIPPED:
            text = _("не выбрано")
        elif st.status == StepStatus.UNAVAILABLE:
            text = ""
        else:
            text = st.summary or ""
        self.status_label.setText(text)

        active = st.status in (StepStatus.RUNNING, StepStatus.PAUSED)
        self.progress.setVisible(active)
        self.progress.setValue(st.progress)

        if st.status in _TERMINAL and st.started_at and st.finished_at:
            self.time_label.setText(_fmt_elapsed(st.finished_at - st.started_at))
        elif st.status in (StepStatus.PENDING, StepStatus.RUNNING,
                           StepStatus.PAUSED):
            self.time_label.setText(self._est_text)
        else:
            self.time_label.setText("")

        idle = not locked
        self.checkbox.setEnabled(idle and self._allowed)
        self.only_button.setVisible(idle and self._allowed)


class FullCheckView(QWidget):
    """Экран «Полная проверка» для одного диска."""

    back_requested = pyqtSignal()
    safe_copy_requested = pyqtSignal(str)      # device path
    history_requested = pyqtSignal(str)        # device path
    report_requested = pyqtSignal(int, str)    # check_id, device path

    def __init__(self, store, history_store=None, app_cfg=None,
                 runner_host=None, *,
                 availability_ctx: Optional[AvailabilityContext] = None,
                 helper_path: Optional[str] = None,
                 op_mode_mgr=None,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._store = store
        self._op_mode_mgr = op_mode_mgr
        self._verify_wizard = None
        self._can_repair = False      # HDD не через USB-мост
        self._helper_path = helper_path
        self._history_store = history_store
        self._app_cfg = app_cfg
        self._host = runner_host
        self._availability_ctx = availability_ctx

        self._device: Optional[str] = None
        self._snap: Optional[DeviceSnapshot] = None
        self._serial = ""
        self._runner: Optional[FullCheckRunner] = None
        self._prev_changed = None
        self._timer: Optional[QTimer] = None
        self._inhibitor = None          # SleepInhibitor — лениво при старте
        self._workers: list = []
        self._check_marks: dict = {}    # device -> (identity, state, mark) на старте прогона
        self._step_objs: dict = {}
        self._unfinished: Optional[dict] = None   # запись full_check_state
        self._prev_surface_status = None

        self._build_ui()
        if store is not None:
            try:
                store.device_updated.connect(self._on_device_updated)
            except (TypeError, RuntimeError, AttributeError):
                pass
        self.destroyed.connect(lambda *_: self._on_destroyed())

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(8)

        top = QHBoxLayout()
        self.btn_back = QPushButton()
        self.btn_back.setText(_("← Сводка"))
        self.btn_back.setAccessibleName(_("Назад к сводке"))
        self.btn_back.setStyleSheet(secondary_button_qss())
        self.btn_back.clicked.connect(self.back_requested.emit)
        top.addWidget(self.btn_back, 0)
        self._title = QLabel(_("Комплексная проверка"))
        self._title.setStyleSheet("font-size: 15px; font-weight: bold;")
        top.addWidget(self._title, 1)
        root.addLayout(top)

        # Незаконченная проверка из прошлого запуска (6.7).
        self.unfinished_box = QFrame()
        self.unfinished_box.setFrameShape(QFrame.Shape.StyledPanel)
        ub = QHBoxLayout(self.unfinished_box)
        ub.setContentsMargins(10, 8, 10, 8)
        self.unfinished_label = QLabel("")
        self.unfinished_label.setWordWrap(True)
        ub.addWidget(self.unfinished_label, 1)
        self.btn_unfinished_continue = QPushButton(_("Продолжить"))
        self.btn_unfinished_continue.clicked.connect(self._on_restore)
        ub.addWidget(self.btn_unfinished_continue, 0)
        self.btn_unfinished_discard = QPushButton(_("Начать заново"))
        self.btn_unfinished_discard.clicked.connect(self._on_discard)
        ub.addWidget(self.btn_unfinished_discard, 0)
        self.unfinished_box.setVisible(False)
        root.addWidget(self.unfinished_box)

        # Итог прогона — виден только на FINISHED/STOPPED.
        self.verdict_box = QFrame()
        self.verdict_box.setFrameShape(QFrame.Shape.StyledPanel)
        vb = QVBoxLayout(self.verdict_box)
        vb.setContentsMargins(10, 8, 10, 8)
        self.verdict_label = QLabel("")
        self.verdict_label.setStyleSheet("font-size: 15px; font-weight: bold;")
        vb.addWidget(self.verdict_label)
        self.verdict_details = QLabel("")
        self.verdict_details.setWordWrap(True)
        vb.addWidget(self.verdict_details)
        act = QHBoxLayout()
        self.btn_verdict_action = QPushButton("")
        self.btn_verdict_action.clicked.connect(self._on_verdict_action)
        act.addWidget(self.btn_verdict_action, 0)
        act.addStretch(1)
        vb.addLayout(act)
        self.verdict_box.setVisible(False)
        root.addWidget(self.verdict_box)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        self._rows_layout = QVBoxLayout(inner)
        self._rows_layout.setSpacing(4)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

        # Карта поверхности под строкой surface — свёрнута по умолчанию.
        self.surface_panel = SurfaceScanPanel(
            self._store, helper_path=self._helper_path, parent=self)
        for name in ("_btn_scan_start", "_btn_scan_stop"):
            btn = getattr(self.surface_panel, name, None)
            if btn is not None:
                btn.setVisible(False)
        self._surface_collapsible = Collapsible(_("Карта поверхности"))
        self._surface_collapsible.set_content(self.surface_panel)
        self._surface_collapsible.setVisible(False)

        # Лечение поверхности: быстрое (только медленные места) и полное.
        self.repair_box = QWidget()
        rep = QHBoxLayout(self.repair_box)
        rep.setContentsMargins(24, 0, 6, 4)
        self.slow_box = SlowBlocksBox(
            self.surface_panel, self._store, call_async=self._run_async,
            helper_path=self._helper_path, op_mode_mgr=self._op_mode_mgr,
            app_cfg=self._app_cfg)
        self.slow_box.busy_changed.connect(self._refresh)
        rep.addWidget(self.slow_box, 1, Qt.AlignmentFlag.AlignTop)
        self.btn_verify = QPushButton(_("Полная проверка записью…"))
        self.btn_verify.setToolTip(
            _("Записывает и перечитывает каждый участок диска, данные "
              "сохраняются. Долго: многие часы."))
        self.btn_verify.clicked.connect(self._on_verify)
        rep.addWidget(self.btn_verify, 0, Qt.AlignmentFlag.AlignTop)
        self.repair_box.setVisible(False)

        # Нижняя панель: оценка времени + кнопки по состоянию раннера.
        bottom = QHBoxLayout()
        self.remaining_label = QLabel("")
        self.remaining_label.setStyleSheet(f"color: {semantic('muted')};")
        bottom.addWidget(self.remaining_label, 1)

        self.btn_safe_copy = QPushButton(_("Скопировать данные"))
        self.btn_safe_copy.setAccessibleName(_("Перейти к копированию данных"))
        self.btn_safe_copy.clicked.connect(self._on_safe_copy)
        bottom.addWidget(self.btn_safe_copy, 0)

        self.btn_start = QPushButton(_("Запустить"))
        self.btn_start.clicked.connect(self._on_start)
        bottom.addWidget(self.btn_start, 0)

        self.btn_pause = QPushButton(_("Пауза"))
        self.btn_pause.clicked.connect(self._on_pause_resume)
        bottom.addWidget(self.btn_pause, 0)

        self.btn_stop = QPushButton(_("Остановить"))
        self.btn_stop.clicked.connect(self._on_stop)
        bottom.addWidget(self.btn_stop, 0)

        self.btn_report = QPushButton(_("Скачать отчёт"))
        self.btn_report.clicked.connect(self._on_report)
        bottom.addWidget(self.btn_report, 0)

        self.btn_history = QPushButton(_("Открыть отчёт"))
        self.btn_history.clicked.connect(self._on_history)
        bottom.addWidget(self.btn_history, 0)

        self.btn_again = QPushButton(_("Проверить ещё раз"))
        self.btn_again.clicked.connect(self._on_again)
        bottom.addWidget(self.btn_again, 0)
        root.addLayout(bottom)

        self.step_rows: dict[str, _StepRow] = {}

    # ------------------------------------------------------------------
    # Runner ownership (runner_host по F10 держит прогон между экранами)
    # ------------------------------------------------------------------

    @property
    def runner(self) -> Optional[FullCheckRunner]:
        return self._runner

    def _ensure_runner(self) -> FullCheckRunner:
        if self._runner is not None:
            return self._runner
        runner = (getattr(self._host, "full_check_runner", None)
                  if self._host is not None else None)
        if runner is None:
            runner = self._create_runner()
            if self._host is not None:
                try:
                    self._host.full_check_runner = runner
                except (AttributeError, RuntimeError):
                    pass
        self._wire_runner(runner)
        self._runner = runner
        return runner

    def _wire_runner(self, runner: FullCheckRunner) -> None:
        prev = getattr(runner, "on_changed", None)
        self._prev_changed = prev

        def _changed(key):
            if prev is not None and prev is not _changed:
                try:
                    prev(key)
                except Exception:
                    logger.exception("full_check: chained on_changed failed")
            self._refresh()

        runner.on_changed = _changed

    def _ensure_timer(self) -> QTimer:
        if self._timer is not None:
            return self._timer
        timer = (getattr(self._host, "full_check_timer", None)
                 if self._host is not None else None)
        if timer is None:
            parent = self._host if isinstance(self._host, QObject) else self
            timer = QTimer(parent)
            timer.setInterval(_TICK_MS)
            if self._host is not None:
                try:
                    self._host.full_check_timer = timer
                except (AttributeError, RuntimeError):
                    pass
        try:
            timer.timeout.connect(self._on_tick)
        except (TypeError, RuntimeError):
            pass
        self._timer = timer
        return timer

    def _create_runner(self) -> FullCheckRunner:
        steps = self._create_steps()
        serial = self._serial
        ctx = StepContext(device=self._device or "", serial=serial,
                          snap=self._snap, run_async=self._run_async)
        # on_changed выставит _wire_runner (он же цепляет колбэк хоста,
        # если раннер пришёл готовым от runner_host).
        return FullCheckRunner(
            steps, ctx,
            on_persist=(fcs.make_persist(serial) if serial else None),
            record=self._do_record_check)

    def _create_steps(self) -> list:
        hist = self._history_store
        snap = self._snap
        steps = [
            SmartStep(refresh=self._refresh_monitor,
                      get_snap=lambda: self._snap),
            ErrorLogStep(error_events=(hist.error_events
                                       if hist is not None else None)),
            KernelLogStep(),
            LatencyStep(),
            SelftestStep("short", helper_path=self._helper_path),
            SurfaceStep(self.surface_panel),
            SelftestStep(
                "long", helper_path=self._helper_path,
                estimated_s=estimate_step_seconds("selftest_long", snap)),
            BenchmarkStep(get_snap=lambda: self._snap,
                          record=self._do_record_check, parent=self,
                          helper_path=self._helper_path),
            FlashF3Step(),
            PrognosisStep(history_store=hist, app_cfg=self._app_cfg),
        ]
        self._step_objs = {s.key: s for s in steps}
        return steps

    def _refresh_monitor(self) -> None:
        """SmartStep.refresh: попросить монитор обновить снимок сейчас."""
        mon = None
        if self._host is not None:
            mon = (getattr(self._host, "monitor", None)
                   or getattr(self._host, "_monitor", None))
        if mon is None:
            return
        try:
            if hasattr(mon, "isRunning") and mon.isRunning():
                mon.request_refresh()
            elif hasattr(mon, "start_monitoring"):
                mon.start_monitoring()
            elif hasattr(mon, "request_refresh"):
                mon.request_refresh()
        except Exception:
            logger.exception("full_check: monitor refresh failed")

    def _start_checked_run(self, start_fn, runner=None) -> None:
        """Снять метки носителя и только потом стартовать прогон.

        Метки снимаются в воркере (udev/blkid — подпроцессы, в UI-потоке
        висели бы) и привязываются к этому запуску токеном: запоздалый
        ответ от прошлого клика чужие метки не перезаписывает.
        ``runner`` — раннер, для которого снимали метки: пока ответ шёл,
        его могли заменить (диск A→B→A) — стартовать сироту нельзя.
        ``media_capture`` → None значит, что носитель сменился посреди
        съёма — прогон с шагами, пишущими на карту (f3), не стартуем.
        """
        device = self._device
        token = object()
        self._marks_token = token
        snap_state = getattr(self._snap, "media_state", "") or ""

        def done(marks):
            if self._marks_token is not token or self._device != device \
                    or (runner is not None and self._runner is not runner):
                return  # более новый запуск/диск/раннер — ответ протух
            # Двойная сверка: со снимком на старте съёма И с живым sysfs
            # при доставке — карту могли сменить между ними.
            live_state = media_state(device)
            if marks is None or isinstance(marks, Exception) \
                    or (snap_state and marks[1] != snap_state) \
                    or (marks[1] and marks[1] != live_state):
                logger.info("full_check refused: media at %s changed "
                            "before run", device)
                QMessageBox.warning(
                    self, _("Внимание"),
                    _("Носитель на этом месте сменился. Ничего не стёрто. "
                      "Если вы меняли карту — откройте мастер заново."))
                self._refresh()
                return
            self._check_marks[device] = marks
            if runner is not None:
                # Идентичность носителя — на раннер: snapshot() уносит её
                # в файл незавершённой проверки (сверка при continue).
                runner.ctx.media_state = marks[1]
                runner.ctx.media_mark = marks[2]
            if start_fn():
                self._acquire_inhibit()
            self._refresh()

        self._run_async(lambda: media_capture(device), done)

    def _do_record_check(self, device: str, kind: str, result: str,
                         metrics=None, dedupe_key=None) -> bool:
        """F11: прокси к record_check — ленивый импорт, чтобы view без
        истории (тесты/standalone) не тянул глобальное хранилище."""
        try:
            from core.check_recorder import record_check
            state = mark = None
            # Метки сняты до старта прогона (_start_checked_run) — без
            # синхронного съёма тут: udev в UI-потоке недопустим.
            marks = self._check_marks.get(device)
            if marks:
                _ident, state, mark = marks
            return record_check(device, kind, result, metrics=metrics,
                                dedupe_key=dedupe_key,
                                media_mark=mark, media_state=state)
        except Exception:
            logger.exception("full_check: record_check failed")
            return False

    # ------------------------------------------------------------------
    # Device
    # ------------------------------------------------------------------

    def set_device(self, path: str) -> None:
        runner = self._runner or getattr(
            self._host, "full_check_runner", None)
        if runner is not None and runner.ctx.device != path \
                and runner.state in (RunState.IDLE, RunState.FINISHED,
                                     RunState.STOPPED):
            # Прогон другого диска закончился/не начинался — новый раннер.
            self._drop_runner()
            runner = None
        # Чужой живой прогон (F10 сам не пустит сюда — страховка): показываем
        # его как есть — отчёты и safe_copy должны идти по диску, который
        # реально проверяется (ревью #5).
        dev = (runner.ctx.device if runner is not None else path) or path
        # До _ensure_runner: новый раннер берёт диск и серийник отсюда.
        self._device = dev
        self._snap = (self._store.device(dev)
                      if self._store is not None else None)
        self._serial = getattr(self._snap, "serial", "") or ""
        model = getattr(self._snap, "model", "") or Path(dev).name
        self._title.setText(
            _("Комплексная проверка · {m} ({d})").format(
                m=model, d=Path(dev).name))
        runner = self._ensure_runner()
        runner.ctx.snap = self._snap
        # Панель при смене диска сбрасывается: посреди прогона это выглядело
        # бы как оборвавшийся скан.
        if dev == path and runner.state not in (
                RunState.RUNNING, RunState.PAUSING, RunState.PAUSED):
            self.surface_panel.set_device(path)
            try:
                dtype = getattr(self._snap, "device_type", "") or ""
                caps = device_capabilities.detect(path, dtype)
            except Exception:  # noqa: BLE001 — sysfs может быть недоступен
                logger.exception("device_capabilities.detect failed for %s",
                                 path)
                caps = None
            self.surface_panel.set_capability(
                caps.surface_scan if caps is not None else None)
            remap = getattr(caps, "remap", None)
            self._can_repair = bool(remap is not None and remap.available)
            self.slow_box.set_device(path)

        self._rebuild_rows()
        self._apply_availability()
        self._apply_default_checks()
        self._update_safe_copy()
        self._ensure_timer()
        self._load_unfinished()
        self._refresh()

    def _load_unfinished(self) -> None:
        """Незаконченная проверка этого диска — показать баннер (6.7)."""
        rec = None
        if self._runner is not None and self._runner.state == RunState.IDLE:
            rec = fcs.load(self._serial)
        self._unfinished = rec
        if rec is None:
            return
        date = datetime.datetime.fromtimestamp(rec["started_at"])
        self.unfinished_label.setText(
            _("Проверка от {d} не закончена.").format(
                d=date.strftime("%d.%m.%Y")))
        # Скан мог продолжиться или закончиться без программы — узнаём заранее.
        self.surface_panel.check_status()

    def _on_restore(self) -> None:
        runner, rec = self._runner, self._unfinished
        if runner is None or rec is None:
            return
        steps = rec.get("steps") or {}
        keys = [k for k in rec.get("selected") or steps
                if (steps.get(k) or {}).get("status")
                not in ("ok", "warn", "fail", "skipped", "unavailable")]
        if not self._confirm_before_run(keys):
            return

        def go():
            # «Начать заново» во время съёма меток — восстановление отменено.
            if self._unfinished is not rec:
                return False
            # Прогон карты A не «проходит» под видом карты B: снимок нёс
            # метку своего носителя — сверяем со свежеснятой.
            marks = self._check_marks.get(self._device or "")
            saved_state = rec.get("media_state")
            saved_mark = rec.get("media_mark")
            same_boot = bool(rec.get("boot_id")) \
                and rec["boot_id"] == boot_id()
            # diskseq обнуляется при перезагрузке: точное <diskseq>-<size>
            # сравнение имеет смысл только внутри той же загрузки. После
            # ребута сверяем метку карты (или размер для карт без метки).
            def _size_of(state):
                return (state or "").rsplit("-", 1)[-1]
            media_differs = False
            if marks is not None:
                if same_boot:
                    # diskseq сменился внутри той же загрузки, но метка и
                    # размер совпали — карту просто переткнули: это тот же
                    # носитель, прогон продолжается на живом состоянии.
                    if saved_state and marks[1] != saved_state:
                        reinsert = (saved_mark
                                    and marks[2] == saved_mark
                                    and _size_of(saved_state)
                                    == _size_of(marks[1]))
                        media_differs = not reinsert
                else:
                    if saved_mark and marks[2] != saved_mark:
                        media_differs = True
                    elif not saved_mark and saved_state and marks[1] \
                            and _size_of(saved_state) != _size_of(marks[1]):
                        media_differs = True
            if media_differs:
                logger.info("full_check restore refused: media at %s "
                            "changed since run", self._device)
                QMessageBox.warning(
                    self, _("Внимание"),
                    _("Носитель на этом месте сменился. Ничего не стёрто. "
                      "Если вы меняли карту — откройте мастер заново."))
                self._on_discard()
                return False
            if runner.restore(rec):
                # Прогон перепривязываем к ЖИВОМУ носителю: старый
                # diskseq после ребута иначе оставил бы f3 без страховки
                # (а legacy-снимок без меток — и вовсе None).
                if marks:
                    runner.ctx.media_state, runner.ctx.media_mark = \
                        marks[1], marks[2]
                self._unfinished = None
                runner.resume()
                self._acquire_inhibit()
                return True
            self._on_discard()          # запись испорчена — продолжать нечего
            return False

        # Та же обвязка, что у обычного старта: метки снимаются до
        # продолжения — итог допишется по карте, а подмена носителя за
        # время паузы не запустит пишущие шаги на чужом носителе.
        self._start_checked_run(go, runner)

    def _on_discard(self) -> None:
        self._marks_token = None      # отложенное восстановление — отмена
        fcs.clear(self._serial)
        self._unfinished = None
        self._refresh()

    def _drop_runner(self) -> None:
        self._runner = None
        self._marks_token = None      # незавершённый съём меток — протух
        if self._host is not None:
            try:
                self._host.full_check_runner = None
            except (AttributeError, RuntimeError):
                pass

    def _on_device_updated(self, snap) -> None:
        path = getattr(snap, "path", snap)
        if path != self._device:
            return
        self._snap = snap if isinstance(snap, DeviceSnapshot) else self._snap
        if self._runner is not None:
            self._runner.ctx.snap = self._snap
            serial = getattr(self._snap, "serial", "") or ""
            if serial and not self._serial:
                # Серийник пришёл уже после открытия экрана.
                self._serial = self._runner.ctx.serial = serial
                self._runner.on_persist = fcs.make_persist(serial)
                self._load_unfinished()
        if self._runner is None or self._runner.state == RunState.IDLE:
            self._apply_availability()
            self._update_safe_copy()
        self._refresh()

    # ------------------------------------------------------------------
    # Rows / availability
    # ------------------------------------------------------------------

    def _rebuild_rows(self) -> None:
        if self._runner is None:
            return
        keys = list(self._runner.states.keys())
        keys.sort(key=lambda k: (_STEP_ORDER.index(k)
                                 if k in _STEP_ORDER else len(_STEP_ORDER)))
        if list(self.step_rows.keys()) == keys:
            return
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
        self.step_rows = {}
        for key in keys:
            row = _StepRow(key, parent=self)
            row.only_requested.connect(self._on_only)
            row.checkbox.toggled.connect(self._on_step_toggled)
            self._rows_layout.addWidget(row)
            self.step_rows[key] = row
            if key == "surface":
                self._rows_layout.addWidget(self._surface_collapsible)
                self._rows_layout.addWidget(self.repair_box)
        self._surface_collapsible.setVisible("surface" in self.step_rows)
        self._rows_layout.addStretch(1)

    def _on_step_toggled(self, _checked: bool) -> None:
        self._update_remaining()
        self._update_buttons()

    def _apply_availability(self) -> None:
        if self._runner is None:
            return
        idle = self._runner.state == RunState.IDLE
        for key, row in self.step_rows.items():
            av = availability(self._snap, key, self._availability_ctx)
            row.set_availability(av)
            row.set_estimate(
                estimate_step_seconds(key, self._snap),
                flash=getattr(self._snap, "device_type", "") == "Flash")
            st = self._runner.states.get(key)
            if idle and st is not None:
                if not av.allowed:
                    st.status = StepStatus.UNAVAILABLE
                elif st.status == StepStatus.UNAVAILABLE:
                    st.status = StepStatus.PENDING

    def _apply_default_checks(self) -> None:
        if self._runner is not None and self._runner.state != RunState.IDLE:
            return
        for key, row in self.step_rows.items():
            checked = key in _DEFAULT_CHECKED or key not in _STEP_ORDER
            # У флешки и карты только чтение поверхности проверяет сам
            # носитель: без него «Диск в порядке» ничего бы не значило.
            if key == "surface" and getattr(
                    self._snap, "device_type", "") == "Flash":
                checked = True
            row.checkbox.setChecked(checked and row._allowed)

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------

    def _refresh(self) -> None:
        runner = self._runner
        if runner is None:
            return
        running = runner.state in (RunState.RUNNING, RunState.PAUSING,
                                   RunState.PAUSED)
        for key, row in self.step_rows.items():
            st = runner.states.get(key)
            if st is not None:
                row.set_state(
                    st, locked=running or self._unfinished is not None)
        self.unfinished_box.setVisible(self._unfinished is not None)
        self.repair_box.setVisible(self._can_repair and not running)
        self.slow_box.set_blocked(running)
        # Карта поверхности раскрывается сама при старте шага (один раз
        # на переход — пользователь может свернуть её обратно).
        sst = runner.states.get("surface")
        sst_status = sst.status if sst is not None else None
        if sst_status == StepStatus.RUNNING \
                and self._prev_surface_status != StepStatus.RUNNING:
            self._surface_collapsible.set_expanded(True)
        self._prev_surface_status = sst_status
        self._update_buttons()
        self._update_remaining()
        self._update_verdict()
        timer = self._timer
        if timer is not None:
            if runner.state in (RunState.RUNNING, RunState.PAUSING):
                if not timer.isActive():
                    timer.start()
            elif timer.isActive():
                timer.stop()

    def _update_buttons(self) -> None:
        runner = self._runner
        st = runner.state if runner is not None else RunState.IDLE

        startable = not self.slow_box.is_busy() \
            and self._unfinished is None and any(r.checkbox.isChecked() and r.checkbox.isEnabled()
                        for r in self.step_rows.values())
        self.btn_start.setVisible(st == RunState.IDLE)
        self.btn_start.setEnabled(startable)

        self.btn_pause.setVisible(st in (RunState.RUNNING, RunState.PAUSING,
                                         RunState.PAUSED))
        if st == RunState.RUNNING:
            self.btn_pause.setText(_("Пауза"))
            self.btn_pause.setEnabled(True)
        elif st == RunState.PAUSING:
            self.btn_pause.setText(_("Пауза"))
            self.btn_pause.setEnabled(False)
        else:
            self.btn_pause.setText(_("Продолжить"))
            self.btn_pause.setEnabled(True)

        self.btn_stop.setVisible(st in (RunState.RUNNING, RunState.PAUSING,
                                        RunState.PAUSED))

        terminal = st in (RunState.FINISHED, RunState.STOPPED)
        if terminal:
            self._release_inhibit()
        has_hist = self._history_store is not None
        self.btn_report.setVisible(terminal and has_hist)
        self.btn_history.setVisible(terminal and has_hist)
        self.btn_again.setVisible(terminal)

        self._update_safe_copy()

    def _on_verify(self) -> None:
        """Мастер проверки записью без потери данных (badblocks -n)."""
        if not self._device:
            return
        device = self._device
        snap = self._snap
        snap_state = getattr(snap, "media_state", "") or ""

        def done(marks):
            # Снимок описывает другой носитель (карту сменили, стор ещё
            # не обновился) или носитель сменили прямо во время сбора
            # меток — мастер со «старыми» данными не открываем, но
            # отказ показываем: без ответа кнопка выглядит сломанной.
            if self._device != device:
                return
            if marks is None:
                logger.info("verify wizard refused: media marks "
                            "unavailable at %s", device)
                QMessageBox.warning(
                    self, _("Внимание"),
                    _("Носитель на этом месте сменился. Ничего не стёрто. "
                      "Если вы меняли карту — откройте мастер заново."))
                return
            ident, state, mark = marks
            if snap_state and state != snap_state:
                logger.info("verify wizard refused: media at %s changed "
                            "since snapshot", device)
                QMessageBox.warning(
                    self, _("Внимание"),
                    _("Носитель на этом месте сменился. Ничего не стёрто. "
                      "Если вы меняли карту — откройте мастер заново."))
                return
            from ui.wizards.badblocks_wizard import BadblocksWizard
            wiz = BadblocksWizard(
                device, ident or self._serial,
                model=getattr(snap, "model", "") or "",
                size_bytes=getattr(snap, "capacity_bytes", 0) or 0,
                op_mode_mgr=self._op_mode_mgr,
                manual_required=bool(
                    getattr(self._app_cfg, "manual_mode_only", True)),
                media_state=state,
                media_mark=mark,
                parent=self,
            )
            wiz.open_copy_wizard.connect(
                lambda: self.safe_copy_requested.emit(device))
            self._verify_wizard = wiz
            wiz.open()

        self._run_async(lambda: media_capture(device), done)

    def _update_safe_copy(self) -> None:
        health = getattr(self._snap, "health_status", "") or ""
        bad = health in ("Bad", "Failed")
        problem = (self._runner is not None
                   and self._runner.state
                   in (RunState.FINISHED, RunState.STOPPED)
                   and self._runner.verdict() == "problem")
        self.btn_safe_copy.setVisible(bad or problem)

    def _update_remaining(self) -> None:
        runner = self._runner
        if runner is None:
            self.remaining_label.setText("")
            return
        if runner.state == RunState.PAUSING:
            self.remaining_label.setText(_("доделываю шаг…"))
            return
        secs = self._remaining_seconds()
        if secs is None:
            self.remaining_label.setText("")
            return
        if runner.state == RunState.IDLE:
            # До запуска это прогноз суммы выбранных шагов, а не остаток.
            self.remaining_label.setText(
                _("Выбранные проверки займут {t}").format(
                    t=fmt_remaining(secs)))
        else:
            self.remaining_label.setText(
                _("Осталось {t}").format(t=fmt_remaining(secs)))

    def _remaining_seconds(self) -> Optional[float]:
        runner = self._runner
        total = 0.0
        seen = False
        if runner is None:
            return None
        if runner.state == RunState.IDLE:
            keys = [k for k, r in self.step_rows.items()
                    if r.checkbox.isChecked() and r._allowed]
        else:
            keys = list(getattr(runner, "_selected", None) or [])
        for key in keys:
            st = runner.states.get(key)
            if st is not None and st.status in _TERMINAL \
                    or (st is not None
                        and st.status in (StepStatus.SKIPPED,
                                          StepStatus.UNAVAILABLE)):
                continue
            est = estimate_step_seconds(key, self._snap)
            if est is None:
                continue
            if st is not None and st.status in (StepStatus.RUNNING,
                                                StepStatus.PAUSED):
                est = est * max(0.0, 1.0 - st.progress / 100.0)
            total += est
            seen = True
        return total if seen else None

    def _update_verdict(self) -> None:
        runner = self._runner
        if runner is None or runner.state not in (RunState.FINISHED,
                                                  RunState.STOPPED):
            self.verdict_box.setVisible(False)
            return
        verdict = runner.verdict()
        tone = _verdict_tone(verdict)
        self.verdict_box.setStyleSheet(
            f"QFrame {{ border: 1px solid {semantic(tone)};"
            " border-radius: 6px; }")
        icon = {"ok": "✓", "attention": "⚠",
                "problem": "✗", "incomplete": "⏸"}.get(verdict, "")
        self.verdict_label.setText("{i} {t}".format(
            i=icon, t=_verdict_texts(verdict)))
        self.verdict_label.setStyleSheet(
            f"color: {semantic(tone)}; font-size: 15px; font-weight: bold;")
        lines = []
        for key, st in runner.states.items():
            if st.status in (StepStatus.WARN, StepStatus.FAIL,
                             StepStatus.ERROR) and st.summary:
                lines.append("{t}: {s}".format(t=_step_title(key),
                                               s=st.summary))
        self.verdict_details.setText("\n".join(lines))
        self.verdict_details.setVisible(bool(lines))

        action = {
            "ok": _("Проверить ещё раз"),
            "attention": _("Посмотреть подробности"),
            "problem": _("Скопировать данные"),
            "incomplete": _("Продолжить"),
        }.get(verdict, "")
        self.btn_verdict_action.setText(action)
        self.btn_verdict_action.setVisible(bool(action))
        self.btn_verdict_action.setProperty("_verdict", verdict)
        self.verdict_box.setVisible(True)

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_tick(self) -> None:
        if self._runner is not None:
            try:
                self._runner.tick()
            except Exception:
                logger.exception("full_check: tick failed")
        self._refresh()

    def _on_runner_changed(self, _key) -> None:
        self._refresh()

    def _on_start(self) -> None:
        runner = self._ensure_runner()
        keys = [k for k, r in self.step_rows.items()
                if r.checkbox.isChecked() and r.checkbox.isEnabled()]
        if not keys or not self._confirm_before_run(keys):
            return
        self._start_checked_run(lambda: runner.start(keys), runner)

    def _acquire_inhibit(self) -> None:
        """Блокировка сна на время прогона (F8). Сбой — не мешает старту."""
        try:
            from core.sleep_inhibit import SleepInhibitor
            if self._inhibitor is None:
                self._inhibitor = SleepInhibitor()
            self._inhibitor.acquire(_("Проверка диска"))
        except Exception:
            logger.exception("full_check: sleep inhibit failed")

    def _release_inhibit(self) -> None:
        try:
            if self._inhibitor is not None:
                self._inhibitor.release()
        except Exception:
            logger.exception("full_check: sleep release failed")

    def _confirm_before_run(self, keys) -> bool:
        """Окно «Перед проверкой» (F8): оценка времени + предупреждения.

        True — пользователь подтвердил запуск."""
        from ui.widgets.full_check_warning import FullCheckWarningDialog
        dlg = FullCheckWarningDialog(
            self,
            step_keys=keys,
            snap=self._snap,
            health_status=getattr(self._snap, "health_status", "") or None,
        )
        return dlg.exec() == dlg.DialogCode.Accepted

    def _on_only(self, key: str) -> None:
        if not self._confirm_before_run([key]):
            return
        runner = self._ensure_runner()
        self._start_checked_run(lambda: runner.start_only(key), runner)

    def _on_pause_resume(self) -> None:
        runner = self._runner
        if runner is None:
            return
        if runner.state == RunState.RUNNING:
            runner.pause()
            self._release_inhibit()
        elif runner.state == RunState.PAUSED:
            runner.resume()
            self._acquire_inhibit()
        self._refresh()

    def _on_stop(self) -> None:
        if self._runner is not None:
            self._runner.stop()
        self._release_inhibit()
        self._refresh()

    def _on_again(self) -> None:
        runner = self._runner
        if runner is not None and runner.reset():
            self._apply_availability()
            self._apply_default_checks()
        self._refresh()

    def _on_verdict_action(self) -> None:
        verdict = self.btn_verdict_action.property("_verdict")
        if verdict == "ok":
            self._on_again()
        elif verdict == "attention":
            self.history_requested.emit(self._device or "")
        elif verdict == "problem":
            self._on_safe_copy()
        elif verdict == "incomplete":
            self._continue_incomplete()

    def _continue_incomplete(self) -> None:
        """«Продолжить»: доделать пропущенные шаги и шаги с ошибкой."""
        runner = self._runner
        if runner is None:
            return
        self._apply_availability()
        keys = [k for k in runner.undone()
                if k in self.step_rows and self.step_rows[k]._allowed]
        if not keys:
            self._on_again()            # доделать нельзя — выбор шагов заново
            return
        if self._confirm_before_run(keys) and runner.continue_run(keys):
            self._acquire_inhibit()
        self._refresh()

    def _on_safe_copy(self) -> None:
        self.safe_copy_requested.emit(self._device or "")

    def _on_history(self) -> None:
        """«Открыть отчёт»: последняя запись full_check → экран истории (6.10)."""
        row = self._last_check_row()
        if row is not None:
            self.report_requested.emit(int(row["id"]), self._device or "")
        else:
            self.history_requested.emit(self._device or "")

    def _on_report(self) -> None:
        """«Скачать отчёт»: последняя запись full_check → PDF (R6-канал)."""
        row = self._last_check_row()
        if row is None or self._history_store is None:
            return
        try:
            explained = check_explain.explain(row)
            html = check_report.to_html(explained, row, simple=True)
            report_actions.save_pdf(
                self, html, check_report.report_filename(row, "pdf"))
        except Exception:  # noqa: BLE001 — отчёт не должен ломать экран
            logger.exception("full_check: report download failed")

    def _last_check_row(self) -> Optional[dict]:
        if self._history_store is None or not self._serial:
            return None             # без серийника нашёлся бы отчёт чужого диска
        try:
            rows = self._history_store.all_checks(
                serial=self._serial, kind="full_check", limit=1)
        except Exception:
            logger.exception("full_check: all_checks failed")
            return None
        return rows[0] if rows else None

    # ------------------------------------------------------------------
    # Async plumbing for steps (ctx.run_async)
    # ------------------------------------------------------------------

    def _run_async(self, fn, cb) -> None:
        """Шаговая блокирующая работа — в CallWorker (QThread)."""
        w = CallWorker(fn, parent=self)
        self._workers.append(w)

        def _done(res, w=w):
            try:
                if isinstance(res, Exception):
                    res = None          # CallWorker отдаёт исключение объектом
                cb(res)
            except Exception:
                logger.exception("full_check: run_async callback failed")
            finally:
                try:
                    self._workers.remove(w)
                except ValueError:
                    pass

        w.done.connect(_done)
        w.start()

    def wait_for_workers(self, timeout_ms: int = 1500) -> None:
        """Дождаться завершения фоновых CallWorker'ов (для closeEvent).

        Abort самотеста идёт через run_async-поток — если выйти сразу,
        команда может не уйти на диск. Ждём ограниченно: pkexec-вызов
        короткий, а вешать выход приложения на него нельзя.
        """
        import time as _t
        deadline = _t.monotonic() + timeout_ms / 1000.0
        for w in list(self._workers):
            left = int((deadline - _t.monotonic()) * 1000)
            if left <= 0:
                break
            try:
                w.wait(left)
            except (AttributeError, RuntimeError):
                pass

    def _stop_workers(self) -> None:
        for w in list(self._workers):
            try:
                if w.isRunning():
                    try:
                        w.done.disconnect()
                    except (TypeError, RuntimeError):
                        pass
                    # Живой QThread нельзя отпускать GC — «destroyed
                    # while running» = abort. Держим ссылку в модульном
                    # «кладбище», пока fn не завершится и done не снимет.
                    _retire_worker(w)
            except (RuntimeError, AttributeError):
                pass
        self._workers.clear()

    def _on_destroyed(self) -> None:
        # Раннер и таймер принадлежат runner_host и переживают view:
        # отцепляем наши колбэки, иначе _on_tick/_refresh полезут в
        # уже удалённый C++-объект.
        try:
            if self._timer is not None:
                self._timer.timeout.disconnect(self._on_tick)
        except (TypeError, RuntimeError):
            pass
        try:
            runner = self._runner
            prev = self._prev_changed
        except RuntimeError:
            return                      # C++-объект уже удалён
        if runner is not None:
            try:
                runner.on_changed = prev
            except (AttributeError, RuntimeError):
                pass
        try:
            self._stop_workers()
            self._release_inhibit()
        except RuntimeError:
            pass

    def closeEvent(self, event) -> None:  # noqa: N802 — Qt API
        self._stop_workers()
        self._release_inhibit()
        super().closeEvent(event)
