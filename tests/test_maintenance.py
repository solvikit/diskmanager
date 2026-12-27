"""Tests for SSD Maintenance (TRIM) module.

Covers:
  - Helper _cmd_fstrim argument validation (path traversal, forbidden paths)
  - Helper _validate_mountpoint security
  - core/maintenance_manager.py: get_trim_targets, is_trim_supported, TrimResult, TrimReport
  - core/privileged_helper.py: fstrim_via_helper argv construction
  - UI integration: SEC_MAINTENANCE in main_window
"""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# Helper tests (_validate_mountpoint + _cmd_fstrim)
# ---------------------------------------------------------------------------

HELPER_PATH = str(Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py")


def _load_helper():
    """Import helper as module without executing main()."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("diskmanager_helper", HELPER_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def helper():
    return _load_helper()


class TestValidateMountpoint:
    """Security validation for fstrim --target argument."""

    def test_valid_root(self, helper, tmp_path):
        """A real existing directory should be valid."""
        assert helper._validate_mountpoint(str(tmp_path)) is True

    def test_nonexistent_path(self, helper):
        assert helper._validate_mountpoint("/nonexistent/path/12345") is False

    def test_file_not_dir(self, helper, tmp_path):
        f = tmp_path / "file.txt"
        f.write_text("x")
        assert helper._validate_mountpoint(str(f)) is False

    def test_forbidden_proc(self, helper):
        assert helper._validate_mountpoint("/proc") is False

    def test_forbidden_sys(self, helper):
        assert helper._validate_mountpoint("/sys") is False

    def test_forbidden_dev(self, helper):
        assert helper._validate_mountpoint("/dev") is False

    def test_forbidden_run_lock(self, helper):
        assert helper._validate_mountpoint("/run/lock") is False

    def test_forbidden_subpath(self, helper):
        assert helper._validate_mountpoint("/proc/self/fd") is False

    def test_relative_path_rejected(self, helper):
        # relative path that doesn't resolve to valid dir
        assert helper._validate_mountpoint("../../../etc") is False

    def test_path_traversal_attempt(self, helper):
        assert helper._validate_mountpoint("/tmp/../proc") is False


class TestCmdFstrim:
    """Test _cmd_fstrim helper command logic."""

    def test_invalid_mountpoint_rejected(self, helper):
        log = MagicMock()
        captured = {}
        original_emit = helper._emit
        def capture_emit(payload, code=0):
            captured.update(payload)
            captured["_code"] = code
            return code
        helper._emit = capture_emit
        try:
            helper._cmd_fstrim("/nonexistent/definitely/not/here", log)
            assert captured.get("ok") is False
            assert captured.get("error") == "invalid_mountpoint"
        finally:
            helper._emit = original_emit

    def test_fstrim_not_found(self, helper, tmp_path):
        """When fstrim binary is not available."""
        log = MagicMock()
        captured = {}
        original_emit = helper._emit
        def capture_emit(payload, code=0):
            captured.update(payload)
            captured["_code"] = code
            return code
        helper._emit = capture_emit
        try:
            with patch.object(helper.subprocess, "run", side_effect=FileNotFoundError):
                helper._cmd_fstrim(str(tmp_path), log)
            assert captured.get("ok") is False
            assert captured.get("error") == "fstrim_not_found"
        finally:
            helper._emit = original_emit

    def test_fstrim_success_parses_bytes(self, helper, tmp_path):
        """Successful fstrim output should parse trimmed bytes."""
        log = MagicMock()
        captured = {}
        original_emit = helper._emit
        def capture_emit(payload, code=0):
            captured.update(payload)
            captured["_code"] = code
            return code
        helper._emit = capture_emit
        try:
            mock_result = MagicMock()
            mock_result.returncode = 0
            mock_result.stdout = "/home: 1073741824 bytes were trimmed"
            mock_result.stderr = ""
            with patch.object(helper.subprocess, "run", return_value=mock_result):
                helper._cmd_fstrim(str(tmp_path), log)
            assert captured.get("ok") is True
            assert captured.get("trimmed_bytes") == 1073741824
        finally:
            helper._emit = original_emit

    def test_fstrim_timeout(self, helper, tmp_path):
        """fstrim exceeding timeout should return timeout error."""
        log = MagicMock()
        captured = {}
        original_emit = helper._emit
        def capture_emit(payload, code=0):
            captured.update(payload)
            captured["_code"] = code
            return code
        helper._emit = capture_emit
        try:
            with patch.object(
                helper.subprocess, "run",
                side_effect=helper.subprocess.TimeoutExpired(cmd="fstrim", timeout=120),
            ):
                helper._cmd_fstrim(str(tmp_path), log)
            assert captured.get("ok") is False
            assert captured.get("error") == "timeout"
        finally:
            helper._emit = original_emit


# ---------------------------------------------------------------------------
# Core maintenance_manager tests
# ---------------------------------------------------------------------------

class TestIsTrimSupported:
    def test_ssd(self):
        from core.maintenance_manager import is_trim_supported
        assert is_trim_supported("SSD") is True

    def test_nvme(self):
        from core.maintenance_manager import is_trim_supported
        assert is_trim_supported("NVMe") is True

    def test_hdd(self):
        from core.maintenance_manager import is_trim_supported
        assert is_trim_supported("HDD") is False

    def test_empty(self):
        from core.maintenance_manager import is_trim_supported
        assert is_trim_supported("") is False

    def test_none(self):
        from core.maintenance_manager import is_trim_supported
        assert is_trim_supported(None) is False


class TestTrimReport:
    def test_all_ok(self):
        from core.maintenance_manager import TrimResult, TrimReport
        r = TrimReport(
            device="/dev/sda",
            results=[TrimResult(mountpoint="/", ok=True, trimmed_bytes=1024)],
            total_trimmed_bytes=1024,
        )
        assert r.all_ok is True
        assert r.partial_ok is False

    def test_partial_ok(self):
        from core.maintenance_manager import TrimResult, TrimReport
        r = TrimReport(
            device="/dev/sda",
            results=[
                TrimResult(mountpoint="/", ok=True, trimmed_bytes=1024),
                TrimResult(mountpoint="/home", ok=False, error="fail"),
            ],
            total_trimmed_bytes=1024,
        )
        assert r.all_ok is False
        assert r.partial_ok is True

    def test_all_failed(self):
        from core.maintenance_manager import TrimResult, TrimReport
        r = TrimReport(
            device="/dev/sda",
            results=[TrimResult(mountpoint="/", ok=False, error="fail")],
        )
        assert r.all_ok is False
        assert r.partial_ok is False

    def test_empty_results(self):
        from core.maintenance_manager import TrimReport
        r = TrimReport(device="/dev/sda")
        assert r.all_ok is False


class TestGetTrimTargets:
    def test_returns_list(self):
        from core.maintenance_manager import get_trim_targets
        from core.mount_guard import MountEntry
        with patch("core.maintenance_manager.get_mount_points") as mock_gmp:
            mock_gmp.return_value = [
                MountEntry(device="/dev/sda1", mountpoint="/"),
                MountEntry(device="/dev/sda2", mountpoint="/home"),
                MountEntry(device="/dev/sda3", mountpoint="[SWAP]"),
                MountEntry(device="/dev/sda4", mountpoint=""),
            ]
            result = get_trim_targets("/dev/sda")
        assert len(result) == 2
        assert result[0].mountpoint == "/"
        assert result[1].mountpoint == "/home"


# ---------------------------------------------------------------------------
# privileged_helper.py: fstrim_via_helper
# ---------------------------------------------------------------------------

class TestFstrimViaHelper:
    def test_pkexec_not_found(self):
        from core.privileged_helper import fstrim_via_helper
        with patch("shutil.which", return_value=None):
            result = fstrim_via_helper("/mnt/data")
        assert result.get("error") == "pkexec_not_found"

    def test_helper_not_found(self, tmp_path):
        from core.privileged_helper import fstrim_via_helper
        with patch("shutil.which", return_value="/usr/bin/pkexec"):
            result = fstrim_via_helper(
                "/mnt/data",
                helper_path=str(tmp_path / "nonexistent_helper.py"),
            )
        assert result.get("error") == "helper_not_found"

    def test_argv_construction(self, tmp_path):
        """Verify the exact pkexec command-line arguments."""
        from core.privileged_helper import fstrim_via_helper
        helper_file = tmp_path / "fake_helper.py"
        helper_file.write_text("#!/usr/bin/env python3\n")

        captured_cmd = []
        def mock_run(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return MagicMock(returncode=0, stdout='{"ok": true}', stderr="")

        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("subprocess.run", side_effect=mock_run):
            fstrim_via_helper("/mnt/data", helper_path=str(helper_file))

        assert "pkexec" in captured_cmd
        assert "fstrim" in captured_cmd
        assert "--target" in captured_cmd
        assert "/mnt/data" in captured_cmd


# ---------------------------------------------------------------------------
# main_window integration
# ---------------------------------------------------------------------------

class TestMainWindowIntegration:
    def test_sec_maintenance_defined(self):
        from ui.main_window import SEC_MAINTENANCE
        assert SEC_MAINTENANCE == 3

    def test_sec_maintenance_in_sections(self):
        from ui.main_window import _get_sections, SEC_MAINTENANCE
        indices = [idx for idx, _ in _get_sections()]
        assert SEC_MAINTENANCE in indices

    def test_sec_maintenance_in_disk_context(self):
        from ui.main_window import _DISK_CONTEXT_SECTIONS, SEC_MAINTENANCE
        assert SEC_MAINTENANCE in _DISK_CONTEXT_SECTIONS
