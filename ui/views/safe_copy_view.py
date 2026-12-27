"""ui/views/safe_copy_view.py — Safe Copy & Data Recovery view.

Implements TODO 8.5 Recovery UI:
  - Source / Destination selectors with model/SN/size display
  - Hard warning label
  - Triple confirmation gate (checkbox + "RECOVER" input + source serial input)
  - Start / Pause / Resume / Stop controls
  - Phase / progress / rate / errors display
  - Final report display
  - Manual-mode only gate (blocks UI if not in Manual mode)
  - Navigation-only entry from tray — no direct start from tray
"""

from __future__ import annotations

import logging
import textwrap
import threading
from typing import Optional
from pathlib import Path
import time

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from ui.theme_helpers import themed, primary_button_qss

from core.device_state_store import DeviceStateStore, DeviceSnapshot
from core.health_gatekeeper import health_label
from core.i18n import _
from core.mount_guard import get_mount_points
from core.privileged_helper import recovery_precheck_via_helper
from core.recovery_manager import (
    RecoveryManager,
    RecoveryRequest,
    RecoveryState,
    RecoveryTool,
    RecoverySummary,
    RecoveryProgress,
    _ACTIVE_PHASES,
    image_identity,
    translate_blocker,
)
from core.recovery_tuning import (
    RecoveryProfile,
    get_all_profiles,
    get_profile_info,
)
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import critical as _crit_q, warning as _warn_q

logger = logging.getLogger(__name__)


class _PrecheckWorker(QThread):
    """Run recovery_precheck_via_helper off the GUI thread."""

    finished = pyqtSignal(dict)   # raw helper result dict

    def __init__(self, source: str, destination: str, *, tool: str = "ddrescue", helper_path=None):
        super().__init__()
        self._source = source
        self._destination = destination
        self._tool = tool
        self._helper_path = helper_path

    def run(self):
        try:
            result = recovery_precheck_via_helper(
                self._source,
                self._destination,
                tool=self._tool,
                helper_path=self._helper_path,
                logger_in=logger,
            )
        except Exception as exc:
            result = {"error": str(exc)}
        self.finished.emit(result)


def _recovery_check_result(result: str) -> str:
    """Итог копирования -> result в истории проверок (partial не «провал»)."""
    return {"success": "passed", "partial": "partial"}.get(result, "failed")


def _phase_label(state: RecoveryState) -> str:
    return {
        RecoveryState.FAST_COPY:    _("Фаза 1: Быстрое копирование"),
        RecoveryState.REVERSE_COPY: _("Фаза 2: Обратное копирование"),
        RecoveryState.SCRAPING:     _("Фаза 3: Скрейпинг (повторные попытки)"),
        RecoveryState.PAUSED:       _("Приостановлено"),
        RecoveryState.FAILED:       _("Ошибка"),
        RecoveryState.COMPLETED:    _("Завершено"),
        RecoveryState.PRECHECK:     _("Предварительная проверка…"),
        RecoveryState.IDLE:         _("Ожидание"),
    }.get(state, state.value)


class SafeCopyView(QWidget):
    op_mode_changed = pyqtSignal()   # emitted after mode switch via banner
    _mount_checked = pyqtSignal(int, str, object)  # (seq, device, mounted|None) from worker thread

    """Recovery orchestration UI — Manual-mode only."""

    # Emitted when a recovery session opens (True) or closes (False).
    # "Open" = states a live/restartable process is possible from —
    # PAUSED holds busy (resume may restart the tool any time); FAILED
    # releases the flag, the helper-side process check arbitrates whether
    # a vanished-but-alive process still blocks the reset wizard.
    recovery_active_changed = pyqtSignal(bool)

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        op_mode_mgr=None,
        helper_path: Optional[str] = None,
        app_cfg=None,       # core.app_config.AppConfig (optional)
        expert_gate=None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._store = store
        self._op_mode_mgr = op_mode_mgr
        self._helper_path = helper_path
        self._app_cfg = app_cfg
        self._expert_gate = expert_gate
        self._current_source: Optional[str] = None
        self._manager: Optional[RecoveryManager] = None
        self._current_state = RecoveryState.IDLE
        self._precheck_worker: Optional[_PrecheckWorker] = None
        self._pending_req: Optional[RecoveryRequest] = None
        self._pending_report_dir: Optional[Path] = None
        # S/N обоих дисков на момент старта сессии — пишется в
        # recovery_sessions.jsonl и сверяется при resume (подмена диска
        # на том же /dev-узле не должна пройти незамеченной).
        self._session_serials: dict = {"source_serial": "",
                                       "destination_serial": ""}
        self._last_dst: Optional[str] = None
        self._mount_cache: dict = {}  # dst -> (monotonic_ts, mounted)
        # dst -> (monotonic_ts, is_system); TTL-cached so get_mount_points
        # does not run a subprocess on every destination-list rebuild
        self._sysdisk_cache: dict = {}
        self._pending_mount_dst: Optional[str] = None
        self._mount_seq = 0
        self._mount_timer = QTimer(self)
        self._mount_timer.setSingleShot(True)
        self._mount_timer.setInterval(400)
        self._mount_timer.timeout.connect(self._apply_mount_check)
        self._mount_checked.connect(self._on_mount_result)

        self._build_ui()
        if self._expert_gate is not None:
            self._expert_gate.changed.connect(lambda *_: self._on_tool_changed())
        store.device_added.connect(self._refresh_device_combos)
        store.device_removed.connect(self._refresh_device_combos)
        store.device_updated.connect(self._on_device_updated)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # Manual-mode gate banner
        from ui.views.op_mode_banner import OpModeBanner
        self._mode_banner = OpModeBanner(self._op_mode_mgr)
        self._mode_banner.changed.connect(self._on_op_mode_changed)
        root.addWidget(self._mode_banner)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setSpacing(10)
        scroll.setWidget(content)
        root.addWidget(scroll)

        content_layout.addWidget(self._build_source_step())
        content_layout.addWidget(self._build_dest_step())
        content_layout.addWidget(self._build_confirm_step())
        content_layout.addWidget(self._build_progress_box())
        content_layout.addWidget(self._build_report_box())
        content_layout.addStretch()

        self._refresh_mode_banner()
        self._refresh_device_combos()
        self._update_controls_state()

    def _build_source_step(self) -> QGroupBox:
        box = QGroupBox(_("Шаг 1 из 3 — Что копируем"))
        layout = QVBoxLayout(box)

        src_row = QHBoxLayout()
        src_row.addWidget(QLabel(f"<b>{_('Источник (диск с данными):')}</b>"))
        self._src_combo = QComboBox()
        self._src_combo.setMinimumWidth(220)
        self._src_combo.currentIndexChanged.connect(self._on_source_changed)
        src_row.addWidget(self._src_combo)
        src_row.addStretch()
        layout.addLayout(src_row)

        self._src_info = QLabel("—")
        self._src_info.setStyleSheet(themed("color: #555; font-size: 11px; margin-left: 16px;"))
        layout.addWidget(self._src_info)

        return box

    def _build_dest_step(self) -> QGroupBox:
        box = QGroupBox(_("Шаг 2 из 3 — Куда сохранить"))
        layout = QVBoxLayout(box)
        layout.setSpacing(6)

        # Подпись отдельной строкой: списку нужна вся ширина под длинное название.
        layout.addWidget(QLabel(f"<b>{_('Назначение (другой диск или файл образа):')}</b>"))
        dst_row = QHBoxLayout()
        self._dst_combo = QComboBox()
        self._dst_combo.setMinimumWidth(220)
        self._dst_combo.setEditable(True)
        self._dst_combo.currentIndexChanged.connect(self._on_dest_changed)
        self._dst_combo.editTextChanged.connect(self._on_dest_changed)
        dst_row.addWidget(self._dst_combo, 1)
        layout.addLayout(dst_row)

        self._dst_info = QLabel("—")
        self._dst_info.setStyleSheet(themed("color: #555; font-size: 11px; margin-left: 16px;"))
        layout.addWidget(self._dst_info)

        tool_row = QHBoxLayout()
        tool_row.addWidget(QLabel(f"<b>{_('Инструмент:')}</b>"))
        self._tool_combo = QComboBox()
        self._tool_combo.addItem("ddrescue", RecoveryTool.DDRESCUE.value)
        self._tool_combo.addItem(_("OpenSuperClone (экспериментально)"), RecoveryTool.OPENSUPERCLONE.value)
        self._tool_combo.currentIndexChanged.connect(self._on_tool_changed)
        tool_row.addWidget(self._tool_combo)
        tool_row.addStretch()
        layout.addLayout(tool_row)

        self._tool_note = QLabel("")
        self._tool_note.setWordWrap(True)
        self._tool_note.setStyleSheet(themed(
            "font-size: 11px; color: #2c3e50; background: #f4f6f7;"
            " border: 1px solid #d5dbdb; border-radius: 4px; padding: 6px;"
        ))
        layout.addWidget(self._tool_note)

        row = QHBoxLayout()
        row.addWidget(QLabel(f"<b>{_('Профиль:')}</b>"))
        self._profile_combo = QComboBox()
        for profile in get_all_profiles():
            info = get_profile_info(profile)
            self._profile_combo.addItem(info.display_name, profile.value)
        # Default: Balanced
        self._profile_combo.setCurrentIndex(1)
        self._profile_combo.currentIndexChanged.connect(self._on_profile_changed)
        row.addWidget(self._profile_combo)
        row.addStretch()
        layout.addLayout(row)

        self._profile_tradeoff = QLabel()
        self._profile_tradeoff.setWordWrap(True)
        self._profile_tradeoff.setStyleSheet(themed(
            "font-size: 11px; color: #2c3e50; background: #eaf4fb;"
            " border: 1px solid #aed6f1; border-radius: 4px; padding: 6px;"
        ))
        layout.addWidget(self._profile_tradeoff)

        retr_row = QHBoxLayout()
        retr_row.addWidget(QLabel(f"<b>{_('Повторных попыток:')}</b>"))
        self._retries_spin = QSpinBox()
        self._retries_spin.setRange(-1, 10)
        self._retries_spin.setSpecialValueText(_("авто (по профилю)"))
        self._retries_spin.setValue(-1)
        self._retries_spin.setToolTip(
            _("Сколько раз перечитывать нечитаемый сектор. "
              "«авто» — по выбранному профилю (safe=0, balanced=3, deep=10).")
        )
        retr_row.addWidget(self._retries_spin)
        retr_row.addStretch()
        layout.addLayout(retr_row)

        self._on_tool_changed()
        self._on_profile_changed()  # populate tradeoff label
        return box

    def _build_confirm_step(self) -> QGroupBox:
        box = QGroupBox(_("Шаг 3 из 3 — Подтверждение и запуск"))
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        warn = QLabel(
            _("⚠  <b>ВНИМАНИЕ — ДЕСТРУКТИВНАЯ ОПЕРАЦИЯ</b><br>"
            "Источник может деградировать или полностью отказать в процессе копирования.<br>"
            "Операция доступна только в <b>Ручном режиме</b> и требует подтверждения.")
        )
        warn.setWordWrap(True)
        warn.setStyleSheet(themed(
            "color: #7d6608; font-size: 12px; background: #fef9e7;"
            " border: 2px solid #f39c12; border-radius: 6px; padding: 6px;"
        ))
        layout.addWidget(warn)

        self._dst_destroy_label = QLabel("")
        self._dst_destroy_label.setWordWrap(True)
        self._dst_destroy_label.setStyleSheet(themed(
            "color: #7b241c; font-size: 12px; font-weight: bold; background: #fdedec;"
            " border: 1px solid #e6b0aa; border-radius: 4px; padding: 6px;"
        ))
        self._dst_destroy_label.setVisible(False)
        layout.addWidget(self._dst_destroy_label)

        # QCheckBox сам не переносит строки, а фраза шире окна 900 px.
        self._chk_risk = QCheckBox(textwrap.fill(
            _("Я понимаю, что источник может деградировать, а данные на назначении будут уничтожены"),
            70))
        self._chk_risk.stateChanged.connect(self._update_controls_state)
        layout.addWidget(self._chk_risk)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel(f"{_('Введите слово')} <b>RECOVER</b>:"))
        self._recover_input = QLineEdit()
        self._recover_input.setPlaceholderText("RECOVER")
        self._recover_input.setMaximumWidth(160)
        self._recover_input.textChanged.connect(self._update_controls_state)
        row2.addWidget(self._recover_input)
        row2.addStretch()
        layout.addLayout(row2)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel(f"{_('Введите серийный номер')} <b>{_('источника')}</b>:"))
        self._serial_input = QLineEdit()
        self._serial_input.setPlaceholderText(_("Серийный номер источника"))
        self._serial_input.setMaximumWidth(240)
        self._serial_input.textChanged.connect(self._update_controls_state)
        row3.addWidget(self._serial_input)
        row3.addStretch()
        layout.addLayout(row3)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self._btn_start = QPushButton(f"▶  {_('Старт')}")
        self._btn_start.setStyleSheet(primary_button_qss("#27ae60", "#2ecc71"))
        self._btn_start.clicked.connect(self._on_start)
        btn_row.addWidget(self._btn_start)

        self._btn_pause = QPushButton(f"⏸  {_('Пауза')}")
        self._btn_pause.setStyleSheet(primary_button_qss("#f39c12", "#f1c40f"))
        self._btn_pause.clicked.connect(self._on_pause)
        btn_row.addWidget(self._btn_pause)

        self._btn_resume = QPushButton(f"▶▶  {_('Продолжить')}")
        self._btn_resume.setStyleSheet(primary_button_qss("#2980b9", "#3498db"))
        self._btn_resume.clicked.connect(self._on_resume)
        btn_row.addWidget(self._btn_resume)

        self._btn_stop = QPushButton(f"⏹  {_('Стоп')}")
        self._btn_stop.setStyleSheet(primary_button_qss("#e74c3c", "#c0392b"))
        self._btn_stop.clicked.connect(self._on_stop)
        btn_row.addWidget(self._btn_stop)

        btn_row.addStretch()
        layout.addLayout(btn_row)

        return box

    def _build_progress_box(self) -> QGroupBox:
        box = QGroupBox(_("Прогресс"))
        layout = QVBoxLayout(box)
        layout.setSpacing(6)

        self._phase_label = QLabel(f"{_('Фаза')}: —")
        self._phase_label.setStyleSheet(themed("font-weight: bold; font-size: 13px;"))
        layout.addWidget(self._phase_label)

        self._progress_bar = QProgressBar()
        self._progress_bar.setRange(0, 1000)
        self._progress_bar.setValue(0)
        self._progress_bar.setFormat("%v‰")
        layout.addWidget(self._progress_bar)

        stats_row = QHBoxLayout()
        self._lbl_rescued = self._stat_label(f"{_('Восстановлено')}: —")
        self._lbl_rate = self._stat_label(f"{_('Скорость')}: —")
        self._lbl_bad = self._stat_label(f"{_('Плохих секторов')}: —")
        self._lbl_errors = self._stat_label(f"{_('Ошибок чтения')}: —")
        self._lbl_eta = self._stat_label(f"{_('Осталось')}: —")
        for lbl in (self._lbl_rescued, self._lbl_rate, self._lbl_bad,
                    self._lbl_errors, self._lbl_eta):
            stats_row.addWidget(lbl)
        layout.addLayout(stats_row)

        return box

    def _build_report_box(self) -> QGroupBox:
        box = QGroupBox(_("Итоговый отчёт"))
        layout = QVBoxLayout(box)
        self._report_text = QTextEdit()
        self._report_text.setReadOnly(True)
        self._report_text.setMaximumHeight(120)
        self._report_text.setPlaceholderText(_("Отчёт появится после завершения операции."))
        layout.addWidget(self._report_text)
        return box

    @staticmethod
    def _stat_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setStyleSheet(themed("font-size: 11px; color: #555;"))
        return lbl

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def _session_open(self) -> bool:
        """Сессия копирования открыта: идёт precheck или сама копия
        (в т.ч. paused — воркер продолжает писать именно выбранную пару)."""
        return (
            self._pending_req is not None
            or self._current_state not in (
                RecoveryState.IDLE, RecoveryState.COMPLETED,
                RecoveryState.FAILED)
        )

    def set_device(self, path: str) -> None:
        """Pre-select source device (called from main window / tray)."""
        if self._session_open():
            # При живой сессии экран показывает ЕЁ пару устройств —
            # перенацеливание источника под идущим воркером меняло бы
            # отображаемый выбор, пока процесс пишет старую пару.
            logger.info(
                "SafeCopyView.set_device(%s) ignored — session open", path)
            return
        self._current_source = path
        for i in range(self._src_combo.count()):
            if self._src_combo.itemData(i) == path:
                self._src_combo.setCurrentIndex(i)
                break
        self._refresh_mode_banner()

    # ------------------------------------------------------------------
    # Device combo management
    # ------------------------------------------------------------------

    def _is_expert(self) -> bool:
        return self._expert_gate.enabled if self._expert_gate is not None else True

    def _on_tool_changed(self, _unused=None) -> None:
        val = self._tool_combo.currentData() if hasattr(self, "_tool_combo") else RecoveryTool.DDRESCUE.value
        expert = self._is_expert()
        if val == RecoveryTool.OPENSUPERCLONE.value:
            self._profile_combo.setEnabled(False)
            self._retries_spin.setEnabled(False)
            note = (
                _("OpenSuperClone: минимальная интеграция v1. Используется однопроходный режим; "
                  "ddrescue-профили (safe/balanced/deep) не применяются.")
                if expert else
                _("Альтернативный инструмент копирования: работает в простом однопроходном режиме.")
            )
        else:
            self._profile_combo.setEnabled(True)
            self._retries_spin.setEnabled(True)
            note = (
                _("ddrescue: используется профиль восстановления (safe/balanced/deep) "
                  "с mapfile и пошаговыми фазами.")
                if expert else
                _("Стандартный инструмент: копирует данные, пропуская повреждённые участки, "
                  "и может продолжать с места остановки.")
            )
        self._tool_note.setText(note)

    def _on_profile_changed(self, _unused=None) -> None:
        val = self._profile_combo.currentData()
        if val is None:
            return
        try:
            info = get_profile_info(RecoveryProfile(val))
            self._profile_tradeoff.setText(
                f"<b>{info.display_name}</b>: {_(info.description)}\n{_(info.tradeoff)}"
            )
        except Exception:
            self._profile_tradeoff.setText("")

    def _refresh_device_combos(self, _unused=None) -> None:
        src_current = self._src_combo.currentData()
        dst_current = self._dst_target()

        self._src_combo.blockSignals(True)
        self._src_combo.clear()
        for snap in self._store.all_devices():
            label = f"{snap.model} ({snap.path})" if snap.model else snap.path
            self._src_combo.addItem(label, snap.path)
        if src_current:
            for i in range(self._src_combo.count()):
                if self._src_combo.itemData(i) == src_current:
                    self._src_combo.setCurrentIndex(i)
                    break
        self._src_combo.blockSignals(False)

        self._repopulate_dst_combo(keep=dst_current)
        self._on_source_changed()
        self._on_dest_changed()

    _SYSDISK_TTL_S = 30.0

    def _is_system_disk(self, path: str) -> bool:
        """True when *path* (or its partitions) holds a system mountpoint."""
        cached = self._sysdisk_cache.get(path)
        if cached is not None and (time.monotonic() - cached[0]) < self._SYSDISK_TTL_S:
            return cached[1]
        try:
            entries = get_mount_points(path)
            is_sys = any(e.is_system for e in entries)
        except Exception:  # noqa: BLE001 - unknown is not "system"
            is_sys = False
        self._sysdisk_cache[path] = (time.monotonic(), is_sys)
        return is_sys

    @staticmethod
    def _fmt_size(num_bytes: int) -> str:
        if num_bytes >= 1e12:
            return f"{num_bytes / 1e12:.1f} TB"
        if num_bytes >= 1e9:
            return f"{num_bytes / 1e9:.1f} GB"
        if num_bytes >= 1e6:
            return f"{num_bytes / 1e6:.1f} MB"
        return f"{num_bytes} B"

    def _dst_unavailable_reason(self, dst_path: str, src_path: Optional[str] = None) -> str:
        """Reason a destination cannot be used, or "" when it is usable (W3.4).

        Covers: источник, системный диск (MountEntry.is_system),
        диск меньше источника (capacity_bytes из DeviceSnapshot).
        """
        if not dst_path or not dst_path.startswith("/dev/"):
            return ""
        src = src_path if src_path is not None else self._src_combo.currentData()
        if dst_path == src:
            return _("это источник — нельзя")
        snap = self._store.device(dst_path)
        if snap is None:
            return ""
        if self._is_system_disk(dst_path):
            return _("системный диск — нельзя")
        src_snap = self._store.device(src) if src else None
        if (
            snap.capacity_bytes
            and src_snap is not None
            and src_snap.capacity_bytes
            and snap.capacity_bytes < src_snap.capacity_bytes
        ):
            return _("мало места: нужно {size}").format(
                size=self._fmt_size(src_snap.capacity_bytes)
            )
        return ""

    def _repopulate_dst_combo(self, keep=None) -> None:
        """Rebuild destination list, excluding the selected source device (U8).

        Unusable destinations stay listed but disabled with a reason appended
        (s09_copy_wizard.png): системный диск, диск меньше источника.
        """
        src = self._src_combo.currentData()
        if keep is None:
            keep = self._dst_target()
        self._dst_combo.blockSignals(True)
        self._dst_combo.clear()
        for snap in self._store.all_devices():
            if snap.path == src:
                continue  # source disk can never be the destination
            label = f"{snap.model} ({snap.path})" if snap.model else snap.path
            reason = self._dst_unavailable_reason(snap.path, src)
            if reason:
                label = f"{label} · {reason}"
            self._dst_combo.addItem(label, snap.path)
            if reason:
                idx = self._dst_combo.count() - 1
                item = self._dst_combo.model().item(idx)
                if item is not None:
                    item.setEnabled(False)
        if keep:
            restored = False
            for i in range(self._dst_combo.count()):
                if self._dst_combo.itemData(i) == keep:
                    self._dst_combo.setCurrentIndex(i)
                    restored = True
                    break
            if not restored and keep != src:
                # manually typed file/image path — preserve it
                self._dst_combo.setEditText(keep)
        self._dst_combo.blockSignals(False)

    def _on_source_changed(self, _unused=None) -> None:
        path = self._src_combo.currentData()
        snap = self._store.device(path) if path else None
        self._src_info.setText(self._device_info_text(snap))
        # Pre-fill serial confirmation field
        if snap and snap.serial:
            self._serial_input.setPlaceholderText(_("Ожидается: {t}").format(t=snap.serial))
        # Source can never be the destination (U8)
        self._repopulate_dst_combo()
        self._on_dest_changed()

    def _dst_target(self) -> str:
        """Actual destination: item data when the text matches an item, else typed text."""
        idx = self._dst_combo.currentIndex()
        text = self._dst_combo.currentText()
        if idx >= 0 and self._dst_combo.itemText(idx) == text:
            data = self._dst_combo.itemData(idx)
            if data:
                return data
        return text.strip()

    def _on_dest_changed(self, _unused=None) -> None:
        path = self._dst_target()
        if self._last_dst is not None and path != self._last_dst:
            # Destination actually changed — stale confirmations are unsafe.
            self._chk_risk.setChecked(False)
            self._recover_input.clear()
            self._serial_input.clear()
        self._last_dst = path or None
        snap = self._store.device(path) if path and path.startswith("/dev/") else None
        if path and path == self._src_combo.currentData():
            self._dst_info.setText(f"⛔ {_('Источник и назначение совпадают')}")
        elif path and (reason := self._dst_unavailable_reason(path)):
            self._dst_info.setText(f"⛔ {reason}")
        else:
            self._dst_info.setText(self._device_info_text(snap))
        self._refresh_destroy_label()
        self._update_controls_state()

    def _refresh_destroy_label(self) -> None:
        """'Что будет уничтожено' — explicit consequence text for step 3 (U8)."""
        dst = self._dst_target()
        if not dst:
            self._dst_destroy_label.setVisible(False)
            self._mount_timer.stop()
            self._pending_mount_dst = None
            return
        if not dst.startswith("/dev/"):
            self._dst_destroy_label.setText(
                f"💾 {_('Образ будет записан в файл:')} {dst} — "
                f"{_('данные на дисках не изменятся.')}"
            )
            self._dst_destroy_label.setVisible(True)
            self._mount_timer.stop()
            self._pending_mount_dst = None
            return
        snap = self._store.device(dst)
        name = self._device_info_text(snap) if snap else dst
        text = f"⛔ {_('Все данные на диске назначения будут безвозвратно уничтожены:')} {name}"
        cached = self._mount_cache.get(dst)
        fresh = cached is not None and (time.monotonic() - cached[0]) < 30
        if fresh and cached[1] is True:
            text += f"<br>{_('На диске есть смонтированные разделы — отмонтируйте их сначала.')}"
        elif fresh and cached[1] is None:
            text += f"<br>{_('Не удалось проверить, смонтирован ли диск.')}"
        self._dst_destroy_label.setText(text)
        self._dst_destroy_label.setVisible(True)
        if not fresh:
            self._pending_mount_dst = dst
            self._mount_timer.start(400)
        elif self._current_state in (
            RecoveryState.IDLE, RecoveryState.COMPLETED, RecoveryState.FAILED
        ) and self.isVisible():
            # periodic revalidation only while the user is actually
            # looking at an idle wizard — not in background, not during
            # a running copy session
            self._pending_mount_dst = dst
            self._mount_timer.start(30000)

    def _apply_mount_check(self) -> None:
        dst = self._pending_mount_dst
        if not dst:
            return
        self._pending_mount_dst = None
        self._mount_seq += 1
        seq = self._mount_seq

        def _check() -> None:
            try:
                from core.mount_guard import is_device_mounted
                mounted: Optional[bool] = bool(is_device_mounted(dst))
            except Exception:
                mounted = None  # unknown — do not claim "not mounted"
            self._mount_checked.emit(seq, dst, mounted)

        threading.Thread(target=_check, daemon=True).start()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt API
        # No point polling mount state for a view nobody sees.
        self._mount_timer.stop()
        self._pending_mount_dst = None
        super().hideEvent(event)

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        # Resume mount revalidation paused by hideEvent — only in a
        # terminal state (IDLE/FAILED/COMPLETED can start a copy);
        # nothing is polled while a session is actually running.
        if self._current_state in (
            RecoveryState.IDLE, RecoveryState.COMPLETED, RecoveryState.FAILED
        ):
            self._refresh_destroy_label()

    def _on_mount_result(self, seq: int, dst: str, mounted) -> None:
        if seq != self._mount_seq:
            return  # superseded by a newer check
        self._mount_cache[dst] = (time.monotonic(), mounted)
        # discard stale result if the user picked another destination
        if dst == self._dst_target():
            self._refresh_destroy_label()

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        self._refresh_device_combos()

    @staticmethod
    def _device_info_text(snap: Optional[DeviceSnapshot]) -> str:
        if snap is None:
            return "—"
        parts = []
        if snap.model:
            parts.append(snap.model)
        if snap.serial:
            parts.append(f"S/N: {snap.serial}")
        if snap.capacity_bytes:
            parts.append(f"{snap.capacity_bytes / 1e9:.1f} GB")
        if snap.health_status:
            parts.append(_("Состояние: {t}").format(t=health_label(snap.health_status)))
        return "  ·  ".join(parts) if parts else "—"

    # ------------------------------------------------------------------
    # Mode banner
    # ------------------------------------------------------------------

    def _on_op_mode_changed(self) -> None:
        self._refresh_mode_banner()
        self.op_mode_changed.emit()

    def _refresh_mode_banner(self) -> None:
        self._mode_banner.set_state(
            self._is_manual_mode(),
            _("⚠  Ручной режим активен — деструктивные операции разрешены"),
            _("🔒  Авто-режим — копирование данных недоступно."),
        )
        self._update_controls_state()

    def _is_manual_mode(self) -> bool:
        # If manual_mode_only is disabled in config, allow without mode check
        if self._app_cfg is not None and not self._app_cfg.manual_mode_only:
            return True
        if self._op_mode_mgr is None:
            return False
        try:
            from core.op_mode import OpMode
            return self._op_mode_mgr.mode is OpMode.MANUAL
        except Exception:
            return False

    # ------------------------------------------------------------------
    # Confirmation gate
    # ------------------------------------------------------------------

    def _confirmation_valid(self) -> bool:
        # If triple_confirmation is disabled in config, only require checkbox
        triple = self._app_cfg.triple_confirmation if self._app_cfg is not None else True
        if not self._chk_risk.isChecked():
            return False
        if triple:
            if self._recover_input.text().strip() != "RECOVER":
                return False
            src_path = self._src_combo.currentData()
            snap = self._store.device(src_path) if src_path else None
            expected_serial = snap.serial if snap else ""
            entered = self._serial_input.text().strip()
            if expected_serial and entered != expected_serial:
                return False
        return True

    def _update_controls_state(self, _unused=None) -> None:
        is_manual = self._is_manual_mode()
        is_idle = self._current_state in (RecoveryState.IDLE, RecoveryState.FAILED,
                                          RecoveryState.COMPLETED)
        is_running = self._current_state in (RecoveryState.FAST_COPY,
                                             RecoveryState.REVERSE_COPY,
                                             RecoveryState.SCRAPING,
                                             RecoveryState.PRECHECK)
        is_paused = self._current_state is RecoveryState.PAUSED

        src = self._src_combo.currentData()
        dst = self._dst_target()
        can_start = (is_manual and is_idle and self._confirmation_valid()
                     and bool(src) and bool(dst) and src != dst
                     and not self._dst_unavailable_reason(dst, src))

        self._btn_start.setEnabled(can_start)
        self._btn_pause.setEnabled(is_running)
        self._btn_resume.setEnabled(is_paused)
        self._btn_stop.setEnabled(is_running or is_paused)

        # Confirmation widgets: only editable when idle
        for w in (self._chk_risk, self._recover_input, self._serial_input,
                  self._src_combo, self._dst_combo, self._tool_combo):
            w.setEnabled(is_idle and is_manual)
        # Profile selector is disabled for OpenSuperClone and while session is active.
        self._profile_combo.setEnabled(
            is_idle
            and is_manual
            and self._tool_combo.currentData() != RecoveryTool.OPENSUPERCLONE.value
        )

    # ------------------------------------------------------------------
    # Control handlers
    # ------------------------------------------------------------------

    def _on_start(self) -> None:
        if not self._is_manual_mode():
            _warn_q(self, _("Ручной режим не активен"), _("Переключитесь в Ручной режим."))
            return
        if not self._confirmation_valid():
            _warn_q(self, _("Подтверждение"), _("Заполните все поля подтверждения корректно."))
            return

        src = self._src_combo.currentData()
        dst = self._dst_target()
        if not src or not dst:
            _warn_q(self, _("Ошибка"), _("Выберите источник и назначение."))
            return
        if src == dst:
            _crit_q(self, _("Ошибка"), _("Источник и назначение должны быть разными."))
            return

        # Use log_path from config if set, otherwise default
        _default_log_dir = Path.home() / ".local" / "share" / "diskmanager" / "recovery"
        if self._app_cfg is not None and self._app_cfg.log_path:
            report_dir = Path(self._app_cfg.log_path).expanduser()
        else:
            report_dir = _default_log_dir
        ts = str(int(time.time()))
        src_name = src.replace("/", "_").lstrip("_")
        mapfile = report_dir / f"{src_name}_{ts}.map"
        logfile = report_dir / f"{src_name}_{ts}.log"

        selected_profile = self._profile_combo.currentData() or "balanced"
        selected_tool = self._tool_combo.currentData() or RecoveryTool.DDRESCUE.value
        src_snap = self._store.device(src)
        dst_snap = self._store.device(dst) if dst.startswith("/dev/") else None
        self._session_serials = {
            "source_serial": (src_snap.serial or "") if src_snap else "",
            "destination_serial": (dst_snap.serial or "") if dst_snap else "",
        }
        req = RecoveryRequest(
            source_device=src,
            destination_target=dst,
            tool=RecoveryTool(selected_tool),
            mapfile_path=mapfile,
            log_path=logfile,
            profile=selected_profile,
            max_retries=self._retries_spin.value(),
            expected_dst_serial=self._session_serials["destination_serial"],
            expected_src_serial=self._session_serials["source_serial"],
        )
        # Запоминаем выбранный лимит повторов для записи сессии —
        # resume без него молча откатил бы override (-1 → по профилю).
        self._session_max_retries = req.max_retries
        self._session_tool = req.tool.value

        # Run precheck via helper (async — does not block GUI thread)
        self._pending_req = req
        self._pending_report_dir = report_dir
        self._phase_label.setText(f"{_('Фаза')}: {_('Предварительная проверка…')}")
        self._btn_start.setEnabled(False)

        self._precheck_worker = _PrecheckWorker(
            src, dst, tool=selected_tool, helper_path=self._helper_path
        )
        self._precheck_worker.finished.connect(self._on_precheck_done)
        self._precheck_worker.start()

    @pyqtSlot(dict)
    def _on_precheck_done(self, result: dict) -> None:
        """Called from _PrecheckWorker when recovery_precheck_via_helper returns."""
        req = self._pending_req
        report_dir = self._pending_report_dir
        self._pending_req = None
        self._pending_report_dir = None

        if req is None:
            return

        if result.get("error"):
            err = result["error"]
            logger.error("Precheck helper error: %s", err)
            _crit_q(
                self, _("Ошибка precheck"),
                _("Ошибка при выполнении precheck через helper:\n{err}\n\nУбедитесь, что pkexec и helper настроены корректно.").format(err=err),
            )
            self._phase_label.setText(f"{_('Фаза')}: {_('Ошибка precheck')}")
            self._update_controls_state()
            return

        if not result.get("ok"):
            blockers = result.get("blockers") or [result.get("details", "unknown")]
            msg = _("Предварительная проверка не пройдена:") + "\n\n" + "\n".join(
                f"• {translate_blocker(b)}" for b in blockers
            )
            warnings = result.get("warnings") or []
            if warnings:
                msg += f"\n\n{_('Предупреждения:')}\n" + "\n".join(f"• {w}" for w in warnings)
            _crit_q(self, _("Ошибка precheck"), msg)
            self._phase_label.setText(f"{_('Фаза')}: {_('Ошибка precheck')}")
            self._update_controls_state()
            return

        # Precheck видел устройства свежее снапшотов (после окна авторизации
        # pkexec) — уточняем идентификаторы, сохраняемые в запись сессии.
        fresh_src = (result.get("source_serial") or "").strip()
        expected_src = (req.expected_src_serial or "").strip()
        if expected_src and fresh_src and fresh_src != expected_src:
            # Диск на пути ИСТОЧНИКА подменили между выбором и стартом:
            # копия пошла бы с другого устройства, а mapfile применился бы
            # к чужим данным — отказ, как и для назначения.
            logger.warning(
                "SafeCopyView: source swapped during precheck "
                "(expected S/N %r, got %r) — start refused",
                expected_src, fresh_src)
            _crit_q(
                self, _("Диск-источник изменился"),
                _("На пути {dev} теперь другой диск "
                  "(ожидался S/N {exp}, обнаружен {got}).\n\n"
                  "Выберите источник и подтвердите копирование заново."
                  ).format(dev=req.source_device,
                           exp=expected_src, got=fresh_src),
            )
            self._phase_label.setText(f"{_('Фаза')}: {_('Ошибка precheck')}")
            self._update_controls_state()
            return
        if fresh_src:
            self._session_serials["source_serial"] = fresh_src
            if not expected_src:
                import dataclasses
                req = dataclasses.replace(req, expected_src_serial=fresh_src)
        fresh_dst = (result.get("destination_serial") or "").strip()
        expected_dst = (req.expected_dst_serial or "").strip()
        if expected_dst and fresh_dst and fresh_dst != expected_dst:
            # За время async precheck/окна pkexec-авторизации диск на пути
            # назначения ПОДМЕНИЛИ: молчаливая замена expected_dst_serial
            # на свежий обошла бы identity-гард helper'а — копия пошла бы
            # на устройство, которое пользователь не выбирал и не
            # подтверждал. Отказ: требуется повторный выбор/подтверждение.
            logger.warning(
                "SafeCopyView: destination swapped during precheck "
                "(expected S/N %r, got %r) — start refused",
                expected_dst, fresh_dst)
            _crit_q(
                self, _("Диск назначения изменился"),
                _("На пути {dev} теперь другой диск "
                  "(ожидался S/N {exp}, обнаружен {got}).\n\n"
                  "Выберите назначение и подтвердите копирование заново."
                  ).format(dev=req.destination_target,
                           exp=expected_dst, got=fresh_dst),
            )
            self._phase_label.setText(f"{_('Фаза')}: {_('Ошибка precheck')}")
            self._update_controls_state()
            return
        if fresh_dst:
            self._session_serials["destination_serial"] = fresh_dst
            if not expected_dst:
                # Серийника в снапшоте не было — фиксируем свежий из
                # precheck: helper сверит его перед открытием на запись.
                import dataclasses
                req = dataclasses.replace(req, expected_dst_serial=fresh_dst)

        # Precheck passed — launch recovery
        self._manager = RecoveryManager(
            report_dir=report_dir,
            helper_path=self._helper_path,
        )
        self._manager.state_changed.connect(self._on_state_changed)
        self._manager.progress_updated.connect(self._on_progress_updated)
        self._manager.session_finished.connect(self._on_session_finished)
        self._manager.error_occurred.connect(self._on_error)

        self._report_text.clear()
        # Маркер «копия запущена» ДО старта: терминальная запись пишется
        # только из session_finished — если приложение умрёт посреди прогона,
        # без этой записи хаб не увидит незаконченную сессию и не предложит
        # «Продолжить», хотя mapfile существует. При нормальном финале
        # _log_session_to_jsonl дописывает терминальную запись поверх
        # (последняя запись по mapfile выигрывает в _unfinished_sessions).
        self._write_start_record(req)
        self._manager.start(req, is_manual_mode=self._is_manual_mode())

    def _on_pause(self) -> None:
        if self._manager:
            self._manager.pause()

    def _on_resume(self) -> None:
        if self._manager:
            self._manager.resume()

    def _on_stop(self) -> None:
        if self._manager:
            reply = _confirm_q(
                self, _("Остановить recovery?"),
                _("Остановить операцию? Mapfile будет сохранён — возобновление возможно."),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._manager.stop()

    # ------------------------------------------------------------------
    # Manager signal handlers
    # ------------------------------------------------------------------

    @pyqtSlot(object)
    def _on_state_changed(self, state: RecoveryState) -> None:
        prev = self._current_state
        self._current_state = state
        label = _phase_label(state)
        self._phase_label.setText(f"{_('Фаза')}: {label}")
        self._update_controls_state()
        # Mount revalidation is paused during a copy session — resume
        # once the wizard is back to a terminal state.
        if state in (RecoveryState.IDLE, RecoveryState.COMPLETED, RecoveryState.FAILED):
            self._refresh_destroy_label()
        # Флаг «сессия восстановления открыта» — для busy-гейта мастера
        # перезапуска: только состояния, откуда resume может перезапустить
        # процесс (PAUSED) или процесс ещё жив/запускается. FAILED снимает
        # флаг — пути FAILED→IDLE в UI нет, а живой процесс всё равно ловит
        # recovery-process-check (умер без exit_code → «не подтверждено»).
        _open_states = _ACTIVE_PHASES | {
            RecoveryState.PRECHECK, RecoveryState.PAUSED}
        now_open = state in _open_states
        if now_open != (prev in _open_states):
            self.recovery_active_changed.emit(now_open)

    @pyqtSlot(object)
    def _on_progress_updated(self, progress: RecoveryProgress) -> None:
        self._progress_bar.setValue(int(progress.percent * 10))
        self._progress_bar.setFormat(f"{progress.percent:.1f}%")

        def fmt_bytes(b: int) -> str:
            if b >= 1e12:
                return f"{b/1e12:.2f} TB"
            if b >= 1e9:
                return f"{b/1e9:.2f} GB"
            if b >= 1e6:
                return f"{b/1e6:.1f} MB"
            return f"{b} B"

        def fmt_rate(bps: float) -> str:
            if bps >= 1e9:
                return f"{bps/1e9:.1f} GB/s"
            if bps >= 1e6:
                return f"{bps/1e6:.1f} MB/s"
            return f"{bps/1e3:.0f} KB/s"

        self._lbl_rescued.setText(f"{_('Восстановлено')}: {fmt_bytes(progress.rescued_bytes)}")
        self._lbl_rate.setText(f"{_('Скорость')}: {fmt_rate(progress.current_rate_bps)}")
        self._lbl_bad.setText(f"{_('Плохих секторов')}: {fmt_bytes(progress.bad_sector_bytes)}")
        self._lbl_errors.setText(f"{_('Ошибок чтения')}: {progress.read_errors}")
        if progress.remaining_seconds is not None:
            h, rem = divmod(progress.remaining_seconds, 3600)
            m, s = divmod(rem, 60)
            self._lbl_eta.setText(f"{_('Осталось')}: {h:02d}:{m:02d}:{s:02d}")
        else:
            self._lbl_eta.setText(f"{_('Осталось')}: —")

    @pyqtSlot(object)
    def _on_session_finished(self, summary: RecoverySummary) -> None:
        result_icons = {"success": "✅", "partial": "⚠", "failed": "❌"}
        icon = result_icons.get(summary.result, "?")
        result_names = {"success": _("Успешно"), "partial": _("Частично"), "failed": _("Ошибка")}
        lines = [
            f"{icon} {_('Результат')}: {result_names.get(summary.result, summary.result)}",
            f"{_('Восстановлено')}: {summary.rescued_bytes / 1e9:.2f} GB",
            f"{_('Плохих секторов')}: {summary.bad_sector_bytes} {_('байт')}",
            f"{_('Ошибок чтения')}: {summary.read_errors}",
            f"Mapfile: {summary.mapfile_path}",
            f"{_('Рекомендация')}: {summary.recommendation}",
        ]
        self._report_text.setPlainText("\n".join(lines))
        self._current_state = summary.state
        
        # Log session to jsonl file (TODO 13.7)
        self._log_session_to_jsonl(summary)
        self._update_controls_state()

    @pyqtSlot(str)
    def _on_error(self, message: str) -> None:
        self._report_text.append(f"❌ {_('Ошибка')}: {message}")
        logger.error("SafeCopyView: recovery error: %s", message)

    @staticmethod
    def _summary_duration_s(summary: RecoverySummary) -> int:
        """Duration from RecoverySummary started_at/finished_at ISO timestamps."""
        import datetime
        try:
            started = datetime.datetime.fromisoformat(summary.started_at)
            finished = datetime.datetime.fromisoformat(summary.finished_at)
            return max(0, int((finished - started).total_seconds()))
        except (ValueError, TypeError):
            return 0

    def _write_start_record(self, req) -> None:
        """Стартовая запись сессии (result=in_progress) — до запуска копии.

        Терминальная запись появляется только из session_finished; при
        убийстве приложения/перезагрузке посреди прогона без этой записи
        mapfile сиротел бы — хаб не показал бы «Продолжить». Формат тот
        же, что у финальной записи — _unfinished_sessions хаба берёт
        последнюю запись по mapfile.
        """
        import json
        import datetime
        from pathlib import Path

        try:
            record = {
                "timestamp": datetime.datetime.now().isoformat(),
                "source": req.source_device,
                "destination": req.destination_target,
                "source_serial": self._session_serials.get("source_serial", ""),
                "destination_serial": self._session_serials.get(
                    "destination_serial", ""),
                "profile": req.profile,
                "max_retries": req.max_retries,
                "tool": req.tool.value,
                "result": "in_progress",
                "rescued_bytes": 0,
                "mapfile": str(req.mapfile_path),
                "duration_seconds": 0,
                "read_errors": 0,
                "bad_sector_bytes": 0,
                "recommendation": "",
            }
            # Идентичность образа-назначения (если уже существует —
            # например продолжение прерванной копии) для resume-гарды.
            dst = req.destination_target
            if dst and not str(dst).startswith("/dev/"):
                ident = image_identity(str(dst))
                if ident is not None:
                    record["dest_dev"], record["dest_ino"] = ident
            log_dir = Path.home() / ".local/share/diskmanager"
            log_dir.mkdir(parents=True, exist_ok=True)
            with open(log_dir / "recovery_sessions.jsonl", "a",
                      encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to write session start record: %s", e)

    def _log_session_to_jsonl(self, summary: RecoverySummary) -> None:
        """Log recovery session to jsonl file (TODO 13.7)."""
        import json
        import datetime
        from pathlib import Path
        
        try:
            # Create session record with required fields
            session_record = {
                "timestamp": datetime.datetime.now().isoformat(),
                "source": summary.source_device,
                "destination": summary.destination_target,
                "source_serial": self._session_serials.get("source_serial", ""),
                "destination_serial": self._session_serials.get(
                    "destination_serial", ""),
                "profile": getattr(summary, 'profile', 'unknown'),
                "max_retries": getattr(self, "_session_max_retries", -1),
                "tool": getattr(self, "_session_tool", "")
                        or getattr(summary, "tool", "") or "ddrescue",
                "result": summary.result,
                "rescued_bytes": summary.rescued_bytes,
                "mapfile": summary.mapfile_path,
                "duration_seconds": self._summary_duration_s(summary),
                "read_errors": summary.read_errors,
                "bad_sector_bytes": summary.bad_sector_bytes,
                "recommendation": summary.recommendation
            }
            dst = summary.destination_target
            if dst and not str(dst).startswith("/dev/"):
                ident = image_identity(str(dst))
                if ident is not None:
                    session_record["dest_dev"], session_record["dest_ino"] = ident
            
            # Write to jsonl file
            log_dir = Path.home() / ".local/share/diskmanager"
            log_dir.mkdir(parents=True, exist_ok=True)
            log_file = log_dir / "recovery_sessions.jsonl"
            
            with open(log_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(session_record) + "\n")
                
            logger.info("SafeCopy session logged to %s", log_file)
            if summary.result != "in_progress":
                from core.check_recorder import record_check
                record_check(
                    summary.source_device, "recovery",
                    _recovery_check_result(summary.result),
                    {"rescued_bytes": summary.rescued_bytes,
                     "read_errors": summary.read_errors,
                     "bad_sector_bytes": summary.bad_sector_bytes,
                     "duration_seconds": session_record["duration_seconds"]})
            
        except Exception as e:
            logger.exception("Failed to log recovery session to jsonl: %s", e)
