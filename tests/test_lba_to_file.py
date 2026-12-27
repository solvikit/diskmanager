"""Unit tests for core/lba_to_file.py parsers and helper lba-to-file (W3.1)."""

from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.lba_to_file import (
    fs_block_for_lba,
    parse_debugfs_icheck,
    parse_debugfs_ncheck,
    parse_ntfscluster,
)


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_lba", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)

_SAMPLE = Path(__file__).resolve().parent / "data" / "ntfscluster_sample.txt"


def _log() -> logging.Logger:
    return logging.getLogger("test_lba_to_file")


def _capture_emit(func, *args, **kwargs):
    out = []
    with patch("sys.stdout") as mock_stdout:
        mock_stdout.write = lambda s: out.append(s)
        rc = func(*args, **kwargs)
    payload = json.loads("".join(out))
    return rc, payload


def test_fs_block_for_lba():
    # 4KiB FS blocks, partition starts at LBA 2048
    assert fs_block_for_lba(2048, 2048, 4096) == 0
    assert fs_block_for_lba(2048 + 8, 2048, 4096) == 1
    assert fs_block_for_lba(2048 + 4095 * 8, 2048, 4096) == 4095
    # 1KiB blocks
    assert fs_block_for_lba(2048 + 2, 2048, 1024) == 1
    # LBA before partition start -> None
    assert fs_block_for_lba(100, 2048, 4096) is None


def test_parse_debugfs_icheck():
    text = "Block\tInode number\n123\t45\n124\t<block not found>\n"
    assert parse_debugfs_icheck(text) == {123: 45}
    assert parse_debugfs_icheck("") == {}
    assert parse_debugfs_icheck("debugfs 1.47.0\nBlock\tInode number\n") == {}


def test_parse_debugfs_ncheck():
    text = "Inode\tPathname\n45\t/Архив/IMG.jpg\n46\t//double//slash//ok\n"
    assert parse_debugfs_ncheck(text) == {45: "/Архив/IMG.jpg", 46: "//double//slash//ok"}
    assert parse_debugfs_ncheck("") == {}


def test_parse_ntfscluster_real_sample():
    """Real output captured from ntfscluster 2022.x on a fresh mkntfs image."""
    text = _SAMPLE.read_text(encoding="utf-8")
    found = parse_ntfscluster(text)
    assert found == {0: "/$MFT", 7: "/$Boot"}


def test_parse_ntfscluster_variants():
    single = "Searching for sector 100\n* no inode found\n"
    assert parse_ntfscluster(single) == {}
    multi = "Searching for sector range 0-64\nInode 0 /$MFT/$DATA\n* 1 inodes found\n"
    assert parse_ntfscluster(multi) == {0: "/$MFT"}
    named = "Searching for sector 777\nInode 40 /Архив/IMG_2231.jpg/$DATA\n* one inode found\n"
    assert parse_ntfscluster(named) == {40: "/Архив/IMG_2231.jpg"}


def test_lba_to_file_cmd_ext4(tmp_path, monkeypatch):
    """lba-to-file: sysfs start + tune2fs block size + debugfs icheck/ncheck."""
    sysfs = {"/sys/block/sdb/sdb1/start": "2048"}

    def fake_sysfs_read(self, *a, **kw):
        return sysfs[str(self)]

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="ext4\n", stderr="")
        if argv[:1] == ["tune2fs"]:
            return MagicMock(returncode=0, stdout="Block size: 4096\n", stderr="")
        if argv[:1] == ["debugfs"] and "icheck" in argv[2]:
            return MagicMock(returncode=0, stdout="Block\tInode number\n12\t45\n", stderr="")
        if argv[:1] == ["debugfs"] and "ncheck" in argv[2]:
            return MagicMock(returncode=0, stdout="Inode\tPathname\n45\t/Архив/IMG.jpg\n", stderr="")
        return MagicMock(returncode=1, stdout="", stderr="unexpected")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(
            _HELPER._cmd_lba_to_file, "/dev/sdb1", 2048 + 12 * 8, _log()
        )
    assert rc == 0 and payload["ok"] is True
    assert payload["files"] == [{"lba": 2048 + 12 * 8, "path": "/Архив/IMG.jpg"}]


def test_lba_to_file_cmd_unsupported_fs(tmp_path, monkeypatch):
    """xfs/btrfs -> ok but files=None (UI: 'не удалось определить')."""
    def fake_sysfs_read(self, *a, **kw):
        return "2048"

    def fake_run(argv, **kw):
        if argv[:1] == ["blkid"]:
            return MagicMock(returncode=0, stdout="xfs\n", stderr="")
        return MagicMock(returncode=1, stdout="", stderr="")

    with patch.object(Path, "read_text", fake_sysfs_read), \
         patch.object(_HELPER.subprocess, "run", side_effect=fake_run):
        rc, payload = _capture_emit(_HELPER._cmd_lba_to_file, "/dev/sdb1", 5000, _log())
    assert rc == 0 and payload["ok"] is True
    assert payload["files"] is None
    assert payload["fs"] == "xfs"
