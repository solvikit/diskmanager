"""ui/views/confidence_timeline.py — Confidence Degradation Timeline (TODO 13.5).

Inline pure-Qt sparkline widget showing historical confidence scores from
HistoryStore.prognosis_history().  No external libraries required.

Design:
  - X axis: time (oldest → newest), up to 30 prognosis records
  - Y axis: confidence 0–100
  - Line colour follows risk: Low=green, Moderate=orange, High=darkorange,
    Critical=red, Unknown=grey
  - Dot at each data point (filled circle), larger dot = newest
  - Dashed horizontal guide lines at 25, 50, 75
  - Risk-coloured area fill under the line (semi-transparent)
  - Tooltip-style label at hover (mouse tracking)
  - Falls back gracefully: "Недостаточно данных" label when < 2 points
"""

from __future__ import annotations

import logging
from typing import Optional, TYPE_CHECKING

from PyQt6.QtCore import QPoint, QRect, QSize, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygon,
)
from PyQt6.QtWidgets import QSizePolicy, QToolTip, QWidget

from core.freshness import local_time
from core.i18n import _
from ui.theme_helpers import semantic

if TYPE_CHECKING:
    from core.history_store import HistoryStore

logger = logging.getLogger(__name__)

_MAX_POINTS = 30

_RISK_LINE_COLOR = {
    "Low":      QColor(semantic("ok")),
    "Moderate": QColor(semantic("warn")),
    "High":     QColor(semantic("warn")),
    "Critical": QColor(semantic("error")),
    "Unknown":  QColor(semantic("muted")),
}
_RISK_FILL_ALPHA = 40   # 0-255


class ConfidenceTimelineWidget(QWidget):
    """Sparkline showing prognosis confidence over time for one device."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._history_store: Optional["HistoryStore"] = None
        self._device: Optional[str] = None
        self._points: list[dict] = []   # list of {ts, confidence, risk}

        self.setMinimumHeight(80)
        self.setMinimumWidth(200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self._hover_idx: Optional[int] = None

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store: "HistoryStore") -> None:
        # Persistent History Store (TODO 13.1)
        self._history_store = store

    def set_device(self, path: str) -> None:
        self._device = path
        self._reload()

    def reload(self) -> None:
        self._reload()

    # ------------------------------------------------------------------
    # Data loading
    # ------------------------------------------------------------------

    def _reload(self) -> None:
        self._points = []
        if not self._history_store or not self._device:
            self.update()
            return
        try:
            rows = self._history_store.prognosis_history(self._device, limit=_MAX_POINTS)
            # rows are newest-first — reverse to oldest-first for chart
            rows = list(reversed(rows))
            self._points = [
                {
                    "ts":         local_time(r.get("timestamp", "")),
                    "confidence": int(r.get("confidence", 0)),
                    "risk":       r.get("risk", "Unknown"),
                }
                for r in rows
            ]
        except Exception:
            logger.exception("ConfidenceTimelineWidget._reload failed")
        self.update()

    # ------------------------------------------------------------------
    # Qt painting
    # ------------------------------------------------------------------

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        self._draw(painter)
        painter.end()

    def _draw(self, p: QPainter) -> None:
        w = self.width()
        h = self.height()
        pad_l, pad_r, pad_t, pad_b = 38, 12, 10, 22

        # Background
        p.fillRect(0, 0, w, h, QColor(semantic("subtle_bg")))

        inner_w = w - pad_l - pad_r
        inner_h = h - pad_t - pad_b

        # Y axis labels & guide lines
        p.setFont(QFont("monospace", 8))
        p.setPen(QPen(QColor(semantic("border")), 1, Qt.PenStyle.DashLine))
        for level in (25, 50, 75):
            y = pad_t + inner_h - int(level / 100 * inner_h)
            p.drawLine(pad_l, y, pad_l + inner_w, y)
            p.setPen(QColor(semantic("muted")))
            p.drawText(QRect(0, y - 8, pad_l - 4, 16), Qt.AlignmentFlag.AlignRight, str(level))
            p.setPen(QPen(QColor(semantic("border")), 1, Qt.PenStyle.DashLine))

        # Axes
        p.setPen(QPen(QColor(semantic("muted")), 1))
        p.drawLine(pad_l, pad_t, pad_l, pad_t + inner_h)
        p.drawLine(pad_l, pad_t + inner_h, pad_l + inner_w, pad_t + inner_h)

        if len(self._points) < 2:
            # Not enough data label
            p.setPen(QColor(semantic("muted")))
            p.setFont(QFont("sans-serif", 10))
            p.drawText(
                QRect(pad_l, pad_t, inner_w, inner_h),
                Qt.AlignmentFlag.AlignCenter,
                _("Недостаточно данных для графика"),
            )
            return

        n = len(self._points)

        def _px(i: int) -> int:
            return pad_l + int(i / (n - 1) * inner_w)

        def _py(conf: int) -> int:
            return pad_t + inner_h - int(max(0, min(conf, 100)) / 100 * inner_h)

        # Determine dominant colour (last point's risk)
        last_risk = self._points[-1]["risk"]
        line_color = _RISK_LINE_COLOR.get(last_risk, _RISK_LINE_COLOR["Unknown"])

        # Fill area under curve
        fill_color = QColor(line_color)
        fill_color.setAlpha(_RISK_FILL_ALPHA)
        poly = QPolygon()
        poly.append(QPoint(_px(0), pad_t + inner_h))
        for i, pt in enumerate(self._points):
            poly.append(QPoint(_px(i), _py(pt["confidence"])))
        poly.append(QPoint(_px(n - 1), pad_t + inner_h))
        p.setBrush(QBrush(fill_color))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(poly)

        # Line segments
        pen = QPen(line_color, 2)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        for i in range(n - 1):
            x1, y1 = _px(i), _py(self._points[i]["confidence"])
            x2, y2 = _px(i + 1), _py(self._points[i + 1]["confidence"])
            p.drawLine(x1, y1, x2, y2)

        # Dots
        for i, pt in enumerate(self._points):
            dot_color = _RISK_LINE_COLOR.get(pt["risk"], _RISK_LINE_COLOR["Unknown"])
            p.setBrush(QBrush(dot_color))
            p.setPen(QPen(QColor(semantic("badge_text")), 1))
            r = 5 if i == n - 1 else 3
            p.drawEllipse(QPoint(_px(i), _py(pt["confidence"])), r, r)

        # Hover marker
        if self._hover_idx is not None and 0 <= self._hover_idx < n:
            hx = _px(self._hover_idx)
            hy = _py(self._points[self._hover_idx]["confidence"])
            p.setBrush(QBrush(QColor(semantic("text"))))
            p.setPen(QPen(QColor(semantic("badge_text")), 1))
            p.drawEllipse(QPoint(hx, hy), 6, 6)

        # X axis: first and last timestamp labels
        p.setPen(QColor(semantic("muted")))
        p.setFont(QFont("sans-serif", 7))
        ts_first = self._points[0]["ts"]
        ts_last  = self._points[-1]["ts"]
        p.drawText(QRect(pad_l, h - pad_b, 80, pad_b), Qt.AlignmentFlag.AlignLeft, ts_first)
        p.drawText(QRect(w - pad_r - 80, h - pad_b, 80, pad_b), Qt.AlignmentFlag.AlignRight, ts_last)

    # ------------------------------------------------------------------
    # Mouse hover
    # ------------------------------------------------------------------

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if not self._points or len(self._points) < 2:
            self._hover_idx = None
            self.update()
            return

        pad_l, pad_r = 38, 12
        inner_w = self.width() - pad_l - pad_r
        n = len(self._points)
        mx = event.position().x() - pad_l

        # Find nearest point
        best = 0
        best_dist = float("inf")
        for i in range(n):
            px = int(i / (n - 1) * inner_w)
            d = abs(px - mx)
            if d < best_dist:
                best_dist = d
                best = i

        if best_dist < 20:
            self._hover_idx = best
            pt = self._points[best]
            QToolTip.showText(
                event.globalPosition().toPoint(),
                f"{pt['ts']}\n{_('Уверенность')}: {pt['confidence']}%\n{_('Риск')}: {pt['risk']}",
                self,
            )
        else:
            self._hover_idx = None
        self.update()

    def leaveEvent(self, _event) -> None:  # noqa: N802
        self._hover_idx = None
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(400, 100)
