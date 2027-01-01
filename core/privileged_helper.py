"""Optional privileged helper client (pkexec).

This module is intentionally small and side-effect free:
- no GUI code
- no shell=True
- strict subprocess argument lists
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from core.audit_logger import audit as _audit

logger = logging.getLogger(__name__)

SYSTEM_HELPER_PATH = Path("/usr/libexec/diskmanager-helper.py")
PROJECT_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
PKEXEC_AUTH_TIMEOUT_SECONDS = 90

# Write-mode FS repairs can legitimately run for many hours on large or
# badly damaged volumes; the GUI-side wait must outlive the helper bound.
FS_WRITE_REPAIR_TIMEOUT_S = 8 * 3600


def _load_recovery_contract():
    contract_path = Path(__file__).resolve().parent.parent / "scripts" / "recovery_profile_contract.py"
    spec = importlib.util.spec_from_file_location("recovery_profile_contract", contract_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Cannot load recovery profile contract from {contract_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_RECOVERY_CONTRACT = _load_recovery_contract()
_ALLOWED_PROFILES = tuple(_RECOVERY_CONTRACT.RECOVERY_PROFILE_ALLOWLIST)
_PROFILE_DEFAULT = str(_RECOVERY_CONTRACT.RECOVERY_PROFILE_DEFAULT)
_MAX_RETRIES_MAX = int(_RECOVERY_CONTRACT.RECOVERY_MAX_RETRIES_MAX)


def _resolve_helper_path(helper_path: Optional[str]) -> Path:
    if helper_path:
        p = Path(helper_path).expanduser()
        if not p.is_absolute():
            p = Path(__file__).resolve().parent.parent / p
        return p
    if SYSTEM_HELPER_PATH.exists():
        return SYSTEM_HELPER_PATH
    return PROJECT_HELPER_PATH


def read_smart_via_helper(
    device: str,
    timeout: int,
    *,
    device_type: Optional[str] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Read SMART JSON via pkexec helper.

    Returns:
    - raw smartctl JSON dict on success
    - {"error": "...", ...} on failure
    """
    log = logger_in or logger

    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}

    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}

    cmd = [
        "pkexec",
        str(helper),
        "smart-read",
        "--device",
        device,
        "--timeout",
        str(timeout),
    ]
    if device_type:
        cmd.extend(["--device-type", device_type])

    try:
        # Give enough time for polkit password prompt interaction.
        exec_timeout = max(PKEXEC_AUTH_TIMEOUT_SECONDS, timeout + 5)
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=exec_timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"error": "helper_timeout", "device": device, "timeout": timeout}
    except Exception as exc:
        log.error("Failed to execute pkexec helper", exc_info=exc)
        return {"error": "helper_exec_failed", "device": device, "details": str(exc)}

    if proc.returncode != 0:
        stderr = (proc.stderr or "").strip()
        stderr_l = stderr.lower()
        if "not authorized" in stderr_l or "authentication failed" in stderr_l:
            return {
                "error": "helper_auth_denied",
                "device": device,
                "code": proc.returncode,
                "stderr": stderr,
            }
        if "dismissed" in stderr_l or "cancelled" in stderr_l or "canceled" in stderr_l:
            return {
                "error": "helper_auth_cancelled",
                "device": device,
                "code": proc.returncode,
                "stderr": stderr,
            }
        return {
            "error": "helper_nonzero",
            "device": device,
            "code": proc.returncode,
            "stderr": stderr,
        }

    try:
        payload = json.loads(proc.stdout)
    except Exception as exc:
        log.error("Failed to parse helper output", exc_info=exc)
        return {"error": "helper_json_parse_failed", "device": device, "stdout": proc.stdout[:500]}

    if not isinstance(payload, dict):
        return {"error": "helper_invalid_payload", "device": device}

    if payload.get("ok") is True:
        data = payload.get("data")
        if isinstance(data, dict):
            return data
        return {"error": "helper_data_invalid", "device": device}

    return {
        "error": payload.get("error", "helper_failed"),
        "device": device,
        "details": payload.get("details"),
    }


def _helper_cmd_tags(cmd: list) -> tuple:
    """(action, device, extra) из argv pkexec-команды — для аудита."""
    # cmd layout: [pkexec, helper_path, action, device?, ...]
    _action = cmd[2] if len(cmd) > 2 else "unknown"
    # cmd[3] may be a flag (e.g. '--expect-pid'), not a device — skip it.
    _device = cmd[3] if len(cmd) > 3 and not str(cmd[3]).startswith("--") else ""
    # keep recognized flags in the audit record — 'badblocks-stop
    # --expect-pid N' is meaningless without the N.
    _extra: Dict[str, Any] = {}
    if "--expect-pid" in cmd:
        _pos = cmd.index("--expect-pid") + 1
        if _pos < len(cmd):
            _extra["expect_pid"] = cmd[_pos]
    return _action, _device, _extra


# ---------------------------------------------------------------------------
# Последний рубеж op_mode: деструктивные действия helper'а в Авто-режиме
# ---------------------------------------------------------------------------

# Действия, пишущие на диск или меняющие состояние устройства. Каждый UI-путь
# к ним уже гейтится is_manual() — этот список ловит только то, что проскочило
# мимо (новая вьюха, прямой вызов, баг). Не включает readonly-пробы и
# мониторинг (smart-*, selftest, surface-read и т.п.).
_DESTRUCTIVE_ACTIONS = frozenset({
    "badblocks-start", "badblocks-run", "badblocks-clear",
    "sector-remap", "disk-erase",
    "sg-reset", "nvme-reset", "pcie-flr", "sata-soft-plug", "ata-host-reset",
    "fsck-ntfs",            # ntfsfix всегда пишет — readonly-режима нет
    "recovery-start", "recovery-run", "recovery-resume",
    # testdisk-run намеренно не здесь: helper гоняет только `testdisk /list` —
    # read-only скан таблицы разделов, записи на диск нет.
})

# fsck-* пишут только без --readonly — решаем по флагу, не по имени действия.
_FSCK_RW_ACTIONS = frozenset({"fsck-ext", "fsck-xfs", "fsck-btrfs"})

_manual_gate: Optional[Callable[[], bool]] = None


def set_manual_gate(fn: Optional[Callable[[], bool]]) -> None:
    """Регистрирует проверку «деструктив разрешён» (вызывается из main.py:
    is_manual() или manual_mode_only=False). None — гейт выключен."""
    global _manual_gate
    _manual_gate = fn


def _op_mode_allows(cmd: list, action: str) -> bool:
    """True — команда не деструктивна, гейт не задан или разрешил."""
    destructive = action in _DESTRUCTIVE_ACTIONS or (
        action in _FSCK_RW_ACTIONS and "--readonly" not in cmd)
    if not destructive or _manual_gate is None:
        return True
    try:
        return bool(_manual_gate())
    except Exception:
        return False  # сбой гейта — не рискуем


def _op_mode_blocked(action: str, device: str, extra: Dict[str, Any]) -> Dict[str, Any]:
    _audit.event("helper_cmd", device=device, result="op_mode_blocked",
                 data={"action": action, **extra})
    return {"error": "op_mode_blocked",
            "details": "destructive helper action blocked by Auto mode"}


def _finish_helper_cmd(proc, *, action: str, device: str,
                       extra: Dict[str, Any], t0: float) -> Dict[str, Any]:
    """Разбор завершённого pkexec-процесса: audit + JSON-пейлоад."""
    _action, _device, _extra, _t0 = action, device, extra, t0
    _dur = time.monotonic() - _t0
    stderr = (proc.stderr or "").strip()
    if proc.returncode != 0:
        stderr_l = stderr.lower()
        if "not authorized" in stderr_l or "authentication failed" in stderr_l:
            _audit.event("helper_cmd", device=_device, result="auth_denied",
                         data={"action": _action, **_extra, "duration_s": round(_dur, 3),
                               "returncode": proc.returncode})
            return {"error": "helper_auth_denied", "code": proc.returncode, "stderr": stderr}
        if "dismissed" in stderr_l or "cancelled" in stderr_l or "canceled" in stderr_l:
            _audit.event("helper_cmd", device=_device, result="auth_cancelled",
                         data={"action": _action, **_extra, "duration_s": round(_dur, 3),
                               "returncode": proc.returncode})
            return {"error": "helper_auth_cancelled", "code": proc.returncode, "stderr": stderr}

    # Some helper commands intentionally emit structured JSON even on non-zero
    # exit codes (e.g. business-level failures with returncode/stderr details).
    # Parse payload first and preserve those details for the caller/UI.
    try:
        payload = json.loads(proc.stdout)
        if isinstance(payload, dict):
            if proc.returncode != 0:
                payload.setdefault("code", proc.returncode)
                if stderr:
                    payload.setdefault("stderr", stderr)
            _result = "error" if payload.get("error") else "success"
            _audit.event("helper_cmd", device=_device, result=_result,
                         data={"action": _action, **_extra, "duration_s": round(_dur, 3),
                               "returncode": proc.returncode})
            return payload
        _audit.event("helper_cmd", device=_device, result="invalid_payload",
                     data={"action": _action, **_extra, "duration_s": round(_dur, 3),
                           "returncode": proc.returncode})
        return {"error": "helper_invalid_payload", "code": proc.returncode, "stderr": stderr}
    except Exception:
        if proc.returncode != 0:
            _audit.event("helper_cmd", device=_device, result="nonzero",
                         data={"action": _action, **_extra, "duration_s": round(_dur, 3),
                               "returncode": proc.returncode})
            return {"error": "helper_nonzero", "code": proc.returncode, "stderr": stderr}
        _audit.event("helper_cmd", device=_device, result="json_parse_failed",
                     data={"action": _action, **_extra, "duration_s": round(_dur, 3)})
        return {"error": "helper_json_parse_failed", "stdout": proc.stdout[:500]}


def _run_streaming(cmd: list, timeout: int,
                   on_line: Callable[[str], bool]) -> subprocess.CompletedProcess:
    """subprocess.run, но строки stderr сразу идут в on_line (из другого потока).

    on_line возвращает True, если строка — ход работы, а не текст ошибки."""
    rest: list = []
    read_fd, write_fd = os.pipe()
    pipe = os.fdopen(read_fd, encoding="utf-8", errors="replace")
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=write_fd,
                                text=True)
    except BaseException:
        pipe.close()
        raise
    finally:
        os.close(write_fd)

    stopped = threading.Event()

    def pump() -> None:
        with pipe:
            for line in pipe:
                if not stopped.is_set() and not on_line(line):
                    rest.append(line)

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        out, _err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stopped.set()
        try:
            proc.kill()
            proc.wait(timeout=5)
        except (PermissionError, subprocess.TimeoutExpired):
            pass  # root-процесс нам не подчиняется — не ждём его вечно
        proc.stdout.close()
        raise
    reader.join(timeout=5)
    return subprocess.CompletedProcess(cmd, proc.returncode, out, "".join(rest))


def _run_helper_cmd(
    cmd: list,
    *,
    timeout: int = PKEXEC_AUTH_TIMEOUT_SECONDS,
    log: logging.Logger,
    on_line: Optional[Callable[[str], bool]] = None,
) -> Dict[str, Any]:
    """Execute a helper command via pkexec and return parsed JSON payload."""
    _action, _device, _extra = _helper_cmd_tags(cmd)
    if not _op_mode_allows(cmd, _action):
        return _op_mode_blocked(_action, _device, _extra)
    _t0 = time.monotonic()

    try:
        proc = _run_streaming(cmd, timeout, on_line) if on_line else subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        _dur = time.monotonic() - _t0
        _audit.event("helper_cmd", device=_device, result="timeout",
                     data={"action": _action, **_extra, "duration_s": round(_dur, 3)})
        return {"error": "helper_timeout", "cmd": _action}
    except Exception as exc:
        log.error("Failed to execute pkexec helper: %s", exc)
        _dur = time.monotonic() - _t0
        _audit.error("helper_cmd", _device, message=str(exc),
                     data={"action": _action, **_extra, "duration_s": round(_dur, 3)})
        return {"error": "helper_exec_failed", "details": str(exc)}

    return _finish_helper_cmd(
        proc, action=_action, device=_device, extra=_extra, t0=_t0)


def _run_helper_cmd_supervised(
    cmd: list,
    *,
    timeout: int,
    stop_cmd: list,
    grace: int = 90,
    log: logging.Logger,
) -> Dict[str, Any]:
    """pkexec-команда в собственной сессии; по дедлайну — мягкий стоп.

    subprocess.run(timeout=…) убивает хелпер посреди pwrite — без fsync,
    с потерей терминальной записи и оборванным op-lock. Здесь по истечении
    бюджета вызывается stop_cmd (отдельный root-вызов pkexec: не-root
    клиент не может слать сигналы хелперу напрямую) — хелпер прерывает
    цикл МЕЖДУ блоками, делает fsync, пишет финальный payload и отпускает
    лок. SIGKILL — только если процесс не завершился за `grace`
    (зависший I/O в D-state всё равно некилябелен).
    """
    _action, _device, _extra = _helper_cmd_tags(cmd)
    if not _op_mode_allows(cmd, _action):
        return _op_mode_blocked(_action, _device, _extra)
    _t0 = time.monotonic()

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except Exception as exc:
        log.error("Failed to execute pkexec helper: %s", exc)
        _audit.error("helper_cmd", _device, message=str(exc),
                     data={"action": _action, **_extra})
        return {"error": "helper_exec_failed", "details": str(exc)}

    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _audit.event("helper_cmd", device=_device, result="soft_stop",
                     data={"action": _action, **_extra,
                           "duration_s": round(time.monotonic() - _t0, 3)})
        try:
            subprocess.run(stop_cmd, capture_output=True, text=True,
                           timeout=30, check=False)
        except Exception as exc:
            log.warning("soft-stop command failed: %s", exc)
        try:
            out, err = proc.communicate(timeout=grace)
        except subprocess.TimeoutExpired:
            killed = True
            try:
                # root-процесс не принимает сигналы от GUI-пользователя —
                # PermissionError здесь нормальный путь, поэтому финальное
                # ожидание ВСЕГДА ограничено: бездонное communicate()
                # повесило бы воркер навсегда на зависшем helper'е.
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                killed = False
            try:
                out, err = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                _dur = time.monotonic() - _t0
                _audit.event("helper_cmd", device=_device, result="stuck",
                             data={"action": _action, **_extra,
                                   "duration_s": round(_dur, 3),
                                   "killed": killed})
                return {"error": "helper_stuck", "cmd": _action,
                        "pid": proc.pid, "killed": killed}
            _dur = time.monotonic() - _t0
            _audit.event("helper_cmd", device=_device, result="timeout",
                         data={"action": _action, **_extra,
                               "duration_s": round(_dur, 3)})
            return {"error": "helper_timeout", "cmd": _action}

    done = subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    return _finish_helper_cmd(
        done, action=_action, device=_device, extra=_extra, t0=_t0)


def recovery_precheck_via_helper(
    source: str,
    destination: str,
    *,
    tool: str = "ddrescue",
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run recovery-precheck via pkexec helper.

    Returns dict with keys: ok, blockers, warnings, source_model, source_serial,
    destination_model, source_bytes, destination_bytes.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = [
        "pkexec", str(helper), "recovery-precheck",
        "--source", source,
        "--destination", destination,
        "--tool", tool,
    ]
    return _run_helper_cmd(cmd, log=log)


def recovery_start_via_helper(
    source: str,
    destination: str,
    mapfile: str,
    logfile: str,
    phase: str,
    *,
    tool: str = "ddrescue",
    profile: str = "balanced",
    max_retries: int = -1,
    expected_source_serial: Optional[str] = None,
    expected_source_model: Optional[str] = None,
    expected_destination_serial: Optional[str] = None,
    expected_destination_model: Optional[str] = None,
    expected_source_state: Optional[str] = None,
    expected_destination_state: Optional[str] = None,
    expected_image_dev: Optional[int] = None,
    expected_image_ino: Optional[int] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Start recovery via pkexec helper. Returns {ok, pid, phase, profile, argv} or {error}.

    expected_* — identity guard verified inside the helper: a disk swapped
    on the same /dev path must not get written. Absent values keep the
    previous behavior (backward compatible)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    # Validate profile against allowlist before passing to helper
    if profile not in _ALLOWED_PROFILES:
        log.warning("Invalid recovery profile %r, falling back to %r", profile, _PROFILE_DEFAULT)
        profile = _PROFILE_DEFAULT
    # Validate max_retries bounds (helper also validates, but defence-in-depth)
    if max_retries != -1 and not (0 <= max_retries <= _MAX_RETRIES_MAX):
        log.warning("max_retries %d out of bounds, clamping to [0, %d]", max_retries, _MAX_RETRIES_MAX)
        max_retries = max(0, min(_MAX_RETRIES_MAX, max_retries))
    cmd = [
        "pkexec", str(helper), "recovery-start",
        "--source", source,
        "--destination", destination,
        "--mapfile", mapfile,
        "--logfile", logfile,
        "--tool", tool,
        "--phase", phase,
        "--profile", profile,
    ]
    if max_retries >= 0:
        cmd += ["--max-retries", str(max_retries)]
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
            cmd += [flag, str(value)]
    return _run_helper_cmd(cmd, log=log)


def recovery_pause_via_helper(
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Send SIGINT to running recovery process via pkexec helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "recovery-pause"]
    return _run_helper_cmd(cmd, timeout=15, log=log)


def recovery_resume_via_helper(
    source: str,
    destination: str,
    mapfile: str,
    logfile: str,
    phase: str,
    *,
    tool: str = "ddrescue",
    profile: str = "balanced",
    max_retries: int = -1,
    expected_source_serial: Optional[str] = None,
    expected_source_model: Optional[str] = None,
    expected_destination_serial: Optional[str] = None,
    expected_destination_model: Optional[str] = None,
    expected_source_state: Optional[str] = None,
    expected_destination_state: Optional[str] = None,
    expected_image_dev: Optional[int] = None,
    expected_image_ino: Optional[int] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Resume paused recovery (re-launch with same mapfile) via pkexec helper.

    expected_* — identity guard verified inside the helper: a swapped
    destination disk on the same /dev path must not inherit the old
    mapfile. Absent values keep the previous behavior (backward
    compatible)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    if profile not in _ALLOWED_PROFILES:
        log.warning("Invalid recovery profile %r, falling back to %r", profile, _PROFILE_DEFAULT)
        profile = _PROFILE_DEFAULT
    if max_retries != -1 and not (0 <= max_retries <= _MAX_RETRIES_MAX):
        log.warning("max_retries %d out of bounds, clamping to [0, %d]", max_retries, _MAX_RETRIES_MAX)
        max_retries = max(0, min(_MAX_RETRIES_MAX, max_retries))
    cmd = [
        "pkexec", str(helper), "recovery-resume",
        "--source", source,
        "--destination", destination,
        "--mapfile", mapfile,
        "--logfile", logfile,
        "--tool", tool,
        "--phase", phase,
        "--profile", profile,
    ]
    if max_retries >= 0:
        cmd += ["--max-retries", str(max_retries)]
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
            cmd += [flag, str(value)]
    return _run_helper_cmd(cmd, log=log)


def recovery_stop_via_helper(
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Gracefully stop running recovery (SIGINT -> wait -> SIGKILL) via pkexec helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "recovery-stop"]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def recovery_status_via_helper(
    *,
    session_id: Optional[str] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Check if recovery process is running via pkexec helper.

    session_id — идентичность сессии, возвращённая recovery-start:
    helper сверяет дескриптор с ней и на чужую сессию отвечает
    ``session_changed`` вместо потребления её результата.  Без неё
    ожидание фиксируется дескриптором первого чтения (то же правило
    внутри одного запроса)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "recovery-status"]
    if session_id:
        cmd += ["--session", session_id]
    return _run_helper_cmd(cmd, timeout=10, log=log)


def recovery_process_check_via_helper(
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Read-only recovery liveness probe via pkexec helper.

    Unlike recovery_status_via_helper this never consumes a recorded
    exit_code and never mutates the session file.  Returns
    {ok, running, confirmed, pid?} — confirmed=False means the process
    vanished without a recorded result (unconfirmed termination).
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "recovery-process-check"]
    return _run_helper_cmd(cmd, timeout=15, log=log)


def selftest_via_helper(
    device: str,
    test_type: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Start a SMART self-test via pkexec helper (non-destructive).

    test_type must be one of: short, long, conveyance.
    Returns {ok, stdout, stderr, returncode} or {error}.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = [
        "pkexec", str(helper), "smartctl-selftest",
        "--device", device,
        "--type", test_type,
    ]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS, log=log)


def selftest_abort_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Abort a running SMART self-test via pkexec helper.

    Returns {ok, stdout, stderr} or {error}.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = ["pkexec", str(helper), "smartctl-selftest-abort", "--device", device]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def selftest_status_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Poll SMART self-test progress via pkexec helper.

    Returns {ok, running, percent_remaining, last_result, stdout} or {error}.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = ["pkexec", str(helper), "smartctl-selftest-status", "--device", device]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def check_mount_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Check if *device* or its partitions are mounted, via pkexec helper.

    Returns dict with keys:
      - ``mounted`` (bool): True if any partition is mounted
      - ``mount_points`` (list[dict]): list of {device, mountpoint}
      - ``error`` (str): present on failure
    """
    log = logger_in or logger

    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}

    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}

    cmd = ["pkexec", str(helper), "check-mounted", "--device", device]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=PKEXEC_AUTH_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"error": "helper_timeout", "device": device}
    except Exception as exc:
        log.error("Failed to execute pkexec helper (check-mounted)", exc_info=exc)
        return {"error": "helper_exec_failed", "device": device, "details": str(exc)}

    if proc.returncode != 0:
        return {
            "error": "helper_nonzero",
            "device": device,
            "code": proc.returncode,
            "stderr": (proc.stderr or "").strip(),
        }

    try:
        payload = json.loads(proc.stdout)
    except Exception as exc:
        log.error("Failed to parse helper output (check-mounted)", exc_info=exc)
        return {"error": "helper_json_parse_failed", "device": device}

    if payload.get("ok") is True:
        return {
            "mounted": payload.get("mounted", False),
            "mount_points": payload.get("mount_points", []),
        }

    return {"error": payload.get("error", "helper_failed"), "device": device}


def power_get_state_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Read current HDD power-management state via helper (hdparm -B query)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "power-get-state", "--device", device]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS, log=log)


def power_set_apm_via_helper(
    device: str,
    level: int,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Set HDD APM level via helper (`hdparm -B`)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = [
        "pkexec", str(helper), "set-apm",
        "--device", device,
        "--level", str(int(level)),
    ]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS, log=log)


def power_set_spindown_via_helper(
    device: str,
    timeout_raw: int,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Set HDD spindown timeout via helper (`hdparm -S`)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = [
        "pkexec", str(helper), "set-spindown",
        "--device", device,
        "--timeout", str(int(timeout_raw)),
    ]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS, log=log)


def power_force_standby_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Force immediate HDD standby via helper (`hdparm -y`)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "force-standby", "--device", device]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS, log=log)


def sg_reset_via_helper(device: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "sg-reset", "--device", device]
    return _run_helper_cmd(cmd, timeout=130, log=log)


def nvme_reset_via_helper(device: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "nvme-reset", "--device", device]
    return _run_helper_cmd(cmd, timeout=130, log=log)


def pcie_flr_via_helper(bdf: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "bdf": bdf}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "bdf": bdf, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "pcie-flr", "--bdf", bdf]
    return _run_helper_cmd(cmd, timeout=60, log=log)


def sata_soft_plug_via_helper(host: str, target: Optional[str] = None, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "host": host}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "host": host, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "sata-soft-plug", "--host", host]
    if target:
        cmd += ["--target", target]
    return _run_helper_cmd(cmd, timeout=60, log=log)


def sg_logs_via_helper(device: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "sg-logs", "--device", device]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def nvme_error_log_via_helper(device: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "nvme-error-log", "--device", device]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def reader_probe_via_helper(device: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    # 4 вызова sg_* по 15 с + повтор unit-attention + чтение + диалог pkexec.
    cmd = ["pkexec", str(helper), "reader-probe", "--device", device]
    return _run_helper_cmd(cmd, timeout=180, log=log)


def reader_bypass_via_helper(device: str, size: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Обойти ошибку ридера «чужой номер ответа»; size — секторы из media_state."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "reader-bypass", "--device", device, "--size", size]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 120, log=log)


def fstrim_via_helper(mountpoint: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Run fstrim -v on *mountpoint* via pkexec helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "mountpoint": mountpoint}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "mountpoint": mountpoint, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "fstrim", "--target", mountpoint]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 120, log=log)


def fstrim_timer_enable_via_helper(*, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Enable weekly fstrim.timer (systemctl enable --now) via pkexec helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = ["pkexec", str(helper), "fstrim-timer-enable"]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 30, log=log)


def _fstrim_timer_cmd(args: list, helper_path: Optional[str], logger_in: Optional[logging.Logger]) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    return _run_helper_cmd(["pkexec", str(helper), *args], timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 30, log=log)


def fstrim_timer_disable_via_helper(*, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Disable fstrim.timer via pkexec helper."""
    return _fstrim_timer_cmd(["fstrim-timer-disable"], helper_path, logger_in)


def fstrim_timer_schedule_via_helper(period: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Set fstrim.timer frequency: daily|weekly|monthly|default (remove override)."""
    return _fstrim_timer_cmd(["fstrim-timer-schedule", "--period", period], helper_path, logger_in)


def _drivedb_timer_cmd(args: list, helper_path: Optional[str], logger_in: Optional[logging.Logger]) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    return _run_helper_cmd(["pkexec", str(helper), *args], timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 30, log=log)


def drivedb_timer_enable_via_helper(*, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Enable weekly diskmanager-drivedb-update.timer via pkexec helper."""
    return _drivedb_timer_cmd(["drivedb-timer-enable"], helper_path, logger_in)


def drivedb_timer_disable_via_helper(*, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Disable diskmanager-drivedb-update.timer via pkexec helper."""
    return _drivedb_timer_cmd(["drivedb-timer-disable"], helper_path, logger_in)


DRIVEDB_TIMER_UNIT = "diskmanager-drivedb-update.timer"
DRIVEDB_TIMER_PROPS = "LoadState,UnitFileState,LastTriggerUSec,NextElapseUSecRealtime"

_DRIVEDB_STATUS_EMPTY: Dict[str, Any] = {
    "installed": None, "enabled": None,
    "load_state": "", "unit_file_state": "",
    "last_trigger": "", "next_elapse": "",
}


def _parse_drivedb_show(stdout: str, ok: bool) -> Dict[str, Any]:
    """Parse `systemctl show -p` output for the drivedb timer.

    Mirror of the helper's _drivedb_timer_props (kept identical by the
    parity test): n/a -> "", installed/enabled are None (unknown) when the
    query failed or LoadState came back empty — never a confident False.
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
        installed: Optional[bool] = False
        enabled: Optional[bool] = False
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


def drivedb_timer_status_via_helper(*, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Drivedb timer status: direct unprivileged `systemctl show` — NOT pkexec.

    Read-only property queries need no root (precedent:
    components._timer_active runs `systemctl is-active` directly). The polkit
    action is auth_admin, so routing a status read through the helper would
    force a password prompt on every Settings open. The helper still exposes
    the allowlisted `drivedb-timer-status` subcommand for privileged callers;
    this wrapper returns the same payload shape (ok/installed/enabled/
    last_trigger/next_elapse). `helper_path` is accepted for signature
    uniformity and ignored.

    Response contract: `ok` means "the query ran cleanly" (systemctl
    answered and LoadState was usable) — it is NOT "the timer is fine".
    `installed`/`enabled` are tri-state: True / False / None(unknown —
    failed query). Consumers must check `installed is not None` rather than
    `ok` alone; a missing unit reports ok=True + installed=False, while a
    failed query reports ok=False + installed=None.
    """
    log = logger_in or logger
    if not shutil.which("systemctl"):
        return {"error": "systemctl_not_found", "ok": False,
                **_DRIVEDB_STATUS_EMPTY}
    try:
        proc = subprocess.run(
            ["systemctl", "show", "-p", DRIVEDB_TIMER_PROPS, DRIVEDB_TIMER_UNIT],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except subprocess.TimeoutExpired:
        log.error("systemctl show %s timed out", DRIVEDB_TIMER_UNIT)
        return {"error": "systemctl_timeout", "ok": False,
                **_DRIVEDB_STATUS_EMPTY}
    except Exception as exc:
        log.error("systemctl show %s failed: %s", DRIVEDB_TIMER_UNIT, exc)
        return {"error": "systemctl_exec_failed", "details": str(exc),
                "ok": False, **_DRIVEDB_STATUS_EMPTY}
    payload = _parse_drivedb_show(proc.stdout or "", proc.returncode == 0)
    payload.update({"returncode": proc.returncode,
                    "stderr": (proc.stderr or "").strip()[:1024]})
    # rc=0 with an empty LoadState means systemd returned nothing usable —
    # report failure instead of a confident "not installed".
    payload["ok"] = proc.returncode == 0 and payload["installed"] is not None
    return payload


# ------------------------------------------------------- smartd schedule (W5.4)

SMARTD_UNIT = "smartd"
SMARTD_CONF_PATH = Path("/etc/smartd.conf")
SMARTD_BLOCK_BEGIN = "# BEGIN diskmanager"
SMARTD_BLOCK_END = "# END diskmanager"
_SMARTD_UNIT_PROPS = "LoadState,ActiveState,UnitFileState"

_SMARTD_STATUS_EMPTY: Dict[str, Any] = {
    "configured": None, "schedule": "",
    "load_state": "", "active_state": "", "unit_file_state": "",
    "unit_installed": None, "active": None,
}


def _smartd_schedule_cmd(args: list, helper_path: Optional[str], logger_in: Optional[logging.Logger]) -> Dict[str, Any]:
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    return _run_helper_cmd(["pkexec", str(helper), *args], timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 30, log=log)


def smartd_schedule_set_via_helper(*, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Install the diskmanager scheduled-self-tests block into
    /etc/smartd.conf and reload smartd via pkexec helper."""
    return _smartd_schedule_cmd(["smartd-schedule-set"], helper_path, logger_in)


def smartd_schedule_disable_via_helper(*, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Remove the diskmanager block from /etc/smartd.conf and reload smartd."""
    return _smartd_schedule_cmd(["smartd-schedule-disable"], helper_path, logger_in)


def _smartd_conf_schedule(text: str) -> tuple:
    """Mirror of the helper's _smartd_conf_schedule (kept identical by the
    parity test): (configured, schedule) from the managed marker block;
    (None, "") on a corrupt unterminated block.  The LAST -s is reported —
    that is the one smartd applies."""
    try:
        _, removed = _smartd_remove_block(text or "")
    except ValueError:
        return None, ""
    if not removed:
        return False, ""
    matches = re.findall(r"(?:^|\s)-s\s+(\S+)", "".join(removed))
    return True, (matches[-1] if matches else "")


def _smartd_remove_block(text: str) -> tuple:
    """Mirror of the helper's _smartd_remove_block."""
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


def _parse_smartd_show(stdout: str, ok: bool) -> Dict[str, Any]:
    """Mirror of the helper's _smartd_unit_props."""
    props: Dict[str, str] = {}
    for line in (stdout or "").splitlines():
        key, sep, value = line.partition("=")
        if sep:
            props[key.strip()] = value.strip()
    load_state = props.get("LoadState", "")
    active_state = props.get("ActiveState", "")
    if load_state == "not-found":
        unit_installed: Optional[bool] = False
        active: Optional[bool] = False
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


def smartd_schedule_status_via_helper(*, conf_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Smartd schedule status: direct UNPRIVILEGED read of /etc/smartd.conf
    plus `systemctl show` — NOT pkexec (same reasoning as
    drivedb_timer_status_via_helper: a status read must not force a
    password prompt; smartd.conf is world-readable and `systemctl show`
    needs no root).  The helper still exposes `smartd-schedule-status` for
    privileged callers; this returns the same payload shape.

    `configured` = the diskmanager marker block is present (feature on);
    `unit_installed`/`active` describe the smartd unit and are tri-state
    True/False/None(unknown).  `conf_path` override exists for tests.
    """
    log = logger_in or logger
    conf = Path(conf_path) if conf_path else SMARTD_CONF_PATH
    try:
        text = conf.read_text(encoding="utf-8") if conf.is_file() else ""
    except OSError as exc:
        return {"ok": False, "error": "read_failed", "details": str(exc),
                **_SMARTD_STATUS_EMPTY}
    configured, schedule = _smartd_conf_schedule(text)
    if configured is None:
        return {"ok": False, "error": "block_unterminated",
                **_SMARTD_STATUS_EMPTY}
    if not shutil.which("systemctl"):
        return {"error": "systemctl_not_found", "ok": False,
                **_SMARTD_STATUS_EMPTY,
                "configured": configured, "schedule": schedule}
    try:
        proc = subprocess.run(
            ["systemctl", "show", "-p", _SMARTD_UNIT_PROPS, SMARTD_UNIT],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except subprocess.TimeoutExpired:
        log.error("systemctl show %s timed out", SMARTD_UNIT)
        return {"error": "systemctl_timeout", "ok": False,
                **_SMARTD_STATUS_EMPTY,
                "configured": configured, "schedule": schedule}
    except Exception as exc:
        log.error("systemctl show %s failed: %s", SMARTD_UNIT, exc)
        return {"error": "systemctl_exec_failed", "details": str(exc),
                "ok": False, **_SMARTD_STATUS_EMPTY,
                "configured": configured, "schedule": schedule}
    payload = _parse_smartd_show(proc.stdout or "", proc.returncode == 0)
    payload.update({"configured": configured, "schedule": schedule,
                    "returncode": proc.returncode,
                    "stderr": (proc.stderr or "").strip()[:1024]})
    payload["ok"] = proc.returncode == 0 and payload["unit_installed"] is not None
    return payload


def ata_host_reset_via_helper(host: str, *, helper_path: Optional[str] = None, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Reset ATA host via sysfs host_reset and scan."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "host": host}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "host": host, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "ata-host-reset", "--host", host]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def fs_detect_via_helper(
    target: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Detect filesystem type and mounted status via pkexec helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "target": target}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "target": target, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "fs-detect", "--target", target]
    return _run_helper_cmd(cmd, timeout=60, log=log)


def fsck_ext_via_helper(
    partition: str,
    *,
    readonly: bool = True,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run e2fsck via helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "partition": partition}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "partition": partition, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "fsck-ext", "--partition", partition]
    if readonly:
        cmd.append("--readonly")
    wait = PKEXEC_AUTH_TIMEOUT_SECONDS + (1800 if readonly else FS_WRITE_REPAIR_TIMEOUT_S)
    return _run_helper_cmd(cmd, timeout=wait, log=log)


def fsck_xfs_via_helper(
    partition: str,
    *,
    readonly: bool = True,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run xfs_repair via helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "partition": partition}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "partition": partition, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "fsck-xfs", "--partition", partition]
    if readonly:
        cmd.append("--readonly")
    wait = PKEXEC_AUTH_TIMEOUT_SECONDS + (1800 if readonly else FS_WRITE_REPAIR_TIMEOUT_S)
    return _run_helper_cmd(cmd, timeout=wait, log=log)


def fsck_btrfs_via_helper(
    partition: str,
    *,
    readonly: bool = True,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run btrfs check via helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "partition": partition}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "partition": partition, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "fsck-btrfs", "--partition", partition]
    if readonly:
        cmd.append("--readonly")
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 1800, log=log)


def fsck_ntfs_via_helper(
    partition: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run ntfsfix via helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "partition": partition}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "partition": partition, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "fsck-ntfs", "--partition", partition]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + FS_WRITE_REPAIR_TIMEOUT_S, log=log)


def testdisk_run_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run testdisk scan/list helper command."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = ["pkexec", str(helper), "testdisk-run", "--device", device]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 1800, log=log)


def photorec_run_via_helper(
    device: str,
    output_dir: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run photorec helper command."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = [
        "pkexec",
        str(helper),
        "photorec-run",
        "--device",
        device,
        "--output-dir",
        output_dir,
    ]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 7200, log=log)


def surface_validate_via_helper(
    device: str,
    mapfile: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Run read-only HDD surface validation via helper."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = [
        "pkexec",
        str(helper),
        "surface-validate",
        "--device",
        device,
        "--mapfile",
        mapfile,
    ]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 7200, log=log)


def surface_scan_start_via_helper(
    device: str,
    serial: str,
    *,
    start_lba: Optional[int] = None,
    media_state: Optional[str] = None,
    media_mark: Optional[str] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Start detached timed read-only surface scan via helper.

    start_lba — продолжить прерванный прогон с указанного LBA (helper
    выровняет вниз до границы блока и проверит meta файла результата).

    media_state/media_mark — метки носителя, снятые при открытии: helper
    отказывает с media_changed, если под именем уже другая карта.

    Returns {ok, pid, file} or {error}.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = [
        "pkexec",
        str(helper),
        "surface-scan-start",
        "--device",
        device,
        "--serial",
        serial,
    ]
    if start_lba is not None:
        cmd += ["--start-lba", str(int(start_lba))]
    if media_state is not None:
        cmd += ["--media-state", str(media_state)]
    if media_mark is not None:
        cmd += ["--media-mark", str(media_mark)]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS, log=log)


def surface_scan_status_via_helper(
    device: Optional[str] = None,
    serial: Optional[str] = None,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Check whether a surface scan is running. Returns {ok, running, file?,
    last_status?}. device+serial привязывают last_status к этому диску."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "surface-scan-status"]
    if device:
        cmd += ["--device", device]
    if serial:
        cmd += ["--serial", str(serial)]
    return _run_helper_cmd(cmd, timeout=15, log=log)


def surface_scan_stop_via_helper(
    *,
    expected_pid: Optional[int] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Stop the running surface scan (SIGTERM to the worker process group).

    expected_pid — pid сессии, которую видел пользователь: если за время
    pkexec-авторизации сессия сменилась, helper отказывается, не трогая
    чужой прогон.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "surface-scan-stop"]
    if expected_pid is not None:
        cmd += ["--expect-pid", str(expected_pid)]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def sector_remap_via_helper(
    device: str,
    serial: str,
    lba: int,
    *,
    no_backup_ack: bool = False,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Remap the physical-sector group covering `lba` via helper (hdparm).

    Returns {ok, results: [{lba, action}], all_ok} or {error}.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = [
        "pkexec",
        str(helper),
        "sector-remap",
        "--device",
        device,
        "--serial",
        serial,
        "--lba",
        str(lba),
    ]
    if no_backup_ack:
        cmd.append("--no-backup-ack")
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 300, log=log)


def disk_erase_popen(device: str, serial: str, size: int, *,
                     media_state: Optional[str] = None,
                     media_mark: Optional[str] = None,
                     helper_path: Optional[str] = None):
    """Запустить стирание диска: Popen или {"error"}.

    stdout — прогресс строками JSON, закрытие stdin останавливает стирание.
    Без тайм-аута: на большом диске это часы.
    """
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "disk-erase", "--device", device,
           "--serial", serial, "--size", str(size)]
    if media_state is not None:
        cmd += ["--media-state", str(media_state)]
    if media_mark is not None:
        cmd += ["--media-mark", str(media_mark)]
    if not _op_mode_allows(cmd, "disk-erase"):
        return _op_mode_blocked("disk-erase", device, {})
    _audit.event("helper_cmd", device=device, result="started",
                 data={"action": "disk-erase"})
    try:
        return subprocess.Popen(cmd, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    except OSError as exc:
        return {"error": "helper_exec_failed", "details": str(exc)}


def badblocks_start_via_helper(
    device: str,
    serial: str,
    *,
    media_state: Optional[str] = None,
    media_mark: Optional[str] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Start detached non-destructive badblocks run via helper.

    media_state/media_mark — метки носителя, снятые при открытии: helper
    отказывает с media_changed, если под именем уже другая карта.

    Returns {ok, pid, out_file} or {error}.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "device": device}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "device": device, "helper": str(helper)}
    cmd = [
        "pkexec",
        str(helper),
        "badblocks-start",
        "--device",
        device,
        "--serial",
        serial,
    ]
    if media_state is not None:
        cmd += ["--media-state", str(media_state)]
    if media_mark is not None:
        cmd += ["--media-mark", str(media_mark)]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS, log=log)


def badblocks_status_via_helper(
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Check whether a badblocks run is active. Returns {ok, running, ...}.

    The status file is user-readable (surface dir 0755/0644), so polling does
    NOT need pkexec — a pkexec call per poll would trigger an auth prompt
    every few seconds under auth_admin. Try the helper unprivileged first;
    fall back to pkexec when the direct read is impossible.
    """
    log = logger_in or logger
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    try:
        proc = subprocess.run(
            [sys.executable, str(helper), "badblocks-status"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        payload = json.loads(proc.stdout or "")
        if isinstance(payload, dict) and "ok" in payload:
            return payload
    except Exception as _exc:
        logger.debug("badblocks_status_via_helper: %s", _exc)
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    cmd = ["pkexec", str(helper), "badblocks-status"]
    return _run_helper_cmd(cmd, timeout=15, log=log)


def badblocks_stop_via_helper(
    expect_pid: Optional[int] = None,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Stop the running badblocks test (SIGTERM to the worker process group).

    `expect_pid` — pid нашего запуска: helper откажет (stale_session),
    если текущая сессия принадлежит другому прогону — так ошибочный stop
    не убьёт чужую проверку.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "badblocks-stop"]
    if expect_pid is not None:
        cmd += ["--expect-pid", str(expect_pid)]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def badblocks_clear_via_helper(
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Discard a stuck badblocks status + un-imported .out (explicit loss)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found"}
    cmd = ["pkexec", str(helper), "badblocks-clear"]
    return _run_helper_cmd(cmd, timeout=30, log=log)


def lba_to_file_via_helper(
    partition: str,
    lba: int,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Read-only: map 512-byte LBA on `partition` to file paths.

    Returns {ok, fs, files: [{lba, path}] | None} — files=None means the FS
    is unsupported (xfs/btrfs/…): UI shows «не удалось определить».
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found", "partition": partition}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "partition": partition, "helper": str(helper)}
    cmd = [
        "pkexec",
        str(helper),
        "lba-to-file",
        "--partition",
        partition,
        "--lba",
        str(lba),
    ]
    return _run_helper_cmd(cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 120, log=log)


def ata_error_scan_via_helper(
    device: Optional[str] = None,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Scan kernel log for ATA/link errors via pkexec helper.

    Returns {ok, source, count, errors[], ata, device_errors[]} or {error}.
    """
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = ["pkexec", str(helper), "ata-error-scan"]
    if device:
        cmd += ["--device", device]
    return _run_helper_cmd(
        cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 60, log=log)


def queue_depth_set_via_helper(
    device: str,
    depth: int,
    *,
    expected_diskseq: Optional[str] = None,
    expected_serial: Optional[str] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Cap NCQ queue_depth (reversible). depth 1..32, clamped.

    expected_diskseq/expected_serial — идентичность подключения,
    снятая UI до авторизации: helper сверяет её прямо перед записью,
    иначе замена диска в окне pkexec получила бы нашу глубину."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    depth = max(1, min(32, int(depth)))
    cmd = [
        "pkexec", str(helper), "queue-depth-set",
        "--device", device, "--depth", str(depth),
    ]
    if expected_diskseq:
        cmd += ["--expect-diskseq", str(expected_diskseq)]
    if expected_serial:
        cmd += ["--expect-serial", str(expected_serial)]
    return _run_helper_cmd(
        cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 30, log=log)


def seek_scan_via_helper(
    device: str,
    pattern: str,
    count: int = 200,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Patterned seek latency (butterfly/random), read-only."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    if pattern not in ("butterfly", "random"):
        return {"error": "invalid_pattern", "pattern": pattern}
    count = max(10, min(2000, int(count)))
    cmd = [
        "pkexec", str(helper), "seek-scan",
        "--device", device, "--pattern", pattern, "--count", str(count),
    ]
    return _run_helper_cmd(
        cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 120, log=log)


def speed_graph_via_helper(
    device: str,
    *,
    on_point: Optional[Callable[[Dict[str, Any]], None]] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Read speed at 188 points across the whole disk, read-only.

    on_point gets {"point": [offset, mbps], "count", "size"} as each point is
    measured, from another thread; an older helper sends none."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}

    def on_line(line: str) -> bool:
        try:
            data = json.loads(line)
        except ValueError:
            return False
        if not isinstance(data, dict) or "point" not in data:
            return False
        if on_point is not None:
            on_point(data)
        return True

    # Сам замер helper ограничивает 180 с; запас — на зависшее чтение.
    return _run_helper_cmd(
        ["pkexec", str(helper), "speed-graph", "--device", device],
        timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 300, log=log, on_line=on_line)


def aam_get_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Query AAM level via hdparm -M (read-only)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = ["pkexec", str(helper), "aam-get", "--device", device]
    return _run_helper_cmd(
        cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 30, log=log)


def aam_set_via_helper(
    device: str,
    level: int,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Set AAM level via hdparm -M (0=off, 128=quietest, 254=fastest)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    level = int(level)
    if not (level == 0 or 128 <= level <= 254):
        return {"error": "invalid_level", "level": level}
    cmd = [
        "pkexec", str(helper), "aam-set",
        "--device", device, "--level", str(level),
    ]
    return _run_helper_cmd(
        cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 30, log=log)


def drive_areas_info_via_helper(
    device: str,
    *,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """HPA/DCO + ATA security status (read-only hdparm -N/--dco-identify/-I)."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = ["pkexec", str(helper), "drive-areas-info", "--device", device]
    return _run_helper_cmd(
        cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + 60, log=log)


def refresh_run_via_helper(
    device: str,
    serial: str,
    *,
    threshold_ms: float = 150.0,
    max_blocks: int = 500,
    no_backup_ack: bool = False,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Rewrite slow blocks with their own data (Victoria-refresh analog).

    Гарды в helper'е: serial+USB+mount-lock; здесь — только clamp.
    Бюджет: ~3с на блок (запись и перечитка) плюс полторы минуты."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    threshold_ms = max(20.0, min(5000.0, float(threshold_ms)))
    max_blocks = max(1, min(2000, int(max_blocks)))
    cmd = [
        "pkexec", str(helper), "refresh-run",
        "--device", device, "--serial", str(serial),
        "--threshold-ms", str(threshold_ms),
        "--max-blocks", str(max_blocks),
    ]
    # Привязка отложенного стопа к ЭТОМУ прогону: helper пишет токен в
    # session-маркер; refresh-stop с несовпадающим токеном отказывает —
    # задержанная по pkexec-авторизации команда не убьёт чужой refresh.
    run_token = secrets.token_hex(8)
    cmd += ["--run-token", run_token]
    if no_backup_ack:
        cmd.append("--no-backup-ack")
    budget = 90 + max_blocks * 3
    return _run_helper_cmd_supervised(
        cmd, timeout=PKEXEC_AUTH_TIMEOUT_SECONDS + budget,
        stop_cmd=["pkexec", str(helper), "refresh-stop",
                  "--expect-token", run_token], log=log)


def refresh_stop_via_helper(
    device: str,
    *,
    expect_pid: Optional[int] = None,
    helper_path: Optional[str] = None,
    logger_in: Optional[logging.Logger] = None,
) -> Dict[str, Any]:
    """Мягкая остановка refresh-run: SIGTERM → прерывание между блоками,
    fsync и штатное освобождение op-lock."""
    log = logger_in or logger
    if not shutil.which("pkexec"):
        return {"error": "pkexec_not_found"}
    helper = _resolve_helper_path(helper_path)
    if not helper.exists():
        return {"error": "helper_not_found", "helper": str(helper)}
    cmd = ["pkexec", str(helper), "refresh-stop"]
    if expect_pid is not None:
        cmd += ["--expect-pid", str(expect_pid)]
    return _run_helper_cmd(cmd, timeout=30, log=log)
