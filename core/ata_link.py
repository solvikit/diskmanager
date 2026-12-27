"""core/ata_link.py — информация о SATA-линке и очереди команд из sysfs.

Только чтение — root не нужен. Записи (снижение скорости линка, глубина
очереди) выполняет привилегированный helper.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Optional

_ATA_RE = re.compile(r"/ata(\d+)/")
_SYS_ATA_LINK = Path("/sys/class/ata_link")


def ata_index(device: str) -> Optional[str]:
    """ataN-индекс порта для /dev-устройства (None для nvme/usb-bridged)."""
    try:
        real = os.path.realpath(Path("/sys/block") / Path(device).name)
    except OSError:
        return None
    m = _ATA_RE.search(real + "/")
    return m.group(1) if m else None


def link_path(device: str) -> Optional[Path]:
    """Путь /sys/class/ata_link/linkN для порта устройства."""
    idx = ata_index(device)
    if idx is None:
        return None
    cand = _SYS_ATA_LINK / f"link{idx}"
    if cand.exists():
        return cand
    # Фолбэк: линк не обязан нумероваться как порт (PMP и т.п.) — ищем
    # линк, чей resolved-путь ссылается на тот же ataN.
    try:
        links = sorted(_SYS_ATA_LINK.glob("link*"))
    except OSError:
        return None
    for link in links:
        try:
            dev_real = os.path.realpath(link / "device")
        except OSError:
            continue
        if f"/ata{idx}/" in dev_real + "/":
            return link
    return None


def _read_text(path: Path) -> Optional[str]:
    try:
        text = path.read_text(encoding="ascii").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return text or None


def link_info(device: str) -> dict:
    """Текущее состояние канала для /dev-устройства.

    Возвращает dict: ata, link, speed, speed_limit, hw_speed_limit,
    queue_depth — None для отсутствующих полей.
    """
    info: dict = {
        "device": device, "ata": None, "link": None,
        "speed": None, "speed_limit": None, "hw_speed_limit": None,
        "queue_depth": None,
    }
    idx = ata_index(device)
    info["ata"] = idx
    qd = Path("/sys/block") / Path(device).name / "device" / "queue_depth"
    raw_qd = _read_text(qd)
    if raw_qd is not None:
        try:
            info["queue_depth"] = int(raw_qd)
        except ValueError:
            pass
    lp = link_path(device) if idx is not None else None
    if lp is not None:
        info["link"] = lp.name
        info["speed"] = _read_text(lp / "sata_spd")
        info["speed_limit"] = _read_text(lp / "sata_spd_limit")
        info["hw_speed_limit"] = _read_text(lp / "hw_sata_spd_limit")
    return info
