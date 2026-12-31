"""Tests for core.mount_guard — mount detection logic.

Run: venv/bin/python3 -m pytest tests/test_mount_guard.py -v
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, mock_open, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.mount_guard import (
    MountEntry,
    MountedDeviceError,
    _collect_lsblk_node,
    _query_findmnt,
    _query_lsblk,
    _query_proc_mounts,
    assert_not_mounted,
    get_mount_points,
    is_device_mounted,
)


# ---------------------------------------------------------------------------
# MountEntry
# ---------------------------------------------------------------------------

class TestMountEntry:
    def test_is_root(self):
        e = MountEntry(device="/dev/sda1", mountpoint="/")
        assert e.is_root is True

    def test_not_root(self):
        e = MountEntry(device="/dev/sda2", mountpoint="/home")
        assert e.is_root is False

    def test_is_system_root(self):
        assert MountEntry("/dev/sda1", "/").is_system is True

    def test_is_system_boot(self):
        assert MountEntry("/dev/sda1", "/boot").is_system is True

    def test_is_system_home(self):
        assert MountEntry("/dev/sda2", "/home").is_system is True

    def test_not_system_media(self):
        assert MountEntry("/dev/sdb1", "/media/data").is_system is False

    def test_not_system_mnt(self):
        assert MountEntry("/dev/sdb1", "/mnt/backup").is_system is False


# ---------------------------------------------------------------------------
# MountedDeviceError
# ---------------------------------------------------------------------------

class TestMountedDeviceError:
    def test_message_contains_device(self):
        entries = [MountEntry("/dev/sda1", "/"), MountEntry("/dev/sda2", "/home")]
        err = MountedDeviceError("/dev/sda", entries)
        assert "/dev/sda" in str(err)
        assert "/" in str(err)
        assert "/home" in str(err)

    def test_attributes(self):
        entries = [MountEntry("/dev/sda1", "/boot")]
        err = MountedDeviceError("/dev/sda", entries)
        assert err.device == "/dev/sda"
        assert err.mount_points == entries


# ---------------------------------------------------------------------------
# _collect_lsblk_node
# ---------------------------------------------------------------------------

class TestCollectLsblkNode:
    def test_single_mountpoint(self):
        node = {"name": "sda1", "mountpoint": "/boot", "children": []}
        out = []
        _collect_lsblk_node(node, out)
        assert len(out) == 1
        assert out[0].mountpoint == "/boot"
        assert out[0].device == "/dev/sda1"

    def test_mountpoints_list(self):
        node = {"name": "sda1", "mountpoints": ["/", None], "children": []}
        out = []
        _collect_lsblk_node(node, out)
        assert len(out) == 1
        assert out[0].mountpoint == "/"

    def test_no_mountpoint(self):
        node = {"name": "sda", "mountpoint": None, "children": []}
        out = []
        _collect_lsblk_node(node, out)
        assert out == []

    def test_recursive_children(self):
        node = {
            "name": "sda",
            "mountpoint": None,
            "children": [
                {"name": "sda1", "mountpoint": "/boot", "children": []},
                {"name": "sda2", "mountpoint": "/", "children": []},
            ],
        }
        out = []
        _collect_lsblk_node(node, out)
        assert len(out) == 2
        mountpoints = {e.mountpoint for e in out}
        assert mountpoints == {"/boot", "/"}

    def test_deeply_nested(self):
        node = {
            "name": "sda",
            "mountpoint": None,
            "children": [
                {
                    "name": "sda1",
                    "mountpoint": None,
                    "children": [
                        {"name": "sda1p1", "mountpoint": "/data", "children": []}
                    ],
                }
            ],
        }
        out = []
        _collect_lsblk_node(node, out)
        assert len(out) == 1
        assert out[0].mountpoint == "/data"


# ---------------------------------------------------------------------------
# _query_lsblk
# ---------------------------------------------------------------------------

class TestQueryLsblk:
    def _make_lsblk_output(self, devices):
        return json.dumps({"blockdevices": devices})

    def test_mounted_partition_detected(self):
        output = self._make_lsblk_output([
            {"name": "sda", "mountpoint": None, "children": [
                {"name": "sda1", "mountpoint": "/", "children": []},
                {"name": "sda2", "mountpoint": "/home", "children": []},
            ]}
        ])
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=output)
            result = _query_lsblk("/dev/sda")
        assert result is not None
        assert len(result) == 2
        mps = {e.mountpoint for e in result}
        assert mps == {"/", "/home"}

    def test_not_mounted_returns_empty(self):
        output = self._make_lsblk_output([
            {"name": "sdb", "mountpoint": None, "children": [
                {"name": "sdb1", "mountpoint": None, "children": []}
            ]}
        ])
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=output)
            result = _query_lsblk("/dev/sdb")
        assert result == []

    def test_lsblk_not_found_returns_none(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            result = _query_lsblk("/dev/sda")
        assert result is None

    def test_lsblk_timeout_returns_none(self):
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("lsblk", 5)):
            result = _query_lsblk("/dev/sda")
        assert result is None

    def test_lsblk_nonzero_returns_none(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="")
            result = _query_lsblk("/dev/sda")
        assert result is None

    def test_lsblk_invalid_json_returns_none(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout="not json")
            result = _query_lsblk("/dev/sda")
        assert result is None


# ---------------------------------------------------------------------------
# _query_findmnt
# ---------------------------------------------------------------------------

class TestQueryFindmnt:
    def test_mounted_detected(self):
        output = json.dumps({
            "filesystems": [
                {"target": "/", "source": "/dev/sda1", "fstype": "ext4", "options": "rw"}
            ]
        })
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=output)
            result = _query_findmnt("/dev/sda1")
        assert result is not None
        assert len(result) == 1
        assert result[0].mountpoint == "/"
        assert result[0].fstype == "ext4"

    def test_btrfs_subvol_source_stripped(self):
        output = json.dumps({
            "filesystems": [
                {"target": "/home", "source": "/dev/sda1[/@home]",
                 "fstype": "btrfs", "options": "rw"}
            ]
        })
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0, stdout=output)
            result = _query_findmnt("/dev/sda1")
        assert result[0].device == "/dev/sda1"
        assert result[0].mountpoint == "/home"

    def test_not_mounted_exit1_returns_empty(self):
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=1, stdout="")
            result = _query_findmnt("/dev/sdb1")
        assert result == []

    def test_findmnt_not_found_returns_none(self):
        with patch("subprocess.run", side_effect=FileNotFoundError):
            result = _query_findmnt("/dev/sda")
        assert result is None

    def test_findmnt_timeout_returns_none(self):
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("findmnt", 5)):
            result = _query_findmnt("/dev/sda")
        assert result is None


# ---------------------------------------------------------------------------
# _query_proc_mounts
# ---------------------------------------------------------------------------

class TestQueryProcMounts:
    PROC_MOUNTS_CONTENT = (
        "/dev/sda1 / ext4 rw,relatime 0 0\n"
        "/dev/sda2 /home ext4 rw,relatime 0 0\n"
        "/dev/sdb1 /mnt/data ext4 rw 0 0\n"
        "tmpfs /tmp tmpfs rw 0 0\n"
    )

    def test_whole_disk_finds_partitions(self):
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pathlib.Path.read_text", return_value=self.PROC_MOUNTS_CONTENT):
            result = _query_proc_mounts("/dev/sda")
        assert result is not None
        mps = {e.mountpoint for e in result}
        assert "/" in mps
        assert "/home" in mps

    def test_specific_partition(self):
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pathlib.Path.read_text", return_value=self.PROC_MOUNTS_CONTENT):
            result = _query_proc_mounts("/dev/sdb1")
        assert result is not None
        assert len(result) == 1
        assert result[0].mountpoint == "/mnt/data"

    def test_unmounted_device_returns_empty(self):
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pathlib.Path.read_text", return_value=self.PROC_MOUNTS_CONTENT):
            result = _query_proc_mounts("/dev/sdc")
        assert result == []

    def test_proc_mounts_missing_returns_none(self):
        with patch("pathlib.Path.exists", return_value=False):
            result = _query_proc_mounts("/dev/sda")
        assert result is None

    def test_nvme_partition(self):
        content = "/dev/nvme0n1p1 /boot/efi vfat rw 0 0\n/dev/nvme0n1p2 / ext4 rw 0 0\n"
        with patch("pathlib.Path.exists", return_value=True), \
             patch("pathlib.Path.read_text", return_value=content):
            result = _query_proc_mounts("/dev/nvme0n1")
        assert result is not None
        mps = {e.mountpoint for e in result}
        assert "/boot/efi" in mps
        assert "/" in mps


# ---------------------------------------------------------------------------
# get_mount_points — source priority chain
# ---------------------------------------------------------------------------

class TestGetMountPoints:
    def test_uses_lsblk_first(self):
        entry = MountEntry("/dev/sda1", "/")
        with patch("core.mount_guard._query_lsblk", return_value=[entry]) as mock_lsblk, \
             patch("core.mount_guard._query_findmnt") as mock_findmnt, \
             patch("core.mount_guard._query_proc_mounts") as mock_proc:
            result = get_mount_points("/dev/sda")
        mock_lsblk.assert_called_once_with("/dev/sda")
        mock_findmnt.assert_not_called()
        mock_proc.assert_not_called()
        assert result == [entry]

    def test_empty_lsblk_rechecked_via_proc_mounts(self):
        """lsblk умеет отвечать пусто на живую точку — перепроверяем."""
        entry = MountEntry("/dev/sda1", "/mnt", fstype="vfat",
                           options="ro")
        with patch("core.mount_guard._query_lsblk", return_value=[]), \
             patch("core.mount_guard._query_findmnt", return_value=None), \
             patch("core.mount_guard._query_proc_mounts",
                   return_value=[entry]) as mock_proc:
            result = get_mount_points("/dev/sda")
        mock_proc.assert_called_once_with("/dev/sda")
        assert result == [entry]

    def test_falls_back_to_findmnt_when_lsblk_none(self):
        entry = MountEntry("/dev/sda1", "/")
        with patch("core.mount_guard._query_lsblk", return_value=None), \
             patch("core.mount_guard._query_findmnt", return_value=[entry]) as mock_findmnt, \
             patch("core.mount_guard._query_proc_mounts") as mock_proc:
            result = get_mount_points("/dev/sda")
        mock_findmnt.assert_called_once_with("/dev/sda")
        mock_proc.assert_not_called()
        assert result == [entry]

    def test_falls_back_to_proc_mounts_when_both_none(self):
        entry = MountEntry("/dev/sda1", "/")
        with patch("core.mount_guard._query_lsblk", return_value=None), \
             patch("core.mount_guard._query_findmnt", return_value=None), \
             patch("core.mount_guard._query_proc_mounts", return_value=[entry]) as mock_proc:
            result = get_mount_points("/dev/sda")
        mock_proc.assert_called_once_with("/dev/sda")
        assert result == [entry]

    def test_returns_empty_when_all_none(self):
        with patch("core.mount_guard._query_lsblk", return_value=None), \
             patch("core.mount_guard._query_findmnt", return_value=None), \
             patch("core.mount_guard._query_proc_mounts", return_value=None):
            result = get_mount_points("/dev/sda")
        assert result == []

    def test_lsblk_empty_list_does_not_fallback(self):
        """Empty list (not None) from lsblk means 'not mounted' — no fallback."""
        with patch("core.mount_guard._query_lsblk", return_value=[]) as mock_lsblk, \
             patch("core.mount_guard._query_findmnt") as mock_findmnt:
            result = get_mount_points("/dev/sdb")
        mock_findmnt.assert_not_called()
        assert result == []


# ---------------------------------------------------------------------------
# is_device_mounted
# ---------------------------------------------------------------------------

class TestIsDeviceMounted:
    def test_true_when_mounted(self):
        with patch("core.mount_guard.get_mount_points",
                   return_value=[MountEntry("/dev/sda1", "/")]):
            assert is_device_mounted("/dev/sda") is True

    def test_false_when_not_mounted(self):
        with patch("core.mount_guard.get_mount_points", return_value=[]):
            assert is_device_mounted("/dev/sdb") is False


# ---------------------------------------------------------------------------
# assert_not_mounted
# ---------------------------------------------------------------------------

class TestAssertNotMounted:
    def test_raises_when_mounted(self):
        entries = [MountEntry("/dev/sda1", "/")]
        with patch("core.mount_guard.get_mount_points", return_value=entries):
            with pytest.raises(MountedDeviceError) as exc_info:
                assert_not_mounted("/dev/sda")
        assert exc_info.value.device == "/dev/sda"
        assert exc_info.value.mount_points == entries

    def test_no_raise_when_not_mounted(self):
        with patch("core.mount_guard.get_mount_points", return_value=[]):
            assert_not_mounted("/dev/sdb")  # must not raise


# ---------------------------------------------------------------------------
# udisksctl_error с options (спасение файлов: mount -o ro)
# ---------------------------------------------------------------------------

class TestUdisksctlErrorOptions:
    def test_mount_ro_passes_option(self):
        from core.mount_guard import udisksctl_error
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0, stdout="Mounted", stderr="")
            err = udisksctl_error("mount", "/dev/sdc1", options="ro")
        cmd = mock_run.call_args[0][0]
        assert "-o" in cmd
        assert cmd[cmd.index("-o") + 1] == "ro"
        assert err == ""

    def test_mount_without_option_unchanged(self):
        from core.mount_guard import udisksctl_error
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(
                returncode=0, stdout="Mounted", stderr="")
            udisksctl_error("mount", "/dev/sdc1")
        assert "-o" not in mock_run.call_args[0][0]


# ---------------------------------------------------------------------------
# get_mount_details — источник с fstype/options для спасателя файлов
# ---------------------------------------------------------------------------

class TestGetMountDetails:
    def test_prefers_findmnt_over_lsblk(self):
        """lsblk не даёт options/fstype — берём findmnt."""
        from core.mount_guard import get_mount_details
        bare = MountEntry(device="/dev/sda1", mountpoint="/mnt")
        full = MountEntry(device="/dev/sda1", mountpoint="/mnt",
                          fstype="vfat", options="ro,noexec")
        with patch("core.mount_guard._query_findmnt",
                   return_value=[full]), \
             patch("core.mount_guard._query_lsblk",
                   return_value=[bare]) as m_lsblk:
            res = get_mount_details("/dev/sda")
        m_lsblk.assert_not_called()
        assert res[0].options == "ro,noexec"
        assert res[0].fstype == "vfat"

    def test_empty_findmnt_falls_back_to_proc_mounts(self):
        """findmnt --source /dev/sdc не видит разделы диска — идём дальше."""
        from core.mount_guard import get_mount_details
        full = MountEntry(device="/dev/sdc1", mountpoint="/mnt",
                          fstype="vfat", options="ro")
        with patch("core.mount_guard._query_findmnt",
                   return_value=[]), \
             patch("core.mount_guard._query_proc_mounts",
                   return_value=[full]), \
             patch("core.mount_guard._query_lsblk") as m_lsblk:
            res = get_mount_details("/dev/sdc")
        m_lsblk.assert_not_called()
        assert res[0].device == "/dev/sdc1"
        assert res[0].options == "ro"

    def test_falls_back_to_proc_mounts(self):
        from core.mount_guard import get_mount_details
        full = MountEntry(device="/dev/sda1", mountpoint="/mnt",
                          fstype="vfat", options="ro")
        with patch("core.mount_guard._query_findmnt",
                   return_value=None), \
             patch("core.mount_guard._query_proc_mounts",
                   return_value=[full]), \
             patch("core.mount_guard._query_lsblk") as m_lsblk:
            res = get_mount_details("/dev/sda")
        m_lsblk.assert_not_called()
        assert res[0].fstype == "vfat"

    def test_neighbor_device_mount_not_matched(self):
        """Пустой findmnt + смонтированный sdb1 не делает sda «подключённой»."""
        from core.mount_guard import get_mount_details
        # Живой фильтр _query_proc_mounts: ни sdb1, ни sdaa1 не матчатся sda.
        with patch("core.mount_guard._query_findmnt", return_value=[]), \
             patch("pathlib.Path.read_text",
                   return_value="/dev/sdb1 /a vfat rw 0 0\n"
                                "/dev/sdaa1 /b vfat rw 0 0\n"):
            res = get_mount_details("/dev/sda")
        assert res == []

    def test_lsblk_last_resort(self):
        from core.mount_guard import get_mount_details
        bare = MountEntry(device="/dev/sda1", mountpoint="/mnt")
        with patch("core.mount_guard._query_findmnt",
                   return_value=None), \
             patch("core.mount_guard._query_proc_mounts",
                   return_value=None), \
             patch("core.mount_guard._query_lsblk",
                   return_value=[bare]):
            res = get_mount_details("/dev/sda")
        assert res[0].mountpoint == "/mnt"
