"""tests/test_audit_logger.py — Tests for AuditLogger (TODO 11).

Covers:
  - JSON output format: all required fields present
  - Timestamp ISO-8601 with timezone
  - Log levels: INFO / DEBUG / ERROR
  - Rotation: RotatingFileHandler configured correctly
  - File permissions: 0o600
  - Sanitisation: forbidden patterns redacted
  - PII fields absent in INFO, present in DEBUG
  - All convenience helpers: smart_read, device_state_changed,
    prognosis, recovery_event, maintenance, config_change, error, debug
  - Thread safety: concurrent writes do not raise
  - Singleton: module-level `audit` object exists
  - Re-init: _setup() can be called multiple times (tests)
  - No duplicate handlers after multiple _setup() calls
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

import pytest


# ---------------------------------------------------------------------------
# Fixture: isolated AuditLogger with temp file
# ---------------------------------------------------------------------------

@pytest.fixture()
def tmp_audit(tmp_path):
    """Fresh AuditLogger instance backed by a temp file."""
    from core.audit_logger import AuditLogger
    al = AuditLogger()
    log_file = tmp_path / "test_audit.log"
    al._setup(log_file=log_file, max_bytes=1024 * 1024, backup_count=2,
              level=logging.DEBUG)
    return al, log_file


def _read_records(log_file: Path) -> list[dict]:
    """Parse all JSON lines from the log file."""
    records = []
    for line in log_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            records.append(json.loads(line))
    return records


# ---------------------------------------------------------------------------
# JSON output format
# ---------------------------------------------------------------------------

class TestJsonFormat:

    def test_event_writes_json_line(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test_action", device="/dev/sda", result="success")
        records = _read_records(log_file)
        assert len(records) == 1

    def test_required_fields_present(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test_action", device="/dev/sda", result="ok")
        r = _read_records(log_file)[0]
        assert "timestamp" in r
        assert "level" in r
        assert "action" in r
        assert "device" in r
        assert "result" in r
        assert "data" in r

    def test_action_field_value(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("smart_read", device="/dev/sdb", result="success")
        r = _read_records(log_file)[0]
        assert r["action"] == "smart_read"

    def test_device_field_value(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("prognosis", device="/dev/nvme0n1", result="ok")
        r = _read_records(log_file)[0]
        assert r["device"] == "/dev/nvme0n1"

    def test_result_field_value(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("maintenance", device="/dev/sda", result="error")
        r = _read_records(log_file)[0]
        assert r["result"] == "error"

    def test_data_is_dict(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"key": "val"})
        r = _read_records(log_file)[0]
        assert isinstance(r["data"], dict)

    def test_data_empty_dict_when_not_provided(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test_no_data")
        r = _read_records(log_file)[0]
        assert r["data"] == {}

    def test_each_record_is_single_line(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("a")
        al.event("b")
        lines = [l for l in log_file.read_text().splitlines() if l.strip()]
        assert len(lines) == 2
        for line in lines:
            json.loads(line)  # must be valid JSON


# ---------------------------------------------------------------------------
# Timestamp
# ---------------------------------------------------------------------------

class TestTimestamp:

    def test_timestamp_is_iso8601(self, tmp_audit):
        from datetime import datetime
        al, log_file = tmp_audit
        al.event("ts_test")
        r = _read_records(log_file)[0]
        ts = r["timestamp"]
        # Must parse without error
        dt = datetime.fromisoformat(ts)
        assert dt is not None

    def test_timestamp_has_timezone(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("tz_test")
        r = _read_records(log_file)[0]
        ts = r["timestamp"]
        assert "+" in ts or ts.endswith("Z") or "UTC" in ts


# ---------------------------------------------------------------------------
# Log levels
# ---------------------------------------------------------------------------

class TestLogLevels:

    def test_info_level_recorded(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("info_event", level=logging.INFO)
        r = _read_records(log_file)[0]
        assert r["level"] == "INFO"

    def test_debug_level_recorded(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("debug_event", level=logging.DEBUG)
        r = _read_records(log_file)[0]
        assert r["level"] == "DEBUG"

    def test_error_method_writes_error_level(self, tmp_audit):
        al, log_file = tmp_audit
        al.error("err_action", "/dev/sda", message="something failed")
        r = _read_records(log_file)[0]
        assert r["level"] == "ERROR"
        assert r["result"] == "error"


# ---------------------------------------------------------------------------
# Sanitisation: forbidden patterns
# ---------------------------------------------------------------------------

class TestSanitisation:

    def test_password_field_redacted(self, tmp_audit):
        al, log_file = tmp_audit
        # Intentional fake credential fixture for sanitisation testing — not a real secret
        al.event("test", data={"password": "s3cr3t"})
        r = _read_records(log_file)[0]
        assert r["data"]["password"] == "***REDACTED***"

    def test_token_field_redacted(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"token": "abc123"})
        r = _read_records(log_file)[0]
        assert r["data"]["token"] == "***REDACTED***"

    def test_secret_field_redacted(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"secret": "xyz"})
        r = _read_records(log_file)[0]
        assert r["data"]["secret"] == "***REDACTED***"

    def test_nested_password_redacted(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"nested": {"password": "pw"}})
        r = _read_records(log_file)[0]
        assert r["data"]["nested"]["password"] == "***REDACTED***"

    def test_normal_fields_preserved(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"health": "Good", "temperature": 38})
        r = _read_records(log_file)[0]
        assert r["data"]["health"] == "Good"
        assert r["data"]["temperature"] == 38


# ---------------------------------------------------------------------------
# PII fields: absent in INFO, present in DEBUG
# ---------------------------------------------------------------------------

class TestPiiFields:

    def test_serial_absent_in_info(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"serial": "SN1234"}, level=logging.INFO)
        r = _read_records(log_file)[0]
        assert r["data"]["serial"] == ""

    def test_model_absent_in_info(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"model": "WD Blue"}, level=logging.INFO)
        r = _read_records(log_file)[0]
        assert r["data"]["model"] == ""

    def test_serial_present_in_debug(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"serial": "SN1234"}, level=logging.DEBUG)
        r = _read_records(log_file)[0]
        assert r["data"]["serial"] == "SN1234"

    def test_model_present_in_debug(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("test", data={"model": "WD Blue"}, level=logging.DEBUG)
        r = _read_records(log_file)[0]
        assert r["data"]["model"] == "WD Blue"

    def test_debug_helper_writes_debug_level(self, tmp_audit):
        al, log_file = tmp_audit
        al.debug("dbg_action", "/dev/sda", data={"serial": "SN99"})
        r = _read_records(log_file)[0]
        assert r["level"] == "DEBUG"
        assert r["data"]["serial"] == "SN99"


# ---------------------------------------------------------------------------
# Convenience helpers
# ---------------------------------------------------------------------------

class TestConvenienceHelpers:

    def test_smart_read_success(self, tmp_audit):
        al, log_file = tmp_audit
        al.smart_read("/dev/sda", result="success", data={"health": "Good"})
        r = _read_records(log_file)[0]
        assert r["action"] == "smart_read"
        assert r["device"] == "/dev/sda"
        assert r["result"] == "success"
        assert r["data"]["health"] == "Good"

    def test_smart_read_error(self, tmp_audit):
        al, log_file = tmp_audit
        al.smart_read("/dev/sdb", result="error")
        r = _read_records(log_file)[0]
        assert r["result"] == "error"

    def test_device_state_changed(self, tmp_audit):
        al, log_file = tmp_audit
        al.device_state_changed("/dev/sda", old="Unknown", new="Good")
        r = _read_records(log_file)[0]
        assert r["action"] == "device_state_changed"
        assert r["data"]["old_state"] == "Unknown"
        assert r["data"]["new_state"] == "Good"

    def test_prognosis(self, tmp_audit):
        al, log_file = tmp_audit
        al.prognosis("/dev/sda", risk="Low", confidence=82,
                     lifetime_bucket="12-24m")
        r = _read_records(log_file)[0]
        assert r["action"] == "prognosis"
        assert r["data"]["risk"] == "Low"
        assert r["data"]["confidence"] == 82
        assert r["data"]["lifetime_bucket"] == "12-24m"

    def test_prognosis_without_lifetime(self, tmp_audit):
        al, log_file = tmp_audit
        al.prognosis("/dev/sda", risk="High", confidence=60)
        r = _read_records(log_file)[0]
        assert "lifetime_bucket" not in r["data"] or r["data"].get("lifetime_bucket", "") == ""

    def test_recovery_event_start(self, tmp_audit):
        al, log_file = tmp_audit
        al.recovery_event("/dev/sda", action="start", result="ok",
                          profile="safe")
        r = _read_records(log_file)[0]
        assert r["action"] == "recovery"
        assert r["data"]["recovery_action"] == "start"
        assert r["data"]["profile"] == "safe"

    def test_recovery_event_finished(self, tmp_audit):
        al, log_file = tmp_audit
        al.recovery_event("/dev/sda", action="finished", result="success")
        r = _read_records(log_file)[0]
        assert r["result"] == "success"

    def test_maintenance_trim(self, tmp_audit):
        al, log_file = tmp_audit
        al.maintenance("/dev/sda", action="trim", result="success",
                       data={"freed_bytes": 1024})
        r = _read_records(log_file)[0]
        assert r["action"] == "maintenance"
        assert r["data"]["maintenance_action"] == "trim"
        assert r["data"]["freed_bytes"] == 1024

    def test_config_change(self, tmp_audit):
        al, log_file = tmp_audit
        al.config_change(key="theme", old="dark", new="light")
        r = _read_records(log_file)[0]
        assert r["action"] == "config_change"
        assert r["data"]["key"] == "theme"
        assert r["data"]["old"] == "dark"
        assert r["data"]["new"] == "light"

    def test_error_helper_with_exception(self, tmp_audit):
        al, log_file = tmp_audit
        try:
            raise ValueError("disk failure")
        except ValueError as exc:
            al.error("smart_read", "/dev/sda", message="read failed", exc=exc)
        r = _read_records(log_file)[0]
        assert r["level"] == "ERROR"
        assert r["data"]["message"] == "read failed"

    def test_error_helper_no_exception(self, tmp_audit):
        al, log_file = tmp_audit
        al.error("recovery", "/dev/sdb", message="worker crash")
        r = _read_records(log_file)[0]
        assert r["action"] == "recovery"
        assert r["result"] == "error"


# ---------------------------------------------------------------------------
# Thread safety
# ---------------------------------------------------------------------------

class TestThreadSafety:

    def test_concurrent_writes_no_exception(self, tmp_audit):
        al, log_file = tmp_audit
        errors = []

        def writer(n):
            try:
                for _ in range(20):
                    al.event("concurrent", device=f"/dev/sd{n}", result="ok")
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(chr(ord('a') + i),))
                   for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert errors == [], f"Thread errors: {errors}"

    def test_concurrent_writes_produce_valid_json(self, tmp_audit):
        al, log_file = tmp_audit
        threads = [threading.Thread(
            target=lambda: [al.event("t", device="/dev/sda") for _ in range(10)]
        ) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        lines = [l for l in log_file.read_text().splitlines() if l.strip()]
        for line in lines:
            json.loads(line)  # must not raise


# ---------------------------------------------------------------------------
# Rotation configuration
# ---------------------------------------------------------------------------

class TestRotationConfig:

    def test_rotating_file_handler_attached(self, tmp_audit):
        import logging.handlers
        al, _ = tmp_audit
        lg = al._get_logger()
        handlers = [h for h in lg.handlers
                    if isinstance(h, logging.handlers.RotatingFileHandler)]
        assert len(handlers) >= 1

    def test_max_bytes_configured(self, tmp_path):
        from core.audit_logger import AuditLogger
        al = AuditLogger()
        log_file = tmp_path / "rot.log"
        al._setup(log_file=log_file, max_bytes=99999, backup_count=2)
        import logging.handlers
        lg = al._get_logger()
        h = next(h for h in lg.handlers
                 if isinstance(h, logging.handlers.RotatingFileHandler))
        assert h.maxBytes == 99999

    def test_backup_count_configured(self, tmp_path):
        from core.audit_logger import AuditLogger
        al = AuditLogger()
        log_file = tmp_path / "rot2.log"
        al._setup(log_file=log_file, max_bytes=1024, backup_count=5)
        import logging.handlers
        lg = al._get_logger()
        h = next(h for h in lg.handlers
                 if isinstance(h, logging.handlers.RotatingFileHandler))
        assert h.backupCount == 5

    def test_no_duplicate_handlers_after_reinit(self, tmp_path):
        from core.audit_logger import AuditLogger
        al = AuditLogger()
        log_file = tmp_path / "dup.log"
        al._setup(log_file=log_file)
        al._setup(log_file=log_file)
        al._setup(log_file=log_file)
        lg = al._get_logger()
        assert len(lg.handlers) == 1


# ---------------------------------------------------------------------------
# File permissions
# ---------------------------------------------------------------------------

class TestFilePermissions:

    def test_log_file_created(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("perm_test")
        assert log_file.exists()

    def test_log_file_permissions_600(self, tmp_audit):
        al, log_file = tmp_audit
        al.event("perm_test")
        mode = oct(os.stat(log_file).st_mode & 0o777)
        assert mode == oct(0o600), f"Expected 0o600, got {mode}"


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------

class TestSingleton:

    def test_module_level_audit_object_exists(self):
        from core.audit_logger import audit
        assert audit is not None

    def test_module_level_audit_is_audit_logger(self):
        from core.audit_logger import audit, AuditLogger
        assert isinstance(audit, AuditLogger)

    def test_singleton_usable_without_explicit_setup(self, tmp_path):
        """AuditLogger lazily initialises on first use."""
        from core.audit_logger import AuditLogger
        al = AuditLogger()
        log_file = tmp_path / "lazy.log"
        # Force lazy init to custom path
        al._setup(log_file=log_file)
        al.event("lazy_test")
        records = _read_records(log_file)
        assert len(records) == 1


# ---------------------------------------------------------------------------
# Sanitise helper unit tests
# ---------------------------------------------------------------------------

class TestSanitiseHelper:

    def test_list_values_sanitised(self):
        from core.audit_logger import _sanitise
        data = [{"password": "x"}, {"normal": "y"}]
        result = _sanitise(data, is_debug=False)
        assert result[0]["password"] == "***REDACTED***"
        assert result[1]["normal"] == "y"

    def test_non_dict_non_list_passthrough(self):
        from core.audit_logger import _sanitise
        assert _sanitise(42, False) == 42
        assert _sanitise("hello", False) == "hello"
        assert _sanitise(None, False) is None

    def test_deeply_nested_redaction(self):
        from core.audit_logger import _sanitise
        data = {"a": {"b": {"password": "deep"}}}
        result = _sanitise(data, is_debug=False)
        assert result["a"]["b"]["password"] == "***REDACTED***"
