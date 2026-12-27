"""core/power_manager.py — Power & Acoustic management helpers for HDD.

Security model:
- GUI remains unprivileged.
- All write-capable hdparm operations are routed via pkexec helper.
- System-mount gate blocks risky operations on system disks.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path
from typing import Any, Optional

from core.mount_guard import get_mount_points
from core.privileged_helper import (
    power_force_standby_via_helper,
    power_get_state_via_helper,
    power_set_apm_via_helper,
    power_set_spindown_via_helper,
)

logger = logging.getLogger(__name__)

SPINDOWN_MINUTES_TO_RAW: dict[int, int] = {
    0: 0,      # disabled
    10: 120,   # 10 min
    20: 240,   # 20 min
    30: 241,   # 30 min
    60: 242,   # 1 hour
    120: 244,  # 2 hours
}
SPINDOWN_RAW_TO_MINUTES: dict[int, int] = {v: k for k, v in SPINDOWN_MINUTES_TO_RAW.items()}

SYSTEM_BLOCK_MOUNTPOINTS = ("/", "/var", "/boot", "/usr", "/tmp")


def spindown_minutes_to_raw(minutes: int) -> int:
    """Map minutes to hdparm -S raw value (strict presets only)."""
    if minutes not in SPINDOWN_MINUTES_TO_RAW:
        raise ValueError(f"Unsupported spindown preset: {minutes}")
    return SPINDOWN_MINUTES_TO_RAW[minutes]


def spindown_raw_to_minutes(raw: int) -> Optional[int]:
    """Map hdparm raw timeout byte back to minutes preset."""
    return SPINDOWN_RAW_TO_MINUTES.get(raw)


def is_system_mount_gate_blocked(device: str) -> tuple[bool, list[str], list[str]]:
    """Return (blocked, blocking_mounts, all_mounts_for_device)."""
    entries = get_mount_points(device)
    all_mounts = [e.mountpoint for e in entries]
    blocked: list[str] = []
    for mp in all_mounts:
        if _is_system_mountpoint(mp):
            blocked.append(mp)
    return bool(blocked), blocked, all_mounts


def _is_system_mountpoint(mountpoint: str) -> bool:
    if mountpoint == "/":
        return True
    for pfx in SYSTEM_BLOCK_MOUNTPOINTS:
        if pfx == "/":
            continue
        if mountpoint == pfx or mountpoint.startswith(pfx + "/"):
            return True
    return False


def run_anti_wakeup_shield(mount_points: list[str]) -> dict[str, Any]:
    """Try to disable KDE baloo indexing to avoid wakeups for sleeping disk.

    Requested contract in project spec:
      balooctl6 disable <mount_point>

    Actual balooctl syntax may differ between distros, so we run the requested
    command first and then a compatibility fallback (`balooctl6 disable`).
    """
    if not shutil.which("balooctl6"):
        return {"ok": False, "error": "balooctl6_not_found", "attempts": []}

    attempts: list[dict[str, Any]] = []
    for mp in sorted(set(mount_points)):
        cmd = ["balooctl6", "disable", mp]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            attempts.append({
                "cmd": cmd,
                "returncode": proc.returncode,
                "stdout": (proc.stdout or "").strip()[:200],
                "stderr": (proc.stderr or "").strip()[:200],
            })
            if proc.returncode == 0:
                return {"ok": True, "attempts": attempts}
        except Exception as exc:
            attempts.append({"cmd": cmd, "error": str(exc)})

    # Compatibility fallback: global disable.
    fallback_cmd = ["balooctl6", "disable"]
    try:
        proc = subprocess.run(
            fallback_cmd,
            capture_output=True,
            text=True,
            timeout=4,
            check=False,
        )
        attempts.append({
            "cmd": fallback_cmd,
            "returncode": proc.returncode,
            "stdout": (proc.stdout or "").strip()[:200],
            "stderr": (proc.stderr or "").strip()[:200],
        })
        return {"ok": proc.returncode == 0, "attempts": attempts}
    except Exception as exc:
        attempts.append({"cmd": fallback_cmd, "error": str(exc)})
        return {"ok": False, "attempts": attempts}


def load_power_profiles(app_cfg) -> dict[str, dict[str, Any]]:
    raw = app_cfg.get("power_management", "profiles_json")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for dev, profile in data.items():
        if isinstance(dev, str) and isinstance(profile, dict):
            out[dev] = profile
    return out


def get_power_profile(app_cfg, device: str) -> Optional[dict[str, Any]]:
    return load_power_profiles(app_cfg).get(device)


def set_power_profile(
    app_cfg,
    *,
    device: str,
    apm_level: int,
    spindown_raw: int,
    persist: bool,
) -> None:
    profiles = load_power_profiles(app_cfg)
    if persist:
        profiles[device] = {
            "apm_level": int(apm_level),
            "spindown_raw": int(spindown_raw),
        }
    else:
        profiles.pop(device, None)
    app_cfg.set("power_management", "profiles_json", json.dumps(profiles, ensure_ascii=True))
    app_cfg.save()
    app_cfg.load()


def apply_power_settings_via_helper(
    *,
    device: str,
    apm_level: int,
    spindown_raw: int,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> dict[str, Any]:
    """Apply APM + spindown sequentially via pkexec helper."""
    blocked, blocking_mounts, _ = is_system_mount_gate_blocked(device)
    if blocked:
        return {
            "ok": False,
            "error": "system_mount_blocked",
            "details": blocking_mounts,
        }
    log = logger_in or logger
    if not (1 <= int(apm_level) <= 254):
        return {"ok": False, "error": "invalid_apm_level", "details": apm_level}
    if not (0 <= int(spindown_raw) <= 255):
        return {"ok": False, "error": "invalid_spindown_raw", "details": spindown_raw}

    r_apm = power_set_apm_via_helper(
        device,
        int(apm_level),
        helper_path=helper_path,
        logger_in=log,
    )
    if r_apm.get("ok") is not True:
        return {"ok": False, "stage": "set_apm", "result": r_apm}

    r_spin = power_set_spindown_via_helper(
        device,
        int(spindown_raw),
        helper_path=helper_path,
        logger_in=log,
    )
    if r_spin.get("ok") is not True:
        return {"ok": False, "stage": "set_spindown", "result": r_spin}

    return {"ok": True, "set_apm": r_apm, "set_spindown": r_spin}


def read_power_state_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> dict[str, Any]:
    return power_get_state_via_helper(device, helper_path=helper_path, logger_in=logger_in)


def force_standby_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> dict[str, Any]:
    return power_force_standby_via_helper(device, helper_path=helper_path, logger_in=logger_in)


def should_apply_power_profiles_on_startup(app_cfg) -> bool:
    return app_cfg.getbool("power_management", "apply_on_startup")
