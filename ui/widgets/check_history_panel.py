"""Панель «История проверок»: все прогоны тестов диска с датами и изменением.

Данные — из history.db по серийному номеру диска (core.check_recorder).
Только чтение: диск не трогается.
"""
from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from core.check_kinds import kind_title
from core.freshness import local_time
from core.i18n import N_, _
from ui.theme_helpers import semantic

logger = logging.getLogger(__name__)

_RESULTS = {"passed": N_("без ошибок"), "failed": N_("есть ошибки"), "aborted": N_("прервана"),
            "partial": N_("частично"), "info": N_("измерение"), "warning": N_("есть замечания")}


def _fmt_date(iso: str, estimated: bool) -> str:
    return local_time(iso) + (" ~" if estimated else "")


def _change_text(changes: dict) -> str:
    if not changes:
        return "—"
    parts = [f"{m}: {v['prev']} → {v['now']}" for m, v in list(changes.items())[:3]]
    return "; ".join(parts) + (" …" if len(changes) > 3 else "")


class CheckHistoryPanel(QGroupBox):
    """Панель истории проверок текущего диска (вкладка «Диагностика»).

    Двойной щелчок по строке — open_requested(id проверки) → раздел
    «История проверок» открывает эту запись (R7).
    """

    open_requested = pyqtSignal(int)

    def __init__(self, history_store=None, parent=None) -> None:
        super().__init__(_("История проверок"), parent)
        self._store = history_store
        self._device = ""
        lay = QVBoxLayout(self)

        self._summary = QLabel()
        self._summary.setWordWrap(True)
        lay.addWidget(self._summary)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(
            [_("Дата"), _("Проверка"), _("Итог"), _("Что изменилось с прошлого раза")])
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._table.setMinimumHeight(160)
        self._table.cellDoubleClicked.connect(self._on_double_clicked)
        lay.addWidget(self._table)

        row = QHBoxLayout()
        self._note = QLabel(_("~ дата оценена по часам работы диска (из журнала самого диска)"))
        self._note.setStyleSheet(f"color: {semantic('muted')}; font-size: 11px;")
        row.addWidget(self._note)
        row.addStretch()
        btn = QPushButton(_("Обновить"))
        btn.clicked.connect(self.refresh)
        row.addWidget(btn)
        lay.addLayout(row)

    def _get_store(self):
        if self._store is not None:
            return self._store
        from core.check_recorder import _get_store
        return _get_store()

    def set_device(self, path: str) -> None:
        self._device = path
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 — свежие данные при каждом показе
        super().showEvent(event)
        self.refresh()

    def refresh(self) -> None:
        self._table.setRowCount(0)
        if not self._device:
            self._summary.setText("")
            return
        try:
            from core.check_recorder import diff_latest
            store = self._get_store()
            mark = None
            try:
                # Итоги карты пишутся под «media:<метка>» — поднимаем их
                # в истории устройства по текущей метке носителя.
                from core.media_identity import media_mark as _mm
                mark = _mm(self._device) or None
            except Exception:
                pass
            rows = store.checks(self._device, limit=200, media_mark=mark)
            series = store.error_count_series(self._device)
            events = store.error_events(self._device)
        except Exception:
            logger.exception("CheckHistoryPanel.refresh failed")
            self._summary.setText(_("История проверок недоступна."))
            return

        self._summary.setText(self._summary_text(series, events))
        changes = {k: diff_latest([r for r in rows if r["kind"] == k])
                   for k in {r["kind"] for r in rows}}
        latest_of_kind: dict = {}
        for r in rows:  # новые первыми: первая встреча вида — самый свежий прогон
            latest_of_kind.setdefault(r["kind"], r["started_at"])
        for r in rows:
            i = self._table.rowCount()
            self._table.insertRow(i)
            fresh = latest_of_kind[r["kind"]] == r["started_at"]
            cells = [
                _fmt_date(r["started_at"], r["source"] == "disk"),
                kind_title(r["kind"]),
                _(_RESULTS.get(r["result"], r["result"])),
                _change_text(changes[r["kind"]].get("changes", {})) if fresh else "",
            ]
            for c, text in enumerate(cells):
                cell = QTableWidgetItem(text)
                if c == 0:
                    # id записи — для open_requested при двойном щелчке (R7)
                    cell.setData(Qt.ItemDataRole.UserRole, r["id"])
                self._table.setItem(i, c, cell)
        if not rows:
            self._table.insertRow(0)
            self._table.setItem(0, 3, QTableWidgetItem(
                _("Пока нет записей: они появятся после первой проверки.")))

    def _on_double_clicked(self, row: int, _col: int) -> None:
        cell = self._table.item(row, 0)
        if cell is None:
            return
        cid = cell.data(Qt.ItemDataRole.UserRole)
        if isinstance(cid, int):
            self.open_requested.emit(cid)

    @staticmethod
    def _summary_text(series: list, events: list) -> str:
        if not series and not events:
            return _("Журнал ошибок диска: данных пока нет (появятся при следующем опросе).")
        old = sum(1 for _e in events)
        if len(series) > 1:
            return _("Журнал ошибок диска: счётчик ошибок РАСТЁТ — было {a}, стало {b}.").format(
                a=series[0][1], b=series[-1][1])
        total = series[-1][1] if series else old
        return _("Журнал ошибок диска: записей {n}, счётчик ошибок {c} — с начала наблюдения не растёт.").format(
            n=old, c=total)
