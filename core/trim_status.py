"""core/trim_status.py — статус автоматического TRIM (fstrim.timer) и поддержка TRIM.

Только чтение, без прав root: systemctl show/is-enabled и lsblk -D.
Включение таймера — отдельно, через pkexec helper (privileged_helper).
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

# ФС, поддерживающие FITRIM в ядре Linux (ntfs — через ntfs-3g/ntfs3)
_FITRIM_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "f2fs", "jfs", "vfat", "exfat", "ntfs", "ntfs3"}

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass
class TrimStatus:
    timer: str = "unknown"            # enabled | disabled | missing | unknown
    timer_active: bool = False
    next_run: str = ""
    last_run: str = ""
    schedule: str = ""                # daily | weekly | monthly | сырое значение OnCalendar
    disk_discard: Optional[bool] = None   # None — не удалось определить
    mounts: List[Tuple[str, str, Optional[bool]]] = field(default_factory=list)  # (точка, ФС, поддерживает)


def _run(run: Runner, cmd: list) -> "subprocess.CompletedProcess[str]":
    return run(cmd, capture_output=True, text=True, timeout=10, check=False)


def _schedule_name(calendar: str) -> str:
    """Нормализованный OnCalendar systemd -> daily/weekly/monthly (иначе как есть)."""
    c = calendar.strip()
    return {"*-*-* 00:00:00": "daily", "Mon *-*-* 00:00:00": "weekly",
            "*-*-01 00:00:00": "monthly"}.get(c, c)


def _timer_state(run: Runner) -> Tuple[str, bool, str, str, str]:
    try:
        enabled = _run(run, ["systemctl", "is-enabled", "fstrim.timer"])
        word = (enabled.stdout or "").strip() or (enabled.stderr or "").strip()
        if "not-found" in word or "No such file" in word:
            return "missing", False, "", "", ""
        state = "enabled" if word.startswith(("enabled", "static", "alias")) else (
            "disabled" if word.startswith(("disabled", "masked")) else "unknown")
        show = _run(run, ["systemctl", "show", "fstrim.timer", "-p", "ActiveState",
                          "-p", "NextElapseUSecRealtime", "-p", "LastTriggerUSec",
                          "-p", "TimersCalendar"])
        props = dict(line.split("=", 1) for line in (show.stdout or "").splitlines() if "=" in line)
        m = re.search(r"OnCalendar=(.*?) ;", props.get("TimersCalendar", ""))
        return (state, props.get("ActiveState") == "active",
                props.get("NextElapseUSecRealtime", "").strip(),
                props.get("LastTriggerUSec", "").strip(),
                _schedule_name(m.group(1)) if m else "")
    except (OSError, subprocess.SubprocessError):
        return "unknown", False, "", "", ""


def _walk(nodes, disk_ok, out):
    for n in nodes:
        mps = [m for m in (n.get("mountpoints") or []) if m and not m.startswith("[")]
        fs = (n.get("fstype") or "").lower()
        for mp in mps:
            out.append((mp, fs, (fs in _FITRIM_FS) if fs else None))
        _walk(n.get("children") or [], disk_ok, out)


def get_trim_status(device_path: str, run: Runner = subprocess.run) -> TrimStatus:
    st = TrimStatus()
    st.timer, st.timer_active, st.next_run, st.last_run, st.schedule = _timer_state(run)
    try:
        proc = _run(run, ["lsblk", "-J", "-D", "-o", "NAME,DISC-MAX,FSTYPE,MOUNTPOINTS", device_path])
        nodes = json.loads(proc.stdout or "{}").get("blockdevices", [])
        if nodes:
            disc_max = str(nodes[0].get("disc-max") or "")
            st.disk_discard = bool(disc_max) and disc_max not in ("0", "0B")
            _walk(nodes, st.disk_discard, st.mounts)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return st
