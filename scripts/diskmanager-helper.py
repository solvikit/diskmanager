#!/usr/bin/env python3
"""Privileged helper for DiskManager.

Run via pkexec. This script must stay strict:
- allowlist commands only
- validate all arguments
- never use shell=True

Audit map (file layout, ~9.5k lines):
    ~240    timeouts policy (hours-long fsck are legitimate)
    ~388    recovery commands (recovery-*: ddrescue)
    ~2344   SMART self-test commands (non-destructive)
    ~2581   filesystem repair (fsck-ext/xfs/btrfs/ntfs, testdisk, photorec)
    ~2885   timed read-only surface scan
    ~3650   sector-remap (hdparm --write-sector, guarded destructive op)
    ~4207   badblocks non-destructive surface test
    ~5352   lba-to-file (read-only LBA->file mapping)
    ~5550   HDD power management (APM, spindown, standby)
    ~5673   package install (apt allowlist, verified .deb only)
    ~6244   recovery helpers, drive-area info, refresh
    ~6574   hardware resets (sg_reset, nvme, PCIe FLR, SATA soft-plug, host)
    ~6819   ATA link / kernel error diagnostics
    ~6998   Victoria-level ops: seek test, AAM, weak-block refresh;
            maintenance timers (fstrim, drivedb, smartd self-tests)
    ~8416   MCP grant: AI-permit broker (human-approved, expiring)
    ~9025   argparse allowlist (the ONLY entry points) + main()/dispatch
"""

from __future__ import annotations

import argparse
import errno
import fcntl
import importlib.util
from datetime import datetime, timezone
import hashlib
import json
import logging
import mmap
import os
import pwd
import re
import random
import secrets
import select
import shutil
import signal
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Optional, Union

try:
    from recovery_profile_contract import (
        PHASE_FLAGS,
        RECOVERY_MAX_RETRIES_AUTO,
        RECOVERY_MAX_RETRIES_MAX,
        RECOVERY_MAX_RETRIES_MIN,
        RECOVERY_PROFILE_ALLOWLIST,
        RECOVERY_PROFILE_DEFAULT,
        build_ddrescue_argv,
    )
except ModuleNotFoundError:
    _contract_path = Path(__file__).resolve().with_name("recovery_profile_contract.py")
    _spec = importlib.util.spec_from_file_location("recovery_profile_contract", _contract_path)
    if _spec is None or _spec.loader is None:
        raise
    _mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    PHASE_FLAGS = _mod.PHASE_FLAGS
    RECOVERY_MAX_RETRIES_AUTO = _mod.RECOVERY_MAX_RETRIES_AUTO
    RECOVERY_MAX_RETRIES_MAX = _mod.RECOVERY_MAX_RETRIES_MAX
    RECOVERY_MAX_RETRIES_MIN = _mod.RECOVERY_MAX_RETRIES_MIN
    RECOVERY_PROFILE_ALLOWLIST = _mod.RECOVERY_PROFILE_ALLOWLIST
    RECOVERY_PROFILE_DEFAULT = _mod.RECOVERY_PROFILE_DEFAULT
    build_ddrescue_argv = _mod.build_ddrescue_argv

DEVICE_RE = re.compile(r"^/dev/(sd[a-z]+\d*|nvme\d+n\d+(p\d+)?|mmcblk\d+(p\d+)?)$")
PARTITION_RE = re.compile(r"^/dev/(sd[a-z]+\d+|nvme\d+n\d+p\d+|mmcblk\d+p\d+)$")
MIN_TIMEOUT = 1
MAX_TIMEOUT = 30

_FS_REPAIR_SYSTEM_MOUNTPOINTS = {
    "/",
    "/boot",
    "/boot/efi",
    "/home",
}

_PHOTOREC_OUTPUT_PREFIXES = (
    "/home/",
    "/mnt/",
    "/media/",
    "/tmp/",
)


def _setup_logging() -> logging.Logger:
    logger = logging.getLogger("diskmanager-helper")
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return logger

    log_path = Path("/var/log/diskmanager-helper.log")
    try:
        handler = logging.FileHandler(log_path)
    except Exception:
        handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s pid=%(process)d %(levelname)s %(message)s"))
    logger.addHandler(handler)
    return logger


def _emit(payload: Dict[str, Any], code: int = 0) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=True))
    sys.stdout.write("\n")
    return code


def _validate_device(device: str) -> bool:
    return bool(DEVICE_RE.match(device))


def _validate_partition(partition: str) -> bool:
    return bool(PARTITION_RE.match(partition))


def _validate_photorec_output_dir(output_dir: str) -> tuple[bool, str, str]:
    """Validate and normalize PhotoRec output directory path."""
    try:
        out = Path(output_dir).expanduser()
    except Exception:
        return False, "invalid_output_dir", ""
    if not out.is_absolute():
        return False, "output_dir_must_be_absolute", ""
    if ".." in output_dir:
        return False, "traversal_in_output_dir", ""
    try:
        resolved = out.resolve()
    except Exception:
        return False, "invalid_output_dir", ""
    resolved_str = str(resolved)
    if any(
        resolved_str == prefix or resolved_str.startswith(prefix + "/")
        for prefix in _SYSTEM_PATH_PREFIXES
    ):
        return False, "output_dir_in_system_path", ""
    if not any(resolved_str.startswith(prefix) for prefix in _PHOTOREC_OUTPUT_PREFIXES):
        return False, "output_dir_not_allowlisted", ""
    return True, "", resolved_str


def _check_fs_repair_mount_guard(target: str) -> tuple[bool, str, list[dict[str, str]]]:
    mounts = _get_mounts_for_device(target)
    if not mounts:
        return True, "", []
    system_mounts = [
        mp for mp in mounts if mp.get("mountpoint") in _FS_REPAIR_SYSTEM_MOUNTPOINTS
    ]
    if system_mounts:
        return False, "system_mount_blocked", mounts
    return False, "device_mounted", mounts


def _system_mount_block(target: str) -> tuple[bool, list[dict[str, str]]]:
    """Read-only операции: блокируем только системные точки монтирования.

    Возвращает (blocked, mounts). Несистемные маунты не мешают чтению;
    вызывающий может включить mounts в payload для информации."""
    mounts = _get_mounts_for_device(target)
    blocked = any(
        mp.get("mountpoint") in _FS_REPAIR_SYSTEM_MOUNTPOINTS for mp in mounts
    )
    return blocked, mounts


def _detect_fs_type(target: str) -> dict[str, Any]:
    """Read filesystem metadata via lsblk + blkid."""
    result: dict[str, Any] = {
        "target": target,
        "fs_type": "",
        "fs_type_source": "",
        "mount_points": _get_mounts_for_device(target),
        "partitions": [],
    }

    # lsblk can return fstype for the exact target, including partitions.
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,TYPE,FSTYPE,MOUNTPOINT", target],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if proc.returncode == 0:
            data = json.loads(proc.stdout)
            nodes = data.get("blockdevices", [])
            if nodes and isinstance(nodes[0], dict):
                root = nodes[0]
                fs = (root.get("fstype") or "").strip()
                if fs:
                    result["fs_type"] = fs.lower()
                    result["fs_type_source"] = "lsblk"
                # Collect partition-level fs info for whole-disk targets.
                for child in root.get("children", []) or []:
                    name = str(child.get("name") or "").strip()
                    if not name:
                        continue
                    part_dev = name if name.startswith("/dev/") else f"/dev/{name}"
                    part_fs = str(child.get("fstype") or "").strip().lower()
                    part_mp = child.get("mountpoint")
                    if isinstance(part_mp, list):
                        part_mp = next((m for m in part_mp if m), "")
                    part_mp = str(part_mp or "")
                    result["partitions"].append(
                        {
                            "device": part_dev,
                            "fs_type": part_fs,
                            "mountpoint": part_mp,
                            "mounted": bool(part_mp),
                        }
                    )
    except Exception:
        pass

    # Fallback/confirmation via blkid.
    try:
        proc = subprocess.run(
            ["blkid", "-o", "export", target],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if proc.returncode == 0:
            blkid_type = ""
            for line in (proc.stdout or "").splitlines():
                if line.startswith("TYPE="):
                    blkid_type = line.split("=", 1)[1].strip().lower()
                    break
            if blkid_type and not result["fs_type"]:
                result["fs_type"] = blkid_type
                result["fs_type_source"] = "blkid"
            elif blkid_type:
                result["blkid_fs_type"] = blkid_type
    except Exception:
        pass

    result["mounted"] = bool(result["mount_points"])
    return result


# Write-mode filesystem repairs (e2fsck -f -p, xfs_repair, ntfsfix) can
# legitimately take many hours on large/corrupt volumes. A premature hard
# kill may leave half-written metadata — far worse than a long wait.
_FS_WRITE_REPAIR_TIMEOUT_S = 8 * 3600


def _run_fs_tool(cmd: list[str], timeout: int,
                 pass_fds: tuple[int, ...] = ()) -> tuple[bool, Dict[str, Any]]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            pass_fds=pass_fds,
        )
    except FileNotFoundError:
        return False, {"ok": False, "error": "tool_not_found", "tool": cmd[0]}
    except subprocess.TimeoutExpired:
        return False, {"ok": False, "error": "timeout", "tool": cmd[0]}
    except Exception as exc:
        return False, {"ok": False, "error": "exec_failed", "details": str(exc), "tool": cmd[0]}

    return True, {
        "returncode": proc.returncode,
        "stdout": (proc.stdout or "")[:4096],
        "stderr": (proc.stderr or "")[:2048],
    }


def _run_fs_write_locked(target: str, cmd: list[str], timeout: int,
                         logger: logging.Logger) -> tuple[bool, Dict[str, Any]]:
    """Write-mode FS repair under the whole-disk op lock.

    e2fsck/xfs_repair/ntfsfix rewrite filesystem metadata in place;
    badblocks -n, sector-remap and recovery write the same sectors — both
    sides must collide on the shared per-disk lock (keyed by the enclosing
    disk via _op_lock_disk_name, so /dev/sdb1 vs /dev/sdb race correctly).
    Held for the whole tool run: killing mid-repair leaves torn metadata.
    """
    op_lock_fd, op_err = _try_device_op_lock(target)
    if op_lock_fd is None:
        return False, {"ok": False, "error": op_err or "device_busy",
                       "target": target}
    try:
        # op-lock наследуется ребёнком: если helper умрёт mid-repair,
        # живой e2fsck/ntfsfix продолжит удерживать его — reset и прочие
        # операции не вклинятся в запись метаданных.
        return _run_fs_tool(cmd, timeout=timeout, pass_fds=(op_lock_fd,))
    finally:
        _release_device_op_lock(op_lock_fd)


# Фирменные команды моста шлём только мосту того же производителя: чужому
# они могут подвесить адаптер. Соответствие — по базе smartmontools 7.4.
_USB_BRIDGE_TYPES = {
    "152d": ("sntjmicron", "usbjmicron"),
    "174c": ("sntasmedia",),
    "0bda": ("sntrealtek",),
    "04b4": ("usbcypress",),
    "067b": ("usbprolific",),
    "04fc": ("usbsunplus",),
}


def _usb_vendor(device: str) -> str | None:
    """idVendor USB-адаптера диска; None — диск подключён не по USB."""
    node = (Path("/sys/block") / Path(device).name / "device").resolve()
    for parent in node.parents:
        try:
            return (parent / "idVendor").read_text().strip().lower()
        except OSError:
            continue
    return None


def _usb_bridge_type(device: str) -> str | None:
    """Тип `smartctl -d` для USB-адаптера, которого smartctl не знает сам.

    None — обычный диск, адаптер определяется автоматически или не подошло
    ничего. Подходящим считается тип, при котором диск назвал серийный номер.
    """
    if not re.fullmatch(r"/dev/sd[a-z]+", device):
        return None
    vendor = _usb_vendor(device)
    if vendor is None:
        return None
    for dtype in (None, "sat", "sat,12", *_USB_BRIDGE_TYPES.get(vendor, ())):
        opts = ["-d", dtype] if dtype else []
        try:
            proc = subprocess.run(
                ["smartctl", "-i", "-j", *opts, device],
                capture_output=True, text=True, timeout=10, check=False)
            data = json.loads(proc.stdout or "")
        except ValueError:
            continue
        except (OSError, subprocess.TimeoutExpired):
            return None  # адаптер молчит: не добиваем его новыми командами
        if isinstance(data, dict) and data.get("serial_number"):
            return dtype
    return None


def _smart_target(device: str) -> list:
    """Аргументы устройства для smartctl с учётом USB-адаптера."""
    dtype = _usb_bridge_type(device)
    return ["-d", dtype, device] if dtype else [device]


def _cmd_smart_read(device: str, timeout: int, logger: logging.Logger, device_type: str | None = None) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if timeout < MIN_TIMEOUT or timeout > MAX_TIMEOUT:
        return _emit({"ok": False, "error": "invalid_timeout", "details": timeout}, 2)

    if device_type and not re.fullmatch(r"[a-z0-9][a-z0-9,+/_]{0,39}", device_type):
        return _emit({"ok": False, "error": "invalid_device_type"}, 2)

    cmd = ["smartctl", "-a", "-j"]
    cmd.extend(["-d", device_type, device] if device_type else _smart_target(device))
    logger.info(
        "smart-read device=%s timeout=%s dtype=%s uid=%s",
        device,
        timeout,
        device_type or "auto",
        os.getuid(),
    )
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        logger.exception("smartctl execution failed")
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)

    try:
        data = json.loads(proc.stdout)
    except Exception as exc:
        if proc.returncode not in (0, 2):
            return _emit(
                {
                    "ok": False,
                    "error": "smartctl_nonzero",
                    "details": (proc.stderr or "").strip() or f"exit {proc.returncode}",
                    "stdout": (proc.stdout or "")[:500],
                },
                4,
            )
        logger.exception("smartctl json parse failed")
        return _emit({"ok": False, "error": "json_parse_failed", "details": str(exc)}, 5)

    # smartctl may return a non-zero bitmask while still producing useful JSON.
    return _emit({"ok": True, "data": data}, 0)


def _cmd_check_mounted(device: str, logger: logging.Logger) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)

    logger.info("check-mounted device=%s uid=%s", device, os.getuid())

    # Try lsblk first
    mount_points = []
    lsblk_ok = False
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,MOUNTPOINT", device],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if proc.returncode == 0:
            data = json.loads(proc.stdout)
            for node in data.get("blockdevices", []):
                _collect_lsblk_mounts(node, mount_points)
            lsblk_ok = True
    except Exception:
        pass

    # Fallback: /proc/mounts — only when lsblk was unavailable/failed
    if not lsblk_ok:
        try:
            base = device.split("/")[-1]
            with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) < 2:
                        continue
                    src_name = parts[0].split("/")[-1]
                    suffix = src_name[len(base):]
                    is_part = suffix.isdigit() or (suffix.startswith("p") and suffix[1:].isdigit())
                    if src_name == base or (src_name.startswith(base) and is_part):
                        mount_points.append({"device": parts[0], "mountpoint": parts[1]})
        except Exception:
            pass

    return _emit({"ok": True, "mounted": bool(mount_points), "mount_points": mount_points}, 0)


# ---------------------------------------------------------------------------
# Recovery commands
# ---------------------------------------------------------------------------

# Allowed paths for mapfile/logfile: must be under /tmp or user home or /var/log/diskmanager
_SAFE_PATH_PREFIXES = (
    "/tmp/",
    "/var/log/diskmanager/",
    "/home/",
    "/root/",
)

_RECOVERY_TOOL_ALLOWLIST = {"ddrescue"}

# Track running recovery PID (single session per helper invocation)
# Session state lives in a root-only runtime dir: /tmp is world-writable, so
# a symlink planted there could redirect privileged reads/writes.
_RECOVERY_DIR = Path("/run/diskmanager")
_RECOVERY_PID_FILE = _RECOVERY_DIR / "recovery.pid"
_RECOVERY_SESSION_FILE = _RECOVERY_DIR / "recovery.session.json"
# Legacy pre-hardening locations: read-only fallback for upgrade continuity.
_LEGACY_RECOVERY_PID_FILE = Path("/tmp/diskmanager-recovery.pid")
_LEGACY_RECOVERY_SESSION_FILE = Path("/tmp/diskmanager-recovery.session.json")
# Env var telling the spawned recovery-run supervisor which fd holds the
# session lock (inherited via pass_fds — the lock then covers the whole run).
_SESSION_LOCK_ENV = "DISKMANAGER_SESSION_LOCK_FD"
# Start handshake: a runner spawned by recovery-start waits this long for
# its own descriptor to appear in the session file before exec'ing the
# tool — otherwise a fast finish would record exit_code while the file
# still names the previous session and lose it forever.
_RECOVERY_RUNNER_START_TIMEOUT = 10.0
# Start handshake, parent side: after publishing the runner descriptor
# recovery-start waits this long for the runner's `runner_ready` ack.
# Without it a publish slower than _RECOVERY_RUNNER_START_TIMEOUT would
# report ok for a runner that already timed out and died.
_RECOVERY_RUNNER_ACK_TIMEOUT = 10.0
# Start handshake, third phase (runner side): after acking
# `runner_ready` the runner waits this long for the parent's explicit
# `go` flag in its own descriptor before exec'ing the tool.  The ack
# alone is not a release — a parent whose ack-wait expired decides
# "failed" and kills the process group, so a runner must never start
# writing to the destination on the ack alone.
_RECOVERY_RUNNER_GO_TIMEOUT = 10.0
# Bounded reap of a killed runner before the descriptor rollback:
# restoring the previous session while the runner still tears down
# would let its last writes land against the wrong descriptor.
_RECOVERY_RUNNER_REAP_TIMEOUT = 5.0


def _ensure_recovery_dir() -> None:
    """Create the root-only state dir for recovery session/pid files."""
    _RECOVERY_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(_RECOVERY_DIR, 0o700)


def _recovery_session_lock_path() -> Path:
    """Lock serializing exclusive ownership of the recovery session
    singleton (session/pid/status files) between concurrent starts."""
    return _RECOVERY_DIR / "recovery.session.lock"


def _try_recovery_session_lock() -> tuple[Optional[int], str | None]:
    """Non-blocking exclusive flock on the recovery session lock.

    Returns (fd, None) while held; (None, "session_busy") when a live
    supervisor/start owns it; (None, "lock_failed") when the lock file
    itself cannot be opened.  The caller releases a held fd via
    _release_recovery_session_lock().
    """
    try:
        _ensure_recovery_dir()
        lock_fd = os.open(
            _recovery_session_lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None, "lock_failed"
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        return None, "session_busy"
    return lock_fd, None


def _release_recovery_session_lock(lock_fd: int) -> None:
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    except OSError:
        pass
    os.close(lock_fd)


def _recovery_descriptor_lock_path() -> Path:
    """Lock serializing read-modify-write updates of the recovery
    session descriptor between recovery-start and the spawned runner.

    Distinct from the session-OWNERSHIP lock: that fd is inherited via
    pass_fds, so parent and runner share one open file description and
    flock on it cannot exclude them from each other.  Each side opens
    THIS path itself — separate open file descriptions, so flock really
    mutual-excludes the concurrent descriptor rewrites (the parent's
    `go`/`aborted` publish vs the runner's terminal exit_code)."""
    return Path(str(_RECOVERY_SESSION_FILE) + ".lock")


def _recovery_descriptor_lock() -> Optional[int]:
    """Blocking exclusive flock on the descriptor RMW lock.

    Returns the held fd (release via _release_recovery_descriptor_lock)
    or None when the lock file cannot be opened/acquired — callers then
    proceed best-effort rather than drop a critical status write.
    """
    try:
        _ensure_recovery_dir()
        fd = os.open(
            _recovery_descriptor_lock_path(),
            os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        os.close(fd)
        return None
    return fd


def _release_recovery_descriptor_lock(lock_fd: Optional[int]) -> None:
    if lock_fd is None:
        return
    try:
        os.close(lock_fd)  # our own OFD — closing drops its flock
    except OSError:
        pass


def _atomic_replace(path: Path, blob: bytes) -> None:
    """Write `blob` to `path` atomically via a unique in-dir tmp.

    recovery-start and the runner rewrite the SAME session descriptor
    concurrently — one fixed `.tmp` name would let a writer's rename
    publish the other's half-written payload (or collide mid-write).
    mkstemp names stay disjoint and in the same directory, which
    rename(2) needs for atomicity.
    """
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _atomic_replace_json(path: Path, data: dict) -> None:
    _atomic_replace(path, json.dumps(data, ensure_ascii=True).encode("utf-8"))


def _recovery_session_identity(session: dict | None) -> tuple | None:
    """Comparable identity of a published recovery descriptor.

    `session_id` is a random token generated at publish time, so two
    sessions can never share it.  Descriptors written before this field
    existed (or the bare {"pid": ...} pid-file fallback) degrade to
    pid + start_ticks + created_at — still telling a respawn apart
    whenever the data is there.
    """
    if not isinstance(session, dict):
        return None
    sid = session.get("session_id")
    if isinstance(sid, str) and sid:
        return ("id", sid)
    try:
        pid = int(session.get("pid"))
    except (TypeError, ValueError):
        pid = None
    return ("legacy", pid, session.get("start_ticks"),
            session.get("created_at"))


def _same_recovery_session(a: dict | None, b: dict | None) -> bool:
    ia = _recovery_session_identity(a)
    return ia is not None and ia == _recovery_session_identity(b)


def _reap_stale_recovery_session(
    expected: dict,
) -> tuple[str, dict | None]:
    """Delete session files only if the on-disk descriptor is still the
    stale one the caller inspected — under a non-blocking session-lock
    probe with a re-read inside.

    status/pause/stop read the descriptor WITHOUT the session lock: a
    concurrent recovery-start may publish a replacement between that read
    and the cleanup.  An unguarded unlink then removes the NEW session —
    its runner waits for a handshake marker that was just deleted (the
    start already reported success) and tracking is lost.

    Returns (outcome, fresh):
      "cleared"     — same stale descriptor removed while holding the lock
      "busy"        — lock held (active run or publish in progress):
                      nothing touched, the caller must not clear either
      "changed"     — descriptor now belongs to another session;
                      fresh is it — the caller should re-evaluate it
      "finished"    — same pid but the descriptor gained a recorded
                      exit_code: a finished result to consume, not a
                      stale one to reap; nothing cleared
      "gone"        — descriptor already removed
      "lock_failed" — lock file itself could not be opened
    """
    probe_fd, probe_err = _try_recovery_session_lock()
    if probe_fd is None:
        return ("busy" if probe_err == "session_busy" else "lock_failed"), None
    try:
        fresh = _read_recovery_session()
        if fresh is None:
            return "gone", None
        if not _same_recovery_session(expected, fresh):
            return "changed", fresh
        if fresh.get("exit_code") is not None:
            return "finished", fresh
        _clear_recovery_session()
        return "cleared", fresh
    finally:
        _release_recovery_session_lock(probe_fd)

# System path prefixes that must never be used as image-file destinations.
_SYSTEM_PATH_PREFIXES = (
    "/bin", "/sbin", "/usr", "/lib", "/lib64",
    "/etc", "/boot", "/proc", "/sys", "/run",
    "/dev",
)

_SAFE_IMAGE_DEST_PREFIXES = (
    "/home/",
    "/mnt/",
    "/media/",
    "/run/media/",
    "/tmp/",
    "/var/tmp/",
)


def _validate_destination(destination: str) -> tuple[bool, str]:
    """Validate recovery destination.

    Accepts:
      - block devices matching DEVICE_RE  (e.g. /dev/sdb)
      - image files under _SAFE_PATH_PREFIXES that are not inside system dirs

    Returns (ok, error_key).
    """
    if destination.startswith("/dev/"):
        if not _validate_device(destination):
            return False, "invalid_destination_device"
        return True, ""

    try:
        p = Path(destination).expanduser()
    except Exception:
        return False, "invalid_destination_path"
    if not p.is_absolute():
        return False, "destination_must_be_absolute"
    if p.exists() and p.is_dir():
        return False, "destination_is_directory"
    if p.exists() and p.is_symlink():
        return False, "destination_is_symlink"
    try:
        resolved = p.resolve()
    except Exception:
        return False, "invalid_destination_path"
    resolved_str = str(resolved)
    parent_str = str(resolved.parent)

    # Extra guard: must not resolve into system directories
    if (not resolved_str.startswith("/run/media/")      # сюда подключают диски
            and any(resolved_str == pfx or resolved_str.startswith(pfx + "/")
                    for pfx in _SYSTEM_PATH_PREFIXES)):
        return False, "destination_in_system_path"
    if not any(parent_str.startswith(pfx) for pfx in _SAFE_IMAGE_DEST_PREFIXES):
        return False, "unsafe_destination_path"

    return True, ""


def _verify_expected_device_identity(
    device: str,
    *,
    role: str,
    serial: str | None = None,
    model: str | None = None,
    state: str | None = None,
) -> tuple[bool, str, str]:
    """Compare caller-expected serial/model against live lsblk metadata.

    Only provided (non-empty) expectations are checked — callers that pass
    nothing keep the previous behavior (backward compatible). An identity
    expectation for a non-block target (image-file destination) cannot be
    verified and is refused. Returns (ok, error_key, actual_value) — the
    actual value of the first mismatched field.
    """
    serial = (serial or "").strip() or None
    model = (model or "").strip() or None
    if serial is None and model is None and not state:
        return True, "", ""
    if not (isinstance(device, str) and device.startswith("/dev/")):
        return False, f"{role}_identity_not_applicable", ""
    meta = _get_lsblk_meta(device)
    for field, expected in (("serial", serial), ("model", model)):
        if expected is None:
            continue
        actual = str(meta.get(field) or "").strip()
        if not actual:
            return False, f"{role}_{field}_unknown", actual
        if actual != expected:
            return False, f"{role}_{field}_mismatch", actual
    # Серийник картридера один на все карты: смену карты видно только по метке.
    if state and _media_state(device) != state:
        return False, f"{role}_media_changed", _media_state(device) or ""
    return True, "", ""


def _validate_path(path_str: str, label: str) -> tuple[bool, str]:
    """Validate that path is under an allowed prefix and has no traversal."""
    try:
        p = Path(path_str).resolve()
    except Exception:
        return False, f"invalid_{label}_path"
    path_str_resolved = str(p)
    if ".." in path_str:
        return False, f"traversal_in_{label}"
    if not any(path_str_resolved.startswith(pfx) for pfx in _SAFE_PATH_PREFIXES):
        return False, f"unsafe_{label}_path"
    return True, ""


def _cmd_recovery_precheck(
    source: str,
    destination: str,
    tool: str,
    logger: logging.Logger,
) -> int:
    if not _validate_device(source):
        return _emit({"ok": False, "error": "invalid_source", "details": source}, 2)
    if tool not in _RECOVERY_TOOL_ALLOWLIST:
        return _emit({"ok": False, "error": "unsupported_tool", "details": tool}, 2)

    # Validate destination before any further work
    dst_ok, dst_err = _validate_destination(destination)
    if not dst_ok:
        return _emit({"ok": False, "error": dst_err, "details": destination}, 2)

    logger.info("recovery-precheck src=%s dst=%s tool=%s uid=%s", source, destination, tool, os.getuid())

    blockers = []
    warnings = []

    # Tool availability
    import shutil as _shutil
    if not _shutil.which(tool):
        blockers.append(f"Tool '{tool}' not found. Install: sudo apt install gddrescue")

    # Source mount check
    src_mounts = _get_mounts_for_device(source)
    if src_mounts:
        pts = ", ".join(m["mountpoint"] for m in src_mounts)
        blockers.append(f"Source {source} is mounted at: {pts}")

    # Destination mount check (only if block device)
    if destination.startswith("/dev/"):
        dst_mounts = _get_mounts_for_device(destination)
        if dst_mounts:
            pts = ", ".join(m["mountpoint"] for m in dst_mounts)
            blockers.append(f"Destination {destination} is mounted at: {pts}")

    # Source == destination check
    if source == destination:
        blockers.append("Source and destination must be different.")

    # Size check (destination >= source) for block devices
    src_bytes = _get_device_bytes(source)
    dst_bytes = _get_device_bytes(destination) if destination.startswith("/dev/") else 0
    if src_bytes and dst_bytes and dst_bytes < src_bytes:
        blockers.append(
            f"Destination ({dst_bytes // 10**9} GB) smaller than source ({src_bytes // 10**9} GB)."
        )

    # Device metadata
    src_meta = _get_lsblk_meta(source)
    dst_meta = _get_lsblk_meta(destination) if destination.startswith("/dev/") else {}

    return _emit({
        "ok": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "source_model": src_meta.get("model", ""),
        "source_serial": src_meta.get("serial", ""),
        "destination_model": dst_meta.get("model", ""),
        "destination_serial": dst_meta.get("serial", ""),
        "source_bytes": src_bytes or 0,
        "destination_bytes": dst_bytes or 0,
    }, 0)


# Backward-compatible aliases for tests and diagnostics.
_MAX_RETRIES_MIN = RECOVERY_MAX_RETRIES_MIN
_MAX_RETRIES_MAX = RECOVERY_MAX_RETRIES_MAX
_RECOVERY_PROFILE_ALLOWLIST = RECOVERY_PROFILE_ALLOWLIST


def _mapfile_max_rescued_end(mapfile: str) -> Optional[int]:
    """Макс. конец (pos+size) диапазонов '+' в ddrescue mapfile — именно до
    этой позиции resume считает данные спасёнными, поэтому образ обязан
    быть не короче неё. None — файл не прочитан (блокировать возобновление)."""
    try:
        lines = Path(mapfile).read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    max_end = 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            pos = int(parts[0], 16)
            size = int(parts[1], 16)
        except ValueError:
            continue
        if parts[2].startswith("+"):
            max_end = max(max_end, pos + size)
    return max_end


def _build_ddrescue_argv(profile: str, phase: str, source: str, destination: str, mapfile: str, max_retries: int = RECOVERY_MAX_RETRIES_AUTO) -> list:
    return build_ddrescue_argv(
        profile,
        phase,
        source,
        destination,
        mapfile,
        max_retries=max_retries,
    )


def _image_identity_marker_path(mapfile: str) -> Path:
    return Path(mapfile + ".identity")


def _write_image_identity_marker(
        mapfile: str, st_dev: int, st_ino: int, destination: str,
        logger: logging.Logger, fsid: str | None = None) -> None:
    """Долговременная идентичность образа-назначения рядом с mapfile.

    Стартовая jsonl-запись UI пишется ДО создания образа — при крэше
    первого прогона в ней нет (dev,ino), и подмена файла той же длины
    прошла бы resume. Метку пишет root-helper сразу после открытия
    образа — до первой записи ddrescue.
    """
    payload = {
        "dest_dev": st_dev,
        "dest_ino": st_ino,
        "dest_fsid": fsid,
        "destination": destination,
        "written_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        path = _image_identity_marker_path(mapfile)
        tmp = path.with_suffix(path.suffix + ".tmp")
        # O_EXCL|O_NOFOLLOW: предсказуемое имя в пользовательском каталоге —
        # заранее подставленный симлинк не должен дать root-запись в чужой
        # файл (write_text/chmod шли бы по ссылке на цель).
        try:
            tmp_fd = os.open(
                tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o644)
        except FileExistsError:
            os.unlink(tmp)  # свой tmp от прошлого крэша — не ссылку чужую
            tmp_fd = os.open(
                tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o644)
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(payload))
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        # rename заменяет саму ссылку (не её цель) — безопасно даже при
        # подставленном .identity-симлинке.
        os.replace(tmp, path)
    except OSError as exc:
        logger.warning(
            "recovery-run: cannot persist image identity marker: %s", exc)


def _read_image_identity_marker(mapfile: str) -> dict | None:
    """Прочитать <mapfile>.identity, записанную прошлым прогоном."""
    try:
        data = json.loads(
            Path(mapfile + ".identity").read_text(
                encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _invoker_uid_gid() -> tuple[int, int] | None:
    """(uid, gid) инициатора pkexec/sudo-вызова; None — инициатор неизвестен
    или уже root."""
    raw = os.environ.get("PKEXEC_UID") or os.environ.get("SUDO_UID")
    try:
        uid = int(raw) if raw else 0
    except ValueError:
        return None
    if uid <= 0:
        return None
    try:
        gid = pwd.getpwuid(uid).pw_gid
    except (KeyError, ImportError):
        gid = -1  # оставить группу как есть
    return uid, gid


def _find_recovery_orphan(mapfile: str) -> int | None:
    """pid живого ddrescue с этим mapfile в argv —
    осиротевший ребёнок мёртвого supervisor'а (reparented to init)."""
    try:
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            argv = [a for a in raw.split(b"\0") if a]
            if not argv:
                continue
            exe = os.path.basename(
                argv[0].decode("utf-8", "replace"))
            if exe != "ddrescue":
                continue
            if any(a.decode("utf-8", "replace") == mapfile
                   for a in argv[1:]):
                return int(entry.name)
    except OSError:
        pass
    return None


def _cmd_recovery_start(
    source: str,
    destination: str,
    mapfile: str,
    logfile: str,
    phase: str,
    logger: logging.Logger,
    tool: str = "ddrescue",
    profile: str = "balanced",
    max_retries: int = -1,
    expected_source_serial: str | None = None,
    expected_source_model: str | None = None,
    expected_destination_serial: str | None = None,
    expected_destination_model: str | None = None,
    expected_source_state: str | None = None,
    expected_destination_state: str | None = None,
    expected_image_dev: int | None = None,
    expected_image_ino: int | None = None,
) -> int:
    if not _validate_device(source):
        return _emit({"ok": False, "error": "invalid_source"}, 2)
    if tool not in _RECOVERY_TOOL_ALLOWLIST:
        return _emit({"ok": False, "error": "unsupported_tool", "details": tool}, 2)

    dst_ok, dst_err = _validate_destination(destination)
    if not dst_ok:
        return _emit({"ok": False, "error": dst_err, "details": destination}, 2)

    ok_map, err_map = _validate_path(mapfile, "mapfile")
    if not ok_map:
        return _emit({"ok": False, "error": err_map}, 2)
    ok_log, err_log = _validate_path(logfile, "logfile")
    if not ok_log:
        return _emit({"ok": False, "error": err_log}, 2)

    # Identity guard (mainly the resume path): a disk swapped on the same
    # /dev path since the session was recorded must not inherit the old
    # mapfile and get overwritten. Absent expectations keep old behavior.
    for role, dev, serial, model, state in (
        ("source", source, expected_source_serial,
         expected_source_model, expected_source_state),
        ("destination", destination, expected_destination_serial,
         expected_destination_model, expected_destination_state),
    ):
        ok_id, err_id, actual = _verify_expected_device_identity(
            dev, role=role, serial=serial, model=model, state=state)
        if not ok_id:
            logger.warning(
                "recovery-start: %s on %s (actual=%r)", err_id, dev, actual)
            return _emit(
                {"ok": False, "error": err_id, "device": dev,
                 "details": actual}, 2)

    # Validate profile against allowlist (defence-in-depth inside helper)
    if profile not in _RECOVERY_PROFILE_ALLOWLIST:
        logger.warning("recovery-start: invalid profile %r, falling back to 'balanced'", profile)
        profile = RECOVERY_PROFILE_DEFAULT

    # Ensure parent dirs exist
    Path(mapfile).parent.mkdir(parents=True, exist_ok=True)
    Path(logfile).parent.mkdir(parents=True, exist_ok=True)

    # Build argv from selected tool (no free-form args from UI)
    try:
        argv = _build_ddrescue_argv(
            profile, phase, source, destination, mapfile, max_retries=max_retries
        )
    except ValueError as exc:
        return _emit({"ok": False, "error": str(exc)}, 2)

    logger.info(
        "recovery-start tool=%s profile=%s phase=%s max_retries=%s argv=%s uid=%s",
        tool, profile, phase, max_retries, argv, os.getuid()
    )

    # Spawn via internal `recovery-run` supervisor: it waits on the tool and
    # records the real exit code in the session file (otherwise process
    # disappearance is indistinguishable from a successful finish).
    # Parameters only — the runner rebuilds argv itself; a free-form argv
    # subcommand would be a root command-injection hole via pkexec.
    runner_argv = [
        sys.executable,
        str(Path(__file__).resolve()),
        "recovery-run",
        "--tool", tool,
        "--source", source,
        "--destination", destination,
        "--mapfile", mapfile,
        "--phase", phase,
        "--profile", profile,
        "--max-retries", str(max_retries),
    ]
    # Expected identities are re-verified by the runner itself (pkexec
    # path): the disk could be swapped between this check and the spawn.
    for flag, value in (
        ("--expect-source-serial", expected_source_serial),
        ("--expect-source-model", expected_source_model),
        ("--expect-destination-serial", expected_destination_serial),
        ("--expect-destination-model", expected_destination_model),
        ("--expect-source-state", expected_source_state),
        ("--expect-destination-state", expected_destination_state),
        ("--expect-image-dev", expected_image_dev),
        ("--expect-image-ino", expected_image_ino),
    ):
        if value is not None and value != "":
            runner_argv += [flag, str(value)]

    # Exclusive ownership of the recovery session: session/pid files are a
    # singleton, so check + spawn + session-write must be atomic — two
    # supervisors (recovery hub + SafeCopy view, or parallel pkexec calls)
    # must never interleave here and overwrite each other's session file.
    # The lock fd is passed to the spawned runner (pass_fds), keeping the
    # lock held for the whole run: `session_busy` means a session is
    # ACTIVE — unlike `device_busy` (per-disk op lock, see below).
    try:
        _ensure_recovery_dir()
        session_lock_fd = os.open(
            _recovery_session_lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        return _emit({"ok": False, "error": "lock_failed", "details": str(exc)}, 1)
    try:
        try:
            fcntl.flock(session_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return _emit({"ok": False, "error": "session_busy"}, 2)

        session = _read_recovery_session()
        if _recovery_session_active(session):
            return _emit(
                {"ok": False, "error": "session_busy",
                 "pid": session.get("pid")},
                2,
            )
        if session is not None and session.get("exit_code") is None:
            # Супервизор умер без exit_code (unconfirmed): его ddrescue
            # мог осиротеть и продолжать писать в тот же образ/mapfile —
            # новый прогон на него же категорически нельзя.
            orphan_pid = _find_recovery_orphan(mapfile)
            if orphan_pid is not None:
                logger.warning(
                    "recovery-start: orphaned recovery tool pid=%d still "
                    "owns mapfile %s — refused", orphan_pid, mapfile)
                return _emit(
                    {"ok": False, "error": "orphan_active",
                     "pid": orphan_pid}, 2)
        # A finished/stale descriptor is never pre-cleared: the new
        # session replaces it atomically (tmp+rename inside
        # _write_recovery_session), and on a failed publish the old
        # contents are restored from the snapshot below — clearing it
        # earlier would destroy an unconsumed exit_code, so the owner
        # polling recovery-status would lose the outcome on any refusal
        # from here on.

        # Fast refusal while another per-device op (surface scan, sector
        # remap, badblocks) owns a disk this copy touches — the runner
        # re-acquires the same locks and holds them for the whole child run.
        for dev in _recovery_op_devices(source, destination):
            probe_fd, probe_err = _try_device_op_lock(dev)
            if probe_fd is None:
                return _emit(
                    {"ok": False, "error": probe_err or "lock_failed",
                     "device": dev},
                    2 if probe_err == "device_busy" else 1,
                )
            _release_device_op_lock(probe_fd)

        try:
            runner_env = dict(os.environ)
            runner_env[_SESSION_LOCK_ENV] = str(session_lock_fd)
            # Snapshot the previous descriptor so a failed publish can be
            # rolled back: without this the runner is killed AND the old
            # unconsumed exit_code is gone — a double loss.
            prev_session_raw = None
            prev_pid_raw = None
            try:
                prev_session_raw = _RECOVERY_SESSION_FILE.read_bytes()
            except OSError:
                pass
            try:
                prev_pid_raw = _RECOVERY_PID_FILE.read_bytes()
            except OSError:
                pass
            with open(logfile, "a", encoding="utf-8") as log_fh:
                proc = subprocess.Popen(
                    runner_argv,
                    stdout=log_fh,
                    stderr=log_fh,
                    start_new_session=True,
                    env=runner_env,
                    # The inherited fd keeps the session lock held for the
                    # whole run — no gap between our release and the
                    # runner's lifetime.
                    pass_fds=(session_lock_fd,),
                )
            # The session_id is generated here (not inside the publish)
            # so the ok-response can hand the SAME identity back to the
            # caller — the worker then pins its recovery-status polls to
            # it via --session.
            session_id = secrets.token_hex(8)
            if not _write_recovery_session(
                pid=proc.pid,
                argv=argv,
                runner_argv=runner_argv,
                source=source,
                destination=destination,
                mapfile=mapfile,
                logfile=logfile,
                phase=phase,
                tool=tool,
                session_id=session_id,
            ):
                try:
                    import signal as _signal
                    os.killpg(proc.pid, _signal.SIGKILL)  # supervisor + tool
                except Exception:
                    try:
                        os.kill(proc.pid, _signal.SIGKILL)
                    except Exception:
                        pass
                _wait_for_recovery_runner_exit(proc)
                _restore_recovery_session_files(
                    prev_session_raw, prev_pid_raw)
                return _emit({"ok": False, "error": "session_write_failed"}, 1)
            # Bounded ack: the runner's own marker wait is bounded, so a
            # slow publish can leave a descriptor for a runner that
            # already timed out and exited — answering ok would report a
            # session whose tool never ran (and whose exit_code never
            # comes).  On no-ack kill it (it may still be alive but
            # wedged) and roll the descriptor back, same as a failed
            # publish.  A runner that already recorded its exit_code is
            # "finished", NOT failed: rolling it back would destroy a
            # valid result (fast finish on a processed mapfile).
            runner_state = _wait_for_recovery_runner_ready(proc, logger)
            fail_details = "runner_not_ready"
            if runner_state == "ready":
                # Third handshake phase: the ack alone is not a release.
                # `go` is written only AFTER publish AND ack succeeded —
                # the runner execs the tool on this flag, never on
                # `runner_ready`, so a start the parent failed can never
                # leave a tool writing to the destination.
                if not _flag_recovery_session_field(
                        "go", True, pid=proc.pid,
                        session_id=session_id, logger=logger):
                    runner_state = "failed"
                    fail_details = "go_publish_failed"
                else:
                    # The runner's own `go` deadline may have expired in
                    # the ack→go window — it then records its terminal
                    # state (exit_code + go_timeout) itself.  A released
                    # but already-finished run is "finished", not a
                    # live ok.
                    try:
                        done = json.loads(
                            _RECOVERY_SESSION_FILE.read_text(
                                encoding="utf-8"))
                        if (done.get("pid") == proc.pid
                                and done.get("exit_code") is not None):
                            runner_state = "finished"
                    except Exception:
                        pass
            if runner_state == "failed":
                logger.error(
                    "recovery-start: runner pid=%d never confirmed the "
                    "session descriptor (dead or timed out)", proc.pid)
                # Tell the runner the start was refused BEFORE killing
                # it: a runner that won the ack race (set runner_ready
                # just after our last probe) is now polling `go` — seeing
                # `aborted` it exits without exec'ing the tool even if
                # the SIGKILL lands late.
                _flag_recovery_session_field(
                    "aborted", True, pid=proc.pid,
                    session_id=session_id, logger=logger)
                try:
                    os.killpg(proc.pid, signal.SIGKILL)  # supervisor + tool
                except Exception:
                    try:
                        os.kill(proc.pid, signal.SIGKILL)
                    except Exception:
                        pass
                # Reap BEFORE the rollback: restoring the previous
                # descriptor while the runner still tears down would let
                # its last writes land against the wrong session.
                _wait_for_recovery_runner_exit(proc)
                _restore_recovery_session_files(
                    prev_session_raw, prev_pid_raw)
                return _emit(
                    {"ok": False, "error": "start_failed",
                     "details": fail_details}, 1)
            # Publish committed — drop stale legacy shadows so they cannot
            # resurface once the primary descriptor is consumed.
            for stale in (_LEGACY_RECOVERY_SESSION_FILE,
                          _LEGACY_RECOVERY_PID_FILE):
                try:
                    stale.unlink(missing_ok=True)
                except OSError:
                    pass
            payload = {
                "ok": True,
                "pid": proc.pid,
                "session_id": session_id,
                "phase": phase,
                "profile": profile,
                "tool": tool,
                "argv": argv,
            }
            if runner_state == "finished":
                # The phase already completed inside the ack window; the
                # recorded exit_code stays in the descriptor for the
                # worker's next recovery-status to consume.
                payload["finished"] = True
                payload["note"] = "already_finished"
                try:
                    done = json.loads(
                        _RECOVERY_SESSION_FILE.read_text(encoding="utf-8"))
                    if done.get("pid") == proc.pid:
                        payload["exit_code"] = done.get("exit_code")
                        payload["finished_at"] = done.get("finished_at")
                except Exception:
                    pass
            return _emit(payload, 0)
        except FileNotFoundError:
            return _emit({"ok": False, "error": "tool_not_found", "details": tool}, 2)
        except Exception as exc:
            logger.error("recovery-start failed: %s", exc)
            return _emit({"ok": False, "error": "start_failed", "details": str(exc)}, 1)
    finally:
        # Never flock(LOCK_UN) here — that would drop the lock on the
        # whole open-file-description, including the runner's inherited
        # copy.  Closing our fd alone keeps the runner's half held.
        os.close(session_lock_fd)


def _cmd_recovery_pause(logger: logging.Logger) -> int:
    session = _read_recovery_session()
    # Bounded re-evaluation: a descriptor replaced mid-check restarts the
    # pass with the fresh one — never delete a descriptor we did not
    # inspect (see _reap_stale_recovery_session).
    for _attempt in range(3):
        if session is None:
            return _emit({"ok": False, "error": "no_running_recovery"}, 1)
        pid = int(session["pid"])
        if not _verify_recovery_session(session):
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "busy":
                return _emit({"ok": False, "error": "session_busy"}, 2)
            if outcome == "lock_failed":
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            if outcome == "changed":
                session = fresh
                continue
            if outcome == "finished":
                return _emit({
                    "ok": False, "error": "recovery_already_finished",
                    "pid": pid, "exit_code": fresh.get("exit_code")}, 1)
            logger.warning(
                "recovery-pause: stale session for pid=%d — aborting", pid)
            return _emit(
                {"ok": False, "error": "stale_recovery_session", "pid": pid}, 1)
        expected_tool = str(session.get("tool") or "ddrescue")
        if not _verify_recovery_pid(pid, expected_tool=expected_tool):
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "busy":
                return _emit({"ok": False, "error": "session_busy"}, 2)
            if outcome == "lock_failed":
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            if outcome == "changed":
                session = fresh
                continue
            if outcome == "finished":
                return _emit({
                    "ok": False, "error": "recovery_already_finished",
                    "pid": pid, "exit_code": fresh.get("exit_code")}, 1)
            logger.warning(
                "recovery-pause: pid=%d is not expected recovery tool "
                "(stale/reused) — aborting", pid)
            return _emit(
                {"ok": False, "error": "pid_not_ddrescue", "pid": pid}, 1)
        try:
            import signal as _signal
            os.kill(pid, _signal.SIGINT)
            logger.info("recovery-pause: sent SIGINT to pid=%d", pid)
            return _emit({"ok": True, "pid": pid, "action": "SIGINT"}, 0)
        except ProcessLookupError:
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "changed":
                session = fresh
                continue
            return _emit(
                {"ok": False, "error": "process_not_found", "pid": pid}, 1)
        except OSError as exc:
            return _emit(
                {"ok": False, "error": "signal_failed", "details": str(exc)}, 1)
    # The descriptor kept being replaced — report busy rather than guess.
    return _emit({"ok": False, "error": "session_busy"}, 2)


def _cmd_recovery_resume(
    source: str,
    destination: str,
    mapfile: str,
    logfile: str,
    phase: str,
    logger: logging.Logger,
    tool: str = "ddrescue",
    profile: str = "balanced",
    max_retries: int = -1,
    expected_source_serial: str | None = None,
    expected_source_model: str | None = None,
    expected_destination_serial: str | None = None,
    expected_destination_model: str | None = None,
    expected_source_state: str | None = None,
    expected_destination_state: str | None = None,
    expected_image_dev: int | None = None,
    expected_image_ino: int | None = None,
) -> int:
    # Resume = re-launch same command (tool resumes from mapfile if supported).
    return _cmd_recovery_start(
        source,
        destination,
        mapfile,
        logfile,
        phase,
        logger,
        tool=tool,
        profile=profile,
        max_retries=max_retries,
        expected_source_serial=expected_source_serial,
        expected_source_model=expected_source_model,
        expected_destination_serial=expected_destination_serial,
        expected_destination_model=expected_destination_model,
        expected_source_state=expected_source_state,
        expected_destination_state=expected_destination_state,
        expected_image_dev=expected_image_dev,
        expected_image_ino=expected_image_ino,
    )


def _cmd_recovery_stop(logger: logging.Logger) -> int:
    session = _read_recovery_session()
    # Same bounded re-evaluation as pause/status: cleanup only removes a
    # descriptor re-confirmed as ours under the session lock.
    for _attempt in range(3):
        if session is None:
            return _emit({"ok": True, "note": "no_running_recovery"}, 0)
        pid = int(session["pid"])
        if not _verify_recovery_session(session):
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "busy":
                return _emit({"ok": False, "error": "session_busy"}, 2)
            if outcome == "lock_failed":
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            if outcome == "changed":
                session = fresh
                continue
            if outcome == "finished":
                return _emit({
                    "ok": True, "note": "already_finished", "pid": pid,
                    "exit_code": fresh.get("exit_code")}, 0)
            logger.warning(
                "recovery-stop: stale session for pid=%d — cleared", pid)
            return _emit(
                {"ok": True, "note": "stale_recovery_session_cleared",
                 "pid": pid}, 0)
        expected_tool = str(session.get("tool") or "ddrescue")
        if not _verify_recovery_pid(pid, expected_tool=expected_tool):
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "busy":
                return _emit({"ok": False, "error": "session_busy"}, 2)
            if outcome == "lock_failed":
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            if outcome == "changed":
                session = fresh
                continue
            if outcome == "finished":
                return _emit({
                    "ok": True, "note": "already_finished", "pid": pid,
                    "exit_code": fresh.get("exit_code")}, 0)
            logger.warning(
                "recovery-stop: pid=%d is not expected recovery tool "
                "(stale/reused) — clearing PID file", pid)
            return _emit(
                {"ok": True, "note": "pid_not_ddrescue_cleared",
                 "pid": pid}, 0)
        try:
            import signal as _signal
            # Graceful: SIGINT first
            os.kill(pid, _signal.SIGINT)
            logger.info("recovery-stop: sent SIGINT to pid=%d", pid)
            # Wait up to 10s for graceful exit
            for _ in range(20):
                import time as _time
                _time.sleep(0.5)
                try:
                    os.kill(pid, 0)  # check if alive
                except ProcessLookupError:
                    _reap_stale_recovery_session(session)
                    return _emit(
                        {"ok": True, "pid": pid, "action": "graceful_stop"}, 0)
            # Force kill the whole process group: the tracked pid is the
            # supervisor (own session → pgid == pid); SIGKILL to it alone
            # would orphan the recovery tool, leaving a writer on the
            # destination.
            try:
                os.killpg(pid, _signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                try:
                    os.kill(pid, _signal.SIGKILL)
                except ProcessLookupError:
                    pass
            _reap_stale_recovery_session(session)
            logger.warning("recovery-stop: SIGKILL sent to pgid=%d", pid)
            return _emit({"ok": True, "pid": pid, "action": "force_kill"}, 0)
        except ProcessLookupError:
            _reap_stale_recovery_session(session)
            return _emit({"ok": True, "note": "process_already_gone"}, 0)
        except OSError as exc:
            return _emit(
                {"ok": False, "error": "stop_failed", "details": str(exc)}, 1)
    return _emit({"ok": False, "error": "session_busy"}, 2)


def _cmd_recovery_status(
    logger: logging.Logger,
    expected_session_id: str | None = None,
) -> int:
    session = _read_recovery_session()
    # The expected session identity is pinned for the WHOLE request: with
    # --session the caller names the session recovery-start handed it;
    # without it, the descriptor of the first read is the expectation.
    # A descriptor replaced mid-check belongs to a DIFFERENT session —
    # re-evaluating it here would consume/report another run's exit_code
    # to this requester (an A-failure surfacing as B's success), so any
    # mismatch answers "session_changed" and leaves that descriptor
    # untouched for its own owner.  Bounded loop remains for the
    # same-session "finished" re-check only.
    if expected_session_id is not None:
        expected_identity: tuple | None = ("id", expected_session_id)
    else:
        expected_identity = _recovery_session_identity(session)

    def _mismatch(desc: dict | None) -> bool:
        return (
            expected_identity is not None
            and _recovery_session_identity(desc) != expected_identity
        )

    def _session_changed() -> int:
        logger.warning(
            "recovery-status: descriptor belongs to another session "
            "(expected %r) — not consuming it", expected_session_id)
        return _emit({"ok": False, "error": "session_changed"}, 2)

    for _attempt in range(3):
        if session is None:
            return _emit({"ok": True, "running": False}, 0)
        if _mismatch(session):
            return _session_changed()
        pid = int(session["pid"])

        # A recorded terminal result outranks live-PID checks: the
        # supervisor writes exit_code into the session BEFORE it exits, so
        # a finished run must never be cleared as "stale" without
        # reporting the real outcome.
        exit_code = session.get("exit_code")
        if exit_code is not None:
            # ...but the supervisor publishes that result BEFORE releasing
            # the session lock (the lock covers the whole run).  In that
            # window a new start still gets session_busy — reporting
            # "finished" now would send the next phase straight into the
            # busy window.  Consume the result only once ownership is
            # actually free; while the lock is held the run is still
            # finishing → report running.
            probe_fd, probe_err = _try_recovery_session_lock()
            if probe_fd is None:
                if probe_err == "session_busy":
                    return _emit({
                        "ok": True,
                        "running": True,
                        "pid": pid,
                        "note": "finishing",
                    }, 0)
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            try:
                # Re-read under the held lock: a concurrent status may
                # have consumed the descriptor since our first read —
                # and a whole new session may have been published and
                # finished in between.  Consume a result ONLY when the
                # re-read descriptor is still the session pinned at
                # entry: a replacement is a FOREIGN session whose result
                # belongs to its own owner — answer session_changed
                # instead of consuming it.
                fresh = _read_recovery_session()
                if fresh is None:
                    return _emit({"ok": True, "running": False}, 0)
                if _mismatch(fresh):
                    return _session_changed()
                if fresh.get("exit_code") is None:
                    # Same descriptor but the recorded result vanished —
                    # re-evaluate rather than guess.
                    session = fresh
                    continue
                _clear_recovery_session()
                logger.info(
                    "recovery-status: recorded exit_code=%s — "
                    "reporting finished", fresh.get("exit_code"))
                return _emit({
                    "ok": True,
                    "running": False,
                    "note": "finished",
                    "exit_code": fresh.get("exit_code"),
                    "finished_at": fresh.get("finished_at"),
                }, 0)
            finally:
                _release_recovery_session_lock(probe_fd)

        if not _verify_recovery_session(session):
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "busy":
                # Session is owned (live run or publish in progress) — the
                # descriptor may already have been replaced; never clear
                # and never claim "not running".
                return _emit(
                    {"ok": True, "running": True, "note": "session_busy"}, 0)
            if outcome == "lock_failed":
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            if outcome == "changed":
                return _session_changed()
            if outcome == "finished":
                session = fresh
                continue
            logger.info(
                "recovery-status: stale session for pid=%d — reporting "
                "not running", pid)
            return _emit(
                {"ok": True, "running": False,
                 "note": "stale_recovery_session"}, 0)
        expected_tool = str(session.get("tool") or "ddrescue")
        if not _verify_recovery_pid(pid, expected_tool=expected_tool):
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "busy":
                return _emit(
                    {"ok": True, "running": True, "note": "session_busy"}, 0)
            if outcome == "lock_failed":
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            if outcome == "changed":
                return _session_changed()
            if outcome == "finished":
                session = fresh
                continue
            logger.info(
                "recovery-status: pid=%d is not expected recovery tool "
                "(stale/reused) — reporting not running", pid)
            return _emit(
                {"ok": True, "running": False, "note": "pid_not_ddrescue"}, 0)
        try:
            os.kill(pid, 0)
            return _emit({"ok": True, "running": True, "pid": pid}, 0)
        except ProcessLookupError:
            outcome, fresh = _reap_stale_recovery_session(session)
            if outcome == "busy":
                return _emit(
                    {"ok": True, "running": True, "note": "session_busy"}, 0)
            if outcome == "lock_failed":
                return _emit({"ok": False, "error": "lock_failed"}, 1)
            if outcome == "changed":
                return _session_changed()
            if outcome == "finished":
                session = fresh
                continue
            return _emit(
                {"ok": True, "running": False, "note": "pid_stale"}, 0)
        except OSError as exc:
            return _emit({"ok": False, "error": str(exc)}, 1)
    # The descriptor kept being replaced — report busy rather than guess.
    return _emit({"ok": True, "running": True, "note": "session_busy"}, 0)


def _cmd_recovery_process_check(logger: logging.Logger) -> int:
    """Read-only liveness probe for the recovery process.

    Unlike recovery-status this NEVER mutates the session file and never
    consumes a recorded exit_code — safe to call from unrelated flows
    (e.g. the disk-reset busy gate) without breaking the recovery worker.

    confirmed=True means "definitely not running": no session at all, or
    the supervisor recorded its exit_code.  A session whose pid is dead
    WITHOUT a recorded exit_code is unconfirmed — the recovery tool may
    have been orphaned and could still hold the destination open.
    """
    session = _read_recovery_session()
    if session is None:
        if _RECOVERY_SESSION_FILE.exists():
            # Файл есть, но не прочитался — завершение не подтверждаем.
            logger.warning(
                "recovery-process-check: session file present but unparsable")
            return _emit({"ok": True, "running": False, "confirmed": False,
                          "note": "corrupt_session"}, 0)
        return _emit({"ok": True, "running": False, "confirmed": True,
                      "note": "no_session"}, 0)
    if session.get("exit_code") is not None:
        logger.info("recovery-process-check: exit_code recorded — finished")
        return _emit({"ok": True, "running": False, "confirmed": True,
                      "note": "finished"}, 0)
    try:
        pid = int(session["pid"])
    except (KeyError, TypeError, ValueError):
        logger.warning("recovery-process-check: malformed session — unconfirmed")
        return _emit({"ok": True, "running": False, "confirmed": False,
                      "note": "unconfirmed"}, 0)
    if _verify_recovery_session(session):
        return _emit({"ok": True, "running": True, "confirmed": True,
                      "pid": pid}, 0)
    logger.warning(
        "recovery-process-check: pid=%d dead/unverifiable without exit_code "
        "— unconfirmed termination", pid)
    return _emit({"ok": True, "running": False, "confirmed": False,
                  "note": "unconfirmed", "pid": pid}, 0)


def _record_recovery_exit_code(
    rc: int, logger: logging.Logger, error: str | None = None
) -> None:
    """Write exit_code into the recovery session file for recovery-status.

    The session file may be written slightly after this supervisor starts
    — retry briefly so a finished run is never mistaken for a vanished
    process.
    """
    import time as _time
    for _attempt in range(20):
        # Serialize the read-modify-write against recovery-start's
        # concurrent `go`/`aborted` publish — without the descriptor
        # lock the parent's stale snapshot can clobber this terminal
        # result (go written over exit_code → reported as a live run).
        lock_fd = _recovery_descriptor_lock()
        try:
            sf = _RECOVERY_SESSION_FILE
            data = json.loads(sf.read_text(encoding="utf-8"))
            if data.get("pid") != os.getpid():
                # The descriptor belongs to another (newer) session —
                # recording our rc into it would corrupt its status.
                logger.error(
                    "recovery-run: session file describes pid=%s, this pid=%s "
                    "— exit code not recorded",
                    data.get("pid"), os.getpid())
                break
            data["exit_code"] = rc
            if error:
                data["error"] = error
            data["finished_at"] = datetime.now(timezone.utc).isoformat()
            _atomic_replace_json(sf, data)
            break
        except FileNotFoundError:
            pass  # descriptor not published yet — retry once unlocked
        except Exception as exc:
            logger.error("recovery-run: failed to record exit code: %s", exc)
            break
        finally:
            _release_recovery_descriptor_lock(lock_fd)
        _time.sleep(0.5)


def _recovery_inherited_session_lock_fd() -> Optional[int]:
    """Fd of the session lock inherited from recovery-start, if any.

    recovery-start flocks the session lock and passes the fd to the
    spawned runner via pass_fds, so the lock stays held for the whole run
    without a re-acquire gap.  The env var only names a candidate fd —
    it must fstat() to the same file as the real session lock, so a forged
    value cannot fake ownership.
    """
    raw = os.environ.get(_SESSION_LOCK_ENV)
    if raw is None:
        return None
    try:
        fd = int(raw)
        got = os.fstat(fd)
        want = os.stat(_recovery_session_lock_path())
    except (ValueError, OSError):
        return None
    if (got.st_dev, got.st_ino) != (want.st_dev, want.st_ino):
        return None
    return fd


def _wait_for_recovery_session_marker(
    logger: logging.Logger, timeout: float | None = None
) -> bool:
    """Wait until the session file describes THIS runner's pid.

    recovery-start publishes the runner descriptor right after Popen;
    the runner must not exec the tool before that atomic replace lands —
    otherwise a fast-finished run calls _record_recovery_exit_code()
    while the file still names the previous session and the real
    exit_code is lost forever (status then reports an "unknown failure"
    even for a successful copy).

    Bounded wait: a parent that died between Popen and publish never
    writes the marker — refuse rather than run the destination write
    with no way to report the outcome.
    """
    import time as _time
    if timeout is None:
        timeout = _RECOVERY_RUNNER_START_TIMEOUT
    deadline = _time.monotonic() + timeout
    while _time.monotonic() < deadline:
        try:
            data = json.loads(
                _RECOVERY_SESSION_FILE.read_text(encoding="utf-8"))
            if data.get("pid") == os.getpid():
                return True
        except Exception:
            pass  # absent/mid-publish descriptor — keep waiting
        _time.sleep(0.1)
    logger.error(
        "recovery-run: session descriptor for pid=%d never appeared — "
        "refusing to run", os.getpid())
    return False


def _mark_recovery_runner_ready(logger: logging.Logger) -> bool:
    """Ack the start handshake: flip `runner_ready` in OUR descriptor.

    recovery-start bounds its own wait on this flag after publishing —
    a runner that never confirms must surface as a failed start (and
    get its descriptor rolled back), not an ok for a dead run.  Same
    pid guard as _record_recovery_exit_code: a descriptor that already
    names another session is never touched.
    """
    for _attempt in range(20):
        # Same descriptor RMW lock as the terminal write — the parent's
        # `aborted`/`go` publish must not clobber this ack (and vice
        # versa).
        lock_fd = _recovery_descriptor_lock()
        try:
            data = json.loads(
                _RECOVERY_SESSION_FILE.read_text(encoding="utf-8"))
            if data.get("pid") != os.getpid():
                logger.error(
                    "recovery-run: session descriptor names pid=%s, this "
                    "pid=%s — no ready ack", data.get("pid"), os.getpid())
                return False
            if data.get("aborted"):
                # Parent already refused the start — acking now would
                # only be clobbered by the rollback anyway.
                logger.error(
                    "recovery-run: start already aborted — no ready ack")
                return False
            data["runner_ready"] = True
            data["runner_ready_at"] = (
                datetime.now(timezone.utc).isoformat())
            _atomic_replace_json(_RECOVERY_SESSION_FILE, data)
            return True
        except FileNotFoundError:
            pass  # descriptor not published yet — retry once unlocked
        except Exception as exc:
            logger.error(
                "recovery-run: failed to mark runner_ready: %s", exc)
            return False
        finally:
            _release_recovery_descriptor_lock(lock_fd)
        time.sleep(0.1)
    logger.error(
        "recovery-run: session descriptor vanished — no ready ack")
    return False


def _wait_for_recovery_runner_ready(
    proc: subprocess.Popen,
    logger: logging.Logger,
    timeout: float | None = None,
) -> str:
    """Bounded ack-wait on the spawned runner's `runner_ready` flag.

    The runner's own marker wait is bounded
    (_RECOVERY_RUNNER_START_TIMEOUT): a slow publish can leave us
    holding a descriptor for a runner that already gave up and died —
    answering ok would report a session whose tool never ran.

    Returns:
      "ready"    — runner_ready acked in OUR descriptor
      "finished" — the runner already recorded its exit_code: a fast
                   successful finish (repeat run on a processed mapfile)
                   is a VALID result, not a failed start — the descriptor
                   must stay published for recovery-status to consume
      "failed"   — runner died or timed out without ack/result

    The descriptor is re-read BEFORE each poll(): a runner that wrote
    runner_ready + exit_code and exited between our checks must not be
    reported as a dead start.  On observed death the descriptor is
    re-read once more to close the remaining read↔poll race.

    A `runner_ready` flag is only a valid ack while the runner is
    ALIVE: it may have acked, exhausted its own `go` deadline and
    exited before we ever looked — a `go` released now would have no
    reader and the ok-response would report a run that never started.
    A stale ack with no recorded result is "failed", not "ready".
    """
    if timeout is None:
        timeout = _RECOVERY_RUNNER_ACK_TIMEOUT
    deadline = time.monotonic() + timeout

    def _probe() -> str | None:
        """State of OUR descriptor: "ready" | "finished" | None."""
        try:
            data = json.loads(
                _RECOVERY_SESSION_FILE.read_text(encoding="utf-8"))
        except Exception:
            return None  # absent/mid-publish descriptor — keep waiting
        if data.get("pid") != proc.pid:
            return None
        if data.get("exit_code") is not None:
            return "finished"
        if data.get("runner_ready"):
            return "ready"
        return None

    def _outcome() -> str | None:
        """_probe() plus the stale-ack liveness guard."""
        outcome = _probe()
        if outcome != "ready":
            return outcome
        if proc.poll() is None:
            return "ready"
        # Acked but already dead — re-read once for a just-landed
        # exit_code, then report the start as failed.
        return "finished" if _probe() == "finished" else "failed"

    while time.monotonic() < deadline:
        outcome = _outcome()
        if outcome is not None:
            return outcome
        if proc.poll() is not None:
            return _outcome() or "failed"
        time.sleep(0.1)
    return _outcome() or "failed"


def _flag_recovery_session_field(
    field: str,
    value,
    *,
    pid: int,
    session_id: str | None = None,
    logger: logging.Logger | None = None,
) -> bool:
    """Atomically set `field` in OUR published recovery descriptor.

    Read-modify-write under the descriptor RMW lock, guarded by pid
    (plus session_id when the caller holds it) — a descriptor already
    rolled back or replaced by another session is never touched.  The
    re-read happens INSIDE the lock: the runner may have recorded its
    terminal state (go_timeout) since the caller last looked — writing
    a stale snapshot here would clobber the real exit_code and report
    a never-started run as live.  `go` on an already-terminal
    descriptor is not published at all; the caller's post-publish
    re-read then reports the run as finished.  Used by recovery-start
    for the third handshake phase (`go`) and the refusal marker
    (`aborted`).
    """
    lock_fd = _recovery_descriptor_lock()
    try:
        data = json.loads(
            _RECOVERY_SESSION_FILE.read_text(encoding="utf-8"))
        if data.get("pid") != pid:
            return False
        if session_id is not None and data.get("session_id") != session_id:
            return False
        if field == "go" and value and data.get("exit_code") is not None:
            # The runner's go-deadline won the race — its terminal
            # result is already recorded and there is no reader left
            # for `go`.  Report the publish as done WITHOUT writing:
            # the parent's re-read sees exit_code and answers
            # already_finished, and the result survives intact.
            return True
        data[field] = value
        _atomic_replace_json(_RECOVERY_SESSION_FILE, data)
        return True
    except Exception as exc:
        if logger is not None:
            logger.error(
                "recovery-start: failed to set %s on pid=%d: %s",
                field, pid, exc)
        return False
    finally:
        _release_recovery_descriptor_lock(lock_fd)


def _wait_for_recovery_runner_exit(
    proc: subprocess.Popen, timeout: float | None = None
) -> None:
    """Bounded reap of a killed runner before descriptor rollback.

    SIGKILL delivery is immediate but teardown is not — rolling the
    descriptor back while the runner still exits would let its last
    writes (or a spawned tool's) outlive the rollback.
    """
    if timeout is None:
        timeout = _RECOVERY_RUNNER_REAP_TIMEOUT
    try:
        proc.wait(timeout=timeout)
    except Exception:
        pass  # TimeoutExpired or a wedged process — bounded either way


def _wait_for_recovery_go(
    logger: logging.Logger, timeout: float | None = None
) -> str:
    """Third handshake phase (runner side): wait for the parent's
    explicit release flag in OUR descriptor.

    `runner_ready` is only an ack — a parent whose ack-wait expired
    decides "failed" and kills the process group.  Exec'ing the tool on
    the ack alone would let a doomed runner start writing to the
    destination before the SIGKILL lands.

    Returns:
      "go"      — parent released the run (`go: true` in OUR descriptor)
      "aborted" — parent marked the start `aborted`, or our descriptor
                  was rolled back / replaced
      "timeout" — neither flag inside the bounded wait
    """
    if timeout is None:
        timeout = _RECOVERY_RUNNER_GO_TIMEOUT
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            data = json.loads(
                _RECOVERY_SESSION_FILE.read_text(encoding="utf-8"))
            if data.get("pid") != os.getpid():
                # Rolled back or replaced — the start was refused.
                logger.error(
                    "recovery-run: descriptor now names pid=%s, this "
                    "pid=%s — start was rolled back, refusing",
                    data.get("pid"), os.getpid())
                return "aborted"
            if data.get("aborted"):
                logger.error(
                    "recovery-run: parent aborted the start — "
                    "not exec'ing the tool")
                return "aborted"
            if data.get("go"):
                return "go"
        except FileNotFoundError:
            # Our descriptor vanished after the marker check — that is
            # the parent's rollback, i.e. a refused start.
            logger.error(
                "recovery-run: descriptor vanished — start was "
                "rolled back, refusing")
            return "aborted"
        except Exception:
            pass  # mid-write descriptor — keep waiting
        time.sleep(0.1)
    logger.error(
        "recovery-run: no go flag within %.1fs — refusing to run",
        timeout)
    return "timeout"


def _cmd_recovery_run(
    tool: str,
    source: str,
    destination: str,
    mapfile: str,
    phase: str,
    profile: str,
    max_retries: int,
    logger: logging.Logger,
    expected_source_serial: str | None = None,
    expected_source_model: str | None = None,
    expected_destination_serial: str | None = None,
    expected_destination_model: str | None = None,
    expected_source_state: str | None = None,
    expected_destination_state: str | None = None,
    expected_image_dev: int | None = None,
    expected_image_ino: int | None = None,
) -> int:
    """Internal supervisor: run the recovery tool and record its exit code.

    Spawned detached by `recovery-start`. Re-validates every parameter and
    rebuilds the argv itself — this subcommand is reachable via pkexec, so
    it must never execute caller-supplied paths or free-form arguments.
    Forwards SIGINT/SIGTERM to the child so pause/stop still reach the
    tool, then writes `exit_code` into the session JSON for
    `recovery-status` to report.
    """
    if tool not in _RECOVERY_TOOL_ALLOWLIST:
        logger.error("recovery-run: tool %r not in allowlist", tool)
        return 2
    if phase not in PHASE_FLAGS:
        logger.error("recovery-run: invalid phase %r", phase)
        return 2
    if profile not in _RECOVERY_PROFILE_ALLOWLIST:
        logger.error("recovery-run: invalid profile %r", profile)
        return 2
    if not _validate_device(source):
        logger.error("recovery-run: invalid source %r", source)
        return 2
    dst_ok, dst_err = _validate_destination(destination)
    if not dst_ok:
        logger.error("recovery-run: invalid destination: %s", dst_err)
        return 2
    # Same path rules as recovery-start: the mapfile must stay inside the
    # allowed dirs — otherwise a direct pkexec call could write anywhere.
    map_ok, map_err = _validate_path(mapfile, "mapfile")
    if not map_ok:
        logger.error("recovery-run: invalid mapfile: %s", map_err)
        return 2
    # Образ-назначение: пин открытым дескриптором до самого спауна —
    # ddrescue получит /proc/self/fd/N, поэтому подмена пути между нашей
    # проверкой и его open() невозможна: он откроет ТОТ ЖЕ inode.
    # Раньше ino сверялся и закрывался до handshake — в окне файл могли
    # заменить, и «спасённые» диапазоны попадали в чужой образ.
    img_fd: int | None = None
    if not destination.startswith("/dev/"):
        try:
            # O_NOFOLLOW: назначение-симлинк не должен дать root-запись
            # (и fchown) в посторонний файл — открываем только настоящий
            # файл образа.
            img_fd = os.open(
                destination,
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError as exc:
            logger.error(
                "recovery-run: cannot open image %s: %s — refusing",
                destination, exc)
            return 2
        fst = os.fstat(img_fd)
        if not stat.S_ISREG(fst.st_mode):
            logger.error(
                "recovery-run: destination %s is not a regular file — "
                "refusing", destination)
            os.close(img_fd)
            return 2
        # Стабильная идентичность ФС: st_dev меняется при
        # перемонтировании/перезагрузке — uuid раздела остаётся.
        fs_fsid = _fs_uuid_of_fd(img_fd)
        existing = _read_image_identity_marker(mapfile)
        # На btrfs у subvolume свой inode-space при общем uuid ФС:
        # ФС+inode без пути не доказывают тот же файл — путь обязателен.
        fsid_confirms = bool(
            existing is not None
            and existing.get("destination") == destination
            and existing.get("dest_ino") == fst.st_ino
            and existing.get("dest_fsid") is not None
            and existing["dest_fsid"] == fs_fsid)
        if expected_image_ino is not None or expected_image_dev is not None:
            # Идентичность против ОТКРЫТОГО файла: запись сессии связана
            # с конкретным образом — подмена файлом той же длины сольёт
            # чужие «спасённые» диапазоны в мусор.
            mismatched = (
                (expected_image_ino is not None
                 and fst.st_ino != expected_image_ino)
                or (expected_image_dev is not None
                    and fst.st_dev != expected_image_dev
                    # dev-расхождение после перемонтирования — не отказ,
                    # если метка подтверждает ту же ФС+inode.
                    and not fsid_confirms))
            if mismatched:
                logger.error(
                    "recovery-run: image %s identity mismatch "
                    "(dev=%s ino=%s, expected dev=%s ino=%s) — refusing",
                    destination, fst.st_dev, fst.st_ino,
                    expected_image_dev, expected_image_ino)
                os.close(img_fd)
                return 2
        # Метка прошлого прогона на это же назначение обязана совпасть:
        # новый прогон с чужим образом сольёт его «спасённые» диапазоны
        # в мусор и перезапишет саму метку — отказ ДО записи метки.
        if (existing
                and existing.get("destination") == destination
                and existing.get("dest_ino") is not None):
            exp_fsid = existing.get("dest_fsid")
            fsid_ok = exp_fsid is None or fs_fsid == exp_fsid
            # dev обязателен только для меток без fsid (старые прогоны):
            # с uuid раздела достаточно ФС+inode.
            dev_ok = (
                fsid_confirms
                or existing.get("dest_dev") is None
                or fst.st_dev == existing["dest_dev"])
            if (fst.st_ino != existing["dest_ino"]
                    or not fsid_ok or not dev_ok):
                logger.error(
                    "recovery-run: image %s no longer matches its identity "
                    "marker (replaced between phases?) — refusing",
                    destination)
                os.close(img_fd)
                return 2
        # Образ проверен и принят — только теперь побочные эффекты.
        # Файл создаётся от root (0600): возвращаем владение инициатору
        # pkexec/sudo-вызова, иначе результат нечитаем для пользователя.
        # Best-effort: не мешаем самому прогону.
        invoker = _invoker_uid_gid()
        if invoker is not None and fst.st_uid != invoker[0]:
            try:
                os.fchown(img_fd, invoker[0], invoker[1])
            except OSError as exc:
                logger.warning(
                    "recovery-run: cannot chown image to invoker: %s", exc)
        # Долговременная метка идентичности — сразу после открытия, до
        # первой записи ddrescue: крэш первого прогона оставляет её для
        # будущего resume (стартовой записи UI ino ещё не было).
        _write_image_identity_marker(
            mapfile, fst.st_dev, fst.st_ino, destination, logger,
            fsid=fs_fsid)
        # Resume-гарда: есть mapfile ⇒ ddrescue пропустит «спасённые»
        # диапазоны. Образ обязан существовать и не быть урезанным —
        # иначе недостающие диапазоны останутся нулями в «готовом» файле.
        if Path(mapfile).exists():
            max_end = _mapfile_max_rescued_end(mapfile)
            if max_end is None:
                logger.error(
                    "recovery-run: mapfile %s unreadable — refusing",
                    mapfile)
                os.close(img_fd)
                return 2
            if fst.st_size < max_end:
                logger.error(
                    "recovery-run: image %s ends at %s but mapfile marks "
                    "ranges up to %s rescued — refusing",
                    destination, fst.st_size, max_end)
                os.close(img_fd)
                return 2
    try:
        max_retries = int(max_retries)
    except (TypeError, ValueError):
        max_retries = -1
    max_retries = max(RECOVERY_MAX_RETRIES_AUTO,
                      min(int(RECOVERY_MAX_RETRIES_MAX), max_retries))

    # Identity guard: the same check recovery-start/resume ran — a direct
    # pkexec call must not bypass it, and the disk could have been swapped
    # between the start check and this spawn.
    for role, dev, serial, model, state in (
        ("source", source, expected_source_serial,
         expected_source_model, expected_source_state),
        ("destination", destination, expected_destination_serial,
         expected_destination_model, expected_destination_state),
    ):
        ok_id, err_id, _actual = _verify_expected_device_identity(
            dev, role=role, serial=serial, model=model, state=state)
        if not ok_id:
            logger.error("recovery-run: %s on %s — refused", err_id, dev)
            return 2

    argv = _build_ddrescue_argv(
        profile, phase, source, destination, mapfile, max_retries=max_retries
    )
    if img_fd is not None:
        # Назначение — открытый и проверенный дескриптор: /proc/self/fd
        # резолвится в ребёнке (fd наследуется через pass_fds) — подмена
        # пути между нашей проверкой и open() ddrescue исключена.
        argv[-2] = f"/proc/self/fd/{img_fd}"

    # Exclusive ownership of the recovery session for the WHOLE run:
    # spawned by recovery-start we inherit an already-flocked fd, so the
    # lock has been held continuously since the start.  A direct pkexec
    # call must acquire it itself — held by a foreign run means another
    # session is active: refuse BEFORE touching the shared session file
    # instead of clobbering its exit_code.
    session_lock_fd = _recovery_inherited_session_lock_fd()
    spawned_by_start = session_lock_fd is not None
    if session_lock_fd is None:
        try:
            _ensure_recovery_dir()
            session_lock_fd = os.open(
                _recovery_session_lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError as exc:
            logger.error("recovery-run: cannot open session lock: %s", exc)
            return 2
        try:
            fcntl.flock(session_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.error(
                "recovery-run: session lock held — another session active, refusing")
            os.close(session_lock_fd)
            return 2
    try:
        # Start handshake: spawned by recovery-start, our descriptor is
        # published right after spawn — wait for it BEFORE touching op
        # locks or exec'ing the tool, so a fast finish can always record
        # its real exit_code into OUR descriptor (never the previous one).
        if spawned_by_start:
            if not _wait_for_recovery_session_marker(logger):
                return 2
            # Ack back to recovery-start BEFORE touching op locks or
            # exec'ing the tool: the parent bounds its own wait on this
            # flag — a run that can't confirm is reported as a failed
            # start (and its descriptor rolled back), so going ahead
            # anyway would only get us killed mid-write later.
            if not _mark_recovery_runner_ready(logger):
                return 2
            # Third handshake phase: the ack is not a release.  Wait for
            # the parent's explicit `go` — on an ack-deadline race the
            # parent decides "failed" and kills the process group, so a
            # runner must exit here (without the tool ever starting)
            # rather than be killed mid-write on the destination.
            go_state = _wait_for_recovery_go(logger)
            if go_state != "go":
                if go_state == "timeout":
                    # Record the terminal state into OUR descriptor: a
                    # delayed parent still inside its ack-wait must see
                    # a finished run (not a stale runner_ready ack) —
                    # otherwise it releases `go` to no reader and
                    # answers ok for a tool that never started.  On
                    # "aborted" the descriptor is being rolled back —
                    # leave it to the parent's restore.
                    _record_recovery_exit_code(
                        2, logger, error="go_timeout")
                return 2
        # Shared per-device op locks (same mechanism as surface-scan/remap/
        # badblocks) on every disk the copy touches, held for the WHOLE child
        # run: a concurrent badblocks pattern write or sector remap must see
        # this disk as busy — and we refuse while another op owns it.
        op_fds: list[int] = []
        op_err: str | None = None
        for dev in _recovery_op_devices(source, destination):
            fd, op_err = _try_device_op_lock(dev)
            if fd is None:
                logger.error(
                    "recovery-run: %s on %s — refusing", op_err, dev)
                break
            op_fds.append(fd)
        if op_err is not None:
            for fd in op_fds:
                _release_device_op_lock(fd)
            _record_recovery_exit_code(2, logger, error=op_err)
            return 2
        try:
            # Final identity re-check AFTER the handshake waits and op
            # locks: the marker→ready→go window is long enough for udev
            # to reassign a /dev/sdX node to a different disk, and op
            # locks do not stop a hotplug swap — refuse here rather than
            # apply the mapfile to a substituted device.
            for role, dev, serial, model, state in (
                ("source", source, expected_source_serial,
                 expected_source_model, expected_source_state),
                ("destination", destination, expected_destination_serial,
                 expected_destination_model, expected_destination_state),
            ):
                ok_id, err_id, _actual = _verify_expected_device_identity(
                    dev, role=role, serial=serial, model=model, state=state)
                if not ok_id:
                    logger.error(
                        "recovery-run: %s on %s after handshake — refused",
                        err_id, dev)
                    _record_recovery_exit_code(2, logger, error=err_id)
                    return 2
            # Обработчики ДО spawn: отмена в окне между Popen и установкой
            # обработчика убивала бы supervisor'а — op-lock'и отпускались,
            # а ddrescue продолжал запись без присмотра.
            import signal as _signal

            child_holder: dict = {"proc": None, "pending": None}

            def _forward(signum, _frame):
                child_holder["pending"] = signum
                proc = child_holder["proc"]
                if proc is not None:
                    try:
                        proc.send_signal(signum)
                    except Exception:
                        pass

            prev_int = _signal.signal(_signal.SIGINT, _forward)
            prev_term = _signal.signal(_signal.SIGTERM, _forward)

            # Локи сессии и дисков — тоже наследством: при смерти
            # супервизора живой ddrescue продолжает удерживать их до
            # своего выхода (open file description переживает владельца).
            inherit = [session_lock_fd, *op_fds]
            if img_fd is not None:
                inherit.append(img_fd)
            child = subprocess.Popen(argv, pass_fds=tuple(inherit))
            child_holder["proc"] = child
            if img_fd is not None:
                os.close(img_fd)
                img_fd = None
            # Отмена, пришедшая в окне spawn: сигнал записан выше —
            # доставляем ребёнку сразу после биндинга.
            if child_holder["pending"] is not None:
                try:
                    child.send_signal(child_holder["pending"])
                except Exception:
                    pass

            try:
                rc = child.wait()
            finally:
                _signal.signal(_signal.SIGINT, prev_int)
                _signal.signal(_signal.SIGTERM, prev_term)
        finally:
            for fd in op_fds:
                _release_device_op_lock(fd)

        # Record the real exit code while we still own the session — a new
        # start can only swap the session file after this lock drops.
        # The session file may be written slightly after this supervisor
        # starts — retry briefly.
        _record_recovery_exit_code(rc, logger)
        return int(rc)
    finally:
        os.close(session_lock_fd)


# ---------------------------------------------------------------------------
# SMART self-test commands (non-destructive diagnostics only)
# ---------------------------------------------------------------------------

_SELFTEST_TYPE_ALLOWLIST = {"short", "long", "conveyance"}
_APM_MIN = 1
_APM_MAX = 254
_SPINDOWN_MIN = 0
_SPINDOWN_MAX = 255


def _selftest_target(device: str) -> list:
    """Аргументы устройства для самотеста.

    NVMe: журнал самотестов часть дисков отдаёт только по общему NSID, а по
    номеру раздела отвечает Invalid Field (smartmontools #1741, до 7.5).
    """
    if re.fullmatch(r"/dev/nvme\d+n\d+", device):
        return ["-d", "nvme,0xffffffff", device]
    return _smart_target(device)


def _cmd_smartctl_selftest(device: str, test_type: str, logger: logging.Logger) -> int:
    """Start a SMART self-test via smartctl -t <type> <device>.

    Only non-destructive test types are allowed (short/long/conveyance).
    Never writes user data.
    """
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if test_type not in _SELFTEST_TYPE_ALLOWLIST:
        return _emit({"ok": False, "error": "invalid_test_type", "details": test_type}, 2)

    logger.info("smartctl-selftest device=%s type=%s uid=%s", device, test_type, os.getuid())
    try:
        proc = subprocess.run(
            ["smartctl", "-t", test_type, *_selftest_target(device)],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "smartctl_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        logger.exception("smartctl-selftest execution failed")
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    # smartctl exit codes: 0 = ok, non-zero may still mean test started
    started = (
        "has begun" in stdout.lower()
        or "started" in stdout.lower()
        or proc.returncode == 0
    )
    logger.info(
        "smartctl-selftest result: rc=%d started=%s stdout=%s",
        proc.returncode, started, stdout[:200],
    )
    return _emit({
        "ok": started,
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "error": None if started else "selftest_start_failed",
    }, 0 if started else 1)


def _cmd_smartctl_selftest_abort(device: str, logger: logging.Logger) -> int:
    """Abort a running SMART self-test via smartctl -X <device>."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)

    logger.info("smartctl-selftest-abort device=%s uid=%s", device, os.getuid())
    try:
        proc = subprocess.run(
            ["smartctl", "-X", *_selftest_target(device)],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "smartctl_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    ok = proc.returncode == 0 or "aborted" in stdout.lower() or "abort" in stdout.lower()
    logger.info("smartctl-selftest-abort result: rc=%d stdout=%s", proc.returncode, stdout[:200])
    return _emit({
        "ok": ok,
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "error": None if ok else "abort_failed",
    }, 0 if ok else 1)


def _cmd_smartctl_selftest_status(device: str, logger: logging.Logger) -> int:
    """Poll SMART self-test progress via smartctl -a -j <device>.

    Один JSON-запрос: текстовый -a плюс отдельный -j удваивали бы время
    ожидания — два медленных ответа не влезают во внешний таймаут
    клиента (30 c). Старый smartmontools без -j получает короткий
    текстовый fallback.
    """
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)

    logger.info("smartctl-selftest-status device=%s uid=%s", device, os.getuid())
    try:
        proc = subprocess.run(
            ["smartctl", "-a", "-j", *_selftest_target(device)],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "smartctl_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)

    stdout = proc.stdout or ""
    running = False
    percent_remaining = None
    last_result = ""
    passed = None

    jdata = None
    try:
        jdata = json.loads(stdout)
    except Exception:  # noqa: BLE001 — старый smartmontools вернёт текст
        jdata = None

    if jdata is not None:
        st = (
            (jdata.get("ata_smart_data") or {})
            .get("self_test") or {}
        ).get("status") or {}
        s = str(st.get("string") or "")
        rem = st.get("remaining_percent")
        if isinstance(rem, int):
            percent_remaining = rem
        # "in progress" в строке статуса и remaining_percent оба
        # маркеры идущего теста; считаем «идёт» хотя бы по одному.
        running = "in progress" in s.lower() or (
            percent_remaining is not None and percent_remaining > 0
        )
        if s:
            last_result = s
        if isinstance(st.get("passed"), bool):
            passed = st["passed"]
        if running:
            passed = None  # во время теста окончательного исхода нет
        if not last_result:
            table = (
                (jdata.get("ata_smart_self_test_log") or {})
                .get("standard", {}).get("table") or []
            )
            entries = [e for e in table if isinstance(e, dict)]
            if entries:
                latest = max(
                    entries,
                    key=lambda e: e.get("lifetime_hours")
                    if isinstance(e.get("lifetime_hours"), (int, float)) else -1,
                )
                last_result = str((latest.get("status") or {}).get("string") or "")
        if not isinstance(jdata.get("ata_smart_data"), dict):
            # NVMe и USB-прослойки без ata_smart_data: сначала ТЕКУЩАЯ
            # операция — активный тест важнее исторической таблицы, иначе
            # running=False + старый результат остановил бы опрос в UI.
            nvme_log = None
            for key in ("nvme_self_tests_log", "nvme_self_test_log"):
                if isinstance(jdata.get(key), dict):
                    nvme_log = jdata[key]
                    break
            op = (nvme_log or {}).get("current_self_test_operation")
            if not isinstance(op, dict):
                op = jdata.get("current_self_test_operation")
            op_val = op.get("value") if isinstance(op, dict) else None
            if isinstance(op_val, (int, float)) and op_val != 0:
                running = True
                # smartctl отдаёт ЗАВЕРШЁННЫЙ процент — API ждёт оставшийся.
                done_pct = (nvme_log or {}).get(
                    "current_self_test_completion_percent")
                if not isinstance(done_pct, (int, float)):
                    done_pct = jdata.get("current_self_test_completion_percent")
                if isinstance(done_pct, (int, float)):
                    percent_remaining = max(0, 100 - int(done_pct))
                op_str = str(op.get("string") or "")
                if op_str:
                    last_result = op_str
            elif nvme_log is not None:
                # свежая запись — первая в таблице лога самопроверок.
                ntab = nvme_log.get("table")
                if isinstance(ntab, list) and ntab:
                    res = (ntab[0].get("self_test_result") or {})
                    if res.get("string"):
                        last_result = str(res["string"])
                    if "in progress" in last_result.lower():
                        running = True
    else:
        # Fallback для smartmontools без -j: короткий таймаут, чтобы
        # суммарное время не выбилось за внешний бюджет клиента.
        try:
            proc2 = subprocess.run(
                ["smartctl", "-a", *_selftest_target(device)],
                capture_output=True, text=True, timeout=8, check=False,
            )
            text = proc2.stdout or ""
        except Exception:  # noqa: BLE001
            text = ""
        import re as _re
        lines = text.splitlines()
        for i, line in enumerate(lines):
            ll = line.lower()
            if "self-test" in ll and "in progress" in ll:
                running = True
                # Extract percentage: "... X% of test remaining"
                m = _re.search(r"(\d+)%", line)
                if m:
                    percent_remaining = int(m.group(1))
            if "self-test execution status" in ll or "self-test result" in ll:
                last_result = line.strip()
                # smartctl переносит причину ошибки на следующие строки
                # с отступом — без них "failed" теряется и сбой выглядит
                # успешным завершением.
                j = i + 1
                while (j < len(lines) and lines[j].strip()
                       and lines[j][0] in (" ", "\t")):
                    last_result += " " + lines[j].strip()
                    j += 1

    logger.info(
        "smartctl-selftest-status: running=%s pct_remaining=%s passed=%s",
        running, percent_remaining, passed,
    )
    return _emit({
        "ok": True,
        "running": running,
        "percent_remaining": percent_remaining,
        "last_result": last_result,
        "passed": passed,
        "stdout": stdout[:2000],
    }, 0)


# ---------------------------------------------------------------------------
# FS repair and structure recovery commands (TODO 10.11)
# ---------------------------------------------------------------------------

def _cmd_fs_detect(target: str, logger: logging.Logger) -> int:
    if not _validate_device(target):
        return _emit({"ok": False, "error": "invalid_target", "details": target}, 2)

    logger.info("fs-detect target=%s uid=%s", target, os.getuid())
    payload = _detect_fs_type(target)
    return _emit({"ok": True, **payload}, 0)


def _cmd_fsck_ext(partition: str, readonly: bool, logger: logging.Logger) -> int:
    if not _validate_partition(partition):
        return _emit({"ok": False, "error": "invalid_partition", "details": partition}, 2)
    guard_ok, guard_err, mounts = _check_fs_repair_mount_guard(partition)
    if not guard_ok:
        return _emit(
            {"ok": False, "error": guard_err, "partition": partition, "mount_points": mounts},
            2,
        )

    # Repair runs in preen mode: fixes only what is safe without interaction.
    # Asking questions is impossible here (stdout is captured, no tty input).
    # Write repairs get a generous bound: a hard kill mid-write can leave
    # partially repaired filesystem metadata (worse than not starting).
    cmd = ["e2fsck", "-n", partition] if readonly else ["e2fsck", "-f", "-p", partition]
    logger.warning("fsck-ext partition=%s readonly=%s uid=%s", partition, readonly, os.getuid())
    if readonly:
        ran, payload = _run_fs_tool(cmd, timeout=1800)
    else:
        ran, payload = _run_fs_write_locked(
            partition, cmd, _FS_WRITE_REPAIR_TIMEOUT_S, logger)
    if not ran:
        return _emit(payload, 2)

    # e2fsck exit codes are a bitmask: 1=corrected, 2=needs reboot,
    # 4=uncorrected errors, 8=op error, 16=usage, 32=cancelled, 128=shared lib.
    rc = int(payload.get("returncode", 1))
    uncorrected = bool(rc & 4)
    ok = not (rc & ~7) if readonly else rc in {0, 1, 2, 3}
    return _emit(
        {
            "ok": ok,
            "tool": "e2fsck",
            "readonly": readonly,
            "partition": partition,
            "uncorrected_errors": uncorrected,
            **payload,
            "error": None if ok else "fsck_uncorrected" if uncorrected else "fsck_failed",
        },
        0 if ok else 1,
    )


def _cmd_fsck_xfs(partition: str, readonly: bool, logger: logging.Logger) -> int:
    if not _validate_partition(partition):
        return _emit({"ok": False, "error": "invalid_partition", "details": partition}, 2)
    guard_ok, guard_err, mounts = _check_fs_repair_mount_guard(partition)
    if not guard_ok:
        return _emit(
            {"ok": False, "error": guard_err, "partition": partition, "mount_points": mounts},
            2,
        )

    cmd = ["xfs_repair", "-n", partition] if readonly else ["xfs_repair", partition]
    logger.warning("fsck-xfs partition=%s readonly=%s uid=%s", partition, readonly, os.getuid())
    if readonly:
        ran, payload = _run_fs_tool(cmd, timeout=1800)
    else:
        ran, payload = _run_fs_write_locked(
            partition, cmd, _FS_WRITE_REPAIR_TIMEOUT_S, logger)
    if not ran:
        return _emit(payload, 2)

    ok = int(payload.get("returncode", 1)) == 0
    return _emit(
        {
            "ok": ok,
            "tool": "xfs_repair",
            "readonly": readonly,
            "partition": partition,
            **payload,
            "error": None if ok else "fsck_failed",
        },
        0 if ok else 1,
    )


def _cmd_fsck_btrfs(partition: str, readonly: bool, logger: logging.Logger) -> int:
    if not _validate_partition(partition):
        return _emit({"ok": False, "error": "invalid_partition", "details": partition}, 2)
    guard_ok, guard_err, mounts = _check_fs_repair_mount_guard(partition)
    if not guard_ok:
        return _emit(
            {"ok": False, "error": guard_err, "partition": partition, "mount_points": mounts},
            2,
        )

    if not readonly:
        # `btrfs check` is read-only by default; `--repair` is destructive and
        # explicitly not exposed through the helper.
        return _emit(
            {"ok": False, "error": "btrfs_repair_unsupported", "partition": partition}, 2
        )

    cmd = ["btrfs", "check", "--readonly", partition]
    logger.warning("fsck-btrfs partition=%s readonly=%s uid=%s", partition, readonly, os.getuid())
    ran, payload = _run_fs_tool(cmd, timeout=1800)
    if not ran:
        return _emit(payload, 2)

    ok = int(payload.get("returncode", 1)) == 0
    return _emit(
        {
            "ok": ok,
            "tool": "btrfs check",
            "readonly": readonly,
            "partition": partition,
            **payload,
            "error": None if ok else "fsck_failed",
        },
        0 if ok else 1,
    )


def _cmd_fsck_ntfs(partition: str, logger: logging.Logger, readonly: bool = False) -> int:
    if not _validate_partition(partition):
        return _emit({"ok": False, "error": "invalid_partition", "details": partition}, 2)
    guard_ok, guard_err, mounts = _check_fs_repair_mount_guard(partition)
    if not guard_ok:
        return _emit(
            {"ok": False, "error": guard_err, "partition": partition, "mount_points": mounts},
            2,
        )

    cmd = ["ntfsfix", "-n", partition] if readonly else ["ntfsfix", partition]
    logger.warning("fsck-ntfs partition=%s readonly=%s uid=%s", partition, readonly, os.getuid())
    if readonly:
        ran, payload = _run_fs_tool(cmd, timeout=1800)
    else:
        ran, payload = _run_fs_write_locked(
            partition, cmd, _FS_WRITE_REPAIR_TIMEOUT_S, logger)
    if not ran:
        return _emit(payload, 2)

    ok = int(payload.get("returncode", 1)) == 0
    return _emit(
        {
            "ok": ok,
            "tool": "ntfsfix",
            "readonly": readonly,
            "partition": partition,
            **payload,
            "warning": None if readonly else "ntfsfix_performs_minimal_write",
            "error": None if ok else "fsck_failed",
        },
        0 if ok else 1,
    )


def _cmd_testdisk_run(device: str, logger: logging.Logger) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    guard_ok, guard_err, mounts = _check_fs_repair_mount_guard(device)
    if not guard_ok:
        return _emit(
            {"ok": False, "error": guard_err, "device": device, "mount_points": mounts},
            2,
        )

    # v1: non-interactive scan-only run; partition restoration remains manual.
    cmd = ["testdisk", "/list", device]
    logger.warning("testdisk-run device=%s uid=%s", device, os.getuid())
    # Читатель тоже под op-lock'ом: O_EXCL не мешает open, и параллельный
    # badblocks -n вернул бы testdisk свой тестовый шаблон вместо таблицы
    # разделов — «восстановление» показало бы мусор.
    lock_fd, lock_err = _try_device_op_lock(device)
    if lock_fd is None:
        return _emit({"ok": False, "error": lock_err, "device": device}, 2)
    try:
        ran, payload = _run_fs_tool(cmd, timeout=1800)
    finally:
        _release_device_op_lock(lock_fd)
    if not ran:
        return _emit(payload, 2)

    ok = int(payload.get("returncode", 1)) == 0
    return _emit(
        {
            "ok": ok,
            "tool": "testdisk",
            "device": device,
            "mode": "list_only",
            **payload,
            "error": None if ok else "testdisk_failed",
        },
        0 if ok else 1,
    )


def _cmd_photorec_run(device: str, output_dir: str, logger: logging.Logger) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    out_ok, out_err, out_resolved = _validate_photorec_output_dir(output_dir)
    if not out_ok:
        return _emit({"ok": False, "error": out_err, "output_dir": output_dir}, 2)
    guard_ok, guard_err, mounts = _check_fs_repair_mount_guard(device)
    if not guard_ok:
        return _emit(
            {
                "ok": False,
                "error": guard_err,
                "device": device,
                "mount_points": mounts,
                "output_dir": out_resolved,
            },
            2,
        )

    try:
        Path(out_resolved).mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return _emit({"ok": False, "error": "cannot_create_output_dir", "details": str(exc)}, 2)

    cmd = ["photorec", "/log", "/d", out_resolved, "/cmd", device, "search"]
    logger.warning("photorec-run device=%s output_dir=%s uid=%s", device, out_resolved, os.getuid())
    # Чтение тоже под op-lock'ом: O_EXCL не мешает open, и параллельный
    # badblocks -n вернул бы photorec свой тестовый шаблон — восстановленные
    # файлы окажутся мусором.
    lock_fd, lock_err = _try_device_op_lock(device)
    if lock_fd is None:
        return _emit({"ok": False, "error": lock_err, "device": device,
                      "output_dir": out_resolved}, 2)
    try:
        ran, payload = _run_fs_tool(cmd, timeout=7200)
    finally:
        _release_device_op_lock(lock_fd)
    if not ran:
        return _emit(payload, 2)

    ok = int(payload.get("returncode", 1)) == 0
    return _emit(
        {
            "ok": ok,
            "tool": "photorec",
            "device": device,
            "output_dir": out_resolved,
            **payload,
            "error": None if ok else "photorec_failed",
        },
        0 if ok else 1,
    )


def _cmd_surface_validate(device: str, mapfile: str, logger: logging.Logger) -> int:
    """Read-only surface validation for HDD using ddrescue map generation."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    ok_map, map_err = _validate_path(mapfile, "mapfile")
    if not ok_map:
        return _emit({"ok": False, "error": map_err, "details": mapfile}, 2)
    # Read-only проход (ddrescue -> /dev/null): примонтированный том не
    # помеха — блокируем только системные точки монтирования.
    blocked, mounts = _system_mount_block(device)
    if blocked:
        return _emit(
            {
                "ok": False,
                "error": "system_mount_blocked",
                "device": device,
                "mount_points": mounts,
            },
            2,
        )

    try:
        Path(mapfile).parent.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return _emit({"ok": False, "error": "mapfile_dir_create_failed", "details": str(exc)}, 2)

    cmd = ["ddrescue", "-n", "-v", "-f", device, "/dev/null", mapfile]
    logger.warning("surface-validate device=%s mapfile=%s uid=%s", device, mapfile, os.getuid())
    ran, payload = _run_fs_tool(cmd, timeout=7200)
    if not ran:
        return _emit(payload, 2)
    rc = int(payload.get("returncode", 1))
    ok = rc == 0
    return _emit(
        {
            "ok": ok,
            "tool": "ddrescue",
            "mode": "surface_validate_readonly",
            "device": device,
            "mapfile": mapfile,
            "mount_points": mounts,
            **payload,
            "error": None if ok else "surface_validation_failed",
        },
        0 if ok else 1,
    )


# ---------------------------------------------------------------------------
# Timed read-only surface scan (NDJSON result in /var/lib/diskmanager/surface)
# ---------------------------------------------------------------------------

_SURFACE_DIR = Path("/var/lib/diskmanager/surface")
_SURFACE_BLOCK_SECTORS = 2048
_SURFACE_PID_FILE = _RECOVERY_DIR / "surface.pid"
_SURFACE_SESSION_FILE = _RECOVERY_DIR / "surface.session.json"
_SURFACE_LOCK_FILE = _RECOVERY_DIR / "surface.start.lock"


def _safe_name(value: str) -> str:
    """Sanitize a string for use inside a result file name."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(value)) or "unknown"


def _surface_result_path(device: str, serial: str) -> Path:
    return _SURFACE_DIR / f"{_safe_name(Path(device).name)}.{_safe_name(serial)}.ndjson"


def _surface_status_path(device: str, serial: str) -> Path:
    """Per-attempt status: refused/done — чтобы UI отличал отказ запуска
    от «завершённого прошлого прогона» (NDJSON при отказе не трогаем)."""
    return _SURFACE_DIR / (
        f"{_safe_name(Path(device).name)}.{_safe_name(serial)}.status.json"
    )


# TTL статуса: refused/fatal/killed актуальны недолго — вчерашний отказ
# не должен вечно рисоваться «ошибкой»; running без живого pid — SIGKILL/OOM.
_STATUS_RUNNING_TTL_S = 60.0
_STATUS_REPORT_TTL_S = 300.0


def _write_surface_status(device: str, serial: str, **fields) -> None:
    """Атомарная запись (уникальный tmp + os.replace): опрашивающий никогда
    не увидит обрезанный файл, параллельные writer'ы не мешают друг другу."""
    try:
        _SURFACE_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
        rec = {"ts": time.time(), "pid": os.getpid(), **fields}
        path = _surface_status_path(device, serial)
        fd, tmp_name = tempfile.mkstemp(
            dir=str(_SURFACE_DIR), prefix=path.name + ".", suffix=".tmp"
        )
        try:
            try:
                os.fchmod(fd, 0o644)  # GUI читает статус без root, как .ndjson
            except OSError:
                pass  # best-effort: запись статуса важнее прав
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(rec))
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        # Подметаем tmp-файлы, брошенные SIGKILL между mkstemp и replace —
        # только при записи «running» (не из signal-handler: killed/done при
        # гонке забирают управление быстро, лишняя FS-работа там не нужна).
        # Только «старые»: свежий tmp может принадлежать живому writer'у.
        if fields.get("state") == "running":
            try:
                now = time.time()
                for stale in _SURFACE_DIR.glob(path.name + ".*.tmp"):
                    try:
                        if now - stale.stat().st_mtime > 60:
                            stale.unlink(missing_ok=True)
                    except OSError:
                        pass
            except OSError:
                pass
    except OSError:
        pass


def _pid_alive(pid) -> bool:
    """pid > 0 и процесс существует? PermissionError = жив, но не наш
    (root-воркер). Остаточный риск: pid мог быть переиспользован другим
    процессом — без проверки cmdline это неотличимо от живого воркера."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _surface_status_current(rec: dict) -> bool:
    """TTL-фильтр: refused/fatal/killed — ~5 мин; running — пока свежий
    ts или жив pid; done и прочее — непротухаемые."""
    state = rec.get("state")
    try:
        age = time.time() - float(rec.get("ts", 0))
    except (TypeError, ValueError):
        return state == "done"
    if state == "running":
        return age < _STATUS_RUNNING_TTL_S or _pid_alive(rec.get("pid"))
    if state in ("refused", "fatal", "killed"):
        return age < _STATUS_REPORT_TTL_S
    return True


def _read_status_file(cand: Path) -> dict | None:
    try:
        data = json.loads(cand.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("file", cand.name)
            return data
    except (OSError, ValueError):
        pass
    return None


def _read_surface_status(device: str, serial: str | None = None) -> dict | None:
    """Status-файл именно этого диска (имя уже содержит name+serial).
    Без serial — самый свежий файл этого device-name. Протухшие по TTL
    записи пропускаются."""
    try:
        if serial:
            cands = [_surface_status_path(device, str(serial))]
        else:
            name = _safe_name(Path(device).name)
            cands = sorted(
                _SURFACE_DIR.glob(f"{name}.*.status.json"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
    except OSError:
        return None
    for cand in cands:
        data = _read_status_file(cand)
        if data is not None and _surface_status_current(data):
            return data
    return None


def _latest_surface_status() -> dict | None:
    """Самый свежий актуальный (по TTL) *.status.json в _SURFACE_DIR."""
    try:
        cands = sorted(
            _SURFACE_DIR.glob("*.status.json"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return None
    for cand in cands:
        data = _read_status_file(cand)
        if data is not None and _surface_status_current(data):
            return data
    return None


def _sysfs_int(device: str, rel: str, default: int) -> int:
    try:
        return int((Path("/sys/block") / Path(device).name / rel).read_text().strip())
    except (OSError, ValueError):
        return default


def _device_serial_smartctl(device: str) -> str | None:
    """Serial number via `smartctl -i -j`; None when unavailable/unparseable."""
    try:
        proc = subprocess.run(
            ["smartctl", "-i", "-j", *_smart_target(device)],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        return None
    serial = data.get("serial_number")
    return str(serial) if serial is not None else None


# ---------------------------------------------------------------------------
# Номер съёмного носителя и вторая защита от подмены карты
# ---------------------------------------------------------------------------

def _sysfs_str(device: str, rel: str) -> str | None:
    try:
        return (_SYSFS_BLOCK_DIR / Path(device).name / rel) \
            .read_text().strip()
    except OSError:
        return None


_PROC_BOOT_ID = Path("/proc/sys/kernel/random/boot_id")


def _boot_tag() -> str:
    """Первые 8 hex /proc/sys/kernel/random/boot_id (зеркало core):
    diskseq живёт в рамках загрузки — без метки чужая карта после
    перезагрузки получила бы тот же номер."""
    try:
        return _PROC_BOOT_ID.read_text().strip().split("-")[0]
    except OSError:
        return ""


def _media_identity(device: str, boot_id: str | None = None) -> str | None:
    """media-<diskseq>-<size>-<boot> для съёмного носителя; None иначе.

    Зеркало core/media_identity.media_identity — обе стороны обязаны дать
    одну строку (tests/test_help_parity.py).
    """
    removable = _sysfs_str(device, "removable")
    size = _sysfs_str(device, "size")
    diskseq = _sysfs_str(device, "diskseq")
    tag = boot_id if boot_id is not None else _boot_tag()
    if (removable == "1" and size and size.isdigit() and int(size) > 0
            and diskseq and diskseq.isdigit() and tag):
        return f"media-{diskseq}-{size}-{tag}"
    return None


def _device_identity(device: str) -> str | None:
    """Номер носителя для операций: съёмный — ТОЛЬКО _media_identity
    (smartctl может назвать номер РИДЕРА — замена карты осталась бы
    незамеченной), остальные — номер из smartctl."""
    if _sysfs_str(device, "removable") == "1":
        return _media_identity(device)
    return _device_serial_smartctl(device)


def _media_state(device: str) -> str | None:
    """<diskseq>-<size> из sysfs (зеркало core/media_identity.media_state)."""
    diskseq = _sysfs_str(device, "diskseq")
    size = _sysfs_str(device, "size")
    if diskseq and diskseq.isdigit() and size and size.isdigit():
        return f"{diskseq}-{size}"
    return None


_MEDIA_MARK_KEYS = ("ID_PART_TABLE_UUID", "ID_FS_UUID")
# У раздела — только ID_FS_UUID: blkid -p на разделе ID_PART_TABLE_UUID
# не отдаёт, а udev его наследует от диска. Паритет с core — учитывать
# табличный UUID один раз, на самом диске.
_MEDIA_MARK_PART_KEYS = ("ID_FS_UUID",)


def _blkid_props(node: str) -> dict:
    """Свежие ID_*-ключи через `blkid -p` (в -o udev имена ключей те же,
    что выдаёт udev)."""
    try:
        proc = subprocess.run(
            ["blkid", "-p", "-o", "udev", node],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {}
    if proc.returncode != 0:
        return {}
    props = {}
    for line in proc.stdout.splitlines():
        key, _, val = line.partition("=")
        if key:
            props[key] = val
    return props


def _media_partitions(device: str) -> list[str]:
    """Разделы диска по sysfs в порядке номеров (sdz1, mmcblk0p1, …)."""
    name = Path(device).name
    base = _SYSFS_BLOCK_DIR / name
    try:
        entries = list(base.iterdir())
    except OSError:
        return []
    parts = []
    for e in entries:
        if not e.name.startswith(name):
            continue
        try:
            num = int((e / "partition").read_text().strip())
        except (OSError, ValueError):
            continue
        parts.append((num, e.name))
    return [f"/dev/{n}" for _num, n in sorted(parts)]


def _media_mark(device: str) -> str | None:
    """Метка носителя из `blkid -p` (зеркало core/media_identity.media_mark)."""
    vals = []
    props = _blkid_props(device)
    vals += [props[k] for k in _MEDIA_MARK_KEYS if props.get(k)]
    for node in _media_partitions(device):
        props = _blkid_props(node)
        vals += [props[k] for k in _MEDIA_MARK_PART_KEYS if props.get(k)]
    return ",".join(vals)


def _media_guard(device: str, media_state: str | None,
                 media_mark: str | None,
                 logger: logging.Logger | None = None) -> str | None:
    """Вторая защита пишущих команд: носитель под именем мог смениться
    (ридер, называющий себя несъёмным, под правило media-идентичности
    не попадает). None — сверять нечего или всё совпало."""
    if media_state:
        cur = _media_state(device)
        if cur is None or cur != media_state:
            if logger is not None:
                logger.warning(
                    "media guard refused device=%s reason=media_changed "
                    "expected_state=%r actual_state=%r",
                    device, media_state, cur)
            return "media_changed"
    if media_mark is not None:
        # Пустая метка — тоже значение: мастер открыли на карте без
        # разметки, а под именем уже карта с данными — сверять обязаны.
        cur = _media_mark(device)
        if cur is None or cur != media_mark:
            if logger is not None:
                logger.warning(
                    "media guard refused device=%s reason=media_changed "
                    "expected_mark=%r actual_mark=%r",
                    device, media_mark, cur)
            return "media_changed"
    return None


def _surface_scan_loop(device: str, out, block_sectors: int = 2048,
                       start_lba: int = 0) -> None:
    """Только чтение. Блок по block_sectors логических секторов; при ошибке — каждый сектор блока."""
    logical = _sysfs_int(device, "queue/logical_block_size", 512)
    total_sectors = _sysfs_int(device, "size", 0)  # в единицах 512 байт
    size = block_sectors * logical
    buf = mmap.mmap(-1, size)             # выровнен по странице — подходит для O_DIRECT
    one = mmap.mmap(-1, max(logical, 4096))
    fd = os.open(device, os.O_RDONLY | os.O_DIRECT)
    try:
        lba = start_lba
        while lba < total_sectors:
            t0 = time.monotonic()
            expected = min(size, (total_sectors - lba) * 512)
            try:
                n = os.preadv(fd, [buf], lba * 512)
                if n < expected:
                    rec = {"kind": "block", "lba": lba, "error": "SHORT_READ"}
                else:
                    rec = {"kind": "block", "lba": lba, "ms": round((time.monotonic() - t0) * 1000, 2)}
            except OSError as exc:
                rec = {"kind": "block", "lba": lba, "error": errno.errorcode.get(exc.errno, str(exc.errno))}
            out.write(json.dumps(rec) + "\n")
            if "error" in rec:
                step = logical // 512
                for s in range(lba, min(lba + block_sectors * step, total_sectors), step):
                    expected_sec = min(logical, (total_sectors - s) * 512)
                    try:
                        nsec = os.preadv(fd, [memoryview(one)[:expected_sec]], s * 512)
                        if nsec < expected_sec:
                            out.write(json.dumps({"kind": "sector", "lba": s,
                                                  "error": "SHORT_READ"}) + "\n")
                    except OSError as exc:
                        out.write(json.dumps({"kind": "sector", "lba": s,
                                              "error": errno.errorcode.get(exc.errno, "EIO")}) + "\n")
            out.flush()
            lba += block_sectors * (logical // 512)
    finally:
        os.close(fd)
        buf.close()
        one.close()


def _write_surface_session(
    *,
    pid: int,
    device: str,
    serial: str,
    file: str,
    runner_argv: list[str],
) -> bool:
    """Persist a surface-scan session descriptor (root-only runtime dir)."""
    payload = {
        "pid": pid,
        "start_ticks": _read_proc_start_ticks(pid),
        "device": device,
        "serial": serial,
        "file": file,
        "runner_argv": runner_argv,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        _ensure_recovery_dir()
        tmp = _SURFACE_SESSION_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
        tmp.replace(_SURFACE_SESSION_FILE)
        _SURFACE_PID_FILE.write_text(str(pid), encoding="utf-8")
        return True
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _surface_lock_fd() -> int | None:
    """Эксклюзивный лок check+clear сессии — тот же файл, что держит start.
    None, если лок недоступен/занят: без согласованного снимка сессии
    status/stop обязаны вернуть session_busy, а не «не запущено»."""
    try:
        _ensure_recovery_dir()
        fd = os.open(_SURFACE_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        # Неблокирующий: опрос ограничен клиентским таймаутом — не ждать
        # за зависшим внутри критической секции start'ом.
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _read_surface_session() -> dict | None:
    try:
        data = json.loads(_SURFACE_SESSION_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pid"), int):
            return data
    except Exception:
        pass
    return None


def _clear_surface_session() -> None:
    _SURFACE_SESSION_FILE.unlink(missing_ok=True)
    _SURFACE_PID_FILE.unlink(missing_ok=True)


def _verify_surface_pid(pid: int) -> bool:
    """True only if pid is alive and its cmdline belongs to surface-scan-run."""
    try:
        cmdline_path = Path(f"/proc/{pid}/cmdline")
        if not cmdline_path.exists():
            return False
        raw = cmdline_path.read_bytes()
        cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace")
        return "surface-scan-run" in cmdline
    except Exception:
        return False


def _verify_surface_session(session: dict) -> bool:
    """Verify the session still points to the same scan worker process."""
    try:
        pid = int(session["pid"])
    except Exception:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    if not _verify_surface_pid(pid):
        return False
    expected_ticks = session.get("start_ticks")
    if isinstance(expected_ticks, int):
        actual_ticks = _read_proc_start_ticks(pid)
        if actual_ticks is None or actual_ticks != expected_ticks:
            return False
    return True


def _validate_resume(
    device: str, serial: str, start_lba
) -> tuple[Optional[int], Optional[str]]:
    """Resume-валидация --start-lba для surface-scan start/run.

    Возвращает (выровненный_вниз_lba, None) либо (None, error_code).
    Смещение выравнивается вниз до границы scan-блока (не отклоняется);
    файл результата обязан существовать и начинаться с meta этого же
    device+serial — иначе «продолжение» смешало бы чужие прогоны."""
    try:
        n = int(start_lba)
    except (TypeError, ValueError):
        return None, "invalid_start_lba"
    if n < 0:
        return None, "invalid_start_lba"
    total_sectors = _sysfs_int(device, "size", 0)  # в единицах 512 байт
    if n >= total_sectors:
        return None, "invalid_start_lba"
    logical = _sysfs_int(device, "queue/logical_block_size", 512)
    sectors_per_block = _SURFACE_BLOCK_SECTORS * max(1, logical // 512)
    n -= n % sectors_per_block
    out_path = _surface_result_path(device, serial)
    try:
        with open(out_path, "r", encoding="utf-8") as fh:
            meta = json.loads(fh.readline())
            # завершённый прогон продолжать нельзя: после done/fatal ничего не дописываем
            for raw in fh:
                try:
                    if json.loads(raw).get("kind") in ("done", "fatal"):
                        return None, "resume_mismatch"
                except ValueError:
                    continue
    except (OSError, ValueError):
        meta = None
    if (
        not isinstance(meta, dict)
        or meta.get("kind") != "meta"
        or meta.get("device") != device
        or str(meta.get("serial")) != str(serial)
    ):
        return None, "resume_mismatch"
    return n, None


def _cmd_surface_scan_start(
    device: str, serial: str, logger: logging.Logger,
    start_lba: Optional[int] = None,
    media_state: str | None = None,
    media_mark: str | None = None,
) -> int:
    """Start detached read-only timed surface scan (internal surface-scan-run)."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    blocked, mounts = _system_mount_block(device)
    if blocked:
        return _emit(
            {
                "ok": False,
                "error": "system_mount_blocked",
                "device": device,
                "mount_points": mounts,
            },
            2,
        )
    actual = _device_identity(device)
    if actual is None:
        return _emit({"ok": False, "error": "serial_unknown", "device": device}, 2)
    if actual.strip() != str(serial).strip():
        return _emit(
            {"ok": False, "error": "serial_mismatch", "device": device, "details": actual},
            2,
        )
    media_err = _media_guard(device, media_state, media_mark, logger)
    if media_err is not None:
        return _emit(
            {"ok": False, "error": media_err, "device": device}, 2)

    # Serialize check+spawn under an exclusive lock: two parallel starts must
    # not both pass the session check and overwrite each other's session.
    try:
        _ensure_recovery_dir()
        lock_fd = os.open(_SURFACE_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        return _emit({"ok": False, "error": "lock_failed", "details": str(exc)}, 1)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)

        session = _read_surface_session()
        if session is not None and _verify_surface_session(session):
            return _emit(
                {"ok": False, "error": "already_running", "pid": int(session["pid"])},
                2,
            )
        _clear_surface_session()  # stale descriptor must not linger

        try:
            _SURFACE_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
            os.chmod(_SURFACE_DIR, 0o755)
        except OSError as exc:
            return _emit({"ok": False, "error": "surface_dir_create_failed", "details": str(exc)}, 2)

        out_path = _surface_result_path(device, serial)
        aligned_start = None
        if start_lba is not None:
            aligned_start, err = _validate_resume(device, serial, start_lba)
            if err is not None:
                return _emit({"ok": False, "error": err}, 2)
        runner_argv = [
            sys.executable,
            str(Path(__file__).resolve()),
            "surface-scan-run",
            "--device", device,
            "--serial", str(serial),
        ]
        if aligned_start is not None:
            runner_argv += ["--start-lba", str(aligned_start)]
        if media_state is not None:
            runner_argv += ["--media-state", str(media_state)]
        if media_mark is not None:
            runner_argv += ["--media-mark", str(media_mark)]
        logger.warning(
            "surface-scan-start device=%s serial=%s out=%s uid=%s",
            device, serial, out_path, os.getuid(),
        )
        try:
            with open(f"{out_path}.log", "a", encoding="utf-8") as log_fh:
                proc = subprocess.Popen(
                    runner_argv,
                    stdout=log_fh,
                    stderr=log_fh,
                    start_new_session=True,
                )
            if not _write_surface_session(
                pid=proc.pid,
                device=device,
                serial=str(serial),
                file=str(out_path),
                runner_argv=runner_argv,
            ):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    try:
                        os.kill(proc.pid, signal.SIGKILL)
                    except Exception:
                        pass
                return _emit({"ok": False, "error": "session_write_failed"}, 1)
            return _emit({"ok": True, "pid": proc.pid, "file": str(out_path)}, 0)
        except Exception as exc:
            logger.error("surface-scan-start failed: %s", exc)
            return _emit({"ok": False, "error": "start_failed", "details": str(exc)}, 1)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _cmd_surface_scan_run(
    device: str, serial: str, logger: logging.Logger,
    start_lba: Optional[int] = None,
    media_state: str | None = None,
    media_mark: str | None = None,
) -> int:
    """Internal worker: run the read scan and write the NDJSON result file.

    Reachable via pkexec — re-validates every parameter itself and derives
    the output path from validated inputs only.
    """
    # Имя устройства — часть имени status/result файлов: до валидации
    # ничего не пишем, чтобы мусорные имена не создавали мусорных файлов.
    if not _validate_device(device) or _validate_partition(device):
        logger.error("surface-scan-run: invalid device %r", device)
        return 2
    serial = str(serial).strip()  # согласовано с именем status/result файлов

    # SIGTERM/SIGINT — с самого начала (stop во время pre-checks тоже должен
    # оставить след). killed пропускаем только если done СВЕЖЕЕ старта этой
    # попытки — done прошлого прогона не защищает текущую попытку.
    attempt_ts = time.time()

    def _on_term(signum, _frame):
        cur = _read_surface_status(device, serial)
        try:
            cur_ts = float((cur or {}).get("ts") or 0)
        except (TypeError, ValueError):
            cur_ts = 0.0
        done_of_this_run = (
            (cur or {}).get("state") == "done" and cur_ts >= attempt_ts
        )
        if not done_of_this_run:
            _write_surface_status(device, serial, state="killed")
        raise SystemExit(128 + signum)

    prev_term = signal.signal(signal.SIGTERM, _on_term)
    prev_int = signal.signal(signal.SIGINT, _on_term)
    try:
        return _surface_scan_run_impl(device, serial, logger, start_lba,
                                      media_state, media_mark)
    finally:
        signal.signal(signal.SIGTERM, prev_term or signal.SIG_DFL)
        signal.signal(signal.SIGINT, prev_int or signal.SIG_DFL)


def _surface_scan_run_impl(
    device: str, serial: str, logger: logging.Logger,
    start_lba: Optional[int] = None,
    media_state: str | None = None,
    media_mark: str | None = None,
) -> int:
    """Тело worker'а после валидации имени устройства и установки
    обработчиков сигналов."""
    # Каждый отказ фиксируется в per-device status-файле — UI отличает
    # «попытку отказали» от «прошлый прогон завершился». Исключение — когда
    # сам _SURFACE_DIR не создался: писать статус некуда, молчим.
    blocked, _mounts = _system_mount_block(device)
    if blocked:
        logger.error("surface-scan-run: system mount refused")
        _write_surface_status(device, serial, state="refused",
                              error="system_mount_blocked")
        return 2
    actual = _device_identity(device)
    if actual is None:
        logger.error("surface-scan-run: serial unknown for %s", device)
        _write_surface_status(device, serial, state="refused",
                              error="serial_unknown")
        return 2
    if actual.strip() != str(serial).strip():
        logger.error("surface-scan-run: serial mismatch for %s", device)
        _write_surface_status(device, serial, state="refused",
                              error="serial_mismatch")
        return 2
    media_err = _media_guard(device, media_state, media_mark, logger)
    if media_err is not None:
        logger.error("surface-scan-run: media guard refused for %s", device)
        _write_surface_status(device, serial, state="refused",
                              error=media_err)
        return 2

    # run — отдельный процесс: resume-параметры start'у не доверяем,
    # проверяем заново по тем же правилам.
    aligned_start = None
    if start_lba is not None:
        aligned_start, err = _validate_resume(device, serial, start_lba)
        if err is not None:
            logger.error("surface-scan-run: resume refused for %s: %s",
                         device, err)
            _write_surface_status(device, serial, state="refused", error=err)
            return 2

    out_path = _surface_result_path(device, serial)
    try:
        _SURFACE_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chmod(_SURFACE_DIR, 0o755)
    except OSError as exc:
        logger.error("surface-scan-run: cannot create %s: %s", _SURFACE_DIR, exc)
        return 1

    logical = _sysfs_int(device, "queue/logical_block_size", 512)
    physical = _sysfs_int(device, "queue/physical_block_size", logical)
    total_sectors = _sysfs_int(device, "size", 0)
    sectors_per_block = _SURFACE_BLOCK_SECTORS * max(1, logical // 512)
    total_blocks = (total_sectors + sectors_per_block - 1) // sectors_per_block

    # Per-device lock ДО открытия файла результатов: отказ (device_busy /
    # lock_failed) не должен затирать прежний NDJSON найденных секторов.
    # Ошибка возвращается кодом выхода процесса (проверяется в сессии/логе).
    try:
        _ensure_recovery_dir()
        op_lock_fd = os.open(
            _device_op_lock_path(device), os.O_RDWR | os.O_CREAT, 0o600
        )
    except OSError as exc:
        logger.error("surface-scan-run: lock file failed for %s: %s", device, exc)
        _write_surface_status(device, serial, state="refused",
                              error="lock_failed", details=str(exc))
        return 1
    try:
        try:
            fcntl.flock(op_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.error("surface-scan-run: device busy (op lock held): %s", device)
            # Не затираем живой running этого диска: отказавшая попытка
            # не должна выглядеть новее реально работающего прогона.
            cur = _read_surface_status(device, serial)
            if (cur or {}).get("state") != "running":
                _write_surface_status(device, serial, state="refused",
                                      error="device_busy")
            return 2

        # Попытка реально началась — status только своего device+serial.
        _write_surface_status(device, serial, state="running")
        started = time.monotonic()
        try:
            # Resume — дописываем к существующему NDJSON, не затирая
            # уже просканированные блоки; новая meta маркирует границу.
            with open(out_path, "a" if aligned_start is not None else "w",
                      encoding="utf-8") as out:
                os.chmod(out_path, 0o644)  # GUI reads the result without root
                meta = {
                    "kind": "meta",
                    "device": device,
                    "serial": str(serial),
                    "pid": os.getpid(),  # == session pid: UI связывает
                                       # файл с сессией (helper публикует
                                       # сессию до перезаписи файла)
                    "started": time.time(),
                    "logical": logical,
                    "physical": physical,
                    "block_sectors": _SURFACE_BLOCK_SECTORS,
                    "total_blocks": total_blocks,
                    # Метки носителя на старте ЭТОЙ сессии: панель,
                    # подключившаяся к чужому/пережившему перезапуск скану,
                    # восстановит их из meta — итог запишется по карте.
                    "media_state": media_state,
                    "media_mark": media_mark,
                }
                if aligned_start is not None:
                    meta["resumed_from"] = aligned_start
                out.write(json.dumps(meta) + "\n")
                out.flush()
                if total_sectors <= 0:
                    out.write(json.dumps({"kind": "fatal", "error": "size_unknown"}) + "\n")
                    out.flush()
                    logger.error("surface-scan-run: cannot determine device size for %s", device)
                    _write_surface_status(device, serial, state="fatal",
                                          error="size_unknown")
                    return 2
                _surface_scan_loop(
                    device, out,
                    block_sectors=_SURFACE_BLOCK_SECTORS,
                    start_lba=aligned_start or 0,
                )
                out.write(json.dumps(
                    {"kind": "done", "elapsed_s": round(time.monotonic() - started, 1)}
                ) + "\n")
                out.flush()
                _write_surface_status(device, serial, state="done")
        except OSError as exc:
            logger.error("surface-scan-run: scan failed for %s: %s", device, exc)
            _write_surface_status(device, serial, state="fatal",
                                  error="io_error", details=str(exc))
            return 1
        except Exception as exc:  # mmap/parse и прочие не-IO сбои — тоже fatal
            logger.error("surface-scan-run: scan crashed for %s: %s", device, exc)
            _write_surface_status(device, serial, state="fatal",
                                  error="unexpected", details=str(exc))
            return 1
        return 0
    finally:
        try:
            fcntl.flock(op_lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(op_lock_fd)


def _cmd_surface_scan_status(
    logger: logging.Logger,
    device: str | None = None,
    serial: str | None = None,
) -> int:
    # Чтение+проверка+очистка дескриптора — под локом start'а: иначе start
    # мог бы опубликовать новую сессию B между нашим read и clear, и мы
    # стёрли бы живой дескриптор (helper потерял бы контроль над B).
    lock_fd = _surface_lock_fd()
    try:
        if lock_fd is None:
            # Лок держит start/stop — снимок сессии может быть промежуточным
            # (старый дескриптор стёрт, новый ещё не опубликован): честный
            # «занято», а не ложное «скан не запущен».
            return _emit({"ok": False, "error": "session_busy",
                          "details": "surface session lock held"}, 3)
        session = _read_surface_session()
        # last_status привязан к запрошенному диску; без device — глобально
        # свежий. Файл привязывается к pid дескриптора, а не к pid из
        # last_status (он может быть от предыдущей сессии).
        last_status = (
            _read_surface_status(device, serial)
            if device
            else _latest_surface_status()
        )
        if session is None:
            payload = {"ok": True, "running": False}
            if last_status is not None:
                payload["last_status"] = last_status
            # Прошлый результат этого диска: без него после перезапуска
            # экрана завершённая проверка выглядит как «не запускалась».
            if device and serial:
                try:
                    rp = _surface_result_path(device, str(serial))
                    if rp.is_file():
                        payload["file"] = str(rp)
                except OSError:
                    pass
            return _emit(payload, 0)
        pid = int(session["pid"])
        if not _verify_surface_session(session):
            _clear_surface_session()
            logger.info(
                "surface-scan-status: stale session for pid=%d — not running",
                pid)
            # pid отдаём и здесь: именно эта сессия владеет файлом результата.
            payload = {"ok": True, "running": False, "pid": pid,
                       "note": "stale_session"}
            if session.get("file"):
                payload["file"] = session["file"]
            if last_status is not None:
                payload["last_status"] = last_status
            return _emit(payload, 0)
        payload = {"ok": True, "running": True, "pid": pid}
        if session.get("file"):
            payload["file"] = session["file"]
        return _emit(payload, 0)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


def _cmd_surface_scan_stop(
        logger: logging.Logger, expected_pid: Optional[int] = None) -> int:
    # Тот же лок, что у start/status: read+verify+clear атомарны относительно
    # публикации новой сессии — иначе clear мог бы стереть живой дескриптор.
    lock_fd = _surface_lock_fd()
    try:
        if lock_fd is None:
            return _emit({"ok": False, "error": "session_busy",
                          "details": "surface session lock held"}, 3)
        session = _read_surface_session()
        if session is None:
            return _emit({"ok": True, "note": "no_running_scan"}, 0)
        pid = int(session["pid"])
        if expected_pid is not None and pid != expected_pid:
            # За время pkexec-авторизации прошлый скан завершился и начался
            # новый — остановка привязана к известной пользователю сессии.
            logger.info(
                "surface-scan-stop: session %d != expected %d — refused",
                pid, expected_pid)
            return _emit({"ok": True, "note": "session_mismatch",
                          "pid": pid}, 0)
        if not _verify_surface_session(session):
            _clear_surface_session()
            logger.warning(
                "surface-scan-stop: stale session for pid=%d — cleared", pid)
            return _emit(
                {"ok": True, "note": "stale_session_cleared", "pid": pid}, 0)
        try:
            # The worker runs in its own session (start_new_session → pgid == pid).
            os.killpg(pid, signal.SIGTERM)
            logger.info("surface-scan-stop: SIGTERM sent to pgid=%d", pid)
            return _emit({"ok": True, "pid": pid, "action": "SIGTERM"}, 0)
        except ProcessLookupError:
            _clear_surface_session()
            return _emit({"ok": True, "note": "process_already_gone"}, 0)
        except OSError as exc:
            return _emit(
                {"ok": False, "error": "stop_failed", "details": str(exc)}, 1)
    finally:
        if lock_fd is not None:
            os.close(lock_fd)


# ---------------------------------------------------------------------------
# Sector remap (hdparm --write-sector) — guarded destructive op (W3.1)
# ---------------------------------------------------------------------------

_SYSTEM_MOUNTPOINTS = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var"}


def _remap_group(lba: int, physical_ratio: int) -> list[int]:
    """Логические секторы, покрывающие один физический сектор с заданным lba."""
    start = lba - lba % physical_ratio
    return list(range(start, start + physical_ratio))


def _validate_remap(*, lba: int, allowed: set[int], mounts: list[dict], via_usb: bool,
                    physical_ratio: int) -> tuple[bool, str]:
    if via_usb:
        return False, "usb_bridge_blocked"
    if any(m.get("mountpoint") in _SYSTEM_MOUNTPOINTS for m in mounts):
        return False, "system_disk_blocked"
    if mounts:
        return False, "device_mounted"
    if lba not in allowed:
        return False, "lba_not_in_scan"
    return True, ""


def _scan_bad_sectors(device: str, serial: str) -> set[int]:
    """LBA секторов с ошибкой чтения из файла поверхностного скана (ndjson)."""
    path = _surface_result_path(device, serial)
    bad: set[int] = set()
    try:
        with path.open() as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("kind") == "sector" and "error" in rec:
                    bad.add(int(rec["lba"]))
    except OSError:
        pass
    return bad


def _device_via_usb(device: str) -> bool | None:
    """True — транспорт USB, False — точно не USB, None — определить не удалось.

    То же правило, что в W1.2 (core.device_capabilities._via_usb): путь
    /sys/block/<name> при resolve проходит через /usb.
    """
    base = Path("/sys/block") / Path(device).name
    if not base.exists():
        return None
    try:
        return "/usb" in str(base.resolve())
    except OSError:
        return None


def _hdparm_dev_arg(device: str, dev_fd: int | None) -> str:
    """Путь для hdparm: /proc/self/fd/N открытого устройства, если fd есть —
    привязка к проверенному дескриптору, а не к изменчивому /dev/sdX."""
    return f"/proc/self/fd/{dev_fd}" if dev_fd is not None else device


_MEDIA_ERROR_MARKERS = (
    "I/O ERROR", "INPUT/OUTPUT ERROR", "MEDIUM ERROR", "UNCORRECTABLE",
    "IDNF")

# BLKSSZGET — логический размер блока устройства по fd.
_BLKSSZGET = 0x1268


def _pread_probe_sector(dev_fd: int | None, lba: int) -> str:
    """"eio" | "ok" | "inconclusive" — независимое подтверждение битости
    сектора чтением через отдельный O_DIRECT-дескриптор.

    O_DIRECT обходит page cache: чтение по кэшированной странице дало бы
    ложный "ok", а EIO соседа по 4KiB-странице — ложный "eio" по живому
    сектору. Буфер mmap выровнен по странице, offset/длина кратны размеру
    логического блока — читаем блок, СОДЕРЖАЩИЙ lba. Open идёт по
    /proc/self/fd/N — привязка к тому же устройству, что у hdparm."""
    if dev_fd is None:
        return "inconclusive"
    verdict: dict[str, str] = {}

    def _probe() -> None:
        try:
            fd = os.open(f"/proc/self/fd/{dev_fd}",
                         os.O_RDONLY | os.O_DIRECT)
        except OSError:
            verdict["v"] = "inconclusive"
            return
        try:
            try:
                blk = struct.unpack(
                    "i", fcntl.ioctl(
                        fd, _BLKSSZGET, b"\0" * 4, True))[0]
            except OSError:
                blk = 512
            if blk <= 0 or blk > (1 << 20):
                verdict["v"] = "inconclusive"
                return
            buf = mmap.mmap(-1, blk)
            try:
                off = (lba * 512) // blk * blk
                os.preadv(fd, [buf], off)
                verdict["v"] = "ok"
            except OSError as exc:
                verdict["v"] = (
                    "eio" if exc.errno == errno.EIO else "inconclusive")
            finally:
                buf.close()
        finally:
            os.close(fd)

    worker = threading.Thread(target=_probe, daemon=True)
    worker.start()
    worker.join(10)  # у hdparm таймаут 30s — 10s на пробу достаточно
    return verdict.get("v", "inconclusive")


def _hdparm_read_sector(device: str, lba: int,
                        dev_fd: int | None = None) -> str:
    """"readable" | "media_error" | "unknown".

    media_error — только при ЯВНЫХ признаках неисправимой ошибки
    носителя: errno EIO/UNC/IDNF в выводе hdparm И независимом EIO из
    pread по тому же устройству. «FAILED» само по себе маркером не
    является: hdparm печатает его на любой сбой, включая «Invalid
    argument» и транспортные ошибки. Таймаут и неподтверждённые сбои —
    unknown: они не доказывают битость сектора и запись по ним затирала
    бы читаемые данные."""
    try:
        proc = subprocess.run(
            ["hdparm", "--read-sector", str(lba),
             _hdparm_dev_arg(device, dev_fd)],
            capture_output=True, text=True, timeout=30, check=False,
            pass_fds=((dev_fd,) if dev_fd is not None else ()),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return "unknown"
    out = ((proc.stdout or "") + (proc.stderr or "")).upper()
    if proc.returncode == 0 and "FAILED" not in out:
        return "readable"
    if any(marker in out for marker in _MEDIA_ERROR_MARKERS):
        confirm = _pread_probe_sector(dev_fd, lba)
        if confirm == "eio":
            return "media_error"
        if confirm == "ok":
            # hdparm увидел транзитный сбой, но данные читаются.
            return "readable"
        return "unknown"
    return "unknown"


def _hdparm_write_sector(device: str, lba: int,
                         dev_fd: int | None = None) -> bool:
    """hdparm v9.65: --yes-i-know-what-i-am-doing обязателен для --write-sector."""
    try:
        proc = subprocess.run(
            ["hdparm", "--yes-i-know-what-i-am-doing", "--write-sector", str(lba),
             _hdparm_dev_arg(device, dev_fd)],
            capture_output=True, text=True, timeout=60, check=False,
            pass_fds=((dev_fd,) if dev_fd is not None else ()),
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode == 0 and "FAILED" not in out.upper()


def _open_device_excl(device: str) -> int:
    """O_RDWR|O_EXCL на блочном устройстве — ядро-гарда от монтирования
    во время ремапа: пока держим fd, mount отклоняется с EBUSY. Обычные
    open'ы (hdparm) эксклюзивный дескриптор не блокирует."""
    return os.open(device, os.O_RDWR | os.O_EXCL)


def _remap_one_sector(device: str, lba: int, logger: logging.Logger,
                      pre_write=None, dev_fd: int | None = None) -> dict:
    """pre_write — guard, вызываемый ПОСЛЕ неудачного чтения прямо перед записью.

    dev_fd — открытый O_EXCL дескриптор устройства: hdparm вызывается на
    /proc/self/fd/N — проверка-потом-запись не имеет окна подмены пути."""
    probe = _hdparm_read_sector(device, lba, dev_fd=dev_fd)
    if probe == "readable":
        logger.warning("sector-remap lba=%s action=skipped_readable", lba)
        return {"lba": lba, "action": "skipped_readable"}
    if probe == "unknown":
        # Запрос на чтение не дошёл/протух — записывать нельзя: сектор
        # может быть исправен, а запись необратимо затирает данные.
        logger.warning(
            "sector-remap lba=%s action=failed stage=read_inconclusive", lba)
        return {"lba": lba, "action": "failed",
                "stage": "read_inconclusive"}
    if pre_write is not None and not pre_write():
        logger.warning(
            "sector-remap lba=%s action=failed stage=mount_guard "
            "(mount appeared during read)", lba)
        return {"lba": lba, "action": "failed", "stage": "mount_guard"}
    if not _hdparm_write_sector(device, lba, dev_fd=dev_fd):
        logger.warning("sector-remap lba=%s action=failed stage=write", lba)
        return {"lba": lba, "action": "failed", "stage": "write"}
    if _hdparm_read_sector(device, lba, dev_fd=dev_fd) == "readable":
        logger.warning("sector-remap lba=%s action=remapped", lba)
        return {"lba": lba, "action": "remapped"}
    logger.warning("sector-remap lba=%s action=failed stage=verify", lba)
    return {"lba": lba, "action": "failed", "stage": "verify"}


def _op_lock_disk_name(device: str) -> str:
    """Whole-disk sysfs name owning *device*'s sectors (op-lock identity).

    A partition covers a slice of its disk's LBAs: a copy on /dev/sdb1 and
    a surface scan / badblocks run / sector remap on /dev/sdb hit the same
    sectors and must collide on ONE lock — so lock files are keyed by the
    enclosing disk, not the literal name.  Resolution mirrors
    core.benchmark_manager._sysfs_parents: the sysfs `partition` marker
    and the parent sysfs dir first; the PARTITION_RE suffix strip is the
    fallback for devices sysfs cannot resolve (absent, or no /sys in
    tests) — it already covers every name shape DEVICE_RE admits.
    """
    name = Path(device).name
    base = Path("/sys/class/block") / name
    try:
        if base.exists():
            if (base / "partition").exists():
                parent = base.resolve().parent.name
                if parent:
                    return parent
            return name
    except OSError:
        pass
    for pat in (r"^(nvme\d+n\d+|mmcblk\d+)p\d+$", r"^(sd[a-z]+)\d+$"):
        m = re.match(pat, name)
        if m:
            return m.group(1)
    return name


def _device_op_lock_path(device: str) -> Path:
    """Per-device op lock in the root-only state dir (udev/flock coordination).

    Keyed by the enclosing whole disk — /dev/sdb1 resolves to the same
    lock file as /dev/sdb, so partition-scoped copies serialize against
    every op on their disk.
    """
    return _RECOVERY_DIR / f"device-op-{_safe_name(_op_lock_disk_name(device))}.lock"


def _try_device_op_lock(device: str) -> tuple[Optional[int], str | None]:
    """Non-blocking exclusive flock on the per-device op lock.

    Returns (fd, None) while held; (None, "device_busy") when another op
    (scan/remap/badblocks/recovery) owns it; (None, "lock_failed") when the
    lock file itself cannot be opened. The caller releases a held fd via
    _release_device_op_lock().
    """
    try:
        _ensure_recovery_dir()
        lock_fd = os.open(
            _device_op_lock_path(device), os.O_RDWR | os.O_CREAT, 0o600
        )
    except OSError:
        return None, "lock_failed"
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        return None, "device_busy"
    return lock_fd, None


def _release_device_op_lock(lock_fd: int) -> None:
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    except OSError:
        pass
    os.close(lock_fd)


def _try_op_lock_devices(devices: list) -> tuple[list, Optional[str], Optional[str]]:
    """flock each per-device op lock, non-blocking.

    Returns (fds, None, None) with every lock held; ([], err, dev) on
    first refusal — earlier fds already released.
    """
    fds: list = []
    for dev in devices:
        fd, err = _try_device_op_lock(dev)
        if fd is None:
            for held in fds:
                _release_device_op_lock(held)
            return [], err, dev
        fds.append(fd)
    return fds, None, None


def _release_op_locks(fds: list) -> None:
    for fd in fds:
        _release_device_op_lock(fd)


def _excl_claim_devices(devices: list) -> tuple[list, str | None, str | None]:
    """O_RDONLY|O_EXCL claim на каждом устройстве списка.

    Ядро-гарда гонки с mount(2): claim на уже смонтированном устройстве
    падает EBUSY, а пока он жив — новый mount отклоняется. Возвращает
    (fds, error, device); при отказе все взятые fd уже закрыты."""
    fds: list = []
    for dev in devices:
        try:
            fds.append(os.open(dev, os.O_RDONLY | os.O_EXCL))
        except OSError as exc:
            for fd in fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            err = ("device_mounted" if exc.errno == errno.EBUSY
                   else "open_failed")
            return [], err, dev
    return fds, None, None


def _close_fds(fds) -> None:
    for fd in fds:
        try:
            os.close(fd)
        except OSError:
            pass


def _reset_mounts_guard(devices: list) -> tuple[bool, str, str, list]:
    """(ok, error, device, mounts) — перепроверка монтирования каждого
    затронутого устройства ПОСЛЕ захвата O_EXCL. Fail closed."""
    for dev in devices:
        try:
            mounts = _get_mounts_for_device(dev)
        except Exception as exc:  # noqa: BLE001
            return False, "mounts_check_failed", dev, [str(exc)]
        if mounts:
            return False, "device_mounted", dev, mounts
    return True, "", "", []


def _host_block_devices(host: str) -> list:
    """/dev/* hanging off a SCSI host — lock set for host-wide resets."""
    base = Path(f"/sys/class/scsi_host/{host}/device")
    devs: list = []
    try:
        for blk in base.rglob("block"):
            for child in blk.iterdir():
                devs.append(f"/dev/{child.name}")
    except OSError:
        pass
    return sorted(set(devs))


_NVME_NS_RE = re.compile(r"nvme\d+n\d+")


def _nvme_namespaces(device: str) -> list:
    """Все namespace контроллера устройства — `nvme reset` сбрасывает
    контроллер целиком, соседние ns затрагиваются тоже."""
    m = re.fullmatch(r"/dev/(nvme\d+)n\d+", device)
    if not m:
        return [device]
    devs = []
    try:
        for child in Path(f"/sys/class/nvme/{m.group(1)}").iterdir():
            if _NVME_NS_RE.fullmatch(child.name):
                devs.append(f"/dev/{child.name}")
    except OSError:
        pass
    return sorted(set(devs)) or [device]


def _bdf_block_devices(bdf: str) -> list:
    """NVMe namespaces under a PCI function — lock set for FLR."""
    base = Path(f"/sys/bus/pci/devices/{bdf}")
    devs: list = []
    try:
        for ctrl in base.glob("nvme/*"):
            for ns in ctrl.iterdir():
                if _NVME_NS_RE.fullmatch(ns.name):
                    devs.append(f"/dev/{ns.name}")
    except OSError:
        pass
    return sorted(set(devs))


def _recovery_op_devices(source: str, destination: str) -> list[str]:
    """Block devices a recovery copy touches — deduped by whole-disk
    lock identity, source first.

    The source takes the lock too: badblocks -n writes a test pattern to the
    device under test, so a copy reading that disk in parallel could rescue
    pattern bytes instead of user data — and vice versa.  Partition paths
    resolve to their enclosing disk: one lock identity per physical disk
    (a /dev/sdb1 -> /dev/sdb2 copy holds the single sdb lock once, still
    colliding with scan/remap/badblocks on it).
    """
    devs: list[str] = []
    seen: set[str] = set()
    for dev in (source, destination):
        if not (isinstance(dev, str) and dev.startswith("/dev/")):
            continue
        ident = f"/dev/{_op_lock_disk_name(dev)}"
        if ident not in seen:
            seen.add(ident)
            devs.append(ident)
    return devs


def _cmd_sector_remap(device: str, serial: str, lba: int, no_backup_ack: bool,
                      logger: logging.Logger) -> int:
    """Remap the physical-sector group around lba via hdparm --write-sector.

    Guards: whole-device only, serial must match _device_identity (для
    съёмного — номер носителя media-…, не серийник ридера), no USB bridge,
    no mounts (system disk doubly blocked, re-checked before EVERY write —
    a partition mounted between validation and write aborts the op), lba
    must come from our own surface-scan result file. Only LBA confirmed by
    the scan are written; other members of the physical group are reported
    as skipped_unconfirmed and never touched.
    """
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    # Per-device lock for the whole command: a parallel remap/scan on the
    # same disk must not interleave with our writes.
    try:
        _ensure_recovery_dir()
        lock_fd = os.open(_device_op_lock_path(device), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        return _emit({"ok": False, "error": "lock_failed", "details": str(exc)}, 1)
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return _emit({"ok": False, "error": "device_busy", "device": device}, 2)
        actual = _device_identity(device)
        if actual is None:
            return _emit({"ok": False, "error": "serial_unknown", "device": device}, 2)
        if actual.strip() != str(serial).strip():
            return _emit(
                {"ok": False, "error": "serial_mismatch", "device": device,
                 "details": actual},
                2,
            )
        usb_state = _device_via_usb(device)
        if usb_state is None:
            return _emit({"ok": False, "error": "transport_unknown", "device": device}, 2)
        logical = _sysfs_int(device, "queue/logical_block_size", 512)
        if logical != 512:
            # Scan-файл адресует LBA в 512-байтовых единицах, а ATA-
            # команды hdparm — в логических секторах диска. На 4Kn
            # (logical=4096) прямая передача номера бьёт мимо адреса —
            # отказываем, пока конвертация не поддержана.
            return _emit({
                "ok": False, "error": "unsupported_logical_size",
                "device": device, "logical": logical,
                "details": "remap supports 512-byte logical sectors only",
            }, 2)
        physical = _sysfs_int(device, "queue/physical_block_size", logical)
        physical_ratio = max(1, physical // max(1, logical))
        mounts = _get_mounts_for_device(device)
        allowed = _scan_bad_sectors(device, str(serial))
        ok, err = _validate_remap(
            lba=lba,
            allowed=allowed,
            mounts=mounts,
            via_usb=usb_state,
            physical_ratio=physical_ratio,
        )
        if not ok:
            return _emit(
                {"ok": False, "error": err, "device": device, "mount_points": mounts},
                2,
            )
        logger.warning(
            "sector-remap device=%s serial=%s lba=%s physical_ratio=%s "
            "no_backup_ack=%s uid=%s",
            device, serial, lba, physical_ratio, bool(no_backup_ack), os.getuid(),
        )
        # Ядро-гарда гонки монтирования: пока держим O_EXCL на устройстве,
        # mount возвращает EBUSY — записи ремапа физически не могут
        # попасть в только что смонтированную ФС (приём refresh-run).
        try:
            dev_fd = _open_device_excl(device)
        except OSError as exc:
            return _emit({
                "ok": False,
                "error": "device_busy" if exc.errno == errno.EBUSY else "open_failed",
                "details": str(exc), "device": device,
            }, 2)
        try:
            # Подмена между проверкой S/N и эксклюзивным open: fd и путь
            # указывают на замену вместе — перепроверяем серийник ПОСЛЕ
            # захвата, он читается с реально открытого устройства.
            actual_now = _device_identity(device)
            if actual_now is None or actual_now.strip() != str(serial).strip():
                return _emit(
                    {"ok": False, "error": "serial_mismatch",
                     "device": device, "details": actual_now}, 2)
            results = []
            aborted = False
            for s in _remap_group(lba, physical_ratio):
                if s not in allowed:
                    results.append({"lba": s, "action": "skipped_unconfirmed"})
                    continue
                if not _device_path_same(dev_fd, device):
                    logger.warning(
                        "sector-remap lba=%s action=failed stage=device_changed "
                        "(device node re-pointed mid-run)", s)
                    results.append(
                        {"lba": s, "action": "failed", "stage": "device_changed"})
                    aborted = True
                    break
                if _get_mounts_for_device(device):
                    logger.warning(
                        "sector-remap lba=%s action=failed stage=mount_guard "
                        "(mount appeared after initial check)", s)
                    results.append(
                        {"lba": s, "action": "failed", "stage": "mount_guard"})
                    aborted = True
                    break
                res = _remap_one_sector(
                    device, s, logger, dev_fd=dev_fd,
                    pre_write=lambda: (
                        _device_path_same(dev_fd, device)
                        and not _get_mounts_for_device(device)),
                )
                results.append(res)
                if res.get("stage") == "mount_guard":
                    aborted = True
                    break
            return _emit(
                {
                    "ok": True,
                    "results": results,
                    "aborted": aborted,
                    "no_backup_ack": bool(no_backup_ack),
                    "all_ok": all(r["action"] != "failed" for r in results) and not aborted,
                },
                0,
            )
        finally:
            os.close(dev_fd)
    finally:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


# ---------------------------------------------------------------------------
# badblocks — non-destructive read-write surface test (W3.2)
#
# Background template same as surface-scan: `badblocks-start` spawns an
# internal `badblocks-run` supervisor under an flock; the supervisor re-runs
# every guard, streams stdout/progress into a status file and records the
# real exit code. `badblocks-status`/`badblocks-stop` poll and SIGTERM it.
# ---------------------------------------------------------------------------

_BADBLOCKS_PID_FILE = _RECOVERY_DIR / "badblocks.pid"
_BADBLOCKS_SESSION_FILE = _RECOVERY_DIR / "badblocks.session.json"
_BADBLOCKS_LOCK_FILE = _RECOVERY_DIR / "badblocks.start.lock"
# Status lives in the surface dir (0755, files 0644): the GUI polls it
# without pkexec — a root-only runtime dir would force a password prompt
# every poll. The session/pid files stay in the root-only _RECOVERY_DIR.
_BADBLOCKS_STATUS_FILE = _SURFACE_DIR / "badblocks.status.json"
_BADBLOCKS_LOCK_ACQUIRE_TIMEOUT_S = 15.0

_BADBLOCKS_PROGRESS_RE = re.compile(rb"(\d+(?:\.\d+)?)\s*%")


def _badblocks_out_path(device: str) -> Path:
    """Where the worker tells badblocks to write its block list."""
    return _RECOVERY_DIR / f"badblocks.{_safe_name(Path(device).name)}.out"


_BADBLOCKS_MAX_BLOCKS = 0xFFFFFFFF  # номера блоков у badblocks 32-битные


def _badblocks_test_block(logical: int, physical: int,
                          size_sectors: int) -> int:
    """-b для прогона: минимальный степенной двойке блок, кратный
    логическому сектору, при котором ёмкость устройства умещается в
    32-битную нумерацию badblocks (last_block <= 0xFFFFFFFF).

    512-байтным блоком не покрываются диски >2TiB, 4096-байтным — >16TiB:
    badblocks отказывает с 'last block too large' на старте."""
    block = max(int(logical), int(physical), 512)
    if size_sectors <= 0:
        return block
    capacity = int(size_sectors) * 512
    while (capacity + block - 1) // block > _BADBLOCKS_MAX_BLOCKS:
        block *= 2
    return block


def _badblocks_argv(test_block: int, out_file: str, device: str) -> list[str]:
    """Fixed non-destructive command — block size = _badblocks_test_block().

    -X обязателен: supervisor уже держит O_EXCL на устройстве, и внутренняя
    проверка занятости e2fsprogs (ext2fs_check_if_mounted) без этого флага
    получает EBUSY и роняет прогон до старта. Флаг предусмотрен именно для
    внешнего эксклюзивного владельца."""
    return [
        "badblocks", "-n", "-X", "-s", "-v", "-b", str(test_block),
        "-o", out_file, device,
    ]


_BLKGETDISKSEQ = 0x80081280  # BLKGETDISKSEQ ioctl (Linux >= 5.14)
# FS_IOC_GETFSUUID — _IOR(0x15, 0, struct fsuuid2), Linux >= 6.8:
# uuid ФС файла. struct fsuuid2 = { __u8 len; __u8 uuid[16]; }.
_FS_IOC_GETFSUUID = 0x80111500


def _fs_uuid_of_fd(fd: int) -> str | None:
    """Стабильная идентичность ФС, в которой лежит файл: uuid раздела не
    зависит от st_dev (тот меняется при перемонтировании/перезагрузке).
    None — ФС без uuid или ioctl не поддержан (tmpfs, overlay, Fuse)."""
    try:
        buf = bytearray(17)  # struct fsuuid2: len + uuid[16]
        fcntl.ioctl(fd, _FS_IOC_GETFSUUID, buf, True)
        length = buf[0]
        if not 0 < length <= 16:
            return None
        return bytes(buf[1:1 + length]).hex()
    except OSError:
        return None


def _fd_diskseq(fd: int) -> Optional[int]:
    """diskseq открытого блочного устройства — счётчик поколений, который
    ядро инкрементирует на каждую пересозданную ноду. None — ioctl не
    поддержан (старое ядро / не блочное устройство): тогда остаётся
    только сравнение st_rdev."""
    try:
        return struct.unpack(
            "Q", fcntl.ioctl(fd, _BLKGETDISKSEQ, b"\0" * 8, True))[0]
    except (OSError, struct.error):
        return None


def _device_path_same(dev_fd: int, device: str) -> bool:
    """True, если путь всё ещё ведёт на то же устройство, что и открытый fd.

    Гарда подмены: диск вытащили mid-run, а /dev/sdX назначили другому —
    fstat(dev_fd) даёт st_rdev оригинала, stat(path) — подмены. Сработало
    бы и при отсутствии пути (OSError → False = «не тот»).

    Сам по себе st_rdev недостаточен: ядро переиспользует major/minor
    при выделении того же имени замене — сверяем diskseq (поколение
    устройства), когда обе стороны его отдают. Если ровно одна сторона
    не поддерживает ioctl — fail closed: пары «файл vs блочное» быть
    не должно."""
    try:
        probe = os.open(device, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        if os.fstat(dev_fd).st_rdev != os.fstat(probe).st_rdev:
            return False
        ref_seq = _fd_diskseq(dev_fd)
        cur_seq = _fd_diskseq(probe)
        if ref_seq is None or cur_seq is None:
            return ref_seq is cur_seq
        return ref_seq == cur_seq
    finally:
        os.close(probe)


def _validate_badblocks(*, mounts: list[dict], via_usb: bool) -> tuple[bool, str]:
    """Same guards as remap minus lba_not_in_scan (whole surface is tested)."""
    if via_usb:
        return False, "usb_bridge_blocked"
    if any(m.get("mountpoint") in _SYSTEM_MOUNTPOINTS for m in mounts):
        return False, "system_disk_blocked"
    if mounts:
        return False, "device_mounted"
    return True, ""


def _write_badblocks_session(
    *,
    pid: int,
    device: str,
    serial: str,
    out_file: str,
    runner_argv: list[str],
) -> bool:
    payload = {
        "pid": pid,
        "start_ticks": _read_proc_start_ticks(pid),
        "device": device,
        "serial": serial,
        "out_file": out_file,
        "runner_argv": runner_argv,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        _ensure_recovery_dir()
        tmp = _BADBLOCKS_SESSION_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
        tmp.replace(_BADBLOCKS_SESSION_FILE)
        _BADBLOCKS_PID_FILE.write_text(str(pid), encoding="utf-8")
        return True
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _read_badblocks_session() -> dict | None:
    try:
        data = json.loads(_BADBLOCKS_SESSION_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pid"), int):
            return data
    except Exception:
        pass
    return None


def _clear_badblocks_session() -> None:
    _BADBLOCKS_SESSION_FILE.unlink(missing_ok=True)
    _BADBLOCKS_PID_FILE.unlink(missing_ok=True)


def _clear_badblocks_session_if_same(session: dict) -> bool:
    """Unlink session files only if they still describe `session`.

    A status/stop call may read a stale session while a parallel start has
    already written a fresh one — clearing unconditionally would delete the
    new session. The read-compare-delete is serialized on the same lock the
    start command holds while spawning; a held lock means someone else owns
    session state right now — report busy (False) instead of deleting.
    """
    try:
        lock_fd = os.open(_BADBLOCKS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return False
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False  # busy — a start or a running worker owns the lock
        try:
            try:
                current = json.loads(
                    _BADBLOCKS_SESSION_FILE.read_text(encoding="utf-8")
                )
            except Exception:
                return True  # already gone
            if not isinstance(current, dict):
                return False
            if current.get("pid") != session.get("pid") or \
                    current.get("start_ticks") != session.get("start_ticks"):
                return False
            _clear_badblocks_session()
            return True
        finally:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)


def _verify_badblocks_pid(pid: int) -> bool:
    """True only if pid is alive and its cmdline belongs to badblocks-run."""
    try:
        cmdline_path = Path(f"/proc/{pid}/cmdline")
        if not cmdline_path.exists():
            return False
        raw = cmdline_path.read_bytes()
        cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace")
        return "badblocks-run" in cmdline
    except Exception:
        return False


def _verify_badblocks_session(session: dict) -> bool:
    try:
        pid = int(session["pid"])
    except Exception:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    if not _verify_badblocks_pid(pid):
        return False
    expected_ticks = session.get("start_ticks")
    if isinstance(expected_ticks, int):
        actual_ticks = _read_proc_start_ticks(pid)
        if actual_ticks is None or actual_ticks != expected_ticks:
            return False
    return True


def _acquire_badblocks_lock(lock_fd: int, timeout_s: float | None = None) -> bool:
    """flock LOCK_EX with a bounded wait — never hangs forever."""
    if timeout_s is None:
        timeout_s = _BADBLOCKS_LOCK_ACQUIRE_TIMEOUT_S
    deadline = time.monotonic() + timeout_s
    while True:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)


def _graceful_stop_process(pid: int, timeout_s: float = 10.0) -> None:
    """SIGTERM the worker's process group, wait, then SIGKILL as last resort.

    An instant SIGKILL mid-write could leave a test pattern inside a user
    data block — the worker forwards SIGTERM to badblocks first.
    """
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGTERM)
        except (ProcessLookupError, OSError):
            return
    except OSError:
        return
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except (ProcessLookupError, OSError):
            return
        time.sleep(0.2)
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            pass
    except OSError:
        pass


def _write_badblocks_status(**fields) -> None:
    """Merge fields into the badblocks status file (atomic replace)."""
    try:
        try:
            _BADBLOCKS_STATUS_FILE.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        except OSError:
            pass
        try:
            data = json.loads(_BADBLOCKS_STATUS_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        data.update(fields)
        tmp = _BADBLOCKS_STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=True), encoding="utf-8")
        try:
            os.chmod(tmp, 0o644)  # GUI polls the status without root
        except OSError:
            pass
        tmp.replace(_BADBLOCKS_STATUS_FILE)
    except Exception:
        pass


def _read_badblocks_status() -> dict | None:
    try:
        data = json.loads(_BADBLOCKS_STATUS_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return None


def _badblocks_has_pending_results(status: dict) -> bool:
    """True when a finished run left a .out block list still worth importing.

    A worker that never reached the badblocks spawn (binary missing, spawn
    refused) marks the status ``no_results`` and creates no .out at all —
    there is literally nothing to import and a new start must not be
    refused as ``import_failed`` forever. "No results" is decided by an
    INVERTED check: only a known-permanent stat failure (ENOENT/ENOTDIR/
    ELOOP/ENAMETOOLONG/EINVAL) or a successfully-stat'ed NON-regular file
    (dir/fifo) counts as absent; every other OSError (EMFILE/ENOMEM/
    ESTALE/EACCES/EIO/…) is 'unknown' — conservatively PENDING, so an
    un-imported block list is never silently discarded. The escape hatch
    for a stuck pending .out is ``badblocks-clear``.
    """
    if status.get("no_results"):
        return False
    out = status.get("out_file")
    if not out:
        return False
    try:
        st = Path(str(out)).stat()
    except OSError as exc:
        # 'No results' ONLY for known-permanent failures — every other
        # OSError (EMFILE/ENOMEM/ESTALE/EACCES/…) is 'unknown' and stays
        # pending, so an un-imported block list is never silently dropped.
        # The escape hatch for a stuck pending .out is `badblocks-clear`.
        return exc.errno not in (
            errno.ENOENT, errno.ENOTDIR, errno.ELOOP,
            errno.ENAMETOOLONG, errno.EINVAL,
        )
    # a non-regular file at the out path (dir/fifo) is not a block list
    return stat.S_ISREG(st.st_mode)


def _try_badblocks_lock() -> Optional[int]:
    """Non-blocking acquire of the badblocks run lock.

    Returns the lock fd (caller must unlock+close) or None when the lock is
    busy (a worker or a parallel start owns session state) or unavailable.
    """
    try:
        lock_fd = os.open(_BADBLOCKS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        return None
    return lock_fd


def _badblocks_import_results(status: dict) -> int:
    """Translate the `badblocks -o` block list into surface sector records.

    badblocks reports bad blocks in units of the physical block size it was
    given; the surface file wants 512-byte LBAs, so lba = block * physical / 512.
    Appends ``{"kind": "sector", "lba": ..., "error": "badblocks"}`` to the
    device surface ndjson — the remap wizard then sees them as repair targets.
    Idempotent: already-recorded LBAs are skipped.
    Returns the number of appended records, 0 when the out-file was read but
    had no (new) blocks, None when the out-file could not be read at all.
    """
    try:
        device = str(status["device"])
        serial = str(status["serial"])
        out_file = Path(str(status["out_file"]))
        # out-файл нумеруется тестовым блоком, которым реально запускали
        # прогон (на больших дисках > physical); у старых сессий ключа
        # нет — блок тогда равен physical.
        physical = int(status.get("test_block") or status["physical"])
    except (KeyError, TypeError, ValueError):
        return 0
    blocks: set[int] = set()
    try:
        for line in out_file.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                blocks.add(int(line))
            except ValueError:
                continue
    except OSError:
        return None
    if not blocks:
        return 0
    surface_path = _surface_result_path(device, serial)
    existing: set[int] = set()
    has_meta = False
    try:
        with surface_path.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("kind") == "meta":
                    has_meta = True
                if rec.get("kind") == "sector" and "error" in rec:
                    # LBA с ЛЮБОЙ ошибкой уже известен — импорт не должен
                    # писать его повторно (иначе ремап прощёлкает сектор
                    # дважды, а bad-счётчик завысится).
                    try:
                        existing.add(int(rec["lba"]))
                    except (TypeError, ValueError, KeyError):
                        continue
    except OSError:
        pass
    # Сбойный блок badblocks'а покрывает physical/512 логических секторов —
    # импортируем весь экстент: ремап сам прочитает каждый LBA и
    # пропустит читаемые (skipped_readable), так что под запись попадёт
    # именно сбойный сектор, где бы в блоке он ни был.
    ratio = max(1, physical // 512)
    new_lbas = sorted(
        lba for b in blocks
        for lba in range(b * ratio, b * ratio + ratio)
        if lba not in existing
    )
    if not new_lbas:
        return 0
    try:
        _SURFACE_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
        with surface_path.open("a", encoding="utf-8") as fh:
            try:
                os.chmod(surface_path, 0o644)  # GUI reads the result without root
            except OSError:
                pass
            if not has_meta:
                # Файл только с sector-записями: summarize() не находит
                # serial → maintenance отвергает его как чужой. Пишем
                # meta, чтобы файл привязался к этому диску.
                fh.write(json.dumps({
                    "kind": "meta", "device": device, "serial": serial,
                    "total_blocks": 0, "imported": "badblocks",
                }) + "\n")
            for lba in new_lbas:
                fh.write(json.dumps({"kind": "sector", "lba": lba,
                                     "error": "badblocks"}) + "\n")
    except OSError:
        return None  # append failed — must not mark the session as imported
    return len(new_lbas)


_ERASE_BLOCK = 4 * 1024 * 1024
_ERASE_CHUNK = 64 * 1024         # шаг обхода участка, который не записался
_ERASE_MAX_FAILED = 1000         # столько отказов подряд и вразбивку — диск умирает
_ERASE_VERIFY_POINTS = 200
_BLKRRPART = 0x125F


def _erase_stop_requested() -> bool:
    """Программа закрыла свой конец stdin (кнопка «Остановить» или сбой)."""
    ready, _w, _x = select.select([0], [], [], 0)
    return bool(ready)


def _erase_open(device: str, serial: str, size: int, *,
                media_state: str | None = None,
                media_mark: str | None = None,
                logger: logging.Logger | None = None
                ) -> tuple[int, str | None]:
    """Открыть диск для стирания: (fd, None) или (-1, код отказа).

    O_EXCL — последний рубеж: ядро не отдаст диск, если хоть один раздел
    подключён, занят под подкачку, RAID, LVM или шифрование.
    """
    mounts = _get_mounts_for_device(device)
    if any(m.get("mountpoint") in _SYSTEM_MOUNTPOINTS for m in mounts):
        return -1, "system_disk_blocked"
    if mounts:
        return -1, "device_mounted"
    try:
        fd = os.open(device, os.O_RDWR | os.O_EXCL | os.O_DIRECT)
    except OSError as exc:
        return -1, "device_busy" if exc.errno == errno.EBUSY else "open_failed"
    # Личность диска сверяем ПОСЛЕ захвата: до него имя могло перейти другому.
    # Для съёмного носителя это media-<diskseq>-<size>-<boot>, не номер ридера.
    actual = _device_identity(device)
    if not actual or actual.strip() != serial.strip():
        err = "serial_mismatch" if actual else "serial_unknown"
    elif os.lseek(fd, 0, os.SEEK_END) != size:
        err = "size_mismatch"
    elif not _device_path_same(fd, device):
        err = "device_changed"
    else:
        # Ридер, называющий себя несъёмным, и smartctl-номер ридера пройдут
        # проверки выше — поэтому состояние и метки сверяем отдельно.
        err = _media_guard(device, media_state, media_mark, logger)
        if err is None:
            return fd, None
    os.close(fd)
    return -1, err


def _erase_write(fd: int, size: int, progress) -> tuple[int, int, str | None]:
    """Записать нули от начала до конца: (пройдено, не записано байт, причина стопа)."""
    zeros = mmap.mmap(-1, _ERASE_BLOCK)
    pos = failed = 0
    while pos < size:
        if _erase_stop_requested() or not progress(pos, failed):
            return pos, failed, "stopped"
        want = min(_ERASE_BLOCK, size - pos)
        try:
            done = os.pwrite(fd, memoryview(zeros)[:want], pos)
            if done <= 0:
                return pos, failed, "write_failed"
            pos += done
            continue
        except OSError as exc:
            if exc.errno not in (errno.EIO, errno.EREMOTEIO, errno.ENODATA):
                return pos, failed, "device_gone"
        for off in range(pos, pos + want, _ERASE_CHUNK):
            if _erase_stop_requested():
                return off, failed, "stopped"
            part = min(_ERASE_CHUNK, pos + want - off)
            try:
                if os.pwrite(fd, memoryview(zeros)[:part], off) != part:
                    failed += part
            except OSError:
                failed += part
            if failed >= _ERASE_MAX_FAILED * _ERASE_CHUNK:
                return off, failed, "disk_failing"
        pos += want
    return pos, failed, None


def _erase_verify(fd: int, size: int) -> int | None:
    """Прочитать точки по всему диску; сколько из них не нулевые или не читаются.

    None — остановлено, проверка не закончена."""
    span = min(_ERASE_CHUNK, size)
    buf = mmap.mmap(-1, span)
    bad = 0
    for i in range(_ERASE_VERIFY_POINTS):
        if _erase_stop_requested():
            return None
        off = (size - span) * i // (_ERASE_VERIFY_POINTS - 1) // 4096 * 4096
        try:
            got = os.preadv(fd, [buf], off)
            if got <= 0 or any(buf[:got]):
                bad += 1
        except OSError:
            bad += 1
    return bad


def _cmd_disk_erase(device: str, serial: str, size: int,
                    logger: logging.Logger,
                    media_state: str | None = None,
                    media_mark: str | None = None) -> int:
    """БЕЗВОЗВРАТНО записать нули на весь диск.

    Работает на переднем плане: прогресс строками JSON в stdout, остановка —
    закрытием stdin. Падение программы тем самым останавливает стирание.
    """
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device"}, 2)
    if not serial.strip() or size <= 0:
        return _emit({"ok": False, "error": "serial_unknown"}, 2)
    lock_fd, lock_err = _try_device_op_lock(device)
    if lock_fd is None:
        return _emit({"ok": False, "error": lock_err or "lock_failed"}, 2)
    try:
        fd, err = _erase_open(device, serial, size, media_state=media_state,
                              media_mark=media_mark, logger=logger)
        if err:
            logger.warning("disk-erase refused device=%s: %s", device, err)
            return _emit({"ok": False, "error": err}, 2)
        logger.warning("disk-erase START device=%s serial=%s uid=%s",
                       device, serial, os.getuid())
        last = [0.0]

        def progress(pos: int, failed: int) -> bool:
            now = time.monotonic()
            if now - last[0] < 1.0:
                return True
            last[0] = now
            try:
                _emit({"progress": pos, "failed": failed})
                sys.stdout.flush()
                return True
            except OSError:          # читать прогресс больше некому
                return False

        bad_points = None
        try:
            pos, failed, stop = _erase_write(fd, size, progress)
            try:
                os.fsync(fd)
            except OSError:
                stop = stop or "write_failed"
            if stop is None:
                bad_points = _erase_verify(fd, size)
                if bad_points is None:
                    stop = "stopped"
            try:
                fcntl.ioctl(fd, _BLKRRPART)     # система забудет старые разделы
            except OSError:
                pass
        finally:
            os.close(fd)
        logger.warning("disk-erase END device=%s pos=%d failed=%d stop=%s bad=%s",
                       device, pos, failed, stop, bad_points)
        return _emit({
            "ok": stop is None and not failed and not bad_points,
            "started": True, "error": stop, "erased": pos, "size": size,
            "failed_bytes": failed, "verify_bad": bad_points}, 0)
    finally:
        _release_device_op_lock(lock_fd)


def _cmd_badblocks_start(device: str, serial: str, logger: logging.Logger,
                         media_state: str | None = None,
                         media_mark: str | None = None) -> int:
    """Start detached non-destructive read-write test (internal badblocks-run)."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    actual = _device_identity(device)
    if actual is None:
        return _emit({"ok": False, "error": "serial_unknown", "device": device}, 2)
    if actual.strip() != str(serial).strip():
        return _emit(
            {"ok": False, "error": "serial_mismatch", "device": device, "details": actual},
            2,
        )
    usb_state = _device_via_usb(device)
    if usb_state is None:
        return _emit({"ok": False, "error": "transport_unknown", "device": device}, 2)
    mounts = _get_mounts_for_device(device)
    ok, err = _validate_badblocks(mounts=mounts, via_usb=usb_state)
    if not ok:
        return _emit(
            {"ok": False, "error": err, "device": device, "mount_points": mounts},
            2,
        )
    media_err = _media_guard(device, media_state, media_mark, logger)
    if media_err is not None:
        return _emit(
            {"ok": False, "error": media_err, "device": device}, 2)

    # Fast path outside the lock: the worker holds _BADBLOCKS_LOCK_FILE for
    # the WHOLE run, so a blocking flock here would hang for hours — check
    # the live session first.
    session = _read_badblocks_session()
    if session is not None and _verify_badblocks_session(session):
        return _emit(
            {"ok": False, "error": "already_running", "pid": int(session["pid"])},
            2,
        )

    # Serialize check+spawn under an exclusive lock (same as surface-scan),
    # but with a bounded wait — the lock may be held by a running worker.
    try:
        _ensure_recovery_dir()
        lock_fd = os.open(_BADBLOCKS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        return _emit({"ok": False, "error": "lock_failed", "details": str(exc)}, 1)
    try:
        if not _acquire_badblocks_lock(lock_fd):
            return _emit({"ok": False, "error": "lock_busy"}, 2)

        session = _read_badblocks_session()
        if session is not None and _verify_badblocks_session(session):
            return _emit(
                {"ok": False, "error": "already_running", "pid": int(session["pid"])},
                2,
            )
        _clear_badblocks_session()

        # A finished-but-unimported session must not lose its results when a
        # new run starts — import it first; a failed import refuses the start
        # and keeps the files rather than silently discarding them. A run
        # that died before spawning badblocks left no .out — nothing to
        # import, so it must NOT block new starts forever.
        prev = _read_badblocks_status()
        if (prev and prev.get("state") == "done" and not prev.get("imported")
                and _badblocks_has_pending_results(prev)):
            if _badblocks_import_results(prev) is None:
                return _emit(
                    {"ok": False, "error": "import_failed",
                     "details": "previous run's results could not be imported"},
                    1,
                )

        # Fast path: refuse while another per-device op (surface scan,
        # sector remap, recovery copy) owns this disk — the worker re-takes
        # the same lock for the whole run, this only fails the start early
        # instead of letting the spawned worker report the refusal.
        probe_fd, probe_err = _try_device_op_lock(device)
        if probe_fd is None:
            return _emit(
                {"ok": False, "error": probe_err or "lock_failed",
                 "device": device},
                2 if probe_err == "device_busy" else 1,
            )
        _release_device_op_lock(probe_fd)

        _BADBLOCKS_STATUS_FILE.unlink(missing_ok=True)

        out_path = _badblocks_out_path(device)
        out_path.unlink(missing_ok=True)  # a stale block list is never reused

        # Announce the run BEFORE spawning: until the worker writes its own
        # status, an unprivileged status call would otherwise read nothing
        # and report "not running".
        _write_badblocks_status(
            state="starting",
            device=device,
            serial=str(serial),
            out_file=str(out_path),
        )

        runner_argv = [
            sys.executable,
            str(Path(__file__).resolve()),
            "badblocks-run",
            "--device", device,
            "--serial", str(serial),
        ]
        if media_state is not None:
            runner_argv += ["--media-state", str(media_state)]
        if media_mark is not None:
            runner_argv += ["--media-mark", str(media_mark)]
        logger.warning(
            "badblocks-start device=%s serial=%s out=%s uid=%s",
            device, serial, out_path, os.getuid(),
        )
        try:
            with open(f"{out_path}.log", "a", encoding="utf-8") as log_fh:
                proc = subprocess.Popen(
                    runner_argv,
                    stdout=log_fh,
                    stderr=log_fh,
                    start_new_session=True,
                )
            _write_badblocks_status(pid=proc.pid)
            if not _write_badblocks_session(
                pid=proc.pid,
                device=device,
                serial=str(serial),
                out_file=str(out_path),
                runner_argv=runner_argv,
            ):
                # Graceful stop: an instant SIGKILL could leave a test pattern
                # inside a user data block mid-restore.
                _graceful_stop_process(proc.pid)
                _write_badblocks_status(
                    state="done", exit_code=None, error="session_write_failed",
                )
                return _emit({"ok": False, "error": "session_write_failed"}, 1)
            return _emit({"ok": True, "pid": proc.pid, "out_file": str(out_path)}, 0)
        except Exception as exc:
            logger.error("badblocks-start failed: %s", exc)
            return _emit({"ok": False, "error": "start_failed", "details": str(exc)}, 1)
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _cmd_badblocks_run(device: str, serial: str, logger: logging.Logger,
                       media_state: str | None = None,
                       media_mark: str | None = None) -> int:
    """Internal supervisor: run badblocks and record progress/exit code.

    Reachable via pkexec — re-validates every parameter itself, then holds
    _BADBLOCKS_LOCK_FILE for the whole run and only proceeds when the
    recorded session describes THIS process: two workers can never run in
    parallel and a stray pkexec call is refused.
    """
    if not _validate_device(device) or _validate_partition(device):
        logger.error("badblocks-run: invalid device %r", device)
        return 2
    actual = _device_identity(device)
    if actual is None or actual.strip() != str(serial).strip():
        logger.error("badblocks-run: serial mismatch for %s", device)
        return 2
    usb_state = _device_via_usb(device)
    if usb_state is None:
        logger.error("badblocks-run: transport unknown for %s", device)
        return 2
    mounts = _get_mounts_for_device(device)
    ok, err = _validate_badblocks(mounts=mounts, via_usb=usb_state)
    if not ok:
        logger.error("badblocks-run: guard refused: %s", err)
        return 2

    try:
        _ensure_recovery_dir()
        _SURFACE_DIR.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chmod(_SURFACE_DIR, 0o755)
    except OSError as exc:
        logger.error("badblocks-run: cannot create state dir: %s", exc)
        return 1
    try:
        lock_fd = os.open(_BADBLOCKS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        logger.error("badblocks-run: cannot open lock: %s", exc)
        return 2
    op_lock_fd: Optional[int] = None
    excl_fd: Optional[int] = None
    try:
        # start holds this lock while spawning us — wait briefly, but refuse
        # when another worker already owns it.
        if not _acquire_badblocks_lock(lock_fd):
            logger.error("badblocks-run: another instance holds the lock")
            return 2
        session = _read_badblocks_session()
        try:
            session_pid = int(session["pid"]) if session else -1
        except (TypeError, ValueError, KeyError):
            session_pid = -1
        if session_pid != os.getpid():
            logger.error(
                "badblocks-run: session describes pid=%s, this pid=%s — refused",
                session_pid, os.getpid(),
            )
            return 2

        # Shared per-device op lock for the WHOLE child run (same mechanism
        # as surface-scan/sector-remap/recovery): badblocks -n writes a test
        # pattern to the disk, so a concurrent scan/remap/copy on the same
        # device must see it as busy — and we must refuse while one holds it.
        op_lock_fd, op_err = _try_device_op_lock(device)
        if op_lock_fd is None:
            rc_refused = 2 if op_err == "device_busy" else 1
            logger.error(
                "badblocks-run: %s on %s — refusing", op_err, device)
            _write_badblocks_status(
                state="done", exit_code=rc_refused,
                error=op_err or "device_busy",
                no_results=True,
            )
            return rc_refused

        # Kernel-exclusive claim for the whole child lifetime: the flock
        # above coordinates only OUR ops — nothing stops a third party
        # mounting a partition mid-run while badblocks -n restores saved
        # blocks over live filesystem data. O_EXCL blocks mount(2) (and
        # other exclusive claims); ordinary opens — including the child's
        # own device open — still work.
        try:
            excl_fd = os.open(device, os.O_RDONLY | os.O_EXCL)
        except OSError as exc:
            err = "device_busy" if exc.errno == errno.EBUSY else "open_failed"
            logger.error("badblocks-run: exclusive claim on %s failed: %s",
                         device, exc)
            _write_badblocks_status(
                state="done", exit_code=2, error=err, no_results=True)
            return 2

        # S/N проверялся ДО локов и эксклюзивного open — подмена диска в
        # этом окне дала бы fd и путь на замену одновременно, и
        # _device_path_same не спасает. Перепроверяем серийник ПОСЛЕ
        # захвата — он читается с устройства, открытого сейчас.
        actual_now = _device_identity(device)
        if actual_now is None or actual_now.strip() != str(serial).strip():
            logger.error(
                "badblocks-run: serial changed between checks: %r != %r",
                actual_now, serial)
            _write_badblocks_status(
                state="done", exit_code=2, error="serial_mismatch",
                no_results=True)
            return 2
        media_err = _media_guard(device, media_state, media_mark, logger)
        if media_err is not None:
            logger.error("badblocks-run: media guard refused for %s", device)
            _write_badblocks_status(
                state="done", exit_code=2, error=media_err,
                no_results=True)
            return 2

        logical = _sysfs_int(device, "queue/logical_block_size", 512)
        physical = _sysfs_int(device, "queue/physical_block_size", logical)
        if physical <= 0:
            physical = 512
        # sysfs size — в 512-байтных секторах; блок считаем по реальной
        # ёмкости, иначе на >2TiB прогон упал бы на старте.
        size_sectors = _sysfs_int(device, "size", 0)
        test_block = _badblocks_test_block(logical, physical, size_sectors)

        out_path = _badblocks_out_path(device)
        # Ребёнок работает через /proc/self/fd/N уже открытого O_EXCL
        # дескриптора (pass_fds ниже): подмена /dev/sdX между нашей
        # проверкой и его open() исключена — он откроет ТО ЖЕ устройство.
        dev_arg = (f"/proc/self/fd/{excl_fd}"
                   if excl_fd is not None else device)
        argv = _badblocks_argv(test_block, str(out_path), dev_arg)
        logger.warning("badblocks-run argv=%s uid=%s", argv, os.getuid())

        import signal as _signal

        # Обработчики ДО spawn: сигнал, пришедший в окне между Popen и
        # установкой обработчика, убивал бы supervisor'а — op-lock и
        # O_EXCL отпускались, пока badblocks ещё восстанавливал данные.
        child_holder: dict = {"proc": None, "pending": None}

        def _forward(signum, _frame):
            _write_badblocks_status(stop_requested=True)
            child_holder["pending"] = signum
            proc = child_holder["proc"]
            if proc is not None:
                try:
                    proc.send_signal(signum)
                except Exception:
                    pass

        prev_int = _signal.signal(_signal.SIGINT, _forward)
        prev_term = _signal.signal(_signal.SIGTERM, _forward)

        _write_badblocks_status(
            state="running",
            percent=0.0,
            pid=os.getpid(),
            device=device,
            serial=str(serial),
            out_file=str(out_path),
            physical=physical,
            test_block=test_block,
            started_at=datetime.now(timezone.utc).isoformat(),
        )
        # Гарда подмены: между проверкой S/N и spawn /dev/sdX мог получить
        # другое устройство — badblocks -n писал бы на чужой диск.
        if not _device_path_same(excl_fd, device):
            _signal.signal(_signal.SIGINT, prev_int)
            _signal.signal(_signal.SIGTERM, prev_term)
            logger.error("badblocks-run: %s re-pointed to another device", device)
            _write_badblocks_status(
                state="done", exit_code=2, error="device_changed",
                no_results=True)
            return 2
        try:
            # Локи и O_EXCL наследуются ребёнком: flock/O_EXCL живут в
            # open file description — если супервизор умрёт сам по себе,
            # защиты удержит живой badblocks до своего выхода, а не
            # исчезнут, пока он ещё пишет на диск.
            child = subprocess.Popen(
                argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                pass_fds=tuple(
                    fd for fd in (lock_fd, op_lock_fd, excl_fd)
                    if fd is not None))
            child_holder["proc"] = child
            # Отмена в окне spawn: записана обработчиком — доставляем
            # ребёнку сразу после биндинга, не теряем.
            if child_holder["pending"] is not None:
                try:
                    child.send_signal(child_holder["pending"])
                except Exception:
                    pass
        except FileNotFoundError:
            _signal.signal(_signal.SIGINT, prev_int)
            _signal.signal(_signal.SIGTERM, prev_term)
            logger.error("badblocks-run: badblocks binary not found")
            _write_badblocks_status(
                state="done", exit_code=127, error="badblocks_not_found",
                no_results=True,
            )
            return 127
        except OSError as exc:
            _signal.signal(_signal.SIGINT, prev_int)
            _signal.signal(_signal.SIGTERM, prev_term)
            logger.error("badblocks-run: spawn failed: %s", exc)
            _write_badblocks_status(
                state="done", exit_code=1, error=str(exc), no_results=True,
            )
            return 1

        # badblocks -s reports "NN.NN% done, h:mm elapsed" on stderr/stdout,
        # separated by \r or \n — read raw chunks and regex the last percent.
        tail = b""
        last_write = 0.0
        last_percent = 0.0
        out_broken = False
        stream = child.stdout
        out_buf = getattr(sys.stdout, "buffer", None)
        try:
            while True:
                chunk = (stream.read1(8192)
                         if hasattr(stream, "read1") else stream.read(8192))
                if not chunk:
                    break
                # A broken log stream must not kill the drain loop — the
                # child's pipe still has to be emptied or it blocks.
                if not out_broken:
                    try:
                        if out_buf is not None:
                            out_buf.write(chunk)
                            out_buf.flush()
                        else:
                            sys.stdout.write(chunk.decode("utf-8", errors="replace"))
                            sys.stdout.flush()
                    except Exception as exc:
                        out_broken = True
                        logger.error("badblocks-run: log write failed: %s", exc)
                tail = (tail + chunk)[-4096:]
                found = _BADBLOCKS_PROGRESS_RE.findall(tail)
                if not found:
                    continue
                try:
                    percent = float(found[-1])
                except ValueError:
                    continue
                now = time.monotonic()
                if percent != last_percent and now - last_write >= 1.0:
                    _write_badblocks_status(percent=percent)
                    last_write = now
                    last_percent = percent
        except Exception as exc:
            logger.error("badblocks-run: progress read failed: %s", exc)
        try:
            # Handlers stay forwarded until the child is confirmed gone —
            # a stop arriving during wait must still reach badblocks.
            rc = child.wait()
        finally:
            _signal.signal(_signal.SIGINT, prev_int)
            _signal.signal(_signal.SIGTERM, prev_term)

        bad_blocks = 0
        try:
            bad_blocks = sum(
                1 for line in out_path.read_text(
                    encoding="utf-8", errors="replace"
                ).splitlines()
                if line.strip()
            )
        except OSError:
            pass
        _write_badblocks_status(
            state="done",
            percent=100.0 if rc == 0 else last_percent,
            exit_code=int(rc),
            bad_blocks=bad_blocks,
            finished_at=datetime.now(timezone.utc).isoformat(),
        )
        # Import the block list into the device surface file right here —
        # the GUI may never poll status again after finishing.
        added = _badblocks_import_results({
            "device": device,
            "serial": str(serial),
            "out_file": str(out_path),
            "physical": physical,
            "test_block": test_block,
        })
        if added is not None:
            _write_badblocks_status(imported=True, imported_lbas=added)
        return int(rc)
    finally:
        if excl_fd is not None:
            os.close(excl_fd)
        if op_lock_fd is not None:
            _release_device_op_lock(op_lock_fd)
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _cmd_badblocks_status(logger: logging.Logger) -> int:
    status = _read_badblocks_status()
    session = _read_badblocks_session()
    if session is not None:
        pid = int(session["pid"])
        if _verify_badblocks_session(session):
            payload = {"ok": True, "running": True, "pid": pid}
            if status:
                payload["percent"] = status.get("percent")
                if status.get("message"):
                    payload["message"] = status["message"]
            return _emit(payload, 0)
        _clear_badblocks_session_if_same(session)
        logger.info("badblocks-status: stale session for pid=%d — not running", pid)

    # No live session (or a stale one was cleared): the status file is
    # user-readable — trust it when it marks a run in progress AND the pid
    # it names is a live badblocks-run worker. Covers the unprivileged
    # path where the root-only session file cannot be read at all.
    if status and status.get("state") in ("running", "starting"):
        try:
            spid = int(status.get("pid") or 0)
        except (TypeError, ValueError):
            spid = 0
        if spid > 0 and _verify_badblocks_pid(spid):
            payload = {"ok": True, "running": True, "pid": spid}
            if status.get("percent") is not None:
                payload["percent"] = status.get("percent")
            if status.get("message"):
                payload["message"] = status["message"]
            return _emit(payload, 0)

    if status is None and session is None:
        # Nothing recorded at all — the caller must NOT treat this as a
        # finished run (the worker may simply not have reported yet).
        return _emit({"ok": True, "running": None, "note": "unknown"}, 0)

    # Not running: report the recorded outcome and import the block list
    # into the device surface file (idempotent — "imported" flag + dedupe).
    # A failed/unreadable out-file (added is None) does NOT mark imported —
    # the next status/start call retries. A run that never produced results
    # has nothing to retry, so no status write at all — a lock-free
    # 'imported' write could race a parallel start replacing the file.
    if (status and status.get("state") == "done" and not status.get("imported")
            and _badblocks_has_pending_results(status)):
        lock_fd = _try_badblocks_lock()
        if lock_fd is not None:
            try:
                # Re-read under the lock — a parallel start may already have
                # replaced the status file with a fresh run's data; the
                # running/not-running answer must be re-evaluated on the
                # fresh snapshot, not the stale one. A file that VANISHED in
                # between (parallel badblocks-clear) or became unreadable
                # means nothing to mark — writing 'imported' would recreate
                # a state-less status file. Answer from the local snapshot
                # instead: a finished run keeps its note/exit_code/
                # bad_blocks rather than collapsing to a bare «прервана».
                fresh = _read_badblocks_status()
                if fresh is None:
                    logger.info(
                        "badblocks-status: %s under lock — answering "
                        "from local snapshot",
                        "vanished" if not _BADBLOCKS_STATUS_FILE.exists()
                        else "unreadable",
                    )
                    # keep `status` = local snapshot; skip import/write —
                    # a file that is gone or unreadable must not be
                    # recreated by a bare 'imported' marker.
                else:
                    status = fresh
                    if status.get("state") in ("running", "starting"):
                        try:
                            fpid = int(status.get("pid") or 0)
                        except (TypeError, ValueError):
                            fpid = 0
                        if fpid > 0 and _verify_badblocks_pid(fpid):
                            payload = {"ok": True, "running": True, "pid": fpid}
                            if status.get("percent") is not None:
                                payload["percent"] = status.get("percent")
                            if status.get("message"):
                                payload["message"] = status["message"]
                            return _emit(payload, 0)
                    elif (status.get("state") == "done"
                            and not status.get("imported")
                            and _badblocks_has_pending_results(status)):
                        added = _badblocks_import_results(status)
                        if added is not None:
                            _write_badblocks_status(
                                imported=True, imported_lbas=added)
                            status["imported"] = True
                            status["imported_lbas"] = added
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)
    payload: Dict[str, Any] = {"ok": True, "running": False}
    if status:
        # pid терминальной записи — мастер сверяет его со своим run_pid,
        # иначе запоздалый опрос A может принять итог запущенной после него
        # проверки B за свой результат.
        if status.get("pid") is not None:
            payload["pid"] = status["pid"]
        payload["note"] = "finished" if status.get("state") == "done" else "stale_session"
        payload["exit_code"] = status.get("exit_code")
        payload["bad_blocks"] = status.get("bad_blocks", 0)
        if status.get("stop_requested"):
            payload["stop_requested"] = True
        if status.get("imported_lbas") is not None:
            payload["imported_lbas"] = status["imported_lbas"]
        if status.get("error"):
            payload["error"] = status["error"]
        if (status.get("state") == "done" and not status.get("imported")
                and _badblocks_has_pending_results(status)):
            # .out есть, но не импортирован (нет прав/лок занят) — UI может
            # предупредить, что результаты проверки ещё не на карте диска.
            payload["import_pending"] = True
    return _emit(payload, 0)


def _cmd_badblocks_clear(logger: logging.Logger) -> int:
    """Explicitly discard a stuck badblocks status + un-imported .out.

    Escape hatch for a pending .out that can never be imported: unlike the
    import gate in badblocks-start (which preserves data), this command is
    an explicit acknowledgement that the recorded results may be lost.
    Refuses while a run is active.
    """
    session = _read_badblocks_session()
    if session is not None and _verify_badblocks_session(session):
        return _emit(
            {"ok": False, "error": "already_running", "pid": int(session["pid"])},
            2,
        )
    try:
        _ensure_recovery_dir()
        lock_fd = os.open(_BADBLOCKS_LOCK_FILE, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        return _emit({"ok": False, "error": "lock_failed", "details": str(exc)}, 1)
    try:
        if not _acquire_badblocks_lock(lock_fd):
            return _emit({"ok": False, "error": "lock_busy"}, 2)
        session = _read_badblocks_session()
        if session is not None and _verify_badblocks_session(session):
            return _emit(
                {"ok": False, "error": "already_running",
                 "pid": int(session["pid"])},
                2,
            )
        _clear_badblocks_session()
        removed = 0
        try:
            _BADBLOCKS_STATUS_FILE.unlink(missing_ok=True)
            status_removed = True
        except OSError as exc:
            # a stubborn status file must not abort the cleanup — but the
            # failure is logged and reported, not silently swallowed
            status_removed = False
            logger.warning("badblocks-clear: status unlink failed: %s", exc)
        try:
            artifacts = sorted(_RECOVERY_DIR.glob("badblocks.*.out*"))
        except OSError:
            artifacts = []
        for path in artifacts:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        logger.warning("badblocks-clear: removed %d artifact(s)", removed)
        return _emit(
            {"ok": True, "removed": removed,
             "status_removed": status_removed},
            0,
        )
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def _cmd_refresh_stop(logger: logging.Logger,
                      expect_pid: Optional[int] = None,
                      expect_token: Optional[str] = None) -> int:
    """Мягкая остановка refresh-run: SIGTERM → цикл прерывается между
    блоками, helper делает fsync и финальную запись, лок отпускается
    штатно. Жёсткое убийство (subprocess timeout) разрывало запись."""
    session = _read_refresh_session()
    if session is None:
        return _emit({"ok": True, "note": "no_running_refresh"}, 0)
    pid = int(session["pid"])
    if expect_pid is not None and pid != int(expect_pid):
        logger.warning(
            "refresh-stop: expect_pid=%s but session pid=%d — refused",
            expect_pid, pid,
        )
        return _emit({"ok": False, "error": "stale_session", "pid": pid}, 2)
    if (expect_token is not None
            and session.get("token") != expect_token):
        logger.warning(
            "refresh-stop: session token mismatch (pid=%d) — refused", pid)
        return _emit({"ok": False, "error": "stale_session", "pid": pid}, 2)
    if not _verify_refresh_session(session):
        _clear_refresh_session()
        logger.warning("refresh-stop: stale session for pid=%d — cleared", pid)
        return _emit({"ok": True, "note": "stale_session_cleared", "pid": pid}, 0)
    try:
        os.kill(pid, signal.SIGTERM)
        logger.info("refresh-stop: SIGTERM sent to pid=%d", pid)
        return _emit({"ok": True, "pid": pid, "action": "SIGTERM"}, 0)
    except ProcessLookupError:
        _clear_refresh_session()
        return _emit({"ok": True, "note": "process_already_gone"}, 0)
    except OSError as exc:
        return _emit({"ok": False, "error": "stop_failed", "details": str(exc)}, 1)


def _cmd_badblocks_stop(logger: logging.Logger,
                        expect_pid: Optional[int] = None) -> int:
    session = _read_badblocks_session()
    if session is None:
        return _emit({"ok": True, "note": "no_running_scan"}, 0)
    pid = int(session["pid"])
    if expect_pid is not None and pid != int(expect_pid):
        # The session belongs to ANOTHER run — a blind killpg would kill a
        # foreign check. Refusing costs nothing: ours is already gone.
        # Checked BEFORE liveness on purpose: a stale FOREIGN session is
        # left alone — it is not ours to clean up.
        logger.warning(
            "badblocks-stop: expect_pid=%s but session pid=%d — refused",
            expect_pid, pid,
        )
        return _emit({"ok": False, "error": "stale_session", "pid": pid}, 2)
    if not _verify_badblocks_session(session):
        _clear_badblocks_session_if_same(session)
        logger.warning("badblocks-stop: stale session for pid=%d — cleared", pid)
        return _emit({"ok": True, "note": "stale_session_cleared", "pid": pid}, 0)
    try:
        # The worker runs in its own session (start_new_session → pgid == pid).
        os.killpg(pid, signal.SIGTERM)
        logger.info("badblocks-stop: SIGTERM sent to pgid=%d", pid)
        return _emit({"ok": True, "pid": pid, "action": "SIGTERM"}, 0)
    except ProcessLookupError:
        _clear_badblocks_session_if_same(session)
        return _emit({"ok": True, "note": "process_already_gone"}, 0)
    except OSError as exc:
        return _emit({"ok": False, "error": "stop_failed", "details": str(exc)}, 1)


# ---------------------------------------------------------------------------
# lba-to-file (read-only): map a 512-byte LBA to files via debugfs/ntfscluster
# ---------------------------------------------------------------------------

_LBA_TO_FILE_MODULE = None


def _lba_to_file_candidates() -> list[Path]:
    """Search paths for core/lba_to_file.py: repo layout and installed deb layout.

    Repo:   scripts/diskmanager-helper.py -> ../core/lba_to_file.py
    Installed: /usr/libexec/diskmanager-helper.py -> /opt/diskmanager/core/
    (приложение ставится в /opt/diskmanager, helper — в /usr/libexec).
    """
    here = Path(__file__).resolve()
    return [
        here.parent.parent / "core" / "lba_to_file.py",
        here.parent / "core" / "lba_to_file.py",
        here.with_name("lba_to_file.py"),
        Path("/opt/diskmanager/core/lba_to_file.py"),
    ]


def _load_lba_to_file():
    """Load core/lba_to_file.py (pure functions) next to the repo or the package."""
    global _LBA_TO_FILE_MODULE
    if _LBA_TO_FILE_MODULE is not None:
        return _LBA_TO_FILE_MODULE
    for cand in _lba_to_file_candidates():
        if cand.exists():
            spec = importlib.util.spec_from_file_location("lba_to_file", cand)
            if spec is None or spec.loader is None:
                continue
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _LBA_TO_FILE_MODULE = mod
            return mod
    return None


def _partition_start(partition: str) -> int | None:
    """Partition start in 512-byte sectors from sysfs."""
    part = Path(partition).name
    m = re.match(r"^(.*?)(?:p)?\d+$", part)
    if not m:
        return None
    disk = m.group(1)
    try:
        return int((Path("/sys/block") / disk / part / "start").read_text().strip())
    except (OSError, ValueError):
        return None


def _partition_fs_type(partition: str) -> str:
    try:
        proc = subprocess.run(
            ["blkid", "-o", "value", "-s", "TYPE", partition],
            capture_output=True, text=True, timeout=10, check=False,
        )
        if proc.returncode == 0:
            return (proc.stdout or "").strip().lower()
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    return ""


def _ext_block_size(partition: str) -> int | None:
    try:
        proc = subprocess.run(
            ["tune2fs", "-l", partition],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0:
        return None
    m = re.search(r"Block size:\s*(\d+)", proc.stdout or "")
    return int(m.group(1)) if m else None


def _debugfs_run(partition: str, request: str) -> tuple[bool, str]:
    """debugfs без -w — только чтение. (ok, stdout): ok=False при сбое запуска/rc."""
    try:
        proc = subprocess.run(
            ["debugfs", "-R", request, partition],
            capture_output=True, text=True, timeout=30, check=False,
            env={**os.environ, "LC_ALL": "C"},  # вывод парсится по англ. строкам
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False, ""
    if proc.returncode != 0:
        return False, proc.stdout or ""
    # debugfs пишет ошибку открытия ФС в stderr даже при rc=0; баннер версии
    # («debugfs 1.47.0 …») — не ошибка.
    err_lines = [
        ln for ln in (proc.stderr or "").splitlines()
        if ln.strip() and not ln.lstrip().startswith("debugfs ")
    ]
    if err_lines:
        return False, proc.stdout or ""
    return True, proc.stdout or ""


def _ext_block_in_use(partition: str, fs_block: int) -> bool | None:
    """debugfs testb: True — блок занят (в т.ч. метаданными), False — свободен,
    None — определить не удалось."""
    ok, out = _debugfs_run(partition, f"testb {fs_block}")
    if not ok:
        return None
    if "marked in use" in out:
        return True
    if "not in use" in out:
        return False
    return None


def _cmd_lba_to_file(partition: str, lba: int, logger: logging.Logger) -> int:
    """Read-only: which file occupies the filesystem block covering lba."""
    if not _validate_partition(partition):
        return _emit({"ok": False, "error": "invalid_partition", "details": partition}, 2)
    mod = _load_lba_to_file()
    if mod is None:
        return _emit({"ok": False, "error": "lba_module_missing"}, 1)
    part_start = _partition_start(partition)
    if part_start is None:
        return _emit({"ok": False, "error": "partition_start_unknown"}, 2)
    fs = _partition_fs_type(partition)
    if fs in ("ext2", "ext3", "ext4"):
        fs_block_size = _ext_block_size(partition)
        if not fs_block_size:
            return _emit({"ok": False, "error": "fs_block_size_unknown", "fs": fs}, 2)
        fs_block = mod.fs_block_for_lba(lba, part_start, fs_block_size)
        if fs_block is None:
            return _emit({"ok": False, "error": "lba_before_partition", "fs": fs}, 2)
        ok_icheck, out = _debugfs_run(partition, f"icheck {fs_block}")
        if not ok_icheck:
            return _emit({"ok": False, "error": "owner_check_failed",
                          "fs": fs, "details": "icheck"}, 1)
        icheck = mod.parse_debugfs_icheck(out)
        # Отличить «debugfs ответил, но блок не занят» ("<block not found>")
        # от «ответ пуст/нераспознан»: наличие строки <блок>\t<значение>.
        answered = any(
            ln.split("\t")[0].strip().isdigit() for ln in out.splitlines()[1:]
        )
        if not answered:
            return _emit({"ok": False, "error": "owner_check_failed",
                          "fs": fs, "details": "icheck_empty"}, 1)
        logger.warning("lba-to-file partition=%s lba=%s fs_block=%s inodes=%s",
                       partition, lba, fs_block, sorted(icheck.values()))
        ino = icheck.get(fs_block)
        if ino is None:
            # Владельца-inode нет — но блок может быть метаданными ФС
            # (суперблок, bitmap, таблица inode): проверяем занятость testb.
            in_use = _ext_block_in_use(partition, fs_block)
            if in_use is None:
                return _emit({"ok": False, "error": "owner_check_failed",
                              "fs": fs, "details": "testb"}, 1)
            if in_use:
                return _emit({"ok": True, "fs": fs, "files": [
                    {"lba": lba, "path": None, "owner": "metadata"}]}, 0)
            return _emit({"ok": True, "fs": fs,
                          "files": [{"lba": lba, "path": None}]}, 0)
        ok_ncheck, out = _debugfs_run(partition, f"ncheck {ino}")
        if not ok_ncheck:
            return _emit({"ok": False, "error": "owner_check_failed",
                          "fs": fs, "details": "ncheck"}, 1)
        ncheck = mod.parse_debugfs_ncheck(out)
        path = ncheck.get(ino)
        if not ncheck or path is None:
            return _emit({"ok": False, "error": "owner_check_failed",
                          "fs": fs, "details": "ncheck_empty"}, 1)
        return _emit({"ok": True, "fs": fs,
                      "files": [{"lba": lba, "path": path}]}, 0)
    if fs == "ntfs":
        vol_sector = lba - part_start
        if vol_sector < 0:
            return _emit({"ok": False, "error": "lba_before_partition", "fs": fs}, 2)
        try:
            proc = subprocess.run(
                ["ntfscluster", "-s", str(vol_sector), partition],
                capture_output=True, text=True, timeout=30, check=False,
                env={**os.environ, "LC_ALL": "C"},
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            return _emit({"ok": False, "error": "owner_check_failed",
                          "details": str(exc)}, 1)
        if proc.returncode != 0:
            return _emit({"ok": False, "error": "owner_check_failed",
                          "fs": fs, "details": (proc.stderr or "")[:200]}, 1)
        found = mod.parse_ntfscluster(proc.stdout or "")
        files = [{"lba": lba, "path": p} for p in found.values()] or [
            {"lba": lba, "path": None}
        ]
        return _emit({"ok": True, "fs": fs, "files": files}, 0)
    # xfs/btrfs/прочие: не умеем — UI покажет «не удалось определить».
    return _emit({"ok": True, "fs": fs or "unknown", "files": None}, 0)


# ---------------------------------------------------------------------------
# HDD power-management commands (hdparm, write-capable -> helper only)
# ---------------------------------------------------------------------------

def _parse_hdparm_apm(stdout: str) -> int | None:
    m = re.search(r"APM_level\s*=\s*(\d+)", stdout or "", flags=re.IGNORECASE)
    if not m:
        return None
    try:
        return int(m.group(1))
    except Exception:
        return None


def _cmd_power_get_state(device: str, logger: logging.Logger) -> int:
    """Read current power-management state from hdparm (APM query)."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    logger.info("power-get-state device=%s uid=%s", device, os.getuid())
    try:
        proc = subprocess.run(
            ["hdparm", "-B", device],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "hdparm_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)

    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    apm = _parse_hdparm_apm(stdout)
    ok = proc.returncode == 0 or apm is not None
    return _emit(
        {
            "ok": ok,
            "apm_level": apm,
            "returncode": proc.returncode,
            "stdout": stdout[:1200],
            "stderr": stderr[:400],
            "error": None if ok else "hdparm_query_failed",
        },
        0 if ok else 1,
    )


def _cmd_set_apm(device: str, level: int, logger: logging.Logger) -> int:
    """Apply hdparm -B level to a device."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if level < _APM_MIN or level > _APM_MAX:
        return _emit({"ok": False, "error": "invalid_apm_level", "details": level}, 2)
    logger.info("set-apm device=%s level=%s uid=%s", device, level, os.getuid())
    try:
        proc = subprocess.run(
            ["hdparm", "-B", str(level), device],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "hdparm_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    ok = proc.returncode == 0
    return _emit(
        {
            "ok": ok,
            "returncode": proc.returncode,
            "stdout": stdout[:1200],
            "stderr": stderr[:400],
            "error": None if ok else "hdparm_set_apm_failed",
        },
        0 if ok else 1,
    )


def _cmd_set_spindown(device: str, timeout_raw: int, logger: logging.Logger) -> int:
    """Apply hdparm -S timeout to a device."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if timeout_raw < _SPINDOWN_MIN or timeout_raw > _SPINDOWN_MAX:
        return _emit({"ok": False, "error": "invalid_spindown_timeout", "details": timeout_raw}, 2)
    logger.info("set-spindown device=%s timeout=%s uid=%s", device, timeout_raw, os.getuid())
    try:
        proc = subprocess.run(
            ["hdparm", "-S", str(timeout_raw), device],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "hdparm_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    ok = proc.returncode == 0
    return _emit(
        {
            "ok": ok,
            "returncode": proc.returncode,
            "stdout": stdout[:1200],
            "stderr": stderr[:400],
            "error": None if ok else "hdparm_set_spindown_failed",
        },
        0 if ok else 1,
    )


# ---------------------------------------------------------------------------
# Package install commands (TODO 10.5)
# ---------------------------------------------------------------------------

# Allowlists — no arbitrary packages / URLs / paths permitted
_APT_PACKAGE_ALLOWLIST: frozenset[str] = frozenset({
    "smartmontools",
    "policykit-1",
    "polkit",
    "sg3-utils",
    "nvme-cli",
    "gddrescue",
    "opensuperclone",
    "hdparm",
    "pciutils",
    "fio",
    "testdisk",
    "sleuthkit",
    "libraw-bin",
    "e2fsprogs",
    "xfsprogs",
    "btrfs-progs",
    "ntfs-3g",
    "f3",
})

_ALT_REPO_ALLOWLIST: frozenset[str] = frozenset({
    "opensuperclone",
})

# (hostname, required_path_prefix) — hostname compared exactly after
# IDNA normalization; path_prefix is a mandatory startswith on the URL path.
_ALT_URL_ALLOWLIST: tuple[tuple[str, str], ...] = (
    ("www.opensuperclone.com", "/dists"),
    ("ppa.launchpad.net", ""),
)

_DEB_CACHE_BASE = "/var/cache/diskmanager"

_DEB_PATH_PREFIX_ALLOWLIST: tuple[str, ...] = (
    "/var/cache/diskmanager/",
)

_MAX_DEB_BYTES = 512 * 1024 * 1024  # sanity cap for .deb downloads


def _resolve_allowed_cache_path(path: str) -> "str | None":
    """Return realpath(path) iff it resolves inside the deb cache dir.

    Rejects: empty/non-absolute paths, the base dir itself, symlinks, and
    any path escaping the base after symlink/'..' resolution.  Comparing
    raw strings against a prefix is unsafe: '/var/cache/diskmanager/../x'
    or a symlinked component would pass a naive startswith check.
    """
    if not path or not os.path.isabs(path):
        return None
    if os.path.islink(path):
        return None
    base = os.path.realpath(_DEB_CACHE_BASE)
    real = os.path.realpath(path)
    if real == base:
        return None
    try:
        if os.path.commonpath([real, base]) != base:
            return None
    except ValueError:
        return None
    return real


def _is_allowed_deb_path(path: str) -> bool:
    """True iff path is an in-cache location ending in .deb."""
    if not isinstance(path, str) or not path.endswith(".deb"):
        return False
    return _resolve_allowed_cache_path(path) is not None


def _is_allowed_repo_url(url: str) -> bool:
    """True iff url is https on an exact allowlisted host (+ path prefix).

    Exact hostname match after IDNA normalization defeats suffix tricks
    (ppa.launchpad.net.evil.com), userinfo smuggling (user@host) and
    Unicode homoglyphs.  Non-standard ports are rejected.  Whitespace /
    control characters are rejected too: the URL is embedded verbatim
    into sources.list.d, where a newline would inject extra deb lines.
    """
    if not url or not isinstance(url, str):
        return False
    if any(ord(c) < 0x21 or c == "\x7f" for c in url):
        return False
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if parts.scheme != "https":
        return False
    if parts.username or parts.password:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    if port is not None and port != 443:
        return False
    host = parts.hostname
    if not host:
        return False
    try:
        host_ascii = host.encode("idna").decode("ascii")
    except (UnicodeError, ValueError):
        return False
    for allowed_host, path_prefix in _ALT_URL_ALLOWLIST:
        if host_ascii != allowed_host:
            continue
        if path_prefix and not parts.path.startswith(path_prefix):
            continue
        return True
    return False

_VERIFIED_DEB_ALLOWLIST: dict[str, dict[str, str]] = {
    "opensuperclone": {
        "url": "https://github.com/ISpillMyDrink/OpenSuperClone/releases/download/v2.6.0/opensuperclone_2.6-1_amd64.deb",
        "sha256": "4f1a568a302d511e092929ba8e553f339d4f29ff3a9ebdbd4d687bf2e3f050be",
        "dest": "/var/cache/diskmanager/opensuperclone_2.6-1_amd64.deb",
    },
}


def _cmd_install_from_repo(package: str, logger: logging.Logger) -> int:
    """Install a package via apt-get install (allowlisted packages only)."""
    import shutil as _shutil
    import time as _time

    if package not in _APT_PACKAGE_ALLOWLIST:
        logger.error("install-from-repo: rejected package %r (not in allowlist)", package)
        return _emit({"ok": False, "error": "package_not_allowlisted", "package": package}, 2)

    if not _shutil.which("apt-get"):
        return _emit({"ok": False, "error": "apt_not_found"}, 2)

    logger.info("install-from-repo: installing %r uid=%s", package, os.getuid())
    t0 = _time.monotonic()
    try:
        env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}
        proc = subprocess.run(
            ["apt-get", "install", "-y", "--no-install-recommends", package],
            capture_output=True, text=True, timeout=300, env=env,
        )
        elapsed = round(_time.monotonic() - t0, 1)
        if proc.returncode == 0:
            logger.info("install-from-repo: success package=%r elapsed=%.1fs", package, elapsed)
            return _emit({"ok": True, "package": package, "elapsed_seconds": elapsed,
                          "stdout": proc.stdout.strip()[:2048]}, 0)
        logger.warning("install-from-repo: failed rc=%d stderr=%s",
                       proc.returncode, proc.stderr[:256])
        return _emit({"ok": False, "error": "apt_failed", "returncode": proc.returncode,
                      "stderr": proc.stderr.strip()[:2048]}, 1)
    except subprocess.TimeoutExpired:
        logger.error("install-from-repo: timeout after 300s")
        return _emit({"ok": False, "error": "timeout"}, 1)
    except Exception as exc:
        logger.exception("install-from-repo: unexpected error: %s", exc)
        return _emit({"ok": False, "error": "exception", "details": str(exc)}, 1)


def _cmd_install_from_alt_repo(package: str, repo_url: str, logger: logging.Logger) -> int:
    """Install a package from an allowlisted alternative repository.

    Steps:
      1. Validate package and repo_url against allowlists.
      2. Write a temporary .list file into /etc/apt/sources.list.d/.
      3. Run `apt-get update` scoped to that source file only.
      4. Install the package.
      5. Remove the temporary .list file (cleanup always runs).

    The repo_url must start with an allowlisted prefix; no arbitrary URLs
    are accepted.  No shell=True is used at any point.
    """
    import shutil as _shutil
    import time as _time

    if package not in _ALT_REPO_ALLOWLIST:
        logger.error("install-from-alt-repo: rejected package %r", package)
        return _emit({"ok": False, "error": "package_not_allowlisted", "package": package}, 2)

    if not _is_allowed_repo_url(repo_url):
        logger.error("install-from-alt-repo: rejected repo_url %r", repo_url)
        return _emit({"ok": False, "error": "repo_url_not_allowlisted", "repo_url": repo_url}, 2)

    if not _shutil.which("apt-get"):
        return _emit({"ok": False, "error": "apt_not_found"}, 2)

    # Build a safe, predictable filename from the package name (no path traversal).
    safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in package)
    sources_dir = "/etc/apt/sources.list.d"
    list_file = os.path.join(sources_dir, f"diskmanager-altrepo-{safe_name}.list")

    logger.info(
        "install-from-alt-repo: package=%r repo=%r list_file=%s uid=%s",
        package, repo_url, list_file, os.getuid(),
    )
    t0 = _time.monotonic()
    env = {**os.environ, "DEBIAN_FRONTEND": "noninteractive"}

    try:
        # Step 1 — write temporary sources.list entry
        try:
            with open(list_file, "w", encoding="utf-8") as fh:
                fh.write(f"deb {repo_url} ./\n")
            logger.debug("install-from-alt-repo: wrote %s", list_file)
        except OSError as e:
            logger.error("install-from-alt-repo: cannot write list file: %s", e)
            return _emit({"ok": False, "error": "sources_write_failed", "details": str(e)}, 1)

        # Step 2 — update only the new source (avoids full cache refresh)
        update_proc = subprocess.run(
            ["apt-get", "update", "-o",
             f"Dir::Etc::sourcelist={list_file}",
             "-o", "Dir::Etc::sourceparts=-",
             "-o", "APT::Get::List-Cleanup=0"],
            capture_output=True, text=True, timeout=120, env=env,
        )
        if update_proc.returncode != 0:
            logger.warning(
                "install-from-alt-repo: apt-get update failed rc=%d stderr=%s",
                update_proc.returncode, update_proc.stderr[:256],
            )
            return _emit({
                "ok": False, "error": "apt_update_failed",
                "returncode": update_proc.returncode,
                "stderr": update_proc.stderr.strip()[:2048],
            }, 1)

        # Step 3 — install
        install_proc = subprocess.run(
            ["apt-get", "install", "-y", "--no-install-recommends", package],
            capture_output=True, text=True, timeout=300, env=env,
        )
        elapsed = round(_time.monotonic() - t0, 1)
        if install_proc.returncode == 0:
            logger.info(
                "install-from-alt-repo: success package=%r elapsed=%.1fs", package, elapsed
            )
            return _emit({
                "ok": True, "package": package, "elapsed_seconds": elapsed,
                "stdout": install_proc.stdout.strip()[:2048],
            }, 0)
        logger.warning(
            "install-from-alt-repo: install failed rc=%d", install_proc.returncode
        )
        return _emit({
            "ok": False, "error": "apt_failed",
            "returncode": install_proc.returncode,
            "stderr": install_proc.stderr.strip()[:2048],
        }, 1)

    except subprocess.TimeoutExpired:
        logger.error("install-from-alt-repo: timeout")
        return _emit({"ok": False, "error": "timeout"}, 1)
    except Exception as exc:
        logger.exception("install-from-alt-repo: unexpected error: %s", exc)
        return _emit({"ok": False, "error": "exception", "details": str(exc)}, 1)
    finally:
        # Step 4 — always clean up the temporary list file
        try:
            if os.path.exists(list_file):
                os.remove(list_file)
                logger.debug("install-from-alt-repo: removed %s", list_file)
        except OSError as e:
            logger.warning("install-from-alt-repo: cleanup failed: %s", e)


def _cmd_install_local_deb(deb_path: str, logger: logging.Logger) -> int:
    """Install a local .deb file (allowlisted path prefix only).

    Integrity verification (mandatory for non-primary sources):
      Expects a SHA-256 sidecar file at <deb_path>.sha256 containing the
      expected hex digest.  Installation is refused if:
        - the sidecar is absent,
        - the digest does not match,
        - the sidecar itself is outside the allowlisted path prefix.

    No shell=True is used.  apt-get (not dpkg) installs the file, so missing
    dependencies of the package are pulled in as well.
    """
    import hashlib as _hashlib
    import shutil as _shutil
    import tempfile as _tempfile
    import time as _time

    if not _is_allowed_deb_path(deb_path):
        logger.error("install-local-deb: rejected path %r (not in allowlist prefix)", deb_path)
        return _emit({"ok": False, "error": "path_not_allowlisted", "deb_path": deb_path}, 2)

    if not os.path.isfile(deb_path):
        return _emit({"ok": False, "error": "file_not_found", "deb_path": deb_path}, 2)

    # ------------------------------------------------------------------
    # Mandatory integrity check: require a .sha256 sidecar
    # ------------------------------------------------------------------
    sidecar = deb_path + ".sha256"
    if _resolve_allowed_cache_path(sidecar) is None:
        logger.error("install-local-deb: sidecar path %r outside allowlist", sidecar)
        return _emit({"ok": False, "error": "sidecar_path_not_allowlisted", "sidecar": sidecar}, 2)

    if not os.path.isfile(sidecar):
        logger.error(
            "install-local-deb: integrity sidecar missing: %s "
            "(place a SHA-256 digest file alongside the .deb)", sidecar,
        )
        return _emit({
            "ok": False,
            "error": "integrity_sidecar_missing",
            "sidecar": sidecar,
            "details": "Place a .sha256 file next to the .deb with its SHA-256 hex digest.",
        }, 2)

    try:
        with open(sidecar, encoding="utf-8") as fh:
            sidecar_parts = fh.read().strip().split()
    except OSError as e:
        logger.error("install-local-deb: cannot read sidecar %s: %s", sidecar, e)
        return _emit({"ok": False, "error": "sidecar_read_error", "details": str(e)}, 2)
    if not sidecar_parts:
        logger.error("install-local-deb: sidecar %s is empty", sidecar)
        return _emit({"ok": False, "error": "sidecar_invalid", "sidecar": sidecar}, 2)
    expected_hex = sidecar_parts[0].lower()

    # Hashing and apt-get must see the SAME bytes: the file is copied into a
    # root-only directory while it is hashed, and only that copy is installed.
    # apt-get needs a real *.deb path, so /proc/self/fd/<fd> would not do.
    try:
        deb_fd = os.open(deb_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        logger.error("install-local-deb: cannot open %r (no-symlink): %s", deb_path, e)
        return _emit({"ok": False, "error": "deb_open_error", "details": str(e)}, 2)

    tmp_dir = None
    try:
        if not stat.S_ISREG(os.fstat(deb_fd).st_mode):
            return _emit({"ok": False, "error": "deb_not_regular_file", "deb_path": deb_path}, 2)

        sha = _hashlib.sha256()
        try:
            tmp_dir = _tempfile.mkdtemp(prefix="diskmanager-deb-")
            deb_copy = os.path.join(tmp_dir, os.path.basename(deb_path))
            with os.fdopen(os.dup(deb_fd), "rb") as fh, open(deb_copy, "wb") as out:
                for chunk in iter(lambda: fh.read(65536), b""):
                    sha.update(chunk)
                    out.write(chunk)
        except OSError as e:
            logger.error("install-local-deb: cannot read deb file: %s", e)
            return _emit({"ok": False, "error": "deb_read_error", "details": str(e)}, 2)

        actual_hex = sha.hexdigest()
        if actual_hex != expected_hex:
            logger.error(
                "install-local-deb: integrity check FAILED path=%r expected=%s actual=%s",
                deb_path, expected_hex, actual_hex,
            )
            return _emit({
                "ok": False,
                "error": "integrity_check_failed",
                "deb_path": deb_path,
                "expected_sha256": expected_hex,
                "actual_sha256": actual_hex,
            }, 2)

        logger.info(
            "install-local-deb: integrity OK sha256=%s path=%r uid=%s",
            actual_hex[:16] + "…", deb_path, os.getuid(),
        )

        if not _shutil.which("apt-get"):
            return _emit({"ok": False, "error": "apt_not_found"}, 2)

        t0 = _time.monotonic()
        try:
            proc = subprocess.run(
                ["apt-get", "install", "-y", "--no-remove", deb_copy],
                capture_output=True, text=True, timeout=300,
                env={**os.environ, "DEBIAN_FRONTEND": "noninteractive"},
            )
            elapsed = round(_time.monotonic() - t0, 1)
            if proc.returncode == 0:
                logger.info("install-local-deb: success path=%r elapsed=%.1fs", deb_path, elapsed)
                return _emit({
                    "ok": True, "deb_path": deb_path, "elapsed_seconds": elapsed,
                    "sha256": actual_hex,
                    "stdout": proc.stdout.strip()[:2048],
                }, 0)
            logger.warning("install-local-deb: apt-get failed rc=%d stderr=%s",
                           proc.returncode, proc.stderr[:256])
            return _emit({"ok": False, "error": "deb_install_failed", "returncode": proc.returncode,
                          "stderr": proc.stderr.strip()[:2048]}, 1)
        except subprocess.TimeoutExpired:
            logger.error("install-local-deb: timeout after 300s")
            return _emit({"ok": False, "error": "timeout"}, 1)
        except Exception as exc:
            logger.exception("install-local-deb: unexpected error: %s", exc)
            return _emit({"ok": False, "error": "exception", "details": str(exc)}, 1)
    finally:
        os.close(deb_fd)
        if tmp_dir:
            _shutil.rmtree(tmp_dir, ignore_errors=True)


def _cmd_download_verified_deb(package: str, logger: logging.Logger) -> int:
    """Download allowlisted verified .deb and write mandatory .sha256 sidecar."""
    import hashlib as _hashlib
    import tempfile as _tempfile

    spec = _VERIFIED_DEB_ALLOWLIST.get(package)
    if not spec:
        return _emit({"ok": False, "error": "package_not_allowlisted", "package": package}, 2)

    url = spec["url"]
    expected = spec["sha256"].lower()
    dest = spec["dest"]
    sidecar = dest + ".sha256"

    if not _is_allowed_deb_path(dest):
        return _emit({"ok": False, "error": "path_not_allowlisted", "deb_path": dest}, 2)

    # Defense-in-depth: url comes from an allowlisted constant, but verify
    # scheme anyway so a future spec edit cannot silently downgrade to http.
    try:
        url_parts = urllib.parse.urlsplit(url)
    except ValueError:
        return _emit({"ok": False, "error": "url_not_https"}, 2)
    if url_parts.scheme != "https" or not url_parts.hostname:
        return _emit({"ok": False, "error": "url_not_https"}, 2)

    dest_dir = Path(dest).parent
    tmp_path = None
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        sha = _hashlib.sha256()
        fd, tmp_path = _tempfile.mkstemp(prefix=".dl-", dir=str(dest_dir))
        total = 0
        try:
            with os.fdopen(fd, "wb") as fh:
                # nosec B310: URL is an allowlisted constant; https scheme verified above
                with urllib.request.urlopen(url, timeout=90) as resp:  # nosemgrep
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > _MAX_DEB_BYTES:
                            raise ValueError("download exceeds size limit")
                        sha.update(chunk)
                        fh.write(chunk)
        except Exception:
            raise

        actual = sha.hexdigest().lower()
        if actual != expected:
            return _emit(
                {
                    "ok": False,
                    "error": "integrity_check_failed",
                    "expected_sha256": expected,
                    "actual_sha256": actual,
                },
                1,
            )
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dest)
        tmp_path = None  # consumed by os.replace
        with open(sidecar, "w", encoding="utf-8") as fh:
            fh.write(f"{expected}  {Path(dest).name}\n")
        logger.info("download-verified-deb: package=%s dest=%s", package, dest)
        return _emit(
            {
                "ok": True,
                "package": package,
                "deb_path": dest,
                "sha256": expected,
                "sidecar": sidecar,
            },
            0,
        )
    except ValueError as exc:
        logger.warning("download-verified-deb rejected: %s", exc)
        return _emit({"ok": False, "error": "download_failed", "details": str(exc)}, 1)
    except Exception as exc:
        logger.exception("download-verified-deb failed: %s", exc)
        return _emit({"ok": False, "error": "download_failed", "details": str(exc)}, 1)
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _cmd_update_drivedb(logger: logging.Logger) -> int:
    """Run update-smart-drivedb (privileged; writes into system smartmontools path).

    This command is explicitly allowlisted and accepts no arbitrary arguments.
    It must only be called by explicit user action — never auto-run.
    """
    import shutil as _shutil
    tool = "update-smart-drivedb"
    if not _shutil.which(tool):
        return _emit({
            "ok": False,
            "error": "tool_not_found",
            "details": f"{tool} not found; install: sudo apt install smartmontools",
        }, 2)
    logger.info("update-drivedb: launching %s uid=%s", tool, os.getuid())
    import time as _time
    t0 = _time.monotonic()
    try:
        proc = subprocess.run(
            [tool],
            capture_output=True,
            text=True,
            timeout=120,
        )
        elapsed = round(_time.monotonic() - t0, 1)
        if proc.returncode == 0:
            logger.info("update-drivedb: success rc=0 elapsed=%.1fs", elapsed)
            return _emit({
                "ok": True,
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:2048],
                "elapsed_seconds": elapsed,
            }, 0)
        else:
            logger.warning(
                "update-drivedb: failed rc=%d stdout=%s stderr=%s",
                proc.returncode, proc.stdout[:256], proc.stderr[:256],
            )
            return _emit({
                "ok": False,
                "error": "update_failed",
                "returncode": proc.returncode,
                "stdout": proc.stdout.strip()[:2048],
                "stderr": proc.stderr.strip()[:2048],
                "elapsed_seconds": elapsed,
            }, 1)
    except subprocess.TimeoutExpired:
        logger.error("update-drivedb: timeout after 120s")
        return _emit({"ok": False, "error": "timeout"}, 1)
    except Exception as exc:
        logger.error("update-drivedb failed: %s", exc)
        return _emit({"ok": False, "error": "unexpected", "details": str(exc)}, 1)


def _cmd_force_standby(device: str, logger: logging.Logger) -> int:
    """Force immediate standby via hdparm -y."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    logger.info("force-standby device=%s uid=%s", device, os.getuid())
    try:
        proc = subprocess.run(
            ["hdparm", "-y", device],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "hdparm_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip()
    ok = proc.returncode == 0
    return _emit(
        {
            "ok": ok,
            "returncode": proc.returncode,
            "stdout": stdout[:1200],
            "stderr": stderr[:400],
            "error": None if ok else "hdparm_force_standby_failed",
        },
        0 if ok else 1,
    )


# ---------------------------------------------------------------------------
# Recovery helpers
# ---------------------------------------------------------------------------

def _get_mounts_for_device(device: str) -> list:
    """Return list of {device, mountpoint} for device and its partitions."""
    mounts = []
    base = device.split("/")[-1]
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,MOUNTPOINT", device],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if proc.returncode == 0:
            data = json.loads(proc.stdout)
            for node in data.get("blockdevices", []):
                _collect_lsblk_mounts(node, mounts)
            return mounts
    except Exception:
        pass
    # Fallback: /proc/mounts
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 2:
                    continue
                src_name = parts[0].split("/")[-1]
                suffix = src_name[len(base):]
                is_part = suffix.isdigit() or (suffix.startswith("p") and suffix[1:].isdigit())
                if src_name == base or (src_name.startswith(base) and is_part):
                    mounts.append({"device": parts[0], "mountpoint": parts[1]})
    except Exception:
        pass
    return mounts


def _get_device_bytes(device: str) -> int:
    """Return device size in bytes via /sys/block or lsblk."""
    name = Path(device).name
    # sda1→sda, nvme0n1p1→nvme0n1, mmcblk0p1→mmcblk0:
    # голый rstrip цифр обрезает и «p»-суффикс, и часть имени.
    parent = re.sub(r'(?:(?<=\d)p\d+|\d+)$', '', name)
    for sys_path in (
        Path(f"/sys/block/{name}/size"),
        Path(f"/sys/block/{parent}/{name}/size"),
    ):
        if sys_path.exists():
            try:
                return int(sys_path.read_text().strip()) * 512
            except (ValueError, OSError):
                pass
    try:
        proc = subprocess.run(
            ["lsblk", "-b", "-n", "-o", "SIZE", device],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if proc.returncode == 0:
            line = proc.stdout.strip().splitlines()[0].strip()
            return int(line)
    except Exception:
        pass
    return 0


def _get_lsblk_meta(device: str) -> dict:
    # JSON output: models contain spaces ("Samsung SSD 870 EVO 1TB") —
    # whitespace-split parsing would leak the model tail into `serial`.
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "--nodeps", "-o", "MODEL,SERIAL", device],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if proc.returncode == 0:
            devs = json.loads(proc.stdout).get("blockdevices", [])
            if devs:
                node = devs[0]
                return {
                    "model": (node.get("model") or "").strip(),
                    "serial": (node.get("serial") or "").strip(),
                }
    except Exception:
        pass
    return {"model": "", "serial": ""}


def _read_legacy_text(f: Path) -> str | None:
    """Read a legacy /tmp state file, but only if it is a root-owned
    regular file with mode <= 0o600.

    /tmp is world-writable: a forged file/symlink planted by an
    unprivileged user must never confirm a finished recovery or claim a
    foreign pid.  O_NOFOLLOW + fstat on the opened fd avoids a
    symlink/stat TOCTOU race; O_NONBLOCK keeps a planted FIFO from
    hanging the root helper on open.
    """
    try:
        fd = os.open(f, os.O_RDONLY | os.O_NOFOLLOW
                     | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not (stat.S_ISREG(st.st_mode)
                and st.st_uid == 0
                and stat.S_IMODE(st.st_mode) <= 0o600):
            return None
        return os.read(fd, 1 << 20).decode("utf-8", errors="replace")
    except OSError:
        return None
    finally:
        os.close(fd)


def _read_recovery_pid() -> int | None:
    try:
        return int(_RECOVERY_PID_FILE.read_text().strip())
    except Exception:
        pass
    text = _read_legacy_text(_LEGACY_RECOVERY_PID_FILE)
    if text is not None:
        try:
            return int(text.strip())
        except ValueError:
            pass
    return None


def _read_proc_start_ticks(pid: int) -> int | None:
    """Return /proc/<pid>/stat starttime (clock ticks since boot)."""
    try:
        raw = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        rparen = raw.rfind(")")
        if rparen < 0:
            return None
        fields = raw[rparen + 2 :].split()
        # Field 22 in /proc/<pid>/stat, after trimming "pid (comm)":
        # index 19 (field 3 becomes index 0).
        return int(fields[19])
    except Exception:
        return None


def _write_recovery_session(
    *,
    pid: int,
    argv: list[str],
    source: str,
    destination: str,
    mapfile: str,
    logfile: str,
    phase: str,
    tool: str = "ddrescue",
    runner_argv: list[str] | None = None,
    session_id: str | None = None,
) -> bool:
    """Persist a recovery session descriptor for safe process control."""
    start_ticks = _read_proc_start_ticks(pid)
    payload = {
        "pid": pid,
        "session_id": session_id or secrets.token_hex(8),
        "start_ticks": start_ticks,
        "argv": argv,
        "runner_argv": runner_argv,
        "source": source,
        "destination": destination,
        "mapfile": str(Path(mapfile).resolve()),
        "logfile": str(Path(logfile).resolve()),
        "phase": phase,
        "tool": tool,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    # Serialize the publish against any straggler descriptor writer
    # (same RMW lock the runner's updates use) — a late read-modify-write
    # from the previous session must not land its stale snapshot over
    # the new descriptor.
    lock_fd = _recovery_descriptor_lock()
    try:
        _ensure_recovery_dir()
        # Publish order matters: the session JSON replace is the runner's
        # start marker (_wait_for_recovery_session_marker), so it MUST be
        # the LAST step.  Every fallible write goes before it — on failure
        # the parent kills a runner that was never released (still waiting
        # for its marker), never one already exec'ing the tool and writing
        # to the destination.
        # The pid file is only a legacy fallback in _read_recovery_session
        # — while the new JSON is not yet visible, readers at worst see
        # the previous descriptor or a minimal {"pid": ...} entry, and
        # stale-cleanup is session-lock guarded.
        _RECOVERY_PID_FILE.write_text(str(pid), encoding="utf-8")
        _atomic_replace_json(_RECOVERY_SESSION_FILE, payload)
        return True
    except Exception:
        return False
    finally:
        _release_recovery_descriptor_lock(lock_fd)


def _clear_recovery_session() -> None:
    _RECOVERY_SESSION_FILE.unlink(missing_ok=True)
    _RECOVERY_PID_FILE.unlink(missing_ok=True)
    _LEGACY_RECOVERY_SESSION_FILE.unlink(missing_ok=True)
    _LEGACY_RECOVERY_PID_FILE.unlink(missing_ok=True)


def _restore_recovery_session_files(
    session_raw: bytes | None, pid_raw: bytes | None
) -> None:
    """Best-effort rollback of session/pid files after a failed publish.

    `None` means "the file did not exist before" — anything the failed
    write may have left behind is removed instead.
    """
    # Same descriptor RMW lock as every other writer: the reap before
    # this rollback is bounded (_wait_for_recovery_runner_exit), so a
    # wedged runner may still hold a stale read — serializing keeps its
    # late write from resurrecting over the restored descriptor.
    lock_fd = _recovery_descriptor_lock()
    try:
        if session_raw is None:
            _RECOVERY_SESSION_FILE.unlink(missing_ok=True)
        else:
            _atomic_replace(_RECOVERY_SESSION_FILE, session_raw)
    except OSError:
        pass
    finally:
        _release_recovery_descriptor_lock(lock_fd)
    try:
        if pid_raw is None:
            _RECOVERY_PID_FILE.unlink(missing_ok=True)
        else:
            _RECOVERY_PID_FILE.write_bytes(pid_raw)
    except OSError:
        pass


def _read_recovery_session() -> dict | None:
    """Read persisted recovery session.

    Falls back to legacy PID file format when session JSON is absent.
    """
    for f in (_RECOVERY_SESSION_FILE, _LEGACY_RECOVERY_SESSION_FILE):
        try:
            if f == _LEGACY_RECOVERY_SESSION_FILE:
                text = _read_legacy_text(f)
                if text is None:
                    continue
                data = json.loads(text)
            else:
                data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("pid"), int):
                return data
        except Exception:
            continue
    legacy_pid = _read_recovery_pid()
    if legacy_pid is not None:
        return {"pid": legacy_pid}
    return None


def _recovery_session_active(session: dict | None) -> bool:
    """True when the persisted session describes a LIVE recovery run.

    A recorded exit_code means the run finished (its result is still
    consumable by recovery-status) — a finished descriptor must not block
    a new session.  Same liveness rule as pause/stop/status:
    _verify_recovery_session.
    """
    if not session or session.get("exit_code") is not None:
        return False
    return _verify_recovery_session(session)


def _verify_recovery_session(session: dict) -> bool:
    """Verify that session still points to the same recovery process/tool."""
    try:
        pid = int(session["pid"])
    except Exception:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False

    expected_tool = str(session.get("tool") or "ddrescue")
    if not _verify_recovery_pid(pid, expected_tool=expected_tool):
        return False

    expected_ticks = session.get("start_ticks")
    if isinstance(expected_ticks, int):
        actual_ticks = _read_proc_start_ticks(pid)
        if actual_ticks is None or actual_ticks != expected_ticks:
            return False

    return True


def _verify_recovery_pid(pid: int, expected_tool: str = "ddrescue") -> bool:
    """Verify that pid still refers to the expected recovery tool process.

    Reads /proc/<pid>/cmdline and checks that 'ddrescue' appears in the
    command line.  This prevents sending signals to a recycled PID that
    belongs to an unrelated process.

    Returns True only when the process exists AND its cmdline contains
    expected tool substring.
    """
    try:
        cmdline_path = Path(f"/proc/{pid}/cmdline")
        if not cmdline_path.exists():
            return False
        # cmdline is NUL-separated; read raw bytes to avoid encoding issues
        raw = cmdline_path.read_bytes()
        cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace")
        return expected_tool in cmdline
    except Exception:
        return False


def _collect_lsblk_mounts(node: dict, out: list) -> None:
    mp = node.get("mountpoint") or node.get("mountpoints")
    name = node.get("name", "")
    dev = f"/dev/{name}" if name and not name.startswith("/") else name
    if isinstance(mp, list):
        for m in mp:
            if m:
                out.append({"device": dev, "mountpoint": m})
    elif mp:
        out.append({"device": dev, "mountpoint": mp})
    for child in node.get("children", []):
        _collect_lsblk_mounts(child, out)


# ---------------------------------------------------------------------------
# Hardware Resets (TODO 8.9)
# ---------------------------------------------------------------------------

def _cmd_sg_reset(device: str, logger: logging.Logger) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    mounts = _get_mounts_for_device(device)
    if mounts:
        return _emit({"ok": False, "error": "device_mounted", "mounts": mounts}, 2)
    # Сброс под общим op-lock диска — иначе прерывает идущую запись
    # (badblocks -n / ремап / refresh / копирование).
    lock_fd, lock_err = _try_device_op_lock(device)
    if lock_fd is None:
        return _emit({"ok": False, "error": lock_err or "lock_failed",
                      "device": device}, 2 if lock_err == "device_busy" else 1)
    # O_EXCL + перепроверка: mount мог появиться между проверкой мастера
    # и авторизацией pkexec — сброс под живой ФС оборвёт её I/O.
    excl_fds, excl_err, excl_dev = _excl_claim_devices([device])
    if excl_err:
        _release_device_op_lock(lock_fd)
        return _emit({"ok": False, "error": excl_err, "device": excl_dev}, 2)
    ok_g, err_g, dev_g, mounts_g = _reset_mounts_guard([device])
    if not ok_g:
        _close_fds(excl_fds)
        _release_device_op_lock(lock_fd)
        return _emit({"ok": False, "error": err_g, "device": dev_g,
                      "mounts": mounts_g}, 2)
    logger.warning("sg-reset issued for device=%s uid=%s", device, os.getuid())
    try:
        proc = subprocess.run(["sg_reset", "-d", device], capture_output=True, text=True, timeout=120)
        ok = proc.returncode == 0
        return _emit({"ok": ok, "returncode": proc.returncode, "stdout": (proc.stdout or "")[:2048], "stderr": (proc.stderr or "")[:2048]}, 0 if ok else 1)
    except FileNotFoundError:
        return _emit({"ok": False, "error": "sg_reset_not_found"}, 2)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    finally:
        _close_fds(excl_fds)
        _release_device_op_lock(lock_fd)


def _cmd_nvme_reset(device: str, logger: logging.Logger) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    # `nvme reset` бьёт по контроллеру: соседние namespace подвержены —
    # проверяем их монтирования и лочим их op-lock'и, иначе запись на
    # /dev/nvme0n2 оборвётся сбросом /dev/nvme0n1.
    namespaces = _nvme_namespaces(device)
    for ns in namespaces:
        mounts = _get_mounts_for_device(ns)
        if mounts:
            return _emit({"ok": False, "error": "device_mounted",
                          "device": ns, "mounts": mounts}, 2)
    lock_fds, lock_err, busy_dev = _try_op_lock_devices(namespaces)
    if lock_err:
        return _emit({"ok": False, "error": lock_err, "device": busy_dev},
                     2 if lock_err == "device_busy" else 1)
    # O_EXCL + перепроверка каждого namespace: mount мог появиться за
    # время авторизации pkexec — сброс контроллера оборвёт живую ФС.
    excl_fds, excl_err, excl_dev = _excl_claim_devices(namespaces)
    if excl_err:
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": excl_err, "device": excl_dev}, 2)
    ok_g, err_g, dev_g, mounts_g = _reset_mounts_guard(namespaces)
    if not ok_g:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": err_g, "device": dev_g,
                      "mounts": mounts_g}, 2)
    logger.warning("nvme-reset issued for device=%s namespaces=%s uid=%s",
                   device, namespaces, os.getuid())
    try:
        proc = subprocess.run(["nvme", "reset", device], capture_output=True, text=True, timeout=120)
        ok = proc.returncode == 0
        return _emit({"ok": ok, "returncode": proc.returncode, "stdout": (proc.stdout or "")[:2048], "stderr": (proc.stderr or "")[:2048]}, 0 if ok else 1)
    except FileNotFoundError:
        return _emit({"ok": False, "error": "nvme_not_found"}, 2)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    finally:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)


def _cmd_pcie_flr(bdf: str, logger: logging.Logger) -> int:
    bdf_re = re.compile(r"[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-9a-fA-F]")
    if not bdf_re.fullmatch(bdf):
        return _emit({"ok": False, "error": "invalid_bdf", "details": bdf}, 2)
    reset_path = Path(f"/sys/bus/pci/devices/{bdf}/reset")
    if not reset_path.exists():
        return _emit({"ok": False, "error": "reset_not_supported_or_not_found"}, 1)
    # FLR сбрасывает всю PCI-функцию: лочим op-lock каждого её namespace.
    flr_devs = _bdf_block_devices(bdf)
    lock_fds, lock_err, busy_dev = _try_op_lock_devices(flr_devs)
    if lock_err:
        return _emit({"ok": False, "error": lock_err, "device": busy_dev},
                     2 if lock_err == "device_busy" else 1)
    # O_EXCL + перепроверка: mount мог появиться за время авторизации
    # pkexec — FLR под живой ФС оборвёт её I/O на всей функции.
    excl_fds, excl_err, excl_dev = _excl_claim_devices(flr_devs)
    if excl_err:
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": excl_err, "device": excl_dev}, 2)
    ok_g, err_g, dev_g, mounts_g = _reset_mounts_guard(flr_devs)
    if not ok_g:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": err_g, "device": dev_g,
                      "mounts": mounts_g}, 2)
    logger.warning("pcie-flr issued for bdf=%s uid=%s", bdf, os.getuid())
    try:
        reset_path.write_text("1")
        return _emit({"ok": True, "bdf": bdf}, 0)
    except PermissionError:
        return _emit({"ok": False, "error": "permission_denied"}, 1)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    finally:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)


def _cmd_sata_soft_plug(host: str, target: str, logger: logging.Logger) -> int:
    if not re.fullmatch(r"host\d+", host):
        return _emit({"ok": False, "error": "invalid_host"}, 2)
    if target and not re.fullmatch(r"target\d+:\d+:\d+", target):
        return _emit({"ok": False, "error": "invalid_target"}, 2)

    host_devs = _host_block_devices(host)
    lock_fds, lock_err, busy_dev = _try_op_lock_devices(host_devs)
    if lock_err:
        return _emit({"ok": False, "error": lock_err, "device": busy_dev},
                     2 if lock_err == "device_busy" else 1)
    excl_fds, excl_err, excl_dev = _excl_claim_devices(host_devs)
    if excl_err:
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": excl_err, "device": excl_dev}, 2)
    ok_g, err_g, dev_g, mounts_g = _reset_mounts_guard(host_devs)
    if not ok_g:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": err_g, "device": dev_g,
                      "mounts": mounts_g}, 2)
    logger.warning("sata-soft-plug issued for host=%s target=%s uid=%s", host, target, os.getuid())
    try:
        # Delete target devices if target is provided (normal case)
        if target:
            target_dir = Path(f"/sys/class/scsi_target/{target}")
            if target_dir.exists():
                for dev in target_dir.glob("target*/*:*:*:*"):
                    del_file = dev / "delete"
                    if del_file.exists():
                        try:
                            del_file.write_text("1")
                        except Exception:
                            pass
        # Always perform host scan to re-enumerate devices
        scan_path = Path(f"/sys/class/scsi_host/{host}/scan")
        if scan_path.exists():
            scan_path.write_text("- - -")
        return _emit({"ok": True}, 0)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    finally:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)


def _cmd_ata_host_reset(host: str, logger: logging.Logger) -> int:
    if not re.fullmatch(r"host\d+", host):
        return _emit({"ok": False, "error": "invalid_host"}, 2)

    # Host-reset реинициализирует шину целиком: лочим op-lock всех
    # устройств на хосте, иначе оборвём идущие на них операции.
    host_devs = _host_block_devices(host)
    lock_fds, lock_err, busy_dev = _try_op_lock_devices(host_devs)
    if lock_err:
        return _emit({"ok": False, "error": lock_err, "device": busy_dev},
                     2 if lock_err == "device_busy" else 1)
    # O_EXCL + перепроверка: mount за время авторизации pkexec — сброс
    # шины под живой ФС оборвёт её I/O на всех устройствах хоста.
    excl_fds, excl_err, excl_dev = _excl_claim_devices(host_devs)
    if excl_err:
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": excl_err, "device": excl_dev}, 2)
    ok_g, err_g, dev_g, mounts_g = _reset_mounts_guard(host_devs)
    if not ok_g:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)
        return _emit({"ok": False, "error": err_g, "device": dev_g,
                      "mounts": mounts_g}, 2)
    logger.warning("ata-host-reset issued for host=%s uid=%s", host, os.getuid())
    try:
        # Step 1: Reset host via sysfs
        host_reset_path = Path(f"/sys/class/scsi_host/{host}/host_reset")
        if not host_reset_path.exists():
            return _emit({"ok": False, "error": "host_reset_not_found", "details": str(host_reset_path)}, 2)
        host_reset_path.write_text("1")

        # Step 2: Rescan to re-enumerate devices
        scan_path = Path(f"/sys/class/scsi_host/{host}/scan")
        if scan_path.exists():
            scan_path.write_text("- - -")
        return _emit({"ok": True}, 0)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
    finally:
        _close_fds(excl_fds)
        _release_op_locks(lock_fds)


def _cmd_sg_logs(device: str, logger: logging.Logger) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    try:
        proc = subprocess.run(["sg_logs", "-a", device], capture_output=True, text=True, timeout=15)
        ok = proc.returncode == 0
        return _emit({"ok": ok, "returncode": proc.returncode, "stdout": (proc.stdout or "")[:4096]}, 0 if ok else 1)
    except FileNotFoundError:
        return _emit({"ok": False, "error": "sg_logs_not_found"}, 2)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)


def _cmd_nvme_error_log(device: str, logger: logging.Logger) -> int:
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    try:
        proc = subprocess.run(["nvme", "error-log", device, "-o", "json"], capture_output=True, text=True, timeout=15)
        ok = proc.returncode == 0
        data = None
        sout = proc.stdout or ""
        if ok and sout.strip():
            try:
                data = json.loads(sout)
            except Exception:
                pass
        return _emit({"ok": ok, "returncode": proc.returncode, "stdout": sout[:4096], "data": data}, 0 if ok else 1)
    except FileNotFoundError:
        return _emit({"ok": False, "error": "nvme_not_found"}, 2)
    except Exception as exc:
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)


# ---------------------------------------------------------------------------
# ATA link / kernel error diagnostics (interface-level, not media)
# ---------------------------------------------------------------------------

_QUEUE_DEPTH_MIN = 1
_QUEUE_DEPTH_MAX = 32
_ATA_ERR_SCAN_MAX_LINES = 50

_ATA_HOST_RE = re.compile(r"/ata(\d+)/")
_ATA_ERR_LINE_RE = re.compile(r"\bata\d+(?:\.\d+)?\b")
_ATA_ERR_KEYWORDS = (
    "failed command", "icrc", "unc", "hard resetting link",
    "softreset failed", "slow to respond", "lost interrupt",
    "emask", "serror", "commwake", "drdy err", "timeout",
    "exception", "invalid fis", "phy ready", "qc timeout",
)


def _ata_index_for_device(device: str) -> str:
    """ataN index for a block device path, '' if not ATA-backed."""
    try:
        real = os.path.realpath(os.path.join("/sys/block", os.path.basename(device)))
    except OSError:
        return ""
    m = _ATA_HOST_RE.search(real + "/")
    return m.group(1) if m else ""


def _is_ata_error_line(line: str) -> bool:
    low = line.lower()
    has_port = bool(_ATA_ERR_LINE_RE.search(low))
    has_keyword = any(k in low for k in _ATA_ERR_KEYWORDS)
    if not has_keyword:
        return False
    # Типичные ошибки канала имеют префикс ataN[.xx]; допускаем строки без
    # порта (SError/Emask продолжения), если ключевое слово специфично.
    return has_port or any(k in low for k in
                           ("serror", "emask", "failed command", "icrc",
                            "hard resetting link", "qc timeout"))


def _cmd_ata_error_scan(device, logger: logging.Logger) -> int:
    """Recent kernel ATA/link errors from journalctl -k (fallback dmesg)."""
    lines = []
    source = None
    for cmd, src in (
        (["journalctl", "-k", "-n", "3000", "--no-pager", "-o", "short-iso"], "journalctl"),
        (["dmesg", "-T"], "dmesg"),
    ):
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except FileNotFoundError:
            continue
        except Exception as exc:
            return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)
        if proc.returncode == 0 and proc.stdout:
            lines = proc.stdout.splitlines()
            source = src
            break
    if source is None:
        return _emit({"ok": False, "error": "no_kernel_log_source"}, 2)

    errors = [ln for ln in lines if _is_ata_error_line(ln)]
    result = {
        "ok": True, "source": source, "count": len(errors),
        "errors": errors[-_ATA_ERR_SCAN_MAX_LINES:],
        "truncated": len(errors) > _ATA_ERR_SCAN_MAX_LINES,
    }
    if device:
        if not _validate_device(device):
            return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
        idx = _ata_index_for_device(device)
        result["ata"] = idx or None
        if idx:
            # Фильтр порта — ДО обрезки общего списка: чужие ошибки не
            # должны вытеснить единственную ошибку выбранного порта.
            port_re = re.compile(rf"\bata{re.escape(idx)}(?:\.\d+)?:?\b")
            own = [ln for ln in errors if port_re.search(ln.lower())]
            result["device_errors"] = own[-_ATA_ERR_SCAN_MAX_LINES:]
        else:
            result["device_errors"] = []
    return _emit(result, 0)


# ---------------------------------------------------------------------------
# reader-probe: ридер или карта — только чтение (FLASH_PLAN, итерация 2)
# ---------------------------------------------------------------------------

_READER_PROBE_TIMEOUT_S = 15


def _probe_run(argv: list, timeout_s: int, logger: logging.Logger):
    """Запуск sg_* только на чтение. (rc|None, вывод, метка_ошибки|None).

    Popen с ограниченной уборкой: subprocess.run после kill ждёт процесс
    безусловно, а зависший в непрерываемом ожидании sg_* тогда не отпустил
    бы пробу никогда."""
    t0 = time.monotonic()
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
    except OSError as exc:
        logger.warning("reader-probe: %s exec failed: %s", argv[0], exc)
        return None, "", "exec_failed"
    try:
        out_s, err_s = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        try:
            out_s, err_s = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            # Процесс в непрерываемом ожидании ядра: убить нельзя и ждать
            # нельзя — возвращаемся, помощник завершится сам.
            logger.warning("reader-probe: %s не завершился после kill",
                           argv[0])
            return None, "", "timeout"
        logger.warning("reader-probe: %s timeout %ds", argv[0], timeout_s)
        return None, (out_s or "") + (err_s or ""), "timeout"
    elapsed = round(time.monotonic() - t0, 1)
    out = ((out_s or "") + (err_s or "")).strip()[:500]
    logger.info("reader-probe: run %s rc=%d %.1fs",
                " ".join(argv), proc.returncode, elapsed)
    if proc.returncode != 0:
        logger.warning("reader-probe: %s rc=%d: %s",
                       argv[0], proc.returncode, out[:200])
    return proc.returncode, out, None


def _readcap_block_size(out: str) -> int:
    """Логический блок из вывода sg_readcap; 512, если строки нет."""
    m = re.search(r"logical block (?:size|length)[=: ]+(\d+)", out, re.I)
    return int(m.group(1)) if m else 512


def _readcap_capacity(out: str) -> int:
    """Байты из вывода sg_readcap (Last LBA × размер блока)."""
    last = re.search(r"last lba[=: ]+(\d+)", out, re.I)
    blk = _readcap_block_size(out)
    if not re.search(r"logical block (?:size|length)[=: ]+\d+", out, re.I):
        return 0
    if last:
        return (int(last.group(1)) + 1) * blk
    n = re.search(r"number of logical blocks[=: ]+(\d+)", out, re.I)
    if not n:
        return 0
    return int(n.group(1)) * blk


_PROBE_READ_DEADLINE_SEC = 15


def _read_spots_direct(device: str, capacity: int, logical: int = 512):
    """1 МиБ (или весь носитель, если меньше) в начале, середине и конце —
    O_RDONLY|O_DIRECT: буферное чтение могло бы «подтвердить» данные из
    страничного кэша, не спросив карту. Каждое место читается дважды: ридер
    бывает отдаёт разное, не сообщая об ошибке. True — прочитано, False —
    сбой чтения, "differs" — чтения разошлись, None — прямое чтение не
    поддержано."""
    span = min(1024 * 1024, capacity)
    span -= span % logical
    if span <= 0:
        return None
    mid = max(0, (capacity - span) // 2)
    offsets = {0, mid - mid % logical, max(0, capacity - span)}
    try:
        fd = os.open(device, os.O_RDONLY | os.O_DIRECT)
    except OSError:
        return None
    buf = mmap.mmap(-1, span)             # выровнен по странице — подходит для O_DIRECT
    seen: dict = {}
    try:
        for off in sorted(offsets) * 2:
            try:
                if os.preadv(fd, [buf], off) != span:
                    return False
            except OSError as exc:
                if exc.errno in (errno.EINVAL, errno.EOPNOTSUPP):
                    return None
                return False
            digest = hashlib.sha256(buf).digest()
            if seen.setdefault(off, digest) != digest:
                return "differs"
        return True
    finally:
        os.close(fd)
        buf.close()


def _probe_read_bytes(device: str, capacity: int, logical: int = 512):
    """Чтение выполняет дочерний процесс: зависшее в непрерываемом
    ожидании ядра (D-state) чтение сигналом не перебить — родитель ждёт
    ответ по каналу не дольше дедлайна и не дожидается неубиваемого
    ребёнка. None — результат не определён."""
    try:
        r_fd, w_fd = os.pipe()
        pid = os.fork()
    except OSError:
        return None
    if pid == 0:
        # Ребёнок не должен держать каналы вызывающего: пока он висит
        # в D-state, communicate() ждал бы EOF. Стандартные потоки —
        # в /dev/null, лишние дескрипторы закрыть.
        try:
            devnull = os.open("/dev/null", os.O_RDWR)
            for std in (0, 1, 2):
                os.dup2(devnull, std)
            if devnull > 2:
                os.close(devnull)
        except OSError:
            pass
        os.close(r_fd)
        for fdn in range(3, 1024):
            if fdn == w_fd:
                continue
            try:
                os.close(fdn)
            except OSError:
                pass
        try:
            res = _read_spots_direct(device, capacity, logical)
            os.write(w_fd, {True: b"1", False: b"0", "differs": b"2",
                            None: b"?"}[res])
        except BaseException:
            try:
                os.write(w_fd, b"?")
            except OSError:
                pass
        finally:
            os._exit(0)
    os.close(w_fd)
    deadline = time.monotonic() + _PROBE_READ_DEADLINE_SEC
    # poll, не select: номера fd в долгоживущем процессе могут быть > 1023.
    poller = select.poll()
    poller.register(r_fd, select.POLLIN | select.POLLHUP)
    try:
        while time.monotonic() < deadline:
            if poller.poll(200):
                data = os.read(r_fd, 1)
                try:
                    os.waitpid(pid, os.WNOHANG)
                except OSError:
                    pass
                return {b"1": True, b"0": False, b"2": "differs"}.get(data)
        # Дедлайн: ребёнок может висеть в D-state и быть неубиваемым —
        # сигнал шлём, но не ждём его завершения.
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
        try:
            os.waitpid(pid, os.WNOHANG)
        except OSError:
            pass
        return None
    finally:
        os.close(r_fd)


def _usb_reader_dir(device: str) -> Path | None:
    """Каталог USB-устройства ридера — предок /dev/sdX с idVendor."""
    try:
        node = (_SYSFS_BLOCK_DIR / Path(device).name / "device").resolve()
    except OSError:
        return None
    return next((p for p in (node, *node.parents)
                 if (p / "idVendor").exists()), None)


def _usb_trace_patterns(device: str, bus: int, dev: int) -> list:
    """Шаблоны grep: только каналы интерфейса этой карты — соседний
    интерфейс того же ридера ведёт свою нумерацию команд."""
    node = (_SYSFS_BLOCK_DIR / Path(device).name / "device").resolve()
    intf = next((p for p in node.parents
                 if (p / "bInterfaceNumber").exists()), None)
    eps = sorted(intf.glob("ep_*")) if intf else []
    return [arg for ep in eps for arg in
            ("-e", f":{bus}:{dev:03d}:{int(ep.name[3:], 16) & 0x0F} ")]


def _usb_trace_start(device: str, logger: logging.Logger):
    """Запись обмена с ридером (usbmon ядра) на время чтения; None — нельзя.

    Строки других USB-устройств отсекает grep: в записи шины видны и
    нажатия клавиш. Сама запись живёт только в памяти."""
    usb = _usb_reader_dir(device)
    if usb is None:
        return None
    loaded = Path("/sys/module/usbmon").exists()
    buf = -1
    try:
        bus = int((usb / "busnum").read_text())
        dev = int((usb / "devnum").read_text())
        patterns = _usb_trace_patterns(device, bus, dev)
        if not patterns:
            return None
        if not loaded:
            subprocess.run(["modprobe", "usbmon"], capture_output=True,
                           timeout=10, check=False)
        src = Path(f"/sys/kernel/debug/usb/usbmon/{bus}u")
        if not src.exists():
            logger.info("reader-probe: usbmon недоступен")
            return None
        buf = os.memfd_create("dm-usbmon")
        proc = subprocess.Popen(
            ["timeout", "60", "grep", "-a", "--line-buffered",
             *patterns, str(src)],
            stdout=buf, stderr=subprocess.DEVNULL)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.info("reader-probe: usbmon не запущен: %s", exc)
        if buf >= 0:
            os.close(buf)
        return None
    time.sleep(0.3)                       # grep должен успеть открыть запись
    return proc, buf, loaded


def _usb_trace_stop(trace) -> str:
    proc, buf, loaded = trace
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
    try:
        text = os.pread(buf, 32 << 20, 0).decode("ascii", "replace")
    finally:
        os.close(buf)
    if not loaded:
        subprocess.run(["modprobe", "-r", "usbmon"], capture_output=True,
                       timeout=10, check=False)
    return text


def _usb_link_stats(text: str, hung: bool = False) -> dict:
    """Ответы ридера на команды чтения по записи usbmon.

    Bulk-Only: команда (USBC) несёт номер, ответ (USBS) обязан его
    повторить; при чужом номере драйвер выбрасывает уже пришедшие верные
    данные и сбрасывает ридер. media_errors — только MEDIUM/HARDWARE ERROR
    (sense 3 и 4): «носитель сменился» после сброса — не ошибка карты.
    hung — чтение не уложилось в срок: последняя команда без ответа."""
    st = {"reads": 0, "good": 0, "wrong_tag": 0, "media_errors": 0,
          "no_reply": 0}
    tag, op, failed_read, pending = -1, -1, False, False
    for line in text.splitlines():
        parts = line.split()
        if "=" not in parts or len(parts) < 7:
            continue
        try:
            data = bytes.fromhex("".join(parts[parts.index("=") + 1:]))
        except ValueError:
            continue
        if parts[2] == "S" and data[:4] == b"USBC" and len(data) >= 24:
            failed_read = op in (0x28, 0x88) if op != 0x03 else False
            tag, op = int.from_bytes(data[4:8], "little"), data[15]
            pending = op in (0x28, 0x88)
            st["reads"] += pending
        elif parts[2] == "C" and data[:4] == b"USBS" and len(data) == 13:
            if pending:
                if int.from_bytes(data[4:8], "little") != tag:
                    st["wrong_tag"] += 1
                elif data[12] == 0:
                    st["good"] += 1
            pending = False
        elif (parts[2] == "C" and op == 0x03 and failed_read
              and len(data) >= 3 and data[0] & 0x7E == 0x70):
            st["media_errors"] += (data[2] & 0x0F) in (3, 4)
            failed_read = False
    st["no_reply"] = int(pending and hung)
    return st


def _probe_read_traced(device: str, capacity: int, logical: int,
                       logger: logging.Logger):
    """Чтение проверочных мест вместе с записью обмена: (итог, link)."""
    trace = _usb_trace_start(device, logger)
    t0 = time.monotonic()
    try:
        res = _probe_read_bytes(device, capacity, logical)
    finally:
        text = _usb_trace_stop(trace) if trace else ""
    hung = res is None and time.monotonic() - t0 >= _PROBE_READ_DEADLINE_SEC
    return res, _usb_link_stats(text, hung) if trace else {}


_READER_RULES_DIR = Path("/run/udev/rules.d")
_USB_STORAGE_DRV = Path("/sys/bus/usb/drivers/usb-storage")
# Устройства, у которых в таблице ядра (unusual_devs.h) стоит ровно один флаг
# US_FL_BULK_IGNORE_TAG: new_id берёт флаги у образца. Второе — для старых ядер.
_IGNORE_TAG_REFS = ("0603 8611", "13fe 3600")
_READER_RETURN_SEC = 20
# Флаг и правило общие для всех ридеров одной модели — обход по одному.
_READER_BYPASS_LOCK = "/dev/reader-bypass"


def _reader_rule_path(usb: Path) -> Path:
    vid, pid = ((usb / n).read_text().strip() for n in ("idVendor", "idProduct"))
    return _READER_RULES_DIR / f"61-diskmanager-reader-{vid}-{pid}.rules"


def _reader_bypassed(device: str) -> bool:
    usb = _usb_reader_dir(device)
    try:
        return usb is not None and _reader_rule_path(usb).exists()
    except OSError:                      # ридер отключили
        return False


def _reader_blocks(usb: Path) -> list:
    return sorted(p.name for p in usb.glob("*:*/host*/target*/*/block/*"))


def _reader_claim(usb: Path) -> tuple[list, str | None, str | None]:
    """Занять диски ридера, чтобы их не подключили перед отключением.
    Пустое гнездо (объём 0) не открывается и смонтировано быть не может."""
    return _excl_claim_devices([f"/dev/{n}" for n in _reader_blocks(usb)
                                if _sysfs_str(n, "size") != "0"])


def _reader_reconnect(usb: Path, size: str, claims: list) -> str | None:
    """Отключить и включить USB-устройство; имя диска с картой или None.

    claims отпускаются сразу после отключения: открытый дескриптор держал
    бы прежнее имя диска."""
    try:
        (usb / "authorized").write_text("0")
        _close_fds(claims)
        claims.clear()
        time.sleep(2)
    finally:
        (usb / "authorized").write_text("1")
    deadline = time.monotonic() + _READER_RETURN_SEC
    while time.monotonic() < deadline:
        time.sleep(0.5)
        for name in _reader_blocks(usb):
            if _sysfs_str(name, "size") == size:
                return name
    return None


def _cmd_reader_bypass(device: str, size: str, logger: logging.Logger) -> int:
    """Обойти ошибку ридера «ответ с чужим номером».

    Ядро умеет не сверять номер ответа, но включает это только устройствам
    из своей таблицы; new_id переносит флаг на этот ридер до перезагрузки.
    Сверка номеров защищала данные, поэтому карта остаётся только для
    чтения, а проверочные места читаются дважды. Не помогло — всё назад."""
    def _fail(error: str, rc: int = 2, **kw) -> int:
        logger.warning("reader-bypass device=%s error=%s %s", device, error, kw)
        return _emit({"ok": False, "error": error, "device": device, **kw}, rc)

    if (not _validate_device(device) or _validate_partition(device)
            or not size.isdigit() or int(size) <= 0):
        return _fail("invalid_device")
    usb = _usb_reader_dir(device)
    if usb is None:
        return _fail("not_usb")
    vid, pid = (usb / "idVendor").read_text().strip(), (usb / "idProduct").read_text().strip()
    drivers = [(d.parent / "driver").resolve().name
               for d in usb.glob("*:*/bInterfaceNumber")]
    if (not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", f"{vid}:{pid}")
            or not drivers or set(drivers) != {"usb-storage"}):
        return _fail("unsupported_reader")
    # 0 — сбоящий ридер мог «потерять» карту; другой объём — другая карта.
    if _sysfs_str(device, "size") not in (size, "0"):
        return _fail("device_changed")
    blocks = [f"/dev/{n}" for n in _reader_blocks(usb)]
    fds, err, busy = _try_op_lock_devices([_READER_BYPASS_LOCK, *blocks])
    if err:
        return _fail(err, details=busy)

    match = (f'SUBSYSTEM=="block", ATTRS{{idVendor}}=="{vid}", '
             f'ATTRS{{idProduct}}=="{pid}", ')
    readonly = f'RUN+="{shutil.which("blockdev") or "/usr/sbin/blockdev"} --setro $devnode"\n'
    # Запрос по 1 МиБ через границу 4 МиБ этот ридер обрывает через 5 секунд
    # (sense B/30/00), по 120 КиБ на тех же местах — ни разу (Genesys 05e3:0732).
    readonly += match + 'ENV{DEVTYPE}=="disk", ATTR{queue/max_sectors_kb}="120"\n'

    rule = _reader_rule_path(usb)
    # Обход мог уже работать: ранний отказ не должен снять защиту от записи.
    rule_before = rule.read_text() if rule.exists() else None

    def _rule(text: str | None) -> None:
        if text is None:
            rule.unlink(missing_ok=True)
        else:
            rule.parent.mkdir(parents=True, exist_ok=True)
            rule.write_text(text)
        subprocess.run(["udevadm", "control", "--reload"],
                       capture_output=True, timeout=15, check=False)

    def _flag_off() -> None:
        # remove_id снимает по одной записи, повторный запуск их копит.
        for _i in range(8):
            if f"{vid} {pid}" not in (_USB_STORAGE_DRV / "new_id").read_text():
                return
            (_USB_STORAGE_DRV / "remove_id").write_text(f"{vid} {pid}")

    done = flagged = False
    claims: list = []
    try:
        # Пока не проверено — рабочий стол карту не подключает.
        _rule(match + 'ENV{UDISKS_IGNORE}="1", ' + readonly)
        claims, err, busy = _reader_claim(usb)
        if err:
            return _fail(err, details=busy)
        ok, err, busy, mounts = _reset_mounts_guard(blocks)
        if not ok:
            return _fail(err, details=busy, mounts=mounts)
        if any(True for b in blocks for _h in
               (_SYSFS_BLOCK_DIR / Path(b).name).glob("**/holders/*")):
            return _fail("device_busy")
        # Обход этой модели уже включён — флаг на месте, второй не нужен.
        reuse = rule_before is not None and (
            f"{vid} {pid}" in (_USB_STORAGE_DRV / "new_id").read_text())
        if not reuse:
            _flag_off()
        for ref in () if reuse else _IGNORE_TAG_REFS:
            try:
                (_USB_STORAGE_DRV / "new_id").write_text(f"{vid} {pid} 0 {ref}")
                flagged = True
                break
            except OSError as exc:
                logger.info("reader-bypass: образец %s не подошёл: %s", ref, exc)
        if not flagged and not reuse:
            return _fail("unsupported_kernel")
        logger.warning("reader-bypass start device=%s reader=%s:%s reuse=%s uid=%s",
                       device, vid, pid, reuse, os.getuid())
        name = _reader_reconnect(usb, size, claims)
        read_ok = name and _probe_read_bytes(
            f"/dev/{name}", int(size) * 512,
            _sysfs_int(name, "queue/logical_block_size", 512))
        if read_ok is not True:
            return _fail("bypass_failed", 3, read_ok=read_ok)
        subprocess.run(["udevadm", "settle", "--timeout=10"],
                       capture_output=True, timeout=15, check=False)
        if _sysfs_str(name, "ro") != "1":
            return _fail("readonly_failed", 3)
        _rule(match + readonly)
        done = True
        subprocess.run(["udevadm", "trigger", "--action=change",
                        f"--sysname-match={name}*", "--subsystem-match=block"],
                       capture_output=True, timeout=15, check=False)
        logger.warning("reader-bypass done device=/dev/%s", name)
        return _emit({"ok": True, "device": f"/dev/{name}"}, 0)
    except (OSError, subprocess.SubprocessError) as exc:
        return _fail("bypass_failed", 3, details=str(exc))
    finally:
        if not done:
            try:
                if flagged:
                    _flag_off()
                    if not claims:
                        claims, err, busy = _reader_claim(usb)
                        if err:          # карту успели подключить: защиту не снимаем
                            raise OSError(f"{err}: {busy}")
                _rule(rule_before)
                if flagged:
                    _reader_reconnect(usb, size, claims)
            except (OSError, subprocess.SubprocessError) as exc:
                logger.error("reader-bypass: откат не завершён: %s", exc)
        _close_fds(claims)
        _release_op_locks(fds)


def _cmd_reader_probe(device: str, logger: logging.Logger) -> int:
    """Проба «ридер или карта»: INQUIRY → TEST UNIT READY → READ CAPACITY
    → чтение 1 МиБ в трёх местах. Только чтение — ни op-lock, ни
    mount-guard не нужны."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if Path(device).name.startswith("mmcblk"):
        # Родной MMC-слот не говорит по SCSI — sg_* там не применимы,
        # а их отказ был бы ложным «ридер не отвечает».
        logger.info("reader-probe skipped: native mmc device=%s", device)
        return _emit({"ok": True, "unsupported_transport": True,
                      "device": device}, 0)
    for tool in ("sg_inq", "sg_turs", "sg_readcap"):
        if not shutil.which(tool):
            return _emit({"ok": False, "error": "sg3_utils_missing",
                          "tool": tool}, 2)
    state0 = _media_state(device) or ""
    logger.info("reader-probe start device=%s state=%s uid=%s",
                device, state0, os.getuid())
    t0 = time.monotonic()

    def _detached() -> bool:
        if not (_SYSFS_BLOCK_DIR / Path(device).name).is_dir():
            return True
        # Другой объём (или 0) — карту вынули или заменили, результат уже
        # про два разных носителя. Новый diskseq при том же объёме даёт и
        # сбоящий ридер — это link_lost, пробу не обрываем.
        cur = _media_state(device) or ""
        return bool(state0 and cur
                    and cur.partition("-")[2] != state0.partition("-")[2])

    # Пустое гнездо часто отвечает «готов, объём 0» — отличаем от карты
    # по размеру в sysfs до вердикта.
    size_sectors = _sysfs_str(device, "size")
    empty_slot = bool(size_sectors and size_sectors.isdigit()
                      and int(size_sectors) == 0)

    def _finish(payload: dict) -> int:
        payload.setdefault("detached", _detached())
        payload["empty_slot"] = empty_slot
        payload["media_state"] = state0
        payload["link_lost"] = bool(
            not payload["detached"] and state0
            and (_media_state(device) or state0) != state0)
        payload["ok"] = True
        logger.info(
            "reader-probe done device=%s in %.1fs inquiry_ok=%s ready=%s "
            "capacity=%s read_ok=%s empty_slot=%s detached=%s link_lost=%s",
            device, round(time.monotonic() - t0, 1),
            payload.get("inquiry_ok"), payload.get("ready"),
            payload.get("capacity_bytes"), payload.get("read_ok"),
            payload["empty_slot"], payload.get("detached"),
            payload["link_lost"])
        return _emit(payload, 0)

    def _result(**kw):
        base = {"inquiry_ok": False, "ready": False, "sense": "",
                "capacity_bytes": 0, "read_ok": None}
        base.update(kw)
        return _finish(base)

    rc, out, err = _probe_run(["sg_inq", device],
                              _READER_PROBE_TIMEOUT_S, logger)
    if rc is None:
        return _result(probe_error=err)
    if _detached():
        return _result()
    if rc != 0:
        if rc in (1, 5) or rc >= 50:
            # Команда не поддержана или не дошла до устройства (OS-ошибки
            # sg3_utils — 50+errno) — не диагноз «ридер не отвечает».
            return _result(probe_error="inquiry_failed")
        return _result(sense=out)

    # TEST UNIT READY; unit attention (rc 6) — повтор один раз.
    rc_t, sense, err_t = _probe_run(["sg_turs", "-v", device],
                                    _READER_PROBE_TIMEOUT_S, logger)
    if rc_t == 6:
        rc_t, sense, err_t = _probe_run(["sg_turs", "-v", device],
                                        _READER_PROBE_TIMEOUT_S, logger)
    if rc_t is None:
        return _result(inquiry_ok=True, sense=sense, probe_error=err_t)
    if _detached():
        return _result(inquiry_ok=True, sense=sense)
    if rc_t != 0:
        if rc_t == 5 or rc_t >= 50:
            # Команда не поддержана или не дошла — не диагноз карты.
            return _result(inquiry_ok=True, probe_error="turs_failed")
        return _result(inquiry_ok=True, sense=sense)
    # При успехе «-v» печатает лишь CDB-диагностику, а не sense —
    # не носим её дальше, иначе пустое гнездо выглядит «ошибкой».
    sense = ""

    # Объём; чтение — только после успешных turs и readcap с ненулевым объёмом.
    # Unit attention (rc 6) — повтор один раз, как у sg_turs.
    rc_c, out_c, err_c = _probe_run(["sg_readcap", "--readonly", device],
                                    _READER_PROBE_TIMEOUT_S, logger)
    if rc_c == 6:
        rc_c, out_c, err_c = _probe_run(["sg_readcap", "--readonly", device],
                                        _READER_PROBE_TIMEOUT_S, logger)
    if _detached():
        return _result(inquiry_ok=True, ready=True, sense=sense)
    if rc_c is None:
        return _result(inquiry_ok=True, ready=True, sense=sense,
                       probe_error=err_c)
    if rc_c != 0:
        # Отказ readcap — классифицируем по его собственной диагностике,
        # а не по sense успешного turs.
        diag = ((out_c or "") + " " + (err_c or "")).strip()
        dl = diag.lower()
        if ("not present" in dl or "no medium" in dl
                or "medium error" in dl or "not ready" in dl):
            return _result(inquiry_ok=True, ready=False, sense=diag)
        if rc_c == 5 or rc_c >= 50 or "illegal request" in dl or "invalid command" in dl:
            # Команда не поддержана или не дошла до устройства —
            # геометрию не определить, а не «карта не опознаётся».
            return _result(inquiry_ok=True, ready=True, sense=sense,
                           probe_error="readcap_unsupported")
        return _result(inquiry_ok=True, ready=True, sense=diag or sense)
    capacity = _readcap_capacity(out_c)
    logical = _readcap_block_size(out_c)

    read_ok, link = None, {}
    if capacity > 0:
        read_ok, link = _probe_read_traced(device, capacity, logical, logger)
        if _detached():
            read_ok = None
        logger.info("reader-probe read_ok=%s link=%s device=%s",
                    read_ok, link, device)
    return _result(inquiry_ok=True, ready=True, sense=sense,
                   capacity_bytes=capacity, link=link,
                   read_ok=False if read_ok == "differs" else read_ok,
                   read_differs=read_ok == "differs",
                   bypass=_reader_bypassed(device))


_SYSFS_BLOCK_DIR = Path("/sys/block")


def _sysfs_read_at(dir_fd: int, rel: str) -> str:
    """Чтение sysfs-атрибута через dir-fd — привязка к тому же
    sysfs-объекту устройства, что и соседние атрибуты."""
    return _sysfs_try_read_at(dir_fd, rel) or ""


def _sysfs_try_read_at(dir_fd: int, rel: str) -> str | None:
    """То же, но различает «файл отсутствует» (None) и пустое значение."""
    try:
        with os.fdopen(os.open(rel, os.O_RDONLY, dir_fd=dir_fd)) as fh:
            return fh.read().strip()
    except OSError:
        return None


def _cmd_queue_depth_set(device: str, depth: int, logger: logging.Logger,
                         expected_diskseq: str | None = None,
                         expected_serial: str | None = None) -> int:
    """Cap NCQ queue_depth via /sys/block/<dev>/device/queue_depth (reversible)."""
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if depth < _QUEUE_DEPTH_MIN or depth > _QUEUE_DEPTH_MAX:
        return _emit({"ok": False, "error": "invalid_depth", "details": depth}, 2)
    name = os.path.basename(device)
    # dir-fd пинит sysfs-ОБЪЕКТ устройства: все атрибуты через openat
    # принадлежат ему одному — замена диска за время авторизации pkexec
    # не может подставить заместителя ни в проверку, ни в запись.
    try:
        dir_fd = os.open(str(_SYSFS_BLOCK_DIR / name),
                         os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return _emit({"ok": False, "error": "no_queue_depth",
                      "details": device}, 2)
    try:
        if expected_diskseq:
            cur_seq = _sysfs_try_read_at(dir_fd, "diskseq")
            if cur_seq is None:
                # sysfs без diskseq (ядро <5.14) — идентичность
                # непроверяема, отказ явно.
                return _emit({"ok": False, "error": "cannot_verify_identity",
                              "device": device, "details": "diskseq"}, 2)
            if cur_seq != str(expected_diskseq):
                return _emit({"ok": False, "error": "device_changed",
                              "device": device}, 2)
        if expected_serial:
            # Серийник из sysfs через тот же dir-fd — smartctl по имени
            # /dev/sdX дал бы серийник ЗАМЕЩАЮЩЕГО диска (TOCTOU).
            exp = str(expected_serial).strip()
            ident_vals = [
                _sysfs_try_read_at(dir_fd, "device/serial"),
                _sysfs_try_read_at(dir_fd, "device/wwid"),
            ]
            ident_vals = [v for v in ident_vals if v]
            if not exp or not ident_vals:
                return _emit({"ok": False, "error": "cannot_verify_identity",
                              "device": device, "details": "serial"}, 2)
            # Подстрока небезопасна: пустой exp прошёл бы везде, короткий
            # совпал бы с чужим wwid — сравнение по токенам.
            if not any(
                    exp == v or exp in v.split() for v in ident_vals):
                return _emit({"ok": False, "error": "serial_mismatch",
                              "device": device, "details": ident_vals}, 2)
        prev = None
        raw_prev = _sysfs_read_at(dir_fd, "device/queue_depth")
        if not raw_prev:
            return _emit({"ok": False, "error": "no_queue_depth",
                          "details": device}, 2)
        try:
            prev = int(raw_prev)
        except ValueError:
            pass
        try:
            qd_fd = os.open("device/queue_depth",
                            os.O_WRONLY | os.O_TRUNC, dir_fd=dir_fd)
        except OSError:
            return _emit({"ok": False, "error": "no_queue_depth",
                          "details": device}, 2)
        logger.warning("queue-depth-set device=%s depth=%s prev=%s uid=%s",
                       device, depth, prev, os.getuid())
        try:
            os.write(qd_fd, str(depth).encode())
        except OSError as exc:
            return _emit({"ok": False, "error": "write_failed",
                          "details": str(exc)}, 3)
        finally:
            os.close(qd_fd)
    finally:
        os.close(dir_fd)
    return _emit({"ok": True, "device": device, "depth": depth,
                  "prev_depth": prev}, 0)


# ---------------------------------------------------------------------------
# Уровень Victoria: seek-тесты, AAM, области диска, refresh слабых блоков
# ---------------------------------------------------------------------------

_SEEK_PATTERNS = ("butterfly", "random")
_SEEK_COUNT_MIN, _SEEK_COUNT_MAX = 10, 2000
_AAM_LEVELS = {0} | set(range(128, 255))
_REFRESH_MAX_BLOCKS_LIMIT = 2000


def _cmd_seek_scan(device: str, pattern: str, count: int,
                   logger: logging.Logger) -> int:
    """Latency of patterned seeks — аналог butterfly/random-seek теста
    Victoria. Только чтение (O_DIRECT), безопасен на смонтированном диске:
    головка прыгает между краями (butterfly) или случайно (random) —
    рост разброса задержек указывает на деградацию актуатора."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if pattern not in _SEEK_PATTERNS:
        return _emit({"ok": False, "error": "invalid_pattern", "details": pattern}, 2)
    count = max(_SEEK_COUNT_MIN, min(_SEEK_COUNT_MAX, int(count)))
    logical = _sysfs_int(device, "queue/logical_block_size", 512)
    total = _sysfs_int(device, "size", 0)  # секторы по 512 байт
    if total <= 0:
        return _emit({"ok": False, "error": "size_unknown", "details": device}, 2)
    block_sectors = logical // 512
    buf = mmap.mmap(-1, max(logical, 4096))
    try:
        fd = os.open(device, os.O_RDONLY | os.O_DIRECT)
    except OSError as exc:
        return _emit({"ok": False, "error": "open_failed", "details": str(exc)}, 3)
    rng = random.Random(0x5EED)
    lat = []
    errors = 0
    try:
        blk_max = max(0, total // block_sectors - 1)  # блоки, не сектора
        for i in range(count):
            if pattern == "butterfly":
                # Края навстречу друг другу: 0, last, step, last-step…
                # Позиции считаются в блоках — выравнивание O_DIRECT
                # сохраняется и на 4Kn-дисках.
                span = max(1, count // 2)
                half = blk_max // 2
                step = min(half, (i // 2) * max(1, half // span))
                lba = (step if i % 2 == 0 else blk_max - step) * block_sectors
            else:
                lba = rng.randint(0, blk_max) * block_sectors
            try:
                t0 = time.monotonic()
                os.preadv(fd, [memoryview(buf)[:logical]], lba * 512)
                lat.append((time.monotonic() - t0) * 1000)
            except OSError:
                errors += 1
    finally:
        os.close(fd)
    if not lat:
        return _emit({"ok": False, "error": "all_reads_failed", "errors": errors}, 3)
    if 2 * len(lat) < count:
        return _emit({"ok": False, "error": "insufficient_samples",
                      "samples": len(lat), "errors": errors}, 3)
    lat.sort()
    n = len(lat)
    stats = {
        "ok": True, "device": device, "pattern": pattern,
        "count": n, "errors": errors,
        "min_ms": round(lat[0], 2),
        "avg_ms": round(sum(lat) / n, 2),
        "p50_ms": round(lat[n // 2], 2),
        "p95_ms": round(lat[int(n * 0.95) - 1], 2),
        "max_ms": round(lat[-1], 2),
    }
    return _emit(stats, 0)


def _parse_hdparm_acoustic(stdout: str) -> int | None:
    m = re.search(r"acoustic_management\s*=\s*(\d+)", stdout or "")
    return int(m.group(1)) if m else None


def _cmd_aam_get(device: str, logger: logging.Logger) -> int:
    """Текущий уровень AAM (Acoustic Management) через hdparm -M."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    try:
        proc = subprocess.run(
            ["hdparm", "-M", device],
            capture_output=True, text=True, timeout=15, check=False)
    except FileNotFoundError:
        return _emit({"ok": False, "error": "hdparm_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    level = _parse_hdparm_acoustic(proc.stdout)
    raw_l = (proc.stdout or "").lower()
    # Уровень распознан либо hdparm явно ответил про acoustic —
    # иначе «нет данных» (непривилегированный вызов печатает лишь имя).
    supported = level is not None or "acoustic" in raw_l
    return _emit({
        "ok": proc.returncode == 0, "device": device, "level": level,
        "supported": bool(supported), "raw": (proc.stdout or "").strip(),
        "stderr": (proc.stderr or "").strip(),
        "error": None if proc.returncode == 0 else "hdparm_failed",
    }, 0 if proc.returncode == 0 else 3)


def _cmd_aam_set(device: str, level: int, logger: logging.Logger) -> int:
    """hdparm -M N — AAM. Технология мёртвая на большинстве дисков
    после ~2010 (прошивки игнорируют), но команда безвредна: диск либо
    применит уровень, либо вернёт «not supported»."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    if int(level) not in _AAM_LEVELS:
        return _emit({"ok": False, "error": "invalid_level", "details": level}, 2)
    logger.warning("aam-set device=%s level=%s uid=%s", device, level, os.getuid())
    try:
        proc = subprocess.run(
            ["hdparm", "-M", str(int(level)), device],
            capture_output=True, text=True, timeout=15, check=False)
    except FileNotFoundError:
        return _emit({"ok": False, "error": "hdparm_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    return _emit({
        "ok": proc.returncode == 0, "device": device, "level": int(level),
        "raw": (proc.stdout or "").strip(),
        "stderr": (proc.stderr or "").strip(),
        "error": None if proc.returncode == 0 else "hdparm_failed",
    }, 0 if proc.returncode == 0 else 3)


def _cmd_drive_areas_info(device: str, logger: logging.Logger) -> int:
    """HPA/DCO + ATA Security — только чтение (hdparm -N, --dco-identify,
    -I). Изменение HPA/паролей сознательно не реализовано: снятие HPA
    меняет видимый объём, забытый ATA-пароль окирпичивает диск — это
    уровень PC-3000, а не безопасного флоу."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    out = {"ok": True, "device": device, "hpa": None, "dco": None,
           "security": None}
    try:
        proc = subprocess.run(
            ["hdparm", "-N", device],
            capture_output=True, text=True, timeout=15, check=False)
        raw = (proc.stdout or "").strip()
        enabled = "HPA is enabled" in raw
        nums = re.search(r"max sectors\s*=\s*(\d+)/(\d+)", raw)
        out["hpa"] = {
            "available": proc.returncode == 0 and "max sectors" in raw,
            "enabled": enabled,
            "max_current": int(nums.group(1)) if nums else None,
            "max_native": int(nums.group(2)) if nums else None,
            "raw": raw,
        }
    except (FileNotFoundError, subprocess.TimeoutExpired):
        out["hpa"] = {"available": False, "raw": ""}
    try:
        proc = subprocess.run(
            ["hdparm", "--dco-identify", device],
            capture_output=True, text=True, timeout=15, check=False)
        raw = (proc.stdout or "").strip()
        out["dco"] = {
            "available": proc.returncode == 0
            and len(raw.splitlines()) > 1,
            "raw": "\n".join(raw.splitlines()[:40]),
        }
    except (FileNotFoundError, subprocess.TimeoutExpired):
        out["dco"] = {"available": False, "raw": ""}
    try:
        proc = subprocess.run(
            ["hdparm", "-I", device],
            capture_output=True, text=True, timeout=15, check=False)
        raw = proc.stdout or ""
        sec_block = ""
        m = re.search(r"Security:\n((?:\t.*\n?)+)", raw)
        if m:
            sec_block = m.group(1)
        low = sec_block.lower()
        # hdparm печатает "not\t<state>" для отрицания — простой
        # substring-матч даёт ложное срабатывание. Состояние true, если
        # строка начинается с него без "not".
        def _sec_flag(name: str) -> bool:
            return any(
                ln.lstrip() == name
                or ln.lstrip().startswith(name + " ")
                or ln.lstrip().startswith(name + ":")
                for ln in low.splitlines())
        out["security"] = {
            "available": proc.returncode == 0 and "Security:" in raw,
            "supported": _sec_flag("supported"),
            "enabled": _sec_flag("enabled"),
            "locked": _sec_flag("locked"),
            "frozen": _sec_flag("frozen"),
            "expired": _sec_flag("expired"),
            "raw": sec_block.strip(),
        }
    except (FileNotFoundError, subprocess.TimeoutExpired):
        out["security"] = {"available": False, "raw": ""}
    return _emit(out, 0)


_SPEED_GRAPH_POINTS = 188        # столько же, сколько у Victoria Quick Scan
_SPEED_GRAPH_CHUNK = 1024 * 1024
_SPEED_GRAPH_CHUNKS = 8          # на точку, не считая первого (подвод головки)
_SPEED_GRAPH_SECONDS = 180.0


def _speed_dips(speeds: list) -> list[int]:
    """Точки заметно медленнее соседей (плавный спад HDD провалом не считаем)."""
    dips = []
    for i, val in enumerate(speeds):
        near = sorted(v for v in speeds[max(0, i - 5):i] + speeds[i + 1:i + 6]
                      if v)
        if val and near and val < 0.6 * near[len(near) // 2]:
            dips.append(i)
    return dips


def _cmd_speed_graph(device: str, logger: logging.Logger) -> int:
    """Быстрый график: скорость чтения в 188 точках по всему диску.

    Только чтение (O_DIRECT) — можно на подключённом диске. Провал
    перемеряется один раз: чужое чтение в этот миг не выдаём за дефект."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    chunk = _SPEED_GRAPH_CHUNK
    span = chunk * (_SPEED_GRAPH_CHUNKS + 1)
    size = _sysfs_int(device, "size", 0) * 512
    if size < span * 2:
        return _emit({"ok": False, "error": "size_unknown", "details": device}, 2)
    count = min(_SPEED_GRAPH_POINTS, size // span)
    offsets = [(size - span) * i // (count - 1) // chunk * chunk
               for i in range(count)]
    try:
        fd = os.open(device, os.O_RDONLY | os.O_DIRECT)
    except OSError as exc:
        return _emit({"ok": False, "error": "open_failed", "details": str(exc)}, 3)
    buf = mmap.mmap(-1, chunk)
    view = memoryview(buf)

    deadline = time.monotonic() + _SPEED_GRAPH_SECONDS

    def measure(offset: int):
        """(МБ/с, мс до ответа), None — ошибка чтения, False — вышло время."""
        try:
            t0 = time.monotonic()
            if os.preadv(fd, [view], offset) != chunk:
                return None
            t1 = time.monotonic()
            for n in range(1, _SPEED_GRAPH_CHUNKS + 1):
                if time.monotonic() > deadline:
                    return False
                if os.preadv(fd, [view], offset + n * chunk) != chunk:
                    return None
            took = max(time.monotonic() - t1, 1e-6)
        except OSError:
            return None
        return (_SPEED_GRAPH_CHUNKS * chunk / 1e6 / took, (t1 - t0) * 1000)

    points = []
    try:
        for offset in offsets:
            if time.monotonic() > deadline:
                break
            point = measure(offset)
            if point is False:
                break
            points.append(point)
            # Ход замера — в stderr: в stdout только итоговый JSON.
            print(json.dumps({
                "point": [offset, round(point[0], 1) if point else 0],
                "count": count, "size": size}), file=sys.stderr, flush=True)
        for i in _speed_dips([p[0] if p else 0 for p in points]):
            if time.monotonic() > deadline:
                break
            again = measure(offsets[i])
            if again and again[0] > points[i][0]:
                points[i] = again
    finally:
        os.close(fd)
    speeds = [p[0] if p else 0 for p in points]
    good = [v for v in speeds if v]
    if not good:
        return _emit({"ok": False, "error": "all_reads_failed"}, 3)
    waits = [p[1] for p in points if p]
    logger.info("speed-graph device=%s points=%s", device, len(points))
    return _emit({
        "ok": True, "device": device, "size": size,
        # [смещение в байтах, МБ/с]; 0 — место не прочиталось
        "points": [[o, round(v, 1)] for o, v in zip(offsets, speeds)],
        "dips": _speed_dips(speeds),
        "errors": len(speeds) - len(good),
        "min_mbps": round(min(good), 1),
        "avg_mbps": round(sum(good) / len(good), 1),
        "max_mbps": round(max(good), 1),
        "access_ms": round(sorted(waits)[len(waits) // 2], 2),
        "truncated": len(points) < count,
    }, 0)


def _scan_slow_blocks(device: str, serial: str,
                      threshold_ms: float) -> list[int]:
    """LBA медленных блоков из нашего же ndjson поверхностного скана —
    доверенный источник, как _scan_bad_sectors для ремапа. Блоки с
    ошибкой чтения НЕ входят (их нечего перезаписывать — это ремап)."""
    path = _surface_result_path(device, serial)
    slow: dict[int, None] = {}  # только медленные: блоков на диске миллионы
    try:
        with path.open() as fh:
            for line in fh:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("kind") in ("block", "recheck"):
                    lba = int(rec["lba"])
                    slow.pop(lba, None)  # верна последняя запись о блоке
                    if ("error" not in rec
                            and float(rec.get("ms") or 0) >= threshold_ms):
                        slow[lba] = None
    except OSError:
        pass
    return list(slow)


def _append_recheck(device: str, serial: str,
                    times: dict[int, float | None],
                    logger: logging.Logger) -> None:
    """Дописать в результат скана время ответа освежённых блоков — карта
    покажет их нынешнее состояние и после перезапуска программы."""
    path = _surface_result_path(device, serial)
    try:
        st = path.stat()
        with path.open("a", encoding="utf-8") as fh:
            for lba, ms in times.items():
                rec = {"kind": "recheck", "lba": lba}
                rec.update({"error": "EIO"} if ms is None else {"ms": ms})
                fh.write(json.dumps(rec) + "\n")
        # Дата файла — это дата проверки, освежение её не меняет.
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError as exc:
        logger.warning("refresh: scan result not updated: %s", exc)


def _refresh_result_path(device: str, serial: str) -> Path:
    return _SURFACE_DIR / (
        f"{_safe_name(Path(device).name)}.{_safe_name(serial)}.refresh.ndjson")


def _refresh_session_path() -> Path:
    """Session-файл живого refresh-run (по _RECOVERY_DIR на момент вызова —
    не константа: иначе тесты с подменённой _RECOVERY_DIR ломались бы)."""
    return _RECOVERY_DIR / "refresh.session.json"


def _refresh_run_lock_path() -> Path:
    """Глобальный лок refresh'а: op-lock пер-дисковый, а session-файл
    один — два прогона на РАЗНЫХ дисках перезаписали бы стоп-таргет
    друг друга. Refresh сериализуем целиком."""
    return _RECOVERY_DIR / "refresh.run.lock"


def _write_refresh_session(*, pid: int, device: str, serial: str,
                          token: str | None = None) -> bool:
    """Маркер «refresh пишет прямо сейчас»: refresh-stop целится по pid'у
    из него (клиент без root'а не может слать сигналы напрямую)."""
    payload = {
        "pid": pid,
        "token": token,
        "start_ticks": _read_proc_start_ticks(pid),
        "device": device,
        "serial": serial,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        _ensure_recovery_dir()
        tmp = _refresh_session_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=True), encoding="utf-8")
        tmp.replace(_refresh_session_path())
        return True
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        return False


def _read_refresh_session() -> dict | None:
    try:
        data = json.loads(_refresh_session_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("pid"), int):
            return data
    except Exception:
        pass
    return None


def _clear_refresh_session() -> None:
    try:
        _refresh_session_path().unlink(missing_ok=True)
    except OSError:
        # best-effort: op-lock всё равно сериализует операции; read-сторона
        # (refresh-stop) сама отбросит мёртвую/чужую запись.
        pass


def _verify_refresh_pid(pid: int) -> bool:
    """True only if pid is alive and its cmdline belongs to refresh-run."""
    try:
        cmdline_path = Path(f"/proc/{pid}/cmdline")
        if not cmdline_path.exists():
            return False
        raw = cmdline_path.read_bytes()
        cmdline = raw.replace(b"\x00", b" ").decode("utf-8", errors="replace")
        return "refresh-run" in cmdline
    except Exception:
        return False


def _verify_refresh_session(session: dict) -> bool:
    """pid жив, не переиспользован (start_ticks совпадает) и это refresh-run."""
    try:
        pid = int(session["pid"])
    except Exception:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    actual_ticks = _read_proc_start_ticks(pid)
    if actual_ticks is None or actual_ticks != session.get("start_ticks"):
        return False
    return _verify_refresh_pid(pid)


# Столько читаем в стороне перед перечиткой: иначе диск ответит из своего
# кэша и любое место покажется быстрым.
_REFRESH_CACHE_FLUSH_BLOCKS = 256
_REFRESH_CACHE_FLUSH_SECONDS = 15.0


def _refresh_reread(fd: int, buf, lbas: list[int], total: int,
                    block_sectors: int, logical: int,
                    stop_flag: dict) -> dict[int, float | None] | None:
    """Перечитать освежённые блоки: LBA → мс (None — не прочитался).

    None — перечитка не закончена (попросили остановиться).
    shortcut: 256 МиБ в стороне вытесняют кэш обычного диска; для моделей с
    кэшем 512 МБ увеличить _REFRESH_CACHE_FLUSH_BLOCKS."""
    view = memoryview(buf)
    size = block_sectors * 512
    blocks = max(1, total // block_sectors)
    first = lbas[0] // block_sectors + blocks // 2
    deadline = time.monotonic() + _REFRESH_CACHE_FLUSH_SECONDS
    for i in range(min(_REFRESH_CACHE_FLUSH_BLOCKS, blocks)):
        if stop_flag["stop"]:
            return None
        if time.monotonic() > deadline:
            break
        try:
            os.preadv(fd, [view[:size]], ((first + i) % blocks) * size)
        except OSError:
            pass  # чужое плохое место перечитке не мешает
    times: dict[int, float | None] = {}
    for lba in lbas:
        if stop_flag["stop"]:
            return None
        want = min(size, max(logical, (total - lba) * 512))
        t0 = time.monotonic()
        try:
            ok = os.preadv(fd, [view[:want]], lba * 512) == want
        except OSError:
            ok = False
        ms = round((time.monotonic() - t0) * 1000, 2)
        times[lba] = ms if ok else None
    return times


def _cmd_refresh_run(device: str, serial: str, threshold_ms: float,
                     max_blocks: int, no_backup_ack: bool,
                     logger: logging.Logger,
                     run_token: str | None = None) -> int:
    """Refresh (аналог Victoria Refresh): медленные блоки читаются и
    записываются обратно ТЕМИ ЖЕ данными — прошивка переоценивает margin
    и при необходимости сама ремапит. Опасность: запись на диск (та же
    информация, но пропажа питания посреди pwrite теряет блок) — потому
    mount-guard, serial-check, op-lock и per-write перепроверка mounts,
    как в sector-remap. Источник LBA — только наш файл скана."""
    if not _validate_device(device) or _validate_partition(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    threshold_ms = max(20.0, min(5000.0, float(threshold_ms)))
    max_blocks = max(1, min(_REFRESH_MAX_BLOCKS_LIMIT, int(max_blocks)))
    try:
        _ensure_recovery_dir()
        lock_fd = os.open(_device_op_lock_path(device), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        return _emit({"ok": False, "error": "lock_failed", "details": str(exc)}, 1)
    run_lock_fd: Optional[int] = None
    session_owned = False
    try:
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return _emit({"ok": False, "error": "device_busy", "device": device}, 2)
        # Сессия одна на всех — сериализуем прогоны глобальным локом:
        # refresh на другом диске в это же время перезаписал бы наш
        # session-файл, и его stop попал бы в чужой pid.
        try:
            run_lock_fd = os.open(
                _refresh_run_lock_path(), os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(run_lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            if run_lock_fd is not None:
                os.close(run_lock_fd)
                run_lock_fd = None
            return _emit({"ok": False, "error": "refresh_busy",
                          "device": device}, 2)
        # Сессия+обработчик ДО любой долгой работы: refresh-stop (мягкая
        # остановка клиента по дедлайну) целится по этому pid'у; SIGTERM
        # ставит флаг, цикл прерывается МЕЖДУ блоками — fsync и финальная
        # запись выполняются, лок отпускается штатно.
        session_owned = _write_refresh_session(
            pid=os.getpid(), device=device, serial=serial,
            token=run_token)
        stop_flag = {"stop": False}

        def _on_refresh_term(_signum, _frame):
            stop_flag["stop"] = True
        signal.signal(signal.SIGTERM, _on_refresh_term)
        actual = _device_serial_smartctl(device)
        if actual is None:
            return _emit({"ok": False, "error": "serial_unknown", "device": device}, 2)
        if actual.strip() != str(serial).strip():
            return _emit({"ok": False, "error": "serial_mismatch",
                          "device": device, "details": actual}, 2)
        usb_state = _device_via_usb(device)
        if usb_state is not False:
            return _emit({"ok": False,
                          "error": "usb_bridge" if usb_state else "transport_unknown",
                          "device": device}, 2)
        mounts = _get_mounts_for_device(device)
        if mounts:
            return _emit({"ok": False, "error": "device_mounted",
                          "device": device, "mount_points": mounts}, 2)
        lbas = sorted(set(_scan_slow_blocks(device, str(serial), threshold_ms)))
        if not lbas:
            return _emit({"ok": False, "error": "no_slow_blocks",
                          "device": device, "threshold_ms": threshold_ms}, 2)
        truncated = len(lbas) > max_blocks
        lbas = lbas[:max_blocks]
        logical = _sysfs_int(device, "queue/logical_block_size", 512)
        total = _sysfs_int(device, "size", 0)
        block_sectors = _SURFACE_BLOCK_SECTORS * (logical // 512)
        logger.warning(
            "refresh-run device=%s serial=%s blocks=%s threshold_ms=%s "
            "no_backup_ack=%s uid=%s",
            device, serial, len(lbas), threshold_ms,
            bool(no_backup_ack), os.getuid())
        out_path = _refresh_result_path(device, serial)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        done_ok = 0
        failed = 0
        aborted = False
        rewritten: list[int] = []
        still_slow: list[int] | None = None
        with out_path.open("w") as out:
            out.write(json.dumps({
                "kind": "meta", "device": device, "serial": serial,
                "threshold_ms": threshold_ms, "total_blocks": len(lbas),
            }) + "\n")
            try:
                # O_EXCL — kernel-гарда гонки: mount устройства, открытого
                # эксклюзивно, отклоняется с EBUSY, пока мы держим fd
                # (включая период до fsync).
                fd = os.open(device, os.O_RDWR | os.O_DIRECT | os.O_EXCL)
            except OSError as exc:
                err = "device_busy" if exc.errno == errno.EBUSY else "open_failed"
                return _emit({"ok": False, "error": err,
                              "details": str(exc)}, 3)
            # Подмена между S/N-проверкой и open: fd и путь могли указывать
            # на замену вместе — серийник перепроверяем ПОСЛЕ захвата, до
            # первой записи.
            actual_now = _device_serial_smartctl(device)
            if actual_now is None or actual_now.strip() != str(serial).strip():
                os.close(fd)
                return _emit({"ok": False, "error": "serial_mismatch",
                              "device": device, "details": actual_now}, 2)
            buf = mmap.mmap(-1, block_sectors * 512)
            flush_error = None
            try:
                for lba in lbas:
                    if stop_flag["stop"]:
                        aborted = True
                        break
                    if _get_mounts_for_device(device):
                        out.write(json.dumps({
                            "kind": "fatal",
                            "error": "mount_appeared",
                            "lba": lba}) + "\n")
                        out.flush()
                        aborted = True
                        break
                    size = min(block_sectors * 512,
                               max(logical, (total - lba) * 512))
                    if size <= 0:
                        continue
                    rec = {"kind": "refresh", "lba": lba}
                    try:
                        t0 = time.monotonic()
                        n = os.preadv(fd, [memoryview(buf)[:size]], lba * 512)
                        if n < size:
                            rec.update({"ok": False, "error": "SHORT_READ"})
                        elif _get_mounts_for_device(device):
                            # Монтирование появилось между проверкой и
                            # записью — не пишем устаревшую копию поверх
                            # возможных изменений ФС.
                            rec.update({"ok": False, "error": "mount_appeared"})
                            aborted = True
                        else:
                            n = os.pwritev(fd, [memoryview(buf)[:size]], lba * 512)
                            if n < size:
                                rec.update({"ok": False, "error": "SHORT_WRITE"})
                            else:
                                rec.update({
                                    "ok": True,
                                    "ms": round((time.monotonic() - t0) * 1000, 2)})
                    except OSError as exc:
                        rec.update({"ok": False,
                                    "error": errno.errorcode.get(
                                        exc.errno, str(exc.errno))})
                    if rec.get("ok"):
                        done_ok += 1
                        rewritten.append(lba)
                    else:
                        failed += 1
                    rec["done"] = done_ok + failed
                    rec["total"] = len(lbas)
                    out.write(json.dumps(rec) + "\n")
                    out.flush()
                    if aborted:
                        break
            finally:
                try:
                    # O_DIRECT не гарантирует сброс кэша записи диска —
                    # сбрасываем под локом до отчёта об успехе.
                    os.fsync(fd)
                except OSError as exc:
                    flush_error = errno.errorcode.get(
                        exc.errno, str(exc.errno))
                else:
                    if rewritten and not aborted:
                        times = _refresh_reread(
                            fd, buf, rewritten, total, block_sectors,
                            logical, stop_flag)
                        if times is not None:
                            still_slow = [
                                lba for lba, ms in times.items()
                                if ms is None or ms >= threshold_ms]
                            _append_recheck(device, serial, times, logger)
                finally:
                    os.close(fd)
            out.write(json.dumps({
                "kind": "done", "refreshed": done_ok, "failed": failed,
                "still_slow": still_slow,
                "aborted": aborted, "truncated": truncated,
                "flush_error": flush_error,
            }) + "\n")
        if flush_error:
            return _emit({"ok": False, "error": "flush_failed",
                          "details": flush_error, "device": device,
                          "refreshed": done_ok, "failed": failed,
                          "aborted": aborted,
                          "stop_requested": stop_flag["stop"],
                          "truncated": truncated,
                          "blocks": len(lbas)}, 3)
        return _emit({"ok": True, "device": device, "refreshed": done_ok,
                      "failed": failed, "aborted": aborted,
                      "still_slow": (None if still_slow is None
                                     else len(still_slow)),
                      "stop_requested": stop_flag["stop"],
                      "truncated": truncated, "blocks": len(lbas)}, 0)
    finally:
        # Чистим только СВОЮ сессию: отказанный прогон (device_busy /
        # refresh_busy / ранний return) не должен стирать дескриптор
        # работающей сессии — иначе refresh-stop скажет no_running_refresh
        # при живой записи.
        if session_owned:
            _clear_refresh_session()
        if run_lock_fd is not None:
            os.close(run_lock_fd)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(lock_fd)


def _validate_mountpoint(target: str) -> bool:
    """Validate that target is an absolute path to an existing directory (no traversal)."""
    try:
        p = Path(target).resolve(strict=True)
    except (OSError, ValueError):
        return False
    if not p.is_dir():
        return False
    # Block obviously dangerous paths
    forbidden = ("/proc", "/sys", "/dev", "/run/lock")
    for fp in forbidden:
        if str(p) == fp or str(p).startswith(fp + "/"):
            return False
    return True


def _cmd_fstrim(target: str, logger: logging.Logger) -> int:
    """Run fstrim -v on a validated mount point."""
    if not _validate_mountpoint(target):
        return _emit({"ok": False, "error": "invalid_mountpoint", "details": target}, 2)
    logger.info("fstrim target=%s uid=%s", target, os.getuid())
    try:
        proc = subprocess.run(
            ["fstrim", "-v", target],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        ok = proc.returncode == 0
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()
        trimmed_bytes = 0
        # Parse "X bytes were trimmed" or "X (Y) trimmed" from fstrim output
        if stdout:
            m = re.search(r"(\d+)\s+bytes?\b", stdout)
            if m:
                trimmed_bytes = int(m.group(1))
        result = {
            "ok": ok,
            "returncode": proc.returncode,
            "stdout": stdout[:4096],
            "stderr": stderr[:1024],
            "trimmed_bytes": trimmed_bytes,
            "target": target,
        }
        logger.info("fstrim result target=%s ok=%s trimmed=%d", target, ok, trimmed_bytes)
        return _emit(result, 0 if ok else 1)
    except FileNotFoundError:
        return _emit({"ok": False, "error": "fstrim_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout", "details": "fstrim exceeded 120s"}, 3)
    except Exception as exc:
        logger.exception("fstrim execution failed")
        return _emit({"ok": False, "error": "exec_failed", "details": str(exc)}, 3)


def _cmd_fstrim_timer_enable(logger: logging.Logger) -> int:
    """Включить еженедельный TRIM: systemctl enable --now fstrim.timer (фиксированная команда)."""
    logger.info("fstrim.timer enable uid=%s", os.getuid())
    try:
        proc = subprocess.run(
            ["systemctl", "enable", "--now", "fstrim.timer"],
            capture_output=True, text=True, timeout=30, check=False,
        )
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    ok = proc.returncode == 0
    return _emit({"ok": ok, "returncode": proc.returncode,
                  "stderr": (proc.stderr or "").strip()[:1024]}, 0 if ok else 1)


FSTRIM_DROPIN = Path("/etc/systemd/system/fstrim.timer.d/diskmanager.conf")
_FSTRIM_PERIODS = ("daily", "weekly", "monthly")


def _systemctl(args: list, timeout: int = 30) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["systemctl", *args], capture_output=True, text=True,
                          timeout=timeout, check=False)


def _cmd_fstrim_timer_disable(logger: logging.Logger) -> int:
    """Выключить автоматический TRIM: systemctl disable --now fstrim.timer."""
    logger.info("fstrim.timer disable uid=%s", os.getuid())
    try:
        proc = _systemctl(["disable", "--now", "fstrim.timer"])
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    ok = proc.returncode == 0
    return _emit({"ok": ok, "returncode": proc.returncode,
                  "stderr": (proc.stderr or "").strip()[:1024]}, 0 if ok else 1)


def _cmd_fstrim_timer_schedule(period: str, logger: logging.Logger) -> int:
    """Задать частоту fstrim.timer через drop-in (файлы дистрибутива не трогаем).

    period: daily|weekly|monthly — записать override; default — удалить override.
    """
    if period != "default" and period not in _FSTRIM_PERIODS:
        return _emit({"ok": False, "error": "invalid_period"}, 2)
    logger.info("fstrim.timer schedule=%s uid=%s", period, os.getuid())
    try:
        if period == "default":
            FSTRIM_DROPIN.unlink(missing_ok=True)
        else:
            FSTRIM_DROPIN.parent.mkdir(parents=True, exist_ok=True)
            tmp = FSTRIM_DROPIN.with_suffix(".tmp")
            # пустой OnCalendar= сбрасывает расписание из основного юнита
            tmp.write_text(f"[Timer]\nOnCalendar=\nOnCalendar={period}\n", encoding="utf-8")
            tmp.replace(FSTRIM_DROPIN)
        reload_ = _systemctl(["daemon-reload"])
        restart = _systemctl(["try-restart", "fstrim.timer"])
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found"}, 2)
    except OSError as exc:
        return _emit({"ok": False, "error": "write_failed", "details": str(exc)}, 3)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    ok = reload_.returncode == 0 and restart.returncode == 0
    return _emit({"ok": ok, "period": period,
                  "stderr": ((reload_.stderr or "") + (restart.stderr or "")).strip()[:1024]}, 0 if ok else 1)


DRIVEDB_TIMER = "diskmanager-drivedb-update.timer"
# Выбор админа «таймер выключен» живёт вне dpkg: postinst читает этот
# маркер и не включает таймер обратно при upgrade/reinstall (и наоборот:
# без маркера remove->reinstall или апгрейд с версии без таймера включает).
DRIVEDB_DISABLED_MARKER = Path("/var/lib/diskmanager/timer-disabled-by-user")
# «Пакет включал таймер»: ставится postinst и здесь при enable. Отличает
# «юнит никогда не включался» (апгрейд со старого релиза -> включать) от
# «админ выключил вручную через systemctl disable» (не включать).
DRIVEDB_ENABLED_MARKER = Path("/var/lib/diskmanager/timer-was-enabled")
# Общий flock enable+disable: два параллельных toggle могли бы чередовать
# systemctl и записи маркеров и оставить «таймер выключен, оба маркера
# отсутствуют» — postinst читает это как «юнит никогда не включался» и
# включит таймер на апгрейде вопреки выбору админа.
# Путь — /run, а НЕ state-каталог: postrm purge удаляет файлы из
# /var/lib/diskmanager, и если бы helper держал lock в момент purge,
# удалённый путь оставил бы его со старым inode — после reinstall новый
# helper открыл бы НОВЫЙ inode, и два процесса лочили бы разные файлы
# (сериализация сломана, маркеры разошлись бы с состоянием таймера).
# /run пересоздаётся на каждом boot, а flock на tmpfs живёт, пока жива
# система — ровно столько, сколько нужно.
# Свой каталог, НЕ /run/diskmanager: тот принадлежит recovery-коду и
# держится 0700 — наш mkdir+chmod 0755 ослабил бы его и выставил бы
# session-файлы с метаданными устройств другим юзерам.
DRIVEDB_TIMER_LOCK = Path("/run/diskmanager-timer/drivedb-timer.lock")
# Переходный второй лок: helpers старых сборок держат lock в state-
# каталоге — пока такой процесс жив (апгрейд до его завершения), новый
# helper обязан сериализоваться и по старому пути, иначе enable/disable
# старого и нового снова переплетут записи маркеров.
DRIVEDB_TIMER_LOCK_LEGACY = Path("/var/lib/diskmanager/drivedb-timer.lock")


def _ensure_drivedb_state_dir(marker: Path) -> None:
    """Create the marker's parent dir with 0755 if absent (umask-safe).

    Existing dirs are left untouched — no mode reset like `install -d`
    would do on an existing path.
    """
    parent = marker.parent
    try:
        parent.mkdir(mode=0o755, parents=True)
    except FileExistsError:
        # Existed already or a racing mkdir won — don't touch its mode.
        return
    os.chmod(parent, 0o755)  # mkdir's mode is filtered by umask


def _release_drivedb_timer_locks(fds: list) -> None:
    """Снять flock и закрыть все fd, взятые _acquire_drivedb_timer_lock."""
    for fd in fds:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def _acquire_drivedb_timer_lock(logger: logging.Logger) -> Union[list, str]:
    """Открыть и эксклюзивно залочить общие lock'и тумблера drivedb-таймера.

    enable и disable сериализуются — иначе два параллельных toggle могут
    переплести порядок записи маркеров до «оба маркера отсутствуют»
    (= postinst при апгрейде включит таймер).  Локи берутся НЕблокирующе
    (LOCK_NB): клиент убивает helper по ~120-секундному дедлайну, и
    ожидающий лока helper мог бы быть убит аккурат между systemctl и
    записью маркеров.

    Порядок фиксирован — сначала legacy-путь, затем актуальный: helpers
    старых сборок лочат только /var/lib-путь, и пока такой процесс жив
    (апгрейд до его завершения), сериализация должна его видеть.
    Legacy-лок — best-effort: файла может не быть (пакет не был
    установлен) — тогда просто пропускаем; существующий файл лочим NB,
    и занятость означает «старый helper в работе» -> busy.

    Возвращает список fd с взятыми LOCK_EX|LOCK_NB либо строку-ошибку:
    "busy" (другой toggle держит лок — клиент покажет «занято»)
    или "lock_failed" (актуальный лок даже не открыть).
    """
    fds: list = []
    legacy = DRIVEDB_TIMER_LOCK_LEGACY
    if legacy.is_file():
        try:
            fd = os.open(legacy, os.O_RDWR)  # без O_CREAT — не воскрешать
        except OSError as exc:
            # Удалён между is_file() и open() или нечитаем — сериализоваться
            # не с кем, идём дальше по актуальному локу.
            logger.info("cannot open legacy lock %s: %s — skipping",
                        legacy, exc)
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                os.close(fd)
                if exc.errno in (errno.EACCES, errno.EAGAIN,
                                 errno.EWOULDBLOCK):
                    logger.info("legacy lock %s held — an old-package "
                                "helper is toggling", legacy)
                    return "busy"
                logger.warning("cannot lock legacy %s: %s — skipping",
                               legacy, exc)
            else:
                fds.append(fd)
    try:
        _ensure_drivedb_state_dir(DRIVEDB_TIMER_LOCK)
        lock_fd = os.open(DRIVEDB_TIMER_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        logger.warning("cannot open %s: %s",
                       exc.filename or DRIVEDB_TIMER_LOCK, exc)
        _release_drivedb_timer_locks(fds)
        return "lock_failed"
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(lock_fd)
        _release_drivedb_timer_locks(fds)
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            logger.info("%s is held by another toggle", DRIVEDB_TIMER_LOCK)
            return "busy"
        logger.warning("cannot lock %s: %s",
                       exc.filename or DRIVEDB_TIMER_LOCK, exc)
        return "lock_failed"
    fds.append(lock_fd)
    return fds


_DRIVEDB_STATUS_EMPTY: Dict[str, Any] = {
    "installed": None, "enabled": None,
    "load_state": "", "unit_file_state": "",
    "last_trigger": "", "next_elapse": "",
}


def _cmd_drivedb_timer_enable(logger: logging.Logger) -> int:
    """Включить еженедельное обновление drivedb: systemctl enable --now (фиксированная команда)."""
    logger.info("%s enable uid=%s", DRIVEDB_TIMER, os.getuid())
    locks = _acquire_drivedb_timer_lock(logger)
    if isinstance(locks, str):
        return _emit({"ok": False, "error": locks}, 1)
    try:
        return _drivedb_timer_enable_locked(logger)
    finally:
        _release_drivedb_timer_locks(locks)


def _drivedb_timer_enable_locked(logger: logging.Logger) -> int:
    """enable --now + обмен маркеров; вызывается под общим flock."""
    try:
        proc = _systemctl(["enable", "--now", DRIVEDB_TIMER])
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    ok = proc.returncode == 0
    # TODO(W4.1): marker_ok/marker_error are surfaced for the settings UI
    # to warn about — wire the warning once the panel consumes status.
    marker_ok: Optional[bool] = None
    marker_error = ""
    if ok:
        # Order matters: was-enabled is written BEFORE the disabled-marker
        # is removed.  A failure between the two leaves BOTH markers —
        # postinst then takes the disabled branch (safe error).  The reverse
        # order could leave NO markers = "unit never enabled" = re-enable,
        # which is exactly what the markers guard against.
        try:
            _ensure_drivedb_state_dir(DRIVEDB_ENABLED_MARKER)
            DRIVEDB_ENABLED_MARKER.write_text(
                "enabled via diskmanager settings toggle\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("cannot write %s: %s",
                           exc.filename or DRIVEDB_ENABLED_MARKER, exc)
            marker_ok, marker_error = False, str(exc)
        else:
            try:
                DRIVEDB_DISABLED_MARKER.unlink(missing_ok=True)
                marker_ok = True
            except OSError as exc:
                logger.warning("cannot remove %s: %s",
                               exc.filename or DRIVEDB_DISABLED_MARKER, exc)
                marker_ok, marker_error = False, str(exc)
    return _emit({"ok": ok, "marker_ok": marker_ok, "marker_error": marker_error,
                  "returncode": proc.returncode,
                  "stderr": (proc.stderr or "").strip()[:1024]}, 0 if ok else 1)


def _cmd_drivedb_timer_disable(logger: logging.Logger) -> int:
    """Выключить автообновление drivedb: systemctl disable --now (фиксированная команда).

    При успехе ставит маркер выбора админа — postinst смотрит на него,
    чтобы не включать таймер обратно при upgrade/reinstall пакета.
    """
    logger.info("%s disable uid=%s", DRIVEDB_TIMER, os.getuid())
    locks = _acquire_drivedb_timer_lock(logger)
    if isinstance(locks, str):
        return _emit({"ok": False, "error": locks}, 1)
    try:
        return _drivedb_timer_disable_locked(logger)
    finally:
        _release_drivedb_timer_locks(locks)


def _drivedb_timer_disable_locked(logger: logging.Logger) -> int:
    """disable --now + обмен маркеров; вызывается под общим flock."""
    try:
        proc = _systemctl(["disable", "--now", DRIVEDB_TIMER])
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found"}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout"}, 3)
    ok = proc.returncode == 0
    # TODO(W4.1): marker_ok/marker_error are surfaced for the settings UI
    # to warn about — wire the warning once the panel consumes status.
    marker_ok: Optional[bool] = None
    marker_error = ""
    if ok:
        # Order mirrors enable: the disabled-marker is written BEFORE the
        # was-enabled marker is removed.  A failure between the two leaves
        # BOTH markers — postinst takes the disabled branch (safe error);
        # the reverse order could leave NONE = "unit never enabled" =
        # postinst re-enables, which the markers exist to prevent.
        try:
            _ensure_drivedb_state_dir(DRIVEDB_DISABLED_MARKER)
            DRIVEDB_DISABLED_MARKER.write_text(
                "disabled via diskmanager settings toggle\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("cannot write %s: %s",
                           exc.filename or DRIVEDB_DISABLED_MARKER, exc)
            marker_ok, marker_error = False, str(exc)
        else:
            try:
                DRIVEDB_ENABLED_MARKER.unlink(missing_ok=True)
                marker_ok = True
            except OSError as exc:
                logger.warning("cannot remove %s: %s",
                               exc.filename or DRIVEDB_ENABLED_MARKER, exc)
                marker_ok, marker_error = False, str(exc)
    return _emit({"ok": ok, "marker_ok": marker_ok, "marker_error": marker_error,
                  "returncode": proc.returncode,
                  "stderr": (proc.stderr or "").strip()[:1024]}, 0 if ok else 1)


DRIVEDB_TIMER_PROPS = "LoadState,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime"


def _drivedb_timer_props(stdout: str, ok: bool) -> Dict[str, Any]:
    """Разбор key=value вывода `systemctl show -p` для DRIVEDB_TIMER.

    У таймеров момента следующего срабатывания в стенных часах —
    NextElapseUSecRealtime (NextElapseUSec у таймеров отсутствует).
    Значения "n/a"/"" нормализуются в "" — это «ещё не срабатывал»,
    а не ошибка. installed/enabled читаются из LoadState/UnitFileState,
    потому что `systemctl show` для отсутствующего юнита отвечает rc=0.
    Состояние «неизвестно» (installed/enabled = None, не уверенное False):
    rc!=0 без осмысленного LoadState, либо пустой LoadState. Исключение:
    LoadState=not-found — достоверное «юнита нет» даже при rc!=0.
    """
    props: Dict[str, str] = {}
    for line in (stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key.strip()] = value.strip()

    def _prop(name: str) -> str:
        value = props.get(name, "")
        return "" if value == "n/a" else value

    load_state = props.get("LoadState", "")
    if load_state == "not-found":
        installed, enabled = False, False
    elif not ok or load_state == "":
        installed, enabled = None, None
    else:
        installed = True
        enabled = props.get("UnitFileState", "") == "enabled"
    return {
        "last_trigger": _prop("LastTriggerUSec"),
        "next_elapse": _prop("NextElapseUSecRealtime"),
        "load_state": load_state,
        "unit_file_state": props.get("UnitFileState", ""),
        "installed": installed,
        "enabled": enabled,
    }


def _cmd_drivedb_timer_status(logger: logging.Logger) -> int:
    """Статус таймера drivedb: systemctl show -p <DRIVEDB_TIMER_PROPS>.

    Фиксированная команда без аргументов; last_trigger — это время последнего
    автообновления базы, которое показывает панель настроек (W4.1).
    """
    logger.info("%s status uid=%s", DRIVEDB_TIMER, os.getuid())
    try:
        proc = _systemctl(["show", "-p", DRIVEDB_TIMER_PROPS, DRIVEDB_TIMER])
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found",
                      **_DRIVEDB_STATUS_EMPTY}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout", **_DRIVEDB_STATUS_EMPTY}, 3)
    ok = proc.returncode == 0
    # stdout разбирается и при rc!=0: systemd может выдать
    # LoadState=not-found — достоверное «юнита нет» (installed=False);
    # без LoadState состояние считаем неизвестным (installed=None).
    payload = {"returncode": proc.returncode,
               "stderr": (proc.stderr or "").strip()[:1024]}
    payload.update(_drivedb_timer_props(proc.stdout or "", ok))
    # ok = запрос удался И ответ осмысленный (rc=0 + непустой LoadState).
    # rc=0 с пустым LoadState — systemd не ответил ничего: сбой, а не
    # уверенное «таймера нет».
    payload["ok"] = ok and payload["installed"] is not None
    return _emit(payload, 0 if payload["ok"] else 1)


# ------------------------------------------------- smartd self-tests (W5.4)
#
# Scheduled SMART self-tests via smartd: short weekly (Sunday 02:00) and
# long monthly (1st of month, 03:00).  The helper owns a marked block in
# /etc/smartd.conf; everything outside the markers belongs to the user.
#
# -s REGEXP syntax (smartd.conf(5)): the pattern must match all 12 chars
# of "T/MM/DD/d/HH" — T='S' short / 'L' long self-test, MM month 01-12,
# DD day-of-month 01-31, d weekday 1=Mon..7=Sun, HH hour 00-23.
# S/../../7/02 -> short test every Sunday at 02:00;
# L/../01/./03 -> long test on the 1st of every month at 03:00.
# Source: https://manpages.debian.org/trixie/smartmontools/smartd.conf.5.en.html
SMARTD_CONF = Path("/etc/smartd.conf")
# Debian/Ubuntu ship smartmontools.service with `Alias=smartd.service`;
# Fedora/Arch name the real unit smartd.service — "smartd" resolves on both
# (aliases are fine for reload; only `enable` refuses them).
SMARTD_UNIT = "smartd"
SMARTD_BLOCK_BEGIN = "# BEGIN diskmanager"
SMARTD_BLOCK_END = "# END diskmanager"
# Inside the block: present only when the helper CREATED smartd.conf — then
# disable removes the file entirely (an existing empty file and an absent
# one are NOT the same: smartd.conf(5) — no config file = scan all devices,
# an empty file = monitor nothing).
SMARTD_CREATED_MARK = "# file created by diskmanager"
SMARTD_SCHEDULE = "(S/../../7/02|L/../01/./03)"
# Same /run/diskmanager-timer dir as the drivedb toggle: /run survives
# package purge (postrm deletes /var/lib/diskmanager — a lock path unlinked
# while held would break serialization after reinstall).
SMARTD_SCHEDULE_LOCK = Path("/run/diskmanager-timer/smartd-schedule.lock")

_SMARTD_UNIT_PROPS = "LoadState,ActiveState,UnitFileState"

_SMARTD_STATUS_EMPTY: Dict[str, Any] = {
    "configured": None, "schedule": "",
    "load_state": "", "active_state": "", "unit_file_state": "",
    "unit_installed": None, "active": None,
}


def _smartd_remove_block(text: str) -> tuple:
    """Strip the diskmanager marker block; returns (rest_text, block_lines).

    Raises ValueError on a corrupt block (END without BEGIN, nested BEGIN,
    unterminated BEGIN) — the caller must fail rather than risk eating
    user lines below a BEGIN whose END the admin deleted.
    """
    out: list = []
    removed: list = []
    in_block = False
    for line in text.splitlines(keepends=True):
        s = line.strip()
        if s == SMARTD_BLOCK_BEGIN:
            if in_block:
                raise ValueError("nested diskmanager block")
            in_block = True
            removed.append(line)
            continue
        if s == SMARTD_BLOCK_END:
            if not in_block:
                raise ValueError("END marker without BEGIN")
            in_block = False
            removed.append(line)
            continue
        (removed if in_block else out).append(line)
    if in_block:
        raise ValueError("unterminated diskmanager block")
    return "".join(out), removed


class _SmartdUnsupportedConfig(Exception):
    """Existing smartd.conf cannot be extended without touching user lines."""


# smartd.conf(5) directives that consume the NEXT token as their argument
# when the argument is not attached to the option letter (verified against
# the man page of smartmontools 7.4: -d -n -T -o -S -l -e -m -M -i -I -r
# -R -C -U -W -F -v -P -c take args; -H -f -p -u -t -a are flag-only; -s
# is handled specially below).  A missing entry degrades to "keep" — it
# can only leave a stale -s in place, never damage the user's options.
_SMARTD_ARG1_OPTIONS = frozenset("cdDeFiIlmnNoPrRTUvW")

# What a -s REGEXP argument looks like: "(S/../.././02|L/../6/03)",
# "S/../.././02", "L/../(01|15)/./22", "n/../../[1-5]/12", "[SL]/..." —
# a test-type letter (L,S,C,O + selective n,r,c) followed by '/', or a
# parenthesised/bracketed alternation.  Anything else in -s position is
# kept verbatim: a kept stale -s is harmless (the appended -s is last and
# wins, and status reports the last too), an eaten argument is a bug.
_SMARTD_SCHEDULE_ARG = re.compile(r"^(\(|\[|[LSOCnrc]/)")


def _smartd_strip_s_option(tail: str) -> str:
    """Drop `-s <regexp>` directives from a DEFAULT tail, arity-aware.

    Tokens are parsed as `-X` + optional argument like smartd does: an
    arity-1 directive owns the next token even when it merely LOOKS like
    another directive — `-m -storage@example.com` keeps its recipient
    instead of losing it to a false `-s` match.  An -s is stripped only
    when its argument is recognisably a schedule regexp (both the
    `-s REGEXP` and `-sREGEXP` forms); anything unrecognised is kept —
    smartd applies the LAST -s anyway, so ours always wins at runtime and
    is what status reports.
    """
    out: list = []
    tokens = tail.split()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "-s":
            if (i + 1 < len(tokens)
                    and _SMARTD_SCHEDULE_ARG.match(tokens[i + 1])):
                i += 2  # -s + its REGEXP argument
                continue
            out.append(tok)
            i += 1
            continue
        if tok.startswith("-s") and len(tok) > 2:
            if _SMARTD_SCHEDULE_ARG.match(tok[2:]):
                i += 1  # attached -sREGEXP
                continue
            out.append(tok)
            i += 1
            continue
        if (tok.startswith("-") and len(tok) >= 2
                and tok[1] in _SMARTD_ARG1_OPTIONS):
            out.append(tok)
            if len(tok) == 2 and i + 1 < len(tokens):
                out.append(tokens[i + 1])  # separate-argument form
                i += 2
                continue
            i += 1  # attached-argument form (-mroot@x) — self-contained
            continue
        out.append(tok)
        i += 1
    return " ".join(out)


def _smartd_device_pos(text: str) -> tuple:
    """Locate where the managed block goes and which DEFAULT tail to keep.

    Returns (insert_at, default_tail):
      insert_at — index into text.splitlines() BEFORE which the block is
        inserted, or None when the file has no device entries at all (the
        DEVICESCAN block is then appended at the end).
      default_tail — options of the user's last leading DEFAULT entry, to
        re-state inside our merged `DEFAULT <tail> -s ...` line ("" when
        there are no leading DEFAULTs).

    Raises _SmartdUnsupportedConfig when the file cannot be scheduled
    without editing user lines:
      - a DEFAULT entry appears AFTER a device entry.  Per smartd.conf(5)
        a DEFAULT REPLACES the whole default set, so interleaved DEFAULT
        contexts need per-position merges — impossible inside one
        contiguous marker block;
      - a leading DEFAULT tail carries a '\\' continuation or inline '#'
        comment that cannot be merged safely.
    Lines below a DEVICESCAN entry are dead to smartd (it ignores all
    remaining lines) — a trailing DEFAULT there is no conflict.
    """
    insert_at: Optional[int] = None
    default_tail = ""
    saw_entry = False
    for i, line in enumerate(text.splitlines()):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if re.match(r"^DEVICESCAN\b", s):
            if insert_at is None:
                insert_at = i
            break
        if re.match(r"^DEFAULT\b", s):
            if saw_entry:
                raise _SmartdUnsupportedConfig(
                    "DEFAULT directive after device entries")
            tail = s[len("DEFAULT"):].split("#", 1)[0].strip()
            if "\\" in tail:
                raise _SmartdUnsupportedConfig(
                    "DEFAULT directive uses line continuation")
            default_tail = _smartd_strip_s_option(tail)
            continue
        saw_entry = True
        if insert_at is None:
            insert_at = i
    return insert_at, default_tail


def _smartd_install_block(text: str, created: bool) -> str:
    """Full new file content with the managed block installed.

    smartd.conf(5): a DEVICESCAN entry makes smartd IGNORE every remaining
    line, so our own DEVICESCAN is only safe when the file carries no
    device entries at all (missing/empty/comments-only — comments are
    fine; DEFAULT-only files also take this path — their defaults even
    carry over to our DEVICESCAN).

    With device entries present the block goes immediately BEFORE the
    first one as `DEFAULT [<user tail>] -s ...`: DEFAULT sets the defaults
    for all subsequent entries — device lines AND a later DEVICESCAN alike
    (the man page's `DEFAULT -m root@example.com` + DEVICESCAN example
    relies on this).  Because a DEFAULT REPLACES the whole default set,
    user options from a leading DEFAULT are merged into our line rather
    than overridden — and a DEFAULT interleaved with device entries makes
    the config unschedulable for us (raises _SmartdUnsupportedConfig,
    surfaced as error "unsupported_config" instead of a silent no-op).
    """
    mark = f"{SMARTD_CREATED_MARK}\n" if created else ""
    insert_at, default_tail = _smartd_device_pos(text)
    if insert_at is None:
        block = (f"{SMARTD_BLOCK_BEGIN}\n{mark}"
                 f"DEVICESCAN -a -s {SMARTD_SCHEDULE}\n"
                 f"{SMARTD_BLOCK_END}\n")
        if text and not text.endswith("\n"):
            text += "\n"
        return text + block
    tail = f"{default_tail} " if default_tail else ""
    block = (f"{SMARTD_BLOCK_BEGIN}\n{mark}"
             f"DEFAULT {tail}-s {SMARTD_SCHEDULE}\n"
             f"{SMARTD_BLOCK_END}\n")
    lines = text.splitlines(keepends=True)
    return "".join(lines[:insert_at]) + block + "".join(lines[insert_at:])


def _smartd_write_conf(text: str, existed: bool) -> Optional[str]:
    """Atomically replace SMARTD_CONF via tmp+rename; keep mode/owner.

    Returns an error string or None.
    """
    try:
        mode, uid, gid = 0o644, 0, 0
        if existed:
            st = SMARTD_CONF.stat()
            mode, uid, gid = stat.S_IMODE(st.st_mode), st.st_uid, st.st_gid
        tmp = SMARTD_CONF.with_name(SMARTD_CONF.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, mode)  # write_text's mode is umask-filtered
        if uid or gid:
            os.chown(tmp, uid, gid)
        os.replace(tmp, SMARTD_CONF)
    except OSError as exc:
        return str(exc)
    return None


def _smartd_reload(logger: logging.Logger, *, installed: bool) -> int:
    """systemctl reload smartd after a config change; failure is an error.

    On a successful reload smartd re-reads smartd.conf (SIGHUP handler per
    smartd(8)); a failed reload must surface — the on-disk state is still
    reported via `installed` so the UI is not left guessing.
    """
    try:
        proc = _systemctl(["reload", SMARTD_UNIT])
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found",
                      "installed": installed}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout",
                      "installed": installed}, 3)
    if proc.returncode != 0:
        logger.warning("systemctl reload %s rc=%d stderr=%s",
                       SMARTD_UNIT, proc.returncode,
                       (proc.stderr or "").strip()[:200])
        return _emit({"ok": False, "error": "reload_failed",
                      "installed": installed,
                      "returncode": proc.returncode,
                      "stderr": (proc.stderr or "").strip()[:1024]}, 1)
    return _emit({"ok": True, "installed": installed}, 0)


def _acquire_smartd_schedule_lock(logger: logging.Logger) -> Union[int, str]:
    """Exclusive non-blocking flock for set/disable — returns fd or error.

    Non-blocking like the drivedb toggle: the client kills the helper on a
    ~120s deadline and a helper blocked on the lock could die between the
    file write and systemctl reload.
    """
    try:
        _ensure_drivedb_state_dir(SMARTD_SCHEDULE_LOCK)
        lock_fd = os.open(SMARTD_SCHEDULE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        logger.warning("cannot open %s: %s",
                       exc.filename or SMARTD_SCHEDULE_LOCK, exc)
        return "lock_failed"
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        os.close(lock_fd)
        if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK):
            logger.info("%s held by another toggle", SMARTD_SCHEDULE_LOCK)
            return "busy"
        logger.warning("cannot lock %s: %s",
                       exc.filename or SMARTD_SCHEDULE_LOCK, exc)
        return "lock_failed"
    return lock_fd


def _release_smartd_schedule_lock(fd: int) -> None:
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    os.close(fd)


def _smartd_read_conf() -> tuple:
    """Read SMARTD_CONF; returns (text_or_None, existed, error_or_None)."""
    try:
        return SMARTD_CONF.read_text(encoding="utf-8"), True, None
    except FileNotFoundError:
        return "", False, None
    except OSError as exc:
        return None, True, str(exc)


def _cmd_smartd_schedule_set(logger: logging.Logger) -> int:
    """Включить самопроверки по расписанию: блок в smartd.conf + reload smartd."""
    logger.info("smartd-schedule-set uid=%s", os.getuid())
    lock = _acquire_smartd_schedule_lock(logger)
    if isinstance(lock, str):
        return _emit({"ok": False, "error": lock}, 1)
    try:
        text, existed, err = _smartd_read_conf()
        if err is not None:
            return _emit({"ok": False, "error": "read_failed",
                          "details": err}, 3)
        try:
            base, removed = _smartd_remove_block(text)
        except ValueError as exc:
            return _emit({"ok": False, "error": "block_unterminated",
                          "details": str(exc)}, 3)
        # File provenance comes ONLY from the created-mark inside the
        # removed block — never inferred from an empty remainder: a file
        # the admin created empty stays "existed, not ours" forever, so
        # disable later restores an empty file instead of deleting it.
        re_created = any(SMARTD_CREATED_MARK in line for line in removed)
        created = (not existed) or re_created
        try:
            new_text = _smartd_install_block(base, created)
        except _SmartdUnsupportedConfig as exc:
            return _emit({"ok": False, "error": "unsupported_config",
                          "details": str(exc)}, 3)
        err = _smartd_write_conf(new_text, existed)
        if err is not None:
            return _emit({"ok": False, "error": "write_failed",
                          "details": err}, 3)
        return _smartd_reload(logger, installed=True)
    finally:
        _release_smartd_schedule_lock(lock)


def _cmd_smartd_schedule_disable(logger: logging.Logger) -> int:
    """Выключить самопроверки по расписанию: удалить блок, reload smartd."""
    logger.info("smartd-schedule-disable uid=%s", os.getuid())
    lock = _acquire_smartd_schedule_lock(logger)
    if isinstance(lock, str):
        return _emit({"ok": False, "error": lock}, 1)
    try:
        text, existed, err = _smartd_read_conf()
        if err is not None:
            return _emit({"ok": False, "error": "read_failed",
                          "details": err}, 3)
        try:
            base, removed = _smartd_remove_block(text)
        except ValueError as exc:
            return _emit({"ok": False, "error": "block_unterminated",
                          "details": str(exc)}, 3)
        if not removed:
            return _emit({"ok": True, "installed": False, "changed": False}, 0)
        created = any(SMARTD_CREATED_MARK in line for line in removed)
        if created and not base.strip():
            # We created this file — drop it entirely: an empty
            # smartd.conf would mean "monitor nothing" while an absent
            # one means "scan all devices".
            try:
                SMARTD_CONF.unlink(missing_ok=True)
            except OSError as exc:
                return _emit({"ok": False, "error": "write_failed",
                              "details": str(exc)}, 3)
        else:
            err = _smartd_write_conf(base, existed)
            if err is not None:
                return _emit({"ok": False, "error": "write_failed",
                              "details": err}, 3)
        return _smartd_reload(logger, installed=False)
    finally:
        _release_smartd_schedule_lock(lock)


def _smartd_unit_props(stdout: str, ok: bool) -> Dict[str, Any]:
    """Разбор `systemctl show -p` для smartd — та же логика, что у drivedb."""
    props: Dict[str, str] = {}
    for line in (stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key.strip()] = value.strip()
    load_state = props.get("LoadState", "")
    active_state = props.get("ActiveState", "")
    if load_state == "not-found":
        unit_installed, active = False, False
    elif not ok or load_state == "":
        unit_installed, active = None, None
    else:
        unit_installed = True
        active = active_state == "active"
    return {
        "load_state": load_state,
        "active_state": active_state,
        "unit_file_state": props.get("UnitFileState", ""),
        "unit_installed": unit_installed,
        "active": active,
    }


def _smartd_conf_schedule(text: str) -> tuple:
    """(configured, schedule) — есть ли наш блок и какой -s в нём записан.

    smartd applies the LAST -s on a line, so report the last match —
    the schedule smartd will actually run, not a stale earlier one.
    """
    try:
        _, removed = _smartd_remove_block(text or "")
    except ValueError:
        return None, ""
    if not removed:
        return False, ""
    matches = re.findall(r"(?:^|\s)-s\s+(\S+)", "".join(removed))
    return True, (matches[-1] if matches else "")


def _cmd_smartd_schedule_status(logger: logging.Logger) -> int:
    """Статус расписания: наш блок в smartd.conf + состояние юнита smartd."""
    logger.info("smartd-schedule-status uid=%s", os.getuid())
    text, _, err = _smartd_read_conf()
    if err is not None:
        return _emit({"ok": False, "error": "read_failed",
                      "details": err, **_SMARTD_STATUS_EMPTY}, 3)
    configured, schedule = _smartd_conf_schedule(text)
    if configured is None:
        return _emit({"ok": False, "error": "block_unterminated",
                      **_SMARTD_STATUS_EMPTY}, 3)
    try:
        proc = _systemctl(["show", "-p", _SMARTD_UNIT_PROPS, SMARTD_UNIT])
    except FileNotFoundError:
        return _emit({"ok": False, "error": "systemctl_not_found",
                      **_SMARTD_STATUS_EMPTY,
                      "configured": configured, "schedule": schedule}, 2)
    except subprocess.TimeoutExpired:
        return _emit({"ok": False, "error": "timeout",
                      **_SMARTD_STATUS_EMPTY,
                      "configured": configured, "schedule": schedule}, 3)
    ok = proc.returncode == 0
    payload = {"configured": configured, "schedule": schedule,
               "returncode": proc.returncode,
               "stderr": (proc.stderr or "").strip()[:1024]}
    payload.update(_smartd_unit_props(proc.stdout or "", ok))
    payload["ok"] = ok and payload["unit_installed"] is not None
    return _emit(payload, 0 if payload["ok"] else 1)


# ---------------------------------------------------------------------------
# Разрешение для ИИ (MCP): docs/MCP_AGENT_ACCESS_PLAN.md
#
# `mcp-grant` запускает только человек через pkexec. Разрешение — это сам
# root-процесс: рамки лежат в его памяти, поэтому подделать нечего. Он слушает
# сокет пользователя, выполняет команды ЭТОГО ЖЕ помощника (все их проверки
# остаются в силе) и завершается по сроку или отзыву.
# ---------------------------------------------------------------------------

_MCP_DIR = Path("/run/diskmanager-mcp")
_MCP_RISKS = ("R1", "R2", "R3")
_MCP_OPS = {
    "selftest": "R1",
    "surface-scan": "R1",
    # badblocks -n переписывает каждый сектор теми же данными — это запись
    "badblocks": "R2",
    "fsck-ext": "R2", "fsck-xfs": "R2", "fsck-btrfs": "R2", "fsck-ntfs": "R2",
    "sector-remap": "R3",
    "sg-reset": "R3", "nvme-reset": "R3", "ata-host-reset": "R3",
}
_MCP_RESETS = ("sg-reset", "nvme-reset", "ata-host-reset")
_MCP_MAX_MINUTES = 240
_MCP_MAX_REMAPS = 5
_MCP_MAX_RESETS = 3
_MCP_RESULT_TTL_S = 600     # сколько отдавать итог после срока
_MCP_OVERRUN_S = 48 * 3600  # начатая задача может пережить срок, но не дольше
_MCP_POLL_S = 10.0
_MCP_MAX_JOBS_KEPT = 50


def _mcp_now() -> float:
    """Часы, которые идут и во сне компьютера: срок не растягивается."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def _mcp_disk_serial(disk: str) -> str:
    """Серийный номер из lsblk — его же видят окно и MCP-сервер без root."""
    return _get_lsblk_meta(disk)["serial"]


def _mcp_is_system_disk(disk: str) -> bool:
    system = _SYSTEM_MOUNTPOINTS | _FS_REPAIR_SYSTEM_MOUNTPOINTS | {"[SWAP]"}
    return any(m.get("mountpoint") in system for m in _get_mounts_for_device(disk))


def _mcp_hold_device(device: str) -> int:
    """Пока дескриптор открыт, ядро не отдаст это имя /dev/sdX другому диску."""
    return os.open(device, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)


def _mcp_child_argv(args: list) -> list:
    return [sys.executable, str(Path(__file__).resolve()), *args]


def _mcp_parse_payload(stdout: str) -> dict:
    try:
        data = json.loads(stdout)
    except ValueError:
        data = None
    return data if isinstance(data, dict) else {"ok": False, "error": "helper_no_answer"}


def _mcp_call(args: list, timeout: float = 60.0) -> dict:
    """Короткая команда помощника (старт, опрос, остановка)."""
    try:
        proc = subprocess.run(_mcp_child_argv(args), capture_output=True,
                              text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "timeout"}
    except OSError as exc:
        return {"ok": False, "error": "exec_failed", "details": str(exc)}
    return _mcp_parse_payload(proc.stdout)


def _mcp_scsi_host(disk: str) -> str | None:
    m = re.search(r"/(host\d+)/", os.path.realpath(f"/sys/block/{Path(disk).name}/device") + "/")
    return m.group(1) if m else None


def _mcp_surface_percent(disk: str, serial: str) -> float | None:
    """Доля диска, пройденная сканом, по последней записи файла результата."""
    # size — всегда в секторах по 512 байт, LBA скана — в логических
    size = (_sysfs_int(disk, "size", 0) * 512
            // max(1, _sysfs_int(disk, "queue/logical_block_size", 512)))
    try:
        with open(_surface_result_path(disk, serial), "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            lines = fh.read().splitlines()
    except OSError:
        return None
    for line in reversed(lines):
        try:
            rec = json.loads(line)
            if rec.get("kind") == "recheck":
                continue  # освежение после скана, не его место
            lba = int(rec["lba"])
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
        return round(min(100.0, lba * 100.0 / size), 1) if size > 0 else None
    return None


class _McpBroker:
    """Рамки одного разрешения и задачи, запущенные по нему."""

    def __init__(self, permit: dict, logger: logging.Logger) -> None:
        self.permit = permit
        self.logger = logger
        self.lock = threading.Lock()
        self.revoked = threading.Event()
        self.deadline = _mcp_now() + permit["minutes"] * 60
        self.jobs: dict = {}
        self.active: dict | None = None
        self.last_end = 0.0
        self.remaps = 0
        self.resets = 0
        self.sg_reset_done = False

    # -- состояние --------------------------------------------------------
    def expired(self) -> bool:
        return _mcp_now() >= self.deadline

    def finished(self) -> bool:
        """Пора ли процессу завершиться."""
        if self.expired() and _mcp_now() > self.deadline + _MCP_OVERRUN_S:
            self.revoke("overrun")
        with self.lock:
            if self.active is not None:
                return False
            if self.revoked.is_set():
                return True
            return self.expired() and _mcp_now() > max(
                self.deadline, self.last_end) + _MCP_RESULT_TTL_S

    def describe(self) -> dict:
        p, active = self.permit, self.active
        state = ("revoked" if self.revoked.is_set()
                 else "expired" if self.expired() else "granted")
        return {
            "ok": True, "state": state, "permit_id": p["id"],
            "device": p["device"], "serial": p["serial"], "ops": p["ops"],
            "max_risk": p["max_risk"], "backup": p["backup"],
            "seconds_left": max(0, int(self.deadline - _mcp_now())),
            "limits": {"remaps_left": _MCP_MAX_REMAPS - self.remaps,
                       "resets_left": _MCP_MAX_RESETS - self.resets},
            "active_job": active["job_id"] if active else None,
            "active_op": active["op"] if active else None,
        }

    def audit(self, op: str, result: str, **extra) -> None:
        self.logger.warning(
            "origin=mcp permit=%s uid=%s op=%s result=%s %s",
            self.permit["id"], self.permit["uid"], op, result,
            json.dumps(extra, ensure_ascii=True, sort_keys=True))

    # -- запросы ----------------------------------------------------------
    def handle(self, req: dict) -> dict:
        action = req.get("action")
        if action == "status":
            return self.describe()
        if action == "revoke":
            self.revoke("requested")
            return {"ok": True, "state": "revoked"}
        if action == "job":
            job = self.jobs.get(str(req.get("job_id")))
            return self.job_view(job) if job else {"ok": False, "error": "unknown_job"}
        if action == "cancel":
            job = self.jobs.get(str(req.get("job_id")))
            if job is None:
                return {"ok": False, "error": "unknown_job"}
            self.cancel(job)
            return self.job_view(job)
        if action == "run":
            out = self.run(req)
            self.audit(str(req.get("op"))[:40],
                       "accepted" if out.get("ok") else str(out.get("error")),
                       job=out.get("job_id"), dry_run=req.get("dry_run") is not False)
            return out
        if action == "nvme-error-log":
            err = self.frame_error(req)
            return err or _mcp_call(["nvme-error-log", "--device", req["device"]])
        return {"ok": False, "error": "unknown_action"}

    def frame_error(self, req: dict) -> dict | None:
        """Проверка рамок, общая для всех команд: отзыв, срок, диск."""
        if self.revoked.is_set():
            return {"ok": False, "error": "permit_revoked"}
        if self.expired():
            return {"ok": False, "error": "permit_expired"}
        device = req.get("device")
        if not isinstance(device, str) or not _validate_device(device):
            return {"ok": False, "error": "invalid_device"}
        # Одного номера мало: его делят namespace NVMe и диски в USB-доках.
        if self.disk_of(device) != self.permit["device"]:
            return {"ok": False, "error": "device_mismatch"}
        if _mcp_disk_serial(self.disk_of(device)) != self.permit["serial"]:
            return {"ok": False, "error": "serial_mismatch"}
        return None

    def limit_error(self, op: str) -> dict | None:
        if op == "sector-remap" and self.remaps >= _MCP_MAX_REMAPS:
            return {"ok": False, "error": "remap_limit_reached"}
        if op in _MCP_RESETS and self.resets >= _MCP_MAX_RESETS:
            return {"ok": False, "error": "reset_limit_reached"}
        return None

    @staticmethod
    def disk_of(device: str) -> str:
        return f"/dev/{_op_lock_disk_name(device)}"

    def run(self, req: dict) -> dict:
        op = req.get("op")
        dry_run = req.get("dry_run") is not False  # всё, кроме явного false
        err = self.frame_error(req)
        if err:
            return err
        if op not in _MCP_OPS:
            return {"ok": False, "error": "unknown_op"}
        risk = _MCP_OPS[op]
        if _MCP_RISKS.index(risk) > _MCP_RISKS.index(self.permit["max_risk"]):
            return {"ok": False, "error": "risk_above_ceiling", "risk": risk}
        if op not in self.permit["ops"]:
            return {"ok": False, "error": "op_not_permitted"}
        device = req["device"]
        disk = self.disk_of(device)
        if op.startswith("fsck-") != _validate_partition(device):
            return {"ok": False, "error": "partition_required"
                    if op.startswith("fsck-") else "whole_disk_required"}
        if op != "selftest" and _mcp_is_system_disk(disk):
            return {"ok": False, "error": "system_disk"}

        plan = self.limit_error(op) or self.plan(op, req, device, dry_run)
        if not plan.get("ok"):
            return plan
        if dry_run and risk != "R1" and not op.startswith("fsck-"):
            return {"ok": True, "dry_run": True, "would_run": plan["what"]}
        return self.start(op, device, plan, dry_run and op.startswith("fsck-"))

    def plan(self, op: str, req: dict, device: str, dry_run: bool) -> dict:
        """Проверить аргументы и собрать команды помощника."""
        dev = ["--device", device]
        if op == "selftest":
            kind = req.get("test_type")
            if kind not in _SELFTEST_TYPE_ALLOWLIST:
                return {"ok": False, "error": "invalid_test_type"}
            return {"ok": True, "cmd": ["smartctl-selftest", *dev, "--type", kind],
                    "poll": ["smartctl-selftest-status", *dev]}
        if op.startswith("fsck-"):
            if op == "fsck-btrfs" and not dry_run:
                return {"ok": False, "error": "btrfs_repair_unsupported"}
            return {"ok": True, "cmd": [op, "--partition", device,
                                        *(["--readonly"] if dry_run else [])]}

        if op in _MCP_RESETS:
            return self.plan_reset(op, device)

        # Дальше команды, которым нужен номер носителя (_device_identity):
        # для съёмного это media-… — именно его ждут проверки серийника
        # в start/run и именем так назван файл результатов скана.
        media_serial = _device_identity(device)
        if not media_serial:
            return {"ok": False, "error": "serial_unknown"}
        full = [*dev, "--serial", media_serial]
        if op == "surface-scan":
            return {"ok": True, "cmd": ["surface-scan-start", *full],
                    "poll": ["surface-scan-status", *full],
                    "serial": media_serial, "device": device}
        mounts = _get_mounts_for_device(device)
        usb = _device_via_usb(device)
        if usb is None:
            return {"ok": False, "error": "transport_unknown"}
        if op == "badblocks":
            ok, why = _validate_badblocks(mounts=mounts, via_usb=usb)
            if not ok:
                return {"ok": False, "error": why}
            return {"ok": True, "cmd": ["badblocks-start", *full],
                    "poll": ["badblocks-status"],
                    "what": "badblocks -n: read every block, write test patterns, "
                            "restore the original data. Takes hours; a power loss "
                            "may corrupt the block being tested."}
        lba = req.get("lba")  # sector-remap
        if not isinstance(lba, int) or isinstance(lba, bool) or lba < 0:
            return {"ok": False, "error": "invalid_lba"}
        logical = _sysfs_int(device, "queue/logical_block_size", 512)
        ratio = max(1, _sysfs_int(device, "queue/physical_block_size", logical)
                    // max(1, logical))
        bad = _scan_bad_sectors(device, media_serial)
        ok, why = _validate_remap(lba=lba, allowed=bad, mounts=mounts,
                                  via_usb=usb, physical_ratio=ratio)
        if not ok:
            return {"ok": False, "error": why}
        lbas = [s for s in _remap_group(lba, ratio) if s in bad]
        ack = ["--no-backup-ack"] if self.permit["backup"] == "waived" else []
        return {"ok": True, "cmd": ["sector-remap", *full, "--lba", str(lba), *ack],
                "what": f"Overwrite unreadable sectors {lbas}. Their data is lost; "
                        "sectors that turn out readable are skipped."}

    def plan_reset(self, op: str, device: str) -> dict:
        if (op == "nvme-reset") != device.startswith("/dev/nvme"):
            return {"ok": False, "error": "wrong_reset_for_device"}
        mounts = _get_mounts_for_device(device)
        if mounts:
            return {"ok": False, "error": "device_mounted", "mount_points": mounts}
        # `nvme reset` сбрасывает весь контроллер, а разрешён один диск.
        # shortcut: соседей за NVMe multipath (nvme0c0n2) список не видит,
        # доработать _nvme_namespaces, если понадобятся двухпортовые диски.
        if op == "nvme-reset" and set(_nvme_namespaces(device)) - {device}:
            return {"ok": False, "error": "controller_shared_with_other_disks"}
        if op != "ata-host-reset":
            return {"ok": True, "cmd": [op, "--device", device],
                    "what": f"{op} {device}: the disk disappears for a few seconds."}
        # Сброс порта сильнее: сначала мягкий, и только если порт не общий.
        if not self.sg_reset_done:
            return {"ok": False, "error": "sg_reset_first"}
        host = _mcp_scsi_host(device)
        if host is None:
            return {"ok": False, "error": "host_not_found"}
        if set(_host_block_devices(host)) - {device, *self.partitions(device)}:
            return {"ok": False, "error": "host_shared_with_other_disks"}
        return {"ok": True, "cmd": [op, "--host", host],
                "what": f"Reset SATA port {host}: the disk disappears for a few seconds."}

    @staticmethod
    def partitions(device: str) -> list:
        name = Path(device).name
        return [f"/dev/{p.name}" for p in Path(f"/sys/block/{name}").glob(f"{name}*")]

    # -- задачи -----------------------------------------------------------
    def start(self, op: str, device: str, plan: dict, readonly: bool) -> dict:
        with self.lock:
            # Повторно под замком: отзыв, срок или лимит могли наступить во время проверок.
            if self.revoked.is_set():
                return {"ok": False, "error": "permit_revoked"}
            if self.expired():
                return {"ok": False, "error": "permit_expired"}
            if self.active is not None:
                return {"ok": False, "error": "job_running",
                        "job_id": self.active["job_id"]}
            err = self.limit_error(op)
            if err:
                return err
            job = {
                "job_id": f"{self.permit['id']}-{len(self.jobs) + 1}",
                "op": op, "device": device, "dry_run": readonly, "state": "running",
                "percent": None, "result": None, "proc": None,
                "stop": threading.Event(), "plan": plan,
                "started": time.time(), "ended": None,
            }
            if len(self.jobs) >= _MCP_MAX_JOBS_KEPT:
                return {"ok": False, "error": "too_many_jobs"}
            if op == "sector-remap":
                self.remaps += 1
            elif op in _MCP_RESETS:
                self.resets += 1
            self.jobs[job["job_id"]] = job
            self.active = job
        threading.Thread(target=self.work, args=(job,), daemon=True).start()
        return {"ok": True, "job_id": job["job_id"], "dry_run": readonly}

    @staticmethod
    def job_view(job: dict) -> dict:
        return {"ok": True, **{k: job[k] for k in (
            "job_id", "op", "dry_run", "state", "percent", "result",
            "started", "ended")}}

    def work(self, job: dict) -> None:
        try:
            state, result = (self.work_background(job) if "poll" in job["plan"]
                             else self.work_direct(job))
        except Exception as exc:  # noqa: BLE001 — задача не должна уронить брокер
            self.logger.exception("mcp job failed")
            state, result = "failed", {"ok": False, "error": "internal", "details": str(exc)}
        with self.lock:
            job.update(state=state, result=result, ended=time.time(), proc=None)
            if job["op"] == "sg-reset" and state != "cancelled":
                self.sg_reset_done = True
            self.active = None
            self.last_end = _mcp_now()
        self.audit(job["op"], state, job=job["job_id"], dry_run=job["dry_run"],
                   error=result.get("error"))

    def work_direct(self, job: dict) -> tuple:
        """fsck, ремап, сброс: одна команда, итог — её ответ."""
        device = job["device"]
        try:
            hold = _mcp_hold_device(device)
        except OSError as exc:
            return "failed", {"ok": False, "error": "device_gone", "details": str(exc)}
        try:
            # Диск могли заменить после первой проверки. Сначала удержать имя,
            # потом сверить номер — тогда команда попадёт именно в этот диск.
            if _mcp_disk_serial(self.disk_of(device)) != self.permit["serial"]:
                return "failed", {"ok": False, "error": "serial_mismatch"}
            with self.lock:
                if job["stop"].is_set():
                    return "cancelled", {"ok": False, "error": "cancelled"}
                proc = subprocess.Popen(
                    _mcp_child_argv(job["plan"]["cmd"]), text=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL, start_new_session=True)
                job["proc"] = proc
            out, _err = proc.communicate()
        finally:
            os.close(hold)
        if job["stop"].is_set() and proc.returncode < 0:
            return "cancelled", {"ok": False, "error": "cancelled"}
        payload = _mcp_parse_payload(out)
        # У ремапа ok=true значит «команда отработала», итог — в all_ok
        done = payload.get("ok") and payload.get("all_ok", True)
        return ("done" if done else "failed"), payload

    def work_background(self, job: dict) -> tuple:
        """Самотест, скан, badblocks: старт, затем опрос до конца."""
        plan = job["plan"]
        begun = _mcp_call(plan["cmd"])
        if not begun.get("ok"):
            return "failed", begun
        pid = begun.get("pid")
        failures = 0
        while True:
            if job["stop"].wait(_MCP_POLL_S):
                return self.stop_background(job, pid)
            st = _mcp_call(plan["poll"])
            if not st.get("ok") or st.get("running") is None:
                failures += 1
                if failures >= 30:  # ~5 минут без внятного ответа
                    # Без присмотра не оставляем: отозвать её было бы некому
                    _state, stopped = self.stop_background(job, pid)
                    return "failed", {**stopped, "ok": False,
                                      "error": "status_lost", "stopped": stopped["ok"]}
                continue
            failures = 0
            if pid is not None and st.get("pid") not in (None, pid):
                return "failed", {"ok": False, "error": "session_replaced"}
            if st["running"]:
                if st.get("percent_remaining") is not None:
                    job["percent"] = 100 - st["percent_remaining"]
                elif job["op"] == "surface-scan":
                    job["percent"] = _mcp_surface_percent(plan["device"], plan["serial"])
                else:
                    job["percent"] = st.get("percent")
                continue
            return self.background_result(job["op"], st)

    @staticmethod
    def background_result(op: str, st: dict) -> tuple:
        if op == "selftest":
            # passed=None — диск не сказал прямо; итог в last_result
            return ("failed" if st.get("passed") is False else "done"), st
        if op == "surface-scan":
            done = (st.get("last_status") or {}).get("state") == "done"
        else:
            done = (st.get("note") == "finished" and not st.get("stop_requested")
                    and not st.get("error") and st.get("exit_code") == 0)
        return ("done" if done else "failed"), st

    @staticmethod
    def stop_background(job: dict, pid) -> tuple:
        op, plan = job["op"], job["plan"]
        if op == "selftest":
            args = ["smartctl-selftest-abort", *plan["poll"][1:]]
        else:
            args = [f"{op}-stop", "--expect-pid", str(pid)]
        # Задача числится за разрешением, пока не остановится на самом деле.
        # Остановку повторяем: session_busy — обычное дело, статус читает окно.
        for attempt in range(3600):
            if attempt % 10 == 0:
                out = _mcp_call(args)
            st = _mcp_call(plan["poll"])
            # running=None («unknown» — state-файл потерян) ≠ остановлено:
            # подтверждаем отмену только по явному False или смене pid.
            if st.get("ok") and (st.get("running") is False or (
                    pid is not None and st.get("pid") not in (None, pid))):
                return "cancelled", {**out, "ok": True}
            time.sleep(min(1.0, _MCP_POLL_S))
        return "failed", {**out, "ok": False, "error": "still_running"}

    def cancel(self, job: dict) -> None:
        job["stop"].set()
        with self.lock:
            proc = job["proc"]
            if proc is not None and proc.poll() is None:
                # Только SIGTERM: e2fsck по нему закрывает ФС, SIGKILL
                # оставил бы метаданные записанными наполовину.
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def revoke(self, reason: str) -> None:
        first = not self.revoked.is_set()
        self.revoked.set()
        with self.lock:
            job = self.active
        if job is not None:
            self.cancel(job)
        if first:
            self.audit("revoke", reason)


class _McpHandler(socketserver.StreamRequestHandler):
    timeout = 5

    def handle(self) -> None:
        broker = self.server.broker
        cred = self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        _pid, uid, _gid = struct.unpack("3i", cred)
        if uid not in (0, broker.permit["uid"]):
            return
        try:
            req = json.loads(self.rfile.readline(65536))
            out = (broker.handle(req) if isinstance(req, dict)
                   else {"ok": False, "error": "bad_request"})
        except (ValueError, OSError):
            out = {"ok": False, "error": "bad_request"}
        except Exception as exc:  # noqa: BLE001
            broker.logger.exception("mcp request failed")
            out = {"ok": False, "error": "internal", "details": str(exc)}
        try:
            self.wfile.write(json.dumps(out, ensure_ascii=True).encode() + b"\n")
        except OSError:
            pass


class _McpServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    block_on_close = False
    timeout = 1.0


def _mcp_open_server(broker: _McpBroker) -> _McpServer:
    """Сокет разрешения: каталог root, сам сокет доступен только его владельцу."""
    _MCP_DIR.mkdir(mode=0o755, exist_ok=True)
    st = os.lstat(_MCP_DIR)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o022:
        raise OSError(f"unsafe directory {_MCP_DIR}")
    os.chmod(_MCP_DIR, 0o755)  # режим mkdir урезается umask
    path = _MCP_DIR / f"{broker.permit['id']}.sock"
    old = os.umask(0o177)
    try:
        server = _McpServer(str(path), _McpHandler)
    finally:
        os.umask(old)
    os.chown(path, broker.permit["uid"], -1)
    server.broker = broker
    return server


def _mcp_serve(server: _McpServer) -> None:
    broker = server.broker
    try:
        while not broker.finished():
            server.handle_request()
    finally:
        Path(server.server_address).unlink(missing_ok=True)
        server.server_close()
        broker.audit("permit", "closed")


def _mcp_validate_grant(args, uid: int) -> tuple:
    """(permit, error) — рамки, которые выбрал человек."""
    if not re.fullmatch(r"[0-9a-f]{32}", args.permit_id):
        return None, "invalid_permit_id"
    if not _validate_device(args.device) or _validate_partition(args.device):
        return None, "invalid_device"
    ops = sorted(set(args.ops.split(",")))
    if not ops or any(op not in _MCP_OPS for op in ops):
        return None, "invalid_ops"
    ceiling = _MCP_RISKS.index(args.max_risk)
    risks = [_MCP_RISKS.index(_MCP_OPS[op]) for op in ops]
    if max(risks) > ceiling:
        return None, "risk_above_ceiling"
    if not 1 <= args.minutes <= _MCP_MAX_MINUTES:
        return None, "invalid_minutes"
    if max(risks) == 2 and args.backup not in ("confirmed", "waived"):
        return None, "backup_decision_required"
    serial = _mcp_disk_serial(args.device)
    if not serial:
        return None, "serial_unknown"
    if serial != args.serial:
        return None, "serial_mismatch"
    if ops != ["selftest"] and _mcp_is_system_disk(args.device):
        return None, "system_disk"
    return {"id": args.permit_id, "uid": uid, "device": args.device,
            "serial": serial, "ops": ops, "max_risk": args.max_risk,
            "minutes": args.minutes, "backup": args.backup}, None


def _cmd_mcp_grant(args, logger: logging.Logger) -> int:
    """Выдать ИИ разрешение: проверить рамки и оставить процесс-владельца."""
    invoker = _invoker_uid_gid()
    if os.geteuid() != 0 or invoker is None:
        return _emit({"ok": False, "error": "pkexec_required"}, 2)
    permit, err = _mcp_validate_grant(args, invoker[0])
    if err:
        return _emit({"ok": False, "error": err}, 2)
    broker = _McpBroker(permit, logger)
    try:
        server = _mcp_open_server(broker)
    except OSError as exc:
        return _emit({"ok": False, "error": "socket_failed", "details": str(exc)}, 1)
    if os.fork():
        # Родитель отвечает окну; сокет уже слушает, первый запрос не потеряется.
        return _emit(broker.describe(), 0)
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    os.chdir("/")
    signal.signal(signal.SIGTERM, lambda *_a: threading.Thread(
        target=broker.revoke, args=("sigterm",), daemon=True).start())
    broker.audit("permit", "granted", device=permit["device"], ops=permit["ops"],
                 max_risk=permit["max_risk"], minutes=permit["minutes"],
                 backup=permit["backup"])
    try:
        _mcp_serve(server)
    finally:
        os._exit(0)



def _cmd_benchmark_raw(device: str, specs_json: str, size: str, logger: logging.Logger) -> int:
    """Читает диск напрямую через fio --readonly (без ФС и page cache).

    Печатает одну JSON-строку на каждый завершённый тест —
    вызывающий процесс читает stdout построчно и шлёт прогресс.
    """
    if not _validate_device(device):
        return _emit({"ok": False, "error": "invalid_device", "details": device}, 2)
    try:
        if not stat.S_ISBLK(os.stat(device).st_mode):
            return _emit({"ok": False, "error": "not_block_device", "details": device}, 2)
    except OSError as exc:
        return _emit({"ok": False, "error": "stat_failed", "details": str(exc)}, 2)

    if not shutil.which("fio"):
        return _emit({"ok": False, "error": "fio_not_found"}, 2)
    if not re.fullmatch(r"\d+[KMG]", size):
        return _emit({"ok": False, "error": "invalid_size", "details": size}, 2)

    try:
        specs = json.loads(specs_json)
    except (ValueError, TypeError):
        return _emit({"ok": False, "error": "invalid_specs"}, 2)
    if not isinstance(specs, list) or not specs or len(specs) > 8:
        return _emit({"ok": False, "error": "invalid_specs"}, 2)

    allowed_rw = {"read", "randread"}
    for spec in specs:
        if not isinstance(spec, dict):
            return _emit({"ok": False, "error": "invalid_specs"}, 2)
        if (not isinstance(spec.get("label"), str) or len(spec["label"]) > 40
                or spec.get("rw") not in allowed_rw
                or not isinstance(spec.get("bs"), str)
                or not re.fullmatch(r"\d+[KM]", spec["bs"])
                or not isinstance(spec.get("iodepth"), int) or not 1 <= spec["iodepth"] <= 64
                or not isinstance(spec.get("numjobs"), int) or not 1 <= spec["numjobs"] <= 8
                or not isinstance(spec.get("runtime"), int) or not 5 <= spec["runtime"] <= 300):
            return _emit({"ok": False, "error": "invalid_specs"}, 2)

    logger.info("benchmark-raw device=%s tests=%d uid=%s", device, len(specs), os.getuid())

    # «Остановить»: вызывающий (не root) не может убить нас сигналом, поэтому
    # закрывает stdin. Следим только за pipe: у терминала и /dev/null это не так.
    aborted = threading.Event()
    running: list = []

    def _watch_stdin() -> None:
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            return
        aborted.set()
        for p in running:
            p.kill()

    try:
        if stat.S_ISFIFO(os.fstat(0).st_mode):
            threading.Thread(target=_watch_stdin, daemon=True).start()
    except OSError:
        pass

    for idx, spec in enumerate(specs):
        if aborted.is_set():
            break
        # ранний эмит: UI сразу показывает «тест N запущен», а не молчит
        # весь runtime первого теста
        print(json.dumps({
            "ok": True, "type": "test_start",
            "label": spec["label"], "index": idx, "total": len(specs),
        }, ensure_ascii=True), flush=True)
        cmd = [
            "fio",
            "--name", spec["label"],
            "--filename", device,
            "--readonly",
            # jobs потоками: kill гасит весь замер, а не только родителя
            "--thread",
            "--rw", spec["rw"],
            "--bs", spec["bs"],
            "--iodepth", str(spec["iodepth"]),
            "--numjobs", str(spec["numjobs"]),
            "--runtime", str(spec["runtime"]),
            "--time_based",
            "--direct=1",
            "--ioengine=libaio",
            "--output-format=json",
            # numjobs>1: один агрегированный jobs[0] на группу —
            # парсер читает jobs[0], без этого видна лишь 1/N скорости.
            "--group_reporting",
        ]
        # случайное чтение — по всему диску: на первом гигабайте головка HDD
        # почти не двигается и цифры завышены
        if spec["rw"] != "randread":
            cmd += ["--size", size]
        try:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True,
            )
            running[:] = [proc]
            if aborted.is_set():
                proc.kill()
            out_buf: list = []
            err_tail: list = []

            def _drain() -> None:
                assert proc.stderr is not None
                for ln in proc.stderr:
                    err_tail.append(ln)
                    if len(err_tail) > 40:
                        err_tail.pop(0)

            drain = threading.Thread(target=_drain, daemon=True)
            drain.start()
            pct_re = re.compile(r"\[(\d+(?:\.\d+)?)%\]")
            deadline = time.monotonic() + spec["runtime"] + 90
            timed_out = False
            assert proc.stdout is not None
            for ln in proc.stdout:
                out_buf.append(ln)
                m = pct_re.search(ln)
                if m:
                    print(json.dumps({
                        "ok": True, "type": "progress",
                        "label": spec["label"], "pct": float(m.group(1)),
                    }, ensure_ascii=True), flush=True)
                if time.monotonic() > deadline:
                    timed_out = True
                    proc.kill()
                    break
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                timed_out = True
            drain.join(timeout=5)
            if timed_out:
                line = {"ok": True, "type": "test_result", "label": spec["label"],
                        "rc": -1, "fio": "", "stderr": "fio timeout"}
            else:
                line = {
                    "ok": True, "type": "test_result", "label": spec["label"],
                    "rc": proc.returncode, "fio": "".join(out_buf),
                    "stderr": "".join(err_tail)[-300:],
                }
        except Exception as exc:
            line = {"ok": True, "type": "test_result", "label": spec["label"],
                    "rc": -1, "fio": "", "stderr": str(exc)[:300]}
        print(json.dumps(line, ensure_ascii=True), flush=True)

    return _emit({"ok": True, "type": "done"})


def main() -> int:
    logger = _setup_logging()
    parser = argparse.ArgumentParser(prog="diskmanager-helper")
    sub = parser.add_subparsers(dest="command", required=True)

    smart = sub.add_parser("smart-read", help="Read SMART JSON for one device")
    smart.add_argument("--device", required=True)
    smart.add_argument("--timeout", type=int, default=12)
    smart.add_argument("--device-type", default=None, help="smartctl -d value (optional)")

    chk = sub.add_parser("check-mounted", help="Check if device or its partitions are mounted")
    chk.add_argument("--device", required=True)

    rpc = sub.add_parser("recovery-precheck", help="Validate recovery preconditions")
    rpc.add_argument("--source", required=True)
    rpc.add_argument("--destination", required=True)
    rpc.add_argument("--tool", default="ddrescue")

    rst = sub.add_parser("recovery-start", help="Start recovery process (ddrescue)")
    rst.add_argument("--source", required=True)
    rst.add_argument("--destination", required=True)
    rst.add_argument("--mapfile", required=True)
    rst.add_argument("--logfile", required=True)
    rst.add_argument("--tool", default="ddrescue", choices=list(_RECOVERY_TOOL_ALLOWLIST))
    rst.add_argument("--phase", required=True, choices=["FAST_COPY", "REVERSE_COPY", "SCRAPING"])
    rst.add_argument("--profile", default=RECOVERY_PROFILE_DEFAULT, choices=list(_RECOVERY_PROFILE_ALLOWLIST))
    rst.add_argument("--max-retries", dest="max_retries", type=int, default=-1,
                     metavar="N", help=f"Override retry passes [{_MAX_RETRIES_MIN}..{_MAX_RETRIES_MAX}]; -1 = profile default")
    rst.add_argument("--expect-source-serial", dest="expect_source_serial", default=None,
                     help="Refuse when the live source serial differs")
    rst.add_argument("--expect-source-model", dest="expect_source_model", default=None,
                     help="Refuse when the live source model differs")
    rst.add_argument("--expect-destination-serial", dest="expect_destination_serial", default=None,
                     help="Refuse when the live destination serial differs")
    rst.add_argument("--expect-destination-model", dest="expect_destination_model", default=None,
                     help="Refuse when the live destination model differs")
    for _flag in ("--expect-source-state", "--expect-destination-state"):
        rst.add_argument(_flag, default=None,
                         help="Refuse when <diskseq>-<size> of the disk differs")
    rst.add_argument("--expect-image-dev", dest="expect_image_dev", type=int, default=None,
                     help="Refuse when the image destination's st_dev differs")
    rst.add_argument("--expect-image-ino", dest="expect_image_ino", type=int, default=None,
                     help="Refuse when the image destination's st_ino differs")

    rrun = sub.add_parser("recovery-run", help="Internal supervisor for recovery-start (records exit code)")
    rrun.add_argument("--tool", required=True, choices=list(_RECOVERY_TOOL_ALLOWLIST))
    rrun.add_argument("--source", required=True)
    rrun.add_argument("--destination", required=True)
    rrun.add_argument("--mapfile", required=True)
    rrun.add_argument("--phase", required=True, choices=["FAST_COPY", "REVERSE_COPY", "SCRAPING"])
    rrun.add_argument("--profile", default=RECOVERY_PROFILE_DEFAULT, choices=list(_RECOVERY_PROFILE_ALLOWLIST))
    rrun.add_argument("--max-retries", dest="max_retries", type=int, default=-1)
    rrun.add_argument("--expect-source-serial", dest="expect_source_serial", default=None)
    rrun.add_argument("--expect-source-model", dest="expect_source_model", default=None)
    rrun.add_argument("--expect-destination-serial", dest="expect_destination_serial", default=None)
    rrun.add_argument("--expect-destination-model", dest="expect_destination_model", default=None)
    for _flag in ("--expect-source-state", "--expect-destination-state"):
        rrun.add_argument(_flag, default=None,
                         help="Refuse when <diskseq>-<size> of the disk differs")
    rrun.add_argument("--expect-image-dev", dest="expect_image_dev", type=int, default=None)
    rrun.add_argument("--expect-image-ino", dest="expect_image_ino", type=int, default=None)

    sub.add_parser("recovery-pause", help="Pause running recovery (SIGINT)")

    rres = sub.add_parser("recovery-resume", help="Resume paused recovery")
    rres.add_argument("--source", required=True)
    rres.add_argument("--destination", required=True)
    rres.add_argument("--mapfile", required=True)
    rres.add_argument("--logfile", required=True)
    rres.add_argument("--tool", default="ddrescue", choices=list(_RECOVERY_TOOL_ALLOWLIST))
    rres.add_argument("--phase", required=True, choices=["FAST_COPY", "REVERSE_COPY", "SCRAPING"])
    rres.add_argument("--profile", default=RECOVERY_PROFILE_DEFAULT, choices=list(_RECOVERY_PROFILE_ALLOWLIST))
    rres.add_argument("--max-retries", dest="max_retries", type=int, default=-1,
                     metavar="N", help=f"Override retry passes [{_MAX_RETRIES_MIN}..{_MAX_RETRIES_MAX}]; -1 = profile default")
    rres.add_argument("--expect-source-serial", dest="expect_source_serial", default=None,
                     help="Refuse when the live source serial differs")
    rres.add_argument("--expect-source-model", dest="expect_source_model", default=None,
                     help="Refuse when the live source model differs")
    rres.add_argument("--expect-destination-serial", dest="expect_destination_serial", default=None,
                     help="Refuse when the live destination serial differs")
    rres.add_argument("--expect-destination-model", dest="expect_destination_model", default=None,
                     help="Refuse when the live destination model differs")
    for _flag in ("--expect-source-state", "--expect-destination-state"):
        rres.add_argument(_flag, default=None,
                         help="Refuse when <diskseq>-<size> of the disk differs")
    rres.add_argument("--expect-image-dev", dest="expect_image_dev", type=int, default=None,
                     help="Refuse when the image destination's st_dev differs")
    rres.add_argument("--expect-image-ino", dest="expect_image_ino", type=int, default=None,
                     help="Refuse when the image destination's st_ino differs")

    sub.add_parser("recovery-stop", help="Stop running recovery (graceful then forced)")

    rstat = sub.add_parser(
        "recovery-status", help="Check if recovery process is running")
    rstat.add_argument(
        "--session", dest="session_id", default=None,
        help="Expected session_id from recovery-start — a descriptor "
             "belonging to another session answers session_changed "
             "instead of consuming its result")
    sub.add_parser("recovery-process-check",
                   help="Read-only recovery liveness probe (never consumes exit_code)")

    sst = sub.add_parser("smartctl-selftest", help="Start a SMART self-test (non-destructive)")
    sst.add_argument("--device", required=True)
    sst.add_argument("--type", dest="test_type", required=True, choices=["short", "long", "conveyance"])

    ssa = sub.add_parser("smartctl-selftest-abort", help="Abort a running SMART self-test")
    ssa.add_argument("--device", required=True)

    sss = sub.add_parser("smartctl-selftest-status", help="Poll SMART self-test progress")
    sss.add_argument("--device", required=True)

    braw = sub.add_parser("benchmark-raw",
                          help="Read-only fio benchmark of a raw block device")
    braw.add_argument("--device", required=True)
    braw.add_argument("--specs", required=True, help="JSON list of test specs")
    braw.add_argument("--size", default="1G")

    fsd = sub.add_parser("fs-detect", help="Detect filesystem type for device/partition")
    fsd.add_argument("--target", required=True)

    fse = sub.add_parser("fsck-ext", help="Run e2fsck on ext partition")
    fse.add_argument("--partition", required=True)
    fse.add_argument("--readonly", action="store_true", help="Use readonly mode (-n)")

    fsx = sub.add_parser("fsck-xfs", help="Run xfs_repair on XFS partition")
    fsx.add_argument("--partition", required=True)
    fsx.add_argument("--readonly", action="store_true", help="Use readonly mode (-n)")

    fsb = sub.add_parser("fsck-btrfs", help="Run btrfs check on Btrfs partition")
    fsb.add_argument("--partition", required=True)
    fsb.add_argument("--readonly", action="store_true", help="Use readonly mode")

    fsn = sub.add_parser("fsck-ntfs", help="Run ntfsfix on NTFS partition")
    fsn.add_argument("--partition", required=True)
    fsn.add_argument("--readonly", action="store_true", help="Use readonly mode (-n)")

    tdr = sub.add_parser("testdisk-run", help="Run testdisk in non-interactive list mode")
    tdr.add_argument("--device", required=True)

    pcr = sub.add_parser("photorec-run", help="Run photorec with allowlisted output dir")
    pcr.add_argument("--device", required=True)
    pcr.add_argument("--output-dir", required=True)

    sv = sub.add_parser("surface-validate", help="Read-only HDD surface validation via ddrescue map")
    sv.add_argument("--device", required=True)
    sv.add_argument("--mapfile", required=True)

    scs = sub.add_parser("surface-scan-start", help="Start timed read-only surface scan (background)")
    scs.add_argument("--device", required=True)
    scs.add_argument("--serial", required=True)
    scs.add_argument("--start-lba", type=int, default=None,
                     help="Resume scan from this LBA (aligned down to block)")
    scs.add_argument("--media-state", default=None,
                     help="Expected <diskseq>-<size> captured when the dialog opened")
    scs.add_argument("--media-mark", default=None,
                     help="Expected ID_* mark of the media captured when the dialog opened")

    scr = sub.add_parser("surface-scan-run", help="Internal worker for surface-scan-start")
    scr.add_argument("--device", required=True)
    scr.add_argument("--serial", required=True)
    scr.add_argument("--start-lba", type=int, default=None,
                     help="Resume scan from this LBA (aligned down to block)")
    scr.add_argument("--media-state", default=None)
    scr.add_argument("--media-mark", default=None)

    sst = sub.add_parser("surface-scan-status", help="Check if surface scan is running")
    sst.add_argument("--device", required=False, default=None,
                     help="Scope last_status to this device")
    sst.add_argument("--serial", required=False, default=None,
                     help="Scope last_status to this serial")
    sstp = sub.add_parser("surface-scan-stop", help="Stop running surface scan (SIGTERM)")
    sstp.add_argument("--expect-pid", type=int, default=None,
                      help="Refuse if the running session has a different pid")

    srm = sub.add_parser("sector-remap", help="Remap bad sector(s) via hdparm --write-sector (guarded)")
    srm.add_argument("--device", required=True)
    srm.add_argument("--serial", required=True)
    srm.add_argument("--lba", type=int, required=True)
    srm.add_argument("--no-backup-ack", action="store_true",
                       help="User confirmed continuing without a backup copy")

    ers = sub.add_parser("disk-erase", help="IRREVERSIBLY overwrite the whole disk with zeros")
    ers.add_argument("--device", required=True)
    ers.add_argument("--serial", required=True)
    ers.add_argument("--size", type=int, required=True, help="Expected capacity in bytes")
    ers.add_argument("--media-state", default=None,
                     help="Expected <diskseq>-<size> captured when the dialog opened")
    ers.add_argument("--media-mark", default=None,
                     help="Expected ID_* mark of the media captured when the dialog opened")

    bbs = sub.add_parser("badblocks-start", help="Start non-destructive badblocks run (background)")
    bbs.add_argument("--device", required=True)
    bbs.add_argument("--serial", required=True)
    bbs.add_argument("--media-state", default=None,
                     help="Expected <diskseq>-<size> captured when the dialog opened")
    bbs.add_argument("--media-mark", default=None,
                     help="Expected ID_* mark of the media captured when the dialog opened")

    bbr = sub.add_parser("badblocks-run", help="Internal worker for badblocks-start")
    bbr.add_argument("--device", required=True)
    bbr.add_argument("--serial", required=True)
    bbr.add_argument("--media-state", default=None)
    bbr.add_argument("--media-mark", default=None)

    sub.add_parser("badblocks-status", help="Check if badblocks run is active")
    bbstp = sub.add_parser("badblocks-stop", help="Stop running badblocks test (SIGTERM)")
    bbstp.add_argument("--expect-pid", type=int, default=None,
                       help="Refuse when the session pid differs (foreign run)")
    sub.add_parser("badblocks-clear",
                   help="Discard badblocks status and un-imported results")

    ltf = sub.add_parser("lba-to-file", help="Map 512-byte LBA to file path (read-only)")
    ltf.add_argument("--partition", required=True)
    ltf.add_argument("--lba", type=int, required=True)

    pgs = sub.add_parser("power-get-state", help="Read current HDD power-management state")
    pgs.add_argument("--device", required=True)

    sapm = sub.add_parser("set-apm", help="Set HDD APM level via hdparm -B")
    sapm.add_argument("--device", required=True)
    sapm.add_argument("--level", type=int, required=True)

    sspd = sub.add_parser("set-spindown", help="Set HDD spindown timeout via hdparm -S")
    sspd.add_argument("--device", required=True)
    sspd.add_argument("--timeout", type=int, required=True)

    fstb = sub.add_parser("force-standby", help="Force HDD standby via hdparm -y")
    fstb.add_argument("--device", required=True)

    sub.add_parser("update-drivedb", help="Update smartmontools drivedb via update-smart-drivedb (no args)")

    ifr = sub.add_parser("install-from-repo", help="Install a package via apt-get (allowlisted packages only)")
    ifr.add_argument("--package", required=True)

    iafr = sub.add_parser("install-from-alt-repo", help="Install a package from allowlisted alt repo")
    iafr.add_argument("--package", required=True)
    iafr.add_argument("--repo-url", required=True)

    ild = sub.add_parser("install-local-deb", help="Install a local .deb file (allowlisted paths only)")
    ild.add_argument("--deb-path", required=True)
    dvd = sub.add_parser("download-verified-deb", help="Download allowlisted verified .deb")
    dvd.add_argument("--package", required=True)

    sgr = sub.add_parser("sg-reset", help="Hardware reset via sg_reset")
    sgr.add_argument("--device", required=True)

    nvr = sub.add_parser("nvme-reset", help="Hardware reset via nvme reset")
    nvr.add_argument("--device", required=True)

    flr = sub.add_parser("pcie-flr", help="Hardware reset via PCI Function Level Reset")
    flr.add_argument("--bdf", required=True)

    ssp = sub.add_parser("sata-soft-plug", help="Hardware reset via SCSI delete and host rescan")
    ssp.add_argument("--host", required=True)
    ssp.add_argument("--target", required=False, default=None)

    ahr = sub.add_parser("ata-host-reset", help="Reset ATA host via sysfs host_reset and scan")
    ahr.add_argument("--host", required=True, help="SCSI host name (e.g. host7)")

    sgl = sub.add_parser("sg-logs", help="Extract raw SCSI logs via sg_logs")
    sgl.add_argument("--device", required=True)

    rp = sub.add_parser("reader-probe", help="Probe card reader vs media (read-only)")
    rp.add_argument("--device", required=True)

    rby = sub.add_parser("reader-bypass",
                         help="Work around a card reader that answers with a wrong tag")
    rby.add_argument("--device", required=True)
    rby.add_argument("--size", required=True, help="Card size in 512-byte sectors")

    nvel = sub.add_parser("nvme-error-log", help="Extract raw NVMe error logs via nvme error-log")
    nvel.add_argument("--device", required=True)

    mcp = sub.add_parser("mcp-grant", help="Grant an AI agent a limited, expiring permit for one disk")
    mcp.add_argument("--permit-id", required=True)
    mcp.add_argument("--device", required=True)
    mcp.add_argument("--serial", required=True)
    mcp.add_argument("--ops", required=True, help="Comma-separated operations")
    mcp.add_argument("--max-risk", required=True, choices=_MCP_RISKS)
    mcp.add_argument("--minutes", type=int, default=30)
    mcp.add_argument("--backup", choices=["none", "confirmed", "waived"], default="none")

    fst = sub.add_parser("fstrim", help="Run fstrim on a mounted filesystem")
    fst.add_argument("--target", required=True, help="Mount point to trim (must be an existing directory)")

    sub.add_parser("fstrim-timer-enable", help="Enable weekly fstrim.timer")
    sub.add_parser("fstrim-timer-disable", help="Disable fstrim.timer")
    fts = sub.add_parser("fstrim-timer-schedule", help="Set fstrim.timer frequency")
    fts.add_argument("--period", required=True, choices=["daily", "weekly", "monthly", "default"])

    sub.add_parser("drivedb-timer-enable", help="Enable weekly diskmanager-drivedb-update.timer")
    sub.add_parser("drivedb-timer-disable", help="Disable diskmanager-drivedb-update.timer")
    sub.add_parser("drivedb-timer-status", help="Show drivedb update timer last/next trigger")
    sub.add_parser("smartd-schedule-set",
                   help="Install scheduled SMART self-tests block into /etc/smartd.conf")
    sub.add_parser("smartd-schedule-disable",
                   help="Remove diskmanager block from /etc/smartd.conf")
    sub.add_parser("smartd-schedule-status",
                   help="Show smartd schedule block and unit state")

    aes = sub.add_parser("ata-error-scan",
                       help="Scan kernel log for ATA/link errors (journalctl -k or dmesg)")
    aes.add_argument("--device", required=False, default=None,
                     help="Block device to also report per-port errors for")
    qds = sub.add_parser("queue-depth-set",
                         help="Cap NCQ queue_depth via sysfs (reversible)")
    qds.add_argument("--device", required=True)
    qds.add_argument("--depth", required=True, type=int)
    qds.add_argument("--expect-diskseq", default=None)
    qds.add_argument("--expect-serial", default=None)
    sks = sub.add_parser("seek-scan",
                         help="Patterned seek latency test (butterfly/random, read-only)")
    sks.add_argument("--device", required=True)
    sks.add_argument("--pattern", required=True, choices=list(_SEEK_PATTERNS))
    sks.add_argument("--count", type=int, default=200)
    spg = sub.add_parser("speed-graph",
                         help="Read speed at 188 points across the disk (read-only)")
    spg.add_argument("--device", required=True)
    aag = sub.add_parser("aam-get", help="Query AAM level via hdparm -M")
    aag.add_argument("--device", required=True)
    aas = sub.add_parser("aam-set", help="Set AAM level via hdparm -M (legacy)")
    aas.add_argument("--device", required=True)
    aas.add_argument("--level", required=True, type=int)
    dai = sub.add_parser("drive-areas-info",
                         help="HPA/DCO + ATA security status (read-only)")
    dai.add_argument("--device", required=True)
    rfr = sub.add_parser("refresh-run",
                         help="Rewrite slow blocks with same data (guarded)")
    rfr.add_argument("--device", required=True)
    rfr.add_argument("--serial", required=True)
    rfr.add_argument("--threshold-ms", type=float, default=150.0)
    rfr.add_argument("--max-blocks", type=int, default=500)
    rfr.add_argument("--no-backup-ack", action="store_true")
    rfr.add_argument("--run-token", dest="run_token", default=None,
                     help="Session-bound token echoed into the session marker")

    rfs = sub.add_parser("refresh-stop",
                         help="Graceful stop of refresh-run (SIGTERM, stops between blocks)")
    rfs.add_argument("--expect-pid", type=int, default=None,
                     help="Refuse when the session pid differs (foreign run)")
    rfs.add_argument("--expect-token", dest="expect_token", default=None,
                     help="Refuse when the session token differs (foreign run)")

    args = parser.parse_args()

    if args.command == "smart-read":
        return _cmd_smart_read(args.device, args.timeout, logger, args.device_type)
    if args.command == "check-mounted":
        return _cmd_check_mounted(args.device, logger)
    if args.command == "smartctl-selftest":
        return _cmd_smartctl_selftest(args.device, args.test_type, logger)
    if args.command == "smartctl-selftest-abort":
        return _cmd_smartctl_selftest_abort(args.device, logger)
    if args.command == "smartctl-selftest-status":
        return _cmd_smartctl_selftest_status(args.device, logger)
    if args.command == "benchmark-raw":
        return _cmd_benchmark_raw(args.device, args.specs, args.size, logger)
    if args.command == "fs-detect":
        return _cmd_fs_detect(args.target, logger)
    if args.command == "fsck-ext":
        return _cmd_fsck_ext(args.partition, args.readonly, logger)
    if args.command == "fsck-xfs":
        return _cmd_fsck_xfs(args.partition, args.readonly, logger)
    if args.command == "fsck-btrfs":
        return _cmd_fsck_btrfs(args.partition, args.readonly, logger)
    if args.command == "fsck-ntfs":
        return _cmd_fsck_ntfs(args.partition, logger, args.readonly)
    if args.command == "testdisk-run":
        return _cmd_testdisk_run(args.device, logger)
    if args.command == "photorec-run":
        return _cmd_photorec_run(args.device, args.output_dir, logger)
    if args.command == "surface-validate":
        return _cmd_surface_validate(args.device, args.mapfile, logger)
    if args.command == "surface-scan-start":
        return _cmd_surface_scan_start(
            args.device, args.serial, logger, start_lba=args.start_lba,
            media_state=args.media_state, media_mark=args.media_mark,
        )
    if args.command == "surface-scan-run":
        return _cmd_surface_scan_run(
            args.device, args.serial, logger, start_lba=args.start_lba,
            media_state=args.media_state, media_mark=args.media_mark,
        )
    if args.command == "surface-scan-status":
        return _cmd_surface_scan_status(
            logger, device=args.device, serial=args.serial
        )
    if args.command == "surface-scan-stop":
        return _cmd_surface_scan_stop(
            logger, expected_pid=args.expect_pid)
    if args.command == "sector-remap":
        return _cmd_sector_remap(
            args.device, args.serial, args.lba, args.no_backup_ack, logger
        )
    if args.command == "disk-erase":
        return _cmd_disk_erase(
            args.device, args.serial, args.size, logger,
            media_state=args.media_state, media_mark=args.media_mark)
    if args.command == "badblocks-start":
        return _cmd_badblocks_start(
            args.device, args.serial, logger,
            media_state=args.media_state, media_mark=args.media_mark)
    if args.command == "badblocks-run":
        return _cmd_badblocks_run(
            args.device, args.serial, logger,
            media_state=args.media_state, media_mark=args.media_mark)
    if args.command == "badblocks-status":
        return _cmd_badblocks_status(logger)
    if args.command == "badblocks-stop":
        return _cmd_badblocks_stop(logger, expect_pid=args.expect_pid)
    if args.command == "badblocks-clear":
        return _cmd_badblocks_clear(logger)
    if args.command == "lba-to-file":
        return _cmd_lba_to_file(args.partition, args.lba, logger)
    if args.command == "power-get-state":
        return _cmd_power_get_state(args.device, logger)
    if args.command == "set-apm":
        return _cmd_set_apm(args.device, args.level, logger)
    if args.command == "set-spindown":
        return _cmd_set_spindown(args.device, args.timeout, logger)
    if args.command == "force-standby":
        return _cmd_force_standby(args.device, logger)
    if args.command == "update-drivedb":
        return _cmd_update_drivedb(logger)
    if args.command == "install-from-repo":
        return _cmd_install_from_repo(args.package, logger)
    if args.command == "install-from-alt-repo":
        return _cmd_install_from_alt_repo(args.package, args.repo_url, logger)
    if args.command == "install-local-deb":
        return _cmd_install_local_deb(args.deb_path, logger)
    if args.command == "download-verified-deb":
        return _cmd_download_verified_deb(args.package, logger)
    if args.command == "recovery-precheck":
        return _cmd_recovery_precheck(args.source, args.destination, args.tool, logger)
    if args.command == "recovery-start":
        return _cmd_recovery_start(
            args.source,
            args.destination,
            args.mapfile,
            args.logfile,
            args.phase,
            logger,
            tool=args.tool,
            profile=args.profile,
            max_retries=args.max_retries,
            expected_source_serial=args.expect_source_serial,
            expected_source_model=args.expect_source_model,
            expected_destination_serial=args.expect_destination_serial,
            expected_destination_model=args.expect_destination_model,
            expected_source_state=args.expect_source_state,
            expected_destination_state=args.expect_destination_state,
            expected_image_dev=args.expect_image_dev,
            expected_image_ino=args.expect_image_ino,
        )
    if args.command == "recovery-pause":
        return _cmd_recovery_pause(logger)
    if args.command == "recovery-resume":
        return _cmd_recovery_resume(
            args.source,
            args.destination,
            args.mapfile,
            args.logfile,
            args.phase,
            logger,
            tool=args.tool,
            profile=args.profile,
            max_retries=args.max_retries,
            expected_source_serial=args.expect_source_serial,
            expected_source_model=args.expect_source_model,
            expected_destination_serial=args.expect_destination_serial,
            expected_destination_model=args.expect_destination_model,
            expected_source_state=args.expect_source_state,
            expected_destination_state=args.expect_destination_state,
            expected_image_dev=args.expect_image_dev,
            expected_image_ino=args.expect_image_ino,
        )
    if args.command == "recovery-stop":
        return _cmd_recovery_stop(logger)
    if args.command == "recovery-status":
        return _cmd_recovery_status(logger, expected_session_id=args.session_id)
    if args.command == "recovery-process-check":
        return _cmd_recovery_process_check(logger)
    if args.command == "recovery-run":
        return _cmd_recovery_run(
            args.tool, args.source, args.destination,
            args.mapfile, args.phase, args.profile, args.max_retries, logger,
            expected_source_serial=args.expect_source_serial,
            expected_source_model=args.expect_source_model,
            expected_destination_serial=args.expect_destination_serial,
            expected_destination_model=args.expect_destination_model,
            expected_source_state=args.expect_source_state,
            expected_destination_state=args.expect_destination_state,
            expected_image_dev=args.expect_image_dev,
            expected_image_ino=args.expect_image_ino,
        )

    if args.command == "sg-reset":
        return _cmd_sg_reset(args.device, logger)
    if args.command == "nvme-reset":
        return _cmd_nvme_reset(args.device, logger)
    if args.command == "pcie-flr":
        return _cmd_pcie_flr(args.bdf, logger)
    if args.command == "sata-soft-plug":
        return _cmd_sata_soft_plug(args.host, args.target, logger)
    if args.command == "ata-host-reset":
        return _cmd_ata_host_reset(args.host, logger)
    if args.command == "sg-logs":
        return _cmd_sg_logs(args.device, logger)
    if args.command == "reader-probe":
        return _cmd_reader_probe(args.device, logger)
    if args.command == "reader-bypass":
        return _cmd_reader_bypass(args.device, args.size, logger)
    if args.command == "nvme-error-log":
        return _cmd_nvme_error_log(args.device, logger)
    if args.command == "mcp-grant":
        return _cmd_mcp_grant(args, logger)
    if args.command == "fstrim":
        return _cmd_fstrim(args.target, logger)
    if args.command == "fstrim-timer-enable":
        return _cmd_fstrim_timer_enable(logger)
    if args.command == "fstrim-timer-disable":
        return _cmd_fstrim_timer_disable(logger)
    if args.command == "fstrim-timer-schedule":
        return _cmd_fstrim_timer_schedule(args.period, logger)
    if args.command == "drivedb-timer-enable":
        return _cmd_drivedb_timer_enable(logger)
    if args.command == "drivedb-timer-disable":
        return _cmd_drivedb_timer_disable(logger)
    if args.command == "drivedb-timer-status":
        return _cmd_drivedb_timer_status(logger)
    if args.command == "smartd-schedule-set":
        return _cmd_smartd_schedule_set(logger)
    if args.command == "smartd-schedule-disable":
        return _cmd_smartd_schedule_disable(logger)
    if args.command == "smartd-schedule-status":
        return _cmd_smartd_schedule_status(logger)
    if args.command == "ata-error-scan":
        return _cmd_ata_error_scan(args.device, logger)
    if args.command == "queue-depth-set":
        return _cmd_queue_depth_set(
            args.device, args.depth, logger,
            expected_diskseq=args.expect_diskseq,
            expected_serial=args.expect_serial)
    if args.command == "speed-graph":
        return _cmd_speed_graph(args.device, logger)

    if args.command == "seek-scan":
        return _cmd_seek_scan(args.device, args.pattern, args.count, logger)
    if args.command == "aam-get":
        return _cmd_aam_get(args.device, logger)
    if args.command == "aam-set":
        return _cmd_aam_set(args.device, args.level, logger)
    if args.command == "drive-areas-info":
        return _cmd_drive_areas_info(args.device, logger)
    if args.command == "refresh-run":
        return _cmd_refresh_run(args.device, args.serial, args.threshold_ms,
                                args.max_blocks, args.no_backup_ack, logger,
                                run_token=args.run_token)
    if args.command == "refresh-stop":
        return _cmd_refresh_stop(logger, expect_pid=args.expect_pid,
                                 expect_token=args.expect_token)

    return _emit({"ok": False, "error": "unknown_command"}, 2)


if __name__ == "__main__":
    raise SystemExit(main())
