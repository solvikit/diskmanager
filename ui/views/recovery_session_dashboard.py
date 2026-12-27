"""ui/views/recovery_session_dashboard.py — Recovery Session Dashboard (TODO 13.7).

Read-only panel showing the history of SMART self-test / recovery sessions
stored in HistoryStore.recovery_sessions().

Layout:
  - Title group box
  - Table: started_at | operation | outcome | duration | details
  - Empty-state banner when no sessions recorded

Design invariants:
  - Read-only. No privileged I/O.
  - Injected via set_history_store() / set_device().
  - Outcome colour coding: passed=green, failed=red, aborted=orange, pending=grey.
"""

from __future__ import annotations

import logging
from typing import Optional, TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.freshness import local_time
from core.i18n import _
from ui.theme_helpers import themed, semantic, secondary_button_qss

if TYPE_CHECKING:
    from core.history_store import HistoryStore

logger = logging.getLogger(__name__)

_OUTCOME_COLOR = {
    "passed":  semantic("ok"),
    "failed":  semantic("error"),
    "aborted": semantic("warn"),
    "pending": semantic("muted"),
}

_OPERATION_LABELS = {
    "short":      "Short Self-test",
    "long":       "Long Self-test",
    "conveyance": "Conveyance Self-test",
    "abort":      "Abort Self-test",
}

_MAX_SESSIONS = 20


def _duration_str(started: str, finished: str | None) -> str:
    """Compute human-readable duration between two ISO-8601 strings."""
    if not finished or not started:
        return "—"
    try:
        from datetime import datetime, timezone
        fmt = "%Y-%m-%dT%H:%M:%S"
        s = datetime.fromisoformat(started.replace("Z", "+00:00"))
        f = datetime.fromisoformat(finished.replace("Z", "+00:00"))
        delta = int((f - s).total_seconds())
        if delta < 0:
            return "—"
        if delta < 60:
            return _("{s} с").format(s=delta)
        if delta < 3600:
            return _("{m} мин").format(m=delta // 60)
        return _("{h} ч {m} мин").format(h=delta // 3600, m=(delta % 3600) // 60)
    except Exception:
        return "—"


class RecoverySessionDashboard(QWidget):
    """Read-only table of past recovery/selftest sessions from HistoryStore."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._history_store: Optional["HistoryStore"] = None
        self._device: Optional[str] = None
        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store: "HistoryStore") -> None:
        self._history_store = store

    def set_device(self, path: str) -> None:
        self._device = path
        self._refresh()

    def refresh(self) -> None:
        self._refresh()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(8)

        # Header row
        hdr_row = QHBoxLayout()
        title = QLabel(_("История сессий диагностики / восстановления"))
        title.setStyleSheet(themed("font-weight: bold; font-size: 13px; color: #2c3e50;"))
        hdr_row.addWidget(title)
        hdr_row.addStretch()
        self._btn_refresh = QPushButton(_("Обновить"))
        self._btn_refresh.setMinimumWidth(90)
        self._btn_refresh.setStyleSheet(secondary_button_qss())
        self._btn_refresh.clicked.connect(self._refresh)
        hdr_row.addWidget(self._btn_refresh)
        root.addLayout(hdr_row)

        # Empty-state banner
        self._banner = QLabel(_("История сессий пуста. Запустите диагностику в разделе «Repair»."))
        self._banner.setWordWrap(True)
        self._banner.setStyleSheet(themed(
            "padding: 8px 12px; border-radius: 4px; font-size: 12px;"
            "background: #eaf4fb; color: #2980b9;"
        ))
        root.addWidget(self._banner)

        # Sessions table
        self._table = QTableWidget()
        self._table.setColumnCount(5)
        self._table.setHorizontalHeaderLabels([
            _("Начало"), _("Операция"), _("Результат"), _("Длительность"), _("Детали"),
        ])
        self._table.horizontalHeader().setStretchLastSection(True)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._table.setAlternatingRowColors(True)
        self._table.verticalHeader().setVisible(False)
        self._table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._table.setVisible(False)
        root.addWidget(self._table)

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _refresh(self) -> None:
        if not self._history_store or not self._device:
            self._show_banner(_("Выберите устройство для просмотра истории сессий."))
            return

        try:
            sessions = self._history_store.recovery_sessions(
                self._device, limit=_MAX_SESSIONS
            )
        except Exception:
            logger.exception("RecoverySessionDashboard._refresh failed")
            self._show_banner(_("Ошибка при чтении истории сессий."))
            return

        if not sessions:
            self._show_banner(
                _("История сессий пуста. Запустите диагностику в разделе «Repair».")
            )
            return

        self._banner.setVisible(False)
        self._table.setVisible(True)
        self._populate_table(sessions)

    def _show_banner(self, text: str) -> None:
        self._banner.setText(text)
        self._banner.setVisible(True)
        self._table.setVisible(False)

    def _populate_table(self, sessions: list[dict]) -> None:
        self._table.setRowCount(0)
        for row_idx, sess in enumerate(sessions):
            self._table.insertRow(row_idx)

            started = local_time(sess.get("started_at", ""), seconds=True)
            operation = _OPERATION_LABELS.get(
                sess.get("operation", ""), sess.get("operation", "—")
            )
            outcome = sess.get("outcome", "pending")
            duration = _duration_str(
                sess.get("started_at", ""), sess.get("finished_at")
            )
            details = sess.get("details", {})
            detail_text = details.get("message") or details.get("status") or (
                ", ".join(f"{k}={v}" for k, v in list(details.items())[:3])
                if details else "—"
            )

            cells = [started, operation, outcome, duration, detail_text]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 2:  # outcome column
                    color = _OUTCOME_COLOR.get(outcome, semantic("muted"))
                    item.setForeground(QColor(color))
                    font = QFont()
                    font.setBold(True)
                    item.setFont(font)
                self._table.setItem(row_idx, col, item)

        self._table.resizeColumnsToContents()
