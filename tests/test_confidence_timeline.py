"""tests/test_confidence_timeline.py — Unit tests for ConfidenceTimelineWidget (TODO 10.5)."""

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


def _make_store(rows: list[dict]):
    from unittest.mock import MagicMock
    hs = MagicMock()
    hs.prognosis_history.return_value = rows
    return hs


def _row(ts: str, confidence: int, risk: str = "Low") -> dict:
    return {"timestamp": ts, "confidence": confidence, "risk": risk}


class TestConfidenceTimelineWidget:

    def _make(self):
        from ui.views.confidence_timeline import ConfidenceTimelineWidget
        return ConfidenceTimelineWidget()

    def test_no_store_no_crash(self):
        w = self._make()
        w.set_device("/dev/sda")
        assert w._points == []

    def test_no_device_no_crash(self):
        w = self._make()
        hs = _make_store([])
        w.set_history_store(hs)
        assert w._points == []

    def test_empty_history_zero_points(self):
        w = self._make()
        hs = _make_store([])
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        assert w._points == []

    def test_single_row_one_point(self):
        w = self._make()
        hs = _make_store([_row("2025-06-01T12:00:00", 80, "Low")])
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        assert len(w._points) == 1
        assert w._points[0]["confidence"] == 80

    def test_multiple_rows_correct_count(self):
        rows = [_row(f"2025-06-0{i}T12:00:00", 70 + i) for i in range(5)]
        w = self._make()
        hs = _make_store(rows)
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        assert len(w._points) == 5

    def test_rows_reversed_oldest_first(self):
        """HistoryStore returns newest-first; widget must reverse to oldest-first."""
        rows_newest_first = [
            _row("2025-06-03T12:00:00", 60),
            _row("2025-06-02T12:00:00", 70),
            _row("2025-06-01T12:00:00", 80),
        ]
        w = self._make()
        hs = _make_store(rows_newest_first)
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        # oldest should be first
        assert w._points[0]["confidence"] == 80
        assert w._points[-1]["confidence"] == 60

    def test_max_points_capped_at_30(self):
        rows = [_row(f"2025-06-01T{i:02d}:00:00", 50) for i in range(40)]
        w = self._make()
        hs = _make_store(rows)
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        # store was asked for 30; mock returns 40 but widget takes all mock returns
        # The important thing: widget asks limit=30
        call_kwargs = hs.prognosis_history.call_args
        assert call_kwargs[1]["limit"] == 30 or call_kwargs[0][1] == 30

    def test_reload_refreshes_points(self):
        rows = [_row("2025-06-01T12:00:00", 75)]
        w = self._make()
        hs = _make_store(rows)
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        assert len(w._points) == 1

        # Now store returns 2 rows
        hs.prognosis_history.return_value = [
            _row("2025-06-02T12:00:00", 60),
            _row("2025-06-01T12:00:00", 75),
        ]
        w.reload()
        assert len(w._points) == 2

    def test_paint_event_no_crash_empty(self):
        from PyQt6.QtGui import QPainter, QPixmap
        w = self._make()
        pm = QPixmap(400, 100)
        p = QPainter(pm)
        w.resize(400, 100)
        w._draw(p)
        p.end()

    def test_paint_event_no_crash_one_point(self):
        from PyQt6.QtGui import QPainter, QPixmap
        w = self._make()
        hs = _make_store([_row("2025-06-01T12:00:00", 80)])
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        pm = QPixmap(400, 100)
        p = QPainter(pm)
        w.resize(400, 100)
        w._draw(p)
        p.end()

    def test_paint_event_no_crash_many_points(self):
        from PyQt6.QtGui import QPainter, QPixmap
        rows = [_row(f"2025-06-0{i}T12:00:00", 50 + i * 3, "Moderate") for i in range(8)]
        w = self._make()
        hs = _make_store(rows)
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        pm = QPixmap(400, 100)
        p = QPainter(pm)
        w.resize(400, 100)
        w._draw(p)
        p.end()

    def test_store_exception_does_not_crash(self):
        from unittest.mock import MagicMock
        hs = MagicMock()
        hs.prognosis_history.side_effect = RuntimeError("db error")
        w = self._make()
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        assert w._points == []

    def test_device_switch_reloads(self):
        w = self._make()
        hs = _make_store([_row("2025-06-01T12:00:00", 80)])
        w.set_history_store(hs)
        w.set_device("/dev/sda")
        assert len(w._points) == 1

        hs.prognosis_history.return_value = []
        w.set_device("/dev/sdb")
        assert w._points == []

    def test_risk_colors_all_known(self):
        from ui.views.confidence_timeline import _RISK_LINE_COLOR
        for risk in ("Low", "Moderate", "High", "Critical", "Unknown"):
            assert risk in _RISK_LINE_COLOR
