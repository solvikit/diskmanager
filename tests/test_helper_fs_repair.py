"""Unit tests for helper FS-repair commands (TODO 10.11)."""

from __future__ import annotations

import importlib.util
import json
import logging
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_fs", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_fs_repair")


def _capture_emit(func, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = func(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


def test_validate_partition_accepts_partition_only():
    assert _HELPER._validate_partition("/dev/sda1") is True
    assert _HELPER._validate_partition("/dev/nvme0n1p1") is True
    assert _HELPER._validate_partition("/dev/mmcblk0p2") is True
    assert _HELPER._validate_partition("/dev/sda") is False


def test_fs_detect_rejects_invalid_target():
    rc, payload = _capture_emit(_HELPER._cmd_fs_detect, "/etc/passwd", _log())
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "invalid_target"


def test_fs_detect_includes_partition_candidates_for_whole_disk():
    lsblk_out = json.dumps(
        {
            "blockdevices": [
                {
                    "name": "nvme0n1",
                    "fstype": None,
                    "children": [
                        {"name": "nvme0n1p1", "fstype": "vfat", "mountpoint": "/boot/efi"},
                        {"name": "nvme0n1p2", "fstype": "ext4", "mountpoint": "/"},
                    ],
                }
            ]
        }
    )
    blkid_out = ""
    with patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run") as mock_run:
        mock_run.side_effect = [
            MagicMock(returncode=0, stdout=lsblk_out, stderr=""),
            MagicMock(returncode=0, stdout=blkid_out, stderr=""),
        ]
        rc, payload = _capture_emit(_HELPER._cmd_fs_detect, "/dev/nvme0n1", _log())

    assert rc == 0
    assert payload["ok"] is True
    parts = payload.get("partitions") or []
    assert len(parts) == 2
    assert parts[0]["device"] == "/dev/nvme0n1p1"
    assert parts[1]["fs_type"] == "ext4"


def test_fsck_ext_readonly_uses_n_flag():
    with patch.object(_HELPER, "_check_fs_repair_mount_guard", return_value=(True, "", [])), \
         patch.object(_HELPER.subprocess, "run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="clean", stderr="")
        rc, payload = _capture_emit(_HELPER._cmd_fsck_ext, "/dev/sda1", True, _log())

    assert rc == 0
    assert payload["ok"] is True
    assert payload["tool"] == "e2fsck"
    assert payload["readonly"] is True

    argv = mock_run.call_args[0][0]
    assert argv[:2] == ["e2fsck", "-n"]
    assert argv[-1] == "/dev/sda1"


def test_fsck_ext_blocks_when_system_mount_detected():
    mounts = [{"device": "/dev/sda1", "mountpoint": "/"}]
    with patch.object(_HELPER, "_check_fs_repair_mount_guard", return_value=(False, "system_mount_blocked", mounts)):
        rc, payload = _capture_emit(_HELPER._cmd_fsck_ext, "/dev/sda1", False, _log())

    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "system_mount_blocked"
    assert payload["mount_points"] == mounts


def test_photorec_rejects_unsafe_output_dir():
    rc, payload = _capture_emit(_HELPER._cmd_photorec_run, "/dev/sda1", "/etc/recovered", _log())
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] in {"output_dir_in_system_path", "output_dir_not_allowlisted"}


def test_surface_validate_rejects_unsafe_mapfile():
    rc, payload = _capture_emit(
        _HELPER._cmd_surface_validate,
        "/dev/sda",
        "/etc/shadow.map",
        _log(),
    )
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] in {"unsafe_mapfile_path", "invalid_mapfile_path"}


def test_surface_validate_allows_non_system_mount(tmp_path):
    """Read-only ddrescue-проход не должен отказывать на примонтированном
    несистемном разделе — запись идёт только в /dev/null."""
    mounts = [{"device": "/dev/sda5", "mountpoint": "/media/user/DATA1"}]
    mapfile = str(tmp_path / "m.surface.map")
    with patch.object(_HELPER, "_get_mounts_for_device", return_value=mounts), \
         patch.object(_HELPER, "_run_fs_tool", return_value=(True, {"returncode": 0})) as mock_run:
        rc, payload = _capture_emit(
            _HELPER._cmd_surface_validate, "/dev/sda5", mapfile, _log())
    assert rc == 0
    assert payload["ok"] is True
    assert payload["mount_points"] == mounts
    assert mock_run.call_args[0][0][:2] == ["ddrescue", "-n"]


def test_surface_validate_blocks_system_mount(tmp_path):
    mounts = [{"device": "/dev/sda1", "mountpoint": "/"}]
    with patch.object(_HELPER, "_get_mounts_for_device", return_value=mounts):
        rc, payload = _capture_emit(
            _HELPER._cmd_surface_validate, "/dev/sda1",
            str(tmp_path / "m.map"), _log())
    assert rc == 2
    assert payload["error"] == "system_mount_blocked"


def test_photorec_refuses_when_disk_op_locked(tmp_path, monkeypatch):
    """photorec читает диск — пока другой op (badblocks/remap) держит
    дисковый лок, отказ device_busy: иначе прочитает тестовый шаблон
    и «восстановит» мусор."""
    import fcntl as _fcntl
    import os as _os
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_photorec_output_dir",
                        lambda d: (True, "", str(tmp_path / "out")))
    monkeypatch.setattr(_HELPER, "_check_fs_repair_mount_guard",
                        lambda d: (True, "", []))
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(_HELPER, "_device_op_lock_path",
                        lambda d: tmp_path / "op.lock")
    held = _os.open(tmp_path / "op.lock", _os.O_RDWR | _os.O_CREAT, 0o600)
    _fcntl.flock(held, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    try:
        rc, payload = _capture_emit(
            _HELPER._cmd_photorec_run, "/dev/sda",
            str(tmp_path / "out"), _log())
    finally:
        _fcntl.flock(held, _fcntl.LOCK_UN)
        _os.close(held)
    assert rc == 2 and payload["error"] == "device_busy"


def test_photorec_takes_and_releases_op_lock(tmp_path, monkeypatch):
    """Позитивный путь: лок захвачен на весь прогон и освобождён после."""
    import fcntl as _fcntl
    import os as _os
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_photorec_output_dir",
                        lambda d: (True, "", str(tmp_path / "out")))
    monkeypatch.setattr(_HELPER, "_check_fs_repair_mount_guard",
                        lambda d: (True, "", []))
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(_HELPER, "_device_op_lock_path",
                        lambda d: tmp_path / "op.lock")
    monkeypatch.setattr(_HELPER, "_run_fs_tool",
                        lambda cmd, timeout: (True, {"returncode": 0}))
    rc, payload = _capture_emit(
        _HELPER._cmd_photorec_run, "/dev/sda", str(tmp_path / "out"), _log())
    assert rc == 0 and payload["ok"] is True
    # Лок отпущен — повторный захват возможен.
    fd = _os.open(tmp_path / "op.lock", _os.O_RDWR)
    _fcntl.flock(fd, _fcntl.LOCK_EX | _fcntl.LOCK_NB)
    _fcntl.flock(fd, _fcntl.LOCK_UN)
    _os.close(fd)


def test_testdisk_refused_while_op_lock_held(tmp_path, monkeypatch):
    """testdisk /list — читатель: пока другой писатель (badblocks -n,
    ремап) держит op-lock диска, testdisk должен отказать — иначе он
    прочитает тестовый шаблон вместо таблицы разделов."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(
        _HELPER, "_check_fs_repair_mount_guard", lambda d: (True, "", []))
    fd, err = _HELPER._try_device_op_lock("/dev/sdb")
    assert fd is not None, err
    try:
        rc, payload = _capture_emit(
            _HELPER._cmd_testdisk_run, "/dev/sdb", _log())
    finally:
        _HELPER._release_device_op_lock(fd)
    assert rc == 2
    assert payload["error"] == "device_busy"
