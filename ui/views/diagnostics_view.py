"""ui/views/diagnostics_view.py — Diagnostics & Information view (read-only).

Shows:
  - Device overview (model, S/N, firmware, type, interface, health)
  - SMART attribute table (id / name / value / worst / threshold / raw / status)
  - Fault event timeline (from DeviceStateStore)
"""

from __future__ import annotations

import datetime
import json
import logging
from pathlib import Path
from typing import Any, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.device_state_store import DeviceSnapshot, DeviceStateStore, FaultEvent
from core.health_gatekeeper import health_label as _health_label
from core.i18n import _
from core.smart_attr_descriptions import get_description
from ui.views.smart_diff_view import SmartDiffView
from ui.theme_helpers import themed, semantic, primary_button_qss, secondary_button_qss
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import critical as _crit_q, information as _info_q

logger = logging.getLogger(__name__)
_CACHE_PATH = Path.home() / ".local" / "share" / "diskmanager" / "diagnostics_last.json"

def _health_colors() -> dict:
    # Resolved per call — palette can change when the theme does.
    return {
        "Good":    (semantic("ok"), semantic("badge_text")),
        "Caution": (semantic("warn"), semantic("badge_text")),
        "Bad":     (semantic("error"), semantic("badge_text")),
        "Failed":  (semantic("error"), semantic("badge_text")),
        "Unknown": (semantic("muted_bg"), semantic("badge_text")),
    }

# SmartThresholds metric key -> plain-language cause (U13).
def _reason_text() -> dict:
    # Resolved per call so a runtime language switch is honoured.
    return {
        "smart_selftest": _("Диск сообщает о внутренней неисправности"),
        "smart_attr_failed": _("Важный показатель здоровья диска вне нормы"),
        "end_to_end_errors": _("Ошибки при передаче данных между диском и компьютером"),
        "reported_uncorrectable": _("Есть ошибки чтения, которые диск не смог исправить"),
        "current_pending_sectors": _("Есть нестабильные сектора — данные могут теряться"),
        "offline_uncorrectable": _("Обнаружены области диска, которые не читаются"),
        "command_timeouts": _("Диск слишком долго не отвечает на команды"),
        "udma_crc_errors": _("Ошибки передачи данных растут — проверьте кабель и порт"),
        "reallocation_events": _("Диск заменяет сбойные участки резервными"),
        "critical_warning": _("Диск сообщает о критическом предупреждении"),
        "temperature": _("Высокая температура: {t} °C"),
        "reallocated_sectors": _("Часть секторов уже заменена резервными"),
        "wear": _("Заметный износ накопителя"),
        "selftest_failed": _("Последний самотест диска завершился ошибкой"),
        "nvme_spare": _("Резервная ёмкость накопителя почти исчерпана"),
        "nvme_media_errors": _("Накопитель зафиксировал ошибки целостности данных"),
        "ata_error_recent": _("Диск недавно записал ошибку в свой журнал"),
        "reading": _("Данные ещё читаются…"),
        "flash_no_smart": _("Для флешек это нормально: они не сообщают о своём здоровье. "
                            "Исправность покажет проверка."),
        "stable_damage": _("На диске много старых повреждений, новых сейчас не появляется"),
        "unverified_damage": _("Есть повреждённые сектора — программа ещё не наблюдала диск, перепроверьте позже"),
    }


def _attr_columns() -> list[str]:
    return [_("ID"), _("Атрибут"), _("Значение"), _("Worst"), _("Порог"), _("Raw"), _("Статус")]

def _fault_columns() -> list[str]:
    return [_("Время"), _("Серьёзность"), _("Категория"), _("Сообщение")]


class DiagnosticsView(QWidget):
    """Read-only diagnostics panel for a single device."""
    deep_recovery_requested = pyqtSignal(str) # device path
    # (action, device): action in {"check", "backup", "help"}
    action_requested = pyqtSignal(str, str)

    def __init__(self, store: DeviceStateStore, app_cfg=None, parent: Optional[QWidget] = None,
                 history_store=None):
        super().__init__(parent)
        self._store = store
        self._app_cfg = app_cfg
        self._current_path: Optional[str] = None
        self._history_store = history_store
        self._cache = self._load_cache()
        self._loader_step = 0
        self._loader_base = ""
        self._loader_timer = QTimer(self)
        self._loader_timer.setInterval(450)
        self._loader_timer.timeout.connect(self._tick_loader)
        self._current_snap: Optional[DeviceSnapshot] = None
        self._verdict_timer = QTimer(self)
        self._verdict_timer.setInterval(30_000)
        self._verdict_timer.timeout.connect(self._re_eval_verdict)
        self._verdict_timer.start()
        self._build_ui()
        self._apply_show_raw_smart()
        store.device_updated.connect(self._on_device_updated)
        store.fault_recorded.connect(self._on_fault_recorded)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)
        # Status row: status label + export button
        status_row = QHBoxLayout()
        self._status_label = QLabel(_("Ожидание данных SMART…"))
        self._status_label.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        status_row.addWidget(self._status_label)
        status_row.addStretch()
        self._btn_export = QPushButton(_("Экспорт диагностики…"))
        self._btn_export.setEnabled(False)
        self._btn_export.setToolTip(_("Сохранить ZIP-архив с данными SMART, историей и прогнозом"))
        self._btn_export.setStyleSheet(primary_button_qss("#2980b9", "#3498db", font_size=11))
        self._btn_export.clicked.connect(self._on_export_bundle)
        status_row.addWidget(self._btn_export)
        root.addLayout(status_row)

        # Tab widget: Диагностика | Изменения
        self._tabs = QTabWidget()
        root.addWidget(self._tabs)

        # --- Tab 0: Diagnostics (original content) ---
        diag_widget = QWidget()
        diag_layout = QVBoxLayout(diag_widget)
        diag_layout.setContentsMargins(0, 4, 0, 0)
        diag_layout.setSpacing(8)

        splitter = QSplitter(Qt.Orientation.Vertical)
        diag_layout.addWidget(splitter)

        # Top: overview + SMART table
        self._overview_group = self._build_overview_group()
        splitter.addWidget(self._overview_group)

        self._smart_group = self._build_smart_table_group()
        splitter.addWidget(self._smart_group)

        # Middle-bottom: Hardware logs
        self._hw_logs_group = self._build_hardware_logs_group()
        self._hw_logs_group.setVisible(False)
        splitter.addWidget(self._hw_logs_group)

        # Bottom: fault timeline
        splitter.addWidget(self._build_fault_timeline_group())
        splitter.setSizes([160, 220, 220])

        self._tabs.addTab(diag_widget, _("Диагностика"))

        # --- Tab 1: SMART Diff (TODO 10.2) ---
        self._diff_view = SmartDiffView()
        if self._history_store is not None:
            self._diff_view.set_history_store(self._history_store)
        self._tabs.addTab(self._diff_view, _("Изменения"))
        self._tabs.currentChanged.connect(self._on_tab_changed)

    def _build_overview_group(self) -> QGroupBox:
        box = QGroupBox(_("Обзор устройства"))
        layout = QVBoxLayout(box)
        layout.setSpacing(4)

        self._overview_health = QLabel("—")
        self._overview_health.setFixedHeight(32)
        self._overview_health.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._overview_health.setStyleSheet(themed(
            "font-size: 15px; font-weight: bold; border-radius: 4px; padding: 4px 12px;"
        ))
        layout.addWidget(self._overview_health)

        verdict_row = QHBoxLayout()
        self._verdict_reason = QLabel("")
        self._verdict_reason.setWordWrap(True)
        self._verdict_reason.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        verdict_row.addWidget(self._verdict_reason, stretch=1)
        self._btn_verdict_check = QPushButton(_("Комплексная проверка"))
        self._btn_verdict_check.setStyleSheet(secondary_button_qss(font_size=11))
        self._btn_verdict_check.clicked.connect(
            lambda: self.action_requested.emit(
                "full_check", self._current_path or "")
        )
        self._btn_verdict_check.hide()
        verdict_row.addWidget(self._btn_verdict_check)
        self._btn_verdict = QPushButton("")
        self._btn_verdict.setStyleSheet(primary_button_qss("#2980b9", "#3498db", font_size=11))
        self._btn_verdict.clicked.connect(
            lambda: self.action_requested.emit(
                self._verdict_action, self._current_path or "")
        )
        verdict_row.addWidget(self._btn_verdict)
        layout.addLayout(verdict_row)
        self._verdict_row = verdict_row
        self._verdict_swapped = False
        self._verdict_action = "check"

        grid_widget = QWidget()
        grid_layout = QHBoxLayout(grid_widget)
        grid_layout.setContentsMargins(0, 0, 0, 0)

        self._overview_labels: dict[str, QLabel] = {}
        fields = [
            (_("Модель"),       "model"),
            (_("Серийный №"),   "serial"),
            (_("Прошивка"),     "firmware"),
            (_("Тип"),          "device_type"),
            (_("Интерфейс"),    "transport"),
            (_("Ёмкость"),      "capacity"),
            (_("Температура"),  "temperature"),
            (_("Часов работы"), "poh"),
        ]
        left_col = QVBoxLayout()
        right_col = QVBoxLayout()
        for i, (label, key) in enumerate(fields):
            row = QHBoxLayout()
            lbl_key = QLabel(f"<b>{label}:</b>")
            lbl_key.setMinimumWidth(120)
            lbl_val = QLabel("—")
            lbl_val.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            row.addWidget(lbl_key)
            row.addWidget(lbl_val)
            row.addStretch()
            self._overview_labels[key] = lbl_val
            if i % 2 == 0:
                left_col.addLayout(row)
            else:
                right_col.addLayout(row)

        grid_layout.addLayout(left_col)
        grid_layout.addLayout(right_col)
        layout.addWidget(grid_widget)
        return box

    def _build_smart_table_group(self) -> QGroupBox:
        box = QGroupBox(_("SMART атрибуты"))
        outer = QHBoxLayout(box)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(0)

        # Описание под таблицей: сбоку оно сжимало колонку «Атрибут» до 41 px.
        self._smart_splitter = QSplitter(Qt.Orientation.Vertical)

        # --- Left: SMART table ---
        cols = _attr_columns()
        self._smart_table = QTableWidget(0, len(cols))
        self._smart_table.setHorizontalHeaderLabels(cols)
        self._smart_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._smart_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._smart_table.setAlternatingRowColors(True)
        self._smart_table.verticalHeader().setVisible(False)
        self._smart_table.setMinimumHeight(180)

        # Fixed uniform column widths — same for every disk, never auto-resize
        hdr = self._smart_table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)   # ID
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # Атрибут
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)   # Значение
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)   # Worst
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)   # Порог
        hdr.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)   # Raw
        hdr.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)   # Статус
        # Не уже перевода заголовка: «Threshold» длиннее «Порог»
        for col, width in {0: 52, 2: 68, 3: 58, 4: 58, 5: 88, 6: 62}.items():
            self._smart_table.setColumnWidth(col, max(width, hdr.sectionSizeHint(col)))

        self._smart_table.currentCellChanged.connect(
            lambda cur_row, _cc, _pr, _pc: self._on_smart_row_selected(cur_row)
        )
        self._smart_splitter.addWidget(self._smart_table)

        # --- Right: description panel ---
        desc_widget = QWidget()
        desc_layout = QVBoxLayout(desc_widget)
        desc_layout.setContentsMargins(6, 0, 0, 0)
        desc_layout.setSpacing(4)

        desc_title = QLabel(_("Описание атрибута"))
        desc_title.setStyleSheet(themed(
            "font-size: 11px; font-weight: bold; color: #2c3e50; padding: 2px 0;"
        ))
        desc_layout.addWidget(desc_title)

        self._attr_desc_box = QTextEdit()
        self._attr_desc_box.setReadOnly(True)
        self._attr_desc_box.setPlaceholderText(_("← Выберите атрибут для описания").strip("←→ "))
        self._attr_desc_box.setStyleSheet(themed(
            "QTextEdit {"
            "  font-size: 11px; border: 1px solid #dce0e5;"
            "  border-radius: 4px; background: #f9fafb; color: #2c3e50;"
            "  padding: 6px;"
            "}"
        ))
        self._attr_desc_box.setAcceptRichText(True)
        desc_layout.addWidget(self._attr_desc_box)

        self._smart_splitter.addWidget(desc_widget)
        self._smart_splitter.setSizes([300, 120])
        self._smart_splitter.setHandleWidth(4)

        outer.addWidget(self._smart_splitter)
        return box

    def _apply_show_raw_smart(self) -> None:
        """Show or hide the Raw column (index 5) based on show_raw_smart config."""
        show_raw = True
        if self._app_cfg is not None:
            try:
                show_raw = self._app_cfg.show_raw_smart
            except Exception as _exc:
                logger.debug("_apply_show_raw_smart: %s", _exc)
        # Column 5 is "Raw"
        self._smart_table.setColumnHidden(5, not show_raw)

    def _build_fault_timeline_group(self) -> QGroupBox:
        box = QGroupBox(_("Журнал событий / ошибок"))
        layout = QVBoxLayout(box)
        fcols = _fault_columns()
        self._fault_table = QTableWidget(0, len(fcols))
        self._fault_table.setHorizontalHeaderLabels(fcols)
        self._fault_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._fault_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._fault_table.setAlternatingRowColors(True)
        self._fault_table.horizontalHeader().setStretchLastSection(True)
        self._fault_table.verticalHeader().setVisible(False)
        layout.addWidget(self._fault_table)
        return box

    def _build_hardware_logs_group(self) -> QGroupBox:
        box = QGroupBox(_("Аппаратные логи (Hardware Fault Dashboard)"))
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        desc = QLabel(_("Запрос низкоуровневых логов ошибок напрямую с контроллера диска."))
        desc.setStyleSheet(themed("font-size: 11px; color: #555;"))
        layout.addWidget(desc)

        btn_row = QHBoxLayout()
        self._btn_sg_logs = QPushButton(f"📋  {_('Raw SCSI Logs (sg_logs)')}")
        self._btn_nvme_logs = QPushButton(f"📋  {_('Raw NVMe Logs')}")

        for btn in [self._btn_sg_logs, self._btn_nvme_logs]:
            btn.setStyleSheet(secondary_button_qss())
            btn_row.addWidget(btn)

        self._btn_sg_logs.clicked.connect(self._fetch_sg_logs)
        self._btn_nvme_logs.clicked.connect(self._fetch_nvme_logs)

        layout.addLayout(btn_row)

        self._hw_logs_text = QTextEdit()
        self._hw_logs_text.setReadOnly(True)
        self._hw_logs_text.setPlaceholderText(_("Здесь будут показаны сырые логи аппаратных ошибок."))
        self._hw_logs_text.setStyleSheet(themed("font-family: monospace; font-size: 11px;"))
        layout.addWidget(self._hw_logs_text)

        self._btn_cta_reset = QPushButton(f"⚡  {_('ВЫПОЛНИТЬ АППАРАТНЫЙ СБРОС (DEEP RECOVERY)')}")
        self._btn_cta_reset.setStyleSheet(primary_button_qss("#c0392b", "#e74c3c"))
        self._btn_cta_reset.clicked.connect(lambda: self.deep_recovery_requested.emit(self._current_path))
        layout.addWidget(self._btn_cta_reset)

        return box

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store) -> None:
        """Inject HistoryStore after construction (called from main_window)."""
        self._history_store = store
        self._diff_view.set_history_store(store)

    def _on_tab_changed(self, index: int) -> None:
        if index == 1 and self._current_path:
            self._diff_view.refresh()

    def set_device(self, path: str) -> None:
        self._current_path = path
        snap = self._store.device(path)
        if snap:
            self._refresh_overview(snap, from_cache=snap.from_cache)
            self._refresh_smart_table(snap)
            self._status_label.setText(
                _("Показаны актуальные данные SMART: {t}").format(
                    t=datetime.datetime.now().strftime("%H:%M:%S")
                )
            )
            self._loader_timer.stop()
            self._update_fault_dashboard_state(snap)
        else:
            cached = self._snapshot_from_cache(path)
            if cached is not None:
                self._refresh_overview(cached, from_cache=True)
                self._refresh_smart_table(cached)
                self._status_label.setText(
                    _("Показаны сохранённые данные; обновление SMART в процессе")
                )
                self._update_fault_dashboard_state(cached)
            else:
                self._clear_view()
                self._start_loader(_("Ожидание первых данных SMART"))
        self._refresh_fault_table()
        self._update_hardware_log_buttons()
        self._diff_view.set_device(path)
        self._btn_export.setEnabled(True)

    def _update_hardware_log_buttons(self) -> None:
        has_device = bool(self._current_path)
        is_nvme = has_device and "nvme" in self._current_path
        self._btn_sg_logs.setEnabled(has_device and not is_nvme)
        self._btn_nvme_logs.setEnabled(has_device and is_nvme)

    def _update_fault_dashboard_state(self, snap: Any) -> None:
        """Toggle between SMART table and Hardware Fault Dashboard."""
        fault_report = None
        if hasattr(snap, "get_hardware_fault"): # If it's a DeviceSnapshot object
             fault_report = snap.get_hardware_fault()
        elif isinstance(snap, dict):
             fault_report = snap.get("hardware_fault")

        has_hw_fault = bool(fault_report)
        
        self._hw_logs_group.setVisible(has_hw_fault)
        self._smart_group.setVisible(not has_hw_fault)
        
        if has_hw_fault:
            summary = fault_report.get("summary", _("Обнаружена аппаратная блокировка I/O."))
            self._status_label.setText(f"🔴 {summary}")
            self._status_label.setStyleSheet(themed("font-size: 12px; font-weight: bold; color: #c0392b; background: #f9ebea; padding: 4px; border-radius: 4px;"))
            
            # Auto-fill logs text from passive fault report if empty
            if not self._hw_logs_text.toPlainText().strip():
                hw_logs = fault_report.get("hw_logs")
                if hw_logs:
                    self._hw_logs_text.setText(hw_logs)
        else:
            self._status_label.setStyleSheet(themed("font-size: 11px; color: #7f8c8d; background: transparent;"))

    # ------------------------------------------------------------------
    # Store signal handlers
    # ------------------------------------------------------------------

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path != self._current_path:
            return
        self._refresh_overview(snap)
        self._refresh_smart_table(snap)
        self._save_snapshot_cache(snap)
        self._update_fault_dashboard_state(snap)
        self._status_label.setText(
            _("Показаны актуальные данные SMART: {t}").format(
                t=datetime.datetime.now().strftime("%H:%M:%S")
            )
        )
        self._loader_timer.stop()
        if self._tabs.currentIndex() == 1:
            self._diff_view.refresh()

    def _on_fault_recorded(self, event: FaultEvent) -> None:
        if event.device_path != self._current_path:
            return
        self._append_fault_row(event)

    # ------------------------------------------------------------------
    # Refresh helpers
    # ------------------------------------------------------------------

    def _refresh_overview(self, snap: DeviceSnapshot, from_cache: bool = False) -> None:
        self._current_snap = snap
        self._from_cache = from_cache
        bg, fg = _health_colors().get(snap.health_status, (semantic("muted"), semantic("badge_text")))
        self._overview_health.setText(f"  {_health_label(snap.health_status)}  ")
        self._overview_health.setStyleSheet(themed(
            f"font-size: 15px; font-weight: bold; border-radius: 4px; padding: 4px 12px;"
            f"background: {bg}; color: {fg};"
        ))
        self._update_verdict(snap)
        self._overview_labels["model"].setText(snap.model or "—")
        self._overview_labels["serial"].setText(snap.serial or "—")
        self._overview_labels["firmware"].setText(snap.firmware or "—")
        self._overview_labels["device_type"].setText(snap.device_type or "—")
        self._overview_labels["transport"].setText(snap.transport or "—")
        if snap.capacity_bytes:
            gb = snap.capacity_bytes / 1e9
            self._overview_labels["capacity"].setText(f"{gb:.1f} GB")
        else:
            self._overview_labels["capacity"].setText("—")
        if snap.temperature_c is not None:
            self._overview_labels["temperature"].setText(f"{snap.temperature_c:.0f} °C")
        else:
            self._overview_labels["temperature"].setText("—")
        if snap.power_on_hours is not None:
            self._overview_labels["poh"].setText(_("{n:,} ч").format(n=snap.power_on_hours))
        else:
            self._overview_labels["poh"].setText("—")

    def _update_verdict(self, snap: DeviceSnapshot) -> None:
        """U3/U13: human verdict + plain reason + one primary action."""
        status = snap.health_status
        if status in ("Bad", "Failed"):
            self._verdict_action = "backup"
            self._btn_verdict.setText(_("Скопировать данные"))
        elif status == "Caution":
            self._verdict_action = "backup"
            self._btn_verdict.setText(_("Сделать резервную копию"))
        elif status == "ControllerFault" or snap.in_hardware_fallback:
            self._verdict_action = "help"
            self._btn_verdict.setText(_("Что делать"))
        else:
            self._verdict_action = "check"
            self._btn_verdict.setText(_("Комплексная проверка"))
        backup = self._verdict_action == "backup"
        self._btn_verdict_check.setVisible(backup)
        # Как на карточке «Сводки»: «Проверить сейчас» — главная кнопка
        # в слоте рекомендации (справа), копия — вторичная слева от неё.
        if backup:
            self._btn_verdict.setStyleSheet(secondary_button_qss(font_size=11))
            self._btn_verdict_check.setStyleSheet(
                primary_button_qss("#2980b9", "#3498db", font_size=11))
        else:
            self._btn_verdict.setStyleSheet(
                primary_button_qss("#2980b9", "#3498db", font_size=11))
        self._swap_verdict(backup)
        self._verdict_reason.setText(
            self._verdict_reason_text(snap, getattr(self, "_from_cache", False)))

    def _swap_verdict(self, check_last: bool) -> None:
        """check_last — «Проверить сейчас» занимает слот рекомендации
        (крайний справа), CTA-копия — вторичная слева от него."""
        if check_last == self._verdict_swapped:
            return
        self._verdict_swapped = check_last
        row = self._verdict_row
        row.removeWidget(self._btn_verdict)
        row.removeWidget(self._btn_verdict_check)
        if check_last:
            row.addWidget(self._btn_verdict)
            row.addWidget(self._btn_verdict_check)
        else:
            row.addWidget(self._btn_verdict_check)
            row.addWidget(self._btn_verdict)

    def _re_eval_verdict(self) -> None:
        """Keep 'N min ago' / stale warnings fresh without new SMART events."""
        if self._current_snap is not None:
            self._update_verdict(self._current_snap)

    def _verdict_reason_text(self, snap: DeviceSnapshot, from_cache: bool = False) -> str:
        from core.freshness import age_seconds, fmt_age, is_stale
        if snap.in_hardware_fallback or snap.hardware_fault:
            return _("Диск не отвечает на команды — проверьте кабель и контроллер")
        if from_cache:
            reason = _reason_text().get(snap.health_reason)
            if reason and (snap.health_status != "Good"
                       or snap.health_reason == "stable_damage"):
                if snap.health_reason == "temperature" and snap.temperature_c is not None:
                    return reason.format(t=int(snap.temperature_c))
                if snap.health_reason == "temperature":
                    return _("Высокая температура")
                return reason
            return _("Сохранённые данные — ожидается обновление")
        interval = getattr(self._app_cfg, "interval_seconds", 300) if self._app_cfg else 300
        age = age_seconds(snap.last_updated_ts)
        if age is not None and is_stale(snap.last_updated_ts, interval):
            return _("Данные устарели — мониторинг не обновлял их давно")
        if snap.error_message:
            return _("Последняя проверка завершилась ошибкой")
        reason = _reason_text().get(snap.health_reason)
        if reason and (snap.health_status != "Good"
                       or snap.health_reason == "stable_damage"):
            if snap.health_reason == "temperature":
                if snap.temperature_c is not None:
                    return reason.format(t=int(snap.temperature_c))
                return _("Высокая температура")
            return reason
        if age is None:
            return _("Проверка ещё не выполнялась")
        return _("Последняя проверка: {age}").format(age=fmt_age(age))

    def _clear_view(self) -> None:
        self._current_snap = None
        self._overview_health.setText(f"  {_health_label('Unknown')}  ")
        bg, fg = _health_colors().get("Unknown", (semantic("muted"), semantic("badge_text")))
        self._overview_health.setStyleSheet(themed(
            f"font-size: 15px; font-weight: bold; border-radius: 4px; padding: 4px 12px;"
            f"background: {bg}; color: {fg};"
        ))
        self._verdict_action = "check"
        self._btn_verdict.setText(_("Комплексная проверка"))
        self._btn_verdict_check.hide()
        self._verdict_reason.setText(_("Проверка ещё не выполнялась"))
        for lbl in self._overview_labels.values():
            lbl.setText("—")
        self._smart_table.setRowCount(0)

    # Ключ причины статуса (SmartThresholds) -> ID виновного SMART-атрибута.
    _REASON_ATTR_ID = {
        "reallocated_sectors": 5, "end_to_end_errors": 184, "reported_uncorrectable": 187,
        "command_timeouts": 188, "reallocation_events": 196, "current_pending_sectors": 197,
        "offline_uncorrectable": 198, "udma_crc_errors": 199,
        "nvme_media_errors": 1011, "nvme_spare": 1002,
    }

    def _refresh_smart_table(self, snap: DeviceSnapshot) -> None:
        self._smart_table.setRowCount(0)
        self._apply_show_raw_smart()
        culprit_id = self._REASON_ATTR_ID.get(getattr(snap, "health_reason", ""))
        culprit_color = semantic("error" if snap.health_status in ("Failed", "Bad") else "warn")
        culprit_item = None
        for attr in snap.smart_attributes:
            row = self._smart_table.rowCount()
            self._smart_table.insertRow(row)
            is_culprit = attr.attr_id == culprit_id and snap.health_status not in ("Good", "Unknown", "")
            cells = [
                str(attr.attr_id),
                attr.name,
                str(attr.value),
                str(attr.worst),
                str(attr.threshold),
                str(attr.raw),
                _("⚠ FAIL") if attr.failed else (_("⚠ Причина статуса") if is_culprit else _("OK")),
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if attr.failed:
                    item.setForeground(QColor(semantic("error")))
                elif is_culprit:
                    item.setForeground(QColor(culprit_color))
                    font = item.font(); font.setBold(True); item.setFont(font)
                    if col == 0:
                        culprit_item = item
                elif attr.threshold > 0 and (
                    # NVMe Percentage_Used растёт к порогу (100), у остальных — падает
                    attr.value >= attr.threshold if attr.attr_id == 1003
                    else attr.value <= attr.threshold
                ):
                    item.setForeground(QColor(semantic("warn")))
                self._smart_table.setItem(row, col, item)
        if culprit_item is not None:
            self._smart_table.scrollToItem(culprit_item)

    def _on_smart_row_selected(self, row: int) -> None:
        """Update description panel when user selects a SMART attribute row."""
        if row < 0:
            self._attr_desc_box.setPlaceholderText(_("← Выберите атрибут для описания").strip("←→ "))
            self._attr_desc_box.clear()
            return
        id_item = self._smart_table.item(row, 0)
        name_item = self._smart_table.item(row, 1)
        if id_item is None:
            return
        try:
            attr_id = int(id_item.text())
        except ValueError:
            return

        info = get_description(attr_id)
        attr_name = name_item.text() if name_item else info["short"]

        lines = []
        lines.append(themed(f"<b>{attr_name}</b>  <span style='color:#7f8c8d;font-size:10px;'>ID: {attr_id}</span>"))
        lines.append(themed(f"<i style='color:#34495e;font-size:11px;'>{info['short']}</i>"))
        lines.append("")
        lines.append(info["description"].replace("\n", "<br>"))
        if info.get("watch"):
            lines.append("")
            lines.append(
                themed(
                    f"<span style='color:#7f8c8d;'>ℹ </span>"
                    f"<span style='color:#7f8c8d;font-size:10px;'>{_('На что обращать внимание')}: {info['watch']}</span>"
                )
            )
        self._attr_desc_box.setHtml("<br>".join(lines))

    def _refresh_fault_table(self) -> None:
        self._fault_table.setRowCount(0)
        if not self._current_path:
            return
        # Add derived SMART/NVMe error indicators so the timeline is informative
        # even when no kernel fault events were emitted recently.
        snap = self._store.device(self._current_path)
        if snap is not None:
            self._append_derived_fault_rows(snap)
        for event in self._store.recent_faults(device_path=self._current_path, limit=200):
            self._append_fault_row(event)

    def _append_derived_fault_rows(self, snap: DeviceSnapshot) -> None:
        now = datetime.datetime.now().strftime("%H:%M:%S")
        attrs = {a.attr_id: a for a in snap.smart_attributes}

        def _emit(severity: str, category: str, message: str) -> None:
            self._append_fault_row(FaultEvent(
                timestamp=now,
                severity=severity,
                category=category,
                device_path=snap.path,
                message=message,
            ))

        # NVMe derived counters (pseudo-IDs from DeviceStateStore)
        nvme_err = attrs.get(1012)  # NVMe_Error_Log_Entries
        if nvme_err and int(nvme_err.raw) > 0:
            _emit(
                "warning",
                "nvme-smart",
                _("NVMe журнал ошибок содержит записей: {n}").format(n=int(nvme_err.raw)),
            )
        nvme_media = attrs.get(1011)  # NVMe_Media_Errors
        if nvme_media and int(nvme_media.raw) > 0:
            _emit(
                "critical",
                "nvme-smart",
                _("NVMe media errors: {n}").format(n=int(nvme_media.raw)),
            )

        # ATA derived counters
        rep_unc = attrs.get(187)  # Reported_Uncorrect
        if rep_unc and int(rep_unc.raw) > 0:
            _emit(
                "warning",
                "smart-ata",
                _("Reported Uncorrectable: {n}").format(n=int(rep_unc.raw)),
            )
        pend = attrs.get(197)  # Current_Pending_Sector
        if pend and int(pend.raw) > 0:
            _emit(
                "critical",
                "smart-ata",
                _("Current Pending Sector: {n}").format(n=int(pend.raw)),
            )

    def _append_fault_row(self, event: FaultEvent) -> None:
        row = self._fault_table.rowCount()
        self._fault_table.insertRow(row)
        sev_colors = {
            "critical": semantic("error"),
            "warning":  semantic("warn"),
            "info":     semantic("info"),
        }
        cells = [event.timestamp, event.severity, event.category, event.message]
        for col, text in enumerate(cells):
            item = QTableWidgetItem(text)
            if col == 1:
                color = sev_colors.get(event.severity, semantic("muted"))
                item.setForeground(QColor(color))
            self._fault_table.setItem(row, col, item)
        self._fault_table.scrollToBottom()
        self._fault_table.resizeColumnsToContents()

    # ------------------------------------------------------------------
    # Diagnostic Bundle Export (TODO 10.3)
    # ------------------------------------------------------------------

    def _on_export_bundle(self) -> None:
        if not self._current_path:
            return
        
        # Confirm dialog before export (TODO 13.3)
        reply = _confirm_q(
            self,
            _("Подтверждение экспорта"),
            _("Вы собираетесь создать диагностический пакет с данными SMART, историей прогнозов и системной информацией. Продолжить?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        
        dev_name = self._current_path.replace("/dev/", "").replace("/", "_")
        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        default_name = f"diag_{dev_name}_{ts}.zip"
        path, _flt = QFileDialog.getSaveFileName(
            self,
            _("Сохранить диагностический пакет"),
            default_name,
            _("ZIP-архив (*.zip)"),
        )
        if not path:
            return
        try:
            from core.diagnostic_bundle import DiagnosticBundle
            snap = self._store.device(self._current_path)
            bundle = DiagnosticBundle(
                self._current_path,
                snap=snap,
                history_store=self._history_store,
            )
            bundle.save(path)
            _info_q(
                self,
                _("Экспорт завершён"),
                _("Диагностический пакет сохранён:\n{path}").format(path=path),
            )
        except Exception as exc:
            logger.exception("Export bundle failed")
            _crit_q(
                self,
                _("Ошибка экспорта"),
                _("Не удалось сохранить пакет:\n{err}").format(err=str(exc)),
            )

    # ------------------------------------------------------------------
    # Hardware Logs logic
    # ------------------------------------------------------------------

    def _fetch_sg_logs(self) -> None:
        if not self._current_path:
            return
        self._hw_logs_text.setText(_("Загрузка SCSI логов..."))
        from core.privileged_helper import sg_logs_via_helper
        self._hw_logs_worker = self._create_hw_log_worker(sg_logs_via_helper, self._current_path)
        self._hw_logs_worker.start()

    def _fetch_nvme_logs(self) -> None:
        if not self._current_path:
            return
        self._hw_logs_text.setText(_("Загрузка NVMe логов..."))
        from core.privileged_helper import nvme_error_log_via_helper
        self._hw_logs_worker = self._create_hw_log_worker(nvme_error_log_via_helper, self._current_path)
        self._hw_logs_worker.start()

    def _create_hw_log_worker(self, fn, *args):
        from core.privileged_helper import _resolve_helper_path # Just for importing helper path
        from PyQt6.QtCore import QThread, pyqtSignal

        class RawHwLogWorker(QThread):
            finished = pyqtSignal(dict)
            def run(self):
                try:
                    res = fn(*args, logger_in=logger)
                except Exception as e:
                    res = {"error": str(e)}
                self.finished.emit(res)
        
        worker = RawHwLogWorker(self)
        worker.finished.connect(self._on_hw_log_fetched)
        return worker

    def _on_hw_log_fetched(self, result: dict) -> None:
        if result.get("ok"):
            stdout = result.get("stdout", "")
            data = result.get("data") # for NVMe JSON
            
            if data:
                try:
                    import json
                    self._hw_logs_text.setText(json.dumps(data, indent=2, ensure_ascii=False))
                except Exception:
                    self._hw_logs_text.setText(str(data))
            elif stdout:
                self._hw_logs_text.setText(stdout)
            else:
                self._hw_logs_text.setText(_("Логи пусты."))
        else:
            err = result.get("error", "unknown")
            details = result.get("details", "")
            stdout = result.get("stdout", "")
            stderr = result.get("stderr", "")
            err_msg = "❌ " + _("Ошибка загрузки логов:") + f"\n{err}\n{details}"
            if stderr:
                err_msg += f"\n\nSTDERR:\n{stderr}"
            self._hw_logs_text.setText(err_msg)

    # ------------------------------------------------------------------
    # Cache + loader helpers
    # ------------------------------------------------------------------

    def _start_loader(self, base: str) -> None:
        self._loader_base = base
        self._loader_step = 0
        self._status_label.setText(base)
        if not self._loader_timer.isActive():
            self._loader_timer.start()

    def _tick_loader(self) -> None:
        self._loader_step = (self._loader_step + 1) % 4
        dots = "." * self._loader_step
        self._status_label.setText(f"{self._loader_base}{dots}")

    def _load_cache(self) -> dict:
        try:
            if _CACHE_PATH.exists():
                with open(_CACHE_PATH, encoding="utf-8") as fh:
                    data = json.load(fh)
                    if isinstance(data, dict):
                        # controller:* placeholders are re-derived from the
                        # kernel log every run; stale ones must not survive.
                        return {k: v for k, v in data.items()
                                if not str(k).startswith("controller:")}
        except Exception:
            logger.debug("Diagnostics cache read failed", exc_info=True)
        return {}

    def _save_cache(self) -> None:
        """Merge-on-write: reload the shared cache file and overlay this view's
        entries.  main.py's _persist_diag_snapshot writes the same file — a
        blind dump of the in-memory copy would roll back fresher entries."""
        try:
            _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            merged: dict = {}
            if _CACHE_PATH.exists():
                try:
                    with open(_CACHE_PATH, encoding="utf-8") as fh:
                        data = json.load(fh)
                    if isinstance(data, dict):
                        merged = data
                except Exception as _exc:
                    logger.debug("_save_cache: %s", _exc)
            merged.update(self._cache)
            merged = {k: v for k, v in merged.items()
                      if not str(k).startswith("controller:")}
            self._cache = merged
            tmp = _CACHE_PATH.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(merged, fh, ensure_ascii=False)
            tmp.replace(_CACHE_PATH)
        except Exception:
            logger.debug("Diagnostics cache write failed", exc_info=True)

    def _save_snapshot_cache(self, snap: DeviceSnapshot) -> None:
        if snap.path.startswith("controller:"):
            return
        attrs = []
        for a in snap.smart_attributes[:128]:
            attrs.append({
                "attr_id": int(a.attr_id),
                "name": str(a.name),
                "value": int(a.value),
                "worst": int(a.worst),
                "threshold": int(a.threshold),
                "raw": int(a.raw),
                "failed": bool(a.failed),
            })
        self._cache[snap.path] = {
            "path": snap.path,
            "model": snap.model,
            "serial": snap.serial,
            "firmware": snap.firmware,
            "capacity_bytes": int(snap.capacity_bytes or 0),
            "device_type": snap.device_type,
            "transport": snap.transport,
            "health_status": snap.health_status,
            "temperature_c": snap.temperature_c,
            "power_on_hours": snap.power_on_hours,
            "smart_enabled": bool(snap.smart_enabled),
            "error_message": snap.error_message,
            "in_hardware_fallback": bool(snap.in_hardware_fallback),
            "health_reason": snap.health_reason,
            "smart_attributes": attrs,
        }
        self._save_cache()

    def _snapshot_from_cache(self, path: str) -> Optional[DeviceSnapshot]:
        rec = self._cache.get(path)
        if not isinstance(rec, dict):
            return None
        try:
            from core.device_state_store import SmartAttributeSnapshot
            attrs = [
                SmartAttributeSnapshot(
                    attr_id=int(a.get("attr_id", 0)),
                    name=str(a.get("name", "")),
                    value=int(a.get("value", 0)),
                    worst=int(a.get("worst", 0)),
                    threshold=int(a.get("threshold", 0)),
                    raw=int(a.get("raw", 0)),
                    failed=bool(a.get("failed", False)),
                )
                for a in rec.get("smart_attributes", [])
                if isinstance(a, dict)
            ]
            return DeviceSnapshot(
                path=path,
                model=str(rec.get("model", "")),
                serial=str(rec.get("serial", "")),
                firmware=str(rec.get("firmware", "")),
                capacity_bytes=int(rec.get("capacity_bytes", 0) or 0),
                device_type=str(rec.get("device_type", "")),
                transport=str(rec.get("transport", "")),
                health_status=str(rec.get("health_status", "Unknown")),
                temperature_c=rec.get("temperature_c", None),
                power_on_hours=rec.get("power_on_hours", None),
                smart_enabled=bool(rec.get("smart_enabled", True)),
                error_message=str(rec.get("error_message", "")),
                in_hardware_fallback=bool(rec.get("in_hardware_fallback", False)),
                health_reason=str(rec.get("health_reason", "")),
                from_cache=True,
                smart_attributes=attrs,
            )
        except Exception:
            logger.debug("Diagnostics cache decode failed", exc_info=True)
            return None
