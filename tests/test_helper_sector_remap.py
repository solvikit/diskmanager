"""Unit tests for helper sector-remap / lba-to-file commands (W3.1)."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import signal
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_remap", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_sector_remap")


def _capture_emit(func, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = func(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


def test_remap_rejects_lba_not_in_scan():
    ok, err = _HELPER._validate_remap(
        lba=123, allowed={19, 20}, mounts=[], via_usb=False, physical_ratio=8)
    assert not ok and err == "lba_not_in_scan"


def test_remap_rejects_usb_and_mounted():
    assert _HELPER._validate_remap(lba=19, allowed={19}, mounts=[], via_usb=True,
                                   physical_ratio=1) == (False, "usb_bridge_blocked")
    assert _HELPER._validate_remap(lba=19, allowed={19}, mounts=[{"mountpoint": "/mnt/a"}],
                                   via_usb=False, physical_ratio=1) == (False, "device_mounted")


def test_remap_rejects_system_disk():
    mounts = [{"mountpoint": "/home"}]
    assert _HELPER._validate_remap(lba=19, allowed={19}, mounts=mounts,
                                   via_usb=False, physical_ratio=1) == (False, "system_disk_blocked")


def test_remap_group_covers_physical_sector():
    assert _HELPER._remap_group(19, physical_ratio=8) == list(range(16, 24))
    assert _HELPER._remap_group(19, physical_ratio=1) == [19]


def test_scan_bad_sectors_reads_ndjson(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    f = tmp_path / "sdb.SN1.ndjson"
    f.write_text(
        '{"kind": "block", "lba": 0, "ms": 3}\n'
        '{"kind": "sector", "lba": 19, "error": "read_failed"}\n'
        '{"kind": "sector", "lba": 20, "error": "read_failed"}\n'
        '{"kind": "sector", "lba": 21, "ms": 1}\n'
        'not json\n'
    )
    assert _HELPER._scan_bad_sectors("/dev/sdb", "SN1") == {19, 20}


def test_sector_remap_cmd_rejects_serial_mismatch(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    with patch.object(_HELPER, "_device_identity", return_value="REAL"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "WRONG", 19, False, _log()
        )
    assert rc == 2
    assert payload["ok"] is False
    assert payload["error"] == "serial_mismatch"


def test_sector_remap_cmd_accepts_media_identity(tmp_path, monkeypatch):
    """Съёмный диск: UI шлёт media-… — серийник сверяется с
    _device_identity, а scan-файл ищется под тем же номером (scan пишет
    по media-identity, не по серийнику ридера)."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    (tmp_path / "sdz.media-9-100-b1.ndjson").write_text(
        '{"kind": "sector", "lba": 19, "error": "x"}\n'
    )
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: 512)
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    fake_dev = tmp_path / "fake-dev"
    fake_dev.write_bytes(b"\x00" * 8192)
    monkeypatch.setattr(
        _HELPER, "_open_device_excl", lambda d: os.open(str(fake_dev), os.O_RDWR))
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)
    monkeypatch.setattr(_HELPER, "_pread_probe_sector", lambda fd, lba: "eio")
    with patch.object(_HELPER, "_device_identity", return_value="media-9-100-b1"), \
         patch.object(_HELPER, "_device_serial_smartctl", return_value="READER-SN"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run",
                      return_value=MagicMock(returncode=0, stdout="", stderr="")):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdz", "media-9-100-b1", 19, True, _log()
        )
    assert rc == 0 and payload["ok"] is True
    assert payload["results"] == [{"lba": 19, "action": "skipped_readable"}]


def test_sector_remap_cmd_rejects_mounted(tmp_path, monkeypatch):
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    mounts = [{"device": "/dev/sdb1", "mountpoint": "/mnt/data"}]
    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=mounts):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log()
        )
    assert rc == 2
    assert payload["error"] == "device_mounted"


def test_sector_remap_cmd_remaps_group(tmp_path, monkeypatch):
    """Full path: unreadable sector 19 -> write + verify -> remapped; 20 readable -> skipped."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    (tmp_path / "sdb.SN1.ndjson").write_text(
        '{"kind": "sector", "lba": 19, "error": "x"}\n'
        '{"kind": "sector", "lba": 20, "error": "x"}\n'
    )
    sysfs = {
        "queue/logical_block_size": 512,
        "queue/physical_block_size": 4096,  # ratio 8 -> group covers 16..24
    }
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    fake_dev = tmp_path / "fake-dev"
    fake_dev.write_bytes(b"\x00" * 8192)
    monkeypatch.setattr(
        _HELPER, "_open_device_excl",
        lambda d: os.open(str(fake_dev), os.O_RDWR))
    # st_rdev tmp-файла — 0, не dev_t: гарда подмены диска в тестах
    # отключается здесь, отдельный тест крутит её явно.
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)
    # pread-подтверждение media-ошибки на regular-файле недоступно
    # (BLKSSZGET → ENOTTY): в тестах ошибка носителя считается
    # подтверждённой, как и до введения второго канала проверки.
    monkeypatch.setattr(
        _HELPER, "_pread_probe_sector", lambda fd, lba: "eio")

    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        if "--read-sector" in argv and "19" in argv and len(
            [c for c in calls if "--read-sector" in c and "19" in c]
        ) == 1:
            return MagicMock(returncode=1, stdout="", stderr="i/o error")
        if "--read-sector" in argv and "20" in argv:
            return MagicMock(returncode=0, stdout="data", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, True, _log()
        )

    assert rc == 0 and payload["ok"] is True
    by_lba = {r["lba"]: r["action"] for r in payload["results"]}
    assert by_lba[19] == "remapped"
    assert by_lba[20] == "skipped_readable"
    write_calls = [c for c in calls if "--write-sector" in c]
    assert len(write_calls) == 1 and "19" in write_calls[0]
    assert "--yes-i-know-what-i-am-doing" in write_calls[0]


# ---------------------------------------------------------------------------
# Deep-review regressions (P1/P2)
# ---------------------------------------------------------------------------

def _remap_env(tmp_path, monkeypatch, *, lbas=(19,), ratio=8):
    """Common fixture: surface file + sysfs ratio + non-USB."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    lines = "".join(
        '{"kind": "sector", "lba": %d, "error": "x"}\n' % s for s in lbas
    )
    (tmp_path / "sdb.SN1.ndjson").write_text(lines)
    sysfs = {
        "queue/logical_block_size": 512,
        "queue/physical_block_size": 512 * ratio,
    }
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    # O_EXCL-дескриптор держится весь прогон (ядро-гарда от монтирования);
    # в тесте подменяем fd реального /dev/sdb дескриптором tmp-файла.
    fake_dev = tmp_path / "fake-dev"
    fake_dev.write_bytes(b"\x00" * 8192)
    monkeypatch.setattr(
        _HELPER, "_open_device_excl",
        lambda d: os.open(str(fake_dev), os.O_RDWR))
    # st_rdev tmp-файла — 0, не dev_t: гарда подмены диска в тестах
    # отключается здесь, отдельный тест крутит её явно.
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)
    # pread-подтверждение media-ошибки на regular-файле недоступно
    # (BLKSSZGET → ENOTTY): в тестах ошибка носителя считается
    # подтверждённой, как и до введения второго канала проверки.
    monkeypatch.setattr(
        _HELPER, "_pread_probe_sector", lambda fd, lba: "eio")


def test_remap_writes_only_confirmed_lbas(tmp_path, monkeypatch):
    """P1: neighbours in the physical group must not be written."""
    _remap_env(tmp_path, monkeypatch, lbas=(19, 20), ratio=8)  # group 16..24
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        if "--read-sector" in argv and "19" in argv:
            return MagicMock(returncode=1, stdout="", stderr="err")
        return MagicMock(returncode=0, stdout="ok", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log()
        )

    assert rc == 0 and payload["ok"] is True
    written = {
        c[c.index("--write-sector") + 1]
        for c in calls if "--write-sector" in c
    }
    assert written <= {"19", "20"}  # nothing outside the confirmed set
    by_lba = {r["lba"]: r["action"] for r in payload["results"]}
    for s in (16, 17, 18, 21, 22, 23):
        assert by_lba[s] == "skipped_unconfirmed", by_lba


def test_remap_rechecks_mounts_before_write(tmp_path, monkeypatch):
    """P1: partitions mounted between validation and write must stop the write."""
    _remap_env(tmp_path, monkeypatch, lbas=(19,), ratio=1)
    mount_states = [
        [],  # initial validation
        [{"device": "/dev/sdb1", "mountpoint": "/mnt/new"}],  # pre-write recheck
    ]
    calls = []
    state = {"n": 0}

    def mounts(_dev):
        state["n"] += 1
        return mount_states[min(state["n"] - 1, 1)]

    def fake_run(argv, **kw):
        calls.append(argv)
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", side_effect=mounts), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log()
        )

    assert rc == 0
    writes = [c for c in calls if "--write-sector" in c]
    assert not writes, "hdparm --write-sector executed after device got mounted"
    assert any(r.get("stage") == "mount_guard" for r in payload["results"])


def test_remap_device_busy_when_lock_held(tmp_path, monkeypatch):
    """P1: per-device op lock refuses a parallel destructive op."""
    import fcntl

    _remap_env(tmp_path, monkeypatch, lbas=(19,), ratio=1)
    lock_path = _HELPER._device_op_lock_path("/dev/sdb")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = lock_path.open("w")
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
             patch.object(_HELPER, "_get_mounts_for_device", return_value=[]):
            rc, payload = _capture_emit(
                _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log()
            )
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        fd.close()
    assert rc == 2 and payload["ok"] is False
    assert payload["error"] == "device_busy"


def test_lba_to_file_search_paths_include_installed_layout():
    """P2: installed package puts lba_to_file.py under /opt/diskmanager/core."""
    cands = _HELPER._lba_to_file_candidates()
    assert Path("/opt/diskmanager/core/lba_to_file.py") in cands
    here = Path(_HELPER.__file__).resolve().parent
    assert here / "core" / "lba_to_file.py" in cands


def test_lba_to_file_loader_installed_layout(tmp_path, monkeypatch):
    """Loader resolves the module from the installed /usr/libexec-like layout."""
    monkeypatch.setattr(_HELPER, "_LBA_TO_FILE_MODULE", None)
    libexec = tmp_path / "usr" / "libexec"
    (libexec / "core").mkdir(parents=True)
    (libexec / "diskmanager-helper.py").write_text("# stub")
    (libexec / "core" / "lba_to_file.py").write_text("MARKER = 42\n")
    monkeypatch.setattr(_HELPER, "__file__", str(libexec / "diskmanager-helper.py"))
    mod = _HELPER._load_lba_to_file()
    assert mod is not None and getattr(mod, "MARKER", None) == 42


def test_lba_to_file_cmd_debugfs_failure(tmp_path, monkeypatch):
    """P2: debugfs failure must surface as owner_check_failed, not 'free space'."""
    def fake_sysfs_read(self, *a, **kw):
        return "2048"

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="ext4\n", stderr="")
        if argv[:1] == ["tune2fs"]:
            return MagicMock(returncode=0, stdout="Block size: 4096\n", stderr="")
        if argv[:1] == ["debugfs"]:
            return MagicMock(returncode=1, stdout="", stderr="bad magic")
        return MagicMock(returncode=1, stdout="", stderr="")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(_HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert payload["ok"] is False
    assert payload["error"] == "owner_check_failed"


def test_lba_to_file_cmd_ntfs_failure(tmp_path, monkeypatch):
    """P2: ntfscluster rc != 0 -> owner_check_failed, not 'free space'."""
    def fake_sysfs_read(self, *a, **kw):
        return "2048"

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="ntfs\n", stderr="")
        if argv[:1] == ["ntfscluster"]:
            return MagicMock(returncode=9, stdout="", stderr="corrupt")
        return MagicMock(returncode=1, stdout="", stderr="")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(_HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert payload["ok"] is False
    assert payload["error"] == "owner_check_failed"


def test_remap_rechecks_mounts_after_failed_read(tmp_path, monkeypatch):
    """P1: mount appearing DURING the 30s read must still block the write."""
    _remap_env(tmp_path, monkeypatch, lbas=(19,), ratio=1)
    mounted = {"v": False}
    calls = []

    def mounts(_dev):
        return [{"device": "/dev/sdb1", "mountpoint": "/mnt/x"}] if mounted["v"] else []

    def fake_run(argv, **kw):
        calls.append(argv)
        if "--read-sector" in argv:
            mounted["v"] = True  # mount appears while read is in flight
            return MagicMock(returncode=1, stdout="", stderr="i/o error")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", side_effect=mounts), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log()
        )

    writes = [c for c in calls if "--write-sector" in c]
    assert not writes
    assert any(r.get("stage") == "mount_guard" for r in payload["results"])


def test_scan_run_refused_while_op_lock_held(tmp_path, monkeypatch):
    """P2: surface-scan-run must take the same per-device lock as remap.

    (the reverse direction — remap blocked by a running scan — is the same
    lock path, covered by test_remap_device_busy_when_lock_held.)
    """
    import fcntl

    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(
        _HELPER, "_system_mount_block", lambda d: (False, [])
    )
    monkeypatch.setattr(_HELPER, "_device_identity", lambda d: "S1")
    # безопасность: никогда не доходить до реального чтения /dev/sda —
    # scan loop заглушен, size>0 чтобы дойти до точки захвата lock'а.
    sysfs = {"queue/logical_block_size": 512, "queue/physical_block_size": 512,
             "size": 100}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )
    monkeypatch.setattr(_HELPER, "_surface_scan_loop", lambda *a, **kw: None)

    # прежний результат скана — должен остаться нетронутым при отказе
    result_file = tmp_path / "sda.S1.ndjson"
    seed = '{"kind": "sector", "lba": 19, "error": "x"}\n'
    result_file.write_text(seed)

    lock_path = _HELPER._device_op_lock_path("/dev/sda")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = lock_path.open("w")
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        fd.close()
    assert rc != 0
    assert result_file.read_text() == seed  # старый NDJSON не затёрт


def test_lba_to_file_cmd_debugfs_stderr_error(tmp_path, monkeypatch):
    """P2: debugfs rc=0 but FS-open error on stderr -> owner_check_failed."""
    def fake_sysfs_read(self, *a, **kw):
        return "2048"

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="ext4\n", stderr="")
        if argv[:1] == ["tune2fs"]:
            return MagicMock(returncode=0, stdout="Block size: 4096\n", stderr="")
        if argv[:1] == ["debugfs"]:
            return MagicMock(
                returncode=0,
                stdout="",
                stderr="debugfs 1.47.0 (5-Feb-2023)\n"
                       "Can't open filesystem: Bad magic number in super-block\n",
            )
        return MagicMock(returncode=1, stdout="", stderr="")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(_HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert payload["ok"] is False
    assert payload["error"] == "owner_check_failed"


def test_lba_to_file_cmd_debugfs_empty_answer(tmp_path, monkeypatch):
    """P2: empty icheck output (no parseable rows) -> owner_check_failed."""
    def fake_sysfs_read(self, *a, **kw):
        return "2048"

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="ext4\n", stderr="")
        if argv[:1] == ["tune2fs"]:
            return MagicMock(returncode=0, stdout="Block size: 4096\n", stderr="")
        if argv[:1] == ["debugfs"]:
            return MagicMock(returncode=0, stdout="Block\tInode number\n", stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(_HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert payload["ok"] is False
    assert payload["error"] == "owner_check_failed"


def test_lba_to_file_cmd_block_not_found_is_free(tmp_path, monkeypatch):
    """P1: '<block not found>' + testb 'not in use' -> блок действительно свободен."""
    def fake_sysfs_read(self, *a, **kw):
        return "2048"

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="ext4\n", stderr="")
        if argv[:1] == ["tune2fs"]:
            return MagicMock(returncode=0, stdout="Block size: 4096\n", stderr="")
        if argv[:1] == ["debugfs"] and "icheck" in argv[2]:
            return MagicMock(
                returncode=0,
                stdout="Block\tInode number\n369\t<block not found>\n",
                stderr="",
            )
        if argv[:1] == ["debugfs"] and "testb" in argv[2]:
            return MagicMock(returncode=0, stdout="Block 369 not in use\n", stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(_HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert rc == 0 and payload["ok"] is True
    assert payload["files"] == [{"lba": 5000, "path": None}]


def test_lba_to_file_cmd_ownerless_allocated_is_metadata(tmp_path, monkeypatch):
    """P1: '<block not found>' + testb 'marked in use' -> метаданные ФС, не «свободно»."""
    def fake_sysfs_read(self, *a, **kw):
        return "2048"

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="ext4\n", stderr="")
        if argv[:1] == ["tune2fs"]:
            return MagicMock(returncode=0, stdout="Block size: 4096\n", stderr="")
        if argv[:1] == ["debugfs"] and "icheck" in argv[2]:
            return MagicMock(
                returncode=0,
                stdout="Block\tInode number\n369\t<block not found>\n",
                stderr="",
            )
        if argv[:1] == ["debugfs"] and "testb" in argv[2]:
            return MagicMock(returncode=0, stdout="Block 369 marked in use\n", stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(_HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert rc == 0 and payload["ok"] is True
    assert payload["files"][0]["owner"] == "metadata"
    assert payload["files"][0]["path"] is None


def test_scan_run_refusal_writes_status(tmp_path, monkeypatch):
    """P2: отказ worker'а по device_busy должен попасть в status-файл и API status."""
    import fcntl

    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    _patch_session_lock(monkeypatch, tmp_path)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(
        _HELPER, "_system_mount_block", lambda d: (False, [])
    )
    monkeypatch.setattr(_HELPER, "_device_identity", lambda d: "S1")
    sysfs = {"queue/logical_block_size": 512, "queue/physical_block_size": 512,
             "size": 100}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default)
    )
    monkeypatch.setattr(_HELPER, "_surface_scan_loop", lambda *a, **kw: None)

    result_file = tmp_path / "sda.S1.ndjson"
    seed = '{"kind": "sector", "lba": 19, "error": "x"}\n'
    result_file.write_text(seed)

    lock_path = _HELPER._device_op_lock_path("/dev/sda")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = lock_path.open("w")
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        fd.close()
    assert rc != 0
    assert result_file.read_text() == seed

    rc2, status = _capture_emit(
        _HELPER._cmd_surface_scan_status, _log(), "/dev/sda", "S1")
    assert status["ok"] is True and status["running"] is False
    last = status.get("last_status") or {}
    assert last.get("state") == "refused"
    assert last.get("error") == "device_busy"


# ---------------------------------------------------------------------------
# Status-файл попытки скана: per-device, все пути отказа, running/killed/done
# ---------------------------------------------------------------------------

def _scan_env(tmp_path, monkeypatch, sysfs=None, serial="S1"):
    """Общая заглушка окружения surface-scan-run (без op-lock и loop)."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: True)
    monkeypatch.setattr(_HELPER, "_validate_partition", lambda d: False)
    monkeypatch.setattr(
        _HELPER, "_system_mount_block", lambda d: (False, []))
    monkeypatch.setattr(_HELPER, "_device_identity", lambda d: serial)
    sysfs = sysfs or {"queue/logical_block_size": 512,
                      "queue/physical_block_size": 512, "size": 100}
    monkeypatch.setattr(
        _HELPER, "_sysfs_int", lambda dev, rel, default: sysfs.get(rel, default))
    monkeypatch.setattr(_HELPER, "_surface_scan_loop", lambda *a, **kw: None)


def _read_status(tmp_path, name="sda.S1.status.json"):
    f = tmp_path / name
    return json.loads(f.read_text()) if f.exists() else None


def test_status_filtered_by_device(tmp_path, monkeypatch):
    """last_status берётся из файла запрошенного device+serial, не «самого свежего»."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    _patch_session_lock(monkeypatch, tmp_path)
    a = tmp_path / "sda.SA.status.json"
    b = tmp_path / "sdb.SB.status.json"
    a.write_text(json.dumps(
        {"state": "refused", "error": "device_busy", "ts": time.time()}))
    b.write_text(json.dumps({"state": "done", "ts": time.time()}))
    os.utime(a, (1, 1))  # sda старше — «самый свежий» это sdb

    rc, p = _capture_emit(
        _HELPER._cmd_surface_scan_status, _log(), "/dev/sda", "SA")
    assert p["last_status"]["state"] == "refused"
    rc, p = _capture_emit(
        _HELPER._cmd_surface_scan_status, _log(), "/dev/sdb", "SB")
    assert p["last_status"]["state"] == "done"
    # без device — обратная совместимость: самый свежий по mtime
    rc, p = _capture_emit(_HELPER._cmd_surface_scan_status, _log())
    assert p["last_status"]["state"] == "done"


def test_status_broken_json_skipped(tmp_path, monkeypatch):
    """Битый JSON-файл не возвращается и не ломает чтение остальных."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    _patch_session_lock(monkeypatch, tmp_path)
    (tmp_path / "sda.SA.status.json").write_text("{broken")
    good = tmp_path / "sdb.SB.status.json"
    good.write_text(json.dumps({"state": "done"}))
    os.utime(tmp_path / "sda.SA.status.json", (9e9, 9e9))  # битый — «новее»

    assert _HELPER._read_surface_status("/dev/sda", "SA") is None
    rc, p = _capture_emit(_HELPER._cmd_surface_scan_status, _log())
    assert p["last_status"]["state"] == "done"


def test_scan_run_invalid_device_writes_no_status(tmp_path, monkeypatch):
    """Имя устройства недоверенное → статус-файл не создаётся вовсе."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_validate_device", lambda d: False)
    rc = _HELPER._cmd_surface_scan_run("/dev/nota", "S1", _log())
    assert rc == 2
    assert not list(tmp_path.glob("*.status.json"))


def test_scan_run_mount_guard_writes_status(tmp_path, monkeypatch):
    _scan_env(tmp_path, monkeypatch)
    monkeypatch.setattr(
        _HELPER, "_system_mount_block",
        lambda d: (True, [{"mountpoint": "/"}]))
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc == 2
    st = _read_status(tmp_path)
    assert st["state"] == "refused" and st["error"] == "system_mount_blocked"


def test_scan_run_serial_mismatch_writes_status(tmp_path, monkeypatch):
    _scan_env(tmp_path, monkeypatch, serial="OTHER")
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc == 2
    st = _read_status(tmp_path)
    assert st["state"] == "refused" and st["error"] == "serial_mismatch"


def test_scan_run_lock_failed_writes_status(tmp_path, monkeypatch):
    _scan_env(tmp_path, monkeypatch)

    def boom():
        raise OSError("recovery dir unavailable")

    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", boom)
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc == 1
    st = _read_status(tmp_path)
    assert st["state"] == "refused" and st["error"] == "lock_failed"


def test_scan_run_size_unknown_writes_fatal_status(tmp_path, monkeypatch):
    _scan_env(tmp_path, monkeypatch, sysfs={
        "queue/logical_block_size": 512, "size": 0})
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc != 0
    st = _read_status(tmp_path)
    assert st["state"] == "fatal" and st["error"] == "size_unknown"


def test_scan_run_io_error_writes_fatal_status(tmp_path, monkeypatch):
    _scan_env(tmp_path, monkeypatch)

    def crash(*a, **kw):
        raise OSError("disk gone")

    monkeypatch.setattr(_HELPER, "_surface_scan_loop", crash)
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc == 1
    st = _read_status(tmp_path)
    assert st["state"] == "fatal" and st["error"] == "io_error"


def test_scan_run_non_oserror_writes_fatal_status(tmp_path, monkeypatch):
    """Не-OSError (напр. ValueError из mmap) — тоже fatal status, не traceback."""
    _scan_env(tmp_path, monkeypatch)

    def crash(*a, **kw):
        raise ValueError("cannot mmap")

    monkeypatch.setattr(_HELPER, "_surface_scan_loop", crash)
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc == 1
    st = _read_status(tmp_path)
    assert st["state"] == "fatal"


def test_scan_run_writes_running_then_done(tmp_path, monkeypatch):
    _scan_env(tmp_path, monkeypatch)
    states = []
    orig = _HELPER._write_surface_status

    def rec(device, serial, **fields):
        states.append(fields.get("state"))
        return orig(device, serial, **fields)

    monkeypatch.setattr(_HELPER, "_write_surface_status", rec)
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert rc == 0
    assert states == ["running", "done"]
    st = _read_status(tmp_path)
    assert st["state"] == "done"


def test_scan_run_sigterm_writes_killed_status(tmp_path, monkeypatch):
    """SIGTERM (surface-scan-stop) — worker помечает попытку killed."""
    _scan_env(tmp_path, monkeypatch)

    def kill_self(*a, **kw):
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(_HELPER, "_surface_scan_loop", kill_self)
    with pytest.raises(SystemExit):
        _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    st = _read_status(tmp_path)
    assert st["state"] == "killed"


def test_debugfs_run_forces_c_locale():
    """Вывод debugfs (testb/icheck) парсится по английским строкам."""
    captured = {}

    def fake_run(argv, **kw):
        captured.update(kw)
        return MagicMock(returncode=0, stdout="Block 1 marked in use\n", stderr="")

    with patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        ok, out = _HELPER._debugfs_run("/dev/sda1", "testb 1")
    assert ok is True
    assert captured.get("env", {}).get("LC_ALL") == "C"


def test_scan_run_sigterm_during_prechecks_writes_killed(tmp_path, monkeypatch):
    """SIGTERM во время pre-checks (mount guard/smartctl) — тоже killed, не пусто."""
    _scan_env(tmp_path, monkeypatch)

    def kill_in_guard(d):
        os.kill(os.getpid(), signal.SIGTERM)
        return (True, "", [])

    monkeypatch.setattr(_HELPER, "_system_mount_block", kill_in_guard)
    with pytest.raises(SystemExit):
        _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    st = _read_status(tmp_path)
    assert st["state"] == "killed"


def test_device_busy_does_not_clobber_running_status(tmp_path, monkeypatch):
    """device_busy-отказ не перезаписывает живой running-статус этого диска."""
    import fcntl

    _scan_env(tmp_path, monkeypatch)
    _HELPER._write_surface_status("/dev/sda", "S1", state="running")

    lock_path = _HELPER._device_op_lock_path("/dev/sda")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = lock_path.open("w")
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        rc = _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        fd.close()
    assert rc != 0
    st = _read_status(tmp_path)
    assert st["state"] == "running"  # не refused


def test_stale_status_not_returned(tmp_path, monkeypatch):
    """Вчерашний refused не подаётся как актуальный; done — непротухаемый."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    _patch_session_lock(monkeypatch, tmp_path)
    old = tmp_path / "sda.S1.status.json"
    old.write_text(json.dumps(
        {"state": "refused", "error": "device_busy",
         "ts": time.time() - 86400}))
    assert _HELPER._read_surface_status("/dev/sda", "S1") is None
    rc, p = _capture_emit(
        _HELPER._cmd_surface_scan_status, _log(), "/dev/sda", "S1")
    assert "last_status" not in p

    old.write_text(json.dumps({"state": "done", "ts": time.time() - 86400}))
    assert _HELPER._read_surface_status("/dev/sda", "S1")["state"] == "done"


def test_running_status_ttl_and_pid(tmp_path, monkeypatch):
    """running жив пока свежий (<60с) или pid существует; старый с мёртвым pid — нет."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    f = tmp_path / "sda.S1.status.json"

    f.write_text(json.dumps(
        {"state": "running", "ts": time.time() - 3600, "pid": 2**22}))
    assert _HELPER._read_surface_status("/dev/sda", "S1") is None

    f.write_text(json.dumps(
        {"state": "running", "ts": time.time() - 3600, "pid": os.getpid()}))
    assert _HELPER._read_surface_status("/dev/sda", "S1")["state"] == "running"

    f.write_text(json.dumps(
        {"state": "running", "ts": time.time(), "pid": 2**22}))
    assert _HELPER._read_surface_status("/dev/sda", "S1")["state"] == "running"


def test_sigterm_after_done_keeps_done(tmp_path, monkeypatch):
    """SIGTERM между записью done и снятием обработчика не перетирает done→killed."""
    _scan_env(tmp_path, monkeypatch)
    orig = _HELPER._write_surface_status

    def rec(device, serial, **fields):
        orig(device, serial, **fields)
        if fields.get("state") == "done":
            os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(_HELPER, "_write_surface_status", rec)
    with pytest.raises(SystemExit):
        _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    st = _read_status(tmp_path)
    assert st["state"] == "done"


def test_scan_run_serial_whitespace_normalized(tmp_path, monkeypatch):
    """Serial ' S1 ' → имя файла и проверка используют 'S1'."""
    _scan_env(tmp_path, monkeypatch, serial="S1")
    rc = _HELPER._cmd_surface_scan_run("/dev/sda", " S1 ", _log())
    assert rc == 0
    st = _read_status(tmp_path, "sda.S1.status.json")
    assert st is not None and st["state"] == "done"


def test_ntfscluster_forces_c_locale(tmp_path, monkeypatch):
    """ntfscluster тоже под LC_ALL=C — вывод парсится по английским строкам."""
    captured = {}

    def fake_run(argv, **kw):
        captured.update(kw)
        return MagicMock(returncode=0, stdout="Inode 7 /$Boot\n", stderr="")

    monkeypatch.setattr(_HELPER, "_partition_fs_type", lambda p: "ntfs")
    monkeypatch.setattr(_HELPER, "_partition_start", lambda p: 2048)
    with patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert rc == 0
    assert captured.get("env", {}).get("LC_ALL") == "C"


def test_sigterm_with_old_done_writes_killed(tmp_path, monkeypatch):
    """done ПРОШЛОГО прогона (same device+serial) не защищает новую попытку:
    stop в pre-checks должен оставить killed, а не «завершено»."""
    _scan_env(tmp_path, monkeypatch)
    _HELPER._write_surface_status("/dev/sda", "S1", state="done")
    # состарим метку прошлого прогона
    f = tmp_path / "sda.S1.status.json"
    rec = json.loads(f.read_text())
    rec["ts"] = time.time() - 3600
    f.write_text(json.dumps(rec))

    def kill_in_guard(d):
        os.kill(os.getpid(), signal.SIGTERM)
        return (True, "", [])

    monkeypatch.setattr(_HELPER, "_system_mount_block", kill_in_guard)
    with pytest.raises(SystemExit):
        _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    st = _read_status(tmp_path)
    assert st["state"] == "killed"


def test_pid_alive_semantics():
    """PermissionError = процесс жив (чужой/root); ProcessLookupError = нет;
    pid<=0 и не-числа — не «живые»."""
    assert _HELPER._pid_alive(os.getpid()) is True
    assert _HELPER._pid_alive(1) is True        # init: PermissionError → жив
    assert _HELPER._pid_alive(2 ** 22) is False
    assert _HELPER._pid_alive(0) is False
    assert _HELPER._pid_alive(-1) is False
    assert _HELPER._pid_alive(None) is False


def test_status_file_mode_and_tmp_sweep(tmp_path, monkeypatch):
    """status-файл 0644 (GUI без root); sweep старых tmp — только при «running»."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    stale = tmp_path / "sda.S1.status.json.aaabbb.tmp"
    stale.write_text("{}")
    os.utime(stale, (time.time() - 120, time.time() - 120))
    fresh = tmp_path / "sda.S1.status.json.cccddd.tmp"
    fresh.write_text("{}")

    _HELPER._write_surface_status("/dev/sda", "S1", state="done")
    assert stale.exists()  # запись из обычных точек не подметает

    _HELPER._write_surface_status("/dev/sda", "S1", state="running")
    f = tmp_path / "sda.S1.status.json"
    assert (f.stat().st_mode & 0o777) == 0o644
    assert not stale.exists()
    assert fresh.exists()  # свежий tmp живого writer'а не трогаем


def test_status_write_survives_fchmod_failure(tmp_path, monkeypatch):
    """fchmod — best-effort: его отказ не должен терять запись статуса."""
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)

    def bad_fchmod(fd, mode):
        raise OSError("no fchmod")

    monkeypatch.setattr(_HELPER.os, "fchmod", bad_fchmod, raising=False)
    _HELPER._write_surface_status("/dev/sda", "S1", state="running")
    st = _read_status(tmp_path)
    assert st["state"] == "running"


def test_scan_run_restores_signal_handlers(tmp_path, monkeypatch):
    """Обработчики SIGTERM/SIGINT возвращаются после выхода worker'а."""
    _scan_env(tmp_path, monkeypatch)
    before_term = signal.getsignal(signal.SIGTERM)
    before_int = signal.getsignal(signal.SIGINT)

    def kill_self(*a, **kw):
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(_HELPER, "_surface_scan_loop", kill_self)
    with pytest.raises(SystemExit):
        _HELPER._cmd_surface_scan_run("/dev/sda", "S1", _log())
    assert signal.getsignal(signal.SIGTERM) == before_term
    assert signal.getsignal(signal.SIGINT) == before_int


# ---------------------------------------------------------------------------
# Лок сессии: clear только под _SURFACE_LOCK_FILE (гонка status/stop × start)
# ---------------------------------------------------------------------------

def _patch_session_lock(monkeypatch, tmp_path):
    """Перенаправить лок сессии в tmp_path — иначе _surface_lock_fd пытается
    открыть реальный /run/diskmanager и status/stop отвечают session_busy."""
    monkeypatch.setattr(_HELPER, "_ensure_recovery_dir", lambda: None)
    monkeypatch.setattr(
        _HELPER, "_SURFACE_LOCK_FILE", tmp_path / "surface.start.lock")


def _patch_stale_session(monkeypatch, tmp_path):
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    _patch_session_lock(monkeypatch, tmp_path)
    monkeypatch.setattr(_HELPER, "_read_surface_session",
                        lambda: {"pid": 4242, "file": str(tmp_path / "f")})
    monkeypatch.setattr(_HELPER, "_verify_surface_session", lambda s: False)
    monkeypatch.setattr(_HELPER, "_read_surface_status", lambda *a: None)
    monkeypatch.setattr(_HELPER, "_latest_surface_status", lambda: None)


def test_status_stale_session_cleared_under_lock(tmp_path, monkeypatch):
    """Обычный путь: лок захвачен → протухший дескриптор стирается."""
    _patch_stale_session(monkeypatch, tmp_path)
    cleared = []
    monkeypatch.setattr(_HELPER, "_clear_surface_session",
                        lambda: cleared.append(1))
    rc, p = _capture_emit(
        _HELPER._cmd_surface_scan_status, _log(), "/dev/sda", "S1")
    assert p["note"] == "stale_session"
    assert p["pid"] == 4242
    assert cleared


def test_status_reports_session_busy_without_lock(tmp_path, monkeypatch):
    """Лок занят start'ом → честное session_busy, а не ложный «не запущен»."""
    _patch_stale_session(monkeypatch, tmp_path)
    monkeypatch.setattr(_HELPER, "_surface_lock_fd", lambda: None)
    cleared = []
    monkeypatch.setattr(_HELPER, "_clear_surface_session",
                        lambda: cleared.append(1))
    rc, p = _capture_emit(
        _HELPER._cmd_surface_scan_status, _log(), "/dev/sda", "S1")
    assert p["error"] == "session_busy"
    assert "running" not in p
    assert not cleared


def test_stop_reports_session_busy_without_lock(tmp_path, monkeypatch):
    """stop тоже возвращает session_busy без лока."""
    _patch_stale_session(monkeypatch, tmp_path)
    monkeypatch.setattr(_HELPER, "_surface_lock_fd", lambda: None)
    cleared = []
    monkeypatch.setattr(_HELPER, "_clear_surface_session",
                        lambda: cleared.append(1))
    rc, p = _capture_emit(_HELPER._cmd_surface_scan_stop, _log())
    assert p["error"] == "session_busy"
    assert not cleared


def test_remap_rejects_non512_logical(tmp_path, monkeypatch):
    """4Kn: LBA скан-файла — в 512-байтовых единицах, а ATA-адрес hdparm —
    в логических секторах диска; конвертация не поддержана → отказ."""
    _remap_env(tmp_path, monkeypatch, lbas=(19,), ratio=1)
    monkeypatch.setattr(
        _HELPER, "_sysfs_int",
        lambda dev, rel, default: {
            "queue/logical_block_size": 4096,
            "queue/physical_block_size": 4096,
        }.get(rel, default))
    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log())
    assert rc == 2
    assert payload["error"] == "unsupported_logical_size"


def test_remap_aborts_when_device_repointed(tmp_path, monkeypatch):
    """Подмена /dev/sdX на другое устройство mid-run: O_EXCL-fd пинит
    оригинал — st_rdev расходятся → запись отклоняется с device_changed."""
    _remap_env(tmp_path, monkeypatch, lbas=(19,), ratio=1)
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: False)
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return MagicMock(returncode=1, stdout="", stderr="i/o error")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log()
        )

    assert rc == 0
    assert not [c for c in calls if "--write-sector" in c]
    assert any(r.get("stage") == "device_changed" for r in payload["results"])
    assert payload["aborted"] is True


def test_remap_rechecks_serial_after_excl_open(tmp_path, monkeypatch):
    """Подмена между S/N-проверкой и эксклюзивным open: серийник
    перепроверяется после захвата fd — несовпадение отклоняет запись."""
    _remap_env(tmp_path, monkeypatch, lbas=(19,), ratio=1)
    serials = iter(["SN1", "OTHER"])
    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(_HELPER, "_device_identity",
                      side_effect=lambda d: next(serials)), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, False, _log()
        )

    assert rc == 2 and payload["error"] == "serial_mismatch"
    assert not [c for c in calls if "--write-sector" in c]


def test_remap_uses_pinned_fd_for_hdparm(tmp_path, monkeypatch):
    """hdparm вызывается на /proc/self/fd/N открытого O_EXCL дескриптора —
    подмена /dev/sdX между pre_write и open самого hdparm исключена."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    (tmp_path / "sdb.SN1.ndjson").write_text(
        '{"kind": "sector", "lba": 19, "error": "x"}\n')
    monkeypatch.setattr(
        _HELPER, "_sysfs_int",
        lambda dev, rel, default: 512)
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    fake_dev = tmp_path / "fake-dev"
    fake_dev.write_bytes(b"\x00" * 8192)
    held = {}
    real_open = os.open

    def fake_excl(d):
        held["fd"] = real_open(str(fake_dev), os.O_RDWR)
        return held["fd"]

    monkeypatch.setattr(_HELPER, "_open_device_excl", fake_excl)
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)

    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        return MagicMock(returncode=0, stdout="data", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, True, _log())

    assert rc == 0
    fd_arg = f"/proc/self/fd/{held['fd']}"
    assert calls, "hdparm не вызывался"
    for argv, kw in calls:
        assert argv[-1] == fd_arg
        assert kw["pass_fds"] == (held["fd"],)


def test_remap_refuses_write_on_read_timeout(tmp_path, monkeypatch):
    """Таймаут чтения != битый сектор: запись нулей ЗАПРЕЩЕНА —
    временный сбой канала не должен затирать ещё читаемые данные."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    (tmp_path / "sdb.SN1.ndjson").write_text(
        '{"kind": "sector", "lba": 19, "error": "x"}\n')
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda dev, rel, default: 512)
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    fake_dev = tmp_path / "fake-dev"
    fake_dev.write_bytes(b"\x00" * 8192)
    monkeypatch.setattr(
        _HELPER, "_open_device_excl",
        lambda d: os.open(str(fake_dev), os.O_RDWR))
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)

    writes = []

    def fake_run(argv, **kw):
        if "--write-sector" in argv:
            writes.append(argv)
        if "--read-sector" in argv:
            raise _HELPER.subprocess.TimeoutExpired(cmd=argv, timeout=30)
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, True, _log())

    assert writes == [], "запись при неопределённом чтении — недопустима"
    assert payload["results"][0]["stage"] == "read_inconclusive"


def test_remap_proceeds_on_media_error(tmp_path, monkeypatch):
    """Контроль: подтверждённая ошибка носителя (rc!=0) по-прежнему
    ведёт к записи и ремапу."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    (tmp_path / "sdb.SN1.ndjson").write_text(
        '{"kind": "sector", "lba": 19, "error": "x"}\n')
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda dev, rel, default: 512)
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    fake_dev = tmp_path / "fake-dev"
    fake_dev.write_bytes(b"\x00" * 8192)
    monkeypatch.setattr(
        _HELPER, "_open_device_excl",
        lambda d: os.open(str(fake_dev), os.O_RDWR))
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)
    # pread-подтверждение media-ошибки на regular-файле недоступно
    # (BLKSSZGET → ENOTTY): в тестах ошибка носителя считается
    # подтверждённой, как и до введения второго канала проверки.
    monkeypatch.setattr(
        _HELPER, "_pread_probe_sector", lambda fd, lba: "eio")

    calls = []

    def fake_run(argv, **kw):
        calls.append(argv)
        if "--read-sector" in argv:
            # первое чтение — media error; верификация — читаемо
            n = len([c for c in calls if "--read-sector" in c])
            if n == 1:
                return MagicMock(returncode=1, stdout="", stderr="i/o error")
            return MagicMock(returncode=0, stdout="data", stderr="")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, True, _log())

    assert rc == 0
    assert payload["results"][0]["action"] == "remapped"


@pytest.mark.parametrize("stderr,rc", [
    ("Invalid argument", 22),          # команда не поддержана
    ("aborted command", 1),            # ABRT — не доказательство битости
    ("transport endpoint error", 1),   # транспортный сбой
])
def test_remap_refuses_write_on_non_media_failures(
        tmp_path, monkeypatch, stderr, rc):
    """Не-медийные ошибки чтения → unknown → запись запрещена."""
    monkeypatch.setattr(_HELPER, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(_HELPER, "_SURFACE_DIR", tmp_path)
    (tmp_path / "sdb.SN1.ndjson").write_text(
        '{"kind": "sector", "lba": 19, "error": "x"}\n')
    monkeypatch.setattr(_HELPER, "_sysfs_int",
                        lambda dev, rel, default: 512)
    monkeypatch.setattr(_HELPER, "_device_via_usb", lambda d: False)
    fake_dev = tmp_path / "fake-dev"
    fake_dev.write_bytes(b"\x00" * 8192)
    monkeypatch.setattr(
        _HELPER, "_open_device_excl",
        lambda d: os.open(str(fake_dev), os.O_RDWR))
    monkeypatch.setattr(_HELPER, "_device_path_same", lambda fd, d: True)
    # pread-подтверждение media-ошибки на regular-файле недоступно
    # (BLKSSZGET → ENOTTY): в тестах ошибка носителя считается
    # подтверждённой, как и до введения второго канала проверки.
    monkeypatch.setattr(
        _HELPER, "_pread_probe_sector", lambda fd, lba: "eio")

    writes = []

    def fake_run(argv, **kw):
        if "--write-sector" in argv:
            writes.append(argv)
            return MagicMock(returncode=0, stdout="", stderr="")
        if "--read-sector" in argv:
            return MagicMock(returncode=rc, stdout="", stderr=stderr)
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(_HELPER, "_device_identity", return_value="SN1"), \
         patch.object(_HELPER, "_get_mounts_for_device", return_value=[]), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        _capture_emit(
            _HELPER._cmd_sector_remap, "/dev/sdb", "SN1", 19, True, _log())

    assert writes == []


class TestHdparmReadSectorClassification:
    """_hdparm_read_sector: «FAILED» само по себе не media_error —
    требуется errno-маркер + независимое EIO из pread по dev_fd."""

    def _run(self, monkeypatch, rc=1, stdout="", stderr="", probe="eio"):
        monkeypatch.setattr(
            _HELPER.subprocess, "run",
            lambda *a, **kw: MagicMock(
                returncode=rc, stdout=stdout, stderr=stderr))
        monkeypatch.setattr(
            _HELPER, "_pread_probe_sector", lambda fd, lba: probe)
        return _HELPER._hdparm_read_sector("/dev/sda", 100, dev_fd=11)

    def test_failed_invalid_argument_is_unknown(self, monkeypatch):
        assert self._run(
            monkeypatch, rc=1,
            stderr="reading sector 100: FAILED: Invalid argument") == "unknown"

    def test_failed_eio_with_eio_pread_is_media(self, monkeypatch):
        assert self._run(
            monkeypatch, rc=1,
            stderr="reading sector 100: FAILED: Input/output error",
            probe="eio") == "media_error"

    def test_failed_eio_but_pread_ok_is_readable(self, monkeypatch):
        assert self._run(
            monkeypatch, rc=1,
            stderr="reading sector 100: FAILED: Input/output error",
            probe="ok") == "readable"

    def test_failed_eio_no_dev_fd_is_unknown(self, monkeypatch):
        monkeypatch.setattr(
            _HELPER.subprocess, "run",
            lambda *a, **kw: MagicMock(
                returncode=1, stdout="",
                stderr="reading sector 100: FAILED: Input/output error"))
        # dev_fd=None → pread-подтверждения нет → unknown, а не media.
        assert _HELPER._hdparm_read_sector("/dev/sda", 100) == "unknown"

    def test_success_is_readable(self, monkeypatch):
        assert self._run(
            monkeypatch, rc=0, stdout="succeeded\n00 11 22") == "readable"

    def test_timeout_is_unknown(self, monkeypatch):
        def boom(*a, **kw):
            raise _HELPER.subprocess.TimeoutExpired("hdparm", 30)
        monkeypatch.setattr(_HELPER.subprocess, "run", boom)
        assert _HELPER._hdparm_read_sector("/dev/sda", 100, dev_fd=11) == "unknown"


class TestFsUuidIoctl:
    """FS_IOC_GETFSUUID на реальной ФС — номер ioctl и разбор буфера
    проверяются без моков (моки пропустили бы неверную константу)."""

    def test_fs_uuid_of_fd_real_fs(self, tmp_path):
        target = tmp_path / "img.bin"
        target.write_bytes(b"x")
        fd = os.open(str(target), os.O_RDONLY)
        try:
            fsid = _HELPER._fs_uuid_of_fd(fd)
        finally:
            os.close(fd)
        if fsid is None:
            pytest.skip("FS без uuid или ioctl не поддержан (tmpfs/overlay)")
        assert len(fsid) == 32 and all(
            c in "0123456789abcdef" for c in fsid)

    def test_fs_uuid_of_file_real_fs(self, tmp_path):
        from core.recovery_manager import fs_uuid_of_file
        target = tmp_path / "img.bin"
        target.write_bytes(b"x")
        fsid = fs_uuid_of_file(str(target))
        if fsid is None:
            pytest.skip("FS без uuid или ioctl не поддержан")
        assert len(fsid) == 32
