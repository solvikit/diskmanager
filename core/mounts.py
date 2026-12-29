"""Shared lsblk mountpoint queries — no root required.

Used by the wizards (per-device gate checks) and main_window (all-device
overview). None means the check could not run (missing device, timeout,
garbage output): "couldn't check" != "no mounts" — gating callers must
treat None as unknown.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

_LSBLK_TIMEOUT_S = 8
_SYS_BLOCK = Path("/sys/block")


def is_empty_slot(device: str) -> bool:
    """Съёмное устройство без носителя: пустое гнездо картридера."""
    base = _SYS_BLOCK / Path(device).name
    try:
        return ((base / "removable").read_text().strip() == "1"
                and (base / "size").read_text().strip() == "0")
    except OSError:
        return False


def disk_volumes(device: str) -> list[dict]:
    """Тома диска, большие первыми: {name, fstype, size, used, free}.

    Подключённые тома, без /boot и swap; если таких нет — неподключённые
    (их размер и место неизвестны, None).
    """
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-b", "-o",
             "NAME,FSTYPE,LABEL,MOUNTPOINTS,FSSIZE,FSUSED,FSAVAIL", device],
            capture_output=True, text=True, timeout=_LSBLK_TIMEOUT_S, check=True)
        mounted: dict[str, dict] = {}
        other: dict[str, dict] = {}

        def num(value) -> Optional[int]:
            return None if value in (None, "") else int(value)

        def walk(node: dict) -> None:
            children = node.get("children") or []
            for child in children:
                walk(child)
            fstype = node.get("fstype")
            points = [p for p in node.get("mountpoints") or [] if p]
            mp = min((p for p in points if not p.startswith("/boot")), key=len, default="")
            if children or not fstype or fstype == "swap" or (points and not mp):
                return
            name = node.get("label") or ""
            if mp:      # как в списке дисков слева: имя папки, для системы — путь
                name = Path(mp).name if mp.startswith(("/media/", "/run/media/", "/mnt/")) else mp
            (mounted if mp else other)[node["name"]] = {
                "name": name, "fstype": fstype, "size": num(node.get("fssize")),
                "used": num(node.get("fsused")), "free": num(node.get("fsavail"))}

        for node in json.loads(proc.stdout)["blockdevices"]:
            walk(node)
        return sorted((mounted or other).values(), key=lambda v: -(v["size"] or 0))
    except Exception as exc:
        logger.debug("disk_volumes(%s) failed: %s", device, exc)
        return []


def lsblk_mounts(device: str) -> Optional[list[dict[str, str]]]:
    """{device, mountpoint} rows for a disk and its partitions via lsblk."""
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,MOUNTPOINT", device],
            capture_output=True, text=True, timeout=_LSBLK_TIMEOUT_S,
            check=False,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        if not isinstance(data, dict):
            return None
        mounts: list[dict[str, str]] = []

        def walk(node: dict) -> None:
            mp = node.get("mountpoint")
            if mp:
                mounts.append({"device": f"/dev/{node.get('name')}",
                               "mountpoint": mp})
            for ch in node.get("children") or []:
                walk(ch)

        for node in data.get("blockdevices", []):
            if isinstance(node, dict):
                walk(node)
        return mounts
    except Exception as exc:
        logger.debug("lsblk_mounts(%s) failed: %s", device, exc)
        return None


def lsblk_mountpoints_all() -> Optional[dict[str, list[str]]]:
    """{device_path: [mountpoints]} for ALL block devices in one call.

    Lets UI code refresh every disk's mountpoints with a single lsblk
    instead of one subprocess per device (a hung USB disk froze the UI
    thread once per disk per refresh otherwise).
    """
    try:
        out = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,MOUNTPOINTS"],
            capture_output=True, text=True, timeout=_LSBLK_TIMEOUT_S,
            check=True,
        ).stdout
        result: dict[str, list[str]] = {}

        def subtree_mps(node: dict) -> list[str]:
            mps = [mp for mp in (node.get("mountpoints") or []) if mp]
            for ch in node.get("children") or []:
                if isinstance(ch, dict):
                    mps += subtree_mps(ch)
            return mps

        def add(node: dict) -> None:
            name = node.get("name")
            if name:
                dev = f"/dev/{name}"
                if dev not in result:
                    # Запись для КАЖДОГО узла (включая вложенные md/dm в
                    # sda→sda1→md0) с mountpoints всего его поддерева.
                    result[dev] = list(dict.fromkeys(subtree_mps(node)))
            for ch in node.get("children") or []:
                if isinstance(ch, dict):
                    add(ch)

        for node in json.loads(out).get("blockdevices", []):
            if isinstance(node, dict):
                add(node)
        return result
    except Exception as exc:
        logger.debug("lsblk_mountpoints_all failed: %s", exc)
        return None
