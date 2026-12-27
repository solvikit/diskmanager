"""tests/test_surface_map.py — виджет карты поверхности (W2.3)."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


def _make_map():
    from ui.widgets.surface_map import SurfaceMap

    w = SurfaceMap()
    w.resize(360, 200)
    return w


def test_set_summary_counts_and_paints():
    """10 блоков с разными классами → grab() не пустой, счётчики легенды верны."""
    w = _make_map()
    buckets = [0, 0, 5, 6, 1, 2, 3, 4, 4, 0]
    w.set_summary(buckets, total_blocks=100)
    w.show()
    QApplication.processEvents()

    counts = w.legend_counts()
    assert counts == [3, 1, 1, 1, 2, 1, 1], counts
    assert sum(counts) == len(buckets)

    img = w.grab().toImage()
    assert not img.isNull()
    colors = {
        img.pixelColor(x, y).name()
        for x in range(0, img.width(), 6)
        for y in range(0, img.height(), 6)
    }
    # Карта не монотонная: есть клетки разных классов + фон/легенда.
    assert len(colors) > 2, colors
    w.deleteLater()


def test_empty_summary_paints_and_zero_counts():
    w = _make_map()
    w.set_summary([], total_blocks=50)
    w.show()
    QApplication.processEvents()
    assert w.legend_counts() == [0, 0, 0, 0, 0, 0, 0]
    img = w.grab().toImage()
    assert not img.isNull()
    w.deleteLater()


def test_out_of_range_bucket_classes_ignored_in_counts():
    w = _make_map()
    w.set_summary([0, 7, -1, 6], total_blocks=10)
    counts = w.legend_counts()
    assert counts[0] == 1
    assert counts[6] == 1
    assert sum(counts) == 2
    w.deleteLater()


def test_worst_class_wins_in_aggregated_cell():
    """При сжатии (total > числа клеток) клетка показывает худший класс."""
    w = _make_map()
    w.resize(40, 60)  # клеток заметно меньше, чем блоков
    w.set_summary([0] * 100 + [6], total_blocks=10_000)
    img = w.grab().toImage()
    assert not img.isNull()
    # Класс 6 («не читается») должен присутствовать на карте.
    from ui.widgets.surface_map import bucket_color

    bad = bucket_color(6).name()
    found = any(
        img.pixelColor(x, y).name() == bad
        for x in range(0, img.width(), 2)
        for y in range(0, img.height(), 2)
    )
    assert found, "aggregated cell must keep the worst class"
    w.deleteLater()
