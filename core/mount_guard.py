"""Mount-guard: check whether a block device or its partitions are mounted.

Public API
----------
is_device_mounted(device)  -> bool
get_mount_points(device)   -> list[MountEntry]
assert_not_mounted(device) -> None  (raises MountedDeviceError)

Implementation uses two independent sources (first available wins):
  1. ``lsblk -J -o NAME,MOUNTPOINTS`` — covers partitions of a whole-disk path
  2. ``findmnt --json --source <dev>`` — direct per-device query
  3. ``/proc/mounts`` fallback — always available, no external tools needed

No shell=True, no root required for read-only queries.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

_CMD_TIMEOUT = 5  # seconds for subprocess calls

# Match /dev/sdXN, /dev/nvmeXnYpZ, /dev/mmcblkXpY, /dev/sdX (whole disk)
_DEVICE_RE = re.compile(r"^/dev/(sd[a-z]+\d*|nvme\d+n\d+(p\d+)?|mmcblk\d+(p\d+)?)$")


class MountedDeviceError(RuntimeError):
    """Raised when a destructive operation is attempted on a mounted device."""

    def __init__(self, device: str, mount_points: List["MountEntry"]) -> None:
        self.device = device
        self.mount_points = mount_points
        pts = ", ".join(e.mountpoint for e in mount_points)
        super().__init__(
            f"Device {device!r} is mounted at: {pts}. "
            "Unmount it before performing this operation."
        )


@dataclass
class MountEntry:
    device: str
    mountpoint: str
    fstype: str = ""
    options: str = ""

    @property
    def is_root(self) -> bool:
        return self.mountpoint == "/"

    @property
    def is_system(self) -> bool:
        """True for /, /boot, /boot/efi, /home, /usr, /var, /tmp, /run."""
        return self.mountpoint in {
            "/", "/boot", "/boot/efi", "/home",
            "/usr", "/var", "/tmp", "/run",
        }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def is_device_mounted(device: str) -> bool:
    """Return True if *device* or any of its partitions are currently mounted."""
    return bool(get_mount_points(device))


def get_mount_points(device: str) -> List[MountEntry]:
    """Return list of MountEntry for *device* and all its partitions.

    Tries lsblk → findmnt → /proc/mounts in order.
    """
    entries: Optional[List[MountEntry]] = None

    entries = _query_lsblk(device)
    if entries is None:
        entries = _query_findmnt(device)
    if not entries:
        # Пусто у lsblk/findmnt — не обязательно «не подключено»:
        # точечный запрос по целому диску его разделы не находит.
        # /proc/mounts сопоставляет разделы по имени; промах в
        # сторону «занято» для проверок безопаснее.
        entries = _query_proc_mounts(device)

    return entries or []


def get_mount_details(device: str) -> List[MountEntry]:
    """Как get_mount_points, но источник обязан давать fstype/options.

    lsblk-парсер заполняет только имя и точку — для проверок «подключён
    ли ro» и «какая ФС» он бесполезен. Порядок: findmnt → /proc/mounts →
    lsblk (последний — лишь чтобы вернуть хоть что-то).
    """
    entries = _query_findmnt(device)
    if not entries:
        # Пустой ответ findmnt — не обязательно «не подключено»:
        # --source по целому диску его разделы не находит. Дальше —
        # /proc/mounts: он сопоставляет разделы по имени.
        entries = _query_proc_mounts(device)
    if not entries:
        # /proc/mounts недоступен или пуст — последний шанс у lsblk
        # (имя и точка без опций, но лучше, чем «не подключено»).
        entries = _query_lsblk(device)
    return entries or []


def udisksctl(action: str, partition: str) -> bool:
    """Подключить/отключить раздел без root: action = "mount" | "unmount"."""
    return not udisksctl_error(action, partition)


def udisksctl_error(action: str, partition: str,
                    options: str = "") -> str:
    """То же, но возвращает текст ошибки; пустая строка — получилось.

    ``options`` — ``-o`` для mount (например ``"ro"`` для спасения файлов).
    """
    try:
        # Раздел из /etc/fstab требует пароль — оставляем время его ввести.
        cmd = ["udisksctl", action, "-b", partition]
        if options:
            cmd += ["-o", options]
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        error = str(exc)
    else:
        if proc.returncode == 0:
            return ""
        error = (proc.stderr or proc.stdout or "").strip() \
            or f"udisksctl: {proc.returncode}"
    logger.warning("udisksctl %s %s: %s", action, partition, error)
    return error


def assert_not_mounted(device: str) -> None:
    """Raise MountedDeviceError if *device* or any partition is mounted.

    Call this before any destructive/write operation.
    """
    entries = get_mount_points(device)
    if entries:
        raise MountedDeviceError(device, entries)


# ---------------------------------------------------------------------------
# Internal: lsblk
# ---------------------------------------------------------------------------

def _query_lsblk(device: str) -> Optional[List[MountEntry]]:
    """MOUNTPOINT показывает лишь одно место подключения раздела из многих;
    MOUNTPOINTS (util-linux ≥ 2.37) — все. Старый lsblk — прежний столбец."""
    entries = _run_lsblk(device, "MOUNTPOINTS")
    return entries if entries is not None else _run_lsblk(device, "MOUNTPOINT")


def _run_lsblk(device: str, column: str) -> Optional[List[MountEntry]]:
    """Query lsblk -J for the device tree. Returns None on tool absence/error."""
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-o", f"NAME,{column}", device],
            capture_output=True,
            text=True,
            timeout=_CMD_TIMEOUT,
            check=False,
        )
    except FileNotFoundError:
        logger.debug("lsblk not found")
        return None
    except subprocess.TimeoutExpired:
        logger.warning("lsblk timed out for %s", device)
        return None
    except Exception as exc:
        logger.warning("lsblk error: %s", exc)
        return None

    if proc.returncode != 0:
        logger.debug("lsblk non-zero exit %d for %s", proc.returncode, device)
        return None

    try:
        data = json.loads(proc.stdout)
    except Exception as exc:
        logger.warning("lsblk JSON parse error: %s", exc)
        return None

    entries: List[MountEntry] = []
    for node in data.get("blockdevices", []):
        _collect_lsblk_node(node, entries)
    return entries


def _collect_lsblk_node(node: dict, out: List[MountEntry]) -> None:
    mp = node.get("mountpoint") or node.get("mountpoints")
    name = node.get("name", "")
    dev = f"/dev/{name}" if name and not name.startswith("/") else name

    if isinstance(mp, list):
        for m in mp:
            if m:
                out.append(MountEntry(device=dev, mountpoint=m))
    elif mp:
        out.append(MountEntry(device=dev, mountpoint=mp))

    for child in node.get("children", []):
        _collect_lsblk_node(child, out)


# ---------------------------------------------------------------------------
# Internal: findmnt
# ---------------------------------------------------------------------------

def _query_findmnt(device: str) -> Optional[List[MountEntry]]:
    """Query findmnt --json --source <device>. Returns None on tool absence/error."""
    try:
        proc = subprocess.run(
            ["findmnt", "--json", "--source", device],
            capture_output=True,
            text=True,
            timeout=_CMD_TIMEOUT,
            check=False,
        )
    except FileNotFoundError:
        logger.debug("findmnt not found")
        return None
    except subprocess.TimeoutExpired:
        logger.warning("findmnt timed out for %s", device)
        return None
    except Exception as exc:
        logger.warning("findmnt error: %s", exc)
        return None

    if proc.returncode != 0:
        # exit 1 means "not mounted" for findmnt
        return []

    try:
        data = json.loads(proc.stdout)
    except Exception as exc:
        logger.warning("findmnt JSON parse error: %s", exc)
        return None

    entries: List[MountEntry] = []
    for fs in data.get("filesystems", []):
        mp = fs.get("target", "")
        src = fs.get("source", device).split("[")[0]
        fstype = fs.get("fstype", "")
        opts = fs.get("options", "")
        if mp:
            entries.append(MountEntry(device=src, mountpoint=mp, fstype=fstype, options=opts))
    return entries


# ---------------------------------------------------------------------------
# Internal: /proc/mounts fallback
# ---------------------------------------------------------------------------

def _query_proc_mounts(device: str) -> Optional[List[MountEntry]]:
    """Parse /proc/mounts for *device* and its partitions. Always available."""
    proc_mounts = Path("/proc/mounts")
    if not proc_mounts.exists():
        return None

    # Derive base name: /dev/sda -> sda, /dev/nvme0n1 -> nvme0n1
    base = Path(device).name

    entries: List[MountEntry] = []
    try:
        text = proc_mounts.read_text(encoding="utf-8", errors="replace")
    except Exception as exc:
        logger.warning("/proc/mounts read error: %s", exc)
        return None

    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        src, mp, fstype = parts[0], parts[1], parts[2]
        src = src.split("[")[0]           # btrfs: /dev/sdXN[/subvol]
        opts = parts[3] if len(parts) > 3 else ""
        # Match exact device or its partitions:
        #   sda  -> sda1, sda2, ...        (suffix is digits)
        #   nvme0n1 -> nvme0n1p1, ...      (suffix is pN)
        #   mmcblk0 -> mmcblk0p1, ...      (suffix is pN)
        src_name = Path(src).name
        suffix = src_name[len(base):]
        is_partition = suffix.isdigit() or (suffix.startswith("p") and suffix[1:].isdigit())
        if src_name == base or (src_name.startswith(base) and is_partition):
            entries.append(MountEntry(device=src, mountpoint=mp, fstype=fstype, options=opts))

    return entries
