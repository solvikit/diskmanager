"""ui/views/summary_view.py — Экран «Сводка» (W2.1).

Сетка карточек дисков (ui.widgets.disk_card.DiskCard):
2 колонки при ширине < 1400 px, 3 — шире. Над сеткой строка состояния:
«N дисков · M требуют действий · обновлено K мин назад · наблюдение
работает/остановлено».
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QFrame,
    QGridLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core import mdstat
from core.device_state_store import DeviceSnapshot, DeviceStateStore
from core.freshness import age_seconds, fmt_age, is_stale
from core.i18n import _
from core.reader_info import connected_readers
from ui.theme_helpers import themed
from ui.widgets.disk_card import DiskCard

logger = logging.getLogger(__name__)

# Карточки фиксированного размера: при ресайзе окна количество колонок
# пересчитывается по ширине, сами карточки не растягиваются.
GRID_CARD_WIDTH_PX = 380
GRID_SPACING_PX = 10


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    """Русская плюрализация: 1 диск / 3 диска / 5 дисков."""
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


def _media_warns(snap: DeviceSnapshot) -> bool:
    return (snap.media_note or {}).get("kind") == "warn"


class SummaryView(QWidget):
    """«Сводка» — карточки всех известных дисков + строка состояния.

    Сигнал:
        action_requested(device_path, action_key) — пробрасывает нажатие
        кнопки карточки наверх; навигацию выполняет главное окно.
    """

    action_requested = pyqtSignal(str, str)  # (device_path, action_key)
    details_requested = pyqtSignal(str)      # (device_path) — «Подробности диска»

    def __init__(self, store: DeviceStateStore, *, app_cfg=None,
                 monitor=None, mdstat_reader=None,
                 parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._store = store
        self._app_cfg = app_cfg
        self._monitor = monitor
        # DI для тестов: callable() -> list[mdstat.MdArray]; по умолчанию /proc/mdstat.
        self._mdstat_reader = mdstat_reader or mdstat.read_mdstat
        try:
            self._interval_s = float(app_cfg.interval_seconds) if app_cfg else 300.0
        except Exception:
            self._interval_s = 300.0
        self._cards: list[DiskCard] = []

        self._build_ui()

        store.device_added.connect(self._on_devices_changed)
        store.device_removed.connect(self._on_devices_changed)
        store.devices_cleared.connect(self._on_devices_changed)
        store.device_updated.connect(self._on_device_updated)

        # Возраст данных («устарели», «обновлено K мин назад») меняется
        # без сигналов стора — перепроверяем по таймеру.
        self._tick = QTimer(self)
        self._tick.setInterval(30_000)
        self._tick.timeout.connect(self._on_tick)
        self._tick.start()

        self._rebuild()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(8)

        self._status_line = QLabel()
        self._status_line.setObjectName("summaryStatusLine")
        self._status_line.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        self._status_line.setAccessibleName(_("Состояние наблюдения за дисками"))
        root.addWidget(self._status_line)

        # W5.6: состояние RAID-массивов (/proc/mdstat), только просмотр.
        self._raid_line = QLabel()
        self._raid_line.setObjectName("summaryRaidLine")
        self._raid_line.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        self._raid_line.setAccessibleName(_("Состояние RAID-массивов"))
        self._raid_line.hide()
        root.addWidget(self._raid_line)

        self._empty_lbl = QLabel(_("Диски не обнаружены"))
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setStyleSheet(themed("font-size: 13px; color: #7f8c8d;"))
        self._empty_lbl.hide()
        root.addWidget(self._empty_lbl, stretch=1)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._grid_host = QWidget()
        self._grid = QGridLayout(self._grid_host)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(10)
        self._scroll.setWidget(self._grid_host)
        root.addWidget(self._scroll, stretch=1)

        # Пустые гнёзда карточек не имеют — ридер без карты виден только здесь.
        self._reader_line = QLabel()
        self._reader_line.setObjectName("summaryReaderLine")
        self._reader_line.setWordWrap(True)
        self._reader_line.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        self._reader_line.hide()
        root.addWidget(self._reader_line)

    # ------------------------------------------------------------------
    # Grid
    # ------------------------------------------------------------------

    def column_count(self) -> int:
        """Сколько карточек фиксированной ширины помещается в viewport."""
        view_w = self._scroll.viewport().width() if hasattr(self, "_scroll") else 0
        view_w = max(view_w, GRID_CARD_WIDTH_PX + GRID_SPACING_PX)
        return max(1, view_w // (GRID_CARD_WIDTH_PX + GRID_SPACING_PX))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().resizeEvent(event)
        self._relayout()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt naming
        super().showEvent(event)
        # Первый показ: при построении viewport ещё не распределён —
        # пересчитать колонки по реальной ширине.
        self._relayout()

    def _ordered(self) -> list[DeviceSnapshot]:
        """Диски по порядку; карты с предупреждением — первыми."""
        return sorted(self._store.all_devices(), key=lambda s: not _media_warns(s))

    def _rebuild(self) -> None:
        for card in self._cards:
            self._grid.removeWidget(card)
            card.deleteLater()
        self._cards = []
        for snap in self._ordered():
            card = DiskCard(snap, interval_s=self._interval_s,
                            parent=self._grid_host)
            card.setFixedWidth(GRID_CARD_WIDTH_PX)
            card.action_requested.connect(self._forward_action)
            card.details_requested.connect(self.details_requested.emit)
            self._cards.append(card)
        self._relayout()
        self._mark_primary_button()
        self._refresh_status_line()
        self._refresh_raid_line()
        self._refresh_reader_line()

    def _relayout(self) -> None:
        if not hasattr(self, "_grid"):
            return
        for card in self._cards:
            self._grid.removeWidget(card)
        cols = self.column_count()
        # Сброс старых растяжек, чтобы свободное место уходило вправо/вниз.
        for i in range(getattr(self, "_grid_cols", 0) + 1):
            self._grid.setColumnStretch(i, 0)
        for i in range(getattr(self, "_grid_rows", 0) + 1):
            self._grid.setRowStretch(i, 0)
        for i, card in enumerate(self._cards):
            self._grid.addWidget(card, i // cols, i % cols,
                                 alignment=Qt.AlignmentFlag.AlignTop)
        self._grid.setColumnStretch(cols, 1)
        rows = (len(self._cards) + cols - 1) // cols if self._cards else 0
        self._grid.setRowStretch(rows, 1)
        self._grid_cols, self._grid_rows = cols, rows
        has_cards = bool(self._cards)
        self._scroll.setVisible(has_cards)
        self._empty_lbl.setVisible(not has_cards)

    def _mark_primary_button(self) -> None:
        """Одна главная кнопка на экран — CTA первого диска, которому
        нужно действие (иначе первой карточки)."""
        primary = next(
            (c for c in self._cards
             if c.current_action_key() not in ("monitor", "monitor_closely")),
            self._cards[0] if self._cards else None,
        )
        for card in self._cards:
            card.primary_button().setDefault(card is primary)

    # ------------------------------------------------------------------
    # Status line
    # ------------------------------------------------------------------

    def _needs_action(self, snap: DeviceSnapshot) -> bool:
        if is_stale(snap.last_updated_ts, self._interval_s):
            return True
        return _media_warns(snap) or snap.health_status not in ("Good", "NoSmart")

    def status_line_text(self) -> str:
        return self._status_line.text()

    def _refresh_status_line(self) -> None:
        snaps = self._store.all_devices()
        n = len(snaps)
        need = sum(1 for s in snaps if self._needs_action(s))

        newest = max((s.last_updated_ts for s in snaps), default=0.0)
        age = age_seconds(newest)
        updated = (
            _("обновлено {t}").format(t=fmt_age(age))
            if age is not None
            else _("нет данных")
        )

        mon = self._monitor
        running = bool(
            mon is not None and getattr(mon, "isRunning", lambda: False)()
        )
        mon_state = (_("наблюдение работает") if running
                     else _("наблюдение остановлено"))

        disks = "{n} {f}".format(
            n=n, f=_ru_plural(n, _("диск"), _("диска"), _("дисков")))
        todo = "{n} {f}".format(
            n=need, f=_ru_plural(need,
                                 _("требует действий"),
                                 _("требуют действий"),
                                 _("требуют действий")))
        self._status_line.setText(f"{disks} · {todo} · {updated} · {mon_state}")

    # ------------------------------------------------------------------
    # RAID line (W5.6)
    # ------------------------------------------------------------------

    def raid_status_text(self) -> str:
        return self._raid_line.text()

    @staticmethod
    def _raid_phrase(arr: "mdstat.MdArray") -> str:
        """Одна строка простым языком про один массив."""
        key = mdstat.status_key(arr)
        name = arr.name
        if key == "resyncing":
            pct = int(round(arr.resync_percent or 0))
            if arr.resync_kind == "check":
                if arr.missing_devices:
                    return _("RAID-массив {name}: не хватает дисков, "
                             "идёт проверка, {pct}%").format(
                        name=name, pct=pct)
                return _("RAID-массив {name}: идёт проверка, {pct}%").format(
                    name=name, pct=pct)
            if arr.missing_devices:
                return _("RAID-массив {name}: не хватает дисков, "
                         "идёт перестроение, {pct}%").format(
                    name=name, pct=pct)
            return _("RAID-массив {name}: идёт перестроение, {pct}%").format(
                name=name, pct=pct)
        if key == "degraded":
            if arr.missing_devices == 1:
                return _("RAID-массив {name}: не хватает одного диска").format(
                    name=name)
            return _("RAID-массив {name}: не хватает {n} дисков").format(
                name=name, n=arr.missing_devices)
        if key == "pending":
            return _("RAID-массив {name}: перестроение отложено").format(name=name)
        if key == "inactive":
            return _("RAID-массив {name}: не работает").format(name=name)
        return _("RAID-массив {name}: в порядке").format(name=name)

    def _refresh_raid_line(self) -> None:
        try:
            arrays = self._mdstat_reader() or []
        except Exception:
            logger.warning("mdstat reader failed", exc_info=True)
            arrays = []
        if not arrays:
            self._raid_line.clear()
            self._raid_line.hide()
            return
        self._raid_line.setText(
            "\n".join(self._raid_phrase(a) for a in arrays))
        self._raid_line.show()

    def _refresh_reader_line(self) -> None:
        try:
            readers = connected_readers()
        except OSError:
            logger.warning("connected_readers failed", exc_info=True)
            readers = []
        self._reader_line.setText("\n".join(
            _("Картридер: {name} · гнёзд: {total}, с картой: {used}").format(
                name=r["maker"] or r["name"] or r["vid_pid"],
                total=len(r["slots"]),
                used=sum(s["has_card"] for s in r["slots"]))
            for r in readers))
        self._reader_line.setVisible(bool(readers))

    # ------------------------------------------------------------------
    # Store signal handlers
    # ------------------------------------------------------------------

    def _forward_action(self, device_path: str, action_key: str) -> None:
        self.action_requested.emit(device_path, action_key)

    def _on_devices_changed(self, *_args) -> None:
        self._rebuild()

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if ([c.device_path() for c in self._cards]
                != [s.path for s in self._ordered()]):
            self._rebuild()
            return
        for card in self._cards:
            if card.device_path() == snap.path:
                card.update_snapshot(snap)
                break
        self._mark_primary_button()
        self._refresh_status_line()

    def _on_tick(self) -> None:
        for card in self._cards:
            snap = self._store.device(card.device_path())
            if snap is not None:
                card.update_snapshot(snap)
        self._refresh_status_line()
        self._refresh_raid_line()
        self._refresh_reader_line()
