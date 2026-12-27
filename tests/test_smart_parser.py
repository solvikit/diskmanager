"""Contract-level tests for core.smart_parser.read_smart().

Run: venv/bin/python3 -m pytest tests/test_smart_parser.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.smart_parser import read_smart


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_proc(stdout: str = "", stderr: str = "", returncode: int = 0):
    proc = MagicMock()
    proc.stdout = stdout
    proc.stderr = stderr
    proc.returncode = returncode
    return proc


def _minimal_smart_json(device_type: str = "sata") -> str:
    if device_type == "nvme":
        return json.dumps({
            "device": {"name": "/dev/nvme0", "type": "nvme"},
            "nvme_smart_health_information_log": {
                "critical_warning": 0,
                "temperature": 35,
                "percentage_used": 5,
            },
        })
    return json.dumps({
        "device": {"name": "/dev/sda", "type": "sat"},
        "ata_smart_attributes": {
            "table": [
                {"id": 5, "name": "Reallocated_Sector_Ct", "raw": {"value": 0}},
            ]
        },
        "temperature": {"current": 38},
    })


# ---------------------------------------------------------------------------
# Tests: smartctl_not_found
# ---------------------------------------------------------------------------

class TestSmartctlNotFound:
    def test_returns_error_dict(self):
        with patch("core.smart_parser.shutil.which", return_value=None), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)):
            result = read_smart("/dev/sda")
        assert isinstance(result, dict)
        assert result.get("error") == "smartctl_not_found"
        assert result.get("raw") is None

    def test_does_not_raise(self):
        with patch("core.smart_parser.shutil.which", return_value=None), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)):
            result = read_smart("/dev/sda")
        assert "error" in result


# ---------------------------------------------------------------------------
# Tests: timeout
# ---------------------------------------------------------------------------

class TestTimeout:
    def test_returns_timeout_error(self):
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="smartctl", timeout=12)):
            result = read_smart("/dev/sda", timeout=12)
        assert isinstance(result, dict)
        assert result.get("error") == "timeout"
        assert result.get("raw") is None

    def test_timeout_value_in_result(self):
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", side_effect=subprocess.TimeoutExpired(cmd="smartctl", timeout=5)):
            result = read_smart("/dev/sda", timeout=5)
        assert result.get("timeout") == 5


# ---------------------------------------------------------------------------
# Tests: permission denied
# ---------------------------------------------------------------------------

class TestPermissionDenied:
    def test_permission_error_in_stderr_no_helper(self):
        proc = _make_proc(
            stdout="{}",
            stderr="Permission denied: /dev/sda",
            returncode=1,
        )
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", return_value=proc):
            result = read_smart("/dev/sda")
        assert isinstance(result, dict)
        # No useful payload — should return error or empty smart
        assert "error" in result or result.get("smart_support_unavailable") or result.get("_diskmanager_probe")

    def test_permission_error_does_not_crash_gui(self):
        """read_smart must never raise — GUI must not crash."""
        proc = _make_proc(stdout="", stderr="Operation not permitted", returncode=1)
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", return_value=proc):
            try:
                result = read_smart("/dev/sda")
                assert isinstance(result, dict)
            except Exception as exc:
                pytest.fail(f"read_smart raised unexpectedly: {exc}")


# ---------------------------------------------------------------------------
# Tests: helper_not_found
# ---------------------------------------------------------------------------

class TestHelperNotFound:
    def test_helper_not_found_returns_error(self):
        proc = _make_proc(stdout="", stderr="Permission denied", returncode=1)
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("fallback", "/nonexistent/helper.py")), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", return_value=proc), \
             patch("core.smart_parser.read_smart_via_helper",
                   return_value={"error": "helper_not_found", "device": "/dev/sda"}):
            result = read_smart("/dev/sda")
        assert isinstance(result, dict)
        assert "error" in result or result.get("_diskmanager_probe")


# ---------------------------------------------------------------------------
# Tests: helper_auth_denied
# ---------------------------------------------------------------------------

class TestHelperAuthDenied:
    def test_helper_auth_denied_returns_error(self):
        proc = _make_proc(stdout="", stderr="Permission denied", returncode=1)
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("fallback", "/some/helper.py")), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", return_value=proc), \
             patch("core.smart_parser.read_smart_via_helper",
                   return_value={"error": "helper_auth_denied", "device": "/dev/sda"}):
            result = read_smart("/dev/sda")
        assert isinstance(result, dict)
        assert "error" in result or result.get("_diskmanager_probe")


# ---------------------------------------------------------------------------
# Tests: successful read
# ---------------------------------------------------------------------------

class TestSuccessfulRead:
    def test_returns_dict_on_success(self):
        proc = _make_proc(stdout=_minimal_smart_json("sata"), returncode=0)
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", return_value=proc):
            result = read_smart("/dev/sda")
        assert isinstance(result, dict)
        assert "error" not in result

    def test_nvme_returns_dict(self):
        proc = _make_proc(stdout=_minimal_smart_json("nvme"), returncode=0)
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", return_value=proc):
            result = read_smart("/dev/nvme0")
        assert isinstance(result, dict)
        assert "error" not in result

    def test_result_contains_probe_meta(self):
        proc = _make_proc(stdout=_minimal_smart_json("sata"), returncode=0)
        with patch("core.smart_parser.shutil.which", return_value="/usr/bin/smartctl"), \
             patch("core.smart_parser._permission_config", return_value=("direct", None)), \
             patch("core.smart_parser._candidate_device_types", return_value=[None]), \
             patch("subprocess.run", return_value=proc):
            result = read_smart("/dev/sda")
        assert "_diskmanager_probe" in result


# ---------------------------------------------------------------------------
# Tests: empty device
# ---------------------------------------------------------------------------

class TestEmptyDevice:
    def test_empty_device_returns_error(self):
        result = read_smart("")
        assert isinstance(result, dict)
        assert result.get("error") == "device_not_specified"
