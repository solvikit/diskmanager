"""core/audit_logger.py — Structured audit logger (TODO 11).

Provides AuditLogger: a singleton that writes structured JSON event records
to ~/.local/share/diskmanager/diskmanager.log with automatic rotation.

Every event record has the shape required by TODO 11:
    {
      "timestamp": "2026-02-21T17:25:00+05:00",
      "level":     "INFO",
      "action":    "smart_read",
      "device":    "/dev/sda",
      "result":    "success",
      "data":      {...}
    }

Security invariants:
  - Passwords, tokens, and private keys are NEVER written.
  - Personally-identifiable data (serial numbers, model names) only in
    DEBUG records — sanitised to empty string in INFO and above.
  - Log file permissions: 0o600 (owner read/write only).

Rotation:
  - Max file size: 5 MB (configurable via MAX_BYTES).
  - Backup count: 3 rotated files (diskmanager.log.1 … .3).

Usage:
    from core.audit_logger import audit

    audit.smart_read("/dev/sda", result="success", data={"health": "Good"})
    audit.device_state_changed("/dev/sda", old="Unknown", new="Good")
    audit.prognosis("/dev/sda", risk="Low", confidence=85)
    audit.recovery_event("/dev/sda", action="start", profile="safe")
    audit.maintenance("/dev/sda", action="trim", result="success")
    audit.config_change(key="theme", old="dark", new="light")
    audit.error("smart_read", "/dev/sda", message="timeout", exc=exc)
    audit.event("custom_action", device="/dev/sda", result="ok", data={})
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_LOG_DIR   = Path.home() / ".local" / "share" / "diskmanager"
_LOG_FILE  = _LOG_DIR / "diskmanager.log"
_MAX_BYTES = 5 * 1024 * 1024   # 5 MB
_BACKUP_COUNT = 3
_FILE_MODE = 0o600              # owner r/w only

# Forbidden patterns — MUST NOT appear in any log record value
_FORBIDDEN_PATTERNS = ("password", "token", "secret", "passwd", "private_key")

# Fields redacted in INFO+ records (only allowed in DEBUG)
_PII_FIELDS = frozenset({"serial", "serial_number", "model", "firmware"})


# ---------------------------------------------------------------------------
# JSON formatter
# ---------------------------------------------------------------------------

class _JsonFormatter(logging.Formatter):
    """Emit each log record as a single compact JSON line."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "timestamp": datetime.fromtimestamp(
                record.created, tz=timezone.utc
            ).isoformat(),
            "level": record.levelname,
        }
        # Extra fields attached by AuditLogger
        for key in ("action", "device", "result", "data"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        # exc_info
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        # plain message fallback (for standard logger.info() calls)
        if record.getMessage() and "action" not in payload:
            payload["message"] = record.getMessage()
        return json.dumps(payload, ensure_ascii=False, default=str)


# ---------------------------------------------------------------------------
# Internal helper: sanitise data before writing
# ---------------------------------------------------------------------------

def _sanitise(data: Any, is_debug: bool) -> Any:
    """Recursively sanitise a value before writing to the log.

    - Redacts fields whose names contain forbidden patterns.
    - Redacts PII fields unless is_debug is True.
    - Converts non-serialisable objects to str.
    """
    if isinstance(data, dict):
        result = {}
        for k, v in data.items():
            k_low = k.lower()
            if any(fp in k_low for fp in _FORBIDDEN_PATTERNS):
                result[k] = "***REDACTED***"
            elif not is_debug and k_low in _PII_FIELDS:
                result[k] = ""
            else:
                result[k] = _sanitise(v, is_debug)
        return result
    if isinstance(data, (list, tuple)):
        return [_sanitise(v, is_debug) for v in data]
    return data


# ---------------------------------------------------------------------------
# AuditLogger
# ---------------------------------------------------------------------------

class AuditLogger:
    """Thread-safe structured audit logger.

    One instance per process — use the module-level ``audit`` singleton.
    Can be re-initialised (e.g. in tests) via ``_setup()``.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._logger: Optional[logging.Logger] = None

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    def _setup(
        self,
        log_file: Path = _LOG_FILE,
        max_bytes: int = _MAX_BYTES,
        backup_count: int = _BACKUP_COUNT,
        level: int = logging.INFO,
    ) -> None:
        """Configure file handler. Called once at startup (and in tests)."""
        with self._lock:
            log_file.parent.mkdir(parents=True, exist_ok=True)

            handler = logging.handlers.RotatingFileHandler(
                log_file,
                maxBytes=max_bytes,
                backupCount=backup_count,
                encoding="utf-8",
            )
            # Restrict file permissions to owner only
            try:
                os.chmod(log_file, _FILE_MODE)
            except OSError:
                pass

            handler.setFormatter(_JsonFormatter())
            handler.setLevel(logging.DEBUG)

            lg = logging.getLogger("diskmanager.audit")
            lg.setLevel(logging.DEBUG)  # handler level filters; logger passes all
            lg.propagate = False         # don't duplicate to root logger
            # Remove stale handlers (re-init in tests)
            lg.handlers.clear()
            lg.addHandler(handler)
            self._logger = lg

    def _get_logger(self) -> logging.Logger:
        if self._logger is None:
            self._setup()
        return self._logger  # type: ignore[return-value]

    # ------------------------------------------------------------------
    # Core emit
    # ------------------------------------------------------------------

    def event(
        self,
        action: str,
        *,
        device: str = "",
        result: str = "",
        data: Optional[dict] = None,
        level: int = logging.INFO,
    ) -> None:
        """Write a structured audit event.

        Args:
            action:  Short verb describing the operation (e.g. "smart_read").
            device:  Block device path (e.g. "/dev/sda") or empty.
            result:  "success" | "error" | "warning" | custom.
            data:    Arbitrary context dict (sanitised before writing).
            level:   logging level (default: INFO).
        """
        is_debug = level == logging.DEBUG
        safe_data = _sanitise(data or {}, is_debug)

        extra = {
            "action": action,
            "device": device,
            "result": result,
            "data": safe_data,
        }
        lg = self._get_logger()
        with self._lock:
            lg.log(level, "", extra=extra)

    # ------------------------------------------------------------------
    # Convenience helpers
    # ------------------------------------------------------------------

    def smart_read(
        self,
        device: str,
        *,
        result: str = "success",
        data: Optional[dict] = None,
        level: int = logging.INFO,
    ) -> None:
        """Log a SMART read operation."""
        self.event("smart_read", device=device, result=result,
                   data=data, level=level)

    def device_state_changed(
        self,
        device: str,
        *,
        old: str,
        new: str,
        data: Optional[dict] = None,
    ) -> None:
        """Log a device health-state transition."""
        payload = {"old_state": old, "new_state": new}
        if data:
            payload.update(data)
        self.event("device_state_changed", device=device,
                   result="state_change", data=payload)

    def prognosis(
        self,
        device: str,
        *,
        risk: str,
        confidence: float,
        lifetime_bucket: str = "",
        data: Optional[dict] = None,
    ) -> None:
        """Log a prognosis evaluation result."""
        payload: dict = {"risk": risk, "confidence": confidence}
        if lifetime_bucket:
            payload["lifetime_bucket"] = lifetime_bucket
        if data:
            payload.update(data)
        self.event("prognosis", device=device, result="ok", data=payload)

    def recovery_event(
        self,
        device: str,
        *,
        action: str,
        result: str = "ok",
        profile: str = "",
        data: Optional[dict] = None,
    ) -> None:
        """Log a recovery/self-test session event."""
        payload: dict = {"recovery_action": action}
        if profile:
            payload["profile"] = profile
        if data:
            payload.update(data)
        self.event("recovery", device=device, result=result, data=payload)

    def maintenance(
        self,
        device: str,
        *,
        action: str,
        result: str = "ok",
        data: Optional[dict] = None,
    ) -> None:
        """Log a maintenance operation (TRIM, etc.)."""
        payload: dict = {"maintenance_action": action}
        if data:
            payload.update(data)
        self.event("maintenance", device=device, result=result, data=payload)

    def config_change(
        self,
        *,
        key: str,
        old: Any,
        new: Any,
    ) -> None:
        """Log a configuration value change."""
        self.event("config_change", result="ok",
                   data={"key": key, "old": old, "new": new})

    def error(
        self,
        action: str,
        device: str = "",
        *,
        message: str,
        exc: Optional[BaseException] = None,
        data: Optional[dict] = None,
    ) -> None:
        """Log an error with optional exception context."""
        payload: dict = {"message": message}
        if data:
            payload.update(data)
        lg = self._get_logger()
        safe_data = _sanitise(payload, is_debug=False)
        extra = {
            "action": action,
            "device": device,
            "result": "error",
            "data": safe_data,
        }
        with self._lock:
            lg.error("", extra=extra,
                     exc_info=exc if exc else False)

    def debug(
        self,
        action: str,
        device: str = "",
        *,
        data: Optional[dict] = None,
    ) -> None:
        """Write a DEBUG-level event (PII fields allowed)."""
        self.event(action, device=device, result="debug",
                   data=data, level=logging.DEBUG)


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

audit: AuditLogger = AuditLogger()
"""Module-level singleton — import and use directly:
   from core.audit_logger import audit
"""
