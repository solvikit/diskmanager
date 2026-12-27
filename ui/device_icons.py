"""ui/device_icons.py — bundled device-type icons.

Selection of a deterministic bundled QIcon by device type/transport/health
is shared between the disk list in the sidebar and the summary cards.
Bundled project SVGs are used deliberately: each disk type has a distinct,
visible icon regardless of the desktop icon theme.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtGui import QIcon

from core.device_state_store import DeviceSnapshot

_RESOURCES = Path(__file__).resolve().parent.parent / "resources"


def device_icon(snap: DeviceSnapshot) -> QIcon:
    """Return a deterministic QIcon based on device type/transport/status."""
    device_type = (snap.device_type or "").strip().lower()
    transport = (snap.transport or "").strip().lower()
    health = (snap.health_status or "").strip()

    if health == "ControllerFault":
        bundled_name = "repair-menu.svg"
    elif device_type == "nvme":
        bundled_name = "nvme-icon.svg"
    elif device_type == "optical":
        bundled_name = "optical-icon.svg"
    elif "usb" in transport:
        # External/USB devices should remain visually distinct.
        bundled_name = "usb-icon.svg"
    elif device_type == "ssd":
        bundled_name = "ssd-icon.svg"
    elif device_type == "hdd":
        bundled_name = "hdd-icon.svg"
    else:
        bundled_name = "disk-icon.svg"

    icon = QIcon(str(_RESOURCES / bundled_name))
    if not icon.isNull():
        return icon
    return QIcon(str(_RESOURCES / "disk-icon.svg"))
