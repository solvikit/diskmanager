"""Tests for core.recovery_manager — state machine, precheck, dataclasses.
Also covers parse_ddrescue_progress_line and recovery helper client functions.

Run: venv/bin/python3 -m pytest tests/test_recovery_manager.py -v
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.recovery_manager import (
    InvalidTransitionError,
    RecoveryPrecheckReport,
    RecoveryProgress,
    RecoveryRequest,
    RecoveryState,
    RecoverySummary,
    RecoveryTool,
    _TRANSITIONS,
    run_precheck,
    validate_transition,
)
from core.recovery_worker import (
    _parse_bytes,
    _parse_rate_bps,
    _parse_remaining,
    parse_ddrescue_progress_line,
)


# ---------------------------------------------------------------------------
# RecoveryState enum
# ---------------------------------------------------------------------------

class TestRecoveryState:
    def test_all_states_defined(self):
        states = {s.value for s in RecoveryState}
        expected = {"IDLE", "PRECHECK", "FAST_COPY", "REVERSE_COPY",
                    "SCRAPING", "PAUSED", "FAILED", "COMPLETED"}
        assert states == expected

    def test_string_value(self):
        assert RecoveryState.IDLE.value == "IDLE"
        assert RecoveryState.FAST_COPY.value == "FAST_COPY"


# ---------------------------------------------------------------------------
# State machine transitions
# ---------------------------------------------------------------------------

class TestStateMachineTransitions:
    def test_idle_to_precheck(self):
        validate_transition(RecoveryState.IDLE, RecoveryState.PRECHECK)

    def test_precheck_to_fast_copy(self):
        validate_transition(RecoveryState.PRECHECK, RecoveryState.FAST_COPY)

    def test_precheck_to_failed(self):
        validate_transition(RecoveryState.PRECHECK, RecoveryState.FAILED)

    def test_fast_copy_to_reverse_copy(self):
        validate_transition(RecoveryState.FAST_COPY, RecoveryState.REVERSE_COPY)

    def test_fast_copy_to_paused(self):
        validate_transition(RecoveryState.FAST_COPY, RecoveryState.PAUSED)

    def test_fast_copy_to_failed(self):
        validate_transition(RecoveryState.FAST_COPY, RecoveryState.FAILED)

    def test_fast_copy_to_completed(self):
        validate_transition(RecoveryState.FAST_COPY, RecoveryState.COMPLETED)

    def test_reverse_copy_to_scraping(self):
        validate_transition(RecoveryState.REVERSE_COPY, RecoveryState.SCRAPING)

    def test_reverse_copy_to_paused(self):
        validate_transition(RecoveryState.REVERSE_COPY, RecoveryState.PAUSED)

    def test_scraping_to_completed(self):
        validate_transition(RecoveryState.SCRAPING, RecoveryState.COMPLETED)

    def test_scraping_to_paused(self):
        validate_transition(RecoveryState.SCRAPING, RecoveryState.PAUSED)

    def test_paused_to_fast_copy(self):
        validate_transition(RecoveryState.PAUSED, RecoveryState.FAST_COPY)

    def test_paused_to_reverse_copy(self):
        validate_transition(RecoveryState.PAUSED, RecoveryState.REVERSE_COPY)

    def test_paused_to_scraping(self):
        validate_transition(RecoveryState.PAUSED, RecoveryState.SCRAPING)

    def test_paused_to_failed(self):
        validate_transition(RecoveryState.PAUSED, RecoveryState.FAILED)

    def test_failed_to_idle(self):
        validate_transition(RecoveryState.FAILED, RecoveryState.IDLE)

    def test_completed_to_idle(self):
        validate_transition(RecoveryState.COMPLETED, RecoveryState.IDLE)

    def test_idle_to_fast_copy_invalid(self):
        with pytest.raises(InvalidTransitionError) as exc_info:
            validate_transition(RecoveryState.IDLE, RecoveryState.FAST_COPY)
        assert exc_info.value.from_state is RecoveryState.IDLE
        assert exc_info.value.to_state is RecoveryState.FAST_COPY

    def test_completed_to_fast_copy_invalid(self):
        with pytest.raises(InvalidTransitionError):
            validate_transition(RecoveryState.COMPLETED, RecoveryState.FAST_COPY)

    def test_idle_to_completed_invalid(self):
        with pytest.raises(InvalidTransitionError):
            validate_transition(RecoveryState.IDLE, RecoveryState.COMPLETED)

    def test_precheck_to_idle_invalid(self):
        with pytest.raises(InvalidTransitionError):
            validate_transition(RecoveryState.PRECHECK, RecoveryState.IDLE)

    def test_error_message_contains_states(self):
        with pytest.raises(InvalidTransitionError) as exc_info:
            validate_transition(RecoveryState.IDLE, RecoveryState.SCRAPING)
        msg = str(exc_info.value)
        assert "IDLE" in msg
        assert "SCRAPING" in msg


# ---------------------------------------------------------------------------
# RecoveryRequest
# ---------------------------------------------------------------------------

class TestRecoveryRequest:
    def test_creation(self, tmp_path):
        req = RecoveryRequest(
            source_device="/dev/sda",
            destination_target="/dev/sdb",
            tool=RecoveryTool.DDRESCUE,
            mapfile_path=tmp_path / "test.map",
            log_path=tmp_path / "test.log",
        )
        assert req.source_device == "/dev/sda"
        assert req.tool is RecoveryTool.DDRESCUE
        assert req.manual_mode_required is True

    def test_frozen(self, tmp_path):
        req = RecoveryRequest(
            source_device="/dev/sda",
            destination_target="/dev/sdb",
            tool=RecoveryTool.DDRESCUE,
            mapfile_path=tmp_path / "test.map",
            log_path=tmp_path / "test.log",
        )
        with pytest.raises((AttributeError, TypeError)):
            req.source_device = "/dev/sdc"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# RecoverySummary — to_dict and save
# ---------------------------------------------------------------------------

class TestRecoverySummary:
    def _make_summary(self, result="success"):
        return RecoverySummary(
            result=result,
            state=RecoveryState.COMPLETED,
            source_device="/dev/sda",
            destination_target="/dev/sdb",
            tool="ddrescue",
            mapfile_path="/tmp/test.map",
            log_path="/tmp/test.log",
            rescued_bytes=500_000_000_000,
            bad_sector_bytes=0,
            bad_areas=0,
            read_errors=0,
            started_at="2026-01-01T00:00:00Z",
            finished_at="2026-01-01T06:00:00Z",
            recommendation="All good.",
        )

    def test_to_dict_keys(self):
        d = self._make_summary().to_dict()
        for key in ("result", "state", "tool", "source", "destination",
                    "mapfile", "rescued_bytes", "bad_sector_bytes",
                    "bad_areas", "read_errors", "started_at", "finished_at",
                    "recommendation"):
            assert key in d

    def test_to_dict_result(self):
        assert self._make_summary("partial").to_dict()["result"] == "partial"

    def test_to_dict_state_is_string(self):
        d = self._make_summary().to_dict()
        assert d["state"] == "COMPLETED"

    def test_save_creates_json(self, tmp_path):
        s = self._make_summary()
        report_path = tmp_path / "report.json"
        s.save(report_path)
        assert report_path.exists()
        data = json.loads(report_path.read_text())
        assert data["result"] == "success"
        assert data["source"] == "/dev/sda"

    def test_save_creates_parent_dirs(self, tmp_path):
        s = self._make_summary()
        report_path = tmp_path / "sub" / "dir" / "report.json"
        s.save(report_path)
        assert report_path.exists()


# ---------------------------------------------------------------------------
# run_precheck — unit tests (all I/O mocked)
# ---------------------------------------------------------------------------

def _make_req(tmp_path, src="/dev/sda", dst="/dev/sdb"):
    return RecoveryRequest(
        source_device=src,
        destination_target=dst,
        tool=RecoveryTool.DDRESCUE,
        mapfile_path=tmp_path / "test.map",
        log_path=tmp_path / "test.log",
    )


class TestRunPrecheck:
    def test_passes_when_all_ok(self, tmp_path):
        req = _make_req(tmp_path)
        with patch("shutil.which", return_value="/usr/bin/ddrescue"), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=500_000_000_000), \
             patch("core.recovery_manager._get_device_meta", return_value={"model": "WD", "serial": "SN123"}):
            report = run_precheck(req, is_manual_mode=True)
        assert report.ok is True
        assert report.blockers == []

    def test_blocked_when_not_manual_mode(self, tmp_path):
        req = _make_req(tmp_path)
        with patch("shutil.which", return_value="/usr/bin/ddrescue"), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=500_000_000_000), \
             patch("core.recovery_manager._get_device_meta", return_value={}):
            report = run_precheck(req, is_manual_mode=False)
        assert report.ok is False
        assert any("Manual-mode" in b for b in report.blockers)

    def test_blocked_when_tool_missing(self, tmp_path):
        req = _make_req(tmp_path)
        with patch("shutil.which", return_value=None), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=500_000_000_000), \
             patch("core.recovery_manager._get_device_meta", return_value={}):
            report = run_precheck(req, is_manual_mode=True)
        assert report.ok is False
        assert any("ddrescue" in b for b in report.blockers)

    def test_blocked_when_source_mounted(self, tmp_path):
        from core.mount_guard import MountEntry
        req = _make_req(tmp_path)
        with patch("shutil.which", return_value="/usr/bin/ddrescue"), \
             patch("core.mount_guard.get_mount_points",
                   return_value=[MountEntry("/dev/sda1", "/")]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=500_000_000_000), \
             patch("core.recovery_manager._get_device_meta", return_value={}):
            report = run_precheck(req, is_manual_mode=True)
        assert report.ok is False
        assert len(report.mounted_violations) >= 1
        assert any("mounted" in b.lower() for b in report.blockers)

    def test_blocked_when_src_equals_dst(self, tmp_path):
        req = _make_req(tmp_path, src="/dev/sda", dst="/dev/sda")
        with patch("shutil.which", return_value="/usr/bin/ddrescue"), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=500_000_000_000), \
             patch("core.recovery_manager._get_device_meta", return_value={}):
            report = run_precheck(req, is_manual_mode=True)
        assert report.ok is False
        assert any("different" in b for b in report.blockers)

    def test_blocked_when_dst_smaller(self, tmp_path):
        req = _make_req(tmp_path)
        def fake_bytes(dev):
            return 500_000_000_000 if "sda" in dev else 100_000_000_000
        with patch("shutil.which", return_value="/usr/bin/ddrescue"), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", side_effect=fake_bytes), \
             patch("pathlib.Path.is_block_device", return_value=True), \
             patch("core.recovery_manager._get_device_meta", return_value={}):
            report = run_precheck(req, is_manual_mode=True)
        assert report.ok is False
        assert any("smaller" in b for b in report.blockers)

    def test_multiple_blockers_accumulated(self, tmp_path):
        req = _make_req(tmp_path, src="/dev/sda", dst="/dev/sda")
        with patch("shutil.which", return_value=None), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=0), \
             patch("core.recovery_manager._get_device_meta", return_value={}):
            report = run_precheck(req, is_manual_mode=False)
        assert report.ok is False
        assert len(report.blockers) >= 3  # manual-mode + tool + same device

    def test_source_meta_returned(self, tmp_path):
        req = _make_req(tmp_path)
        with patch("shutil.which", return_value="/usr/bin/ddrescue"), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=500_000_000_000), \
             patch("core.recovery_manager._get_device_meta",
                   return_value={"model": "WDC WD5000", "serial": "WXA1234"}):
            report = run_precheck(req, is_manual_mode=True)
        assert report.source_model == "WDC WD5000"
        assert report.source_serial == "WXA1234"

    def test_size_fields_returned(self, tmp_path):
        req = _make_req(tmp_path)
        with patch("shutil.which", return_value="/usr/bin/ddrescue"), \
             patch("core.mount_guard.get_mount_points", return_value=[]), \
             patch("core.recovery_manager._get_block_device_bytes", return_value=500_000_000_000), \
             patch("core.recovery_manager._get_device_meta", return_value={}):
            report = run_precheck(req, is_manual_mode=True)
        assert report.source_bytes == 500_000_000_000
        assert report.destination_bytes == 500_000_000_000


# ---------------------------------------------------------------------------
# RecoveryManager — state machine integration (no real worker)
# ---------------------------------------------------------------------------

class TestRecoveryManagerStateMachine:
    def _make_mgr(self, tmp_path):
        from core.recovery_manager import RecoveryManager
        return RecoveryManager(report_dir=tmp_path / "reports")

    def test_initial_state_is_idle(self, tmp_path):
        mgr = self._make_mgr(tmp_path)
        assert mgr.current_state() is RecoveryState.IDLE

    def test_reset_from_failed(self, tmp_path):
        mgr = self._make_mgr(tmp_path)
        mgr._state = RecoveryState.FAILED
        mgr.reset()
        assert mgr.current_state() is RecoveryState.IDLE

    def test_reset_from_completed(self, tmp_path):
        mgr = self._make_mgr(tmp_path)
        mgr._state = RecoveryState.COMPLETED
        mgr.reset()
        assert mgr.current_state() is RecoveryState.IDLE

    def test_reset_from_active_is_noop(self, tmp_path):
        mgr = self._make_mgr(tmp_path)
        mgr._state = RecoveryState.FAST_COPY
        mgr.reset()
        assert mgr.current_state() is RecoveryState.FAST_COPY

    def test_start_does_not_call_local_run_precheck(self, tmp_path):
        # Since helper-precheck is the single source of truth (run by SafeCopyView
        # via _PrecheckWorker before calling start()), RecoveryManager.start() must
        # NOT call the local run_precheck — that would create a dual-precheck divergence.
        from core.recovery_manager import RecoveryManager
        mgr = RecoveryManager(report_dir=tmp_path / "reports")
        req = _make_req(tmp_path)
        emitted = []
        mgr.state_changed.connect(lambda s: emitted.append(s))
        mgr.error_occurred.connect(lambda _: None)

        with patch("core.recovery_manager.run_precheck") as mock_pc, \
             patch.object(mgr, "_launch_worker"):
            mgr.start(req, is_manual_mode=True)
            mock_pc.assert_not_called()

        # start() must still transition through PRECHECK
        assert RecoveryState.PRECHECK in emitted

    def test_start_transitions_to_precheck_then_launches_worker(self, tmp_path):
        from core.recovery_manager import RecoveryManager
        mgr = RecoveryManager(report_dir=tmp_path / "reports")
        req = _make_req(tmp_path)
        emitted = []
        mgr.state_changed.connect(lambda s: emitted.append(s))

        with patch.object(mgr, "_launch_worker") as mock_launch:
            mgr.start(req, is_manual_mode=True)
            mock_launch.assert_called_once_with(req)

        assert RecoveryState.PRECHECK in emitted

    def test_start_refuses_when_not_manual_mode(self, tmp_path):
        """Inner safety net: start() with is_manual_mode=False must not
        launch — callers may have checked the mode before an async gap."""
        from core.recovery_manager import RecoveryManager
        mgr = RecoveryManager(report_dir=tmp_path / "reports")
        req = _make_req(tmp_path)
        emitted, errors = [], []
        mgr.state_changed.connect(lambda s: emitted.append(s))
        mgr.error_occurred.connect(lambda m: errors.append(m))

        with patch.object(mgr, "_launch_worker") as mock_launch:
            mgr.start(req, is_manual_mode=False)
            mock_launch.assert_not_called()

        assert emitted == []                       # no PRECHECK transition
        assert mgr.current_state() is RecoveryState.IDLE
        assert errors                              # refusal surfaced

    def test_pause_outside_active_phase_is_noop(self, tmp_path):
        mgr = self._make_mgr(tmp_path)
        mgr._state = RecoveryState.IDLE
        mgr.pause()  # must not raise
        assert mgr.current_state() is RecoveryState.IDLE

    def test_resume_outside_paused_is_noop(self, tmp_path):
        mgr = self._make_mgr(tmp_path)
        mgr._state = RecoveryState.IDLE
        mgr.resume()  # must not raise

    def test_stop_from_idle_is_noop(self, tmp_path):
        mgr = self._make_mgr(tmp_path)
        mgr.stop()  # must not raise
        assert mgr.current_state() is RecoveryState.IDLE

    def test_helper_path_passed_to_worker(self, tmp_path):
        from core.recovery_manager import RecoveryManager
        mgr = RecoveryManager(
            report_dir=tmp_path / "reports",
            helper_path="/custom/helper.py",
        )
        assert mgr._helper_path == "/custom/helper.py"


# ---------------------------------------------------------------------------
# ddrescue progress parsers
# ---------------------------------------------------------------------------

class TestParseBytes:
    def test_bytes(self):
        assert _parse_bytes("512 B") == 512

    def test_kilobytes(self):
        assert _parse_bytes("1 kB") == 1000

    def test_megabytes(self):
        assert _parse_bytes("1 MB") == 1_000_000

    def test_gigabytes(self):
        assert _parse_bytes("500 GB") == 500_000_000_000

    def test_decimal(self):
        assert _parse_bytes("3.50 GB") == 3_500_000_000

    def test_no_unit_defaults_bytes(self):
        assert _parse_bytes("0") == 0

    def test_empty_returns_zero(self):
        assert _parse_bytes("") == 0


class TestParseRateBps:
    def test_gb_per_s(self):
        assert _parse_rate_bps("3.50 GB/s") == 3_500_000_000.0

    def test_mb_per_s(self):
        assert _parse_rate_bps("100 MB/s") == 100_000_000.0


class TestParseRemaining:
    def test_hms(self):
        assert _parse_remaining("1:02:03") == 3723

    def test_ms(self):
        assert _parse_remaining("5:30") == 330

    def test_none_input(self):
        assert _parse_remaining(None) is None

    def test_invalid_returns_none(self):
        assert _parse_remaining("abc") is None


class TestParseDdrescueProgressLine:
    # Typical ddrescue --verbose status line
    _SAMPLE = (
        "   3.50 GB / 500.11 GB     0.70%   3.50 GB/s  0 B  0 / 0  0.00 B/s  0:00:01"
    )

    def test_parses_percent(self):
        p = parse_ddrescue_progress_line(self._SAMPLE, RecoveryState.FAST_COPY)
        assert p is not None
        assert abs(p.percent - 0.70) < 0.01

    def test_parses_rescued_bytes(self):
        p = parse_ddrescue_progress_line(self._SAMPLE, RecoveryState.FAST_COPY)
        assert p is not None
        assert p.rescued_bytes == 3_500_000_000

    def test_parses_bad_areas_zero(self):
        p = parse_ddrescue_progress_line(self._SAMPLE, RecoveryState.FAST_COPY)
        assert p is not None
        assert p.bad_areas == 0
        assert p.read_errors == 0

    def test_parses_remaining_seconds(self):
        p = parse_ddrescue_progress_line(self._SAMPLE, RecoveryState.FAST_COPY)
        assert p is not None
        assert p.remaining_seconds == 1

    def test_active_phase_matches_arg(self):
        p = parse_ddrescue_progress_line(self._SAMPLE, RecoveryState.SCRAPING)
        assert p is not None
        assert p.active_phase == "SCRAPING"
        assert p.state is RecoveryState.SCRAPING

    def test_returns_none_for_non_progress_line(self):
        assert parse_ddrescue_progress_line("GNU ddrescue 1.27", RecoveryState.FAST_COPY) is None
        assert parse_ddrescue_progress_line("", RecoveryState.FAST_COPY) is None

    def test_parses_with_bad_sectors(self):
        line = "  10.00 GB / 500.00 GB     2.00%   1.00 GB/s  4096 B  3 / 12  0.50 GB/s  0:08:00"
        p = parse_ddrescue_progress_line(line, RecoveryState.SCRAPING)
        assert p is not None
        assert p.bad_areas == 3
        assert p.read_errors == 12
        assert p.bad_sector_bytes == 4096


# ---------------------------------------------------------------------------
# Recovery helper client functions (privileged_helper.py)
# ---------------------------------------------------------------------------

class TestRecoveryHelperClients:
    """Verify that helper client functions build correct pkexec argv."""

    def _fake_run(self, payload: dict):
        """Return a mock that simulates subprocess.run returning JSON payload."""
        import subprocess
        mock_proc = MagicMock()
        mock_proc.returncode = 0
        mock_proc.stdout = json.dumps(payload)
        mock_proc.stderr = ""
        return mock_proc

    def test_recovery_precheck_builds_correct_argv(self, tmp_path):
        from core.privileged_helper import recovery_precheck_via_helper
        payload = {"ok": True, "blockers": [], "warnings": []}
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", return_value=self._fake_run(payload)) as mock_run:
            result = recovery_precheck_via_helper(
                "/dev/sda", "/dev/sdb", tool="ddrescue"
            )
        argv = mock_run.call_args[0][0]
        assert "recovery-precheck" in argv
        assert "--source" in argv and "/dev/sda" in argv
        assert "--destination" in argv and "/dev/sdb" in argv
        assert "--tool" in argv and "ddrescue" in argv
        assert result["ok"] is True

    def test_recovery_start_builds_correct_argv(self, tmp_path):
        from core.privileged_helper import recovery_start_via_helper
        payload = {"ok": True, "pid": 12345, "phase": "FAST_COPY"}
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", return_value=self._fake_run(payload)) as mock_run:
            result = recovery_start_via_helper(
                "/dev/sda", "/dev/sdb",
                "/tmp/test.map", "/tmp/test.log", "FAST_COPY",
            )
        argv = mock_run.call_args[0][0]
        assert "recovery-start" in argv
        assert "--tool" in argv and "ddrescue" in argv
        assert "--phase" in argv and "FAST_COPY" in argv
        assert "--mapfile" in argv and "/tmp/test.map" in argv
        assert result["ok"] is True
        assert result["pid"] == 12345

    def test_recovery_pause_builds_correct_argv(self):
        from core.privileged_helper import recovery_pause_via_helper
        payload = {"ok": True, "action": "SIGINT"}
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", return_value=self._fake_run(payload)) as mock_run:
            result = recovery_pause_via_helper()
        argv = mock_run.call_args[0][0]
        assert "recovery-pause" in argv
        assert result["ok"] is True

    def test_recovery_stop_builds_correct_argv(self):
        from core.privileged_helper import recovery_stop_via_helper
        payload = {"ok": True, "action": "graceful_stop"}
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", return_value=self._fake_run(payload)) as mock_run:
            result = recovery_stop_via_helper()
        argv = mock_run.call_args[0][0]
        assert "recovery-stop" in argv
        assert result["ok"] is True

    def test_recovery_status_builds_correct_argv(self):
        from core.privileged_helper import recovery_status_via_helper
        payload = {"ok": True, "running": False}
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", return_value=self._fake_run(payload)) as mock_run:
            result = recovery_status_via_helper()
        argv = mock_run.call_args[0][0]
        assert "recovery-status" in argv
        assert result["running"] is False

    def test_returns_error_when_pkexec_missing(self):
        from core.privileged_helper import recovery_start_via_helper
        with patch("shutil.which", return_value=None):
            result = recovery_start_via_helper(
                "/dev/sda", "/dev/sdb", "/tmp/t.map", "/tmp/t.log", "FAST_COPY"
            )
        assert result.get("error") == "pkexec_not_found"

    def test_returns_error_when_helper_missing(self, tmp_path):
        from core.privileged_helper import recovery_precheck_via_helper
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("core.privileged_helper._resolve_helper_path",
                   return_value=tmp_path / "nonexistent.py"):
            result = recovery_precheck_via_helper("/dev/sda", "/dev/sdb")
        assert result.get("error") == "helper_not_found"

    def test_resume_uses_same_argv_as_start(self, tmp_path):
        from core.privileged_helper import recovery_resume_via_helper
        payload = {"ok": True, "pid": 9999, "phase": "SCRAPING"}
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", return_value=self._fake_run(payload)) as mock_run:
            result = recovery_resume_via_helper(
                "/dev/sda", "/dev/sdb",
                "/tmp/test.map", "/tmp/test.log", "SCRAPING",
            )
        argv = mock_run.call_args[0][0]
        assert "recovery-resume" in argv
        assert "--tool" in argv and "ddrescue" in argv
        assert "--phase" in argv and "SCRAPING" in argv
        assert result["ok"] is True

    def test_recovery_start_supports_opensuperclone_tool(self, tmp_path):
        from core.privileged_helper import recovery_start_via_helper
        payload = {"ok": True, "pid": 333, "phase": "FAST_COPY"}
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", return_value=self._fake_run(payload)) as mock_run:
            result = recovery_start_via_helper(
                "/dev/sda", "/dev/sdb",
                "/tmp/test.map", "/tmp/test.log", "FAST_COPY",
                tool="opensuperclone",
            )
        argv = mock_run.call_args[0][0]
        assert "--tool" in argv and "opensuperclone" in argv
        assert result["ok"] is True
