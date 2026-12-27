"""tests/test_telemetry_view_right_anchored_axis.py

Targeted regression tests for realtime telemetry X-axis behavior.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    from core.device_state_store import DeviceStateStore
    from ui.views.telemetry_view import TelemetryView, pg

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")
pytestmark = [
    pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available"),
    pytest.mark.skipif(pg is None, reason="pyqtgraph not available"),
]


def test_right_edge_is_latest_sample():
    """X axis must be anchored to the newest sample timestamp."""
    store = DeviceStateStore()
    cfg = SimpleNamespace(telemetry_enabled=True, history_length=10)
    view = TelemetryView(store, app_cfg=cfg)
    try:
        view._append_series(
            t=100.0,
            read_mbps=1.0,
            write_mbps=2.0,
            read_iops=3.0,
            write_iops=4.0,
            util=5.0,
            temp=40.0,
            max_points=10,
        )
        view._append_series(
            t=105.0,
            read_mbps=1.5,
            write_mbps=2.5,
            read_iops=3.5,
            write_iops=4.5,
            util=6.0,
            temp=41.0,
            max_points=10,
        )

        view._redraw_plots()

        xmin, xmax = view._plot_bw.viewRange()[0]
        assert xmax == pytest.approx(105.0, abs=0.2)
        # Base realtime window is at least 60s.
        assert xmin <= 45.0
        assert xmax > xmin
    finally:
        view.close()
        view.deleteLater()


def test_window_does_not_move_without_new_samples():
    """Without new samples window remains fixed; no autonomous drift."""
    store = DeviceStateStore()
    cfg = SimpleNamespace(telemetry_enabled=True, history_length=10)
    view = TelemetryView(store, app_cfg=cfg)
    try:
        view._append_series(
            t=1_000.0,
            read_mbps=0.0,
            write_mbps=0.0,
            read_iops=0.0,
            write_iops=0.0,
            util=0.0,
            temp=40.0,
            max_points=10,
        )

        view._redraw_plots()
        xmin1, xmax1 = view._plot_bw.viewRange()[0]

        view._redraw_plots()
        xmin2, xmax2 = view._plot_bw.viewRange()[0]

        assert xmax2 == pytest.approx(xmax1, abs=0.2)
        assert xmin2 == pytest.approx(xmin1, abs=0.2)
    finally:
        view.close()
        view.deleteLater()
