"""ui/widgets/surface_map.py — карта результата проверки поверхности диска.

Каждая клетка — один или несколько прочитанных блоков; цвет клетки — класс
задержки чтения (``core.surface_scan.classify``). Все цвета берутся из
текущей палитры / ``ui.theme_helpers.semantic`` — литеральных ``#rrggbb``
в коде виджета нет.
"""
from __future__ import annotations

from math import ceil
from typing import Optional

from PyQt6.QtGui import QColor, QPainter, QPalette
from PyQt6.QtWidgets import QApplication, QSizePolicy, QWidget

from core.i18n import _
from core.surface_scan import BUCKET_LABELS
from ui.theme_helpers import semantic

_CELL = 7   # px — сторона клетки без зазора
_GAP = 1    # px — зазор между клетками
_PAD = 6    # px — отступ легенды от сетки

# Классы 0..2 — оттенки QPalette.Mid (чем быстрее блок, тем светлее/бледнее).
_MID_BLEND_PCT = {0: 35, 1: 65, 2: 100}


def _palette() -> QPalette:
    app = QApplication.instance()
    return app.palette() if app is not None else QPalette()


def _blend(color: QColor, toward: QColor, pct: int) -> QColor:
    """Blend *color* into *toward* by *pct* percent (0–100)."""
    return QColor(
        toward.red() + (color.red() - toward.red()) * pct // 100,
        toward.green() + (color.green() - toward.green()) * pct // 100,
        toward.blue() + (color.blue() - toward.blue()) * pct // 100,
    )


def bucket_color(cls: int) -> QColor:
    """Цвет клетки по классу задержки (0..6); cls < 0 — «ещё не проверено»."""
    pal = _palette()
    if cls in _MID_BLEND_PCT:
        return _blend(
            pal.color(QPalette.ColorRole.Mid),
            pal.color(QPalette.ColorRole.Base),
            _MID_BLEND_PCT[cls],
        )
    if cls == 3:
        return QColor(semantic("ok"))       # positive
    if cls == 4:
        return QColor(semantic("muted"))    # neutral
    if cls == 5:
        return QColor(semantic("warn"))     # >500 мс — медленный
    if cls == 6:
        return QColor(semantic("error"))    # красный «не читается»
    return pal.color(QPalette.ColorRole.AlternateBase)  # не проверено


class SurfaceMap(QWidget):
    """Карта поверхности: сетка клеток + легенда со счётчиками."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._buckets: list[int] = []
        self._total: int = 0
        self._counts: list[int] = [0] * len(BUCKET_LABELS)
        self.setAccessibleName(_("Карта поверхности диска"))
        self.setMinimumSize(200, 120)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_summary(self, buckets: list[int], total_blocks: int) -> None:
        """buckets — класс каждого прочитанного блока по порядку."""
        self._buckets = list(buckets)
        self._total = max(0, int(total_blocks))
        counts = [0] * len(BUCKET_LABELS)
        for cls in self._buckets:
            if 0 <= cls < len(counts):
                counts[cls] += 1
        self._counts = counts
        self.update()

    def legend_counts(self) -> list[int]:
        """Счётчики легенды: число блоков каждого класса."""
        return list(self._counts)

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------

    def _grid_geometry(self) -> tuple[int, int, int]:
        """(cols, rows, grid_height_px) сетки в текущем размере виджета."""
        fm = self.fontMetrics()
        legend_h = fm.height() * 2 + _PAD + 4
        grid_h = max(0, self.height() - legend_h)
        pitch = _CELL + _GAP
        cols = max(1, self.width() // pitch)
        rows = max(1, grid_h // pitch)
        return cols, rows, grid_h

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt API
        p = QPainter(self)
        p.fillRect(self.rect(), self.palette().color(QPalette.ColorRole.Window))

        cols, rows, grid_h = self._grid_geometry()
        total = max(self._total, len(self._buckets))
        capacity = cols * rows
        if total > 0 and capacity > 0:
            per = max(1, ceil(total / capacity))  # блоков на клетку
            n_cells = ceil(total / per)
            pitch = _CELL + _GAP
            buckets = self._buckets
            for c in range(n_cells):
                lo = c * per
                hi = min(lo + per, len(buckets))
                cls = max(buckets[lo:hi]) if hi > lo else -1
                x = (c % cols) * pitch
                y = (c // cols) * pitch
                p.fillRect(x, y, _CELL, _CELL, bucket_color(cls))

        self._paint_legend(p, grid_h + _PAD)

    def _paint_legend(self, p: QPainter, y0: int) -> None:
        fm = p.fontMetrics()
        line_h = fm.height() + 4
        x, y = 2, y0
        max_y = self.height() - line_h

        def entry(color: QColor, text: str) -> None:
            nonlocal x, y
            w = _CELL + 4 + fm.horizontalAdvance(text) + 10
            if x + w > self.width() and x > 2:
                x, y = 2, y + line_h
            if y > max_y:
                return
            p.fillRect(x, y + (line_h - _CELL) // 2, _CELL, _CELL, color)
            p.setPen(self.palette().color(QPalette.ColorRole.WindowText))
            p.drawText(x + _CELL + 4, y + fm.ascent() + 2, text)
            x += w

        any_counts = False
        for cls, count in enumerate(self._counts):
            if count:
                any_counts = True
                entry(bucket_color(cls), f"{_(BUCKET_LABELS[cls])}: {count}")
        remaining = self._total - len(self._buckets)
        if remaining > 0:
            entry(bucket_color(-1), _("не проверено: {n}").format(n=remaining))
        if not any_counts and remaining <= 0:
            p.setPen(self.palette().color(QPalette.ColorRole.Mid))
            p.drawText(2, y0 + fm.ascent() + 2, _("Проверка ещё не запускалась"))
