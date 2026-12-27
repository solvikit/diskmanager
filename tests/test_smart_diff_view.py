"""tests/test_smart_diff_view.py — Unit tests for SmartDiffView (TODO 10.2).

Tests focus on the diff logic (_render_diff), not Qt rendering.
The SmartDiffView is tested in headless mode via QApplication.
"""

from __future__ import annotations

import sys
import os
import pytest

# ---------------------------------------------------------------------------
# Minimal Qt setup for headless tests
# ---------------------------------------------------------------------------

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store_with_snapshots(latest_attrs, prev_attrs,
                                h_prev="Good", h_cur="Good",
                                t_prev=35.0, t_cur=38.0,
                                poh_prev=1000, poh_cur=1024):
    """Return a mock HistoryStore with two snapshots for /dev/sda."""
    from unittest.mock import MagicMock
    hs = MagicMock()
    hs.latest_two_snapshots.return_value = (
        {
            "device": "/dev/sda",
            "timestamp": "2025-06-01T12:00:00+00:00",
            "health_status": h_cur,
            "temperature_c": t_cur,
            "power_on_hours": poh_cur,
            "attributes": latest_attrs,
        },
        {
            "device": "/dev/sda",
            "timestamp": "2025-06-01T11:00:00+00:00",
            "health_status": h_prev,
            "temperature_c": t_prev,
            "power_on_hours": poh_prev,
            "attributes": prev_attrs,
        },
    )
    return hs


def _make_attr(attr_id: int, raw: int, name: str = "TestAttr") -> dict:
    return {"id": attr_id, "name": name, "raw": raw, "failed": False}


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestSmartDiffViewLogic:

    def _make_view(self):
        from ui.views.smart_diff_view import SmartDiffView
        v = SmartDiffView()
        return v

    # Helper: "intended to be shown" = not explicitly hidden
    @staticmethod
    def _shown(w) -> bool:
        return not w.isHidden()

    @staticmethod
    def _hidden(w) -> bool:
        return w.isHidden()

    def test_no_history_store_shows_banner(self):
        v = self._make_view()
        v.set_device("/dev/sda")
        assert self._shown(v._banner)

    def test_no_device_shows_banner(self):
        v = self._make_view()
        from unittest.mock import MagicMock
        hs = MagicMock()
        hs.latest_two_snapshots.return_value = (None, None)
        v.set_history_store(hs)
        # no set_device — banner visible
        assert self._shown(v._banner)

    def test_no_snapshots_shows_banner(self):
        v = self._make_view()
        from unittest.mock import MagicMock
        hs = MagicMock()
        hs.latest_two_snapshots.return_value = (None, None)
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert self._shown(v._banner)
        assert self._hidden(v._diff_box)

    def test_one_snapshot_shows_banner(self):
        v = self._make_view()
        from unittest.mock import MagicMock
        hs = MagicMock()
        hs.latest_two_snapshots.return_value = (
            {"device": "/dev/sda", "timestamp": "2025-06-01T12:00:00+00:00",
             "health_status": "Good", "temperature_c": 35.0,
             "power_on_hours": 100, "attributes": []},
            None,
        )
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert self._shown(v._banner)
        assert self._hidden(v._diff_box)

    def test_identical_attrs_no_diff_table(self):
        attrs = [_make_attr(5, 0), _make_attr(197, 0)]
        hs = _make_store_with_snapshots(attrs, attrs)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert self._hidden(v._diff_box)
        assert self._shown(v._banner)

    def test_changed_attr_shows_diff_table(self):
        prev = [_make_attr(197, 0, "Current_Pending_Sector")]
        latest = [_make_attr(197, 3, "Current_Pending_Sector")]
        hs = _make_store_with_snapshots(latest, prev)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert self._shown(v._diff_box)
        assert v._diff_table.rowCount() == 1

    def test_diff_row_content(self):
        prev = [_make_attr(5, 0, "Reallocated_Sector_Ct")]
        latest = [_make_attr(5, 2, "Reallocated_Sector_Ct")]
        hs = _make_store_with_snapshots(latest, prev)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        table = v._diff_table
        assert table.item(0, 0).text() == "5"                      # ID
        assert table.item(0, 1).text() == "Reallocated_Sector_Ct"  # name
        assert table.item(0, 2).text() == "0"                       # was
        assert table.item(0, 3).text() == "2"                       # now
        assert table.item(0, 4).text() == "+2"                      # delta

    def test_negative_delta_formatted_with_minus(self):
        prev = [_make_attr(5, 5, "Reallocated_Sector_Ct")]
        latest = [_make_attr(5, 3, "Reallocated_Sector_Ct")]
        hs = _make_store_with_snapshots(latest, prev)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert v._diff_table.item(0, 4).text() == "-2"

    def test_multiple_changed_attrs(self):
        prev = [_make_attr(5, 0), _make_attr(197, 0), _make_attr(187, 0)]
        latest = [_make_attr(5, 1), _make_attr(197, 2), _make_attr(187, 0)]
        hs = _make_store_with_snapshots(latest, prev)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert v._diff_table.rowCount() == 2  # 187 unchanged

    def test_health_row_visible_with_two_snapshots(self):
        prev = []
        latest = []
        hs = _make_store_with_snapshots(latest, prev, h_prev="Good", h_cur="Caution")
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert self._shown(v._health_row)
        assert v._health_prev_lbl.text() == "Good"
        assert v._health_cur_lbl.text() == "Caution"

    def test_summary_box_visible_with_two_snapshots(self):
        hs = _make_store_with_snapshots([], [], t_prev=35.0, t_cur=42.0,
                                        poh_prev=1000, poh_cur=1024)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert self._shown(v._summary_box)

    def test_temperature_delta_positive(self):
        hs = _make_store_with_snapshots([], [], t_prev=35.0, t_cur=40.0)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert "+5" in v._temp_delta_lbl.text() or "5.0" in v._temp_delta_lbl.text()

    def test_temperature_delta_negative(self):
        hs = _make_store_with_snapshots([], [], t_prev=40.0, t_cur=35.0)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert "-5" in v._temp_delta_lbl.text()

    def test_refresh_called_twice_no_crash(self):
        prev = [_make_attr(197, 0)]
        latest = [_make_attr(197, 1)]
        hs = _make_store_with_snapshots(latest, prev)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        v.refresh()  # second call — must not crash or duplicate rows
        assert v._diff_table.rowCount() == 1

    def test_device_switch_clears_previous(self):
        prev = [_make_attr(197, 0)]
        latest = [_make_attr(197, 3)]
        hs = _make_store_with_snapshots(latest, prev)
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert v._diff_table.rowCount() == 1

        # Switch to device with no history
        from unittest.mock import MagicMock
        hs2 = MagicMock()
        hs2.latest_two_snapshots.return_value = (None, None)
        v.set_history_store(hs2)
        v.set_device("/dev/sdb")
        assert self._shown(v._banner)
        assert self._hidden(v._diff_box)
