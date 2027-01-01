"""reader_info: сведения о картридере — имя, vid:pid, гнёзда и карты."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from core.reader_info import reader_info, usb_port_of


def _mk_reader(root: Path, port: str = "1-2", slots=("sdb", "sdc")) -> Path:
    """USB-ридер на порту `port` с гнёздами-блочными устройствами."""
    usb = root / "devices" / "pci0" / "usb1" / port
    (usb).mkdir(parents=True)
    (usb / "idVendor").write_text("058f")
    (usb / "idProduct").write_text("6366")
    (usb / "manufacturer").write_text("Generic")
    (usb / "product").write_text("Mass Storage Device")
    for i, name in enumerate(slots):
        blk = (usb / f"{port}:1.0" / f"host{i}" / f"target{i}:0:0" /
               f"{i}:0:0:0" / "block" / name)
        blk.mkdir(parents=True)
        (blk / "removable").write_text("1")
        (blk / "size").write_text("62333824" if name == "sdb" else "0")
        (root / "block" / name).mkdir(parents=True, exist_ok=True)
        target = (usb / f"{port}:1.0" / f"host{i}" / f"target{i}:0:0" /
                  f"{i}:0:0:0" / "block" / name)
        link = root / "block" / name
        if link.exists() or link.is_symlink():
            link.unlink() if link.is_symlink() else os.rmdir(link)
        os.symlink(target, link)
    return usb


def _mk_hdd(root: Path, name: str = "sda") -> None:
    blk = (root / "devices" / "pci0" / "ata1" / "host0" / "target0:0:0" /
           "0:0:0:0" / "block" / name)
    blk.mkdir(parents=True)
    (blk / "removable").write_text("0")
    (blk / "size").write_text("976773168")
    os.symlink(blk, root / "block" / name)


def test_reader_info_two_slots(tmp_path):
    (tmp_path / "block").mkdir()
    _mk_reader(tmp_path)
    info = reader_info("/dev/sdb", sysfs=tmp_path / "block")
    assert info["vid_pid"] == "058f:6366"
    assert "Mass Storage Device" in info["name"]
    slots = {s["device"]: s["has_card"] for s in info["slots"]}
    assert slots == {"sdb": True, "sdc": False}


def test_reader_info_non_removable_empty(tmp_path):
    (tmp_path / "block").mkdir()
    _mk_hdd(tmp_path)
    assert reader_info("/dev/sda", sysfs=tmp_path / "block") == {}


def test_usb_port_of(tmp_path):
    (tmp_path / "block").mkdir()
    _mk_reader(tmp_path, port="6-1")
    _mk_hdd(tmp_path)
    assert usb_port_of("/dev/sdb", sysfs=tmp_path / "block") == "6-1"
    assert usb_port_of("/dev/sda", sysfs=tmp_path / "block") == ""


def test_reader_info_vid_pid_without_name(tmp_path):
    """Нет manufacturer/product — имя пустое, vid:pid и гнёзда остаются."""
    (tmp_path / "block").mkdir()
    usb = _mk_reader(tmp_path)
    (usb / "manufacturer").write_text("")
    (usb / "product").write_text("")
    info = reader_info("/dev/sdb", sysfs=tmp_path / "block")
    assert info["vid_pid"] == "058f:6366"
    assert info["name"] == ""
    assert [s["device"] for s in info["slots"]] == ["sdb", "sdc"]


def test_reader_info_no_usb_parent_empty(tmp_path):
    """Съёмное устройство не на USB (mmc-ридер) — пустой результат."""
    blk = (tmp_path / "devices" / "mmc0" / "block" / "mmcblk0")
    blk.mkdir(parents=True)
    (blk / "removable").write_text("1")
    (blk / "size").write_text("62333824")
    (tmp_path / "block").mkdir()
    os.symlink(blk, tmp_path / "block" / "mmcblk0")
    info = reader_info("/dev/mmcblk0", sysfs=tmp_path / "block")
    assert info == {}


def test_reader_info_maker_from_udev(tmp_path):
    """Производитель — из справочника кодов USB; нет записи — пусто."""
    (tmp_path / "block").mkdir()
    usb = _mk_reader(tmp_path)
    (usb / "dev").write_text("189:130\n")
    data = tmp_path / "udev"
    data.mkdir()
    (data / "c189:130").write_text(
        "I:1\nE:ID_VENDOR_FROM_DATABASE=Genesys Logic, Inc.\n"
        "E:ID_MODEL_FROM_DATABASE=All-in-One Cardreader\nG:seat\n")
    args = {"sysfs": tmp_path / "block", "udev_data": data}
    assert (reader_info("/dev/sdb", **args)["maker"]
            == "Genesys Logic, Inc. — All-in-One Cardreader")
    (data / "c189:130").unlink()
    assert reader_info("/dev/sdb", **args)["maker"] == ""


def test_connected_readers_includes_empty_reader_once(tmp_path):
    """Ридер без карт виден одной записью; флешка и жёсткий диск — нет."""
    from core.reader_info import connected_readers
    (tmp_path / "block").mkdir()
    _mk_hdd(tmp_path)
    _mk_reader(tmp_path, port="1-2", slots=("sdc", "sdd"))      # пустой ридер
    _mk_reader(tmp_path, port="1-3", slots=("sdb",))            # флешка
    readers = connected_readers(tmp_path / "block", tmp_path / "udev")
    assert [[s["device"] for s in r["slots"]] for r in readers] == [["sdc", "sdd"]]
    assert not any(s["has_card"] for s in readers[0]["slots"])
