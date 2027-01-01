"""ui/views/disk_details_view.py — Экран «Подробности диска» (W2.2).

Один диск, открывается из «Сводки»:

  - кнопка «← Сводка» (сигнал ``back_requested``)
  - имя диска и блок вердикта — как на карточке сводки
    (заголовок/статус по ``health_status``, одна главная кнопка)
  - 5 плиток: температура, наработка, повреждённые участки, прогноз,
    отклик диска (W5.5, измерение по /proc/diskstats ~5 с)
  - 4 сворачиваемых блока (``ui/widgets/collapsible.py``), содержимое
    создаётся лениво при первом раскрытии:
      «Показатели SMART»   — таблица атрибутов (как в DiagnosticsView)
                             + колонка «Изменение» (дельты, как в SmartDiffView)
      «Графики»            — TelemetryView
      «Прогноз»            — PrognosisView
      «Технические данные» — TechnicalInfoView
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core import io_latency
from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.i18n import _
from ui.theme_helpers import semantic, themed, primary_button_qss, secondary_button_qss
from ui.views.diagnostics_view import (
    DiagnosticsView,
    _attr_columns,
    _health_colors,
    _health_label,
    _reason_text,
)
from ui.views.prognosis_view import _lifetime_label
from ui.views.smart_diff_view import _delta_text, _ERROR_ATTR_IDS
from ui.widgets.collapsible import Collapsible
from ui.widgets.disk_card import volumes_text

logger = logging.getLogger(__name__)

# Ответы пробы «ридер или карта» (итерация 2 FLASH_PLAN).
_READER_VERDICT_TEXTS = {
    "reader_dead": _("Ридер не отвечает: проверьте ридер, кабель и порт."),
    "no_card": _("Карты в гнезде нет или нет контакта. Если карта "
                 "вставлена, отключите ридер от USB на несколько секунд "
                 "и проверьте снова."),
    "card_init_fail": _("Карта не инициализируется: переткните её "
                        "или попробуйте другой ридер."),
    "geometry_fail": _("Карта не опознаётся: её объём не читается."),
    "media_dead": _("Носитель не читается: не форматируйте его, "
                    "восстанавливайте данные."),
    "healthy_medium": _("Ридер и карта отвечают, проверенные участки читаются. "
                        "Это быстрая проверка: остальная часть карты не "
                        "проверялась — для неё есть «Комплексная проверка»."),
    "link_unstable": _("Связь с картой обрывается: во время проверки она "
                       "пропадала и появлялась снова. Если вы не вынимали "
                       "карту, сбоит ридер или контакт. Скопируйте файлы "
                       "через другой ридер."),
    "reader_tag_bug": _("Ошибка в самом ридере: он читает данные, но отвечает "
                        "с чужим номером, и система их отбрасывает. Эта ошибка "
                        "не от карты. Её можно обойти или взять другой ридер."),
    "reader_bypassed": _("В ридере ошибка, но обход уже включён: карта читается. "
                         "До перезагрузки компьютера карты в этом ридере "
                         "доступны только для чтения. Скопируйте файлы и "
                         "замените ридер."),
    "reader_hang": _("Ридер замолкает при чтении: команда ушла, ответа нет. "
                     "Отключите ридер на несколько секунд, затем попробуйте "
                     "другой порт или другой ридер."),
    "data_unstable": _("Одно и то же место карты прочиталось по-разному. "
                       "Копируйте через «Спасти файлы»: там каждый файл "
                       "сверяется. Затем проверьте карту в другом ридере."),
    "unknown": _("Результат определить не удалось."),
}

_BYPASS_ERROR_TEXTS = {
    "device_mounted": _("Сначала отключите карту в файловом менеджере."),
    "device_busy": _("Карта занята другой операцией."),
    "device_changed": _("Карту сменили во время проверки. Запустите её ещё раз."),
    "unsupported_kernel": _("Ядро системы не умеет обходить эту ошибку. "
                            "Возьмите другой ридер."),
    "bypass_failed": _("Обход не помог, ридер работает как раньше. "
                       "Возьмите другой ридер."),
}

# Атрибуты «повреждённых участков»: переназначенные, ожидающие и нечитаемые
# сектора + счётчик ошибок целостности NVMe.
_DAMAGED_ATTR_IDS = {5, 197, 198, 1011}

# health_status -> (icon theme name, tile accent role)
_STATUS_ICON = {
    "Good": "emblem-success",
    "Caution": "emblem-warning",
    "Bad": "emblem-error",
    "Failed": "emblem-error",
    "ControllerFault": "emblem-error",
    "Unknown": "emblem-warning",
    "NoSmart": "dialog-information",
}


def _status_icon(status: str) -> QIcon:
    icon = QIcon.fromTheme(_STATUS_ICON.get(status, "emblem-warning"))
    return icon if not icon.isNull() else QIcon()


# ---------------------------------------------------------------------------
# SMART table with «Изменение» column
# ---------------------------------------------------------------------------

class SmartDetailsTable(QWidget):
    """Таблица SMART-атрибутов (как в DiagnosticsView) + колонка «Изменение».

    «Изменение» показывает дельту raw-значения относительно предыдущего
    снимка из HistoryStore — та же идея, что в SmartDiffView.
    Без истории колонка показывает «—».
    """

    def __init__(self, store: DeviceStateStore, app_cfg=None,
                 history_store=None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._store = store
        self._app_cfg = app_cfg
        self._history_store = history_store
        self._current_path: Optional[str] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        cols = _attr_columns() + [_("Изменение")]
        self._table = QTableWidget(0, len(cols))
        self._table.setHorizontalHeaderLabels(cols)
        self._table.setAccessibleName(_("Таблица показателей SMART"))
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        self._table.setMinimumHeight(180)

        hdr = self._table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)    # ID
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # Атрибут
        for col in range(2, len(cols)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
        # Не уже перевода заголовка: «Threshold» длиннее «Порог»
        for col, width in {0: 52, 2: 68, 3: 58, 4: 58, 5: 88, 6: 62, 7: 90}.items():
            self._table.setColumnWidth(col, max(width, hdr.sectionSizeHint(col)))

        layout.addWidget(self._table)
        self._apply_show_raw_smart()
        store.device_updated.connect(self._on_device_updated)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store) -> None:
        """Inject HistoryStore after construction (как в DiagnosticsView)."""
        self._history_store = store
        snap = self._store.device(self._current_path) if self._current_path else None
        if snap is not None:
            self._refresh(snap)

    def set_device(self, path: str) -> None:
        self._current_path = path
        snap = self._store.device(path)
        if snap is not None:
            self._refresh(snap)
        else:
            self._table.setRowCount(0)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path == self._current_path:
            self._refresh(snap)

    def _apply_show_raw_smart(self) -> None:
        """Колонка Raw (5) видна только при show_raw_smart — как в DiagnosticsView."""
        show_raw = True
        if self._app_cfg is not None:
            try:
                show_raw = self._app_cfg.show_raw_smart
            except Exception as _exc:
                logger.debug("_apply_show_raw_smart: %s", _exc)
        self._table.setColumnHidden(5, not show_raw)

    def _prev_raw_by_id(self) -> dict:
        """attr_id -> raw из предыдущего снимка истории ({} если истории нет)."""
        if not self._history_store or not self._current_path:
            return {}
        try:
            _latest, previous = self._history_store.latest_two_snapshots(
                self._current_path
            )
        except Exception:
            logger.exception("SmartDetailsTable: history lookup failed")
            return {}
        if not previous:
            return {}
        return {
            a.get("id"): a.get("raw", 0)
            for a in previous.get("attributes", [])
        }

    def _change_item(self, attr_id: int, raw: int,
                     prev_raw: dict) -> QTableWidgetItem:
        item = QTableWidgetItem()
        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        if attr_id not in prev_raw:
            item.setText("—")
            return item
        delta = raw - prev_raw[attr_id]
        item.setText(_delta_text(delta))
        if attr_id in _ERROR_ATTR_IDS and delta != 0:
            item.setForeground(QColor(
                semantic("error" if delta > 0 else "ok")
            ))
        return item

    def _refresh(self, snap: DeviceSnapshot) -> None:
        self._table.setRowCount(0)
        self._apply_show_raw_smart()
        prev_raw = self._prev_raw_by_id()
        culprit_id = DiagnosticsView._REASON_ATTR_ID.get(
            getattr(snap, "health_reason", "")
        )
        culprit_color = semantic(
            "error" if snap.health_status in ("Failed", "Bad") else "warn"
        )
        culprit_item = None
        for attr in snap.smart_attributes:
            row = self._table.rowCount()
            self._table.insertRow(row)
            is_culprit = (
                attr.attr_id == culprit_id
                and snap.health_status not in ("Good", "Unknown", "")
            )
            cells = [
                str(attr.attr_id),
                attr.name,
                str(attr.value),
                str(attr.worst),
                str(attr.threshold),
                str(attr.raw),
                _("⚠ FAIL") if attr.failed else (
                    _("⚠ Причина статуса") if is_culprit else _("OK")
                ),
            ]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if attr.failed:
                    item.setForeground(QColor(semantic("error")))
                elif is_culprit:
                    item.setForeground(QColor(culprit_color))
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    if col == 0:
                        culprit_item = item
                elif attr.threshold > 0 and (
                    # NVMe Percentage_Used растёт к порогу, у остальных — падает
                    attr.value >= attr.threshold if attr.attr_id == 1003
                    else attr.value <= attr.threshold
                ):
                    item.setForeground(QColor(semantic("warn")))
                self._table.setItem(row, col, item)
            self._table.setItem(
                row, 7, self._change_item(attr.attr_id, attr.raw, prev_raw)
            )
        if culprit_item is not None:
            self._table.scrollToItem(culprit_item)


# ---------------------------------------------------------------------------
# DiskDetailsView
# ---------------------------------------------------------------------------

class DiskDetailsView(QWidget):
    """Экран подробностей одного диска (W2.2)."""

    back_requested = pyqtSignal()
    # (action key, device path) — как в DiagnosticsView
    action_requested = pyqtSignal(str, str)
    # Проброс сигналов вложенного DiagnosticsView (контракт (action, device)).
    diag_action_requested = pyqtSignal(str, str)
    deep_recovery_requested = pyqtSignal(str)

    def __init__(self, store: DeviceStateStore, app_cfg=None,
                 parent: Optional[QWidget] = None, history_store=None,
                 latency_probe=None):
        super().__init__(parent)
        self._store = store
        self._app_cfg = app_cfg
        self._history_store = history_store
        self._current_path: Optional[str] = None
        self._current_snap: Optional[DeviceSnapshot] = None
        self._verdict_action = "check"
        # Сведения о ридере: sysfs перечитываем только при смене
        # устройства/носителя, а не на каждое обновление снимка.
        self._reader_key: Optional[tuple] = None
        self._reader_info_cache: dict = {}
        # W5.5: измерение отклика по /proc/diskstats. probe.sample() ->
        # {имя: DiskstatCounters}, probe.is_rotational(name) -> bool|None.
        # В тестах подменяется — реальный /proc не читается.
        self._latency_probe = (
            latency_probe if latency_probe is not None
            else io_latency.DiskstatsSampler()
        )
        self._latency_interval_ms = 5000
        self._latency_gen = 0
        self._llm_gen = 0
        self._llm_worker = None
        self._reader_probe_worker = None
        self._latency_pending = None
        self._latency_verdict = ""
        self._build_ui()
        # Периодическая переоценка свежести данных — как в DiagnosticsView:
        # «N мин назад» / «данные устарели» должны обновляться без новых снимков.
        self._verdict_timer = QTimer(self)
        self._verdict_timer.setInterval(30_000)
        self._verdict_timer.timeout.connect(self._re_eval_verdict)
        self._verdict_timer.start()
        store.device_updated.connect(self._on_device_updated)
        store.device_removed.connect(self._on_device_removed)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        root.addWidget(scroll)

        content = QWidget()
        scroll.setWidget(content)
        cl = QVBoxLayout(content)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(10)

        # --- Верхняя строка: назад + имя диска ---
        header = QHBoxLayout()
        self._btn_back = QPushButton(_("← Сводка"))
        self._btn_back.setAccessibleName(_("Вернуться к сводке"))
        self._btn_back.setStyleSheet(secondary_button_qss())
        self._btn_back.clicked.connect(self.back_requested.emit)
        header.addWidget(self._btn_back)

        self._device_name = QLabel("—")
        self._device_name.setStyleSheet(themed(
            "font-size: 16px; font-weight: bold; padding-left: 8px;"
        ))
        header.addWidget(self._device_name, stretch=1)
        cl.addLayout(header)

        # --- Блок вердикта (как карточка) ---
        verdict = QFrame()
        verdict.setFrameShape(QFrame.Shape.StyledPanel)
        vl = QHBoxLayout(verdict)
        vl.setSpacing(10)

        self._verdict_icon = QLabel()
        self._verdict_icon.setFixedSize(32, 32)
        vl.addWidget(self._verdict_icon)

        text_col = QVBoxLayout()
        self._verdict_title = QLabel("—")
        self._verdict_title.setStyleSheet(themed(
            "font-size: 15px; font-weight: bold;"
        ))
        text_col.addWidget(self._verdict_title)
        self._verdict_reason = QLabel("")
        self._verdict_reason.setWordWrap(True)
        self._verdict_reason.setStyleSheet(themed(
            "font-size: 11px; color: #7f8c8d;"
        ))
        text_col.addWidget(self._verdict_reason)
        vl.addLayout(text_col, stretch=1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(6)
        self._btn_verdict = QPushButton("")
        self._btn_verdict.setDefault(True)
        self._btn_verdict.setAccessibleName(_("Рекомендуемое действие"))
        self._btn_verdict.setStyleSheet(primary_button_qss("#2980b9", "#3498db"))
        self._btn_verdict.clicked.connect(
            lambda: self.action_requested.emit(
                self._verdict_action, self._current_path or ""
            )
        )
        btn_col.addWidget(self._btn_verdict)
        # Когда рекомендация — резервная копия, полная проверка остаётся
        # доступной вторичной кнопкой (старые повреждения не блокируют её).
        self._btn_verdict_check = QPushButton(_("Комплексная проверка"))
        self._btn_verdict_check.setAccessibleName(_("Проверить диск сейчас"))
        self._btn_verdict_check.setStyleSheet(secondary_button_qss(font_size=11))
        self._btn_verdict_check.clicked.connect(
            lambda: self.action_requested.emit(
                "full_check", self._current_path or "")
        )
        self._btn_verdict_check.hide()
        btn_col.addWidget(self._btn_verdict_check)
        self._btn_reader_probe = QPushButton(_("Проверить ридер и карту"))
        self._btn_reader_probe.setAccessibleName(
            _("Проверить ридер и карту"))
        self._btn_reader_probe.setStyleSheet(
            secondary_button_qss(font_size=11))
        self._btn_reader_probe.clicked.connect(
            self._on_reader_probe_clicked)
        self._btn_reader_probe.hide()
        btn_col.addWidget(self._btn_reader_probe)
        self._verdict_btn_col = btn_col
        self._verdict_swapped = False
        vl.addLayout(btn_col)
        vl.setAlignment(btn_col, Qt.AlignmentFlag.AlignVCenter)
        cl.addWidget(verdict)

        # --- Ход и итог пробы «ридер или карта»: остаётся на экране ---
        self._probe_box = QGroupBox(_("Проверка ридера и карты"))
        pl = QVBoxLayout(self._probe_box)
        self._probe_title = QLabel("")
        self._probe_title.setWordWrap(True)
        pl.addWidget(self._probe_title)
        self._probe_bar = QProgressBar()
        self._probe_bar.setRange(0, 0)   # помощник отвечает один раз, в конце
        self._probe_bar.setTextVisible(False)
        self._probe_bar.setFixedHeight(6)
        pl.addWidget(self._probe_bar)
        self._probe_steps_lbl = QLabel("")
        self._probe_steps_lbl.setWordWrap(True)
        pl.addWidget(self._probe_steps_lbl)
        self._btn_probe_rescue = QPushButton(_("Спасти файлы"))
        self._btn_probe_rescue.setStyleSheet(secondary_button_qss(font_size=11))
        self._btn_probe_rescue.clicked.connect(
            lambda: self.action_requested.emit(
                "rescue_files", self._current_path or ""))
        pl.addWidget(self._btn_probe_rescue, alignment=Qt.AlignmentFlag.AlignLeft)
        self._btn_reader_bypass = QPushButton(_("Обойти ошибку ридера"))
        self._btn_reader_bypass.setStyleSheet(secondary_button_qss(font_size=11))
        self._btn_reader_bypass.clicked.connect(self._on_reader_bypass_clicked)
        pl.addWidget(self._btn_reader_bypass, alignment=Qt.AlignmentFlag.AlignLeft)
        self._probe_box.hide()
        self._probe_media = ""
        cl.addWidget(self._probe_box)

        # --- Плитки ---
        tiles = QGridLayout()
        tiles.setSpacing(8)
        self._tiles: dict[str, QLabel] = {}
        self._tiles_grid = tiles
        self._tile_boxes: dict[str, QGroupBox] = {}
        tile_defs = [
            ("temperature", _("Температура")),
            ("poh",         _("Наработка")),
            ("damaged",     _("Повреждённые участки")),
            ("prognosis",   _("Прогноз")),
            ("io_latency",  _("Отклик диска")),
        ]
        for key, title in tile_defs:
            box = QGroupBox(title)
            bl = QVBoxLayout(box)
            value = QLabel("—")
            value.setAlignment(Qt.AlignmentFlag.AlignCenter)
            value.setMinimumHeight(36)
            value.setAccessibleName(title)
            value.setStyleSheet(themed(
                "font-size: 16px; font-weight: bold; color: #2c3e50;"
            ))
            bl.addWidget(value)
            self._tiles[key] = value
            self._tile_boxes[key] = box
        for col in range(3):
            tiles.setColumnStretch(col, 1)
        cl.addLayout(tiles)

        self._reader_box = QGroupBox(_("Картридер"))
        self._reader_lbl = QLabel()
        self._reader_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._reader_lbl.setWordWrap(True)
        self._reader_lbl.setAccessibleName(_("Картридер"))
        self._reader_lbl.setStyleSheet(
            themed("font-size: 13px; color: #2c3e50;"))
        QVBoxLayout(self._reader_box).addWidget(self._reader_lbl)
        self._reader_box.hide()
        cl.addWidget(self._reader_box)

        self._space_box = QGroupBox(_("Место на диске"))
        self._space_lbl = QLabel()
        self._space_lbl.setTextFormat(Qt.TextFormat.PlainText)
        self._space_lbl.setWordWrap(True)
        self._space_lbl.setAccessibleName(_("Место на диске"))
        self._space_lbl.setStyleSheet(themed("font-size: 13px; color: #2c3e50;"))
        QVBoxLayout(self._space_box).addWidget(self._space_lbl)
        self._space_box.hide()
        cl.addWidget(self._space_box)

        # --- Сворачиваемые блоки ---
        section_defs = [
            ("smart",     _("Показатели SMART")),
            ("telemetry", _("Графики")),
            ("prognosis", _("Прогноз")),
            ("technical", _("Технические данные")),
            ("diagnostics", _("Диагностика")),
        ]
        self._sections: dict[str, Collapsible] = {}
        for key, title in section_defs:
            section = Collapsible(
                title, factory=lambda k=key: self._create_section(k)
            )
            self._sections[key] = section
            cl.addWidget(section)

        cl.addStretch()
        self._show_available(None)

    def _show_available(self, snap: Optional[DeviceSnapshot]) -> None:
        """У флешки обычно нет SMART: плитки и разделы, которые нечем заполнить, прячем."""
        hidden: set = set()
        if snap is not None and snap.device_type == "Flash":
            hidden = {key for key, empty in (
                ("temperature", snap.temperature_c is None),
                ("poh", snap.power_on_hours is None),
                ("damaged", not any(a.attr_id in _DAMAGED_ATTR_IDS
                                    for a in snap.smart_attributes)),
                ("io_latency", self._latency_verdict not in ("fast", "slow")),
            ) if empty}
            if not snap.smart_attributes:
                hidden |= {"prognosis", "smart"}
                # Журнал ошибок и отчёт нужны и без SMART, если с флешкой что-то случилось.
                if not (snap.hardware_fault or snap.in_hardware_fallback
                        or self._store.recent_faults(device_path=snap.path)):
                    hidden.add("diagnostics")
        shown = [key for key in self._tile_boxes if key not in hidden]
        for key, box in self._tile_boxes.items():
            self._tiles_grid.removeWidget(box)
            box.setVisible(key in shown)
        for i, key in enumerate(shown):
            # По три в ряд: пять в ряд обрезали заголовки на длинных языках.
            self._tiles_grid.addWidget(self._tile_boxes[key], i // 3, i % 3)
        for key, section in self._sections.items():
            section.setVisible(key not in hidden)
        space = volumes_text(snap.volumes) if snap is not None else ""
        self._space_lbl.setText(space)
        self._space_box.setVisible(bool(space))
        # Проба «ридер или карта» — только у съёмного носителя.
        is_card = snap is not None and snap.device_type == "Flash"
        self._btn_reader_probe.setVisible(is_card)
        # Итог пробы относится к той карте, что проверяли: сменили — убираем.
        if (self._probe_media and getattr(snap, "media_state", "")
                and not snap.media_state.endswith(self._probe_media)):
            self._probe_media = ""
            self._probe_box.hide()
        # Сведения о ридере и его гнёздах — только чтение sysfs.
        reader_text = ""
        if is_card and self._current_path:
            key = (self._current_path, getattr(snap, "media_state", ""))
            if key != self._reader_key:
                self._reader_key = key
                try:
                    from core.reader_info import reader_info
                    self._reader_info_cache = reader_info(
                        self._current_path)
                except Exception:  # noqa: BLE001 — бонус-строка не ломает экран
                    self._reader_info_cache = {}
            info = self._reader_info_cache
            if info:
                parts = []
                if info.get("name"):
                    parts.append(info["name"])
                if info.get("vid_pid"):
                    parts.append(f"({info['vid_pid']})")
                slot_texts = [
                    _("{dev} — карта вставлена").format(dev=sl["device"])
                    if sl["has_card"]
                    else _("{dev} — пусто").format(dev=sl["device"])
                    for sl in info.get("slots") or []
                ]
                head = " ".join(parts)
                if info.get("maker"):
                    maker = _("Производитель по коду USB: {maker}. Марка на "
                              "корпусе может быть другой").format(
                        maker=info["maker"])
                    head = f"{head}\n{maker}" if head else maker
                reader_text = head
                if slot_texts:
                    tail = _("Гнёзда: {slots}").format(
                        slots=", ".join(slot_texts))
                    reader_text = f"{head}\n{tail}" if head else tail
                # Одно гнездо бывает и у обычной флешки — там карты нет.
                if len(slot_texts) > 1:
                    reader_text += "\n" + _(
                        "Производитель карты: неизвестен, USB-ридеры обычно "
                        "не передают его. Смотрите надпись на карте")
        self._reader_lbl.setText(reader_text)
        self._reader_box.setVisible(bool(reader_text))

    # ------------------------------------------------------------------
    # Lazy section factories
    # ------------------------------------------------------------------

    def _create_section(self, key: str) -> QWidget:
        if key == "smart":
            widget: QWidget = SmartDetailsTable(
                self._store, self._app_cfg, self._history_store
            )
        elif key == "telemetry":
            from ui.views.telemetry_view import TelemetryView
            widget = TelemetryView(self._store, self._app_cfg)
        elif key == "prognosis":
            from ui.views.prognosis_view import PrognosisView
            widget = PrognosisView(
                self._store, self._app_cfg,
                history_store=self._history_store,
            )
        elif key == "technical":
            from ui.views.technical_info_view import TechnicalInfoView
            widget = TechnicalInfoView(self._store)
        elif key == "diagnostics":
            # Полный DiagnosticsView остаётся доступным внутри
            # «Подробностей», пока раздел «Диагностика» занят
            # DiagnosticsByTypeView (W2.3).
            from ui.views.diagnostics_view import DiagnosticsView
            widget = DiagnosticsView(
                self._store, self._app_cfg,
                history_store=self._history_store,
            )
            widget.action_requested.connect(self.diag_action_requested.emit)
            widget.deep_recovery_requested.connect(
                self.deep_recovery_requested.emit
            )
        else:
            raise KeyError(key)
        if self._current_path and hasattr(widget, "set_device"):
            widget.set_device(self._current_path)
        return widget

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store) -> None:
        """Inject HistoryStore после создания (как в DiagnosticsView)."""
        self._history_store = store
        for section in self._sections.values():
            widget = section.content()
            if widget is not None and hasattr(widget, "set_history_store"):
                widget.set_history_store(store)

    def set_device(self, path: str) -> None:
        if path != self._current_path:
            self._probe_media = ""
            self._probe_box.hide()
        self._current_path = path
        self._latency_verdict = ""
        snap = self._store.device(path)
        if snap is not None:
            self._refresh_header(snap)
            self._refresh_verdict(snap)
            self._refresh_tiles(snap)
            self._start_latency_measure(path)
        else:
            self._clear_device(path)
        # Уже созданные разделы получают устройство сразу;
        # ещё не созданные — при первом раскрытии в _create_section.
        for section in self._sections.values():
            widget = section.content()
            if widget is not None and hasattr(widget, "set_device"):
                widget.set_device(path)

    # ------------------------------------------------------------------
    # Refresh helpers
    # ------------------------------------------------------------------

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path != self._current_path:
            return
        self._refresh_header(snap)
        self._refresh_verdict(snap)
        self._refresh_tiles(snap)

    def _on_device_removed(self, path: str) -> None:
        """Устройства нет — прежний итог пробы к нему уже не относится."""
        # Итог, привязанный только к объёму («-63045360»), переживает
        # переподключение ридера: сбоящий ридер и обход его отключают.
        if (path == self._current_path and self._reader_probe_worker is None
                and not self._probe_media.startswith("-")):
            self._probe_media = ""
            self._probe_box.hide()

    def _refresh_header(self, snap: DeviceSnapshot) -> None:
        name = snap.model or snap.path
        if snap.model:
            name = f"{snap.model}  ·  {snap.path}"
        self._device_name.setText(name)

    def _clear_device(self, path: str) -> None:
        """Снимка нет — сбросить вердикт и плитки в «нет данных».

        Иначе на экране оставались бы метрики и кнопка действия прежнего
        диска, а клик испускал бы уже новый path.
        """
        self._current_snap = None
        self._show_available(None)
        # Незавершённое измерение отклика и LLM-запрос прежнего диска
        # отменяем — иначе их запоздалые ответы попадут на экран.
        self._latency_gen += 1
        self._latency_pending = None
        self._llm_gen += 1
        self._device_name.setText(path)
        status = "Unknown"
        bg, _fg = _health_colors().get(
            status, (semantic("muted"), semantic("badge_text"))
        )
        self._verdict_title.setText(_health_label(status))
        self._verdict_title.setStyleSheet(
            f"font-size: 15px; font-weight: bold; color: {bg};"
        )
        self._verdict_icon.setPixmap(_status_icon(status).pixmap(32, 32))
        self._verdict_reason.setText(_("Проверка ещё не выполнялась"))
        self._verdict_action = "check"
        self._btn_verdict.setText(_("Комплексная проверка"))
        self._btn_verdict.setEnabled(False)
        self._btn_verdict_check.hide()
        for lbl in self._tiles.values():
            lbl.setText("—")
        self._tiles["damaged"].setStyleSheet(
            "font-size: 16px; font-weight: bold; "
            f"color: {semantic('muted')};"
        )

    def _swap_verdict(self, check_first: bool) -> None:
        """check_first — «Проверить сейчас» занимает слот рекомендации
        (верх колонки), CTA-копия уходит под него."""
        if check_first == self._verdict_swapped:
            return
        self._verdict_swapped = check_first
        # Дефолт (Enter) переезжает на новую главную кнопку.
        old, new = (self._btn_verdict, self._btn_verdict_check) if check_first \
            else (self._btn_verdict_check, self._btn_verdict)
        new.setDefault(old.isDefault())
        old.setDefault(False)
        col = self._verdict_btn_col
        col.removeWidget(self._btn_verdict)
        col.removeWidget(self._btn_verdict_check)
        if check_first:
            col.addWidget(self._btn_verdict_check)
            col.addWidget(self._btn_verdict)
        else:
            col.addWidget(self._btn_verdict)
            col.addWidget(self._btn_verdict_check)

    def _re_eval_verdict(self) -> None:
        """Переоценить вердикт без нового снимка (вызывается таймером)."""
        if self._current_snap is not None:
            self._refresh_verdict(self._current_snap)

    def _refresh_verdict(self, snap: DeviceSnapshot) -> None:
        self._current_snap = snap
        self._btn_verdict.setEnabled(True)
        status = snap.health_status
        bg, _fg = _health_colors().get(
            status, (semantic("muted"), semantic("badge_text"))
        )
        self._verdict_title.setText(_health_label(status))
        self._verdict_title.setStyleSheet(
            f"font-size: 15px; font-weight: bold; color: {bg};"
        )
        self._verdict_icon.setPixmap(
            _status_icon(status).pixmap(32, 32)
        )
        self._verdict_reason.setText(self._verdict_reason_text(snap))
        color = semantic("warn") if self._media_warning(snap) else "#7f8c8d"
        self._verdict_reason.setStyleSheet(
            themed(f"font-size: 11px; color: {color};"))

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
        # в слоте рекомендации, копия — вторичная.
        if backup:
            self._btn_verdict.setStyleSheet(secondary_button_qss(font_size=11))
            self._btn_verdict_check.setStyleSheet(
                primary_button_qss("#2980b9", "#3498db", font_size=11))
        else:
            self._btn_verdict.setStyleSheet(primary_button_qss("#2980b9", "#3498db"))
        self._swap_verdict(backup)

    @staticmethod
    def _media_warning(snap: DeviceSnapshot) -> str:
        """Предупреждение о сбоящей карте — то же, что на карточке «Сводки»."""
        note = snap.media_note or {}
        return note.get("text", "") if note.get("kind") == "warn" else ""

    def _verdict_reason_text(self, snap: DeviceSnapshot) -> str:
        """Причина простым языком — тот же набор правил, что в DiagnosticsView."""
        from core.freshness import age_seconds, fmt_age, is_stale
        if snap.in_hardware_fallback or snap.hardware_fault:
            return _("Диск не отвечает на команды — проверьте кабель и контроллер")
        interval = (
            getattr(self._app_cfg, "interval_seconds", 300)
            if self._app_cfg else 300
        )
        age = age_seconds(snap.last_updated_ts)
        if age is not None and is_stale(snap.last_updated_ts, interval):
            return _("Данные устарели — мониторинг не обновлял их давно")
        if self._media_warning(snap):
            return self._media_warning(snap)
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

    def _refresh_tiles(self, snap: DeviceSnapshot) -> None:
        self._show_available(snap)
        # Температура
        if snap.temperature_c is not None:
            self._tiles["temperature"].setText(f"{snap.temperature_c:.0f} °C")
        else:
            self._tiles["temperature"].setText("—")

        # Наработка
        if snap.power_on_hours is not None:
            self._tiles["poh"].setText(
                _("{n} ч").format(n=f"{snap.power_on_hours:,}")
            )
        else:
            self._tiles["poh"].setText("—")

        # Повреждённые участки: «нет данных», когда релевантных счётчиков
        # в снимке нет вовсе (SMART выключен/не поддерживается/нет атрибутов).
        # Зелёный 0 — только когда счётчики есть и реально нулевые.
        counters = [
            attr.raw for attr in snap.smart_attributes
            if attr.attr_id in _DAMAGED_ATTR_IDS
        ]
        damaged_lbl = self._tiles["damaged"]
        if not counters:
            damaged_lbl.setText(_("Нет данных"))
            damaged_lbl.setStyleSheet(
                "font-size: 16px; font-weight: bold; "
                f"color: {semantic('muted')};"
            )
        else:
            damaged = sum(counters)
            damaged_lbl.setText(str(damaged))
            damaged_lbl.setStyleSheet(
                "font-size: 16px; font-weight: bold; "
                f"color: {semantic('error' if damaged else 'ok')};"
            )

        # Прогноз (ожидаемый ресурс — та же оценка, что в PrognosisView)
        if self._tile_boxes["prognosis"].isHidden():
            self._llm_gen += 1      # запоздалый ответ ИИ о прежнем диске не нужен
            return
        self._tiles["prognosis"].setText(self._prognosis_text(snap))
        self._llm_explain_async(snap)

    def _llm_explain_async(self, snap: DeviceSnapshot) -> None:
        """LLM-объяснение — в tooltip плитки «Прогноз», в фоне."""
        self._llm_gen += 1
        gen = self._llm_gen
        tile = self._tiles.get("prognosis")
        if tile is not None:
            tile.setToolTip("")
        cfg = self._app_cfg
        if cfg is None:
            return
        try:
            if not cfg.llm_enabled or not cfg.prognosis_enabled:
                return
            from core.llm_explain import explain
            from core.maintenance_manager import CallWorker
            from ui.widgets.surface_scan_panel import keep_alive
            from core.ollama_client import OllamaClient, OllamaError
            from core.prognosis_engine import compute_prognosis
            client = OllamaClient(
                endpoint=cfg.llm_endpoint,
                model=cfg.llm_model,
                timeout_s=cfg.llm_timeout_s,
            )
        except OllamaError:
            return
        except Exception:
            logger.exception("LLM explain setup failed")
            return
        history = None
        if self._history_store is not None and self._current_path:
            try:
                history = self._history_store.snapshots(
                    self._current_path, limit=50)
            except Exception:
                history = None
        mode = cfg.llm_mode

        def work():
            result = compute_prognosis(
                snap,
                conservativeness=cfg.conservativeness,
                auto_recommend_safe_copy=cfg.auto_recommend_safe_copy,
                history=history,
            )
            return (explain(snap, result, client, mode), gen)

        w = CallWorker(work)
        keep_alive(w)
        w.done.connect(self._on_llm_done)
        self._llm_worker = w
        w.start()

    def _on_reader_probe_clicked(self) -> None:
        """Проба «ридер или карта» — только по кнопке: команда идёт через
        pkexec и спросит пароль."""
        if self._reader_probe_worker is not None or not self._current_path:
            return
        path = self._current_path
        self._btn_reader_probe.setEnabled(False)
        self._btn_reader_probe.setText(_("Идёт проверка…"))
        self._probe_media = ""
        self._show_probe(
            _("Идёт проверка, обычно около 10 секунд. "
              "Карта только читается, на неё ничего не записывается."),
            [None] * 4, running=True)
        from core.maintenance_manager import CallWorker
        from ui.widgets.surface_scan_panel import keep_alive
        from core.privileged_helper import reader_probe_via_helper

        def work():
            return path, reader_probe_via_helper(path)

        w = CallWorker(work)
        keep_alive(w)
        w.done.connect(self._on_reader_probe_done)
        self._reader_probe_worker = w
        w.start()

    def _show_probe(self, title: str, steps: list, *, capacity: int = 0,
                    running: bool = False, color: str = "", rescue: bool = False,
                    bypass: bool = False, link: dict | None = None) -> None:
        """Ход и итог пробы: заголовок и четыре шага с отметками."""
        size = f" — {capacity / 1e9:.0f} GB" if capacity else ""
        names = (_("Ответ ридера"), _("Готовность карты"), _("Объём карты") + size,
                 _("Чтение начала, середины и конца карты (по 1 МиБ)"))
        notes = {True: "✓ {}", False: "✗ {} — " + _("ошибка"),
                 None: "• {}" if running else "— {} — " + _("не проверено")}
        self._probe_title.setText(title)
        self._probe_title.setStyleSheet(
            f"font-weight: bold; color: {color};" if color else "font-weight: bold;")
        lines = [notes[ok].format(name) for ok, name in zip(steps, names)]
        if link and link.get("reads") and (link.get("wrong_tag") or not all(steps)):
            lines.append(_("Обмен с ридером: чтений {n}, верных ответов {g}, "
                           "с чужим номером {w}, ошибок карты {m}, "
                           "без ответа {s}").format(
                n=link["reads"], g=link.get("good", 0), w=link.get("wrong_tag", 0),
                m=link.get("media_errors", 0), s=link.get("no_reply", 0)))
        self._probe_steps_lbl.setText("\n".join(lines))
        self._probe_steps_lbl.setVisible(bool(steps))
        self._probe_bar.setVisible(running)
        self._btn_probe_rescue.setVisible(rescue)
        self._btn_reader_bypass.setVisible(bypass)
        self._probe_box.show()

    def _on_reader_probe_done(self, payload) -> None:
        self._reader_probe_worker = None
        self._btn_reader_probe.setEnabled(True)
        self._btn_reader_probe.setText(_("Проверить ридер и карту"))
        if isinstance(payload, Exception):
            logger.warning("reader-probe crashed: %s", payload)
            if not self._probe_box.isHidden():
                self._show_probe(_("Проверку выполнить не удалось: {e}").format(
                    e=payload), [], color=semantic("error"))
            return
        path, data = payload
        if path != self._current_path or not isinstance(data, dict):
            return
        if data.get("ok") and self._store.device(path) is None:
            data = {**data, "detached": True}   # вынули, пока шла проба
        # <diskseq>-<объём>. Другой объём — карту заменили, результат не о
        # ней. Тот же объём: снимок мог отстать от пробы (его diskseq меньше),
        # а если он новее — карта переподключилась уже во время пробы.
        snap = self._current_snap
        seq, _sep, size = (data.get("media_state") or "").partition("-")
        snap_seq, _sep, snap_size = (
            snap.media_state if snap is not None else "").partition("-")
        if size and size == snap_size and int(snap_seq) > int(seq):
            data = {**data, "link_lost": True}
        if size and snap_size and size != snap_size:
            logger.info("reader-probe result dropped for %s: media_state %s != %s",
                        path, data["media_state"], snap.media_state)
            self._show_probe(_("Карту сменили во время проверки. Запустите её ещё раз."),
                             [], color=semantic("warn"))
            return
        if not data.get("ok"):
            logger.warning("reader-probe failed for %s: %s",
                           path, data.get("error") or data)
            self._show_probe(_("Проверку выполнить не удалось: {e}").format(
                e=data.get("error", "?")), [], color=semantic("error"))
            return
        from core.reader_probe import probe_steps, verdict_from_probe
        verdict = verdict_from_probe(data)
        if data.get("detached") and verdict == "unknown":
            text = _("Устройство отключено во время проверки.")
        else:
            text = _READER_VERDICT_TEXTS.get(
                verdict, _READER_VERDICT_TEXTS["unknown"])
        logger.info("reader-probe verdict for %s: %s", path, verdict)
        # При обрывах номер карты меняется каждые секунды — итог привязан
        # только к объёму («-63045360»).
        self._probe_media = (f"-{size}" if size and verdict in (
                                 "link_unstable", "reader_tag_bug", "reader_bypassed")
                             else data.get("media_state") or "")
        self._show_probe(
            text, probe_steps(data), capacity=int(data.get("capacity_bytes") or 0),
            color=semantic({"healthy_medium": "ok", "unknown": "warn",
                            "reader_bypassed": "warn"}.get(
                verdict, "error")),
            # Спасение — только там, где карта и правда не читается.
            rescue=verdict in ("media_dead", "geometry_fail", "data_unstable",
                               "reader_bypassed"),
            bypass=verdict == "reader_tag_bug" and bool(size),
            link=data.get("link"))

    def _on_reader_bypass_clicked(self) -> None:
        size = self._probe_media.rpartition("-")[2]
        if self._reader_probe_worker is not None or not self._current_path or not size:
            return
        path = self._current_path
        self._btn_reader_probe.setEnabled(False)
        self._show_probe(
            _("Включаю обход. Ридер на несколько секунд отключится и вернётся сам."),
            [], running=True)
        from core.maintenance_manager import CallWorker
        from ui.widgets.surface_scan_panel import keep_alive
        from core.privileged_helper import reader_bypass_via_helper

        w = CallWorker(lambda: (path, size, reader_bypass_via_helper(path, size)))
        keep_alive(w)
        w.done.connect(self._on_reader_bypass_done)
        self._reader_probe_worker = w
        w.start()

    def _on_reader_bypass_done(self, payload) -> None:
        self._reader_probe_worker = None
        self._btn_reader_probe.setEnabled(True)
        if isinstance(payload, Exception):
            path, size, data = self._current_path, "", {"error": str(payload)}
        else:
            path, size, data = payload
        logger.info("reader-bypass result for %s: %s", path, data)
        if path != self._current_path:
            return
        self._probe_media = f"-{size}" if size else ""
        if data.get("ok"):
            self._show_probe(
                _("Обход включён, карта {dev} читается. До перезагрузки компьютера "
                  "карты в этом ридере доступны только для чтения. Скопируйте "
                  "файлы и замените ридер.").format(dev=data.get("device", path)),
                [], color=semantic("ok"), rescue=data.get("device") == path)
            return
        error = str(data.get("error", "?"))
        self._show_probe(
            _BYPASS_ERROR_TEXTS.get(error) or _("Включить обход не удалось: {e}").format(
                e=error), [], color=semantic("error"),
            bypass=bool(size) and error not in ("unsupported_kernel", "bypass_failed"))

    def _on_llm_done(self, payload) -> None:
        if isinstance(payload, Exception):
            return
        text, gen = payload
        if gen != self._llm_gen or not text:
            return
        tile = self._tiles.get("prognosis")
        if tile is not None:
            tile.setToolTip(_("Объяснение ИИ: {t}").format(t=text))

    def _prognosis_text(self, snap: DeviceSnapshot) -> str:
        """Те же входы, что у PrognosisView._run_prognosis: app_cfg
        (conservativeness, auto_recommend_safe_copy) и история снимков —
        иначе плитка занижает деградацию относительно панели «Прогноз»."""
        if self._app_cfg is not None:
            try:
                if not self._app_cfg.prognosis_enabled:
                    return "—"
            except Exception as _exc:
                logger.debug("_prognosis_text: %s", _exc)
        try:
            from core.prognosis_engine import compute_prognosis
            conservativeness = "medium"
            auto_recommend_safe_copy = True
            if self._app_cfg is not None:
                try:
                    conservativeness = self._app_cfg.conservativeness
                except Exception as _exc:
                    logger.debug("_prognosis_text: %s", _exc)
                try:
                    auto_recommend_safe_copy = (
                        self._app_cfg.auto_recommend_safe_copy
                    )
                except Exception as _exc:
                    logger.debug("_prognosis_text: %s", _exc)
            history = None
            if self._history_store is not None and self._current_path:
                try:
                    history = self._history_store.snapshots(
                        self._current_path, limit=50
                    )
                except Exception:
                    logger.exception(
                        "History for trend analysis unavailable"
                    )
            result = compute_prognosis(
                snap,
                conservativeness=conservativeness,
                auto_recommend_safe_copy=auto_recommend_safe_copy,
                history=history,
            )
            return _lifetime_label(result.get("lifetime", "Unknown"))
        except Exception:
            logger.exception("DiskDetailsView: prognosis tile failed")
            return "—"

    # ------------------------------------------------------------------
    # Плитка «Отклик диска» (W5.5): два снимка /proc/diskstats,
    # второй — через _latency_interval_ms без блокировки UI.
    # ------------------------------------------------------------------

    def _start_latency_measure(self, path: str) -> None:
        self._latency_gen += 1
        self._latency_pending = None
        tile = self._tiles["io_latency"]
        try:
            stats = self._latency_probe.sample()
        except Exception:
            logger.exception("DiskDetailsView: diskstats sample failed")
            tile.setText(_("Нет данных"))
            self._latency_tile_style("muted")
            return
        name = io_latency.resolve_block_name(path, stats)
        if name is None:
            tile.setText(_("Нет данных"))
            self._latency_tile_style("muted")
            return
        self._latency_pending = (self._latency_gen, name, stats[name])
        tile.setText(_("Измерение…"))
        self._latency_tile_style("muted")
        gen = self._latency_gen
        QTimer.singleShot(
            self._latency_interval_ms, lambda: self._latency_tick(gen))

    def _latency_tick(self, gen: int) -> None:
        """Вторая выборка diskstats и вывод вердикта в плитку."""
        if gen != self._latency_gen:
            return
        pending = self._latency_pending
        if pending is None:
            return
        _gen, name, prev = pending
        self._latency_pending = None
        tile = self._tiles["io_latency"]
        try:
            stats = self._latency_probe.sample()
            rotational = self._latency_probe.is_rotational(name)
        except Exception:
            logger.exception("DiskDetailsView: diskstats sample failed")
            tile.setText(_("Нет данных"))
            self._latency_tile_style("muted")
            return
        if rotational is None:
            rotational = self._rotational_from_snapshot()
        result = io_latency.assess(
            {name: prev}, stats, self._current_path or "", rotational
        )
        self._latency_verdict = result.verdict
        if self._current_snap is not None:
            self._show_available(self._current_snap)
        if result.verdict == "fast":
            tile.setText(_("Диск отвечает быстро"))
            self._latency_tile_style("ok")
        elif result.verdict == "slow":
            tile.setText(
                _("Диск отвечает медленно ({n} мс)").format(
                    n=f"{result.await_ms:.0f}"
                )
            )
            self._latency_tile_style("error")
        else:
            tile.setText(_("Нет данных"))
            self._latency_tile_style("muted")
        # Итог замера — в историю проверок. Ошибка выполнения (sample()
        # выше) сюда не доходит и не записывается.
        if self._current_path:
            from core.check_recorder import record_check
            record_check(
                self._current_path, "latency",
                {"fast": "passed", "slow": "warning"}.get(
                    result.verdict, "info"),
                {"await_ms": result.await_ms, "verdict": result.verdict})

    def _rotational_from_snapshot(self) -> Optional[bool]:
        """Запасной вариант типа диска, если в sysfs rotational нет."""
        snap = self._current_snap
        dtype = (snap.device_type if snap else "").strip().upper()
        if dtype == "HDD":
            return True
        if dtype in ("SSD", "NVME"):
            return False
        return None

    def _latency_tile_style(self, role: str) -> None:
        self._tiles["io_latency"].setStyleSheet(
            "font-size: 16px; font-weight: bold; "
            f"color: {semantic(role)};"
        )
