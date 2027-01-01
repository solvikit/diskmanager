"""ui/views/recovery_hub_view.py — «Восстановление данных» hub (W3.4).

Хаб по макету s08_recovery.png:
  - строка выбора диска + индикатор здоровья («диск может отказать»);
  - 4 плитки действий — плитки НЕ создают другие view, а испускают
    навигационный сигнал ``action_requested(device_path, action_key)``;
    подключение к SafeCopyView / FSRepairView делает главное окно:
      safe_copy → SafeCopyView
      photorec  → FSRepairView (PhotoRec)
      testdisk  → FSRepairView (TestDisk)
      fsck      → FSRepairView (fsck)
  - блок «Незаконченные копии»: живость через ``recovery_process_check_via_helper``,
    кнопка «Продолжить» → гейт ручного режима → локальные проверки →
    подтверждение пользователя → ``recovery_precheck_via_helper`` → запуск
    через ``RecoveryManager``/``RecoveryWorker`` с сохранённым mapfile
    (ddrescue продолжает по mapfile); по завершении запись в
    ``recovery_sessions.jsonl`` обновляется.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PyQt6.QtCore import QSize, Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.device_state_store import DeviceStateStore, DeviceSnapshot
from core.fs_repair_manager import FS_TOOL_MAP
from core.i18n import _
from core.media_identity import connection_id, media_mark, media_state
from core.mount_guard import get_mount_points
from core.privileged_helper import (
    recovery_precheck_via_helper,
    recovery_process_check_via_helper,
)
from core.recovery_manager import (
    RecoveryManager,
    RecoveryRequest,
    RecoverySummary,
    RecoveryTool,
    fs_uuid_of_file,
    image_identity,
    image_identity_marker,
    session_image_identity,
    mapfile_max_rescued_end,
    translate_blocker,
)
from ui.theme_helpers import themed
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import warning as _warn_q

logger = logging.getLogger(__name__)

# action_key → (title, description). Порядок = порядок плиток 2x2.
TILES = (
    ("safe_copy", _("Скопировать весь диск"),
     _("Посекторная копия на исправный диск, начиная с целых участков")),
    ("photorec", _("Найти удалённые файлы"),
     _("Фото, документы, видео — по содержимому, даже без файловой системы")),
    ("testdisk", _("Восстановить разделы"),
     _("Если диск стал «пустым» или просит форматирования")),
    ("fsck", _("Проверить файловую систему"),
     _("Исправляет ошибки записи. Пишет на диск — только после копии")),
)

# Для флешек и карт «скопировать весь диск» — это образ в файл.
_CARD_IMAGE_TILE = (
    _("Снять образ карты или флешки"),
    _("Полная копия в один файл на другом диске, начиная с целых участков"),
)


def _partition_count(device: str) -> int:
    name = Path(device).name
    return len(list(Path("/sys/block", name).glob(f"{name}*")))


_BAD_HEALTH = {"Bad", "Failed"}

_DEFAULT_SESSIONS_LOG = (
    Path.home() / ".local" / "share" / "diskmanager" / "recovery_sessions.jsonl"
)

# Module registry of EVERY started precheck worker — attached to a live
# view or already detached from a dying one.  Single source of truth for
# precheck liveness: a running QThread MUST keep a strong reference until
# its 'finished', otherwise GC collects the wrapper mid-run and sip
# deletes the C++ QThread on a live thread → crash.  Each worker drops
# itself via the 'finished' connection made in _start_precheck(); the
# owning view is reachable via worker._hub_view (a plain Python attr —
# safe to read while a QObject is being torn down).
_LIVE_PRECHECK_WORKERS: set = set()

_ABOUT_TO_QUIT_HOOKED = False
_DRAIN_BUDGET_MS = 2000    # total cap for ALL live workers
_DRAIN_PER_THREAD_MS = 500  # per-thread cap inside the total budget
_REFRESH_STALE_S = 30.0    # re-query status if shown data older than this


class _TileButton(QPushButton):
    """Плитка действия: rich-текст внутри кликабельной кнопки.

    QPushButton рендерит setText дословно — разметка видна пользователю,
    поэтому заголовок и описание живут в QLabel-ах поверх кнопки."""

    def __init__(self, title: str, desc: str,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(2)
        # Глобальный QWidget{background} темы красил бы лейблы в плашки —
        # фон прозрачный.
        self._title_lbl = QLabel(f"<b>{title}</b>")
        self._title_lbl.setStyleSheet(themed(
            "background: transparent; color: #1b2631;"))
        self._title_lbl.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self._title_lbl)
        self._desc_lbl = QLabel(desc)
        self._desc_lbl.setWordWrap(True)
        self._desc_lbl.setStyleSheet(themed(
            "background: transparent; color: #566573;"))
        self._desc_lbl.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay.addWidget(self._desc_lbl)

    def sizeHint(self) -> QSize:
        # Кнопка меряет только свой (пустой) текст — берём высоту у подписей.
        hint = super().sizeHint()
        hint.setHeight(max(64, self.layout().heightForWidth(self.width())))
        return hint

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()

    def set_title(self, markup: str) -> None:
        self._title_lbl.setText(markup)

    def set_desc(self, text: str) -> None:
        self._desc_lbl.setText(text)

    def text(self) -> str:
        return self._title_lbl.text()


def _hook_precheck_about_to_quit() -> None:
    """Connect the drain below to QApplication.aboutToQuit — once.

    A worker may sit inside pkexec for tens of seconds — either detached
    (view closed mid-precheck) or still attached (view alive, polkit
    dialog open) when the user quits the app.  In both cases teardown
    would delete the C++ QThread on a live thread → 'QThread: Destroyed
    while still running' crash.  Boundedly waiting on aboutToQuit is the
    chosen fix (the alternative — a daemon threading.Thread — rejected
    as more moving parts).
    """
    global _ABOUT_TO_QUIT_HOOKED
    if _ABOUT_TO_QUIT_HOOKED:
        return
    app = QApplication.instance()
    if app is None:
        return
    app.aboutToQuit.connect(_drain_live_precheck_workers)
    _ABOUT_TO_QUIT_HOOKED = True


def _drain_live_precheck_workers() -> None:
    """Bounded grace wait for every live precheck worker at app shutdown —
    attached and detached alike.

    Each still-running worker gets at most _DRAIN_PER_THREAD_MS inside the
    _DRAIN_BUDGET_MS total budget.  A worker STILL running after its slice
    (slow pkexec/polkit dialog) is terminate()d + waited on: brutal, but
    at app exit a live QThread MUST NOT outlive its parent/registry —
    deleting it mid-run is the 'QThread: Destroyed while still running'
    abort — and an interrupted status poll is harmless while quitting.
    """
    deadline = time.monotonic() + _DRAIN_BUDGET_MS / 1000
    for w in list(_LIVE_PRECHECK_WORKERS):
        try:
            if not w.isRunning():
                continue
            remaining_ms = int((deadline - time.monotonic()) * 1000)
            if remaining_ms > 0:
                w.wait(min(_DRAIN_PER_THREAD_MS, remaining_ms))
            if w.isRunning():
                # Grace expired — kill the thread so teardown can proceed.
                w.terminate()
                w.wait(_DRAIN_PER_THREAD_MS)
        except RuntimeError:
            pass  # wrapper already dead — nothing to wait on


class _StatusPollWorker(QThread):
    """recovery-status вне GUI-потока — pkexec/auth не морозит интерфейс.

    ``result_ready`` несёт ``(gen, payload)``: gen отсекает устаревшие
    ответы — опрос, запрошенный до смены состояния view, не должен
    перезаписать более свежий.
    """

    result_ready = pyqtSignal(int, dict)

    def __init__(self, fn, gen: int, parent=None) -> None:
        super().__init__(parent)
        self._fn = fn
        self._gen = gen

    def run(self) -> None:
        try:
            result = self._fn()
        except Exception as exc:  # noqa: BLE001
            result = {"error": str(exc)}
        self.result_ready.emit(self._gen, result)


class _ResumePrecheckWorker(QThread):
    """Run recovery-precheck off the GUI thread (pkexec may wait for auth).

    The payload signal is ``result_ready`` — NOT ``finished``: QThread's own
    ``finished`` fires only after run() returns, which is what makes
    ``finished -> deleteLater`` safe to connect.
    """

    result_ready = pyqtSignal(dict)

    def __init__(self, fn, source: str, destination: str,
                 tool: str = "ddrescue", parent=None) -> None:
        super().__init__(parent)
        self._fn = fn
        self._source = source
        self._destination = destination
        self._tool = tool

    def run(self) -> None:
        try:
            result = self._fn(self._source, self._destination, self._tool)
        except Exception as exc:  # noqa: BLE001
            result = {"error": str(exc)}
        self.result_ready.emit(result)


class RecoveryHubView(QWidget):
    """Hub «Восстановление данных» — выбор действия для диска.

    Сигналы
    -------
    action_requested(str, str)
        (device_path, action_key); action_key ∈ {"safe_copy", "photorec",
        "testdisk", "fsck"}. Навигацию выполняет главное окно.
    """

    action_requested = pyqtSignal(str, str)
    # True = сессия копирования открыта (resume идёт), False = закрыта —
    # блокирует мастер перезапуска подключения (контракт SafeCopyView).
    recovery_active_changed = pyqtSignal(bool)

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        helper_path: Optional[str] = None,
        op_mode_mgr=None,
        app_cfg=None,
        status_fn: Optional[Callable[[], dict]] = None,
        precheck_fn: Optional[Callable[[str, str], dict]] = None,
        confirm_fn: Optional[Callable[[dict, list], bool]] = None,
        alert_fn: Optional[Callable[[str], None]] = None,
        manager_factory: Optional[Callable[[], RecoveryManager]] = None,
        sessions_log: Optional[Path] = None,
        recovery_active: Optional[Callable] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._helper_path = helper_path
        self._op_mode_mgr = op_mode_mgr
        self._app_cfg = app_cfg
        # callable() -> bool | (bool, epoch): True = где-то открыта сессия
        # копирования (SafeCopyView или наш resume). recovery-status —
        # одноразовый потребитель exit_code: чужой сессии он принадлежит,
        # хаб его не трогает (см. refresh_unfinished).
        self._recovery_active_fn = recovery_active
        # recovery-process-check — НЕ recovery-status: status потребляет
        # одноразовый exit_code завершённой сессии — он принадлежит
        # RecoveryWorker'у. Хабу нужна только живость (running/pid).
        self._status_fn = status_fn or (
            lambda: recovery_process_check_via_helper(
                helper_path=self._helper_path, logger_in=logger
            )
        )
        self._precheck_fn = precheck_fn or (
            lambda src, dst, tool: recovery_precheck_via_helper(
                src, dst, tool=tool,
                helper_path=self._helper_path, logger_in=logger,
            )
        )
        self._confirm_fn = confirm_fn or self._default_confirm
        self._alert_fn = alert_fn or self._default_alert
        self._manager_factory = manager_factory or (
            lambda: RecoveryManager(helper_path=self._helper_path, parent=self)
        )
        self._sessions_log = Path(sessions_log) if sessions_log else _DEFAULT_SESSIONS_LOG
        self._current_path: Optional[str] = None
        self._tiles: Dict[str, QPushButton] = {}
        self._unfinished_box: Optional[QGroupBox] = None
        self._unfinished_layout: Optional[QVBoxLayout] = None
        # Tri-state: True = helper reports a running copy, False = idle,
        # None = status unknown (error) — resume stays disabled.
        self._recovery_running: Optional[bool] = None
        self._resuming = False
        self._resume_manager: Optional[RecoveryManager] = None
        self._resuming_session: Optional[dict] = None
        self._resume_states: Dict[str, str] = {}
        self._precheck_in_progress = False
        self._precheck_worker: Optional[_ResumePrecheckWorker] = None
        self._pending_session: Optional[dict] = None
        # Precheck liveness lives ONLY in the module registry
        # _LIVE_PRECHECK_WORKERS (see _my_precheck_workers) — no parallel
        # instance set to drift out of sync.
        # Set when the view is hidden → the next showEvent rebuilds the
        # unfinished list; stays False after the __init__ refresh so the
        # very first showEvent does not re-run a synchronous pkexec call.
        self._refresh_needed_on_show = False
        # Monotonic stamp of the last refresh_unfinished() — a showEvent
        # arriving long after construction refreshes even without a hide.
        self._last_refresh_mono = 0.0
        # Асинхронный опрос recovery-status: pkexec с авторизацией может
        # висеть секундами — синхронный вызов морозил весь GUI.
        self._status_pending = False
        self._status_gen = 0
        self._status_workers: list = []

        self._build_ui()
        self._refresh_device_row()
        self.refresh_unfinished()
        # deleteLater() bypasses closeEvent — cover the destructor path too:
        # 'destroyed' fires before QObject tears down child QThreads.
        # During 'destroyed' the C++ side is already partially gone: the
        # handler may ONLY touch Python-side attributes and guarded Qt
        # calls — never UI ops or refresh_unfinished() (which would run a
        # synchronous pkexec status call on a dying widget).
        self.destroyed.connect(lambda *_: self._on_destroyed())

        store.device_added.connect(self._refresh_device_row)
        store.device_removed.connect(self._refresh_device_row)
        store.devices_cleared.connect(self._refresh_device_row)
        store.device_updated.connect(self._on_device_updated)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        title = QLabel(f"<h2>{_('Восстановление данных')}</h2>")
        root.addWidget(title)
        self._subtitle = subtitle = QLabel("")
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet(themed("color: #7f8c8d; font-size: 11px;"))
        root.addWidget(subtitle)

        dev_row = QHBoxLayout()
        dev_row.addWidget(QLabel(f"<b>{_('Диск:')}</b>"))
        self._device_name = QLabel("")
        self._device_name.setStyleSheet(themed("font-weight: bold;"))
        dev_row.addWidget(self._device_name)
        self._device_info = QLabel("")
        self._device_info.setStyleSheet(themed("color: #555; font-size: 11px;"))
        dev_row.addWidget(self._device_info)
        self._health_badge = QLabel(f"❌ {_('диск может отказать')}")
        self._health_badge.setStyleSheet(themed(
            "color: #922b21; font-weight: bold; font-size: 12px;"
        ))
        self._health_badge.setVisible(False)
        dev_row.addWidget(self._health_badge)
        dev_row.addStretch()
        root.addLayout(dev_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(10)
        scroll.setWidget(content)
        root.addWidget(scroll, stretch=1)

        grid = QGridLayout()
        grid.setSpacing(10)
        for i, (key, tile_title, desc) in enumerate(TILES):
            tile = self._make_tile(key, tile_title, desc)
            grid.addWidget(tile, i // 2, i % 2)
        cl.addLayout(grid)

        self._unfinished_box = QGroupBox(_("Незаконченные копии"))
        self._unfinished_layout = QVBoxLayout(self._unfinished_box)
        self._unfinished_box.setVisible(False)
        cl.addWidget(self._unfinished_box)

        # Transient status line ("Проверка устройств…") — lives outside the
        # rebuilt unfinished box so refresh_unfinished() does not wipe it.
        self._precheck_status = QLabel("")
        self._precheck_status.setStyleSheet(themed(
            "color: #2c3e50; font-size: 11px;"
        ))
        self._precheck_status.setVisible(False)
        cl.addWidget(self._precheck_status)
        cl.addStretch()

    def _make_tile(self, key: str, title: str, desc: str) -> QPushButton:
        btn = _TileButton(title, desc)
        btn.setObjectName(f"recoveryTile_{key}")
        btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setStyleSheet(themed(
            "QPushButton { text-align: left; padding: 10px 12px;"
            "  background: #fdfefe; border: 1px solid #d5dbdb;"
            "  border-radius: 6px; color: #1b2631; }"
            "QPushButton:hover { border-color: #5dade2; background: #f4f9fd; }"
        ))
        btn.setProperty("action_key", key)
        btn.setProperty("base_title", title)
        btn.setProperty("base_desc", desc)
        btn.clicked.connect(lambda _c=False, k=key: self._on_tile(k))
        self._tiles[key] = btn
        return btn

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_device(self, path: str) -> None:
        """Выбрать диск (вызывается главным окном — выбор только из шапки)."""
        self._current_path = path
        self._sync_device_row()

    def refresh_unfinished(self, query_status: bool = True) -> None:
        """Перестроить блок «Незаконченные копии».

        query_status=False rebuilds the rows but skips the status poll —
        for hidden/dying widgets where the helper answer is stale anyway
        (the last known status is kept).

        Status itself is polled in a background thread: pkexec can block
        seconds on an auth prompt — a synchronous call froze the whole
        GUI on every refresh (construction, showEvent, retries).
        """
        self._last_refresh_mono = time.monotonic()
        busy_elsewhere = self._recovery_busy_elsewhere()
        if (self._resuming or self._precheck_in_progress or not query_status
                or busy_elsewhere):
            # Do NOT query recovery-status while a local resume/precheck is
            # in flight: the helper clears a finished session on first read —
            # the one-shot exit_code belongs to the RecoveryWorker, not us.
            # Same for a SafeCopyView session: between the tool's exit and
            # its worker's next status poll, a foreign status call would eat
            # the exit_code and make the session look vanished (P2).
            # query_status=False additionally covers hidden/dying widgets.
            self._render_unfinished(None, busy_elsewhere)
            return
        if self._status_pending:
            # Опрос уже в пути — повторный запуск плодил бы pkexec-диалоги.
            self._render_unfinished(None, busy_elsewhere, polling=True)
            return
        self._status_pending = True
        self._status_gen += 1
        worker = _StatusPollWorker(
            self._status_fn, self._status_gen, parent=self)
        worker.result_ready.connect(self._on_status_polled)
        worker.finished.connect(worker.deleteLater)
        worker.finished.connect(
            lambda w=worker: self._status_workers.remove(w)
            if w in self._status_workers else None)
        self._status_workers.append(worker)
        worker.start()
        self._render_unfinished(None, busy_elsewhere, polling=True)

    def _on_status_polled(self, gen: int, status: dict) -> None:
        self._status_pending = False
        if gen != self._status_gen:
            return  # устаревший ответ — более свежий опрос уже ушёл
        if (self._resuming or self._precheck_in_progress
                or self._recovery_busy_elsewhere()):
            return  # сессия открылась, пока шёл опрос — статус чужой
        self._render_unfinished(
            status, self._recovery_busy_elsewhere())

    def _render_unfinished(self, status: Optional[dict],
                           busy_elsewhere: bool,
                           polling: bool = False) -> None:
        """Перерисовать блок «Незаконченные копии» по известному статусу.

        status=None → статус-строка не рисуется (неизвестно/не опрашивали),
        _recovery_running сохраняет прошлое значение; polling=True →
        строка «проверяю…» вместо результата.
        """
        # Clear previous rows; setParent(None) drops them from findChildren
        # immediately — deleteLater alone leaves stale children until the
        # event loop runs.
        while self._unfinished_layout.count():
            item = self._unfinished_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
            elif item.layout() is not None:
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget() is not None:
                        sub.widget().setParent(None)
                        sub.widget().deleteLater()

        rows = 0
        if polling:
            lbl = QLabel(_("Проверяю статус восстановления…"))
            lbl.setStyleSheet(themed("color: #7f8c8d; font-size: 11px;"))
            self._unfinished_layout.addWidget(lbl)
            rows += 1
        elif status is None:
            pass  # keep last known _recovery_running; buttons stay gated
        elif status.get("error"):
            # Status unknown — do NOT treat as "not running": resume stays
            # disabled until a successful status call reports running=False.
            self._recovery_running = None
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(0, 0, 0, 0)
            lbl = QLabel(_("Не удалось проверить статус восстановления."))
            lbl.setStyleSheet(themed("color: #7f8c8d; font-size: 11px;"))
            hl.addWidget(lbl, stretch=1)
            retry = QPushButton(_("Повторить проверку"))
            retry.setObjectName("unfinishedRetry")
            retry.clicked.connect(lambda _c=False: self.refresh_unfinished())
            hl.addWidget(retry)
            self._unfinished_layout.addWidget(row)
            rows += 1
        else:
            self._recovery_running = bool(status.get("running"))
            if self._recovery_running:
                pid = status.get("pid")
                lbl = QLabel(
                    _("Сейчас выполняется копирование (pid {pid}).").format(pid=pid)
                )
                self._unfinished_layout.addWidget(lbl)
                rows += 1
            elif status.get("confirmed") is False:
                # Супервизор умер без exit_code — осиротевший ddrescue
                # может ещё писать в тот же образ. Состояние неизвестно:
                # resume держим выключенным до подтверждённого статуса.
                self._recovery_running = None
                row = QWidget()
                hl = QHBoxLayout(row)
                hl.setContentsMargins(0, 0, 0, 0)
                lbl = QLabel(
                    _("Не удалось подтвердить завершение прошлого "
                      "копирования — возможно, процесс ещё работает. "
                      "Возобновление отключено.")
                )
                lbl.setWordWrap(True)
                lbl.setStyleSheet(themed("color: #7f8c8d; font-size: 11px;"))
                hl.addWidget(lbl, stretch=1)
                retry = QPushButton(_("Повторить проверку"))
                retry.setObjectName("unfinishedRetry")
                retry.clicked.connect(
                    lambda _c=False: self.refresh_unfinished())
                hl.addWidget(retry)
                self._unfinished_layout.addWidget(row)
                rows += 1

        for session in self._unfinished_sessions():
            row = QWidget()
            hl = QHBoxLayout(row)
            hl.setContentsMargins(0, 0, 0, 0)
            lbl = QLabel(
                f"{session['source']} → {session['destination']} · "
                f"{_('остановлено')}"
            )
            lbl.setObjectName("unfinishedLabel")
            hl.addWidget(lbl, stretch=1)
            btn = QPushButton(_("Продолжить"))
            btn.setObjectName("unfinishedResume")
            btn.setEnabled(
                self._recovery_running is False
                and not self._resuming
                and not self._precheck_in_progress
                and not busy_elsewhere
            )
            btn.clicked.connect(
                lambda _c=False, s=dict(session): self._on_resume(s)
            )
            hl.addWidget(btn)
            report_btn = QPushButton(_("Показать отчёт"))
            report_btn.setObjectName("unfinishedReport")
            report_btn.clicked.connect(
                lambda _c=False, s=dict(session): self._on_show_report(s)
            )
            hl.addWidget(report_btn)
            self._unfinished_layout.addWidget(row)
            rows += 1

        self._unfinished_box.setVisible(rows > 0)

    # ------------------------------------------------------------------
    # Internals: tiles / device
    # ------------------------------------------------------------------

    def _on_tile(self, key: str) -> None:
        self.action_requested.emit(self._current_path or "", key)

    def _sync_device_row(self) -> None:
        snap = self._store.device(self._current_path) if self._current_path else None
        label = f"{snap.model} ({snap.path})" if snap and snap.model else \
            (snap.path if snap else "—")
        self._device_name.setText(label)
        self._device_info.setText(self._device_info_text(snap))
        self._refresh_health_badge()
        self._refresh_recommendation()

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        self._refresh_device_row()
        if snap.path == self._current_path:
            self._refresh_health_badge()
            self._refresh_recommendation()

    def _refresh_device_row(self, _unused=None) -> None:
        # диска больше нет в сторе — переключаемся на первый доступный,
        # как раньше делал комбобокс
        if self._current_path and not self._store.device(self._current_path):
            self._current_path = None
        if self._current_path is None:
            devs = self._store.all_devices()
            self._current_path = devs[0].path if devs else None
        self._sync_device_row()

    def _is_bad_disk(self) -> bool:
        snap = self._store.device(self._current_path) if self._current_path else None
        return bool(snap and snap.health_status in _BAD_HEALTH)

    def _refresh_health_badge(self) -> None:
        self._health_badge.setVisible(self._is_bad_disk())

    def _refresh_recommendation(self) -> None:
        """Ни одна плитка не подсвечена при входе — выбор всегда за пользователем.

        Флешкам и картам — свои подписи, без починки ФС, которую не умеем."""
        snap = self._store.device(self._current_path) if self._current_path else None
        is_card = snap is not None and snap.device_type == "Flash"
        tile = self._tiles["safe_copy"]
        title, desc = _CARD_IMAGE_TILE if is_card else (
            tile.property("base_title"), tile.property("base_desc"))
        tile.set_title(f"<b>{title}</b>")
        tile.set_desc(desc)
        # volumes при подключённом томе молчит о неподключённых: прячем,
        # только если перечислены все разделы.
        no_fsck = bool(
            is_card and snap.volumes
            and _partition_count(snap.path) <= len(snap.volumes)
            and not any(v.get("fstype") in FS_TOOL_MAP for v in snap.volumes))
        self._tiles["fsck"].setVisible(not no_fsck)
        self._subtitle.setText(
            _("Выберите, что нужно спасти. Ни один вариант не пишет на карту.")
            if no_fsck else
            _("Выберите, что нужно спасти. Все варианты, кроме последнего, "
              "ничего не пишут на повреждённый диск."))

    @staticmethod
    def _device_info_text(snap: Optional[DeviceSnapshot]) -> str:
        if snap is None:
            return ""
        parts: List[str] = []
        if snap.model:
            parts.append(snap.model)
        if snap.capacity_bytes:
            parts.append(f"{snap.capacity_bytes / 1e9:.1f} GB")
        if snap.transport:
            parts.append(snap.transport)
        return " · ".join(parts)

    # ------------------------------------------------------------------
    # Internals: unfinished sessions
    # ------------------------------------------------------------------

    def _unfinished_sessions(self) -> List[dict]:
        """Сессии из recovery_sessions.jsonl с result != success и живым mapfile."""
        log_path = self._sessions_log
        if not log_path.exists():
            return []
        latest: Dict[str, dict] = {}
        try:
            for line in log_path.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                mapfile = rec.get("mapfile")
                if mapfile:
                    latest[mapfile] = rec
        except OSError as exc:
            logger.warning("cannot read sessions log %s: %s", log_path, exc)
            return []
        out: List[dict] = []
        for rec in latest.values():
            if rec.get("result") == "success":
                continue
            mapfile = rec.get("mapfile")
            if not mapfile or not Path(mapfile).exists():
                continue
            out.append(rec)
        return out

    def _unfinished_labels(self) -> List[QLabel]:
        if self._unfinished_box is None:
            return []
        return [
            w for w in self._unfinished_box.findChildren(QLabel)
            if w.objectName() == "unfinishedLabel"
        ]

    def _unfinished_resume_buttons(self) -> List[QPushButton]:
        if self._unfinished_box is None:
            return []
        return [
            w for w in self._unfinished_box.findChildren(QPushButton)
            if w.objectName() == "unfinishedResume"
        ]

    def _unfinished_retry_buttons(self) -> List[QPushButton]:
        if self._unfinished_box is None:
            return []
        return [
            w for w in self._unfinished_box.findChildren(QPushButton)
            if w.objectName() == "unfinishedRetry"
        ]

    # ------------------------------------------------------------------
    # Resume: safety gates
    # ------------------------------------------------------------------

    def _is_manual_mode(self) -> bool:
        if self._app_cfg is not None and not getattr(
            self._app_cfg, "manual_mode_only", True
        ):
            return True
        if self._op_mode_mgr is None:
            return False
        try:
            from core.op_mode import OpMode
            return self._op_mode_mgr.mode is OpMode.MANUAL
        except Exception:
            return False

    def _recovery_busy_elsewhere(self) -> bool:
        """True, если recovery_status_via_helper сейчас вызывать нельзя:
        где-то (SafeCopyView) открыта сессия копирования — её процесс может
        завершиться в любой момент, и чужой вызов status съест одноразовый
        exit_code до того, как его прочитает RecoveryWorker той сессии.
        """
        fn = self._recovery_active_fn
        if fn is None:
            return False
        try:
            val = fn()
        except Exception:  # noqa: BLE001 — неизвестное состояние не блокирует
            return False
        # callable отдаёт либо bool, либо (bool, epoch) — как у busy-гейта
        # мастера перезапуска (main_window._recovery_active_epoch).
        return bool(val[0] if isinstance(val, tuple) else val)

    def _is_other_disk(self, session: dict, role: str) -> bool:
        """Носитель на пути role сменился с момента записи сессии.

        ``*_serial`` — из lsblk, у ридера и USB-переходника он один на все
        носители; снимок знает номер из SMART, его и сверяем.
        """
        device = session.get(role, "")
        snap = self._store.device(device)
        expected = (session.get(f"{role}_smart_serial")
                    or session.get(f"{role}_serial") or "").strip()
        if expected and snap is not None and snap.serial and snap.serial != expected:
            return True
        saved, now = session.get(f"{role}_connection") or "", connection_id(device)
        if not saved or not now or saved == now:
            return False
        if saved.rpartition("-")[2] != now.rpartition("-")[2]:      # объём
            return True
        # Пустая метка — не отказ: больной диск не всегда отдаёт разметку,
        # о нём предупредит _unproven_media.
        mark = session.get(f"{role}_mark")
        live = media_mark(device) if mark else ""
        return bool(live and live != mark)

    def _unproven_media(self, session: dict) -> List[str]:
        """USB-носители, которые вынимали, а доказать, что они те же, нечем."""
        out = []
        for role in ("source", "destination"):
            device = session.get(role, "")
            snap = self._store.device(device) if device.startswith("/dev/") else None
            if snap is None or snap.transport != "USB":
                continue
            if (session.get(f"{role}_connection") or "-") == connection_id(device):
                continue
            mark = session.get(f"{role}_mark")
            if not (mark and media_mark(device) == mark):
                out.append(device)
        return out

    def _resume_blocker(self, session: dict) -> str:
        """Hard blocker reason, or "" when resume may proceed to confirm."""
        source = session.get("source", "")
        destination = session.get("destination", "")
        mapfile = session.get("mapfile", "")
        if not (source and destination and mapfile):
            return _("Неполная запись сессии — возобновление невозможно.")
        if not Path(mapfile).exists():
            return _("Файл карты копирования не найден — возобновление невозможно.")
        if source.startswith("/dev/") and self._store.device(source) is None:
            return _("Источник {dev} сейчас не подключён.").format(dev=source)
        if destination.startswith("/dev/"):
            if self._store.device(destination) is None:
                return _("Назначение {dev} сейчас не подключено.").format(
                    dev=destination
                )
            # Блочное назначение: смонтированное (особенно системное)
            # устройство ddrescue перезаписал бы поверх живой ФС.
            try:
                entries = get_mount_points(destination)
            except Exception:  # noqa: BLE001 - unknown must not allow writes
                return _(
                    "Не удалось проверить монтирование назначения — "
                    "возобновление отменено."
                )
            if any(e.is_system for e in entries):
                return _("Назначение {dev} — системный диск.").format(
                    dev=destination
                )
            if entries:
                pts = ", ".join(e.mountpoint for e in entries)
                return _(
                    "Назначение {dev} смонтировано ({pts}) — "
                    "отмонтируйте сначала."
                ).format(dev=destination, pts=pts)
        else:
            # Образ-файл: удалён/урезан/подменён + mapfile с «спасёнными»
            # диапазонами = в итоговом файле дыры вместо данных.
            dst = Path(destination)
            if not dst.exists():
                return _(
                    "Файл-образ назначения не найден — возобновление "
                    "невозможно."
                )
            try:
                dst_st = dst.stat()
            except OSError:
                return _(
                    "Не удалось прочитать файл-образ назначения — "
                    "возобновление отменено."
                )
            dst_size = dst_st.st_size
            rescued = int(session.get("rescued_bytes") or 0)
            # mapfile помечает диапазоны — образ должен достигать самого
            # дальнего конца, сумма спасённых байт слишком слабая проверка.
            rescued_end = mapfile_max_rescued_end(mapfile) or 0
            need = max(rescued, rescued_end)
            if need and dst_size < need:
                return _(
                    "Файл-образ повреждён или урезан ({size} < спасённых "
                    "{rescued} байт) — начните копирование заново."
                ).format(size=dst_size, rescued=need)
            # Запись связана с конкретным файлом-образом (dev+ino):
            # подмена другим файлом той же длины пройдёт проверку размера,
            # но ddrescue пропустит «спасённые» диапазоны — в итоге мусор.
            # Для прерванных первых прогонов (в записи нет полей) берём
            # метку helper'а <mapfile>.identity.
            exp_dev, exp_ino = session_image_identity(session)
            if exp_ino is not None or exp_dev is not None:
                dev_ok = exp_dev is None or dst_st.st_dev == exp_dev
                if not dev_ok:
                    # st_dev меняется при перемонтировании/перезагрузке —
                    # расхождение не подмена, если метка подтверждает
                    # ту же ФС (uuid) и inode.
                    marker = image_identity_marker(
                        session.get("mapfile") or "")
                    dev_ok = bool(
                        marker
                        # btrfs: subvolume-ы делят uuid ФС, но inode-
                        # пространство у каждого свой — путь обязателен.
                        and marker.get("destination") == destination
                        and marker.get("dest_ino") == dst_st.st_ino
                        and marker.get("dest_fsid")
                        and marker["dest_fsid"] == fs_uuid_of_file(dst))
                if ((exp_ino is not None and dst_st.st_ino != exp_ino)
                        or not dev_ok):
                    return _(
                        "Файл-образ подменён другим файлом — возобновление "
                        "отменено. Начните копирование заново."
                    )
        serial = (session.get("source_serial") or "").strip()
        if self._is_other_disk(session, "source"):
            return _(
                "По пути {dev} сейчас другой диск (ожидался S/N {exp}) — "
                "возобновление отменено."
            ).format(dev=source, exp=serial or "—")
        dst_serial = (session.get("destination_serial") or "").strip()
        if dst_serial and destination.startswith("/dev/"):
            if self._is_other_disk(session, "destination"):
                return _(
                    "По пути {dev} сейчас другой диск (ожидался S/N {exp}) — "
                    "возобновление отменено."
                ).format(dev=destination, exp=dst_serial)
        return ""

    def _resume_warnings(self, session: dict) -> List[str]:
        """Non-blocking warnings shown in the confirmation dialog."""
        out: List[str] = []
        dst_is_dev = session.get("destination", "").startswith("/dev/")
        if (
            not (session.get("source_serial") or "").strip()
            or (dst_is_dev
                and not (session.get("destination_serial") or "").strip())
        ):
            out.append(
                _("Серийный номер устройства не сохранён в записи — "
                  "убедитесь, что подключены те же диски.")
            )
        for dev in self._unproven_media(session):
            out.append(_(
                "Диск {dev} отключали, и проверить, что он тот же, нельзя: "
                "картридер называет один номер для всех карт. Если вставлена "
                "другая карта, копия испортится, а данные на диске назначения "
                "пропадут.").format(dev=dev))
        dst = session.get("destination", "")
        marker = (
            image_identity_marker(session.get("mapfile", ""))
            if dst and not dst.startswith("/dev/") else None)
        marker_ok = bool(
            marker and marker.get("destination") == dst)
        if (dst and not dst.startswith("/dev/")
                and session.get("dest_ino") is None
                and not marker_ok):
            out.append(
                _("Идентичность файла-образа не сохранена в записи — "
                  "убедитесь, что это тот же файл, с которым делалась копия.")
            )
        return out

    def _default_confirm(self, session: dict, warnings: List[str]) -> bool:
        text = _(
            "Возобновить посекторную копию?\n\n"
            "Источник: {src}\nНазначение: {dst}\n\n"
            "Все данные на назначении будут перезаписаны."
        ).format(src=session.get("source"), dst=session.get("destination"))
        if warnings:
            text += "\n\n⚠ " + "\n⚠ ".join(warnings)
        reply = _confirm_q(
            self, _("Возобновление копии"), text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return reply == QMessageBox.StandardButton.Yes

    def _default_alert(self, text: str) -> None:
        _warn_q(self, _("Возобновление копии"), text)

    def _on_resume(self, session: dict) -> None:
        if self._resuming or self._precheck_in_progress:
            return
        if self._recovery_busy_elsewhere() or self._recovery_running:
            # Чужая сессия (helper сообщил running, либо копию ведёт
            # SafeCopyView): supervisor'ы делят синглтон session-файл —
            # второй resume затёр бы чужой статус/exit_code.
            self._alert_fn(
                _("Сейчас выполняется копирование — возобновление "
                  "возможно после его завершения.")
            )
            return
        if self._recovery_running is not False:
            # Статус не подтверждён (ошибка helper'а): «свободно» не
            # доказано — resume отклоняется, как и у disabled-кнопки.
            self._alert_fn(
                _("Статус восстановления не подтверждён — "
                  "повторите проверку.")
            )
            return
        if not self._is_manual_mode():
            self._alert_fn(
                _("Возобновление доступно только в Ручном режиме.")
            )
            return
        # До проверок: helper откажет, если после них носитель сменят.
        self._resume_states = {
            role: media_state(session.get(role, ""))
            if session.get(role, "").startswith("/dev/") else ""
            for role in ("source", "destination")}
        blocker = self._resume_blocker(session)
        if blocker:
            self._alert_fn(blocker)
            return
        if not self._confirm_fn(session, self._resume_warnings(session)):
            return
        self._start_precheck(session)

    def _start_precheck(self, session: dict) -> None:
        """Run recovery-precheck off the GUI thread (pkexec may take ~90 s)."""
        self._precheck_in_progress = True
        self._pending_session = session
        self._precheck_status.setText(f"⏳ {_('Проверка устройств…')}")
        self._precheck_status.setVisible(True)
        self.refresh_unfinished()  # rebuild → resume buttons disabled
        worker = _ResumePrecheckWorker(
            self._precheck_fn, session["source"], session["destination"],
            RecoveryTool.DDRESCUE.value, self
        )
        # IMPORTANT: connect DIRECTLY to this bound slot — not through a
        # lambda/partial or a relay object.  _on_precheck_done's stale-guard
        # identifies the emitting worker via sender(); a wrapper would
        # still deliver the result but the guard could misidentify it.
        worker.result_ready.connect(self._on_precheck_done)
        # deleteLater on the thread's OWN finished — emitted only after
        # run() has fully exited, so the QThread is never deleted mid-run.
        worker.finished.connect(worker.deleteLater)
        # Python attrs — readable even while a QObject tears down.
        # _hub_view intentionally creates a reference cycle
        # _LIVE_PRECHECK_WORKERS → worker → _hub_view → view: it keeps the
        # view's Python wrapper alive while the thread runs — deliberate
        # GC protection, a dead wrapper mid-run is what crashes us.
        worker._hub_view = self             # ownership (see _my_precheck_workers)
        worker._precheck_session = session  # staleness check for result_ready
        # Module registry = single source of truth: every started worker,
        # attached or later detached, until its 'finished' signal.
        _LIVE_PRECHECK_WORKERS.add(worker)
        worker.finished.connect(
            lambda w=worker: _LIVE_PRECHECK_WORKERS.discard(w)
        )
        # Arm the bounded aboutToQuit drain NOW (at registration): a
        # still-attached worker must be covered just like a detached one.
        _hook_precheck_about_to_quit()
        self._precheck_worker = worker
        worker.start()

    def _on_precheck_done(self, pre: dict) -> None:
        # Late/stale emission (queued before result_ready was disconnected,
        # or landing on a hidden/destroyed view): bail out BEFORE any Qt
        # call — and never trigger refresh_unfinished(), whose synchronous
        # pkexec status call must not run on a hidden/dying widget.
        try:
            self.isVisible()
        except RuntimeError:
            return  # C++ side already gone
        sender = self.sender()
        if sender is not None:
            # A stale emission from an old/superseded worker must not touch
            # flags, UI, or _pending_session — the pending session belongs
            # to a DIFFERENT worker and would be consumed by the wrong
            # result otherwise.
            if sender is not self._precheck_worker:
                return
            if self._pending_session is not getattr(
                sender, "_precheck_session", None
            ):
                return  # its session was already replaced/consumed
        # sender() is None on a direct (non-signal) call — treat that as
        # "the tracked worker is done" so the ref never leaks.
        self._precheck_in_progress = False
        self._precheck_status.setVisible(False)
        self._precheck_worker = None
        # NOTE: the worker may still be inside run() — it stays in
        # _LIVE_PRECHECK_WORKERS until its finished signal.
        session = self._pending_session
        self._pending_session = None
        if session is None:
            # Stale/duplicate result — nothing to launch; refresh only on a
            # live, shown widget (status_fn is a synchronous pkexec call).
            self._refresh_unfinished_if_visible()
            return

        if pre.get("error"):
            self._alert_fn(
                _("Precheck не выполнен: {err}").format(err=pre["error"])
            )
            self._refresh_unfinished_if_visible()
            return
        if not pre.get("ok"):
            blockers = pre.get("blockers") or [pre.get("details", "unknown")]
            self._alert_fn(
                _("Предварительная проверка не пройдена:\n") +
                "\n".join(f"• {translate_blocker(b)}" for b in blockers)
            )
            self._refresh_unfinished_if_visible()
            return

        # Fresh serial from precheck must match the recorded one — a swapped
        # disk would silently resume onto the wrong device otherwise.
        expected = (session.get("source_serial") or "").strip()
        fresh = (pre.get("source_serial") or "").strip()
        if expected:
            if not fresh or fresh != expected:
                self._alert_fn(
                    _("По пути {dev} сейчас другой или неопознанный диск "
                      "(ожидался S/N {exp}) — возобновление отменено.").format(
                        dev=session.get("source"), exp=expected
                    )
                )
                self._refresh_unfinished_if_visible()
                return
        elif fresh:
            # Old records lack the serial — capture the fresh one so the
            # next session record keeps it.
            session["source_serial"] = fresh

        # То же для назначения: записать его сейчас было нельзя — пришлось бы
        # писать на него. За окно pkexec-авторизации диск могли заменить на
        # том же /dev-узле — сверяем идентичность и здесь (см. _resume_blocker).
        dst_dev = session.get("destination", "")
        expected_dst = (session.get("destination_serial") or "").strip()
        fresh_dst = (pre.get("destination_serial") or "").strip()
        if expected_dst and dst_dev.startswith("/dev/"):
            if not fresh_dst:
                # Старый helper может не вернуть serial назначения —
                # fallback на снапшот монитора (лучше, чем без проверки).
                snap = self._store.device(dst_dev)
                fresh_dst = (snap.serial or "").strip() if snap else ""
            if not fresh_dst or fresh_dst != expected_dst:
                self._alert_fn(
                    _("По пути {dev} сейчас другой или неопознанный диск "
                      "(ожидался S/N {exp}) — возобновление отменено.").format(
                        dev=dst_dev, exp=expected_dst
                    )
                )
                self._refresh_unfinished_if_visible()
                return
        elif fresh_dst:
            session["destination_serial"] = fresh_dst

        # Mode was checked before the async precheck — re-check now: the
        # user may have switched to Auto while pkexec waited for auth.
        if not self._is_manual_mode():
            self._alert_fn(
                _("Возобновление доступно только в Ручном режиме.")
            )
            self._refresh_unfinished_if_visible()
            return
        # За окно pkexec-авторизации сессию могли открыть в другом окне
        # (SafeCopyView): supervisor'ы делят синглтон session-файл — занятой
        # resume отклоняем, как в _on_resume.
        if self._recovery_busy_elsewhere() or self._recovery_running:
            self._alert_fn(
                _("Сейчас выполняется копирование — возобновление "
                  "возможно после его завершения.")
            )
            self._refresh_unfinished_if_visible()
            return
        self._launch_resume(session)

    def _refresh_unfinished_if_visible(self) -> None:
        """Rebuild the unfinished list; run the synchronous pkexec status
        call ONLY when the widget is visible — on a hidden/dying widget the
        rebuild still happens (no stale rows) but the helper is not called.
        """
        try:
            self.refresh_unfinished(query_status=self.isVisible())
        except RuntimeError:
            pass  # C++ side already gone

    # ------------------------------------------------------------------
    # Worker lifetime
    # ------------------------------------------------------------------

    def _my_precheck_workers(self) -> list:
        """Precheck workers owned by THIS view, per the module registry —
        the single source of truth for precheck liveness.  Covers a worker
        whose result_ready already fired but whose run() is still inside.
        `_hub_view` is a plain Python attr — safe to read mid-teardown.
        """
        return [
            w for w in list(_LIVE_PRECHECK_WORKERS)
            if getattr(w, "_hub_view", None) is self
        ]

    def _stop_precheck_worker(self) -> None:
        """Detach every precheck worker still alive when the view goes.

        No waiting: run() does not poll isInterruptionRequested and pkexec
        cannot be interrupted, so wait() would only freeze the GUI for its
        full timeout.  A running worker is instead unparented; it stays in
        _LIVE_PRECHECK_WORKERS until 'finished' — result_ready is
        disconnected (dead receiver), finished->deleteLater frees it.
        """
        self._precheck_worker = None
        self._precheck_in_progress = False
        self._pending_session = None
        for worker in self._my_precheck_workers():
            try:
                running = worker.isRunning()
            except RuntimeError:
                running = False  # C++ side already gone (parent teardown)
            if running:
                try:
                    worker.result_ready.disconnect(self._on_precheck_done)
                except (TypeError, RuntimeError):
                    pass
                worker.setParent(None)
            # Drop the ownership mark — survives as a registry orphan until
            # 'finished'; also prevents re-processing on a second call.
            worker._hub_view = None

    def _on_destroyed(self) -> None:
        """'destroyed' handler: the C++ side is partially torn down — only
        Python attributes and already-guarded Qt calls are allowed here
        (never UI ops, never refresh_unfinished)."""
        # Активный resume держит RecoveryWorker(QThread) под менеджером —
        # удаление менеджера вместе с хабом убило бы живой поток
        # ('QThread: Destroyed while still running'). Отдаём менеджер
        # приложению: он докрутит прогон и удалится по терминальному
        # сигналу. Слоты хаба Qt отключит сам при уничтожении приёмника.
        mgr = getattr(self, "_resume_manager", None)
        if mgr is not None:
            self._resume_manager = None
            try:
                mgr.setParent(QApplication.instance())
                worker = getattr(mgr, "_worker", None)
                if worker is not None and worker.isRunning():
                    # Бизнес-сигналы (error/finished_with_summary) идут
                    # ДО конца run() — удаление менеджера по ним убивало
                    # живой QThread. Удаляем только по worker.finished.
                    worker.finished.connect(mgr.deleteLater)
                else:
                    # Воркера нет или он уже завершился — удаление
                    # не-running потока безопасно.
                    mgr.deleteLater()
            except RuntimeError:
                pass
        try:
            self._stop_precheck_worker()
        except RuntimeError:
            pass  # a Qt call raced the teardown — nothing left to save
        # Status-воркеры тоже сливаем: живой QThread не должен пережить
        # родителя ('QThread: Destroyed while still running'). Прерванный
        # опрос безопасен — статус read-only.
        self._status_pending = False
        for w in list(getattr(self, "_status_workers", [])):
            try:
                if w.isRunning():
                    w.terminate()
                    w.wait(_DRAIN_PER_THREAD_MS)
            except RuntimeError:
                pass
        self._status_workers = []

    def _refresh_resume_buttons_enabled(self) -> None:
        """Re-evaluate resume-button enabled state WITHOUT rebuilding the
        list — used by closeEvent, where refresh_unfinished()'s synchronous
        pkexec status call would block the GUI at window close."""
        enabled = (
            self._recovery_running is False
            and not self._resuming
            and not self._precheck_in_progress
            and not self._recovery_busy_elsewhere()
        )
        for btn in self._unfinished_resume_buttons():
            btn.setEnabled(enabled)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt API
        self._stop_precheck_worker()
        # close() hides but does NOT delete: unstick the UI directly —
        # deliberately NO refresh_unfinished() here, its synchronous pkexec
        # status_fn would block the GUI (and re-prompt auth) while the
        # window closes.  The list refreshes on the next showEvent —
        # marked stale both here AND via hideEvent (close() on a
        # never-shown widget emits no hideEvent).
        self._precheck_status.setVisible(False)
        self._refresh_resume_buttons_enabled()
        self._refresh_needed_on_show = True
        super().closeEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().hideEvent(event)
        # Any hide (close() or stacked-page switch) makes the shown state
        # stale → rebuild on the next show.
        self._refresh_needed_on_show = True

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        # Refresh when something hid us OR the shown data is stale — the
        # __init__ refresh covers a promptly-shown view, so the very first
        # showEvent must not re-run a synchronous pkexec status call; but
        # a view created long ago and only now displayed IS stale.
        stale = self._refresh_needed_on_show or (
            time.monotonic() - self._last_refresh_mono > _REFRESH_STALE_S
        )
        if stale:
            self._refresh_needed_on_show = False
            self.refresh_unfinished()

    def _launch_resume(self, session: dict) -> None:
        """Resume via RecoveryManager/RecoveryWorker with the saved mapfile.

        The worker re-launches each phase through ``recovery-start`` with the
        same mapfile — ddrescue resumes from it; completion is tracked and the
        session record in recovery_sessions.jsonl is updated on finish.
        """
        mapfile = session["mapfile"]
        # Идентичность образа из записи или метки — helper сверит её
        # при открытии на запись; без неё marker-only сессия приняла бы
        # подменённый файл той же длины.
        exp_dev, exp_ino = session_image_identity(session)
        for role, state in self._resume_states.items():
            # Helper пустит копию только на этом подключении — его и запоминаем.
            if state:
                conn = connection_id(session[role])
                session[f"{role}_connection"] = conn if conn.endswith(f":{state}") else ""
        req = RecoveryRequest(
            source_device=session["source"],
            destination_target=session["destination"],
            # В старых записях бывает opensuperclone: он никогда не запускался.
            tool=RecoveryTool.DDRESCUE,
            mapfile_path=Path(mapfile),
            log_path=Path(mapfile).with_suffix(".log"),
            profile=session.get("profile") or "balanced",
            # Лимит повторов, выбранный при старте (-1 = по профилю;
            # в старых записях поля нет → -1 как раньше). НЕ `or -1`:
            # сохранённый 0 — явный отказ от повторов, не «отсутствует».
            max_retries=(-1 if session.get("max_retries") is None
                         else int(session["max_retries"])),
            # Идентичность назначения — последний рубеж: helper сверяет её
            # непосредственно перед открытием на запись.
            expected_dst_serial=(
                session.get("destination_serial") or ""),
            expected_src_serial=(
                session.get("source_serial") or ""),
            expected_src_state=self._resume_states.get("source", ""),
            expected_dst_state=self._resume_states.get("destination", ""),
            expected_image_dev=exp_dev,
            expected_image_ino=exp_ino,
        )
        manager = self._manager_factory()
        manager.session_finished.connect(self._on_resume_finished)
        manager.error_occurred.connect(self._on_resume_error)
        manager.progress_updated.connect(self._on_resume_progress)
        self._resume_manager = manager
        self._resuming = True
        self._resuming_session = session
        self.recovery_active_changed.emit(True)
        manager.start(req, is_manual_mode=self._is_manual_mode())
        # in_progress-запись со свежей идентичностью образа: при следующем
        # resume (после возможного крэша посреди прогона) blocker сможет
        # отличить этот файл от подмены.
        self._stamp_resume_record(session)
        # refresh_unfinished() skips the status query while _resuming — the
        # one-shot exit_code in the helper session belongs to the worker.
        self.refresh_unfinished()

    def _on_resume_progress(self, progress) -> None:
        session = self._resuming_session or {}
        src, dst = session.get("source", ""), session.get("destination", "")
        for lbl in self._unfinished_labels():
            if src and dst and src in lbl.text() and dst in lbl.text():
                lbl.setText(
                    f"{src} → {dst} · {_('возобновлено')}: "
                    f"{progress.percent:.1f}%"
                )

    def _on_resume_error(self, message: str) -> None:
        logger.error("RecoveryHubView: resume error: %s", message)
        self._resuming = False
        self.recovery_active_changed.emit(False)
        self._resume_manager = None
        self._resuming_session = None
        self._refresh_unfinished_if_visible()

    def _on_resume_finished(self, summary: RecoverySummary) -> None:
        self._append_session_record(summary)
        self._resuming = False
        self.recovery_active_changed.emit(False)
        self._resume_manager = None
        self._resuming_session = None
        self._refresh_unfinished_if_visible()

    @staticmethod
    def _summary_duration_s(summary: RecoverySummary) -> int:
        try:
            started = datetime.fromisoformat(summary.started_at)
            finished = datetime.fromisoformat(summary.finished_at)
            return max(0, int((finished - started).total_seconds()))
        except (ValueError, TypeError):
            return 0

    def _append_session_record(self, summary: RecoverySummary) -> None:
        """Same record schema as SafeCopyView._log_session_to_jsonl."""
        try:
            record = {
                "timestamp": datetime.now().isoformat(),
                "source": summary.source_device,
                "destination": summary.destination_target,
                "source_serial": (self._resuming_session or {}).get(
                    "source_serial", ""
                ),
                "destination_serial": (self._resuming_session or {}).get(
                    "destination_serial", ""
                ),
                **{k: v for k, v in (self._resuming_session or {}).items()
                   if k.endswith(("_smart_serial", "_connection", "_mark"))},
                "profile": getattr(summary, "profile", "unknown"),
                "max_retries": (self._resuming_session or {}).get(
                    "max_retries", -1),
                "tool": RecoveryTool.DDRESCUE.value,
                "result": summary.result,
                "rescued_bytes": summary.rescued_bytes,
                "mapfile": summary.mapfile_path,
                "duration_seconds": self._summary_duration_s(summary),
                "read_errors": summary.read_errors,
                "bad_sector_bytes": summary.bad_sector_bytes,
                "recommendation": summary.recommendation,
            }
            dst = summary.destination_target
            if dst and not str(dst).startswith("/dev/"):
                ident = image_identity(str(dst))
                if ident is not None:
                    record["dest_dev"], record["dest_ino"] = ident
            self._sessions_log.parent.mkdir(parents=True, exist_ok=True)
            with open(self._sessions_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.warning("cannot append session record: %s", exc)

    def _stamp_resume_record(self, session: dict) -> None:
        """in_progress-запись на момент resume с идентичностью образа.

        Файл-образ привязан к записи по (st_dev, st_ino): при следующем
        возобновлении подмена файлом той же длины будет отклонена.
        """
        try:
            record = dict(session)
            record["timestamp"] = datetime.now().isoformat()
            record["result"] = "in_progress"
            dst = session.get("destination", "")
            if dst and not dst.startswith("/dev/"):
                ident = image_identity(dst)
                if ident is not None:
                    record["dest_dev"], record["dest_ino"] = ident
            self._sessions_log.parent.mkdir(parents=True, exist_ok=True)
            with open(self._sessions_log, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except Exception as exc:  # noqa: BLE001
            logger.warning("cannot stamp resume record: %s", exc)

    def _on_show_report(self, session: dict) -> None:
        mapfile = session.get("mapfile", "")
        logfile = Path(mapfile).with_suffix(".log") if mapfile else None
        if logfile and logfile.exists():
            try:
                import subprocess
                subprocess.Popen(["xdg-open", str(logfile)])
            except Exception as exc:  # noqa: BLE001
                logger.warning("cannot open report %s: %s", logfile, exc)
