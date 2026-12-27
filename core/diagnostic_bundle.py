"""core/diagnostic_bundle.py — Diagnostic Bundle Export (TODO 13.3).

Assembles a portable diagnostic archive (ZIP) containing:
  - manifest.json       — export metadata, app version, timestamp
  - device_snapshot.json — current DeviceSnapshot (SMART, health, model…)
  - smart_history.json  — last N SMART snapshots from HistoryStore
  - prognosis_history.json — last N prognosis audit records from HistoryStore
  - prognosis_result.json  — latest prognosis output (if provided)

Design invariants:
  - No privileged I/O. Reads only from in-memory objects and Persistent History Store (TODO 13.1).
  - Deterministic: same inputs → same archive content (sorted keys).
  - Thread-safe: all SQLite reads go through HistoryStore's own lock.
  - No external dependencies beyond stdlib (zipfile, json, datetime).
  - Falls back gracefully if optional data is absent.
  - Users attach it to public issues: serials, host and user names are hidden (redact).
"""

from __future__ import annotations

import io
import json
import logging
import os
import re
import zipfile
from datetime import datetime, timezone
from typing import Any, Optional

logger = logging.getLogger(__name__)

from core.version import APP_VERSION as _APP_VERSION
_SMART_HISTORY_LIMIT = 50
_PROGNOSIS_HISTORY_LIMIT = 30


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _snap_to_dict(snap) -> dict:
    """Convert DeviceSnapshot to a plain dict for JSON serialisation."""
    if snap is None:
        return {}
    if hasattr(snap, "_asdict"):
        return snap._asdict()
    if hasattr(snap, "__dict__"):
        raw = snap.__dict__
    else:
        raw = {}
    # Flatten SmartAttribute objects inside the 'attributes' list
    result: dict[str, Any] = {}
    for k, v in raw.items():
        if k == "attributes" and isinstance(v, dict):
            attrs = []
            for attr_id, attr in v.items():
                entry = {"id": int(attr_id)}
                if hasattr(attr, "__dict__"):
                    entry.update(attr.__dict__)
                elif isinstance(attr, dict):
                    entry.update(attr)
                attrs.append(entry)
            result[k] = attrs
        elif isinstance(v, (str, int, float, bool, type(None))):
            result[k] = v
        elif isinstance(v, (list, dict)):
            result[k] = v
        else:
            result[k] = str(v)
    return result


class DiagnosticBundle:
    """Assembles and writes the diagnostic ZIP bundle."""

    def __init__(
        self,
        device_path: str,
        *,
        snap=None,               # DeviceSnapshot | None
        history_store=None,      # HistoryStore | None
        prognosis_result: Optional[dict] = None,
        app_version: str = _APP_VERSION,
    ) -> None:
        self._device_path = device_path
        self._snap = snap
        self._history_store = history_store
        self._prognosis_result = prognosis_result
        self._app_version = app_version

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def build(self) -> bytes:
        """Assemble and return the ZIP archive as raw bytes."""
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            self._write_manifest(zf)
            self._write_device_snapshot(zf)
            self._write_smart_history(zf)
            self._write_prognosis_history(zf)
            self._write_prognosis_result(zf)
            self._write_fault_reports(zf)
            self._write_telemetry(zf)
            self._write_system_info(zf)
            self._write_readme(zf)
        return buf.getvalue()

    def save(self, path: str) -> None:
        """Write the ZIP archive to *path* on disk."""
        data = self.build()
        with open(path, "wb") as fh:
            fh.write(data)
        logger.info("Diagnostic bundle saved: %s (%d bytes)", path, len(data))

    def _serials(self) -> tuple:
        return (getattr(self._snap, "serial", ""),)

    def _json(self, obj: Any) -> str:
        return _to_json(redact(json.loads(_to_json(obj)), self._serials()))

    # ------------------------------------------------------------------
    # Section writers
    # ------------------------------------------------------------------

    def _write_manifest(self, zf: zipfile.ZipFile) -> None:
        manifest = {
            "export_timestamp": _now_iso(),
            "app_version": self._app_version,
            "device_path": self._device_path,
            "sections": [
                "manifest.json",
                "device_snapshot.json",
                "smart_history.json",
                "prognosis_history.json",
                "prognosis_result.json",
                "fault_reports.json",
                "telemetry.json",
                "system_info.json",
                "README.txt",
            ],
        }
        zf.writestr("manifest.json", self._json(manifest))

    def _write_device_snapshot(self, zf: zipfile.ZipFile) -> None:
        data = _snap_to_dict(self._snap)
        zf.writestr("device_snapshot.json", self._json(data))

    def _write_smart_history(self, zf: zipfile.ZipFile) -> None:
        rows: list[dict] = []
        if self._history_store is not None:
            try:
                rows = self._history_store.snapshot_history(
                    self._device_path, limit=_SMART_HISTORY_LIMIT
                )
            except Exception:
                logger.exception("DiagnosticBundle: failed to read smart history")
        zf.writestr("smart_history.json", self._json(rows))

    def _write_prognosis_history(self, zf: zipfile.ZipFile) -> None:
        rows: list[dict] = []
        if self._history_store is not None:
            try:
                rows = self._history_store.prognosis_history(
                    self._device_path, limit=_PROGNOSIS_HISTORY_LIMIT
                )
            except Exception:
                logger.exception("DiagnosticBundle: failed to read prognosis history")
        zf.writestr("prognosis_history.json", self._json(rows))

    def _write_prognosis_result(self, zf: zipfile.ZipFile) -> None:
        data = self._prognosis_result or {}
        # structured_factors may contain PrognosisFactor dataclass instances
        data = _sanitise(data)
        zf.writestr("prognosis_result.json", self._json(data))

    def _write_fault_reports(self, zf: zipfile.ZipFile) -> None:
        """Write hardware fault reports from prognosis history data.
        
        Note: Fault reports are derived from prognosis history by filtering
        for Critical/High risk entries. This provides a focused view
        of hardware issues without requiring a separate data source.
        """
        reports: list[dict] = []
        if self._history_store is not None:
            try:
                # Get prognosis history data (reuse from _write_prognosis_history)
                reports = self._history_store.prognosis_history(
                    self._device_path, limit=_PROGNOSIS_HISTORY_LIMIT
                )
                # Filter only records with fault indicators
                reports = [r for r in reports if r.get("risk") in ["Critical", "High"]]
            except Exception:
                logger.exception("DiagnosticBundle: failed to read fault reports")
        zf.writestr("fault_reports.json", self._json(reports))

    def _write_telemetry(self, zf: zipfile.ZipFile) -> None:
        """Write telemetry data if available."""
        from pathlib import Path
        telemetry = {}
        try:
            # Try to read last telemetry file
            telemetry_file = Path.home() / ".local/share/diskmanager/telemetry_last.json"
            if telemetry_file.exists():
                with open(telemetry_file, "r", encoding="utf-8") as f:
                    telemetry = json.load(f)
        except Exception:
            logger.exception("DiagnosticBundle: failed to read telemetry")
        zf.writestr("telemetry.json", self._json(telemetry))

    def _write_system_info(self, zf: zipfile.ZipFile) -> None:
        """Write basic system information."""
        system_info = {
            "platform": "unknown",
            "architecture": "unknown",
            "python_version": "unknown",
            "cpu_count": 0,
            "memory_total": 0,
            "disk_total": {},
            "fallback_used": False,
        }
        
        try:
            import platform
            system_info["platform"] = platform.platform()
            system_info["architecture"] = platform.architecture()[0]
            system_info["python_version"] = platform.python_version()
        except Exception:
            logger.exception("DiagnosticBundle: failed to get platform info")
        
        try:
            # Try to get CPU and memory info with psutil fallback
            try:
                import psutil
                system_info["cpu_count"] = psutil.cpu_count()
                system_info["memory_total"] = psutil.virtual_memory().total
            except ImportError:
                # Fallback without psutil
                import os
                system_info["cpu_count"] = os.cpu_count() or 0
                system_info["fallback_used"] = True
                logger.info("psutil not available, using fallback for system info")
        except Exception:
            logger.exception("DiagnosticBundle: failed to get CPU/memory info")
        
        # Add disk info for the target device
        try:
            if self._device_path:
                # Try psutil first
                try:
                    import psutil
                    disk_usage = psutil.disk_usage(self._device_path)
                    system_info["disk_total"][self._device_path] = {
                        "total": disk_usage.total,
                        "used": disk_usage.used,
                        "free": disk_usage.free,
                    }
                except ImportError:
                    # Fallback without psutil
                    system_info["fallback_used"] = True
                    system_info["disk_total"][self._device_path] = {
                        "total": 0,
                        "used": 0,
                        "free": 0,
                        "note": "psutil not available for disk usage"
                    }
                except Exception as e:
                    logger.exception("DiagnosticBundle: failed to get disk usage: %s", e)
                    system_info["disk_total"][self._device_path] = {
                        "total": 0,
                        "used": 0,
                        "free": 0,
                        "error": str(e)
                    }
        except Exception:
            logger.exception("DiagnosticBundle: failed to get disk info")
        
        zf.writestr("system_info.json", self._json(system_info))

    def _write_readme(self, zf: zipfile.ZipFile) -> None:
        """Write README.txt with bundle description."""
        readme = f"""DiskManager Diagnostic Bundle
Generated: {_now_iso()}
Device: {self._device_path}
App Version: {self._app_version}

This archive contains diagnostic information about the storage device:
- manifest.json: Bundle metadata and file list
- device_snapshot.json: Current SMART and device snapshot
- smart_history.json: Historical SMART data from HistoryStore
- prognosis_history.json: Historical prognosis assessments
- prognosis_result.json: Latest prognosis computation result
- fault_reports.json: Hardware fault reports and critical events
- telemetry.json: System telemetry data
- system_info.json: Basic system information

For support and analysis, please provide this complete archive to the support team.
"""
        zf.writestr("README.txt", redact(readme, self._serials()).encode("utf-8"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

HIDDEN = "[hidden]"
_ID_KEYS = frozenset({"serial", "serial_number", "wwn", "hostname", "host_id"})
_NOT_SERIALS = frozenset({"unknown", "none", "null", "n/a", "not available"})


def redact(obj: Any, serials=()) -> Any:
    """Hide what identifies the owner in JSON-like data meant for publishing.

    Values of _ID_KEYS are replaced; serials found there (and passed in
    ``serials``) are also cut out of every other string, e.g. error messages
    and /dev/disk/by-id paths. User names are cut out of home and mount paths.
    """
    found: set = set(serials)

    def collect(o: Any) -> None:
        if isinstance(o, dict):
            for k, v in o.items():
                if (str(k).lower() in ("serial", "serial_number")
                        and isinstance(v, str)):
                    found.add(v)
                collect(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                collect(v)

    collect(obj)
    # «0», «N/A», «000000» из текста не вырезаем: это не номер, испортят остальное.
    known = sorted({v.strip() for v in found if isinstance(v, str)
                    and len(set(v.strip())) > 1
                    and v.strip().lower() not in _NOT_SERIALS},
                   key=len, reverse=True)
    # Короткий номер — только целым словом, иначе заденет чужие числа.
    parts = [re.escape(v) if len(v) >= 6
             else r"(?<![A-Za-z0-9])" + re.escape(v) + r"(?![A-Za-z0-9])"
             for v in known]
    serial_re = re.compile("|".join(parts)) if parts else None
    # Имя домашнего каталога может быть с пробелом — берём настоящее целиком.
    user_re = re.compile(r"(/home/|/run/media/|/media/)(?:%s(?=/|$)|[^/\s\"']+)"
                         % re.escape(os.path.basename(os.path.expanduser("~"))))

    def clean(o: Any) -> Any:
        if isinstance(o, dict):
            return {clean(k): (HIDDEN if v and str(k).lower() in _ID_KEYS
                               else clean(v)) for k, v in o.items()}
        if isinstance(o, (list, tuple)):
            return [clean(v) for v in o]
        if isinstance(o, str):
            if serial_re:
                o = serial_re.sub(HIDDEN, o)
            return user_re.sub(r"\1" + HIDDEN, o)
        return o

    return clean(obj)


def _to_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True,
                      default=_json_default)


def _json_default(obj: Any) -> Any:
    if hasattr(obj, "__dict__"):
        return obj.__dict__
    return str(obj)


def _sanitise(obj: Any) -> Any:
    """Recursively convert non-JSON-serialisable objects to plain dicts/strings."""
    if isinstance(obj, dict):
        return {k: _sanitise(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitise(v) for v in obj]
    if isinstance(obj, (str, int, float, bool, type(None))):
        return obj
    if hasattr(obj, "__dict__"):
        return _sanitise(obj.__dict__)
    return str(obj)


# ---------------------------------------------------------------------------
# Convenience factory
# ---------------------------------------------------------------------------

def build_bundle(
    device_path: str,
    *,
    snap=None,
    history_store=None,
    prognosis_result: Optional[dict] = None,
    app_version: str = _APP_VERSION,
) -> bytes:
    """One-liner: assemble and return bundle bytes."""
    return DiagnosticBundle(
        device_path,
        snap=snap,
        history_store=history_store,
        prognosis_result=prognosis_result,
        app_version=app_version,
    ).build()
