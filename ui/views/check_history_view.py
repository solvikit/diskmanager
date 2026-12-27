"""ui/views/check_history_view.py — раздел «История проверок» (задача R5).

Один экран со всеми проверками всех дисков (``HistoryStore.all_checks``):

- сверху фильтры: диск, вид проверки, период, «Только с замечаниями»;
- слева список ``_ResultItem`` (~64 px): полоса итога, вид + время,
  модель/серийник (или «не подключён»), итог одной фразой + длительность;
  заголовки групп по датам — неактивные элементы списка;
- справа ``ReportView`` с отчётом выбранной проверки (``QSplitter`` 38/62);
- окно уже ``_NARROW_WIDTH`` — правая часть прячется, отчёт открывается
  вместо списка с кнопкой «← К списку»;
- обновление: на ``showEvent`` и раз в 60 с ``QTimer``, пока виджет виден;
- состояния раздела 1.4 плана: «Проверок пока нет», «Ничего не найдено»,
  «Не удалось открыть историю проверок».

Цвета только через ``semantic()``, тексты через ``_()``.
"""
from __future__ import annotations

import datetime
import logging
from typing import Optional

from PyQt6.QtCore import QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QBrush, QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.check_explain import _fmt_duration, explain
from core.check_kinds import kind_info, kind_title
from core.history_store import _usable_serial
from core.i18n import N_, _
from ui.theme_helpers import semantic, secondary_button_qss
from ui.widgets.report_view import ReportView
from ui.widgets.status_line import StatusLine

logger = logging.getLogger(__name__)

_NARROW_WIDTH = 900        # окно уже — отчёт вместо списка (раздел 1.2)
_PAGE_LIMIT = 500          # записей на страницу (раздел 1.5)
_REFRESH_MS = 60_000       # периодическое обновление, пока виджет виден
_ITEM_HEIGHT = 64          # строка списка ~64 px (раздел 1.3)
_MIN_LIST_WIDTH = 320      # левая часть не уже 320 px (раздел 1.2)

_MORE_TAG = "__show_more__"   # маркер пункта «Показать ещё»

_MONTHS = (N_("Январь"), N_("Февраль"), N_("Март"), N_("Апрель"), N_("Май"), N_("Июнь"),
           N_("Июль"), N_("Август"), N_("Сентябрь"), N_("Октябрь"), N_("Ноябрь"), N_("Декабрь"))

# verdict Explained -> семантическая роль полосы итога (те же роли, что
# у карточек дисков: _ROLE_BY_STATUS в ui/widgets/disk_card.py)
_VERDICT_ROLE = {
    "ok":         "ok",
    "attention":  "warn",
    "problem":    "error",
    "incomplete": "muted",
    "info":       "info",
}


def _default_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _parse_started(row: dict) -> Optional[datetime.datetime]:
    """``started_at`` (ISO-8601) -> datetime; битая строка -> None."""
    try:
        return datetime.datetime.fromisoformat(str(row.get("started_at") or ""))
    except ValueError:
        return None


def _group_label(dt: Optional[datetime.datetime],
                 today: datetime.date) -> str:
    """Заголовок группы дат: Сегодня / Вчера / На этой неделе / месяц."""
    d = dt.astimezone().date() if dt is not None else None
    if d is None:
        return _("Раньше")
    if d == today:
        return _("Сегодня")
    if d == today - datetime.timedelta(days=1):
        return _("Вчера")
    if d > today - datetime.timedelta(days=7):
        return _("На этой неделе")
    return f"{_(_MONTHS[d.month - 1])} {d.year}"


def _time_text(row: dict) -> str:
    """Метка времени в строке: сегодня/вчера — «14:32», старше —
    «15.06 14:32», другой год — «15.06.25 14:32». У записей не из
    программы префикс «~» (время по журналу самого диска)."""
    dt = _parse_started(row)
    if dt is None:
        return ""
    local = dt.astimezone()
    delta = _default_now().astimezone().date() - local.date()
    if delta <= datetime.timedelta(days=1):
        t = local.strftime("%H:%M")
    elif local.year == _default_now().astimezone().year:
        t = local.strftime("%d.%m %H:%M")
    else:
        t = local.strftime("%d.%m.%y %H:%M")
    if str(row.get("source") or "app") != "app":
        return "~" + t
    return t


def _disk_line(row: dict) -> str:
    """«WD Blue 1TB · …K7N2»; без живого диска — «… · не подключён»."""
    model = str(row.get("model") or "").strip()
    serial = str(row.get("serial") or "")
    tail = serial[-4:] if serial else ""
    if model:
        name = model
    elif tail:
        name = _("Диск …{tail}").format(tail=tail)
    else:
        name = _("Диск")
    if row.get("connected") is False:
        return f"{name} · {_('не подключён')}"
    return f"{name} · …{tail}" if tail else name


def _summary_line(row: dict, explained) -> str:
    """3-я строка: headline расшифровки + длительность, если есть."""
    parts = [explained.headline] if explained.headline else []
    metrics = row.get("metrics")
    if isinstance(metrics, dict):
        dur = metrics.get("duration_s", metrics.get("duration_seconds"))
        if dur is not None:
            parts.append(_fmt_duration(dur))
    return " · ".join(parts)


class _ResultItem(QWidget):
    """Строка списка (~64 px): полоса итога + три строки текста."""

    def __init__(self, row: dict, explained, parent=None) -> None:
        super().__init__(parent)
        self.row = row
        self.explained = explained
        role = _VERDICT_ROLE.get(explained.verdict, "muted")

        # Без прозрачности виджет перекрывает заливку выделения
        # QListView::item:selected — остаётся только её контур.
        self.setStyleSheet("background: transparent")

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 4, 6, 4)
        lay.setSpacing(8)

        bar = QFrame(self)
        bar.setFixedWidth(4)
        bar.setStyleSheet(f"background: {semantic(role)};")
        lay.addWidget(bar)

        col = QVBoxLayout()
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(1)

        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        title = QLabel(kind_title(str(row.get("kind") or "")), self)
        f = title.font()
        f.setBold(True)
        title.setFont(f)
        top.addWidget(title, 1)
        self._time = QLabel(_time_text(row), self)
        self._time.setStyleSheet(f"color: {semantic('muted')};")
        top.addWidget(self._time)
        col.addLayout(top)

        self._disk = QLabel(_disk_line(row), self)
        self._disk.setStyleSheet(f"color: {semantic('muted')};")
        col.addWidget(self._disk)

        fs = self.font().pointSizeF()
        self._summary = QLabel(_summary_line(row, explained), self)
        sf = self._summary.font()
        if fs > 0:
            sf.setPointSizeF(fs * 0.9)
        self._summary.setFont(sf)
        self._summary.setStyleSheet(f"color: {semantic('muted')};")
        col.addWidget(self._summary)

        col.addStretch(1)
        lay.addLayout(col, 1)

    def set_selected(self, selected: bool) -> None:
        """На синем фоне выделения приглушённые строки нечитаемы —
        переводим их в цвет текста на выделении."""
        # palette(): при смене темы Qt сам возьмёт новый цвет выделения
        color = "palette(highlighted-text)" if selected else semantic("muted")
        for lbl in (self._time, self._disk, self._summary):
            lbl.setStyleSheet(f"color: {color};")


def _header_item(text: str) -> QListWidgetItem:
    """Неактивный заголовок группы дат (нельзя выбрать/сфокусировать)."""
    item = QListWidgetItem(text)
    item.setFlags(Qt.ItemFlag.NoItemFlags)
    item.setSizeHint(QSize(100, 26))
    f = item.font()
    f.setBold(True)
    item.setFont(f)
    item.setForeground(QBrush(QColor(semantic("muted"))))
    return item


class CheckHistoryView(QWidget):
    """Раздел «История проверок»: фильтры, список, отчёт справа."""

    repeat_requested = pyqtSignal(str, str)  # device, kind

    def __init__(self, history_store, device_store,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._history = history_store
        self._devices = device_store
        self._now = _default_now            # подменяется в тестах
        self._limit = _PAGE_LIMIT
        self._offset = 0
        self._rows: list[dict] = []
        self._row_by_id: dict = {}
        self._shown: Optional[list] = None  # что сейчас в списке
        self._current_row: Optional[dict] = None
        self._prev_row: Optional[dict] = None
        self._last_group: Optional[str] = None
        self._narrow_report = False
        self._seen_disks: dict[str, str] = {}   # serial -> model
        self._seen_kinds: list[str] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(6)
        root.addLayout(self._build_filters())

        self._stack = QStackedWidget(self)
        root.addWidget(self._stack, 1)

        # контент: сплиттер «список | отчёт» 38/62
        self._list_panel = QWidget()
        lp = QVBoxLayout(self._list_panel)
        lp.setContentsMargins(0, 0, 0, 0)
        self._list = QListWidget()
        self._list.setAccessibleName(_("Список проверок"))
        self._list.currentItemChanged.connect(self._on_current_changed)
        self._list.itemClicked.connect(self._on_item_clicked)
        self._list.itemActivated.connect(self._on_item_clicked)
        lp.addWidget(self._list)
        self._list_panel.setMinimumWidth(_MIN_LIST_WIDTH)

        self._report_panel = QWidget()
        rp = QVBoxLayout(self._report_panel)
        rp.setContentsMargins(0, 0, 0, 0)
        rp.setSpacing(4)
        self._back_btn = QPushButton(_("← К списку"), self._report_panel)
        self._back_btn.setAccessibleName(_("Назад к списку проверок"))
        self._back_btn.setStyleSheet(secondary_button_qss())
        self._back_btn.setVisible(False)
        self._back_btn.clicked.connect(self._back_to_list)
        rp.addWidget(self._back_btn)
        self._report = ReportView(self._report_panel)
        self._report.action_requested.connect(self._on_action)
        rp.addWidget(self._report, 1)
        self._copied = StatusLine(_("Результат копирования"))
        self._copied.hide()
        rp.addWidget(self._copied)

        self._content_page = QSplitter(Qt.Orientation.Horizontal, self)
        self._content_page.addWidget(self._list_panel)
        self._content_page.addWidget(self._report_panel)
        self._content_page.setStretchFactor(0, 38)
        self._content_page.setStretchFactor(1, 62)
        self._content_page.setCollapsible(0, False)
        self._content_page.setCollapsible(1, False)
        self._stack.addWidget(self._content_page)

        # состояния 1.4
        self._page_empty, self._empty_label, self._empty_btn = \
            self._make_state_page(_("Проверок пока нет"),
                                  _("Проверить диск"))
        self._empty_btn.clicked.connect(
            lambda _c=False: self.repeat_requested.emit("", ""))
        self._stack.addWidget(self._page_empty)

        self._page_notfound, self._notfound_label, self._notfound_btn = \
            self._make_state_page(_("Ничего не найдено"),
                                  _("Сбросить фильтры"))
        self._notfound_btn.clicked.connect(self._reset_filters_and_refresh)
        self._stack.addWidget(self._page_notfound)

        self._page_error, self._error_label, self._error_btn = \
            self._make_state_page(_("Не удалось открыть историю проверок"),
                                  _("Повторить"))
        self._error_detail = QLabel("", self._page_error)
        self._error_detail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._error_detail.setStyleSheet(f"color: {semantic('muted')};")
        self._page_error.layout().insertWidget(2, self._error_detail)
        self._error_btn.clicked.connect(self.refresh)
        self._stack.addWidget(self._page_error)

        self._timer = QTimer(self)
        self._timer.setInterval(_REFRESH_MS)
        self._timer.timeout.connect(self._auto_refresh)

        self.refresh()

    # ------------------------------------------------------------------
    # Построение UI
    # ------------------------------------------------------------------

    def _build_filters(self) -> QVBoxLayout:
        bar = QHBoxLayout()
        bar.setSpacing(8)

        self._disk_combo = QComboBox(self)
        self._disk_combo.setAccessibleName(_("Фильтр по диску"))
        self._disk_combo.addItem(_("Все диски"), None)
        bar.addWidget(self._disk_combo)

        self._kind_combo = QComboBox(self)
        self._kind_combo.setAccessibleName(_("Фильтр по виду проверки"))
        self._kind_combo.addItem(_("Проверки и действия"), None)
        bar.addWidget(self._kind_combo)

        self._period_combo = QComboBox(self)
        self._period_combo.setAccessibleName(_("Фильтр по периоду"))
        for text, key in ((_("За всё время"), "all"),
                          (_("Сегодня"), "today"),
                          (_("Неделя"), "week"),
                          (_("Месяц"), "month")):
            self._period_combo.addItem(text, key)
        bar.addWidget(self._period_combo)

        self._issues_box = QCheckBox(_("Только с замечаниями"), self)
        self._issues_box.setAccessibleName(_("Только с замечаниями"))
        bar.addStretch(1)
        # Галочка отдельной строкой: в ряду с тремя списками не помещается.
        column = QVBoxLayout()
        column.addLayout(bar)
        column.addWidget(self._issues_box)

        self._disk_combo.currentIndexChanged.connect(
            lambda _i: self._on_filter_changed())
        self._kind_combo.currentIndexChanged.connect(
            lambda _i: self._on_filter_changed())
        self._period_combo.currentIndexChanged.connect(
            lambda _i: self._on_filter_changed())
        self._issues_box.toggled.connect(
            lambda _c: self._on_filter_changed())
        return column

    def _make_state_page(self, text: str, btn_text: str):
        """Центрированная страница состояния: текст + одна кнопка."""
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addStretch(1)
        lab = QLabel(text, w)
        lab.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lab.setWordWrap(True)
        lay.addWidget(lab)
        btn = QPushButton(btn_text, w)
        btn.setAccessibleName(btn_text)
        btn.setStyleSheet(secondary_button_qss())
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(btn)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(1)
        return w, lab, btn

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """Перечитать историю с текущими фильтрами.

        Список пересобирается — выбор восстанавливается по id, иначе
        showEvent/таймер сбрасывали бы открытый отчёт (R7-фикс).
        """
        if self._db_broken():
            self._show_state("error")
            return
        keep_id = (self._current_row or {}).get("id")
        narrow_report = self._narrow_report
        try:
            rows, more = self._fetch_loaded()
        except Exception:
            logger.exception("CheckHistoryView.refresh: all_checks failed")
            self._show_state("error")
            return
        self._remember_rows(rows)
        self._rebuild_combos()
        if not rows:
            self._rows = []
            self._row_by_id = {}
            self._current_row = None
            self._list.clear()
            self._report.clear()
            active = self._current_filters()["active"]
            self._show_state("notfound" if active else "empty")
            return
        self._populate(rows, reset=True, more=more)
        self._shown = self._signature(rows)
        self._show_state("content")
        if keep_id is not None and self._select_in_list(keep_id):
            # Выбор открывает отчёт — в узком окне не уводить из списка.
            self._narrow_report = narrow_report
        self._apply_layout_mode()

    def _auto_refresh(self) -> None:
        """По таймеру: без новостей не пересобирать — прокрутка списка и
        отчёта сбивалась бы каждую минуту посреди чтения."""
        if not self._db_broken():
            try:
                rows, _more = self._fetch_loaded()
            except Exception:
                logger.exception("CheckHistoryView: auto refresh failed")
                rows = None
            if rows and self._signature(rows) == self._shown:
                return
        self.refresh()

    def _fetch_loaded(self) -> tuple[list[dict], bool]:
        """Все уже открытые страницы («Показать ещё») и есть ли дальше."""
        rows: list[dict] = []
        for offset in range(0, self._offset + 1, self._limit):
            page = self._fetch(offset=offset)
            rows += page
            if len(page) < self._limit:
                return rows, False
        return rows, True

    def _signature(self, rows: list) -> list:
        return [self._now().astimezone().date()] + [
            (r.get("id"), r.get("result"), self._is_connected(r))
            for r in rows if isinstance(r, dict)]

    def select_check(self, check_id) -> None:
        """Выделить запись в списке и открыть её отчёт."""
        if self._select_in_list(check_id):
            return
        # запись может быть отфильтрована — сбросить фильтры и искать снова
        self._reset_filters()
        self.refresh()
        if self._select_in_list(check_id):
            return
        fn = getattr(self._history, "check_by_id", None)
        row = None
        if callable(fn):
            try:
                row = fn(check_id)
            except Exception:
                logger.exception("CheckHistoryView.select_check failed")
        if isinstance(row, dict):
            row["connected"] = self._is_connected(row)
            self._show_row(row)

    def set_filter(self, serial: Optional[str] = None,
                   kind: Optional[str] = None) -> None:
        """Проставить фильтры «диск»/«вид» и обновить список."""
        if serial is not None:
            i = self._disk_combo.findData(serial)
            if i < 0:
                self._disk_combo.addItem(str(serial), serial)
                i = self._disk_combo.findData(serial)
            self._disk_combo.setCurrentIndex(i)
        if kind is not None:
            i = self._kind_combo.findData(kind)
            if i < 0:
                self._kind_combo.addItem(kind_title(str(kind)), kind)
                i = self._kind_combo.findData(kind)
            self._kind_combo.setCurrentIndex(i)
        self.refresh()

    # ------------------------------------------------------------------
    # Фильтры
    # ------------------------------------------------------------------

    def _on_filter_changed(self) -> None:
        self._offset = 0
        self.refresh()

    def _reset_filters(self) -> None:
        self._offset = 0
        for combo in (self._disk_combo, self._kind_combo, self._period_combo):
            combo.blockSignals(True)
            combo.setCurrentIndex(0)
            combo.blockSignals(False)
        self._issues_box.blockSignals(True)
        self._issues_box.setChecked(False)
        self._issues_box.blockSignals(False)

    def _reset_filters_and_refresh(self) -> None:
        self._reset_filters()
        self.refresh()

    def _current_filters(self) -> dict:
        """Активные фильтры -> kwargs для ``all_checks`` + флаг ``active``."""
        serial = self._disk_combo.currentData()
        kind = self._kind_combo.currentData()
        period = self._period_combo.currentData()
        now = self._now()
        if period == "today":
            # полночь по местному времени; в базе — строки UTC
            since = now.astimezone().replace(
                hour=0, minute=0, second=0, microsecond=0,
            ).astimezone(datetime.timezone.utc).isoformat()
        elif period == "week":
            since = (now - datetime.timedelta(days=7)).isoformat()
        elif period == "month":
            since = (now - datetime.timedelta(days=30)).isoformat()
        else:
            since = None
        only = bool(self._issues_box.isChecked())
        return {
            "serial": serial or None,
            "kind": kind or None,
            "since_iso": since,
            "only_issues": only,
            "active": bool(serial or kind or since or only),
        }

    def _fetch(self, offset: int) -> list[dict]:
        f = self._current_filters()
        return list(self._history.all_checks(
            serial=f["serial"], kind=f["kind"], since_iso=f["since_iso"],
            only_issues=f["only_issues"], limit=self._limit, offset=offset))

    def _rebuild_combos(self) -> None:
        """Пересобрать списки дисков/видов, сохранив выбор."""
        # диски — из checked_disks() (disk_info) или накопленных строк
        disks: list = []
        fn = getattr(self._history, "checked_disks", None)
        if callable(fn):
            try:
                disks = list(fn() or [])
            except Exception:
                disks = []
        if not disks:
            disks = [{"serial": s, "model": m}
                     for s, m in self._seen_disks.items()]
        cur = self._disk_combo.currentData()
        self._disk_combo.blockSignals(True)
        self._disk_combo.clear()
        self._disk_combo.addItem(_("Все диски"), None)
        for d in disks:
            serial = str(d.get("serial") or "")
            if not serial:
                continue
            model = str(d.get("model") or "").strip()
            tail = serial[-4:]
            label = (f"{model} · …{tail}" if model
                     else _("Диск …{tail}").format(tail=tail))
            self._disk_combo.addItem(label, serial)
        i = self._disk_combo.findData(cur)
        self._disk_combo.setCurrentIndex(i if i >= 0 else 0)
        self._disk_combo.blockSignals(False)

        # виды — из check_kinds() или накопленных; группы по category
        kinds: list = []
        fn = getattr(self._history, "check_kinds", None)
        if callable(fn):
            try:
                kinds = [k for k in (fn() or []) if isinstance(k, str)]
            except Exception:
                kinds = []
        if not kinds:
            kinds = list(self._seen_kinds)
        cur = self._kind_combo.currentData()
        self._kind_combo.blockSignals(True)
        self._kind_combo.clear()
        self._kind_combo.addItem(_("Проверки и действия"), None)
        for category, header in (("check", _("Проверки")),
                                 ("action", _("Действия"))):
            group = [k for k in kinds
                     if kind_info(k).category == category]
            if not group:
                continue
            self._kind_combo.addItem(f"— {header} —", None)
            item = self._kind_combo.model().item(self._kind_combo.count() - 1)
            if item is not None:
                item.setEnabled(False)
            for k in group:
                self._kind_combo.addItem(kind_title(k), k)
        i = self._kind_combo.findData(cur)
        self._kind_combo.setCurrentIndex(i if i >= 0 else 0)
        self._kind_combo.blockSignals(False)

    # ------------------------------------------------------------------
    # Список
    # ------------------------------------------------------------------

    def _remember_rows(self, rows: list) -> None:
        """Накопить известные диски/виды — запас для фильтров без
        checked_disks()/check_kinds() у хранилища."""
        for row in rows:
            if not isinstance(row, dict):
                continue
            s = str(row.get("serial") or "")
            if s and s not in self._seen_disks:
                self._seen_disks[s] = str(row.get("model") or "")
            k = str(row.get("kind") or "")
            if k and k not in self._seen_kinds:
                self._seen_kinds.append(k)

    def _populate(self, rows: list, *, reset: bool, more: bool) -> None:
        if reset:
            self._list.clear()
            self._rows = []
            self._row_by_id = {}
            self._current_row = None
            self._last_group = None
            self._narrow_report = False
            self._report.clear()
        today = self._now().astimezone().date()
        for row in rows:
            if not isinstance(row, dict):
                continue
            row["connected"] = self._is_connected(row)
            explained = explain(row)
            group = _group_label(_parse_started(row), today)
            if group != self._last_group:
                self._list.addItem(_header_item(group))
                self._last_group = group
            item = QListWidgetItem()
            item.setSizeHint(QSize(100, _ITEM_HEIGHT))
            item.setData(Qt.ItemDataRole.UserRole, row.get("id"))
            self._list.addItem(item)
            self._list.setItemWidget(
                item, _ResultItem(row, explained, self._list))
            self._rows.append(row)
            self._row_by_id[row.get("id")] = row
        if more:
            item = QListWidgetItem(_("Показать ещё"))
            item.setData(Qt.ItemDataRole.UserRole, _MORE_TAG)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            f = item.font()
            f.setBold(True)
            item.setFont(f)
            item.setForeground(QBrush(QColor(semantic("link"))))
            item.setSizeHint(QSize(100, 30))
            self._list.addItem(item)

    def _load_more(self, item: QListWidgetItem) -> None:
        idx = self._list.row(item)
        if idx >= 0:
            self._list.takeItem(idx)
        self._offset += self._limit
        try:
            rows = self._fetch(offset=self._offset)
        except Exception:
            logger.exception("CheckHistoryView._load_more failed")
            return
        self._populate(rows, reset=False, more=len(rows) >= self._limit)
        self._shown = self._signature(self._rows)

    def _select_in_list(self, check_id) -> bool:
        for i in range(self._list.count()):
            item = self._list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == check_id:
                self._list.setCurrentItem(item)
                return True
        return False

    # ------------------------------------------------------------------
    # Отчёт
    # ------------------------------------------------------------------

    def _on_current_changed(self, item, _prev) -> None:
        for it in (item, _prev):
            w = self._list.itemWidget(it) if it is not None else None
            if isinstance(w, _ResultItem):
                w.set_selected(it is item)
        if item is None:
            return
        cid = item.data(Qt.ItemDataRole.UserRole)
        if cid is None or cid == _MORE_TAG:
            return
        row = self._row_by_id.get(cid)
        if row is not None:
            self._show_row(row)

    def _on_item_clicked(self, item) -> None:
        cid = item.data(Qt.ItemDataRole.UserRole)
        if cid == _MORE_TAG:
            self._load_more(item)
            return
        row = self._row_by_id.get(cid)
        if row is not None:
            self._show_row(row)

    def _previous_row(self, row: dict) -> Optional[dict]:
        fn = getattr(self._history, "previous_check", None)
        if not callable(fn):
            return None
        try:
            return fn(row)
        except Exception:
            logger.exception("CheckHistoryView.previous_check failed")
            return None

    def _show_row(self, row: dict) -> None:
        self._current_row = row
        self._prev_row = self._previous_row(row)
        self._report.show_report(
            explain(row), row, [self._prev_row] if self._prev_row else [])
        self._narrow_report = True
        self._apply_layout_mode()

    def _back_to_list(self) -> None:
        self._narrow_report = False
        self._apply_layout_mode()

    # ------------------------------------------------------------------
    # Действия отчёта (browser/pdf/json/copy/repeat)
    # ------------------------------------------------------------------

    def _on_action(self, action: str) -> None:
        row = self._current_row
        if action == "repeat":
            if row is not None:
                self.repeat_requested.emit(str(row.get("device") or ""),
                                           str(row.get("kind") or ""))
            return
        if row is None:
            return
        # ленивые импорты: check_report/report_actions нужны только здесь
        from core import check_report
        from ui import report_actions

        explained = explain(row)
        prev = self._prev_row
        if action == "browser":
            report_actions.open_in_browser(
                check_report.to_html(explained, row, prev),
                check_report.report_filename(row, "html"))
        elif action == "pdf":
            report_actions.save_pdf(
                self, check_report.to_html(explained, row, prev,
                                           simple=True),
                check_report.report_filename(row, "pdf"))
        elif action == "json":
            report_actions.save_json(
                self, check_report.to_json(row, explained, prev,
                                           self._support_bundle(row)),
                check_report.report_filename(row, "json"))
        elif action == "copy":
            report_actions.copy_text(check_report.to_text(explained, row))
            self._copied.set_status("ok", _("Скопировано"))
            self._copied.show()
            QTimer.singleShot(3000, self._copied.hide)

    def _support_bundle(self, row: dict) -> Optional[bytes]:
        """Данные о диске для поддержки: только полная проверка и только
        если диск сейчас подключён (план, раздел 2.D)."""
        if row.get("kind") != "full_check" or not self._is_connected(row):
            return None
        serial = _usable_serial(row.get("serial"))
        snap = next((d for d in self._devices.all_devices()
                     if serial and _usable_serial(d.serial) == serial), None)
        if snap is None:
            return None
        try:
            from core.diagnostic_bundle import build_bundle
            # Путь берём у подключённого диска: sda мог стать sdb.
            return build_bundle(snap.path, snap=snap,
                                history_store=self._history)
        except Exception:
            logger.exception("CheckHistoryView: support bundle failed")
            return None

    # ------------------------------------------------------------------
    # Доступность базы / подключение диска
    # ------------------------------------------------------------------

    def _db_broken(self) -> bool:
        """База недоступна: нет all_checks или хранилище не открыто."""
        if not callable(getattr(self._history, "all_checks", None)):
            return True
        try:
            conn = getattr(self._history, "_conn", "unknown")
        except Exception:
            return True
        return conn is None

    def _is_connected(self, row: dict) -> bool:
        """Диск записи сейчас подключён: серийник есть в all_devices();
        при пустом серийнике — сравнение по пути устройства."""
        fn = getattr(self._devices, "all_devices", None)
        if not callable(fn):
            return True
        try:
            devs = list(fn())
        except Exception:
            return True
        serial = _usable_serial(row.get("serial"))
        if serial:
            return any(_usable_serial(getattr(d, "serial", "")) == serial
                       for d in devs)
        device = str(row.get("device") or "")
        return any(getattr(d, "path", "") == device for d in devs)

    # ------------------------------------------------------------------
    # Состояния и узкий режим
    # ------------------------------------------------------------------

    def _show_state(self, name: str) -> None:
        if name == "error":
            self._error_detail.setText(
                str(getattr(self._history, "_db_path", "") or ""))
        page = {"content": self._content_page,
                "empty": self._page_empty,
                "notfound": self._page_notfound,
                "error": self._page_error}[name]
        self._stack.setCurrentWidget(page)

    def resizeEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().resizeEvent(event)
        self._apply_layout_mode()

    def resize(self, *args) -> None:  # noqa: N802 — Qt API
        # resizeEvent на ещё не показанном виджете не приходит —
        # применяем режим и по прямому вызову resize()
        super().resize(*args)
        self._apply_layout_mode()

    def _apply_layout_mode(self) -> None:
        """< _NARROW_WIDTH: только список ИЛИ отчёт с «← К списку»."""
        narrow = self.width() < _NARROW_WIDTH
        if narrow:
            if self._narrow_report:
                self._back_btn.show()
                self._list_panel.hide()
                self._report_panel.show()
            else:
                self._back_btn.hide()
                self._report_panel.hide()
                self._list_panel.show()
        else:
            self._back_btn.hide()
            self._list_panel.show()
            self._report_panel.show()

    # ------------------------------------------------------------------
    # Периодическое обновление
    # ------------------------------------------------------------------

    def showEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().showEvent(event)
        self.refresh()
        self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 — Qt API
        super().hideEvent(event)
        self._timer.stop()
