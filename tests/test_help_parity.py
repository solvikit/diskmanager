"""tests/test_help_parity.py — helper и core дают одинаковую идентичность.

Одна и та же карта должна давать один и тот же номер/состояние/метку
на стороне UI (core.media_identity — udev) и на стороне помощника
(blkid -p, root). Иначе защита от подмены карты будет отказывать без
причины — или пропускать подмену.
"""
from __future__ import annotations

import importlib.util
import os
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent

from core.media_identity import media_identity, media_mark, media_state  # noqa: E402

_HELP_PATH = ROOT / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_loader(
    "diskmanager_helper_parity",
    SourceFileLoader("diskmanager_helper_parity", str(_HELP_PATH)),
)
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)


def _sysfs_node(base: Path, name: str, *, removable: str = "1",
                diskseq: str = "12", size: str = "15728640",
                parts: tuple = ()) -> Path:
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "removable").write_text(removable)
    (d / "diskseq").write_text(diskseq)
    (d / "size").write_text(size)
    for part in parts:
        pd = d / part
        pd.mkdir(exist_ok=True)
        (pd / "partition").write_text(part[len(name):])
    return d


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "_SYSFS_BLOCK_DIR", tmp_path)
    return tmp_path


@pytest.mark.parametrize("kw,expected", [
    (dict(removable="1", diskseq="12", size="15728640"),
     "media-12-15728640-B0"),
    (dict(removable="0", diskseq="12", size="15728640"), ""),
    (dict(removable="1", diskseq="12", size="0"), ""),
    (dict(removable="1", diskseq="9", size="10"), "media-9-10-B0"),
])
def test_media_identity_parity(sysfs, kw, expected):
    _sysfs_node(sysfs, "sdz", **kw)
    assert media_identity("/dev/sdz", sysfs, boot_id="B0") == expected
    assert (H._media_identity("/dev/sdz", boot_id="B0") or "") == expected


def test_media_identity_parity_real_boot(sysfs):
    """Без подмены boot_id обе стороны читают один /proc → один номер."""
    _sysfs_node(sysfs, "sdz", removable="1", diskseq="12", size="100")
    assert media_identity("/dev/sdz", sysfs) \
        == (H._media_identity("/dev/sdz") or "") != ""


def test_media_state_parity(sysfs):
    _sysfs_node(sysfs, "sdz", removable="0", diskseq="42", size="976773168")
    assert media_state("/dev/sdz", sysfs) == "42-976773168"
    assert H._media_state("/dev/sdz") == "42-976773168"


def test_media_state_missing_diskseq(sysfs):
    d = _sysfs_node(sysfs, "sdz")
    (d / "diskseq").unlink()
    assert media_state("/dev/sdz", sysfs) == ""
    assert H._media_state("/dev/sdz") is None


def test_media_mark_parity(sysfs, monkeypatch):
    """Одни и те же udev-ключи → одинаковая метка у core и helper."""
    _sysfs_node(sysfs, "sdz", parts=("sdz1", "sdz2"))
    props = {
        "/dev/sdz": {"ID_PART_TABLE_UUID": "PT1"},
        "/dev/sdz1": {"ID_PART_TABLE_UUID": "PT1", "ID_FS_UUID": "FS1"},
        "/dev/sdz2": {"ID_FS_UUID": "FS2"},
    }
    core_mark = media_mark("/dev/sdz", sysfs, props_reader=props.get)
    monkeypatch.setattr(H, "_blkid_props", lambda n: props.get(n, {}))
    helper_mark = H._media_mark("/dev/sdz")
    assert helper_mark == core_mark == "PT1,FS1,FS2"


def test_media_mark_parity_different_sources(sysfs, monkeypatch):
    """udev наследует ID_PART_TABLE_UUID диска в разделы, blkid -p — нет;
    метка всё равно обязана совпасть (разделы дают только ID_FS_UUID)."""
    _sysfs_node(sysfs, "sdz", parts=("sdz1", "sdz2"))
    udev = {
        "/dev/sdz": {"ID_PART_TABLE_UUID": "PT1"},
        "/dev/sdz1": {"ID_PART_TABLE_UUID": "PT1", "ID_FS_UUID": "FS1"},
        "/dev/sdz2": {"ID_PART_TABLE_UUID": "PT1", "ID_FS_UUID": "FS2"},
    }
    blkid = {
        "/dev/sdz": {"ID_PART_TABLE_UUID": "PT1"},
        "/dev/sdz1": {"ID_FS_UUID": "FS1"},
        "/dev/sdz2": {"ID_FS_UUID": "FS2"},
    }
    core_mark = media_mark("/dev/sdz", sysfs, props_reader=udev.get)
    monkeypatch.setattr(H, "_blkid_props", lambda n: blkid.get(n, {}))
    helper_mark = H._media_mark("/dev/sdz")
    assert helper_mark == core_mark == "PT1,FS1,FS2"


def test_media_mark_empty_when_no_ids(sysfs, monkeypatch):
    _sysfs_node(sysfs, "sdz", parts=("sdz1",))
    monkeypatch.setattr(H, "_blkid_props", lambda n: {})
    assert media_mark("/dev/sdz", sysfs, props_reader=lambda n: {}) == ""
    assert H._media_mark("/dev/sdz") == ""


def test_device_identity_rules(sysfs, monkeypatch):
    """Съёмный — только media identity; несъёмный — smartctl."""
    _sysfs_node(sysfs, "sdz", removable="1", diskseq="12", size="100")
    monkeypatch.setattr(H, "_boot_tag", lambda: "B0")
    monkeypatch.setattr(
        H, "_device_serial_smartctl", lambda d: "READER-SERIAL")
    assert H._device_identity("/dev/sdz") == "media-12-100-B0"

    _sysfs_node(sysfs, "sdy", removable="0", diskseq="7", size="200")
    assert H._device_identity("/dev/sdy") == "READER-SERIAL"

    monkeypatch.setattr(H, "_device_serial_smartctl", lambda d: None)
    assert H._device_identity("/dev/sdy") is None
    # пустое гнездо картридера — тоже None
    _sysfs_node(sysfs, "sdx", removable="1", diskseq="5", size="0")
    assert H._device_identity("/dev/sdx") is None
