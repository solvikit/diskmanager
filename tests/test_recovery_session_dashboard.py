"""tests/test_recovery_session_dashboard.py — Tests for RecoverySessionDashboard + HistoryStore.recovery_sessions (TODO 10.7)."""

from __future__ import annotations

import os
import sys
import pytest
from unittest.mock import MagicMock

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

def _make_store(sessions=None):
    hs = MagicMock()
    hs.recovery_sessions.return_value = sessions if sessions is not None else []
    return hs


def _session(operation="short", outcome="passed",
             started="2025-06-01T10:00:00+00:00",
             finished="2025-06-01T10:05:00+00:00",
             details=None):
    return {
        "id": 1,
        "device": "/dev/sda",
        "started_at": started,
        "finished_at": finished,
        "operation": operation,
        "outcome": outcome,
        "details": details or {},
    }


# ---------------------------------------------------------------------------
# HistoryStore recovery_sessions extension
# ---------------------------------------------------------------------------

class TestHistoryStoreRecoverySessions:

    def _make_store(self, tmp_path):
        from pathlib import Path
        from core.history_store import HistoryStore
        hs = HistoryStore(db_path=Path(tmp_path) / "test_history.db")
        hs.open()
        return hs

    def test_empty_returns_empty_list(self, tmp_path):
        hs = self._make_store(tmp_path)
        result = hs.recovery_sessions("/dev/sda")
        assert result == []

    def test_append_and_query(self, tmp_path):
        hs = self._make_store(tmp_path)
        hs.append_recovery_session(
            "/dev/sda", operation="short", outcome="passed",
            details={"message": "Self-test completed"},
        )
        rows = hs.recovery_sessions("/dev/sda")
        assert len(rows) == 1
        assert rows[0]["operation"] == "short"
        assert rows[0]["outcome"] == "passed"
        assert rows[0]["details"]["message"] == "Self-test completed"

    def test_multiple_sessions_newest_first(self, tmp_path):
        hs = self._make_store(tmp_path)
        hs.append_recovery_session("/dev/sda", "short", "passed",
                                   started_at="2025-06-01T10:00:00+00:00")
        hs.append_recovery_session("/dev/sda", "long", "failed",
                                   started_at="2025-06-02T10:00:00+00:00")
        rows = hs.recovery_sessions("/dev/sda")
        assert rows[0]["operation"] == "long"   # newest first
        assert rows[1]["operation"] == "short"

    def test_limit_respected(self, tmp_path):
        hs = self._make_store(tmp_path)
        for i in range(10):
            hs.append_recovery_session("/dev/sda", "short", "passed")
        rows = hs.recovery_sessions("/dev/sda", limit=3)
        assert len(rows) == 3

    def test_device_isolation(self, tmp_path):
        hs = self._make_store(tmp_path)
        hs.append_recovery_session("/dev/sda", "short", "passed")
        hs.append_recovery_session("/dev/sdb", "long", "failed")
        assert len(hs.recovery_sessions("/dev/sda")) == 1
        assert len(hs.recovery_sessions("/dev/sdb")) == 1

    def test_rotation_keeps_max_recovery(self, tmp_path):
        from pathlib import Path
        from core.history_store import HistoryStore
        hs = HistoryStore(db_path=Path(tmp_path) / "r.db", max_recovery=5)
        hs.open()
        for i in range(8):
            hs.append_recovery_session("/dev/sda", "short", "passed")
        rows = hs.recovery_sessions("/dev/sda", limit=100)
        assert len(rows) <= 5

    def test_no_device_returns_empty(self, tmp_path):
        hs = self._make_store(tmp_path)
        assert hs.recovery_sessions("") == []
        assert hs.recovery_sessions("/dev/sdc") == []

    def test_closed_store_returns_empty(self):
        from core.history_store import HistoryStore
        hs = HistoryStore()
        # not opened
        assert hs.recovery_sessions("/dev/sda") == []

    def test_append_no_crash_on_closed_store(self):
        from core.history_store import HistoryStore
        hs = HistoryStore()
        hs.append_recovery_session("/dev/sda", "short", "passed")  # should not raise


# ---------------------------------------------------------------------------
# RecoverySessionDashboard widget
# ---------------------------------------------------------------------------

class TestRecoverySessionDashboard:

    def _make_view(self):
        from ui.views.recovery_session_dashboard import RecoverySessionDashboard
        return RecoverySessionDashboard()

    @staticmethod
    def _shown(w) -> bool:
        return not w.isHidden()

    @staticmethod
    def _hidden(w) -> bool:
        return w.isHidden()

    def test_no_store_shows_banner(self):
        v = self._make_view()
        v.set_device("/dev/sda")
        assert self._shown(v._banner)
        assert self._hidden(v._table)

    def test_no_device_shows_banner(self):
        v = self._make_view()
        hs = _make_store([])
        v.set_history_store(hs)
        assert self._shown(v._banner)

    def test_empty_sessions_shows_banner(self):
        v = self._make_view()
        v.set_history_store(_make_store([]))
        v.set_device("/dev/sda")
        assert self._shown(v._banner)
        assert self._hidden(v._table)

    def test_sessions_shows_table(self):
        v = self._make_view()
        v.set_history_store(_make_store([_session()]))
        v.set_device("/dev/sda")
        assert self._shown(v._table)
        assert self._hidden(v._banner)

    def test_table_row_count(self):
        sessions = [_session("short", "passed"), _session("long", "failed")]
        v = self._make_view()
        v.set_history_store(_make_store(sessions))
        v.set_device("/dev/sda")
        assert v._table.rowCount() == 2

    def test_operation_label_mapped(self):
        v = self._make_view()
        v.set_history_store(_make_store([_session("short", "passed")]))
        v.set_device("/dev/sda")
        op_text = v._table.item(0, 1).text()
        assert "Short" in op_text or "short" in op_text.lower()

    def test_outcome_column_text(self):
        v = self._make_view()
        v.set_history_store(_make_store([_session(outcome="failed")]))
        v.set_device("/dev/sda")
        assert v._table.item(0, 2).text() == "failed"

    def test_duration_computed(self):
        s = _session(started="2025-06-01T10:00:00+00:00",
                     finished="2025-06-01T10:05:30+00:00")
        v = self._make_view()
        v.set_history_store(_make_store([s]))
        v.set_device("/dev/sda")
        dur = v._table.item(0, 3).text()
        assert dur != "—"

    def test_refresh_idempotent(self):
        sessions = [_session()]
        v = self._make_view()
        v.set_history_store(_make_store(sessions))
        v.set_device("/dev/sda")
        v.refresh()
        assert v._table.rowCount() == 1

    def test_device_switch_reloads(self):
        v = self._make_view()
        v.set_history_store(_make_store([_session()]))
        v.set_device("/dev/sda")
        assert v._table.rowCount() == 1

        # switch to device with no history
        v.set_history_store(_make_store([]))
        v.set_device("/dev/sdb")
        assert self._shown(v._banner)
        assert self._hidden(v._table)

    def test_store_exception_shows_banner(self):
        hs = MagicMock()
        hs.recovery_sessions.side_effect = RuntimeError("db error")
        v = self._make_view()
        v.set_history_store(hs)
        v.set_device("/dev/sda")
        assert self._shown(v._banner)

    def test_details_message_shown(self):
        s = _session(details={"message": "Test finished OK"})
        v = self._make_view()
        v.set_history_store(_make_store([s]))
        v.set_device("/dev/sda")
        detail_text = v._table.item(0, 4).text()
        assert "Test finished OK" in detail_text
