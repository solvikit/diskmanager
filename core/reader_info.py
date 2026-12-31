"""Сведения о картридере: имя, vid:pid и гнёзда (итерация 2а).

Только чтение sysfs — без подпроцессов, можно звать из UI.
``usb_port_of`` живёт в ``core.media_identity`` (нужен и слежению за
журналом, и будущей кнопке «Оживить ридер») — отсюда реэкспорт.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

from core.media_identity import usb_port_of  # noqa: F401  (реэкспорт)

_SYS_BLOCK = Path("/sys/block")


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _usb_device_dir(base: Path) -> Path | None:
    """Каталог USB-устройства — предок блочного устройства с idVendor."""
    try:
        dev_dir = (base / "device").resolve()
    except OSError:
        return None
    for parent in (dev_dir, *dev_dir.parents):
        if (parent / "idVendor").exists():
            return parent
    return None


def reader_info(device: str, sysfs: Path = _SYS_BLOCK) -> Dict[str, Any]:
    """Модель ридера и его гнёзда.

    ``{"vid_pid": "058f:6366", "name": "Generic Mass Storage Device",
       "slots": [{"device": "sdb", "has_card": True}, ...]}``
    Несъёмное или не-USB устройство — ``{}`` (показывать нечего).
    """
    base = sysfs / Path(device).name
    try:
        if _read(base / "removable") != "1":
            return {}
    except OSError:
        return {}
    usb = _usb_device_dir(base)
    if usb is None:
        return {}
    vid, pid = _read(usb / "idVendor"), _read(usb / "idProduct")
    name = " ".join(
        p for p in (_read(usb / "manufacturer"), _read(usb / "product"))
        if p)
    # Гнёзда — все блочные устройства того же USB-устройства; карта в
    # гнезде — у блок-устройства размер > 0, пустое гнездо — 0.
    slots = []
    for blk in sorted(usb.glob("*:*/host*/target*/*/block/*"),
                      key=lambda p: p.name):
        size = _read(blk / "size")
        slots.append({"device": blk.name,
                      "has_card": size.isdigit() and int(size) > 0})
    return {"vid_pid": f"{vid}:{pid}" if vid and pid else "",
            "name": name,
            "port": usb_port_of(device, sysfs=sysfs),
            "slots": slots}
