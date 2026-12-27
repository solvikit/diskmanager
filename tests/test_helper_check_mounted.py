"""Tests for helper check-mounted subcommand and check_mount_via_helper client.

Covers:
  - scripts/diskmanager-helper.py :: _cmd_check_mounted (unit, via main())
  - core/privileged_helper.py     :: check_mount_via_helper (unit)

Run: venv/bin/python3 -m pytest tests/test_helper_check_mounted.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

# Import helper module directly (not via pkexec)
import importlib.util

_helper_path = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_file_location("diskmanager_helper", _helper_path)
_helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helper)

from core.privileged_helper import check_mount_via_helper


# ---------------------------------------------------------------------------
# Helper _cmd_check_mounted — unit tests (no pkexec, direct call)
# ---------------------------------------------------------------------------

class TestHelperCmdCheckMounted:
    def _make_logger(self):
        import logging
        return logging.getLogger("test_helper")

    def test_invalid_device_returns_error(self):
        out = []
        with patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = _helper._cmd_check_mounted("/dev/../../etc/passwd", self._make_logger())
        assert rc == 2
        payload = json.loads("".join(out))
        assert payload["ok"] is False
        assert payload["error"] == "invalid_device"

    def test_not_mounted_via_lsblk(self):
        lsblk_out = json.dumps({"blockdevices": [
            {"name": "sdb", "mountpoint": None, "children": [
                {"name": "sdb1", "mountpoint": None, "children": []}
            ]}
        ]})
        out = []
        with patch("subprocess.run") as mock_run, \
             patch("sys.stdout") as mock_stdout:
            mock_run.return_value = MagicMock(returncode=0, stdout=lsblk_out)
            mock_stdout.write = lambda s: out.append(s)
            rc = _helper._cmd_check_mounted("/dev/sdb", self._make_logger())
        assert rc == 0
        payload = json.loads("".join(out))
        assert payload["ok"] is True
        assert payload["mounted"] is False
        assert payload["mount_points"] == []

    def test_mounted_via_lsblk(self):
        lsblk_out = json.dumps({"blockdevices": [
            {"name": "sda", "mountpoint": None, "children": [
                {"name": "sda1", "mountpoint": "/", "children": []},
                {"name": "sda2", "mountpoint": "/home", "children": []},
            ]}
        ]})
        out = []
        with patch("subprocess.run") as mock_run, \
             patch("sys.stdout") as mock_stdout:
            mock_run.return_value = MagicMock(returncode=0, stdout=lsblk_out)
            mock_stdout.write = lambda s: out.append(s)
            rc = _helper._cmd_check_mounted("/dev/sda", self._make_logger())
        assert rc == 0
        payload = json.loads("".join(out))
        assert payload["ok"] is True
        assert payload["mounted"] is True
        mps = [e["mountpoint"] for e in payload["mount_points"]]
        assert "/" in mps
        assert "/home" in mps

    def test_fallback_proc_mounts_sata(self):
        proc_content = "/dev/sda1 / ext4 rw 0 0\n/dev/sda2 /home ext4 rw 0 0\n"
        out = []
        with patch("subprocess.run", side_effect=FileNotFoundError), \
             patch("builtins.open", mock_open(read_data=proc_content)), \
             patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = _helper._cmd_check_mounted("/dev/sda", self._make_logger())
        assert rc == 0
        payload = json.loads("".join(out))
        assert payload["ok"] is True
        assert payload["mounted"] is True
        mps = [e["mountpoint"] for e in payload["mount_points"]]
        assert "/" in mps

    def test_fallback_proc_mounts_nvme(self):
        """NVMe partitions (nvme0n1p1) must be detected via proc/mounts fallback."""
        proc_content = "/dev/nvme0n1p1 /boot/efi vfat rw 0 0\n/dev/nvme0n1p2 / ext4 rw 0 0\n"
        out = []
        with patch("subprocess.run", side_effect=FileNotFoundError), \
             patch("builtins.open", mock_open(read_data=proc_content)), \
             patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = _helper._cmd_check_mounted("/dev/nvme0n1", self._make_logger())
        assert rc == 0
        payload = json.loads("".join(out))
        assert payload["ok"] is True
        assert payload["mounted"] is True
        mps = [e["mountpoint"] for e in payload["mount_points"]]
        assert "/boot/efi" in mps
        assert "/" in mps

    def test_fallback_proc_mounts_mmcblk(self):
        """mmcblk partitions (mmcblk0p1) must be detected via proc/mounts fallback."""
        proc_content = "/dev/mmcblk0p1 /boot vfat rw 0 0\n/dev/mmcblk0p2 / ext4 rw 0 0\n"
        out = []
        with patch("subprocess.run", side_effect=FileNotFoundError), \
             patch("builtins.open", mock_open(read_data=proc_content)), \
             patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = _helper._cmd_check_mounted("/dev/mmcblk0", self._make_logger())
        assert rc == 0
        payload = json.loads("".join(out))
        assert payload["ok"] is True
        assert payload["mounted"] is True
        mps = [e["mountpoint"] for e in payload["mount_points"]]
        assert "/boot" in mps

    def test_fallback_proc_mounts_no_false_positive(self):
        """sda should not match sdb1."""
        proc_content = "/dev/sdb1 /mnt/data ext4 rw 0 0\n"
        out = []
        with patch("subprocess.run", side_effect=FileNotFoundError), \
             patch("builtins.open", mock_open(read_data=proc_content)), \
             patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = _helper._cmd_check_mounted("/dev/sda", self._make_logger())
        assert rc == 0
        payload = json.loads("".join(out))
        assert payload["mounted"] is False


# ---------------------------------------------------------------------------
# Helper _collect_lsblk_mounts
# ---------------------------------------------------------------------------

class TestCollectLsblkMounts:
    def test_single_mountpoint(self):
        node = {"name": "sda1", "mountpoint": "/", "children": []}
        out = []
        _helper._collect_lsblk_mounts(node, out)
        assert len(out) == 1
        assert out[0]["mountpoint"] == "/"

    def test_mountpoints_list(self):
        node = {"name": "sda1", "mountpoints": ["/boot", None], "children": []}
        out = []
        _helper._collect_lsblk_mounts(node, out)
        assert len(out) == 1
        assert out[0]["mountpoint"] == "/boot"

    def test_recursive_children(self):
        node = {
            "name": "sda", "mountpoint": None,
            "children": [
                {"name": "sda1", "mountpoint": "/", "children": []},
                {"name": "sda2", "mountpoint": "/home", "children": []},
            ]
        }
        out = []
        _helper._collect_lsblk_mounts(node, out)
        assert len(out) == 2


# ---------------------------------------------------------------------------
# Helper recovery safety guards
# ---------------------------------------------------------------------------

class TestHelperRecoverySafety:
    def test_validate_destination_rejects_relative_path(self):
        ok, err = _helper._validate_destination("relative.img")
        assert ok is False
        assert err == "destination_must_be_absolute"

    def test_validate_destination_rejects_system_path(self):
        ok, err = _helper._validate_destination("/etc/passwd.img")
        assert ok is False
        assert err == "destination_in_system_path"

    def test_validate_destination_accepts_home_image(self):
        ok, err = _helper._validate_destination("/home/user/recovery/disk.img")
        assert ok is True
        assert err == ""

    def test_verify_recovery_session_rejects_start_ticks_mismatch(self):
        session = {"pid": 4242, "start_ticks": 111}
        with patch.object(_helper.os, "kill", return_value=None), \
             patch.object(_helper, "_verify_recovery_pid", return_value=True), \
             patch.object(_helper, "_read_proc_start_ticks", return_value=222):
            assert _helper._verify_recovery_session(session) is False

    def test_verify_recovery_session_accepts_matching_identity(self):
        session = {"pid": 4242, "start_ticks": 111}
        with patch.object(_helper.os, "kill", return_value=None), \
             patch.object(_helper, "_verify_recovery_pid", return_value=True), \
             patch.object(_helper, "_read_proc_start_ticks", return_value=111):
            assert _helper._verify_recovery_session(session) is True


# ---------------------------------------------------------------------------
# check_mount_via_helper — client unit tests (pkexec mocked)
# ---------------------------------------------------------------------------

class TestCheckMountViaHelper:
    def _make_payload(self, mounted: bool, mount_points=None):
        return json.dumps({
            "ok": True,
            "mounted": mounted,
            "mount_points": mount_points or [],
        })

    def test_returns_mounted_true(self):
        payload = self._make_payload(True, [{"device": "/dev/sda1", "mountpoint": "/"}])
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=payload, stderr="")
            result = check_mount_via_helper("/dev/sda")
        assert result["mounted"] is True
        assert len(result["mount_points"]) == 1
        assert result["mount_points"][0]["mountpoint"] == "/"

    def test_returns_mounted_false(self):
        payload = self._make_payload(False)
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=payload, stderr="")
            result = check_mount_via_helper("/dev/sdb")
        assert result["mounted"] is False
        assert result["mount_points"] == []

    def test_pkexec_not_found(self):
        with patch("shutil.which", return_value=None):
            result = check_mount_via_helper("/dev/sda")
        assert "error" in result
        assert result["error"] == "pkexec_not_found"

    def test_helper_not_found(self):
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=False):
            result = check_mount_via_helper("/dev/sda")
        assert "error" in result
        assert result["error"] == "helper_not_found"

    def test_helper_timeout(self):
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("subprocess.run", side_effect=subprocess.TimeoutExpired("pkexec", 90)):
            result = check_mount_via_helper("/dev/sda")
        assert result["error"] == "helper_timeout"

    def test_helper_nonzero_exit(self):
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="", stderr="auth failed")
            result = check_mount_via_helper("/dev/sda")
        assert result["error"] == "helper_nonzero"
        assert result["code"] == 1

    def test_helper_invalid_json(self):
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="not json", stderr="")
            result = check_mount_via_helper("/dev/sda")
        assert result["error"] == "helper_json_parse_failed"

    def test_helper_ok_false_payload(self):
        payload = json.dumps({"ok": False, "error": "invalid_device"})
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=payload, stderr="")
            result = check_mount_via_helper("/dev/sda")
        assert result["error"] == "invalid_device"

    def test_exec_exception(self):
        with patch("shutil.which", return_value="/usr/bin/pkexec"), \
             patch("pathlib.Path.exists", return_value=True), \
             patch("subprocess.run", side_effect=OSError("no such file")):
            result = check_mount_via_helper("/dev/sda")
        assert result["error"] == "helper_exec_failed"
