"""Что можно делать с диском: по типу и способу подключения.

Источник — sysfs (/sys/block/<dev>), без root. Коды причин переводятся в UI.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional

SYSFS = Path("/sys")


@dataclass(frozen=True)
class Capability:
    available: bool
    reason: str = ""  # код причины, если недоступно: usb_bridge, no_discard, not_hdd, ...


@dataclass(frozen=True)
class DeviceCapabilities:
    kind: str  # hdd | ssd | nvme | usb_flash | unknown
    via_usb: bool
    trim: Capability
    power_management: Capability
    surface_scan: Capability
    remap: Capability
    controller_reset: Capability


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def _via_usb(name: str, sysfs: Path) -> Optional[bool]:
    """True — точно через USB, False — точно не USB, None — определить не удалось.

    Консервативно: если sysfs-записи нет (hot-unplug, sysfs недоступен),
    транспорт неизвестен, а не «не USB».
    """
    base = sysfs / "block" / name
    if not base.exists():
        return None
    try:
        return "/usb" in str(base.resolve())
    except OSError:
        return None


def _kind(dtype: str, rotational: bool, removable: bool, via_usb: bool) -> str:
    if dtype == "nvme":
        return "nvme"
    if dtype == "flash":
        return "usb_flash"
    if dtype == "hdd" or (dtype in ("", "unknown") and rotational):
        return "hdd"
    if dtype == "ssd" and not (via_usb and removable):
        return "ssd"
    if via_usb and removable and not rotational:
        return "usb_flash"
    return "unknown"


def detect(device: str, device_type: str, *, sysfs: Path = SYSFS) -> DeviceCapabilities:
    name = Path(device).name
    base = sysfs / "block" / name
    rotational = _read(base / "queue" / "rotational") == "1"
    removable = _read(base / "removable") == "1"
    usb = _via_usb(name, sysfs)
    via_usb = usb is True
    kind = _kind((device_type or "").strip().lower(), rotational, removable, via_usb)
    discard = _read(base / "queue" / "discard_max_bytes") not in ("", "0")

    def cap(ok: bool, reason: str) -> Capability:
        return Capability(True) if ok else Capability(False, reason)

    flash = kind in ("ssd", "nvme", "usb_flash")
    return DeviceCapabilities(
        kind=kind,
        via_usb=via_usb,
        trim=cap(flash and discard, "no_discard" if flash else "not_flash"),
        # shortcut: через USB-адаптер APM считаем недоступным без проверки; пробовать hdparm -B через SAT — после W5
        power_management=cap(kind == "hdd" and usb is False,
                             "usb_bridge" if usb is True else "unknown_transport" if usb is None
                             else "not_hdd"),
        surface_scan=cap(kind == "hdd",
                         "not_needed_ssd" if kind in ("ssd", "nvme") else "use_f3" if kind == "usb_flash"
                         else "unknown_type"),
        remap=cap(kind == "hdd" and usb is False,
                  "usb_bridge" if usb is True else "unknown_transport" if usb is None else "not_hdd"),
        controller_reset=cap(kind in ("hdd", "ssd", "nvme") and usb is False,
                             "usb_bridge" if usb is True else "unknown_transport" if usb is None
                             else "unknown_type"),
    )
