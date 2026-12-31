"""ui/widgets/surface_scan_panel.py — панель живой проверки поверхности.

Выделено из DiagnosticsByTypeView без изменения поведения: та же
стейт-машина запуска/опроса helper'а (surface-scan-start/status/stop),
инкрементального чтения NDJSON-результата и отрисовки SurfaceMap —
переиспользуется другими экранами (FSRepairView).

Хост обязан вызывать ``set_device`` при смене диска и ``set_capability``
при пересчёте DeviceCapabilities; уведомления — через сигнал
``state_changed`` (видимость кнопок/доп.виджетов) и ``bad_link_clicked``.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import privileged_helper
from core.full_check import fmt_remaining as _fmt_remaining
from core.i18n import _
from core.media_identity import media_capture, media_identity
from core.maintenance_manager import CallWorker
from core import surface_places
from core.surface_scan import classify, resume_lba as _resume_lba
from ui.theme_helpers import semantic
from ui.widgets.status_line import StatusLine as _StatusLine
from ui.widgets.surface_map import SurfaceMap
from ui.widgets.message_box import question as _confirm_q

logger = logging.getLogger(__name__)


_SCAN_POLL_MS = 1_000
# Опрос статуса, пока helper занят проверкой другого диска.
_SCAN_BUSY_POLL_MS = 5_000
# Окно гонки старта: воркер пишет сессию не мгновенно — раньше этого срока
# «running=False» после удачного запуска не считаем отказом.
_SCAN_START_GRACE_S = 15.0
# last_status refused/fatal актуален недолго (согласовано с helper TTL).
_SCAN_STATUS_TTL_S = 300.0
# Запасной размер блока, если meta-запись ещё не прочитана (2048 секторов × 512 Б).
_DEFAULT_BLOCK_BYTES = 2048 * 512

_SCAN_PENDING_MAX = 200_000  # потолок буфера неподтверждённого сегмента

# Модульный реестр живых CallWorker'ов панели — тот же контракт, что
# _LIVE_CALL_WORKERS в diagnostics_by_type_view: запущенный QThread
# обязан иметь сильную ссылку до 'finished', иначе teardown удалит
# C++ QThread на живом потоке → 'QThread: Destroyed while still running'.
_LIVE_PANEL_WORKERS: set = set()

_ABOUT_TO_QUIT_HOOKED = False
_DRAIN_BUDGET_MS = 2000    # total cap for ALL live workers
_DRAIN_PER_THREAD_MS = 500  # per-thread cap inside the total budget


def _hook_about_to_quit() -> None:
    """Connect the drain below to QApplication.aboutToQuit — once."""
    global _ABOUT_TO_QUIT_HOOKED
    if _ABOUT_TO_QUIT_HOOKED:
        return
    app = QApplication.instance()
    if app is None:
        return
    app.aboutToQuit.connect(_drain_live_panel_workers)
    _ABOUT_TO_QUIT_HOOKED = True


def keep_alive(w) -> None:
    """Поток без родителя живёт в реестре: окно можно удалить раньше ответа."""
    _LIVE_PANEL_WORKERS.add(w)
    _hook_about_to_quit()
    w.finished.connect(lambda: _LIVE_PANEL_WORKERS.discard(w))


def _drain_live_panel_workers() -> None:
    """Bounded wait + escalation for live panel workers on app quit."""
    workers = list(_LIVE_PANEL_WORKERS)
    deadline = time.monotonic() + _DRAIN_BUDGET_MS / 1000
    for w in workers:
        try:
            if not w.isRunning():
                continue
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms > 0:
                w.wait(min(_DRAIN_PER_THREAD_MS, remaining_ms))
            if w.isRunning():
                w.terminate()
                w.wait(_DRAIN_PER_THREAD_MS)
        except (RuntimeError, AttributeError):
            pass  # wrapper already dead or a test double


def _helper_rejected_args(res) -> bool:
    """Ответ helper'а — ошибка разбора аргументов командной строки.

    Старая версия служебного модуля не знает новых флагов (например
    ``--start-lba``): argparse завершает процесс с usage-ошибкой —
    ``_finish_helper_cmd`` возвращает stderr в поле ``stderr``.
    """
    if not isinstance(res, dict):
        return False
    text = " ".join(
        str(res.get(k) or "") for k in ("error", "stderr", "details")).lower()
    # Только признаки argparse: «invalid argument» совпадает с обычным
    # текстом EINVAL и давал бы ложное «обновите модуль».
    return ("unrecognized arguments" in text
            or ("usage:" in text and "error:" in text))



def _scan_reason_texts() -> dict:
    return {
        "usb_bridge": _("USB-адаптер не передаёт эту проверку диску. "
                        "Подключите диск напрямую (SATA)."),
        "unknown_transport": _("Не удалось определить, как подключён диск."),
        "unknown_type": _("Тип диска не определён."),
        "not_needed_ssd": _("Проверка чтением нужна только жёстким дискам."),
        "not_hdd": _("Проверка поверхности нужна только жёстким дискам."),
        "multi_disk": _("Цель охватывает несколько дисков — "
                        "проверка поверхности не поддерживается."),
    }


class SurfaceScanPanel(QWidget):
    """Панель проверки поверхности: карта + прогресс + Старт/Стоп.

    Атрибуты стейт-машины сохраняют имена ``_scan_*`` — хосты делегируют
    их к панели для обратной совместимости.
    """

    state_changed = pyqtSignal()   # после каждого _update_scan_controls
    bad_link_clicked = pyqtSignal()

    def __init__(
        self,
        store,
        *,
        helper_path: Optional[str] = None,
        call_async=None,
        busy_checker=None,
        show_repair_link: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._helper_path = helper_path
        self._show_repair_link = show_repair_link
        # Асинхронный вызов helper'а: хост может подставить свой
        # _call_async (своим реестром/дренажом) — тогда воркеры живут
        # по контракту хоста. Иначе — внутренняя реализация панели.
        self._call_async_impl = call_async or self._own_call_async
        # Хост сообщает «занят другой операцией» — старт тогда недоступен.
        self._busy_checker = busy_checker
        self._device: Optional[str] = None
        self._cap = None
        self._workers: list = []
        # Поколение запросов панели: ответы прошлого диска отбрасываются.
        self._scan_dev_gen = 0

        self._scan_file: Optional[Path] = None
        self._scan_pos = 0
        self._scan_buckets: list[int] = []
        self._scan_total = 0
        self._scan_block_bytes = _DEFAULT_BLOCK_BYTES
        self._scan_bad: list[int] = []
        # LBA медленных участков (≥150 мс) → номер в _scan_buckets
        self._scan_slow: dict[int, int] = {}
        self._scan_running = False
        self._scan_starting = False     # запрос старта отправлен, ждём ответ
        self._scan_start_token = 0      # id текущего запроса старта
        self._scan_ui_hidden = False    # hideEvent выставил — таймер не стартуем
        self._scan_seen_pid = None      # pid сессии из running-статуса (pending)
        self._scan_terminal_seen = False  # терминал наблюдался до ответа старта
        self._scan_attempt_wall_ts = None  # момент запроса (не трогает grace)
        self._scan_terminal_pid = None    # pid сессии, чей терминал виден
        self._scan_stop_wanted = False   # остановить, как подтвердится владелец
        self._scan_stop_pending = 0      # single-flight для surface-scan-stop
        self._scan_stop_pending_seq = 0
        self._scan_stale_file = False   # meta.pid файла не совпал с сессией
        self._scan_meta_verified = False  # meta.pid == pid сессии — файл актуален
        self._scan_busy_other = False   # идёт проверка другого диска
        self._scan_finished = False
        self._scan_recorded = False
        self._scan_error = ""
        self._scan_started_ts: Optional[float] = None
        self._scan_started_wall_ts: Optional[float] = None
        self._scan_grace_since: Optional[float] = None
        self._scan_last_running_ts: Optional[float] = None
        self._scan_status_sent_ts: Optional[float] = None
        self._scan_meta_seen = False
        self._scan_meta_device = ""
        self._scan_meta_serial = ""
        self._scan_meta_media = None
        self._scan_foreign = False
        self._scan_owner_confirmed = False
        # Неподтверждённый сегмент склеенного файла (до meta с resumed_from
        # от нашей сессии): block/sector копятся сюда, а не в корзины.
        self._scan_pending: list = []
        self._scan_pending_device = ""
        self._scan_pending_serial = ""
        # Генерации операций: ответ статуса прошлой операции не должен
        # отменить отслеживание новой (старт/стоп сдвигают счётчик).
        self._scan_op_gen = 0
        self._scan_status_pending = False

        self._build_ui()

        self._scan_timer = QTimer(self)
        self._scan_timer.setInterval(_SCAN_POLL_MS)
        self._scan_timer.timeout.connect(self._poll_scan)

        # deleteLater() обходит closeEvent — деструктор прикрываем тоже.
        self.destroyed.connect(lambda *_: self._on_destroyed())

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_device(self, path: Optional[str]) -> None:
        """Установить целевой ДИСК (whole-device). Смена → полный сброс."""
        self._scan_dev_gen += 1
        self._scan_status_pending = False
        self._device = path
        self._scan_stop_wanted = False
        self._scan_media = None
        self._reset_scan_state()

    def set_capability(self, cap) -> None:
        """caps.surface_scan (или None) от device_capabilities.detect."""
        self._cap = cap
        self._apply_scan_capability()

    def is_running(self) -> bool:
        """Идёт (или запускается) любой скан — свой или чужой."""
        return (self._scan_starting
                or self._scan_running or self._scan_busy_other)

    def is_finished(self) -> bool:
        return self._scan_finished

    def can_stop(self) -> bool:
        """Идёт скан этого диска, и остановка его достанет."""
        return self._scan_running and self._scan_owner_confirmed

    def is_stopping(self) -> bool:
        """Остановка отправлена, ответа ещё нет."""
        return bool(self._scan_stop_pending)

    def result_touched_since(self, ts: float) -> bool:
        """Файл результата менялся после ts, т.е. он не от прежней проверки."""
        try:
            return (self._scan_file is not None
                    and self._scan_file.stat().st_mtime >= ts)
        except OSError:
            return False

    def _record_scan_result(self, outcome: Optional[str] = None) -> None:
        """Итог скана — в историю проверок (один раз за прогон)."""
        if self._scan_recorded or not self._scan_meta_verified or not self._device:
            return
        self._scan_recorded = True
        # Метки носителя привязаны к диску, для которого их сняли —
        # hideEvent бампит поколение UI-запросов, но скан продолжается, и
        # его итог не должен терять метку. Протухлость самого носителя
        # ловит record_check сверкой media_state с живым sysfs.
        # Метки из meta-записи проверенной сессии (meta.pid) важнее
        # захваченных при старте: если панель видит скан уже ДРУГОЙ
        # сессии после замены карты, старые метки не подменяют новые.
        _mm = getattr(self, "_scan_meta_media", None)
        if _mm and getattr(self, "_scan_meta_device", "") == self._device:
            own_media = (self._device, _mm[0], _mm[1])
        else:
            _own = getattr(self, "_scan_media", None)
            own_media = _own if _own and _own[0] == self._device else None
        from core.check_recorder import record_check
        bad = len(self._scan_bad)
        # pid сессии — ключ дедупа: перечитывание done-файла после
        # перезапуска приложения не создаёт вторую запись.
        metrics = {
            "slow_blocks": self.slow_block_count(),
            "bad_sectors": bad,
            "total_blocks": self._scan_total,
        }
        if outcome != "aborted":  # у прерванной «исчезнувшие» были бы ложными
            metrics["places"] = self._places()
        record_check(
            self._device, "surface_scan",
            outcome or ("failed" if bad else "passed"), metrics,
            dedupe_key=(f"scan:{self._scan_seen_pid}"
                        if self._scan_seen_pid is not None else None),
            media_mark=(own_media[2] if own_media else None),
            media_state=(own_media[1] if own_media else None))

    def slow_block_count(self) -> int:
        """Блоки с задержкой ≥150 мс (корзины 4–5) из сводки скана."""
        return sum(1 for c in self._scan_buckets if c in (4, 5))

    def resume_point(self) -> Optional[int]:
        """LBA продолжения по прочитанному файлу результата (None — нечего)."""
        if not self._scan_file:
            return None
        try:
            with self._scan_file.open("r", encoding="utf-8") as fh:
                return _resume_lba(fh)
        except OSError:
            return None

    def progress_percent(self) -> int:
        """Процент выполнения по корзинам и total из meta."""
        done = len(self._scan_buckets)
        total = self._scan_total
        return int(done * 100 / total) if total else 0

    def result_summary(self) -> dict:
        """Сводка прочитанного результата для хоста."""
        return {
            "slow": self.slow_block_count(),
            "bad": len(self._scan_bad),
            "total_blocks": self._scan_total,
            "done_blocks": len(self._scan_buckets),
        }

    def scan_status_text(self) -> str:
        return self._scan_status.text()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        desc = QLabel(
            _("Компьютер читает каждый участок диска и замеряет скорость "
              "ответа — карта показывает медленные и нечитаемые блоки. "
              "В отличие от самопроверки, скан идёт с компьютера и долго "
              "нагружает диск. Только чтение — данные в безопасности.")
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {semantic('muted')}; font-size: 12px;")
        layout.addWidget(desc)

        self._scan_map = SurfaceMap()
        self._scan_map.setMinimumHeight(160)
        layout.addWidget(self._scan_map)

        self._scan_progress = QProgressBar()
        self._scan_progress.setRange(0, 100)
        self._scan_progress.setValue(0)
        self._scan_progress.setAccessibleName(_("Прогресс проверки поверхности"))
        self._scan_progress.setFixedHeight(14)
        layout.addWidget(self._scan_progress)

        self._scan_progress_text = QLabel("")
        self._scan_progress_text.setAccessibleName(
            _("Счётчик прогресса проверки поверхности"))
        self._scan_progress_text.setStyleSheet("font-size: 11px;")
        layout.addWidget(self._scan_progress_text)

        row = QHBoxLayout()
        self._btn_scan_start = QPushButton(_("Проверить поверхность"))
        self._btn_scan_start.setAccessibleName(_("Запустить проверку поверхности"))
        self._btn_scan_start.clicked.connect(self._on_scan_start)
        self._btn_scan_stop = QPushButton(_("Остановить"))
        self._btn_scan_stop.setAccessibleName(_("Остановить проверку поверхности"))
        self._btn_scan_stop.setEnabled(False)
        self._btn_scan_stop.clicked.connect(self._on_scan_stop)
        row.addWidget(self._btn_scan_start)
        row.addWidget(self._btn_scan_stop)
        row.addStretch()
        layout.addLayout(row)

        self._scan_reason = QLabel("")
        self._scan_reason.setWordWrap(True)
        self._scan_reason.setStyleSheet(f"color: {semantic('muted')}; font-size: 11px;")
        self._scan_reason.setVisible(False)
        layout.addWidget(self._scan_reason)

        self._scan_status = _StatusLine(_("Статус проверки поверхности"))
        self._scan_status.set_status("info", _("Проверка не запускалась"))
        layout.addWidget(self._scan_status)

        self._bad_link = QLabel("")
        self._bad_link.setTextFormat(Qt.TextFormat.RichText)
        self._bad_link.setOpenExternalLinks(False)
        self._bad_link.setAccessibleName(_("Переход к ремонту поверхности"))
        self._bad_link.linkActivated.connect(
            lambda _u: self.bad_link_clicked.emit())
        self._bad_link.setVisible(False)
        layout.addWidget(self._bad_link)

    # ------------------------------------------------------------------
    # Async helper calls (CallWorker + реестр + drain — тот же паттерн,
    # что у хоста, но с собственным реестром панели)
    # ------------------------------------------------------------------

    def _my_call_workers(self) -> list:
        return [
            w for w in list(_LIVE_PANEL_WORKERS)
            if getattr(w, "_panel_owner", None) is self
        ]

    def _stop_call_workers(self) -> None:
        """Отцепить живые потоки от умирающей панели (без wait — GUI не морозим)."""
        for w in self._my_call_workers():
            try:
                running = w.isRunning()
            except (RuntimeError, AttributeError):
                running = False
            if running:
                try:
                    w.done.disconnect()
                except (TypeError, RuntimeError, AttributeError):
                    pass
                w.setParent(None)
            try:
                w._panel_owner = None
            except (RuntimeError, AttributeError):
                pass
        self._workers.clear()

    def _on_destroyed(self) -> None:
        try:
            self._stop_call_workers()
        except RuntimeError:
            pass

    def closeEvent(self, event) -> None:  # noqa: N802 — Qt API
        self._stop_call_workers()
        super().closeEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().hideEvent(event)
        # Запросы протухли — запоздалый ответ не должен перезапустить
        # опрос на скрытом экране (контракт hideEvent у diagnostics-хоста).
        self._scan_dev_gen += 1
        self._scan_ui_hidden = True
        self._scan_status_pending = False
        if not self._scan_stop_wanted:
            self._scan_timer.stop()

    def showEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().showEvent(event)
        self._scan_ui_hidden = False
        if self._device:
            self._check_scan_status_once()

    def _own_call_async(self, fn, on_done) -> None:
        w = CallWorker(fn, parent=self)
        w._panel_owner = self
        self._workers.append(w)
        _LIVE_PANEL_WORKERS.add(w)
        _hook_about_to_quit()

        # Берём заранее: к приходу done объект w может быть уже удалён.
        finished = getattr(w, "finished", None)

        def _finish(result):
            on_done(result)
            if finished is None:
                try:
                    self._workers.remove(w)
                except ValueError:
                    pass

        w.done.connect(_finish)
        delete_later = getattr(w, "deleteLater", None)
        if finished is not None:
            def _forget(w=w, panel=self):
                _LIVE_PANEL_WORKERS.discard(w)
                try:
                    panel._workers.remove(w)
                except (ValueError, AttributeError):
                    pass
            finished.connect(_forget)
            if delete_later is not None:
                finished.connect(delete_later)
        w.start()

    # ------------------------------------------------------------------
    # Проверка поверхности — стейт-машина (перенесено из diagnostics)
    # ------------------------------------------------------------------

    def _apply_scan_capability(self) -> None:
        cap = self._cap
        reason = ""
        if cap is not None and not cap.available:
            reason = _scan_reason_texts().get(cap.reason, cap.reason)
        self._scan_reason.setText(reason)
        self._scan_reason.setVisible(bool(reason))
        self._update_scan_controls()

    def _reset_scan_data(self) -> None:
        """Сбросить прочитанные из файла данные (без UI и управления таймером)."""
        self._scan_buckets = []
        self._scan_bad = []
        self._scan_slow = {}
        self._scan_total = 0
        self._scan_block_bytes = _DEFAULT_BLOCK_BYTES
        self._scan_finished = False
        self._scan_recorded = False
        self._scan_error = ""
        self._scan_meta_seen = False
        self._scan_meta_device = ""
        self._scan_meta_serial = ""
        self._scan_meta_media = None
        self._scan_owner_confirmed = False
        self._scan_meta_verified = False
        self._scan_pending = []
        self._scan_pending_device = ""
        self._scan_pending_serial = ""

    def _begin_scan_tracking(self) -> None:
        """Новый прогон подтверждён: сбросить данные/смещение прошлого файла.
        helper переиспользует путь результата — старый _scan_pos невалиден."""
        started_wall = self._scan_started_wall_ts
        self._scan_op_gen += 1  # ответы старых запросов статуса протухли
        self._reset_scan_state()
        self._scan_running = True
        self._scan_started_ts = time.monotonic()
        self._scan_started_wall_ts = started_wall or time.time()
        self._scan_grace_since = time.time()
        self._scan_status.set_status("info", _("Проверка поверхности выполняется…"))

    def _invalidate_pending_start(self) -> None:
        """Отменить ожидаемый ответ старта: появилась более новая правда
        (скан подтверждён статусом или пользователь его остановил)."""
        self._scan_start_token += 1
        self._scan_starting = False

    def _reset_scan_state(self) -> None:
        self._scan_file = None
        self._scan_pos = 0
        self._reset_scan_data()
        self._scan_seen_pid = None
        self._scan_terminal_seen = False
        self._scan_terminal_pid = None
        self._scan_attempt_wall_ts = None
        self._scan_running = False
        self._scan_starting = False
        self._scan_busy_other = False
        self._scan_foreign = False
        self._scan_stale_file = False
        self._scan_started_ts = None
        self._scan_started_wall_ts = None
        self._scan_grace_since = None
        self._scan_last_running_ts = None
        self._scan_timer.setInterval(_SCAN_POLL_MS)
        self._scan_timer.stop()
        self._scan_map.set_summary([], 0)
        self._scan_progress.setValue(0)
        self._scan_progress_text.setText("")
        self._bad_link.setVisible(False)
        self._scan_status.set_status("info", _("Проверка не запускалась"))
        self._update_scan_controls()

    def _op_serial(self) -> str:
        """Номер носителя для helper'а: у карты это media-<diskseq>-<size>-<boot>,
        не серийный её ридера. Одна функция на запуск и на сверку."""
        identity = media_identity(self._device) if self._device else ""
        if identity:
            return identity
        snap = (self._store.device(self._device)
                if self._store is not None and self._device else None)
        return (snap.serial or "") if snap is not None else ""

    def _scan_identity_ok(self) -> bool:
        """meta-запись файла результата относится к выбранному диску."""
        if not self._scan_meta_device or self._scan_meta_device != self._device:
            return False
        expected = self._op_serial()
        if expected and self._scan_meta_serial:
            return expected == self._scan_meta_serial
        return True

    def _dev_call(self, fn, handler, *, op_gen: Optional[str] = None,
                  pending: Optional[str] = None) -> None:
        """Асинхронный вызов helper'а с отбрасыванием устаревших ответов."""
        if pending is not None:
            if getattr(self, pending, False):
                return
            seq_attr = f"{pending}_seq"
            seq = getattr(self, seq_attr, 0) + 1
            setattr(self, seq_attr, seq)
            setattr(self, pending, seq)
        else:
            seq = None
        gen = self._scan_dev_gen
        op = getattr(self, op_gen) if op_gen else None

        def _cb(res):
            if pending is not None and getattr(self, pending) == seq:
                setattr(self, pending, False)
            if gen != self._scan_dev_gen:
                return  # устройство сменили — ответ уже не актуален
            if op_gen and op != getattr(self, op_gen):
                return  # операция сменилась — ответ от старого запроса
            handler(res)

        self._call_async_impl(fn, _cb)

    def _scan_status_call(self):
        """Опрос статуса, привязанный к текущему диску (per-device last_status)."""
        serial = self._op_serial()

        def _call():
            sent_ts = time.time()
            res = privileged_helper.surface_scan_status_via_helper(
                device=self._device,
                serial=serial or None,
                helper_path=self._helper_path, logger_in=logger)
            return sent_ts, res

        return _call

    def _on_scan_status_response(self, pair) -> None:
        """Обёртка колбэка: распаковать (sent_ts, res) из _scan_status_call."""
        if (isinstance(pair, tuple) and len(pair) == 2
                and isinstance(pair[0], (int, float))):
            self._scan_status_sent_ts = float(pair[0])
            self._on_scan_status(pair[1])
        else:
            self._on_scan_status(pair)

    def _check_scan_status_once(self) -> None:
        """Подхватить уже идущую проверку поверхности при открытии экрана."""
        self._dev_call(self._scan_status_call(), self._on_scan_status_response,
                       op_gen="_scan_op_gen", pending="_scan_status_pending")

    def _on_scan_start(self) -> None:
        self.start_scan(None)

    def start_scan(self, resume_lba: Optional[int] = None, *,
                   confirm: bool = True) -> None:
        """Запустить проверку поверхности (кнопка «Запустить»).

        resume_lba — продолжить прерванный прогон с указанного LBA;
        None — новая проверка с начала диска.
        confirm=False — без диалога подтверждения (вызывающий сам
        предупредил пользователя, напр. окно F8 полной проверки).
        """
        if not self._device:
            return
        if confirm:
            reply = _confirm_q(
                self,
                _("Проверка поверхности"),
                _("Запустить проверку чтением всего диска? Может занять часы. "
                  "Данные не изменяются. Потребуется пароль администратора."),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if self._busy_checker and self._busy_checker():
            self._scan_status.set_status(
                "warn", _("Дождитесь завершения текущей операции"))
            return
        self._scan_starting = True
        self._scan_stop_wanted = False
        # Владелец и заголовок переподтверждаются заново: helper
        # переиспользует путь результата — новая meta той же сессии не
        # видна со старого _scan_pos (already_running без сброса оставлял
        # running без подтверждённого владельца → «Стоп» недоступен).
        self._scan_pos = 0
        self._reset_scan_data()
        self._scan_foreign = False
        self._scan_stale_file = False
        self._scan_seen_pid = None
        self._scan_terminal_seen = False
        self._scan_terminal_pid = None
        self._scan_attempt_wall_ts = time.time()
        self._update_scan_controls()
        serial = self._op_serial()
        device = self._device
        self._scan_status.set_status("info", _("Запуск проверки…"))
        # Метка ДО отправки: мгновенный refused придёт с ts позже неё.
        self._scan_started_wall_ts = time.time()
        # Не _dev_call: резерв снимает свой запрос по токену — gen фильтр
        # (device/hide) отбрасывал бы колбэк и вешал резерв навсегда.
        # Ответ применяется, пока устройство то же — hide/show не инвалидирует
        # уже отправленный запрос: helper мог реально запустить скан.
        self._scan_start_token += 1
        token = self._scan_start_token

        def _cb(res):
            if token != self._scan_start_token:
                return  # более новый запуск/событие владеет резервом
            self._scan_starting = False
            if device != self._device:
                self._update_scan_controls()
                return  # устройство сменили — ответ не применяем
            if self._scan_running:
                return  # скан уже подтверждён статусом — ответ устарел
            ack_pid = res.get("pid") if isinstance(res, dict) else None
            if (self._scan_terminal_seen
                    and (self._scan_terminal_pid is None or ack_pid is None
                         or int(self._scan_terminal_pid or 0)
                         == int(ack_pid or 0))):
                # Сессия завершилась до ответа старта — результат уже
                # прочитан; запоздалый ack не стирает его (_begin_scan_tracking
                # обнулил бы карту и путь файла, а новых статусов нет).
                self._update_scan_controls()
                return
            self._on_scan_started(res)

        def _start():
            # Метки собираются подпроцессами udev/blkid — только в потоке,
            # не в обработчике кнопки: иначе медленный ридер вешал бы UI.
            cap = media_capture(device)
            if cap is None:
                return {"ok": False, "error": "media_changed"}
            _ident, mstate, mmark = cap
            # Для записи итога в историю по метке карты (итерация 2г):
            # в _record_scan_result метка уходит в record_check, а
            # состояние сверяется с живым sysfs — подмена носителя
            # за время скана отменит запись.
            self._scan_media = (device, mstate, mmark)
            return privileged_helper.surface_scan_start_via_helper(
                device, serial or "", start_lba=resume_lba,
                media_state=mstate or None,
                # Пустая метка — тоже значение (карта без разметки):
                # её помощник обязан сверить, а не пропустить.
                media_mark=mmark,
                helper_path=self._helper_path, logger_in=logger)

        self._call_async_impl(_start, _cb)

    def _on_scan_started(self, res) -> None:
        self._scan_starting = False
        if isinstance(res, Exception) or not isinstance(res, dict) or res.get("error"):
            logger.warning("surface scan start failed: %r", res)
            self._scan_started_wall_ts = None
            err = res.get("error") if isinstance(res, dict) else ""
            if _helper_rejected_args(res):
                # Устаревший helper не знает новый аргумент (--start-lba):
                # argparse падает с usage-ошибкой в stderr.
                self._scan_status.set_status(
                    "error", _("Обновите служебный модуль программы"))
            elif err == "media_changed":
                self._scan_status.set_status(
                    "error", _("Носитель на этом месте сменился — "
                               "запустите проверку заново."))
            else:
                self._scan_status.set_status(
                    "error", _("Не удалось запустить проверку"))
            if (err in ("already_running", "device_busy")
                    and not self._scan_ui_hidden
                    and not self._scan_timer.isActive()):
                # helper занят сессией — опрос покажет её как busy_other.
                self._scan_timer.start()
            self._update_scan_controls()
            return
        if res.get("ok"):
            # Новая проверка: helper перезаписывает файл — стираем прошлый прогон.
            # grace-окно считаем от ОТВЕТА, а не от запроса (pkexec auth).
            self._begin_scan_tracking()
            if not self._scan_ui_hidden or self._scan_stop_wanted:
                self._scan_timer.start()
        else:
            self._scan_started_wall_ts = None  # попытка не состоялась
            self._scan_status.set_status("warn", _("Проверка не запустилась"))
        self._update_scan_controls()

    def _on_scan_stop(self) -> None:
        self.stop_scan()

    def stop_scan(self) -> None:
        """Остановить проверку (кнопка «Остановить»)."""
        if not self.can_stop():
            # Остановка глобальна — только после подтверждения владельца.
            # Скан ещё запускается (ждёт пароль) — остановим, как подтвердится.
            self._scan_stop_wanted = self._scan_starting or self._scan_running
            return
        self._scan_stop_wanted = False
        if self._scan_stop_pending:
            return  # запрос уже в полёте — повторный клик не спамит stop
        self._scan_status.set_status("info", _("Останавливаю проверку…"))
        self._update_scan_controls()
        # Остановку привязываем к pid увиденной сессии: за время
        # pkexec-авторизации она могла смениться — чужой прогон трогать нельзя.
        expected_pid = self._scan_seen_pid
        self._dev_call(
            lambda: privileged_helper.surface_scan_stop_via_helper(
                expected_pid=expected_pid,
                helper_path=self._helper_path, logger_in=logger),
            self._on_scan_stopped,
            pending="_scan_stop_pending",
        )

    def _on_scan_stopped(self, res) -> None:
        ok = isinstance(res, dict) and res.get("ok") is True
        if not ok:
            logger.warning("surface scan stop failed: %r", res)
            self._scan_status.set_status("error", _("Не удалось остановить проверку"))
            # Состояние подтвердит следующий опрос статуса.
            if self._scan_running and not self._scan_timer.isActive():
                self._scan_timer.start()
        else:
            self._scan_op_gen += 1
            self._invalidate_pending_start()
            self._scan_running = False
            self._scan_status.set_status("info", _("Проверка остановлена"))
        self._update_scan_controls()

    def _poll_scan(self) -> None:
        self._dev_call(self._scan_status_call(), self._on_scan_status_response,
                       op_gen="_scan_op_gen", pending="_scan_status_pending")

    def _on_scan_status(self, res) -> None:
        if (isinstance(res, dict)
                and res.get("error") == "session_busy"):
            # Временная неопределённость: лок держит start/stop — продолжаем
            # опрос, иначе после hide→show панель навсегда замолчит.
            if (self._device and not self._scan_ui_hidden
                    and not self._scan_timer.isActive()):
                self._scan_timer.start()
            return
        if isinstance(res, Exception) or not isinstance(res, dict) or res.get("error"):
            return
        running = bool(res.get("running"))
        last_hint = res.get("last_status") or {}
        # pid дескриптора сессии приоритетнее last_status — именно его
        # сессия владеет файлом результата (last_status читается до
        # проверки сессии и может быть от предыдущей).
        new_pid = res.get("pid") or last_hint.get("pid")
        if (new_pid is not None
                and int(new_pid or 0) != int(self._scan_seen_pid or 0)):
            # Другая сессия: привязка файла и курсор недействительны —
            # meta.pid будет сверен заново при чтении с начала.
            self._scan_seen_pid = new_pid
            self._scan_meta_verified = False
            self._scan_stale_file = False
            self._scan_pending = []
            self._scan_pos = 0
        file_path = res.get("file")
        if file_path:
            # Чтение до _begin_scan_tracking: meta-запись определяет
            # владельца — running может относиться к чужому диску.
            self._read_scan_file(file_path)
        if running and self._scan_starting and not self._scan_foreign:
            # Статус не подтверждает новый скан: helper публикует сессию
            # до перезаписи файла — старая meta ложно «узнаёт» наш диск.
            # Трекинг сбрасывает только собственный ack (_on_scan_started).
            # Резерв и курсор сохраняем, опрос продолжаем: meta чужого
            # диска покажет busy_other, our ack разрешит состояние.
            self._update_scan_controls()
            self._update_scan_progress()
            if (not self._scan_ui_hidden
                    and not self._scan_timer.isActive()):
                self._scan_timer.start()
            return
        if running:
            self._scan_started_wall_ts = None
            self._scan_grace_since = None
            self._scan_last_running_ts = self._scan_status_sent_ts or time.time()
        if self._scan_foreign:
            # Статус helper'а глобальный: проверка принадлежит другому диску.
            self._scan_running = False
            self._scan_busy_other = running
            if running:
                self._scan_status.set_status(
                    "info", _("Сейчас проверяется другой диск"))
                self._scan_timer.setInterval(_SCAN_BUSY_POLL_MS)
                if not self._scan_timer.isActive():
                    self._scan_timer.start()
            else:
                self._scan_timer.stop()
                self._scan_status.set_status("info", _("Проверка не запускалась"))
            self._update_scan_controls()
            self._update_scan_progress()
            return
        self._scan_busy_other = False
        self._scan_running = running
        if running:
            self._invalidate_pending_start()
        if not running:
            last = res.get("last_status") or {}
            last_state = last.get("state")
            try:
                last_ts = float(last.get("ts") or 0)
            except (TypeError, ValueError):
                last_ts = 0.0
            # Терминал, виденный до ack, сохранит результаты от стирания
            # запоздалым ответом старта. Условия: helper подтвердил конец
            # (running=False) И (last_status после нашего запроса ИЛИ файл
            # показывает done/fatal). Старый last_status до запроса и старый
            # done-файл при живой сессии (running=True) терминалом не считаем.
            if ((self._scan_finished or self._scan_error)
                    and self._scan_meta_verified):
                # done/fatal из привязанного файла + helper говорит «конец».
                self._scan_terminal_seen = True
                self._scan_terminal_pid = self._scan_seen_pid
            elif (last_state in ("done", "killed", "fatal")
                    and self._scan_attempt_wall_ts is not None
                    and last_ts >= self._scan_attempt_wall_ts):
                self._scan_terminal_seen = True
                self._scan_terminal_pid = last.get("pid") or self._scan_seen_pid
            if self._scan_started_wall_ts is not None or self._scan_grace_since is not None:
                if (last_state in ("refused", "fatal")
                        and last_ts >= (self._scan_started_wall_ts or 0)):
                    self._scan_started_wall_ts = None
                    self._scan_grace_since = None
                elif (self._scan_grace_since is not None
                        and time.time() - self._scan_grace_since < _SCAN_START_GRACE_S):
                    self._scan_running = True
                    self._update_scan_controls()
                    self._update_scan_progress()
                    return
                else:
                    self._scan_started_wall_ts = None
                    self._scan_grace_since = None
            self._scan_stop_wanted = False      # скан кончился сам
            fresh = bool(last_ts) and (time.time() - last_ts) < _SCAN_STATUS_TTL_S
            newer = last_ts > (self._scan_last_running_ts or 0)
            if last_state == "running" and fresh:
                try:
                    pid = int(last.get("pid") or 0)
                except (TypeError, ValueError):
                    pid = 0
                pid_alive = False
                if pid > 0:
                    try:
                        os.kill(pid, 0)
                        pid_alive = True
                    except PermissionError:
                        pid_alive = True
                    except Exception:
                        pid_alive = False
                if pid_alive:
                    self._invalidate_pending_start()
                    self._scan_running = True
                    self._scan_status.set_status(
                        "info", _("Проверка поверхности выполняется…"))
                    if not self._scan_timer.isActive():
                        self._scan_timer.start()
                    self._update_scan_controls()
                    self._update_scan_progress()
                    return
                self._scan_timer.stop()
                self._scan_status.set_status(
                    "error", _("Проверка прервана ошибкой"))
                self._update_scan_controls()
                self._update_scan_progress()
                return
            self._scan_timer.stop()
            if last_state in ("refused", "fatal") and fresh and newer:
                self._scan_status.set_status(
                    "error",
                    _("Проверка не запустилась") if last_state == "refused"
                    else _("Проверка прервана ошибкой"))
            elif last_state == "killed" and fresh and newer:
                self._scan_status.set_status("info", _("Проверка остановлена"))
            elif self._scan_error:
                logger.warning("surface scan fatal: %s", self._scan_error)
                self._scan_status.set_status("error", _("Проверка прервана ошибкой"))
            elif self._scan_finished:
                self._scan_status.set_status("ok", _("Проверка завершена"))
            elif self._scan_buckets:
                self._scan_status.set_status("info", _("Проверка остановлена"))
        else:
            self._scan_status.set_status("info", _("Проверка поверхности выполняется…"))
            if self._scan_started_ts is None:
                self._scan_started_ts = time.monotonic()
            self._scan_timer.setInterval(_SCAN_POLL_MS)
            if not self._scan_timer.isActive():
                self._scan_timer.start()  # подхватили уже идущую проверку
            if self._scan_stop_wanted and self.can_stop():
                self.stop_scan()
        self._update_scan_controls()
        self._update_scan_progress()

    def _update_scan_controls(self) -> None:
        cap_ok = bool(self._cap and self._cap.available)
        any_running = (self._scan_starting or self._scan_running
                       or self._scan_busy_other)
        host_busy = bool(self._busy_checker and self._busy_checker())
        self._btn_scan_start.setEnabled(
            bool(self._device) and cap_ok and not any_running and not host_busy)
        # Остановка глобальна — только когда владелец подтверждён meta-записью.
        self._btn_scan_stop.setEnabled(
            self._scan_running and self._scan_owner_confirmed
            and not self._scan_stop_pending)
        self.state_changed.emit()

    def _read_scan_file(self, path: str) -> None:
        """Дочитать файл результата с последней позиции и обновить карту."""
        p = Path(path)
        if p != self._scan_file:
            self._scan_file = p
            self._scan_pos = 0
            self._scan_foreign = False
            self._scan_stale_file = False
            self._reset_scan_data()
        try:
            if p.stat().st_size < self._scan_pos:
                # Файл пересоздан — результаты прошлой проверки недействительны.
                self._scan_pos = 0
                self._scan_foreign = False
                self._scan_stale_file = False
                self._reset_scan_data()
        except OSError:
            return
        if self._scan_stale_file:
            # Заголовок перепроверяется с начала при каждом опросе: файл
            # новой сессии по тому же пути мог достичь прежнего размера —
            # проверка усечения его не заметила бы.
            self._scan_pos = 0
        try:
            with p.open("rb") as fh:
                fh.seek(self._scan_pos)
                while True:
                    line = fh.readline()
                    if not line or not line.endswith(b"\n"):
                        break  # недописанная последняя строка
                    self._scan_pos = fh.tell()
                    self._apply_scan_line(line)
                    if self._scan_foreign:
                        break  # чужой диск — дальше читать бессмысленно
                    # stale-файл дочитываем: дальше может быть meta с
                    # resumed_from, подтверждающая сегмент нашей сессии.
        except OSError:
            return
        if self._scan_foreign:
            # meta показала чужой диск — отбросить прочитанное.
            self._reset_scan_data()
            self._scan_map.set_summary([], 0)
            self._bad_link.setVisible(False)
            return
        self._scan_map.set_summary(self._scan_buckets, self._scan_total)
        self._update_bad_link()

    def _apply_scan_line(self, raw: bytes) -> None:
        try:
            rec = json.loads(raw)
        except ValueError:
            return
        kind = rec.get("kind")
        if kind == "meta":
            if rec.get("resumed_from") is not None:
                self._apply_resumed_meta(rec)
                return
            if self._scan_meta_seen:
                # Новая проверка в том же файле — прежние результаты недействительны.
                self._reset_scan_data()
            self._scan_meta_seen = True
            self._scan_meta_device = str(rec.get("device") or "")
            self._scan_meta_serial = str(rec.get("serial") or "")
            _ms, _mk = rec.get("media_state"), rec.get("media_mark")
            self._scan_meta_media = ((_ms, _mk) if _ms or _mk else None)
            self._scan_foreign = not self._scan_identity_ok()
            self._scan_owner_confirmed = not self._scan_foreign
            # Новый сегмент: накопленные неподтверждённые записи недействительны.
            self._scan_pending = []
            self._scan_pending_device = self._scan_meta_device
            self._scan_pending_serial = self._scan_meta_serial
            # Файл может быть от старой сессии: helper публикует session
            # до перезаписи результата. meta.pid связывает файл с сессией.
            meta_pid = rec.get("pid")
            self._scan_meta_verified = (
                meta_pid is not None and self._scan_seen_pid is not None
                and int(meta_pid or 0) == int(self._scan_seen_pid))
            if (meta_pid is not None and self._scan_seen_pid is not None
                    and int(meta_pid or 0) != int(self._scan_seen_pid)):
                self._reset_scan_data()
                self._scan_stale_file = True
                # Сегмент нашего диска, но чужой сессии — не отбрасываем:
                # block/sector копятся в _scan_pending до meta с
                # resumed_from от текущей сессии.
                self._scan_pending_device = str(rec.get("device") or "")
                self._scan_pending_serial = str(rec.get("serial") or "")
                if not self._scan_foreign:
                    self._scan_total = int(rec.get("total_blocks") or 0)
                logger.info(
                    "scan file for %s segment pending: stale session pid %s "
                    "(current %s)", self._scan_pending_device,
                    meta_pid, self._scan_seen_pid)
                return
            if ((meta_pid is not None and self._scan_seen_pid is not None
                    and int(meta_pid or 0) == int(self._scan_seen_pid))
                    or (meta_pid is None and self._scan_seen_pid is None)):
                # Заголовок подтвердил актуальность файла (или сравнивать
                # не с чем — pid'а нет ни в meta, ни в сессии).
                self._scan_stale_file = False
            if self._scan_foreign:
                logger.info(
                    "scan file for %s ignored: current device is %s",
                    self._scan_meta_device, self._device)
                return
            self._scan_total = int(rec.get("total_blocks") or 0)
            sectors = int(rec.get("block_sectors") or 0)
            logical = int(rec.get("logical") or 512)
            if sectors > 0 and logical > 0:
                self._scan_block_bytes = sectors * logical
            return
        if self._scan_stale_file and not self._scan_foreign:
            if (kind in ("block", "sector")
                    and len(self._scan_pending) < _SCAN_PENDING_MAX):
                self._scan_pending.append(rec)  # до подтверждения сегмента
            return  # done/fatal неподтверждённого сегмента — как раньше: пропуск
        if (self._scan_foreign or self._scan_stale_file
                or not self._scan_meta_seen):
            return  # нельзя проверить владельца — записи не применяем
        if kind in ("block", "recheck"):  # recheck — замер после освежения
            try:
                ms = None if "error" in rec else float(rec["ms"])
            except (KeyError, TypeError, ValueError):
                ms = None
            if kind == "block":
                self._add_block(ms, rec.get("lba"))
            # shortcut: только блоки ≥150 мс — программа освежает лишь их;
            # другой порог потребует номера для каждого блока.
            elif rec.get("lba") in self._scan_slow:
                self._scan_buckets[self._scan_slow[rec["lba"]]] = classify(ms)
        elif kind == "sector" and "error" in rec:
            try:
                self._scan_bad.append(int(rec.get("lba", 0)))
            except (TypeError, ValueError):
                pass
        elif kind == "done":
            self._scan_finished = True
            self._record_scan_result()
            # Терминал засчитываем только из файла, привязанного к сессии:
            # иначе старый done-файл сохранил бы результаты прошлого прогона.
            if self._scan_meta_verified:
                self._scan_terminal_seen = True
                self._scan_terminal_pid = self._scan_seen_pid
        elif kind == "fatal":
            self._scan_error = str(rec.get("error", "unknown"))
            self._record_scan_result("aborted")
            if self._scan_meta_verified:
                self._scan_terminal_seen = True
                self._scan_terminal_pid = self._scan_seen_pid

    def _add_block(self, ms: Optional[float], lba) -> None:
        bucket = classify(ms)
        self._scan_buckets.append(bucket)
        if bucket in (4, 5) and isinstance(lba, int):
            self._scan_slow[lba] = len(self._scan_buckets) - 1

    def reload_result(self) -> None:
        """Дочитать файл результата: освежение дописало в него новые замеры."""
        if self._scan_file is not None:
            self._read_scan_file(str(self._scan_file))
            self._update_scan_controls()

    def _places(self) -> list:
        """Смещения участков в байтах — для сравнения со следующей проверкой."""
        # lba в записях helper — всегда по 512 байт, и на дисках 4Kn
        return surface_places.pack([x * 512 for x in self._scan_slow],
                                   [x * 512 for x in self._scan_bad],
                                   self._scan_block_bytes)

    def _apply_resumed_meta(self, rec: dict) -> None:
        """meta с resumed_from — заголовок продолжения прерванного прогона.

        Если её pid совпадает с сессией и device+serial — с предыдущим
        сегментом, файл подтверждён: накопленные в _scan_pending записи
        с lba < resumed_from переносятся в корзины/бэды. Иначе сегмент
        остаётся неподтверждённым — записи копятся дальше.
        """
        device = str(rec.get("device") or "")
        serial = str(rec.get("serial") or "")
        if self._scan_stale_file:
            prev_device = self._scan_pending_device
            prev_serial = self._scan_pending_serial
        else:
            prev_device = self._scan_meta_device
            prev_serial = self._scan_meta_serial
        meta_pid = rec.get("pid")
        pid_match = (meta_pid is not None
                     and self._scan_seen_pid is not None
                     and int(meta_pid or 0) == int(self._scan_seen_pid))
        if self._scan_meta_verified and not pid_match:
            return  # чужая meta не отменяет уже подтверждённый файл
        if device == prev_device and serial == prev_serial and pid_match:
            # Метки носителя сегмента продолжения — итог после перезапуска
            # приложения тоже пишется по карте.
            _ms, _mk = rec.get("media_state"), rec.get("media_mark")
            if _ms or _mk:
                self._scan_meta_media = (_ms, _mk)
            try:
                boundary = int(rec.get("resumed_from") or 0)
            except (TypeError, ValueError):
                boundary = 0
            for pend in self._scan_pending:
                try:
                    lba = int(pend.get("lba") or 0)
                except (TypeError, ValueError):
                    continue
                if lba >= boundary:
                    continue  # участок перечитают в новом сегменте
                if pend.get("kind") == "block":
                    try:
                        ms = None if "error" in pend else float(pend["ms"])
                    except (KeyError, TypeError, ValueError):
                        ms = None
                    self._add_block(ms, lba)
                elif pend.get("kind") == "sector" and "error" in pend:
                    self._scan_bad.append(lba)
            self._scan_pending = []
            self._scan_pending_device = ""
            self._scan_pending_serial = ""
            # Файл подтверждён: заголовок продолжения — текущий сегмент.
            self._scan_stale_file = False
            self._scan_meta_seen = True
            self._scan_meta_device = device
            self._scan_meta_serial = serial
            self._scan_foreign = not self._scan_identity_ok()
            self._scan_owner_confirmed = not self._scan_foreign
            self._scan_meta_verified = True
            self._scan_total = int(rec.get("total_blocks") or 0)
            sectors = int(rec.get("block_sectors") or 0)
            logical = int(rec.get("logical") or 512)
            if sectors > 0 and logical > 0:
                self._scan_block_bytes = sectors * logical
            logger.info(
                "scan file for %s confirmed by resumed meta "
                "(resumed_from=%s, pid=%s)", device, boundary, meta_pid)
            return
        # Сегмент не подтверждён — продолжать копить в _scan_pending.
        self._scan_stale_file = True
        self._scan_pending_device = device
        self._scan_pending_serial = serial

    def _update_scan_progress(self) -> None:
        done = len(self._scan_buckets)
        total = self._scan_total
        pct = int(done * 100 / total) if total else 0
        self._scan_progress.setValue(pct)
        done_gb = done * self._scan_block_bytes / 1e9
        total_gb = total * self._scan_block_bytes / 1e9
        eta = ""
        if self._scan_running and self._scan_started_ts and done > 0 and total > done:
            elapsed = time.monotonic() - self._scan_started_ts
            remaining = elapsed * (total - done) / done
            eta = _(" · осталось {t}").format(t=_fmt_remaining(remaining))
        self._scan_progress_text.setText(
            _("{p} % · {x} из {y} ГБ{eta}").format(
                p=pct, x=f"{done_gb:.1f}", y=f"{total_gb:.1f}", eta=eta)
        )

    def _update_bad_link(self) -> None:
        n = len(self._scan_bad)
        self._bad_link.setVisible(bool(n) and self._show_repair_link)
        if n:
            self._bad_link.setText(
                f'<a href="repair" style="color: {semantic("link")};">'
                + _("Найдено нечитаемых секторов: {n} → "
                    "Обслуживание → Ремонт поверхности").format(n=n)
                + "</a>"
            )

    def refresh_controls(self) -> None:
        """Пересчитать кнопки — хост зовёт при смене своей занятости."""
        self._update_scan_controls()

    def check_status(self) -> None:
        """Подхватить уже идущую проверку (публичный вход для хостов)."""
        self._check_scan_status_once()

    def _scan_status_text(self) -> str:
        return self._scan_status.text()
