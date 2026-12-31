"""ui/views/diagnostics_by_type_view.py — «Диагностика» по типу диска (W2.3).

Состав экрана зависит от ``core.device_capabilities.detect(...).kind``:

- ``hdd``       — самопроверка + проверка поверхности (карта)
- ``ssd``/``nvme`` — самопроверка + износ памяти + журнал ошибок
- ``usb_flash`` — проверка на поддельный объём через f3 (W5.3)
- ``unknown``   — самопроверка + пояснение «тип диска не определён»

Все привилегированные вызовы идут через ``core.privileged_helper``; сами
функции вызываются как атрибуты модуля — тесты подменяют их monkeypatch'ем.
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import ata_link, device_capabilities, flash_check, privileged_helper
from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.full_check import estimate_step_seconds, fmt_remaining
from core.health_gatekeeper import health_label as _health_label
from core.freshness import local_time
from core.i18n import _
from core.iface_verdict import IfaceFacts, judge_link
from core.maintenance_manager import CallWorker
from core.media_identity import media_capture
from ui.theme_helpers import semantic
from ui.widgets.check_card import CheckCard
from ui.widgets.collapsible import Collapsible
from ui.widgets.status_line import StatusLine as _StatusLine
from ui.widgets.slow_blocks_box import SlowBlocksBox
from ui.widgets.surface_scan_panel import SurfaceScanPanel
from ui.widgets.message_box import question as _confirm_q

logger = logging.getLogger(__name__)

# Module registry of every started CallWorker of this view — attached to a
# live view or already detached from a dying one (same contract as
# _LIVE_PRECHECK_WORKERS in recovery_hub_view).  A running QThread must keep
# a strong reference until 'finished', otherwise teardown deletes the C++
# QThread on a live thread → 'QThread: Destroyed while still running' crash.
# The f3 flash check runs tens of minutes: without this registry (and the
# cancel event below) closing the app during the check killed the thread
# mid-f3write and left test *.h2w files on the flash drive.
_LIVE_CALL_WORKERS: set = set()

_ABOUT_TO_QUIT_HOOKED = False
_DRAIN_BUDGET_MS = 2000    # total cap for the escalation phase
_DRAIN_PER_THREAD_MS = 500  # per-thread cap inside the escalation budget
# Кооперативное окно отмены: cancel-watcher runner'а даёт f3 ~3 с после
# SIGTERM (proc.wait(timeout=3.0) → kill), затем finally в run_check
# убирает *.h2w. Окно покрывает watcher-окно + запас на cleanup — иначе
# QThread.terminate() оборвал бы run() до finally: файлы бы остались.
_CANCEL_GRACE_MS = 5000


def _hook_about_to_quit() -> None:
    """Connect the drain below to QApplication.aboutToQuit — once."""
    global _ABOUT_TO_QUIT_HOOKED
    if _ABOUT_TO_QUIT_HOOKED:
        return
    app = QApplication.instance()
    if app is None:
        return
    app.aboutToQuit.connect(_drain_live_call_workers)
    _ABOUT_TO_QUIT_HOOKED = True


def _drain_live_call_workers() -> None:
    """Cooperative cancel, then bounded escalation, for live CallWorkers.

    Фазы:
      1) выставить ВСЕ cancel-события сразу — cancel-watcher каждого
         runner'а шлёт своему f3 terminate параллельно (окна
         SIGTERM→SIGKILL идут у всех одновременно);
      2) кооперативное окно _CANCEL_GRACE_MS — дождаться выхода f3 и
         завершения finally-cleanup в run_check: terminate() раньше
         обошёл бы 'finally' и оставил тестовые файлы + залипший поток;
      3) эскалация: поток, переживший окно (процесс проигнорировал и
         SIGKILL, либо runner без cancel-механики), — terminate() + wait:
         при выходе живой QThread не должен пережить разбор.
    """
    workers = list(_LIVE_CALL_WORKERS)
    for w in workers:
        try:
            cancel = getattr(w, "_cancel_event", None)
            if cancel is not None:
                cancel.set()
        except (RuntimeError, AttributeError):
            pass  # wrapper already dead or a test double

    deadline = time.monotonic() + _CANCEL_GRACE_MS / 1000
    for w in workers:
        try:
            if not w.isRunning():
                continue
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms > 0:
                w.wait(remaining_ms)
        except (RuntimeError, AttributeError):
            pass  # wrapper already dead or a test double — nothing to wait on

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
            pass  # wrapper already dead or a test double — nothing to wait on

_SELFTEST_POLL_MS = 2_000

def _kind_names() -> dict:
    return {
        "hdd": _("Жёсткий диск"),
        "ssd": _("SSD-накопитель"),
        "nvme": _("NVMe-накопитель"),
        "usb_flash": _("USB-флеш-накопитель"),
        "unknown": _("Тип диска не определён"),
    }


def _aam_level_text(level: int) -> str:
    """Человекочитаемое имя уровня AAM."""
    if level == 0:
        return _("выключен")
    if level == 128:
        return _("128 — самый тихий")
    if level == 254:
        return _("254 — самый быстрый")
    return str(level)


# health_status снимка → уровень вердикта «Что с диском сейчас»
# (те же уровни, что у CheckCard.set_result / iface_verdict).
_HEALTH_TO_LEVEL = {
    "Good": "ok",
    "Caution": "attention",
    "Bad": "problem",
    "Failed": "problem",
    "ControllerFault": "attention",
}


def _wear_percent(snap: Optional[DeviceSnapshot]) -> Optional[float]:
    """Оценка износа флеш-памяти (0–100) по SMART-атрибутам снимка."""
    if snap is None:
        return None
    attrs = {a.name: a for a in snap.smart_attributes}
    a = attrs.get("NVMe_Percentage_Used")
    if a is not None:
        return float(a.raw)
    a = attrs.get("Percent_Lifetime_Remain")
    if a is not None:
        return max(0.0, 100.0 - float(a.raw))
    for name in ("Wear_Leveling_Count", "Media_Wearout_Indicator", "SSD_Life_Left"):
        a = attrs.get(name)
        if a is not None:
            return max(0.0, 100.0 - float(a.value))
    return None


class DiagnosticsByTypeView(QWidget):
    """Экран диагностики; состав блоков зависит от типа диска."""

    # device path — навигация «Обслуживание → Ремонт поверхности»
    repair_surface_requested = pyqtSignal(str)
    # (dev_gen, progress-dict) из воркера проверки флешки — потокобезопасно.
    flash_progress = pyqtSignal(object)

    def __init__(
        self,
        store: Optional[DeviceStateStore],
        *,
        helper_path: Optional[str] = None,
        op_mode_mgr=None,
        app_cfg=None,
        history_store=None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._store = store
        self._history_store = history_store
        self._helper_path = helper_path
        self._op_mode_mgr = op_mode_mgr
        self._app_cfg = app_cfg
        self._current_path: Optional[str] = None
        self._caps: Optional[device_capabilities.DeviceCapabilities] = None
        self._workers: list = []

        # device → (token, conn_ids): токен отличает запросы,
        # conn_ids доказывает, что результат принадлежит тому же
        # физическому подключению (замена диска на том же пути без
        # события удаления не показывается).
        self._seek_running: dict = {}
        self._dev_gen = 0
        # Генерации операций: ответ статуса прошлой операции не должен
        # отменить отслеживание новой (старт/стоп сдвигают счётчик).
        self._st_op_gen = 0
        self._st_status_pending = False
        self._errlog_pending = False
        self._iface_journal_pending = False
        self._areas_pending = False
        self._aam_pending = False
        self._detected_dtype = ""
        # Исходная глубина очереди по пути устройства: (serial на момент
        # запроса, depth). Переживает смену экрана — sysfs-запись живёт
        # до явного восстановления; инвалидируется в _on_device_removed.
        # pending: path → токен запроса — поздний ответ инвалидированной
        # операции (диск вынули/воткнули другой) не снимет чужую блокировку.
        self._iface_saved_qd: dict = {}
        self._iface_qd_pending: dict = {}
        # Уровень последнего вердикта «Кабель и порт»: при "ok" действие
        # «Снизить нагрузку на кабель» прячется — лечить нечего.
        self._iface_last_level = ""
        # Состояние проверки флешки на подделку (f3write/f3read).
        self._fake_running = False
        # Активные проверки: путь → токен запуска. Живут независимо от того,
        # какой диск показан: смена диска воркер не останавливает, а повторный
        # запуск на той же ФС дал бы гонку за одни и те же файлы *.h2w.
        # Токен инвалидируется событием device_removed — «генерация
        # подключения»: заместитель на том же пути не унаследует ни
        # блокировку, ни результат чужой проверки (серийники не нужны).
        self._active_flash_checks: dict = {}
        # путь → threading.Event отмены: выставляется при удалении устройства,
        # закрытии вида и выходе приложения — воркер передаёт его в
        # flash_check.run_check_for_device, f3 получает terminate, а блок
        # finally run_check убирает тестовые файлы.
        self._flash_cancel_events: dict = {}

        self.flash_progress.connect(self._on_fake_progress)
        # deleteLater() обходит closeEvent — деструктор прикрываем тоже:
        # 'destroyed' доезжает до обрыва дочерних QThread.
        self.destroyed.connect(lambda *_: self._on_destroyed())

        self._selftest_timer = QTimer(self)
        self._selftest_timer.setInterval(_SELFTEST_POLL_MS)
        self._selftest_timer.timeout.connect(self._poll_selftest)

        self._st_anim_timer = QTimer(self)
        self._st_anim_timer.setInterval(400)
        self._st_anim_timer.timeout.connect(self._tick_selftest_anim)
        self._st_anim_phase = 0
        self._st_running_base = ""


        self._build_ui()
        if store is not None:
            store.device_updated.connect(self._on_device_updated)
            store.device_removed.connect(self._on_device_removed)
            store.devices_cleared.connect(self._on_devices_cleared)

    # --- делегаты состояния проверки поверхности -----------------------
    # Все _scan*/_bad_link атрибуты и методы живут на self._scan_panel
    # (ui.widgets.surface_scan_panel): чтение и запись прозрачно
    # переадресуются — внешний код и тесты не переписываются.
    def __getattr__(self, name):
        if name == "_bad_link" or "_scan" in name:
            panel = self.__dict__.get("_scan_panel")
            if panel is not None:
                return getattr(panel, name)
        raise AttributeError(
            f"{type(self).__name__} has no attribute {name!r}")

    def __setattr__(self, name, value):
        if (name == "_bad_link" or "_scan" in name) and \
                "_scan_panel" in self.__dict__:
            setattr(self.__dict__["_scan_panel"], name, value)
        else:
            super().__setattr__(name, value)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setSpacing(12)

        self._title = QLabel(_("Диагностика"))
        self._title.setStyleSheet("font-size: 15px; font-weight: bold;")
        self._title.setAccessibleName(_("Заголовок диагностики"))
        layout.addWidget(self._title)

        self._unknown_note = QLabel(
            _("Тип диска не определён — доступна только самопроверка. "
              "Остальные проверки зависят от типа диска.")
        )
        self._unknown_note.setWordWrap(True)
        self._unknown_note.setStyleSheet(f"color: {semantic('muted')}; font-size: 12px;")
        self._unknown_note.setVisible(False)
        layout.addWidget(self._unknown_note)

        # Порядок блоков — раздел 1 DIAGNOSTICS_REDESIGN_PLAN (D4):
        # итог → самопроверка → кабель/порт → поверхность → скорость
        # головок → износ → журнал ошибок → подделка → Дополнительно →
        # история. Группы показываются по типу диска (_apply_kind).
        self._now_group = self._build_now_group()
        self._selftest_group = self._build_selftest_group()
        self._iface_group = self._build_interface_group()
        self._surface_group = self._build_surface_group()
        self._seek_group = self._build_seek_group()
        self._wear_group = self._build_wear_group()
        self._errlog_group = self._build_errlog_group()
        self._fake_group = self._build_fake_group()
        # «Дополнительно»: HPA/DCO/ATA Security + AAM (решение владельца
        # 7.1 — AAM оставить, но спрятать).
        self._areas_group = self._build_areas_group()
        self._aam_box = self._build_aam_box()
        self._extra_group = self._build_extra_group()
        from ui.widgets.check_history_panel import CheckHistoryPanel
        self._history_panel = CheckHistoryPanel(self._history_store)
        for g in (self._now_group, self._selftest_group, self._iface_group,
                  self._surface_group, self._seek_group, self._wear_group,
                  self._errlog_group, self._fake_group, self._extra_group,
                  self._history_panel):
            layout.addWidget(g)

        layout.addStretch()
        scroll.setWidget(inner)
        root.addWidget(scroll)

    def _build_now_group(self) -> CheckCard:
        """Блок «Что с диском сейчас» (D4, решение владельца 7.3):
        вердикт по снимку (health_status → уровень set_result) + дата
        последней проверки из истории. Без кнопок — только сводка."""
        card = CheckCard(
            _("Что с диском сейчас"),
            _("Итог по данным самого диска и истории проверок."),
            safe=True)
        self._now_card = card
        return card

    def _refresh_now_block(self, snap: Optional[DeviceSnapshot]) -> None:
        """Обновить сводку: вердикт health_status + последняя проверка."""
        status = (snap.health_status if snap is not None else "") or "Unknown"
        level = _HEALTH_TO_LEVEL.get(status, "unknown")
        actions: tuple = ()
        if level == "ok":
            actions = (_("Ничего делать не нужно"),)
        elif level in ("attention", "problem"):
            actions = (_("Сделайте копию важных данных"),
                       _("Проверьте диск блоками ниже"))
        self._now_card.set_result(
            level, _health_label(status), self._last_check_line(), actions)

    def _last_check_line(self) -> str:
        """«Последняя проверка: <дата>» из device_checks или «ещё не
        проверялся». История — бонус: её отсутствие не ломает экран."""
        rows = []
        try:
            store = self._history_store
            if store is None:
                from core.check_recorder import _get_store
                store = _get_store()
            if store is not None and self._current_path:
                mark = None
                try:
                    from core.media_identity import media_mark as _mm
                    mark = _mm(self._current_path) or None
                except Exception:
                    pass
                rows = store.checks(
                    self._current_path, limit=1, media_mark=mark) or []
        except Exception:  # noqa: BLE001 — история недоступна: просто нет строк
            logger.exception("last-check lookup failed for %s",
                             self._current_path)
        if not rows:
            return _("Диск ещё не проверялся.")
        when = local_time(rows[0].get("started_at") or "")
        return _("Последняя проверка: {d}").format(d=when or "—")

    def _selftest_duration_text(self, snap: Optional[DeviceSnapshot]) -> str:
        """Метка времени самопроверки — оценки estimate_step_seconds (F6):
        короткая ~2 мин, длинная — по объёму диска или «несколько часов»."""
        short = estimate_step_seconds("selftest_short", snap)
        long_ = estimate_step_seconds("selftest_long", snap)
        return _("короткая {s} · полная {l}").format(
            s=fmt_remaining(short) if short else _("~2 мин"),
            l=fmt_remaining(long_) if long_ else _("несколько часов"))

    def _refresh_durations(self, snap: Optional[DeviceSnapshot]) -> None:
        """Обновить метки времени карточек по снимку (объём → секунды)."""
        self._selftest_card.set_duration(self._selftest_duration_text(snap))
        sec = estimate_step_seconds("surface", snap)
        self._surface_card.set_duration(
            fmt_remaining(sec) if sec else _("зависит от объёма диска"))
        sec = estimate_step_seconds("flash_f3", snap)
        self._fake_card.set_duration(
            fmt_remaining(sec) if sec else _("десятки минут"))

    def _build_selftest_group(self) -> CheckCard:
        card = CheckCard(
            _("Самопроверка диска"),
            _("Встроенный тест SMART: диск сам проверяет свою электронику "
              "и поверхность и выдаёт итог «норма / сбой». Тест выполняется "
              "внутри диска — компьютер не участвует, диск остаётся "
              "доступным. Данные не изменяются."),
            safe=True, duration=self._selftest_duration_text(None),
            needs_root=True)
        self._selftest_card = card
        # Статус — собственная StatusLine (_st_status, на неё завязаны
        # тесты и анимация прогресса); встроенная строка карточки скрыта.
        card.set_result_visible(False)

        row_w = QWidget()
        row = QHBoxLayout(row_w)
        row.setContentsMargins(0, 0, 0, 0)
        self._btn_st_short = QPushButton(_("Быстрая проверка"))
        self._btn_st_short.setAccessibleName(_("Запустить быструю самопроверку"))
        self._btn_st_short.setToolTip(_("Несколько минут"))
        self._btn_st_short.clicked.connect(lambda: self._run_selftest("short"))
        self._btn_st_long = QPushButton(_("Полная проверка"))
        self._btn_st_long.setAccessibleName(_("Запустить полную самопроверку"))
        self._btn_st_long.setToolTip(_("Может занять часы"))
        self._btn_st_long.clicked.connect(lambda: self._run_selftest("long"))
        row.addWidget(self._btn_st_short)
        row.addWidget(self._btn_st_long)
        self._btn_st_abort = QPushButton(_("Остановить"))
        self._btn_st_abort.setAccessibleName(_("Прервать самопроверку диска"))
        self._btn_st_abort.setToolTip(
            _("Прерывает выполняющуюся самопроверку"))
        self._btn_st_abort.setEnabled(False)
        self._btn_st_abort.clicked.connect(self._abort_selftest)
        row.addWidget(self._btn_st_abort)
        row.addStretch()
        card.insert_body_widget(row_w)

        self._st_status = _StatusLine(_("Статус самопроверки"))
        self._st_status.set_status("info", _("Самопроверка не запускалась"))
        card.insert_body_widget(self._st_status, before_details=True)
        return card

    def _build_surface_group(self) -> CheckCard:
        card = CheckCard(
            _("Поверхность диска"),
            _("Нет ли плохих участков: «медленный» — блок отвечает дольше "
              "150 мс, «не читается» — ошибка чтения."),
            safe=True, duration=_("зависит от объёма диска"), needs_root=True)
        self._surface_card = card
        # Прогресс и статус скана — внутри SurfaceScanPanel.
        card.set_result_visible(False)

        # Панель с живой проверкой поверхности (та же, что встроена во
        # «Восстановление данных»): вся стейт-машина — внутри неё,
        # _scan*-атрибуты делегируются к ней через __getattr__/__setattr__.
        self._scan_panel = SurfaceScanPanel(
            self._store,
            helper_path=self._helper_path,
            call_async=lambda fn, on_done: self._call_async(fn, on_done),
            parent=card,
        )
        self._scan_panel.bad_link_clicked.connect(
            lambda: self._on_bad_link(""))
        card.insert_body_widget(self._scan_panel)

        self._refresh_box = SlowBlocksBox(
            self._scan_panel, self._store,
            call_async=lambda fn, on_done: self._call_async(fn, on_done),
            helper_path=self._helper_path, op_mode_mgr=self._op_mode_mgr,
            app_cfg=self._app_cfg)
        card.insert_body_widget(self._refresh_box, before_details=True)
        return card

    def _build_wear_group(self) -> CheckCard:
        card = CheckCard(
            _("Износ SSD"),
            _("Оценка по показаниям диска. Высокий износ — повод чаще "
              "делать резервные копии."),
            safe=True)
        self._wear_card = card
        card.set_result_visible(False)
        self._wear_status = _StatusLine(_("Статус износа памяти"))
        self._wear_status.set_status("info", _("Нет данных"))
        card.insert_body_widget(self._wear_status)
        self._wear_bar = QProgressBar()
        self._wear_bar.setRange(0, 100)
        self._wear_bar.setAccessibleName(_("Шкала износа памяти"))
        self._wear_bar.setFixedHeight(14)
        self._wear_bar.setVisible(False)
        card.insert_body_widget(self._wear_bar)
        return card

    def _build_errlog_group(self) -> CheckCard:
        card = CheckCard(
            _("Журнал ошибок диска"),
            _("Записи самого диска о сбоях: «ошибок нет» или сколько "
              "новых ошибок появилось. Только чтение — данные не "
              "изменяются."),
            safe=True, duration=_("несколько секунд"), needs_root=True)
        self._errlog_card = card
        card.set_result_visible(False)
        self._fault_list = QLabel(_("Ошибок в журнале нет"))
        self._fault_list.setWordWrap(True)
        self._fault_list.setAccessibleName(_("Последние ошибки диска"))
        card.insert_body_widget(self._fault_list)
        self._btn_errlog = card.set_primary(
            _("Запросить журнал ошибок диска"), self._on_errlog)
        self._errlog_details = QTextEdit()
        self._errlog_details.setReadOnly(True)
        self._errlog_details.setMaximumHeight(160)
        self._errlog_details.setAccessibleName(_("Подробно: журнал ошибок диска"))
        self._errlog_details.setPlaceholderText(_("Подробно: ответ контроллера диска"))
        self._errlog_details.setStyleSheet("font-family: monospace; font-size: 11px;")
        self._errlog_details.setVisible(False)
        card.insert_body_widget(self._errlog_details, before_details=True)
        return card

    def _build_fake_group(self) -> CheckCard:
        card = CheckCard(
            _("Проверка на подделку"),
            _("Свободное место флешки заполняется тестовыми файлами, затем "
              "они читаются обратно — так выявляется завышенный объём. "
              "Тестовые файлы удаляются после проверки. Флешка должна быть "
              "подключена и видна в папках. Важные файлы лучше сначала "
              "скопировать в другое место: если флешка поддельная, проверка "
              "может их испортить."),
            # Не «Меняет настройки»: проверка пишет тестовые файлы на
            # свободное место (удаляются после), настроек не трогает.
            safe=False, safe_label=_("Пишет тестовые файлы"),
            duration=_("десятки минут"), needs_root=False)
        self._fake_card = card
        card.set_result_visible(False)

        self._fake_progress = QProgressBar()
        self._fake_progress.setRange(0, 100)
        self._fake_progress.setValue(0)
        self._fake_progress.setAccessibleName(_("Прогресс проверки флешки"))
        self._fake_progress.setFixedHeight(14)
        card.insert_body_widget(self._fake_progress)

        self._fake_progress_text = QLabel("")
        self._fake_progress_text.setAccessibleName(
            _("Счётчик прогресса проверки флешки"))
        self._fake_progress_text.setStyleSheet("font-size: 11px;")
        card.insert_body_widget(self._fake_progress_text)

        self._btn_fake_check = card.set_primary(
            _("Проверить флешку"), self._on_fake_check)
        self._btn_fake_check.setAccessibleName(
            _("Запустить проверку флешки на поддельный объём"))
        self._btn_fake_check.setToolTip(
            _("Может занять десятки минут — зависит от объёма и скорости"))

        self._fake_status = _StatusLine(_("Статус проверки флешки"))
        self._fake_status.set_status("info", _("Проверка не запускалась"))
        card.insert_body_widget(self._fake_status, before_details=True)
        return card

    def _build_interface_group(self) -> CheckCard:
        """Блок «Кабель и порт» (D3): карточка с одной проверкой —
        состояние подключения + журнал ядра, вывод — вердикт judge_link.
        Изменяющие настройки действия (очередь команд, AAM) — в меню
        «Ещё действия»."""
        card = CheckCard(
            _("Кабель и порт"),
            _("Проверяет, нет ли проблем с подключением диска "
              "(кабель, порт). Иногда диск исправен, а ошибки идут "
              "из-за плохого кабеля — здесь это проверяется безопасно."),
            safe=True, duration=_("~10 секунд"), needs_root=True)
        self._iface_card = card

        # Подсказка про 184/199 из снимка и текущее состояние линка —
        # контекст над выводом проверки.
        self._iface_hint = QLabel()
        self._iface_hint.setWordWrap(True)
        self._iface_hint.setStyleSheet(
            f"color: {semantic('warn')}; font-size: 12px;")
        self._iface_hint.setVisible(False)
        card.insert_body_widget(self._iface_hint)

        self._iface_info = QLabel("")
        self._iface_info.setWordWrap(True)
        self._iface_info.setAccessibleName(_("Состояние канала SATA"))
        self._iface_info.setStyleSheet(
            f"color: {semantic('muted')}; font-size: 12px;")
        card.insert_body_widget(self._iface_info)

        self._btn_iface_check = card.set_primary(
            _("Проверить подключение"), self._on_iface_check)

        # Действия, меняющие настройки — видимые строки с пояснением,
        # а не прятки в меню «Ещё действия»
        self._btn_iface_qd1 = card.add_action_row(
            _("Снизить нагрузку на кабель (временно)"),
            _("Диск будет принимать по одной команде за раз — меньше "
              "ошибок на плохом кабеле. Обратимо, до перезагрузки."),
            self._on_iface_qd1)
        self._btn_iface_qd_restore = card.add_action_row(
            _("Вернуть как было"),
            _("Вернуть прежнюю глубину очереди команд"),
            self._on_iface_qd_restore)
        # AAM — устаревшая функция, переехала в «Дополнительно» (D4,
        # решение владельца 7.1): см. _build_aam_box.

        # Статус изменяющих операций с каналом (очередь команд) — внизу
        # карточки; статус AAM — в своей рамке в «Дополнительно».
        self._iface_status = _StatusLine(_("Статус операций с каналом"))
        self._iface_status.set_status("info", _("Операции не выполнялись"))
        card.insert_body_widget(self._iface_status, before_details=True)
        return card

    def _build_seek_group(self) -> CheckCard:
        # Решение владельца 7.2: Seek — видимая карточка для всех HDD
        # (не прячем в «Ещё»). Вывод — «в норме / разброс вырос».
        card = CheckCard(
            _("Скорость головок (для HDD)"),
            _("Тест задержек при прыжках головок — аналог butterfly/random "
              "seek в Victoria. Рост разброса задержек — признак износа "
              "механики актуатора. Только чтение — данные в безопасности."),
            safe=True, duration=_("несколько секунд"), needs_root=True)
        self._seek_card = card
        card.set_result_visible(False)

        row_w = QWidget()
        row = QHBoxLayout(row_w)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(QLabel(_("Паттерн:")))
        self._seek_pattern = QComboBox()
        self._seek_pattern.addItem(_("Butterfly (края навстречу)"), "butterfly")
        self._seek_pattern.addItem(_("Random (случайно)"), "random")
        self._seek_pattern.setAccessibleName(_("Паттерн seek-теста"))
        row.addWidget(self._seek_pattern)
        row.addStretch()
        card.insert_body_widget(row_w)

        self._btn_seek = card.set_primary(
            _("Запустить тест позиционирования"), self._on_seek)
        self._btn_seek.setToolTip(
            _("~200 чтений 4K по паттерну, несколько секунд. "
              "Нужен пароль администратора."))

        self._seek_status = _StatusLine(_("Статус теста позиционирования"))
        self._seek_status.set_status("info", _("Тест не запускался"))
        card.insert_body_widget(self._seek_status, before_details=True)
        self._seek_result = QLabel("")
        self._seek_result.setWordWrap(True)
        self._seek_result.setAccessibleName(_("Результаты seek-теста"))
        card.insert_body_widget(self._seek_result, before_details=True)
        return card

    def _build_areas_group(self) -> QGroupBox:
        box = QGroupBox(_("Скрытая область и защита"))
        layout = QVBoxLayout(box)
        desc = QLabel(
            _("Скрытая область HPA, заводская конфигурация DCO и статус "
              "ATA-пароля — только просмотр. Изменение этих настроек "
              "опасно (забытый пароль блокирует диск навсегда) и "
              "намеренно не реализовано.")
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {semantic('muted')}; font-size: 12px;")
        layout.addWidget(desc)

        self._areas_text = QLabel(_("Сведения не запрашивались"))
        self._areas_text.setWordWrap(True)
        self._areas_text.setAccessibleName(
            _("Состояние HPA, DCO и ATA Security"))
        layout.addWidget(self._areas_text)
        row = QHBoxLayout()
        self._btn_areas = QPushButton(_("Показать области и защиту"))
        self._btn_areas.setAccessibleName(_("Запросить HPA/DCO/ATA Security"))
        self._btn_areas.setToolTip(
            _("hdparm -N, --dco-identify, -I — только чтение. "
              "Нужен пароль администратора."))
        self._btn_areas.clicked.connect(self._on_areas)
        row.addWidget(self._btn_areas)
        row.addStretch()
        layout.addLayout(row)
        return box

    def _build_aam_box(self) -> QGroupBox:
        """AAM (громкость позиционирования) — устаревшая функция, живёт
        в «Дополнительно» (решение владельца 7.1). Обработчики прежние:
        _on_iface_aam_get / _on_iface_aam_set; имя _iface_aam сохранено
        для тестов и _reset_interface_state."""
        box = QGroupBox(_("AAM — громкость позиционирования"))
        layout = QVBoxLayout(box)
        desc = QLabel(
            _("Acoustic Management (hdparm -M) — устаревшая функция: "
              "диски после ~2010 её игнорируют, но команда безвредна. "
              "Потребуется пароль администратора.")
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(f"color: {semantic('muted')}; font-size: 12px;")
        layout.addWidget(desc)

        self._iface_aam = QLabel(_("AAM: не опрашивался"))
        self._iface_aam.setAccessibleName(_("Уровень AAM"))
        layout.addWidget(self._iface_aam)

        row = QHBoxLayout()
        self._btn_aam_get = QPushButton(_("Статус AAM"))
        self._btn_aam_get.setAccessibleName(_("Опросить уровень AAM"))
        self._btn_aam_get.clicked.connect(self._on_iface_aam_get)
        row.addWidget(self._btn_aam_get)
        self._aam_set_buttons = []
        for label, lvl, tip in (
            (_("AAM: тише (128)"), 128,
             _("AAM 128 — самый тихий режим позиционирования")),
            (_("AAM: быстрее (254)"), 254, _("AAM 254 — самый быстрый")),
            (_("AAM: выключить"), 0, _("AAM выключен")),
        ):
            btn = QPushButton(label)
            btn.setAccessibleName(label)
            btn.setToolTip(
                tip + "\n" + _("устаревшая функция — может не действовать"))
            btn.clicked.connect(
                lambda _checked=False, v=lvl: self._on_iface_aam_set(v))
            row.addWidget(btn)
            self._aam_set_buttons.append(btn)
        row.addStretch()
        layout.addLayout(row)

        self._aam_status = _StatusLine(_("Статус операций AAM"))
        self._aam_status.set_status("info", "")
        layout.addWidget(self._aam_status)
        return box

    def _build_extra_group(self) -> Collapsible:
        """«Дополнительно» — редкие и опасные инструменты, свёрнуто по
        умолчанию: скрытая область и защита (HPA/DCO/ATA Security) + AAM."""
        extra = Collapsible(_("Дополнительно"), parent=self)
        extra.button().setAccessibleName(
            _("Дополнительно — редкие и опасные инструменты"))
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)
        lay.addWidget(self._areas_group)
        lay.addWidget(self._aam_box)
        extra.set_content(content)
        return extra

    # ------------------------------------------------------------------
    # Device / kind
    # ------------------------------------------------------------------

    def set_device(self, path: str) -> None:
        self._dev_gen += 1  # ответы на запросы прошлого диска теперь протухли
        # Single-flight флаги относятся к прошлым запросам: протухшие
        # ответы сами их снимут, но новый опрос диска ждать не должен.
        self._scan_status_pending = False
        self._st_status_pending = False
        self._current_path = path
        snap = self._store.device(path) if self._store is not None else None
        dtype = (snap.device_type if snap else "") or ""
        self._detected_dtype = dtype
        try:
            self._caps = device_capabilities.detect(path, dtype)
        except Exception:  # noqa: BLE001 — sysfs может быть недоступен
            logger.exception("device_capabilities.detect failed for %s", path)
            self._caps = None
        kind = self._caps.kind if self._caps is not None else "unknown"
        title = _("Диагностика")
        if snap is not None and (snap.model or path):
            title = f"{_('Диагностика')}: {snap.model or path}"
        self._title.setText(f"{title} · {_kind_names().get(kind, kind)}")
        self._history_panel.set_device(path)
        self._scan_panel.set_device(path)
        self._scan_panel.set_capability(
            self._caps.surface_scan if self._caps is not None else None)
        self._apply_kind(kind)
        self._reset_selftest_display()
        self._reset_fake_state()
        self._errlog_details.setPlainText("")
        self._errlog_details.setVisible(False)
        self._reset_interface_state()
        self._refresh_interface(snap)
        self._refresh_wear(snap)
        self._refresh_fault_list()
        self._refresh_now_block(snap)
        self._refresh_durations(snap)
        if kind == "hdd" and self._caps is not None:
            self._apply_scan_capability()
            self._check_scan_status_once()
        if not self._selftest_group.isHidden():
            self._poll_selftest()  # запросить статус нового диска

    def _apply_kind(self, kind: str) -> None:
        vis = {
            "hdd": ("selftest", "surface", "seek", "iface", "areas"),
            "ssd": ("selftest", "wear", "errlog", "iface", "areas"),
            "nvme": ("selftest", "wear", "errlog"),
            "usb_flash": ("fake",),
            "unknown": ("selftest",),
        }.get(kind, ("selftest",))
        groups = {
            "selftest": self._selftest_group,
            "surface": self._surface_group,
            "wear": self._wear_group,
            "errlog": self._errlog_group,
            "iface": self._iface_group,
            "seek": self._seek_group,
            "areas": self._areas_group,
            "fake": self._fake_group,
        }
        for key, group in groups.items():
            group.setVisible(key in vis)
        # «Дополнительно» (HPA/DCO + AAM) показывается там же, где раньше
        # был блок областей: hdd/ssd. Свёрнуто по умолчанию всегда.
        self._extra_group.setVisible("areas" in vis)
        self._unknown_note.setVisible(kind == "unknown")
        # Одна главная кнопка на экран.
        self._btn_scan_start.setDefault("surface" in vis)
        self._btn_st_short.setDefault("selftest" in vis and "surface" not in vis)
        self._btn_fake_check.setDefault("fake" in vis)

    def _on_device_updated(self, snap) -> None:
        # Сигнал store.device_updated передаёт DeviceSnapshot, не строку.
        path = snap.path if isinstance(snap, DeviceSnapshot) else str(snap)
        # Освежить идентификаторы сохранённой глубины очереди сразу при
        # уточнении снимка (serial из кэша → актуальный) для ЛЮБОГО
        # диска: если потом diskseq станет недоступен, serial останется
        # рабочим резервом. До фильтра current_path — запись относится
        # к пути, а не к выбранному экрану.
        self._iface_saved_qd_for(path)
        if path != self._current_path:
            return
        if not isinstance(snap, DeviceSnapshot) and self._store is not None:
            snap = self._store.device(path)
        self._refresh_wear(snap)
        self._refresh_fault_list()
        self._refresh_interface_hint(snap)
        self._refresh_now_block(snap)
        self._refresh_durations(snap)
        # Тип устройства мог уточниться (Unknown → NVMe и т.п.) —
        # пересчитать возможности и состав экрана, не трогая операции.
        dtype = snap.device_type or ""
        if dtype != self._detected_dtype:
            self._detected_dtype = dtype
            try:
                self._caps = device_capabilities.detect(
                    self._current_path, dtype)
            except Exception:  # noqa: BLE001 — sysfs может быть недоступен
                logger.exception(
                    "device_capabilities.detect failed for %s",
                    self._current_path)
                self._caps = None
            self._scan_panel.set_capability(
                self._caps.surface_scan if self._caps is not None else None)
            kind = self._caps.kind if self._caps is not None else "unknown"
            self._apply_kind(kind)
            if kind == "hdd" and self._caps is not None:
                self._apply_scan_capability()
                # Подхватить уже идущую проверку, как при открытии экрана.
                self._check_scan_status_once()

    # ------------------------------------------------------------------
    # Async helper calls
    # ------------------------------------------------------------------

    def _call_async(self, fn, on_done, cancel_event=None) -> None:
        w = CallWorker(fn, parent=self)
        if cancel_event is not None:
            # Python-атрибут — дренаж при выходе читает его безопасно даже
            # на полуразрушенном QObject (см. _drain_live_call_workers).
            w._cancel_event = cancel_event
        # Метка владения для реестра — plain Python attr, читается даже на
        # полуразрушенном QObject (см. _my_call_workers).
        w._diag_view = self
        self._workers.append(w)
        # Живой поток обязан иметь сильную ссылку до 'finished': реестр —
        # единственный источник истины о воркерах, включая уже отцепленные
        # от умирающего вида (см. _stop_call_workers).
        _LIVE_CALL_WORKERS.add(w)
        _hook_about_to_quit()

        # Берём заранее: к приходу done объект w может быть уже удалён.
        finished = getattr(w, "finished", None)

        def _finish(result):
            on_done(result)
            if finished is None:
                # Двойник без 'finished' — владение снимаем по done.
                try:
                    self._workers.remove(w)
                except ValueError:
                    pass

        w.done.connect(_finish)
        # Владение воркером — по 'finished', не по 'done': done эмитится
        # ВНУТРИ run() до возврата — поток в этот момент ещё жив, и
        # _stop_call_workers() обязан его видеть (иначе живой QThread
        # остаётся привязанным к умирающему виду).
        delete_later = getattr(w, "deleteLater", None)
        if finished is not None:
            def _forget(w=w, view=self):
                _LIVE_CALL_WORKERS.discard(w)
                try:
                    view._workers.remove(w)
                except (ValueError, AttributeError):
                    pass
            finished.connect(_forget)
            # Освободить объект потока после завершения — иначе завершённые
            # CallWorker'ы копятся как дочерние объекты весь долгий скан.
            if delete_later is not None:
                finished.connect(delete_later)
        w.start()

    # ------------------------------------------------------------------
    # Канал передачи данных (SATA link)
    # ------------------------------------------------------------------

    def _iface_serial(self, device: str) -> str:
        snap = self._store.device(device) if self._store is not None else None
        return (snap.serial if snap else "") or ""

    def _iface_conn_ids(self, device: str):
        """(diskseq, serial) — пара независимых идентификаторов
        подключения. diskseq растёт на каждое подключение устройства
        (заместитель на том же /dev имеет другой seq) и иммунен к
        уточнению SMART-снимка; serial — резервная идентичность."""
        seq = ""
        try:
            seq = (Path("/sys/block") / Path(device).name
                   / "diskseq").read_text().strip()
        except OSError:
            pass
        return (seq, self._iface_serial(device))

    @staticmethod
    def _iface_ids_relation(saved, cur) -> str:
        """Отношение идентичностей: "same" | "foreign" | "unknown".
        diskseq решающий: совпадение seq доказывает тот же диск
        (устаревший serial игнорируется), расхождение seq — доказанно
        чужой. Serial — резерв и НЕ является доказательством чужого:
        его расхождение может быть и уточнением кэша на том же
        подключении, и заменой диска — "unknown". Нет общих полей —
        тоже "unknown"."""
        s_seq, s_ser = saved
        c_seq, c_ser = cur
        if s_seq and c_seq:
            return "same" if s_seq == c_seq else "foreign"
        if s_ser and c_ser:
            return "same" if s_ser == c_ser else "unknown"
        return "unknown"

    def _iface_saved_qd_for(self, device: str) -> Optional[int]:
        """Исходная глубина для устройства — только при доказанной
        принадлежности записи текущему подключению ("same"). Чужая и
        неопределённая запись не отдаются. При "same" поля записи
        освежаются текущими значениями (serial после подтверждения по
        seq — актуальный)."""
        entry = self._iface_saved_qd.get(device)
        if entry is None:
            return None
        saved_ids, depth = entry[0], entry[1]
        cur_ids = self._iface_conn_ids(device)
        if self._iface_ids_relation(saved_ids, cur_ids) != "same":
            return None
        merged = (cur_ids[0] or saved_ids[0], cur_ids[1] or saved_ids[1])
        if merged != saved_ids:
            self._iface_saved_qd[device] = (merged, depth)
        return depth

    def _reset_interface_state(self) -> None:
        # _iface_saved_qd НЕ очищается: запись в sysfs переживает смену
        # выбранного диска — восстановление должно найти своё значение.
        # Результат проверки привязан к устройству — чужие данные не
        # должны показываться под именем нового диска.
        self._iface_card.clear_result()
        self._iface_last_level = ""
        self._iface_status.set_status("info", _("Операции не выполнялись"))
        self._iface_hint.setVisible(False)
        self._iface_aam.setText(_("AAM: не опрашивался"))
        self._aam_status.set_status("info", "")
        self._btn_seek.setEnabled(
            self._current_path not in self._seek_running)
        self._seek_status.set_status("info", _("Тест не запускался"))
        self._seek_result.setText("")
        self._areas_text.setText(_("Сведения не запрашивались"))
        self._refresh_box.set_device(self._current_path)

    def _refresh_interface_hint(self, snap: Optional[DeviceSnapshot]) -> None:
        """Подсказка про 184/199: E2E и CRC — разный смысл для диска."""
        e2e = crc = 0
        if snap is not None:
            for a in snap.smart_attributes:
                if a.attr_id == 184:
                    e2e = int(a.raw or 0)
                elif a.attr_id == 199:
                    crc = int(a.raw or 0)
        texts = []
        if crc:
            texts.append(
                _("CRC-ошибок: {n} — почти всегда виноват SATA-кабель, "
                  "штекер или порт: проверьте/замените кабель.").format(n=crc))
        if e2e:
            texts.append(
                _("E2E-ошибок: {n} — данные исказились при передаче. "
                  "Частая причина — кабель или порт, но счётчик также "
                  "охватывает буфер самого диска: проверьте кабель, и "
                  "обязательно сделайте резервную копию.").format(n=e2e))
        if texts:
            self._iface_hint.setText(" ".join(texts))
            self._iface_hint.setVisible(True)
        else:
            self._iface_hint.setVisible(False)

    def _refresh_interface(self, snap: Optional[DeviceSnapshot]) -> None:
        """Прочитать sysfs-линк и очередь для текущего диска (без root)."""
        self._refresh_interface_hint(snap)
        info = ata_link.link_info(self._current_path) if self._current_path else {}
        has_link = bool(info.get("ata"))
        if has_link:
            self._iface_info.setText(
                _("Порт: ata{a} ({l}) · Скорость: {s} · Лимит: {lim} · "
                  "Очередь команд: {q}").format(
                    a=info.get("ata") or "—",
                    l=info.get("link") or "—",
                    s=info.get("speed") or "—",
                    lim=info.get("speed_limit") or "—",
                    q=info.get("queue_depth") if info.get("queue_depth") is not None else "—"))
        else:
            self._iface_info.setText(
                _("ATA-линк для этого диска не найден (USB-мост или NVMe) "
                  "— настройки канала недоступны."))
        busy = self._current_path in self._iface_qd_pending
        saved = (self._iface_saved_qd_for(self._current_path)
                 if self._current_path else None)
        self._btn_iface_qd1.setEnabled(has_link and not busy)
        self._btn_iface_qd_restore.setEnabled(
            has_link and not busy and saved is not None)
        # Видимость действий: «Снизить нагрузку» прячется при вердикте
        # ok (лечить нечего), «Вернуть как было» — только когда есть
        # сохранённая исходная глубина этого подключения.
        self._btn_iface_qd1.setVisible(self._iface_last_level != "ok")
        self._btn_iface_qd_restore.setVisible(saved is not None)

    def _on_iface_check(self) -> None:
        """Главная кнопка «Проверить подключение»: оба безопасных чтения
        сразу — состояние канала (sysfs) и журнал ядра."""
        if not self._current_path:
            return
        device = self._current_path
        self._iface_card.set_busy(
            _("Читаю состояние подключения и журнал системы…"))
        self._dev_call(
            lambda: self._iface_collect(device),
            self._on_iface_check_done,
            pending="_iface_journal_pending",
        )

    def _on_iface_scan(self) -> None:
        """Прежнее имя действия — та же объединённая проверка
        (отдельной кнопки «Ошибки канала в журнале ядра» больше нет)."""
        self._on_iface_check()

    def _iface_collect(self, device: str) -> dict:
        """Собрать факты канала для вердикта (выполняется в воркере):
        состояние ATA-линка из sysfs и строки журнала ядра через
        привилегированный helper — journalctl без прав вернул бы
        пустой журнал и ложный «ок»."""
        try:
            info = ata_link.link_info(device)
            scan = privileged_helper.ata_error_scan_via_helper(
                device, helper_path=self._helper_path, logger_in=logger)
        except Exception as exc:  # noqa: BLE001 — UI покажет «нет прав»
            logger.warning("iface collect failed for %s: %s", device, exc)
            return {"error": str(exc) or exc.__class__.__name__}
        if not isinstance(scan, dict) or scan.get("error"):
            err = scan.get("error") if isinstance(scan, dict) else "no_result"
            return {"error": str(err)}
        return {
            "ok": True, "info": info,
            # device_errors — строки ata-порта ЭТОГО диска: чужие диски
            # не должны попадать в вердикт и историю.
            "kernel_lines": scan.get("device_errors") or [],
            "kernel_scan": scan,
        }

    def _on_iface_check_done(self, res) -> None:
        card = self._iface_card
        if (isinstance(res, Exception) or not isinstance(res, dict)
                or res.get("error")):
            err = res.get("error") if isinstance(res, dict) else str(res)
            # Запись в историю НЕ создаётся — проверка не состоялась.
            card.set_result(
                "unknown", _("Не удалось проверить"),
                _("Для проверки нужны права администратора."))
            card.set_details(str(err or ""))
            return
        info = res.get("info") or {}
        kernel_lines = [str(x) for x in (res.get("kernel_lines") or [])]
        snap = (self._store.device(self._current_path)
                if self._store is not None and self._current_path else None)
        crc = e2e = None
        if snap is not None:
            for a in snap.smart_attributes:
                try:
                    if a.attr_id == 199:
                        crc = int(a.raw or 0)
                    elif a.attr_id == 184:
                        e2e = int(a.raw or 0)
                except (TypeError, ValueError):
                    pass
        serial = (snap.serial if snap else "") or ""
        crc_growing = e2e_growing = None
        if serial:
            from core.crc_trend import is_counter_growing, is_crc_growing
            if crc is not None:
                crc_growing = is_crc_growing(serial, crc)
            if e2e is not None:
                e2e_growing = is_counter_growing(serial, "e2e", e2e)
        facts = IfaceFacts(
            crc_errors=crc, crc_growing=crc_growing, e2e_errors=e2e,
            e2e_growing=e2e_growing,
            kernel_lines=kernel_lines,
            link_speed=info.get("speed"),
            link_limit=info.get("speed_limit"),
            reads_ok=True)
        verdict = judge_link(facts)
        card.set_result(verdict.level, verdict.title, verdict.meaning,
                        verdict.actions)
        scan = res.get("kernel_scan") or {}
        parts = []
        if verdict.details:
            parts.append(verdict.details)
        # Секция порта этого диска — до общего среза: свои ошибки не
        # теряются в хвосте журнала.
        if scan.get("ata") and kernel_lines:
            parts.append(
                _("Порт этого диска (ata{a}) — ошибок: {n}:").format(
                    a=scan["ata"], n=len(kernel_lines)))
            parts.extend(kernel_lines)
            parts.append("")
        elif kernel_lines:
            parts.extend(kernel_lines)      # нет метаданных скана — сырые строки
        errors = [str(x) for x in (scan.get("errors") or [])]
        if errors:
            if scan.get("truncated"):
                parts.append(
                    _("Все ошибки канала (показаны последние {shown} из {total}):").format(
                        shown=len(errors), total=scan.get("count", len(errors))))
            else:
                parts.append(
                    _("Все ошибки канала ({total}):").format(
                        total=scan.get("count", len(errors))))
            parts.extend(errors)
        card.set_details("\n".join(parts))
        self._iface_last_level = verdict.level
        self._refresh_interface(snap)  # линк + видимость действий «Ещё»
        # Запись в историю: unknown («не смогли проверить») не пишется.
        result = {"ok": "passed", "info": "info", "attention": "warning",
                  "problem": "failed"}.get(verdict.level)
        if result is not None:
            from core.check_recorder import record_check
            record_check(
                self._current_path, "interface_test", result,
                {"crc_errors": crc or 0, "e2e_errors": e2e or 0,
                 "kernel_events": len(kernel_lines),
                 "reason": verdict.reason})
        # Сводка вверху: «последняя проверка» изменилась после записи.
        self._refresh_now_block(snap)

    def _on_iface_aam_get(self) -> None:
        device = self._current_path
        if not device:
            return
        self._iface_aam.setText(_("AAM: опрос…"))
        self._dev_call(
            lambda: privileged_helper.aam_get_via_helper(
                device, helper_path=self._helper_path, logger_in=logger),
            self._on_iface_aam_get_done,
            pending="_aam_pending")

    def _on_iface_aam_get_done(self, res) -> None:
        if (isinstance(res, Exception) or not isinstance(res, dict)
                or not res.get("ok")):
            self._iface_aam.setText(_("AAM: не удалось опросить"))
            return
        if not res.get("supported"):
            self._iface_aam.setText(_("AAM: не поддерживается диском"))
            return
        lvl = res.get("level")
        if lvl is None:
            self._iface_aam.setText(_("AAM: уровень не сообщён"))
            return
        self._iface_aam.setText(
            _("AAM: {l}").format(l=_aam_level_text(int(lvl))))

    def _on_iface_aam_set(self, level: int) -> None:
        device = self._current_path
        if not device:
            return
        reply = _confirm_q(
            self, _("AAM"),
            _("Установить AAM = {l}? Устаревшая функция: на дисках "
              "после ~2010 команда может не действовать. "
              "Потребуется пароль администратора.").format(
                l=_aam_level_text(level)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._aam_status.set_status("info", _("Устанавливаю AAM…"))
        self._dev_call(
            lambda: privileged_helper.aam_set_via_helper(
                device, level,
                helper_path=self._helper_path, logger_in=logger),
            lambda res, l=level: self._on_iface_aam_set_done(res, l))

    def _on_iface_aam_set_done(self, res, level: int) -> None:
        if (isinstance(res, Exception) or not isinstance(res, dict)
                or not res.get("ok")):
            self._aam_status.set_status(
                "error", _("Не удалось установить AAM"))
            return
        self._aam_status.set_status(
            "ok", _("AAM установлен: {l}").format(l=_aam_level_text(level)))
        self._iface_aam.setText(
            _("AAM: {l}").format(l=_aam_level_text(level)))

    def _on_seek(self) -> None:
        device = self._current_path
        if not device or device in self._seek_running:
            return
        pattern = str(self._seek_pattern.currentData())
        self._btn_seek.setEnabled(False)
        self._seek_status.set_status("info", _("Измеряю задержки seek…"))
        token = object()
        self._seek_running[device] = (token, self._iface_conn_ids(device))
        # НЕ _dev_call: gen-гард отбросит done до снятия _seek_running —
        # тест вечно висел бы «выполняется». Отображение гардим сами
        # по токену+устройству (как refresh).
        self._call_async(
            lambda: privileged_helper.seek_scan_via_helper(
                device, pattern,
                helper_path=self._helper_path, logger_in=logger),
            lambda res, d=device, t=token: self._on_seek_done(res, d, t))

    def _on_seek_done(self, res, device: str = "",
                      token: object = None) -> None:
        # Чужой/протухший ответ (перезапуск или замена устройства)
        # не снимает чужой токен и не рисуется.
        if device:
            entry = self._seek_running.get(device)
            if entry is None or entry[0] is not token:
                return
            self._seek_running.pop(device, None)
            # Итог прогона — в историю, в т.ч. когда пользователь ушёл
            # на другой диск: запись привязана к device, а не к экрану.
            self._record_seek_check(device, entry, res)
            if device != self._current_path:
                return
            # Токен снят — кнопку возвращаем всегда, даже если ответ
            # ниже отбросим по идентичности: пользователю нужен retry.
            self._btn_seek.setEnabled(True)
            # Замена диска на том же пути между запросом и ответом без
            # события удаления: идентичность подключения обязана совпасть,
            # иначе чужие результаты покажутся под именем заместителя.
            # Пустой ident на старте: ошибки показываем (текст ошибки
            # не может навредить под чужим именем), но успешные
            # измерения без доказанной принадлежности — нет: «механика
            # в норме» под именем заместителя недопустима.
            ident_known = any(entry[1])
            ok_res = isinstance(res, dict) and res.get("ok")
            rel = self._iface_ids_relation(
                entry[1], self._iface_conn_ids(device))
            if (ident_known and rel != "same") or (not ident_known and ok_res):
                self._seek_result.setText("")
                self._seek_status.set_status(
                    "warn",
                    _("Ответ отброшен: устройство сменилось или его "
                      "идентичность не подтверждена — повторите тест."))
                return
        self._btn_seek.setEnabled(True)
        if (isinstance(res, Exception) or not isinstance(res, dict)
                or not res.get("ok")):
            err = res.get("error") if isinstance(res, dict) else str(res)
            self._seek_status.set_status(
                "error", _("Тест не выполнен: {e}").format(e=err or "—"))
            self._seek_result.setText("")
            return
        self._seek_status.set_status("ok", _("Тест завершён"))
        spread_hi = float(res.get("p95_ms") or 0)
        base = max(1.0, float(res.get("p50_ms") or 1))
        note = _("Равномерные задержки — механика в норме.")
        if spread_hi > 3 * base:
            note = _("Большой разброс задержек — механика актуатора "
                     "изношена или диск перегружен фоновой работой.")
        self._seek_result.setText(
            _("Обращений: {n} (ошибок: {e}) · мин {mn} мс · среднее {a} мс · "
              "медиана {p50} мс · p95 {p95} мс · макс {mx} мс\n{note}").format(
                n=res.get("count"), e=res.get("errors", 0),
                mn=res.get("min_ms"), a=res.get("avg_ms"),
                p50=res.get("p50_ms"), p95=res.get("p95_ms"),
                mx=res.get("max_ms"), note=note))

    def _record_seek_check(self, device: str, entry, res) -> None:
        """Итог seek-теста — в историю (seek_test).

        Пишем только успешный прогон с доказанной принадлежностью
        подключению — то же правило, что показ результата: ident не
        известен или отношение не "same" → мерить могли заместителя,
        записи нет. Ошибка выполнения (ok не True) — не пишется."""
        if not isinstance(res, dict) or not res.get("ok"):
            return
        if not any(entry[1]):
            return
        rel = self._iface_ids_relation(
            entry[1], self._iface_conn_ids(device))
        if rel != "same":
            return
        errors_n = int(res.get("errors") or 0)
        p95 = float(res.get("p95_ms") or 0)
        base = max(1.0, float(res.get("p50_ms") or 1))
        # Порог «разброса» — как в тексте результата выше (p95 > 3×p50).
        result = "warning" if (errors_n or p95 > 3 * base) else "passed"
        from core.check_recorder import record_check
        record_check(device, "seek_test", result, {
            "count": res.get("count"),
            "errors": errors_n,
            "min_ms": res.get("min_ms"),
            "avg_ms": res.get("avg_ms"),
            "p50_ms": res.get("p50_ms"),
            "p95_ms": res.get("p95_ms"),
            "max_ms": res.get("max_ms"),
            "pattern": str(res.get("pattern") or ""),
        })

    def _on_areas(self) -> None:
        device = self._current_path
        if not device:
            return
        self._areas_text.setText(_("Запрос…"))
        self._dev_call(
            lambda: privileged_helper.drive_areas_info_via_helper(
                device, helper_path=self._helper_path, logger_in=logger),
            self._on_areas_done,
            pending="_areas_pending",
            always=lambda res: self._record_areas_check(device, res))

    def _on_areas_done(self, res) -> None:
        if (isinstance(res, Exception) or not isinstance(res, dict)
                or not res.get("ok")):
            self._areas_text.setText(_("Не удалось получить сведения"))
            return
        lines = []
        hpa = res.get("hpa") or {}
        if hpa.get("enabled"):
            lines.append(
                _("HPA: ВКЛЮЧЁН — видимый объём урезан ({cur} из {nat} "
                  "секторов). Снятие HPA намеренно не реализовано.").format(
                    cur=hpa.get("max_current"), nat=hpa.get("max_native")))
        elif hpa.get("available"):
            lines.append(_("HPA: выключен — объём полный."))
        else:
            lines.append(_("HPA: сведений нет."))
        dco = res.get("dco") or {}
        lines.append(
            _("DCO: заводская конфигурация доступна для просмотра.")
            if dco.get("available")
            else _("DCO: сведений нет."))
        sec = res.get("security") or {}
        if not sec.get("available"):
            lines.append(_("ATA Security: сведений нет."))
        elif not sec.get("supported"):
            lines.append(_("ATA Security: не поддерживается диском."))
        else:
            st = []
            st.append(_("включён") if sec.get("enabled") else _("выключен"))
            if sec.get("locked"):
                st.append(_("ЗАБЛОКИРОВАН"))
            if sec.get("frozen"):
                st.append(_("заморожен"))
            if sec.get("expired"):
                st.append(_("счётчик попыток исчерпан"))
            lines.append(_("ATA Security: {s}.").format(s=", ".join(st)))
            if sec.get("locked"):
                lines.append(
                    _("Диск заблокирован ATA-паролем — разблокировка "
                      "намеренно не реализована (уровень PC-3000)."))
        self._areas_text.setText("\n".join(lines))

    def _record_areas_check(self, device: str, res) -> None:
        """Итог опроса «Области и защита» — в историю.

        Вид записи — read_zones (имя из справочника видов и таблицы
        4.3 плана); фактически проверка — HPA/DCO/ATA Security, расхождение
        имени зафиксировано в журнале плана для R2. Диск — захваченный
        при запуске: запись идёт и после смены устройства на экране."""
        if not device or not isinstance(res, dict) or not res.get("ok"):
            return
        hpa = res.get("hpa") or {}
        dco = res.get("dco") or {}
        sec = res.get("security") or {}
        warning = bool(hpa.get("enabled") or sec.get("locked")
                       or sec.get("expired"))
        from core.check_recorder import record_check
        record_check(device, "read_zones",
                     "warning" if warning else "info", {
                         "hpa_enabled": int(bool(hpa.get("enabled"))),
                         "hpa_max_current": hpa.get("max_current") or 0,
                         "hpa_max_native": hpa.get("max_native") or 0,
                         "dco_available": int(bool(dco.get("available"))),
                         "sec_supported": int(bool(sec.get("supported"))),
                         "sec_enabled": int(bool(sec.get("enabled"))),
                         "sec_locked": int(bool(sec.get("locked"))),
                         "sec_frozen": int(bool(sec.get("frozen"))),
                         "sec_expired": int(bool(sec.get("expired"))),
                     })

    def _on_iface_qd1(self) -> None:
        if not self._current_path:
            return
        reply = _confirm_q(
            self,
            _("Снизить нагрузку на кабель"),
            _("Диск будет принимать по одной команде за раз. Это замедлит "
              "работу, но уменьшает ошибки на плохом кабеле — удобно, "
              "пока кабель не заменён.\n\nНастройка действует до "
              "перезагрузки компьютера. Потребуется пароль "
              "администратора."),
            QMessageBox.StandardButton.Apply
            | QMessageBox.StandardButton.Cancel,
        )
        # Старые вызовы/тесты отвечают Yes — трактуем как «Применить».
        if reply not in (QMessageBox.StandardButton.Apply,
                         QMessageBox.StandardButton.Yes):
            return
        device = self._current_path
        if device in self._iface_qd_pending:
            return  # сериализация изменений очереди на устройство
        ident = self._iface_conn_ids(device)
        if not any(ident):
            # Ни diskseq, ни serial — запись prev_depth невозможно будет
            # привязать к подключению: ограничение станет
            # невосстановимым через UI. Не вызываем helper.
            self._iface_status.set_status(
                "error",
                _("Невозможно идентифицировать подключение диска "
                  "(нет diskseq и серийника) — ограничение отменено."))
            return
        existing = self._iface_saved_qd.get(device)
        if (existing is not None
                and self._iface_ids_relation(existing[0], ident)
                == "unknown"):
            # Идентификаторы сменили набор источников: запись может быть
            # как текущего диска, так и заместителя — перезаписывать её
            # свежим prev_depth нельзя.
            self._iface_status.set_status(
                "error",
                _("Принадлежность сохранённой глубины очереди "
                  "неопределённа — повторное ограничение отменено."))
            return
        token = object()
        self._iface_qd_pending[device] = token
        self._refresh_interface(self._store.device(device) if self._store else None)
        # НЕ _dev_call: helper продолжает писать в sysfs даже после смены
        # диска — ответ обязан сохранить prev_depth независимо от
        # поколения экрана, иначе восстановить будет нечего.
        self._call_async(
            lambda: privileged_helper.queue_depth_set_via_helper(
                device, 1,
                expected_diskseq=ident[0] or None,
                expected_serial=ident[1] or None,
                helper_path=self._helper_path, logger_in=logger),
            lambda res, t=token, d=device, i=ident:
                self._on_iface_qd_done(res, d, t, i, restore=False),
        )

    def _on_iface_qd_restore(self) -> None:
        if not self._current_path:
            return
        device = self._current_path
        target = self._iface_saved_qd_for(device)
        if target is None or device in self._iface_qd_pending:
            return  # восстановление без известного исходника запрещено
        token = object()
        self._iface_qd_pending[device] = token
        ident = self._iface_conn_ids(device)
        self._refresh_interface(self._store.device(device) if self._store else None)
        self._call_async(
            lambda: privileged_helper.queue_depth_set_via_helper(
                device, target,
                expected_diskseq=ident[0] or None,
                expected_serial=ident[1] or None,
                helper_path=self._helper_path, logger_in=logger),
            lambda res, t=token, d=device, i=ident:
                self._on_iface_qd_done(res, d, t, i, restore=True),
        )

    def _on_iface_qd_done(self, res, device: str, token, ident: str,
                          restore: bool) -> None:
        """Ответ на изменение очереди.

        Токен — владение слотом: ответ операции, инвалидированной
        отключением/пересканированием, не мутирует состояние и не снимает
        pending нового запроса на том же пути.
        ident — (diskseq, serial) на момент запроса: поля независимы,
        пропадание одного источника не ломает принадлежность; запись,
        доказуемо принадлежащая другому диску, заменяется нашей."""
        if self._iface_qd_pending.get(device) is not token:
            return
        del self._iface_qd_pending[device]
        ok = (not isinstance(res, Exception)
              and isinstance(res, dict) and res.get("ok"))
        # Действие над каналом — тоже запись в историю: result — удалось
        # ли (план: «действия пишутся так же»). Ответ без ключа "ok"
        # (helper не запускался: нет pkexec/helper'а, timeout) — не
        # результат действия, не пишется.
        if isinstance(res, dict) and "ok" in res:
            from core.check_recorder import record_check
            record_check(
                device, "interface_test",
                "passed" if ok else "failed",
                {"action": "qd_restore" if restore else "qd_limit",
                 "depth": res.get("depth"),
                 "prev_depth": res.get("prev_depth"),
                 "error": str(res.get("error") or "")})
        if ok:
            if restore:
                self._iface_saved_qd.pop(device, None)
            elif res.get("prev_depth") is not None:
                existing = self._iface_saved_qd.get(device)
                relation = ("none" if existing is None else
                            self._iface_ids_relation(existing[0], ident))
                if relation in ("none", "foreign"):
                    # Нет записи либо запись доказуемо другого диска —
                    # сохраняем свою привязку. "same" — повторное
                    # ограничение того же подключения: исходник не
                    # трогаем. "unknown" — запись, возможно, наша:
                    # сохраняем её, а не свежий prev_depth (повторное
                    # ограничение при неопределённости блокируется
                    # в _on_iface_qd1 до вызова helper).
                    self._iface_saved_qd[device] = (ident, res["prev_depth"])
        if device != self._current_path:
            return
        if not ok:
            self._iface_status.set_status(
                "error",
                _("Не удалось вернуть глубину очереди") if restore
                else _("Не удалось изменить глубину очереди"))
        else:
            self._iface_status.set_status(
                "ok", _("Глубина очереди команд: {n}").format(n=res.get("depth")))
        snap = (self._store.device(self._current_path)
                if self._store is not None else None)
        self._refresh_interface(snap)

    # ------------------------------------------------------------------
    # Самопроверка
    # ------------------------------------------------------------------

    def _run_selftest(self, test_type: str) -> None:
        if not self._current_path:
            return
        reply = _confirm_q(
            self,
            _("Самопроверка диска"),
            _("Запустить самопроверку диска? Данные не изменяются. "
              "Потребуется пароль администратора."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._start_selftest(test_type)

    def _reset_selftest_display(self) -> None:
        """Очистить результат самопроверки прошлого диска."""
        self._selftest_timer.stop()
        self._st_anim_timer.stop()
        self._st_running_base = ""
        self._btn_st_abort.setEnabled(False)
        self._btn_st_short.setEnabled(True)
        self._btn_st_long.setEnabled(True)
        self._st_status.set_status("info", _("Самопроверка не запускалась"))

    def _set_selftest_running_ui(self, base_text: str) -> None:
        self._st_running_base = base_text
        self._st_status.set_status("info", base_text)
        self._st_anim_timer.start()
        self._btn_st_abort.setEnabled(True)
        self._btn_st_short.setEnabled(False)
        self._btn_st_long.setEnabled(False)

    def _set_selftest_idle_ui(self) -> None:
        self._st_anim_timer.stop()
        self._st_running_base = ""
        self._btn_st_abort.setEnabled(False)
        self._btn_st_short.setEnabled(True)
        self._btn_st_long.setEnabled(True)

    def _tick_selftest_anim(self) -> None:
        if not self._st_running_base:
            self._st_anim_timer.stop()
            return
        self._st_anim_phase = (self._st_anim_phase + 1) % 4
        self._st_status.set_status(
            "info", self._st_running_base + " " + "·" * self._st_anim_phase)

    def _abort_selftest(self) -> None:
        if not self._current_path:
            return
        reply = _confirm_q(
            self,
            _("Самопроверка диска"),
            _("Прервать выполняющуюся самопроверку? "
              "Потребуется пароль администратора."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._btn_st_abort.setEnabled(False)
        device = self._current_path
        self._dev_call(
            lambda: privileged_helper.selftest_abort_via_helper(
                device, helper_path=self._helper_path, logger_in=logger),
            self._on_selftest_aborted,
        )

    def _on_selftest_aborted(self, res) -> None:
        if isinstance(res, Exception) or not isinstance(res, dict) or res.get("error"):
            self._btn_st_abort.setEnabled(True)
            self._st_status.set_status("error", _("Не удалось прервать проверку"))
            return
        if not self._selftest_timer.isActive():
            self._selftest_timer.start()
        self._set_selftest_running_ui(_("Прерываю самопроверку"))

    def _start_selftest(self, test_type: str) -> None:
        self._st_status.set_status("info", _("Запуск самопроверки…"))
        device = self._current_path
        self._dev_call(
            lambda: privileged_helper.selftest_via_helper(
                device, test_type,
                helper_path=self._helper_path, logger_in=logger),
            self._on_selftest_started,
        )

    def _on_selftest_started(self, res) -> None:
        if isinstance(res, Exception) or not isinstance(res, dict) or res.get("error"):
            self._st_status.set_status("error", _("Не удалось запустить проверку"))
        elif res.get("ok"):
            self._st_op_gen += 1  # старые ответы статуса протухли
            self._set_selftest_running_ui(_("Самопроверка выполняется"))
            self._selftest_timer.start()
        else:
            self._st_status.set_status("warn", _("Проверка не запустилась"))

    def _poll_selftest(self) -> None:
        if not self._current_path:
            self._selftest_timer.stop()
            return
        device = self._current_path
        self._dev_call(
            lambda: privileged_helper.selftest_status_via_helper(
                device, helper_path=self._helper_path, logger_in=logger),
            self._on_selftest_status,
            op_gen="_st_op_gen",
            pending="_st_status_pending",
        )

    def _on_selftest_status(self, res) -> None:
        if isinstance(res, Exception) or not isinstance(res, dict) or res.get("error"):
            return
        if res.get("running"):
            pct = res.get("percent_remaining")
            if isinstance(pct, (int, float)):
                text = _("Выполняется — осталось около {p}%").format(p=int(pct))
            else:
                text = _("Выполняется")
            self._set_selftest_running_ui(text)
            if not self._selftest_timer.isActive():
                self._selftest_timer.start()
            return
        self._selftest_timer.stop()
        self._set_selftest_idle_ui()
        last = str(res.get("last_result") or "").lower()
        passed = res.get("passed")  # структурированный флаг из smartctl -j
        if not last and passed is None:
            self._st_status.set_status("info", _("Самопроверка не запускалась"))
        elif "abort" in last or "interrupt" in last:
            self._st_status.set_status("warn", _("Самопроверка прервана"))
        elif passed is False:
            self._st_status.set_status(
                "error", _("Самопроверка завершилась с ошибкой — проверьте диск"))
        elif passed is True or "without error" in last:
            self._st_status.set_status(
                "ok", _("Самопроверка завершена — ошибок не найдено"))
        elif any(k in last for k in ("error", "fail", "fatal", "uncorrect")):
            self._st_status.set_status(
                "error", _("Самопроверка завершилась с ошибкой — проверьте диск"))
        else:
            # Неизвестный результат — не считаем успешным.
            self._st_status.set_status("info", _("Статус самопроверки неизвестен"))

    def _st_status_text(self) -> str:
        return self._st_status.text()

    # ------------------------------------------------------------------
    # Проверка поверхности
    # ------------------------------------------------------------------

    def _dev_call(self, fn, handler, *, op_gen: Optional[str] = None,
                  pending: Optional[str] = None,
                  always: Optional[Callable] = None) -> None:
        """Асинхронный вызов helper'а с отбрасыванием устаревших ответов.

        op_gen — имя атрибута-счётчика операций: ответ отбрасывается,
        если с момента запроса стартовала/остановилась новая операция.
        pending — имя атрибута single-flight: повторный запрос того же
        статуса не ставится, пока предыдущий не ответил. Атрибут хранит
        id владельца: протухший ответ чужого запроса флаг не снимает.
        always — колбэк, вызываемый ДО ген-гарда (запись в историю:
        проверка состоялась на исходном диске, даже если экран уже
        показывает другой).
        """
        if pending is not None:
            if getattr(self, pending, False):
                return
            seq_attr = f"{pending}_seq"
            seq = getattr(self, seq_attr, 0) + 1
            setattr(self, seq_attr, seq)
            setattr(self, pending, seq)
        else:
            seq = None
        gen = self._dev_gen
        op = getattr(self, op_gen) if op_gen else None

        def _cb(res):
            # Флаг снимает только владелец запроса: ответ прошлого диска
            # не должен освободить слот актуального опроса.
            if pending is not None and getattr(self, pending) == seq:
                setattr(self, pending, False)
            if always is not None:
                always(res)
            if gen != self._dev_gen:
                return  # устройство сменили — ответ уже не актуален
            if op_gen and op != getattr(self, op_gen):
                return  # операция сменилась — ответ от старого запроса
            handler(res)

        self._call_async(fn, _cb)

    def _on_bad_link(self, _url: str) -> None:
        self.repair_surface_requested.emit(self._current_path or "")

    # ------------------------------------------------------------------
    # Износ памяти / журнал ошибок (SSD/NVMe)
    # ------------------------------------------------------------------

    def _refresh_wear(self, snap: Optional[DeviceSnapshot]) -> None:
        pct = _wear_percent(snap)
        if pct is None:
            self._wear_status.set_status("info", _("Данных об износе нет"))
            self._wear_bar.setVisible(False)
            return
        self._wear_bar.setVisible(True)
        self._wear_bar.setValue(max(0, min(100, round(pct))))
        if pct < 50:
            level = "ok"
        elif pct < 90:
            level = "warn"
        else:
            level = "error"
        self._wear_status.set_status(
            level,
            _("Износ накопителя: примерно {p}% — осталось ~{r}% "
              "ресурса").format(p=round(pct), r=round(100 - pct)))

    def _wear_status_text(self) -> str:
        return self._wear_status.text()

    def _refresh_fault_list(self) -> None:
        events = []
        if self._store is not None and self._current_path:
            events = self._store.recent_faults(
                device_path=self._current_path, limit=5)
        if not events:
            self._fault_list.setText(_("Ошибок в журнале нет"))
            return
        lines = [f"{e.timestamp} — {e.message}" for e in events]
        self._fault_list.setText("\n".join(lines))

    def _on_errlog(self) -> None:
        if not self._current_path:
            return
        device = self._current_path
        is_nvme = bool(self._caps and self._caps.kind == "nvme")
        fn = (privileged_helper.nvme_error_log_via_helper
              if is_nvme else privileged_helper.sg_logs_via_helper)
        self._errlog_details.setVisible(True)
        self._errlog_details.setPlainText(_("Запрос журнала…"))
        self._dev_call(
            lambda: fn(device, helper_path=self._helper_path, logger_in=logger),
            self._on_errlog_done,
            pending="_errlog_pending",
            always=lambda res: self._record_errlog_check(device, res),
        )

    def _on_errlog_done(self, res) -> None:
        if isinstance(res, Exception) or not isinstance(res, dict) or res.get("error"):
            err = res.get("error") if isinstance(res, dict) else str(res)
            self._errlog_details.setPlainText(
                _("Не удалось прочитать журнал: {e}").format(e=err))
            return
        out = (res.get("stdout") or "").strip()
        self._errlog_details.setPlainText(out or _("Журнал пуст — ошибок нет."))

    def _record_errlog_check(self, device: str, res) -> None:
        """Итог чтения журнала ошибок диска — в историю (error_log).

        ok не True — команда чтения не отработала, не пишем. NVMe с
        разобранным JSON: записи журнала — это ошибки диска → warning,
        пустой журнал → passed. Сырой sg_logs-текст не судим → info;
        пустой вывод → passed. Диск — захваченный при запуске: запись
        идёт и после смены устройства на экране."""
        if not device or not isinstance(res, dict) or not res.get("ok"):
            return
        data = res.get("data")
        entries = None
        if isinstance(data, list):
            entries = len(data)
        elif isinstance(data, dict):
            errs = data.get("errors")
            if isinstance(errs, list):
                entries = len(errs)
        out = (res.get("stdout") or "").strip()
        if entries is not None:
            result = "warning" if entries else "passed"
        else:
            result = "passed" if not out else "info"
        metrics = {"lines": len(out.splitlines()) if out else 0}
        if entries is not None:
            metrics["entries"] = entries
        from core.check_recorder import record_check
        record_check(device, "error_log", result, metrics)

    # ------------------------------------------------------------------
    # Проверка флешки на поддельный объём (f3write/f3read, без root)
    # ------------------------------------------------------------------

    def _reset_fake_state(self) -> None:
        """Сбросить отображение проверки флешки при смене диска."""
        # Блокировка живёт в _active_flash_checks и не сбрасывается сменой
        # диска: воркер продолжает писать на прежнюю ФС.
        self._fake_running = bool(
            self._current_path
            and self._current_path in self._active_flash_checks)
        self._fake_progress.setValue(0)
        self._fake_progress_text.setText("")
        if self._fake_running:
            self._fake_status.set_status("info", _("Проверка выполняется…"))
        else:
            self._fake_status.set_status("info", _("Проверка не запускалась"))
        self._update_fake_controls()

    def _update_fake_controls(self) -> None:
        self._btn_fake_check.setEnabled(
            bool(self._current_path)
            and self._current_path not in self._active_flash_checks)

    def _on_fake_check(self) -> None:
        device = self._current_path
        if not device or device in self._active_flash_checks:
            return
        reply = _confirm_q(
            self,
            _("Проверка флешки"),
            _("Заполнить свободное место флешки тестовыми файлами и "
              "прочитать их обратно? Это может занять десятки минут.\n\n"
              "Внимание: если флешка поддельная, проверка может испортить "
              "записанные на ней файлы. Сначала скопируйте важные файлы "
              "в другое место.")
            + "\n\n"
            + _("Система может предупредить, что на флешке кончается место. "
                "Это нормально: после проверки тестовые файлы удаляются."),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        # Токен «генерации подключения»: инвалидируется событием
        # device_removed, а не сменой метаданных снапшота.
        token = object()
        self._active_flash_checks[device] = token
        cancel = threading.Event()
        self._flash_cancel_events[device] = cancel
        self._fake_running = True
        self._fake_progress.setValue(0)
        self._fake_progress_text.setText("")
        self._fake_status.set_status("info", _("Проверка выполняется…"))
        self._update_fake_controls()
        gen = self._dev_gen
        # _call_async без фильтра поколений: done-колбэк обязан снять
        # блокировку устройства даже если пользователь ушёл на другой диск.
        def _run():
            # Метки карты — подпроцессы udev, поэтому тут, в воркере.
            # cap=None означает подмену носителя посреди съёма меток:
            # f3 пишет файлы на носитель — на чужую карту писать нельзя.
            cap = media_capture(device)
            if cap is None:
                return {"res": {"error": "media_changed"}, "cap": None}
            res = flash_check.run_check_for_device(
                device,
                progress=lambda p: self.flash_progress.emit((gen, p)),
                cancel_event=cancel,
                media_state=cap[1])
            return {"res": res, "cap": cap}

        self._call_async(
            _run,
            lambda res, d=device, t=token: self._on_fake_done(d, t, res),
            cancel_event=cancel,
        )

    def _on_fake_progress(self, pair) -> None:
        """Прогресс из воркера: (поколение устройства, dict фазы)."""
        try:
            gen, p = pair
        except (TypeError, ValueError):
            return
        if gen != self._dev_gen or not isinstance(p, dict):
            return
        phase = p.get("phase")
        done, total = int(p.get("done") or 0), int(p.get("total") or 0)
        pct = p.get("percent")
        if pct is not None:
            self._fake_progress.setValue(min(100, int(pct)))
        elif total > 0:
            self._fake_progress.setValue(min(100, int(done * 100 / total)))
        if phase == "write":
            text = _("Запись тестовых файлов — файл {n}").format(n=done)
        elif phase == "read":
            if total:
                text = _("Чтение тестовых файлов — {n} из {t}").format(
                    n=done, t=total)
            else:
                text = _("Чтение тестовых файлов — файл {n}").format(n=done)
        elif phase == "cleanup":
            text = _("Удаление тестовых файлов…")
        else:
            text = ""
        if text:
            if pct is not None:
                text += f" · {pct:.0f} %"
            self._fake_progress_text.setText(text)

    def _on_device_removed(self, path: str) -> None:
        """Устройство физически ушло: токен его проверки недействителен —
        заместитель на том же пути не унаследует ни блокировку, ни результат."""
        if self._active_flash_checks.pop(path, None) is not None:
            logger.info("flash check token invalidated by removal: %s", path)
        cancel = self._flash_cancel_events.pop(path, None)
        if cancel is not None:
            # Флешка вынута — f3 глушим, чтобы он не писал в пустоту и не
            # жил десятки минут до закрытия программы.
            cancel.set()
        # Исходная queue_depth и pending принадлежат ушедшему устройству:
        # заместитель на том же /dev не наследует ни записи, ни операции —
        # а поздний ответ инвалидированного запроса проигнорируется
        # по токену (pending[path] уже перезаписан/отсутствует).
        self._iface_saved_qd.pop(path, None)
        self._iface_qd_pending.pop(path, None)
        self._seek_running.pop(path, None)
        if path == self._current_path:
            self._reset_fake_state()
            self._btn_seek.setEnabled(True)

    def _on_devices_cleared(self) -> None:
        """Все устройства сняты (пересканирование) — все токены протухли."""
        self._active_flash_checks.clear()
        self._iface_saved_qd.clear()
        self._iface_qd_pending.clear()
        self._seek_running.clear()
        # Запросы протухли — их done отвалится по токену; показанное
        # «выполняется» и кнопку сбрасываем сами, как в reset_fake.
        self._btn_seek.setEnabled(True)
        self._seek_status.set_status("info", _("Тест не запускался"))
        self._seek_result.setText("")
        for cancel in self._flash_cancel_events.values():
            cancel.set()
        self._flash_cancel_events.clear()
        # Пришедший позже done будет отброшен по токену — но до него
        # «выполняется» висеть не должно: сбрасываем показанное состояние.
        self._reset_fake_state()

    def _on_fake_done(self, device: str, token: object, res) -> None:
        # Снимаем блокировку только своего токена: после удаления по тому
        # же пути могла стартовать проверка другого накопителя — её замок
        # чужой, а наш протух и запись уже удалена событием device_removed.
        if self._active_flash_checks.get(device) is not token:
            logger.info("flash check result dropped: stale token for %s",
                        device)
            return
        self._active_flash_checks.pop(device, None)
        self._flash_cancel_events.pop(device, None)
        cap, res = ((res or {}).get("cap"), (res or {}).get("res")) \
            if isinstance(res, dict) and "res" in res else (None, res)
        # Прогон состоялся — пишем в историю и для не показанного диска:
        # валидный токен доказывает, что результат от этого подключения.
        self._record_flash_check(device, res, cap=cap)
        if device != self._current_path:
            # Результат чужого (не показанного) диска — экран не трогаем,
            # его состояние уже сброшено в _reset_fake_state.
            return
        # Поколение при смене диска и возврате меняется (gen протух), но
        # результат относится к показанному устройству — reconciliate:
        # кнопка и статус обязаны вернуться из «выполняется».
        self._fake_running = False
        self._update_fake_controls()
        if isinstance(res, Exception) or not isinstance(res, dict):
            logger.warning("flash check failed: %r", res)
            self._fake_status.set_status(
                "error", _("Не удалось выполнить проверку"))
            return
        err = res.get("error")
        if err == "not_mounted":
            self._fake_status.set_status(
                "warn",
                _("Флешка не видна в папках. Откройте её в файловом "
                  "менеджере и повторите проверку."))
        elif err == "f3_missing":
            self._fake_status.set_status(
                "warn",
                _("Для проверки нужна программа f3 — установите пакет f3 "
                  "и повторите."))
        elif err == "no_space":
            self._fake_status.set_status(
                "warn",
                _("На флешке нет свободного места для проверки — "
                  "освободите место и повторите."))
        elif err == "media_changed":
            self._fake_status.set_status(
                "warn", _("Носитель на этом месте сменился — "
                          "запустите проверку заново."))
        elif err == "cancelled":
            self._fake_status.set_status(
                "info", _("Проверка остановлена — тестовые файлы удалены."))
        elif err:
            self._fake_status.set_status(
                "error", _("Проверка прервана ошибкой"))
        elif res.get("fake") is True:
            lost = res.get("lost_h") or ""
            detail = _(" Потеряно: {x}.").format(x=lost) if lost else ""
            self._fake_status.set_status(
                "error",
                _("Носитель теряет данные.{d} Не храните на нём важное: "
                  "это износ, подделка или неисправный ридер. Повторите "
                  "проверку в другом ридере или порту.").format(d=detail))
        elif res.get("fake") is False:
            ok_h = res.get("ok_h") or ""
            speed = res.get("read_speed") or ""
            text = _("Объём честный — все данные прочитаны без потерь.")
            if ok_h:
                text += " " + _("Проверено: {x}.").format(x=ok_h)
            if speed:
                text += " " + _("Скорость чтения: {x}.").format(x=speed)
            self._fake_status.set_status("ok", text)
            self._fake_progress.setValue(100)
        else:
            self._fake_status.set_status(
                "warn", _("Не удалось разобрать результат проверки"))

    def _record_flash_check(self, device: str, res, cap=None) -> None:
        """Итог f3-проверки флешки — в историю (flash_f3).

        Проверка не состоялась (f3 не найден, не смонтирована, нет места,
        точка монтирования исчезла/сменилась, ошибка запуска) — не
        пишется. «cancelled» — прогон был, пользователь остановил →
        aborted (как stop_requested у badblocks). fake=None (вывод f3
        не разобран) — итога нет, не пишется."""
        if isinstance(res, Exception) or not isinstance(res, dict):
            return
        err = res.get("error")
        if err == "cancelled":
            outcome = "aborted"
        elif err:
            return
        elif res.get("fake") is True:
            outcome = "failed"
        elif res.get("fake") is False:
            outcome = "passed"
        else:
            return
        from core.check_recorder import record_check
        record_check(device, "flash_f3", outcome, {
            "ok_sectors": res.get("ok_sectors"),
            "lost_sectors": res.get("lost_sectors"),
            "ok_h": res.get("ok_h") or "",
            "lost_h": res.get("lost_h") or "",
            "read_speed": res.get("read_speed") or "",
            "write_speed": res.get("write_speed") or "",
        }, media_mark=(cap[2] if cap else None),
           media_state=(cap[1] if cap else None))

    def _fake_status_text(self) -> str:
        return self._fake_status.text()

    def showEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().showEvent(event)
        if not self._current_path:
            return
        # Возобновить опрос после hide(): подхватить идущие проверки.
        if self._caps is not None and self._caps.kind == "hdd":
            self._check_scan_status_once()
        if not self._selftest_group.isHidden():
            self._poll_selftest()

    def hideEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().hideEvent(event)
        # Незавершённые запросы теперь устарели: их запоздалые ответы
        # не должны перезапускать опрос на скрытом экране.
        self._dev_gen += 1
        self._scan_dev_gen += 1  # генерация панели скана — то же правило
        self._scan_status_pending = False
        self._st_status_pending = False
        self._selftest_timer.stop()
        self._scan_timer.stop()

    # ------------------------------------------------------------------
    # Жизненный цикл воркеров при закрытии вида/приложения
    # ------------------------------------------------------------------

    def _my_call_workers(self) -> list:
        """CallWorker'ы ЭТОГО вида по модульному реестру — единственный
        источник истины о живых потоках (контракт _my_precheck_workers в
        recovery_hub_view). Покрывает воркер на стыке done→finished: его
        run() ещё не вернулся, а _workers его может уже не содержать.
        `_diag_view` — plain Python attr, читается mid-teardown."""
        return [
            w for w in list(_LIVE_CALL_WORKERS)
            if getattr(w, "_diag_view", None) is self
        ]

    def _stop_call_workers(self) -> None:
        """Отменить f3-проверки и отцепить живые потоки от умирающего вида.

        Без wait(): run() не опрашивает флаг прерывания, а pkexec/f3
        прервать мгновенно нельзя — ожидание только морозило бы GUI.
        Взводим cancel-события (f3 получает terminate, run_check уберёт
        *.h2w в finally), running-поток отцепляем от родителя: он остаётся
        в _LIVE_CALL_WORKERS до 'finished', done отключён (получатель мёртв),
        finished→deleteLater освободит объект.
        """
        for cancel in self._flash_cancel_events.values():
            cancel.set()
        self._flash_cancel_events.clear()
        self._active_flash_checks.clear()
        for w in self._my_call_workers():
            try:
                running = w.isRunning()
            except (RuntimeError, AttributeError):
                running = False  # C++ уже мёртв или тестовый двойник
            if running:
                try:
                    w.done.disconnect()
                except (TypeError, RuntimeError, AttributeError):
                    pass
                w.setParent(None)
            # Метка владения снимается — воркер доживает в реестре сиротой
            # до 'finished'; повторный вызов его уже не трогает.
            try:
                w._diag_view = None
            except (RuntimeError, AttributeError):
                pass
        self._workers.clear()

    def _on_destroyed(self) -> None:
        """'destroyed'-обработчик: C++ часть частично разобрана — только
        Python-атрибуты и уже огороженные Qt-вызовы, никаких UI-операций."""
        try:
            self._stop_call_workers()
        except RuntimeError:
            pass  # Qt-вызов проиграл гонку разбору — спасать нечего

    def closeEvent(self, event) -> None:  # noqa: N802 — Qt API
        self._stop_call_workers()
        super().closeEvent(event)
