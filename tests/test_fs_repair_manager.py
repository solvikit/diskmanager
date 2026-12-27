"""Unit tests for core.fs_repair_manager."""

from __future__ import annotations

from unittest.mock import patch

from core.fs_repair_manager import FSRepairManager
from core.mount_guard import MountEntry, MountedDeviceError


class _AutoMode:
    def is_auto(self) -> bool:
        return True


class _ManualMode:
    def is_auto(self) -> bool:
        return False


def test_run_repair_blocked_in_auto_mode():
    mgr = FSRepairManager(op_mode_mgr=_AutoMode())
    result = mgr.run_repair("/dev/sda1")
    assert result["ok"] is False
    assert result["error"] == "auto_mode_blocks_write"


def test_run_check_dispatches_ext_readonly():
    mgr = FSRepairManager(op_mode_mgr=_ManualMode())

    with patch("core.fs_repair_manager.assert_not_mounted", return_value=None), \
         patch("core.fs_repair_manager.fs_detect_via_helper", return_value={"ok": True, "fs_type": "ext4"}), \
         patch("core.fs_repair_manager.fsck_ext_via_helper", return_value={"ok": True}) as mock_ext:
        result = mgr.run_check("/dev/sda1", readonly=True)

    assert result["ok"] is True
    assert mock_ext.called
    kwargs = mock_ext.call_args.kwargs
    assert kwargs["readonly"] is True


def test_run_check_returns_system_mount_blocked():
    mgr = FSRepairManager(op_mode_mgr=_ManualMode())
    err = MountedDeviceError(
        "/dev/sda1",
        [MountEntry(device="/dev/sda1", mountpoint="/")],
    )
    with patch("core.fs_repair_manager.assert_not_mounted", side_effect=err):
        result = mgr.run_check("/dev/sda1", readonly=True)

    assert result["ok"] is False
    assert result["error"] == "system_mount_blocked"
    assert result["mount_points"][0]["mountpoint"] == "/"


def test_run_check_returns_fs_mismatch_when_expected_differs():
    mgr = FSRepairManager(op_mode_mgr=_ManualMode())
    with patch("core.fs_repair_manager.assert_not_mounted", return_value=None), \
         patch("core.fs_repair_manager.fs_detect_via_helper", return_value={"ok": True, "fs_type": "xfs"}):
        result = mgr.run_check("/dev/sda1", expected_fs="ext4", readonly=True)
    assert result["ok"] is False
    assert result["error"] == "fs_type_mismatch"


def test_run_photorec_manual_mode_calls_helper():
    mgr = FSRepairManager(op_mode_mgr=_ManualMode())

    with patch("core.fs_repair_manager.assert_not_mounted", return_value=None), \
         patch("core.fs_repair_manager.photorec_run_via_helper", return_value={"ok": True}) as mock_pr:
        result = mgr.run_photorec("/dev/sda1", "/tmp/out")

    assert result["ok"] is True
    assert mock_pr.called


def test_surface_validation_advisory_for_nvme():
    mgr = FSRepairManager(op_mode_mgr=_ManualMode())
    result = mgr.run_surface_validation("/dev/nvme0n1", device_type="NVMe")
    assert result["ok"] is True
    assert result["mode"] == "advisory"
