"""Layout regression tests for compact PrognosisView rendering."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QScrollArea

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


def test_prognosis_view_uses_scroll_area_for_compact_mode():
    from core.device_state_store import DeviceStateStore
    from ui.views.prognosis_view import PrognosisView

    store = DeviceStateStore()
    view = PrognosisView(store)
    try:
        scrolls = view.findChildren(QScrollArea)
        assert len(scrolls) >= 1
        assert scrolls[0].widgetResizable() is True
    finally:
        view.close()
        view.deleteLater()


def test_explainability_labels_wrap_for_narrow_width():
    from core.device_state_store import DeviceStateStore, DeviceSnapshot
    from ui.views.prognosis_view import PrognosisView

    store = DeviceStateStore()
    snap = DeviceSnapshot(path="/dev/sda", model="Disk", serial="SN", device_type="HDD", health_status="Critical")
    store.publish_snapshot(snap)

    view = PrognosisView(store)
    try:
        # Feed synthetic structured factors directly to render explainability rows.
        view._display({
            "risk": "Critical",
            "lifetime": "<1m",
            "confidence": 90,
            "factors": ["a"],
            "recommendations": ["b"],
            "structured_factors": [],
        })

        # No factors -> hidden, then inject one object-shaped factor.
        class _F:
            weight = 5
            category = "smart"
            label = "Very long label for compact layout wrapping"
            value = "Very long value that must wrap instead of clipping"

        view._update_explainability({"structured_factors": [_F()]})
        grid = view._explain_grid_layout
        # row 0 col 1 is details label
        item = grid.itemAtPosition(0, 1)
        assert item is not None
        lbl = item.widget()
        assert lbl.wordWrap() is True
    finally:
        view.close()
        view.deleteLater()
