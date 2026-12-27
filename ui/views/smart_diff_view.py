"""ui/views/smart_diff_view.py — SMART Diff View (TODO 13.2).

Shows a two-column diff between the latest and previous SMART snapshots
stored in HistoryStore:
  - Changed attributes highlighted (green = improved, red = worsened)
  - Temperature delta row
  - Power-on hours delta row
  - Health status change banner

Design invariants:
  - Read-only, no privileged I/O.
  - Falls back gracefully when Persistent History Store (TODO 13.1) has < 2 snapshots.
  - Does NOT import HistoryStore at module level — injected via set_history_store().
"""

from __future__ import annotations

import logging
from typing import Optional, TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.freshness import local_time
from core.i18n import _
from core.smart_attr_descriptions import get_description
from ui.theme_helpers import themed, semantic

if TYPE_CHECKING:
    from core.history_store import HistoryStore

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Colour palette
# ---------------------------------------------------------------------------

# Resolved per call — the palette can change when the theme does.
def _col_worse() -> QColor:    # red   — value increased (bad for error counters)
    return QColor(semantic("error"))

def _col_better() -> QColor:   # green — value decreased (good for error counters)
    return QColor(semantic("ok"))

def _col_neutral() -> QColor:  # unchanged
    return QColor(semantic("text"))

def _col_header() -> QColor:   # blue  — column headers
    return QColor(semantic("info"))

def _health_colors() -> dict:
    return {
        "Good":    (semantic("ok"), semantic("badge_text")),
        "Caution": (semantic("warn"), semantic("badge_text")),
        "Bad":     (semantic("error"), semantic("badge_text")),
        "Failed":  (semantic("error"), semantic("badge_text")),
        "Unknown": (semantic("muted_bg"), semantic("badge_text")),
    }


def _delta_text(delta: int | float) -> str:
    """Format a numeric delta with sign."""
    if delta > 0:
        return f"+{delta}"
    return str(delta)


# Attr IDs where an increase is *bad* (error/fault counters).
# Decrease = improvement.  Other attrs: treat increase as neutral (not shown red).
_ERROR_ATTR_IDS = {
    1, 5, 10, 11, 171, 172, 181, 182, 183, 184, 187, 188,
    196, 197, 198, 201,
}


class SmartDiffView(QWidget):
    """Widget that compares two consecutive SMART snapshots from HistoryStore."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._history_store: Optional["HistoryStore"] = None
        self._current_device: Optional[str] = None
        self._build_ui()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store: "HistoryStore") -> None:
        self._history_store = store

    def set_device(self, path: str) -> None:
        self._current_device = path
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

        # Status / info banner
        self._banner = QLabel(_("Для просмотра изменений нужно минимум 2 снимка SMART."))
        self._banner.setWordWrap(True)
        self._banner.setStyleSheet(themed(
            "padding: 6px 10px; border-radius: 4px; font-size: 12px;"
            "background: #eaf4fb; color: #2980b9;"
        ))
        root.addWidget(self._banner)

        # Health change row
        self._health_row = QWidget()
        health_row_layout = QHBoxLayout(self._health_row)
        health_row_layout.setContentsMargins(0, 0, 0, 0)
        health_row_layout.setSpacing(8)
        self._health_prev_lbl = QLabel("—")
        self._health_prev_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._health_prev_lbl.setFixedHeight(28)
        self._health_prev_lbl.setStyleSheet(themed(
            "border-radius: 4px; padding: 2px 10px; font-weight: bold;"
        ))
        arrow_lbl = QLabel("→")
        arrow_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._health_cur_lbl = QLabel("—")
        self._health_cur_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._health_cur_lbl.setFixedHeight(28)
        self._health_cur_lbl.setStyleSheet(themed(
            "border-radius: 4px; padding: 2px 10px; font-weight: bold;"
        ))
        health_row_layout.addStretch()
        health_row_layout.addWidget(QLabel(_("Состояние:")))
        health_row_layout.addWidget(self._health_prev_lbl)
        health_row_layout.addWidget(arrow_lbl)
        health_row_layout.addWidget(self._health_cur_lbl)
        health_row_layout.addStretch()
        self._health_row.setVisible(False)
        root.addWidget(self._health_row)

        # Delta summary row (temp + poh)
        self._summary_box = QGroupBox(_("Изменения параметров"))
        summary_layout = QHBoxLayout(self._summary_box)
        self._temp_delta_lbl  = QLabel("—")
        self._poh_delta_lbl   = QLabel("—")
        self._snap_ts_lbl     = QLabel("—")
        for lbl in (self._temp_delta_lbl, self._poh_delta_lbl, self._snap_ts_lbl):
            lbl.setStyleSheet(themed("font-size: 12px; color: #2c3e50;"))
        summary_layout.addWidget(QLabel(_("Температура:")))
        summary_layout.addWidget(self._temp_delta_lbl)
        summary_layout.addSpacing(20)
        summary_layout.addWidget(QLabel(_("Наработка:")))
        summary_layout.addWidget(self._poh_delta_lbl)
        summary_layout.addSpacing(20)
        summary_layout.addWidget(QLabel(_("Снимок:")))
        summary_layout.addWidget(self._snap_ts_lbl)
        summary_layout.addStretch()
        self._summary_box.setVisible(False)
        root.addWidget(self._summary_box)

        # Diff table with description panel
        self._diff_box = QGroupBox(_("Изменения SMART-атрибутов"))
        diff_outer = QHBoxLayout(self._diff_box)
        diff_outer.setContentsMargins(4, 4, 4, 4)
        diff_outer.setSpacing(0)

        # Horizontal splitter: table (left) + description panel (right)
        self._diff_splitter = QSplitter(Qt.Orientation.Horizontal)

        # --- Left: Diff table ---
        self._diff_table = QTableWidget()
        self._diff_table.setColumnCount(5)
        self._diff_table.setHorizontalHeaderLabels([
            _("ID"), _("Атрибут"), _("Было"), _("Стало"), _("Δ"),
        ])
        self._diff_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._diff_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._diff_table.setAlternatingRowColors(True)
        self._diff_table.verticalHeader().setVisible(False)
        self._diff_table.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

        # Fixed uniform column widths — same as diagnostics table for consistency
        hdr = self._diff_table.horizontalHeader()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)   # ID
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # Атрибут
        hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)   # Было
        hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)   # Стало
        hdr.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)   # Δ
        self._diff_table.setColumnWidth(0, 52)
        self._diff_table.setColumnWidth(2, 68)
        self._diff_table.setColumnWidth(3, 68)
        self._diff_table.setColumnWidth(4, 62)

        self._diff_table.currentCellChanged.connect(
            lambda cur_row, _cc, _pr, _pc: self._on_diff_row_selected(cur_row)
        )
        self._diff_splitter.addWidget(self._diff_table)

        # --- Right: description panel ---
        desc_widget = QWidget()
        desc_widget.setMinimumWidth(180)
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
        self._attr_desc_box.setPlaceholderText(_("← Выберите атрибут для описания"))
        self._attr_desc_box.setStyleSheet(themed(
            "QTextEdit {"
            "  font-size: 11px; border: 1px solid #dce0e5;"
            "  border-radius: 4px; background: #f9fafb; color: #2c3e50;"
            "  padding: 6px;"
            "}"
        ))
        self._attr_desc_box.setAcceptRichText(True)
        desc_layout.addWidget(self._attr_desc_box)

        self._diff_splitter.addWidget(desc_widget)
        self._diff_splitter.setSizes([480, 220])
        self._diff_splitter.setHandleWidth(4)

        diff_outer.addWidget(self._diff_splitter)
        self._diff_box.setVisible(False)
        root.addWidget(self._diff_box)

        root.addStretch()

    # ------------------------------------------------------------------
    # Refresh logic
    # ------------------------------------------------------------------

    def _refresh(self) -> None:
        if not self._history_store or not self._current_device:
            self._show_banner(_("Выберите устройство для просмотра истории изменений."))
            return

        latest, previous = self._history_store.latest_two_snapshots(self._current_device)

        if latest is None:
            self._show_banner(_("История SMART пуста. Подождите следующего цикла сканирования."))
            return

        if previous is None:
            ts = local_time(latest.get("timestamp", ""), seconds=True)
            self._show_banner(
                _("Пока только один снимок ({ts}). Изменения появятся после следующего сканирования.").format(ts=ts)
            )
            return

        self._banner.setVisible(False)
        self._render_diff(previous, latest)

    def _show_banner(self, text: str) -> None:
        self._banner.setText(text)
        self._banner.setVisible(True)
        self._health_row.setVisible(False)
        self._summary_box.setVisible(False)
        self._diff_box.setVisible(False)

    def _render_diff(self, prev: dict, latest: dict) -> None:
        # ----- Health banner -----
        h_prev = prev.get("health_status", "Unknown")
        h_cur  = latest.get("health_status", "Unknown")

        def _health_style(status: str) -> str:
            bg, fg = _health_colors().get(status, (semantic("muted"), semantic("badge_text")))
            return f"border-radius: 4px; padding: 2px 10px; font-weight: bold; background: {bg}; color: {fg};"

        self._health_prev_lbl.setText(h_prev)
        self._health_prev_lbl.setStyleSheet(themed(_health_style(h_prev)))
        self._health_cur_lbl.setText(h_cur)
        self._health_cur_lbl.setStyleSheet(themed(_health_style(h_cur)))
        self._health_row.setVisible(True)

        # ----- Summary row -----
        t_prev = prev.get("temperature_c")
        t_cur  = latest.get("temperature_c")
        if t_prev is not None and t_cur is not None:
            td = round(t_cur - t_prev, 1)
            t_text = f"{t_cur:.0f}°C ({_delta_text(td)}°C)"
            role = "error" if td > 0 else "ok" if td < 0 else "text"
            self._temp_delta_lbl.setStyleSheet(themed(
                f"font-size: 12px; color: {semantic(role)};"
            ))
        else:
            t_text = "—"
            self._temp_delta_lbl.setStyleSheet(themed("font-size: 12px; color: #7f8c8d;"))
        self._temp_delta_lbl.setText(t_text)

        p_prev = prev.get("power_on_hours")
        p_cur  = latest.get("power_on_hours")
        if p_prev is not None and p_cur is not None:
            pd = p_cur - p_prev
            self._poh_delta_lbl.setText(_("{n:,} ч ({d} ч)").format(n=p_cur, d=_delta_text(pd)))
        else:
            self._poh_delta_lbl.setText("—")

        ts = local_time(latest.get("timestamp", ""), seconds=True)
        self._snap_ts_lbl.setText(ts)
        self._summary_box.setVisible(True)

        # ----- Attribute diff table -----
        prev_attrs: dict[int, dict] = {
            a["id"]: a for a in prev.get("attributes", [])
        }
        cur_attrs: dict[int, dict] = {
            a["id"]: a for a in latest.get("attributes", [])
        }

        all_ids = sorted(set(prev_attrs) | set(cur_attrs))
        changed_rows: list[tuple] = []

        for attr_id in all_ids:
            p = prev_attrs.get(attr_id)
            c = cur_attrs.get(attr_id)
            if p is None or c is None:
                continue
            raw_prev = int(p.get("raw", 0))
            raw_cur  = int(c.get("raw", 0))
            if raw_prev == raw_cur:
                continue
            delta = raw_cur - raw_prev
            name = c.get("name") or p.get("name") or f"ID {attr_id}"
            changed_rows.append((attr_id, name, raw_prev, raw_cur, delta))

        self._diff_table.setRowCount(0)

        if not changed_rows:
            self._diff_box.setVisible(False)
            self._banner.setText(_("Атрибуты SMART не изменились с последнего снимка."))
            self._banner.setVisible(True)
            return

        self._banner.setVisible(False)
        for row_idx, (attr_id, name, raw_prev, raw_cur, delta) in enumerate(changed_rows):
            self._diff_table.insertRow(row_idx)

            # Determine colour: for error counters increase=bad, decrease=good
            if attr_id in _ERROR_ATTR_IDS:
                colour = _col_worse() if delta > 0 else _col_better()
            else:
                colour = _col_neutral()

            cells = [str(attr_id), name, str(raw_prev), str(raw_cur), _delta_text(delta)]
            for col, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if col == 4:
                    item.setForeground(colour)
                    font = QFont()
                    font.setBold(True)
                    item.setFont(font)
                self._diff_table.setItem(row_idx, col, item)

        self._diff_box.setVisible(True)

    def _on_diff_row_selected(self, row: int) -> None:
        """Update description panel when user selects a diff row."""
        if row < 0:
            self._attr_desc_box.setPlaceholderText(_("← Выберите атрибут для описания"))
            self._attr_desc_box.clear()
            return
        id_item = self._diff_table.item(row, 0)
        name_item = self._diff_table.item(row, 1)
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
                    f"<span style='color:#e67e22;'>⚠ </span>"
                    f"<span style='color:#7f8c8d;font-size:10px;'>{info['watch']}</span>"
                )
            )
        self._attr_desc_box.setHtml("<br>".join(lines))
