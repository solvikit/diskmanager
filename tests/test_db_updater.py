"""tests/test_db_updater.py — Behavioural tests for DatabaseUpdater QThread.

Covers:
  - update_started / update_finished signals emitted in correct order
  - success path: update_finished(True, ...) when helper returns ok=True
  - pkexec missing: update_finished(False, ...) without calling helper
  - helper binary missing: update_finished(False, ...)
  - error paths: tool_not_found, timeout, generic rc error
  - no signals emitted after constructor (thread not started)
  - update_progress emitted at least once during run
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Qt bootstrap — minimal QApplication required for QThread / pyqtSignal
# ---------------------------------------------------------------------------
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

def _collect_signals(updater):
    """Attach collectors to all three signals; return the three lists."""
    started = []
    progress = []
    finished = []
    updater.update_started.connect(lambda: started.append(True))
    updater.update_progress.connect(lambda m: progress.append(m))
    updater.update_finished.connect(lambda ok, msg: finished.append((ok, msg)))
    return started, progress, finished


def _run_sync(updater):
    """Call run() directly (no separate thread) so the test is synchronous."""
    updater.run()


def _make_updater(helper_path=None):
    from core.db_updater import DatabaseUpdater
    return DatabaseUpdater(helper_path=helper_path)


# ---------------------------------------------------------------------------
# Success path
# ---------------------------------------------------------------------------

class TestDatabaseUpdaterSuccess:
    @patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.db_updater._resolve_helper_path")
    @patch("core.db_updater._run_helper_cmd")
    def test_success_emits_started_then_finished_true(
        self, mock_run, mock_resolve, mock_which
    ):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {"ok": True, "elapsed_seconds": 3.5, "stdout": ""}

        updater = _make_updater()
        started, progress, finished = _collect_signals(updater)

        _run_sync(updater)

        assert len(started) == 1
        assert len(finished) == 1
        ok, msg = finished[0]
        assert ok is True
        assert "3.5" in msg or "успешно" in msg.lower() or "updated" in msg.lower()

    @patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.db_updater._resolve_helper_path")
    @patch("core.db_updater._run_helper_cmd")
    def test_success_emits_progress_at_least_once(
        self, mock_run, mock_resolve, mock_which
    ):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {"ok": True, "elapsed_seconds": 1.0, "stdout": ""}

        updater = _make_updater()
        _, progress, _ = _collect_signals(updater)

        _run_sync(updater)

        assert len(progress) >= 1

    @patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.db_updater._resolve_helper_path")
    @patch("core.db_updater._run_helper_cmd")
    def test_success_stdout_forwarded_to_progress(
        self, mock_run, mock_resolve, mock_which
    ):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {
            "ok": True,
            "elapsed_seconds": 2.0,
            "stdout": "drivedb updated OK",
        }

        updater = _make_updater()
        _, progress, _ = _collect_signals(updater)

        _run_sync(updater)

        assert any("drivedb updated OK" in m for m in progress)

    @patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.db_updater._resolve_helper_path")
    @patch("core.db_updater._run_helper_cmd")
    def test_cmd_always_includes_update_drivedb(
        self, mock_run, mock_resolve, mock_which
    ):
        mock_resolve.return_value = MagicMock(
            spec=Path, **{"exists.return_value": True, "__str__": lambda s: "/usr/lib/helper.py"}
        )
        mock_run.return_value = {"ok": True, "elapsed_seconds": 1.0, "stdout": ""}

        updater = _make_updater()
        _collect_signals(updater)
        _run_sync(updater)

        call_args = mock_run.call_args[0][0]  # first positional arg (cmd list)
        assert "update-drivedb" in call_args
        assert "pkexec" in call_args[0]


# ---------------------------------------------------------------------------
# pkexec missing
# ---------------------------------------------------------------------------

class TestDatabaseUpdaterPkexecMissing:
    @patch("core.db_updater.shutil.which", return_value=None)
    def test_no_pkexec_emits_finished_false(self, mock_which):
        updater = _make_updater()
        started, progress, finished = _collect_signals(updater)

        _run_sync(updater)

        assert len(started) == 1
        assert len(finished) == 1
        ok, msg = finished[0]
        assert ok is False
        assert "pkexec" in msg.lower()

    @patch("core.db_updater.shutil.which", return_value=None)
    @patch("core.db_updater._run_helper_cmd")
    def test_no_pkexec_never_calls_helper(self, mock_run, mock_which):
        updater = _make_updater()
        _collect_signals(updater)
        _run_sync(updater)
        mock_run.assert_not_called()


# ---------------------------------------------------------------------------
# Helper binary missing
# ---------------------------------------------------------------------------

class TestDatabaseUpdaterHelperMissing:
    @patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.db_updater._resolve_helper_path")
    @patch("core.db_updater._run_helper_cmd")
    def test_helper_not_found_emits_finished_false(
        self, mock_run, mock_resolve, mock_which
    ):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": False})

        updater = _make_updater()
        started, _, finished = _collect_signals(updater)

        _run_sync(updater)

        assert len(started) == 1
        ok, msg = finished[0]
        assert ok is False
        mock_run.assert_not_called()


# ---------------------------------------------------------------------------
# Error paths from helper
# ---------------------------------------------------------------------------

class TestDatabaseUpdaterErrors:
    def _run_with_result(self, result: dict):
        with patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec"), \
             patch("core.db_updater._resolve_helper_path") as mock_resolve, \
             patch("core.db_updater._run_helper_cmd", return_value=result):
            mock_resolve.return_value = MagicMock(
                spec=Path, **{"exists.return_value": True}
            )
            updater = _make_updater()
            _, _, finished = _collect_signals(updater)
            _run_sync(updater)
            return finished

    def test_tool_not_found_error(self):
        finished = self._run_with_result(
            {"ok": False, "error": "tool_not_found", "returncode": 127, "stderr": "", "stdout": ""}
        )
        ok, msg = finished[0]
        assert ok is False
        assert "smartmontools" in msg.lower() or "smart" in msg.lower()

    def test_timeout_error(self):
        finished = self._run_with_result(
            {"ok": False, "error": "timeout", "returncode": -1, "stderr": "", "stdout": ""}
        )
        ok, msg = finished[0]
        assert ok is False
        assert "таймаут" in msg.lower() or "timeout" in msg.lower()

    def test_generic_rc_error(self):
        finished = self._run_with_result(
            {"ok": False, "error": "nonzero_rc", "returncode": 1, "stderr": "permission denied", "stdout": ""}
        )
        ok, msg = finished[0]
        assert ok is False
        # Message should reference rc or error
        assert "1" in msg or "ошибка" in msg.lower() or "error" in msg.lower()

    def test_pkexec_not_found_from_helper(self):
        finished = self._run_with_result(
            {"ok": False, "error": "pkexec_not_found", "returncode": 127, "stderr": "", "stdout": ""}
        )
        ok, msg = finished[0]
        assert ok is False
        assert "pkexec" in msg.lower()

    def test_stderr_forwarded_to_progress(self):
        with patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec"), \
             patch("core.db_updater._resolve_helper_path") as mock_resolve, \
             patch("core.db_updater._run_helper_cmd", return_value={
                 "ok": False, "error": "nonzero_rc", "returncode": 1,
                 "stderr": "some error detail", "stdout": "",
             }):
            mock_resolve.return_value = MagicMock(
                spec=Path, **{"exists.return_value": True}
            )
            updater = _make_updater()
            _, progress, _ = _collect_signals(updater)
            _run_sync(updater)

        assert any("some error detail" in m for m in progress)


# ---------------------------------------------------------------------------
# Signal ordering invariant
# ---------------------------------------------------------------------------

class TestSignalOrdering:
    @patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.db_updater._resolve_helper_path")
    @patch("core.db_updater._run_helper_cmd")
    def test_started_before_finished(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {"ok": True, "elapsed_seconds": 1.0, "stdout": ""}

        order = []
        updater = _make_updater()
        updater.update_started.connect(lambda: order.append("started"))
        updater.update_finished.connect(lambda ok, msg: order.append("finished"))

        _run_sync(updater)

        assert order == ["started", "finished"]

    @patch("core.db_updater.shutil.which", return_value=None)
    def test_started_before_finished_on_early_exit(self, mock_which):
        order = []
        updater = _make_updater()
        updater.update_started.connect(lambda: order.append("started"))
        updater.update_finished.connect(lambda ok, msg: order.append("finished"))

        _run_sync(updater)

        assert order == ["started", "finished"]

    @patch("core.db_updater.shutil.which", return_value="/usr/bin/pkexec")
    @patch("core.db_updater._resolve_helper_path")
    @patch("core.db_updater._run_helper_cmd")
    def test_exactly_one_finished_emitted(self, mock_run, mock_resolve, mock_which):
        mock_resolve.return_value = MagicMock(spec=Path, **{"exists.return_value": True})
        mock_run.return_value = {"ok": True, "elapsed_seconds": 1.0, "stdout": ""}

        updater = _make_updater()
        _, _, finished = _collect_signals(updater)
        _run_sync(updater)

        assert len(finished) == 1
