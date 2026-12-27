"""Доступ ИИ к тестам и ремонту: заявки человеку и связь с разрешением.

Дизайн — docs/MCP_AGENT_ACCESS_PLAN.md. Здесь нет прав и нет решений о
безопасности: заявка — обычный файл пользователя, а рамки проверяет
root-процесс разрешения (scripts/diskmanager-helper.py, `mcp-grant`).
Подменённый файл заявки в худшем случае покажет человеку другой вопрос.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from core.privileged_helper import SYSTEM_HELPER_PATH, _run_helper_cmd, logger

# Копия таблицы помощника (он ставится отдельно и не импортирует core);
# совпадение проверяет tests/test_mcp_access.py.
OPS = {
    "selftest": "R1", "surface-scan": "R1",
    "badblocks": "R2", "fsck-ext": "R2", "fsck-xfs": "R2",
    "fsck-btrfs": "R2", "fsck-ntfs": "R2",
    "sector-remap": "R3", "sg-reset": "R3", "nvme-reset": "R3",
    "ata-host-reset": "R3",
}
RISKS = ("R1", "R2", "R3")
MAX_MINUTES = 240
SOCKET_DIR = Path("/run/diskmanager-mcp")
PENDING_TTL_S = 15 * 60      # заявка без ответа устаревает
_MIN_INTERVAL_S = 60         # не чаще одной заявки в минуту
_DENIALS, _DENIAL_BLOCK_S = 3, 3600
_KEEP_S = 24 * 3600
_ID_RE = re.compile(r"[0-9a-f]{32}")
_DISK_RE = re.compile(r"/dev/(sd[a-z]+|nvme\d+n\d+|mmcblk\d+)")


def _request_dir() -> Path:
    return Path.home() / ".local/share/diskmanager/mcp"


def valid_id(permit_id: Any) -> bool:
    return isinstance(permit_id, str) and bool(_ID_RE.fullmatch(permit_id))


def allowed_risks() -> set:
    """Уровни, которые пользователь включил в настройках (по умолчанию — ни одного)."""
    from core.app_config import AppConfig
    cfg = AppConfig()
    if not cfg.getbool("mcp", "enabled"):
        return set()
    return {r for r in RISKS if cfg.getbool("mcp", f"allow_{r.lower()}")}


def disk_identity(device: str) -> dict:
    """Модель и серийный номер — теми же словами, что увидит помощник."""
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "--nodeps", "-o", "MODEL,SERIAL,SIZE", device],
            capture_output=True, text=True, timeout=5, check=False)
        node = json.loads(proc.stdout)["blockdevices"][0]
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, IndexError):
        node = {}
    return {k: str(node.get(k) or "").strip() for k in ("model", "serial", "size")}


# -- заявки -----------------------------------------------------------------

def _read(path: Path) -> Optional[dict]:
    """Заявка из файла; всё, что не похоже на заявку, — None."""
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        ok = (valid_id(d["id"]) and path.stem == d["id"]
              and _DISK_RE.fullmatch(d["device"])
              and d["ops"] and all(op in OPS for op in d["ops"])
              and isinstance(d["minutes"], int) and 1 <= d["minutes"] <= MAX_MINUTES
              and isinstance(d["reason"], str)
              and isinstance(d["created"], (int, float))
              and isinstance(d.get("decided", 0), (int, float))
              and d["state"] in ("pending", "denied", "granted"))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return d if ok else None


def _write(req: dict) -> None:
    folder = _request_dir()
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = folder / f"{req['id']}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(req, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, folder / f"{req['id']}.json")


def _requests() -> list:
    found = [r for p in _request_dir().glob("*.json") if (r := _read(p))]
    return sorted(found, key=lambda r: r["created"])


def _is_pending(req: dict) -> bool:
    return req["state"] == "pending" and 0 <= time.time() - req["created"] < PENDING_TTL_S


def pending_requests() -> list:
    return [r for r in _requests() if _is_pending(r)]


def set_state(permit_id: str, state: str) -> None:
    req = _read(_request_dir() / f"{permit_id}.json")
    if req:
        _write({**req, "state": state, "decided": time.time()})


def create_request(device: str, ops: list, reason: str, minutes: int) -> dict:
    """Положить заявку для человека. {"ok", "permit_id"} или {"error", ...}."""
    if not isinstance(device, str) or not _DISK_RE.fullmatch(device):
        return {"error": "whole_disk_required"}
    if (not isinstance(ops, list) or not ops
            or any(not isinstance(op, str) or op not in OPS for op in ops)):
        return {"error": "unknown_op", "allowed": sorted(OPS)}
    if (not isinstance(minutes, int) or isinstance(minutes, bool)
            or not 1 <= minutes <= MAX_MINUTES):
        return {"error": "invalid_minutes", "max": MAX_MINUTES}
    if not isinstance(reason, str) or not reason.strip():
        return {"error": "reason_required"}
    blocked = {OPS[op] for op in ops} - allowed_risks()
    if blocked:
        return {"error": "risk_level_disabled", "levels": sorted(blocked)}
    if not disk_identity(device)["serial"]:
        return {"error": "serial_unknown"}

    now = time.time()
    known = _requests()
    if any(_is_pending(r) for r in known):
        return {"error": "request_already_pending"}
    decided = sorted((r for r in known if r["state"] != "pending"),
                     key=lambda r: r.get("decided", 0))[-_DENIALS:]
    if (len(decided) == _DENIALS and all(r["state"] == "denied" for r in decided)
            and now - decided[-1].get("decided", 0) < _DENIAL_BLOCK_S):
        return {"error": "blocked_after_denials",
                "retry_after_s": int(_DENIAL_BLOCK_S - (now - decided[-1]["decided"]))}
    if known and now - known[-1]["created"] < _MIN_INTERVAL_S:
        return {"error": "rate_limited",
                "retry_after_s": int(_MIN_INTERVAL_S - (now - known[-1]["created"])) + 1}
    for old in known:
        if now - old["created"] > _KEEP_S:
            (_request_dir() / f"{old['id']}.json").unlink(missing_ok=True)

    req = {"id": secrets.token_hex(16), "device": device, "ops": sorted(set(ops)),
           "reason": reason.strip()[:500], "minutes": minutes,
           "state": "pending", "created": now}
    _write(req)
    return {"ok": True, "permit_id": req["id"]}


# -- разрешение (root-процесс) ----------------------------------------------

def call(permit_id: Any, request: dict, timeout: float = 60.0) -> dict:
    """Один вопрос разрешению. Нет процесса — нет разрешения."""
    if not valid_id(permit_id):
        return {"ok": False, "error": "permit_required"}
    try:
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(timeout)
            s.connect(str(SOCKET_DIR / f"{permit_id}.sock"))
            s.sendall(json.dumps(request).encode() + b"\n")
            line = s.makefile("rb").readline()
        out = json.loads(line)
        return out if isinstance(out, dict) else {"ok": False, "error": "bad_answer"}
    except (FileNotFoundError, ConnectionRefusedError, PermissionError):
        return {"ok": False, "error": "permit_required"}
    except (OSError, ValueError):
        return {"ok": False, "error": "permit_not_responding"}


def permit_status(permit_id: Any) -> dict:
    live = call(permit_id, {"action": "status"})
    if live.get("ok") or live["error"] != "permit_required":
        return live
    req = _read(_request_dir() / f"{permit_id}.json") if valid_id(permit_id) else None
    if req is None:
        return {"ok": False, "error": "unknown_permit"}
    if req["state"] == "granted":
        state = "ended"  # срок вышел или отозвано, процесс завершился
    elif req["state"] == "pending" and not _is_pending(req):
        state = "no_answer"
    else:
        state = req["state"]
    return {"ok": True, "state": state, "permit_id": permit_id}


def live_permits() -> list:
    """Действующие разрешения этого пользователя."""
    out = []
    for path in SOCKET_DIR.glob("*.sock"):
        st = call(path.stem, {"action": "status"}, timeout=5)
        if st.get("ok"):
            out.append(st)
    return out


def revoke_all() -> tuple:
    """Отозвать всё. (отозвано, не удалось)."""
    done = failed = 0
    for path in SOCKET_DIR.glob("*.sock"):
        out = call(path.stem, {"action": "revoke"}, timeout=5)
        if out.get("ok"):
            done += 1
        elif out["error"] != "permit_required":  # чужой или уже закрытый сокет
            failed += 1
    return done, failed


def grant(req: dict, *, serial: str, ops: list, minutes: int, backup: str) -> dict:
    """Выдать разрешение: системный запрос пароля, затем `mcp-grant`.

    Только помощник из /usr/libexec: его файл принадлежит root. Копию из
    проекта мог бы подменить сам ИИ — и получить root вашим паролем.
    """
    if not shutil.which("pkexec"):
        return {"ok": False, "error": "pkexec_not_found"}
    if not SYSTEM_HELPER_PATH.exists():
        return {"ok": False, "error": "helper_not_found"}
    out = _run_helper_cmd([
        "pkexec", str(SYSTEM_HELPER_PATH), "mcp-grant",
        f"--permit-id={req['id']}", f"--device={req['device']}",
        f"--serial={serial}", f"--ops={','.join(ops)}",
        f"--max-risk={max(OPS[op] for op in ops)}",
        f"--minutes={minutes}", f"--backup={backup}",
    ], log=logger)
    if out.get("ok"):
        set_state(req["id"], "granted")
    elif "invalid choice" in str(out.get("stderr", "")):
        out["error"] = "helper_outdated"
    return out
