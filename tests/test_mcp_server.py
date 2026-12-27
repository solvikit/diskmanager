"""tests/test_mcp_server.py — Contract & integration tests for MCP server (TODO 10.7).

Covers:
  - Response envelope: meta, ok, data/error fields
  - Stable error codes contract
  - Schema version stability
  - Tool dispatch: known/unknown tools
  - Device path validation
  - get_attached_disks: structure
  - get_smart_telemetry: valid/invalid/error paths
  - get_hardware_diagnostics: cooldown enforcement
  - get_prognosis: HistoryStore integration
  - stdio JSON-RPC loop: parse, dispatch, output
  - handle_request: audit logging
  - _CooldownTracker: timing
"""

from __future__ import annotations

import io
import json
import time
from unittest.mock import MagicMock, patch

import pytest


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _mcp_switch_on(monkeypatch):
    # Выключатель «Доступ ИИ» по умолчанию выключен — эти тесты проверяют работу сервера
    monkeypatch.setattr("core.mcp_server._mcp_enabled", lambda: True)
    # История по серийнику: в тестах диск не меняется — используем path-фолбэк
    monkeypatch.setattr("core.mcp_server._disk_serial", lambda _p: "")


def _req(tool: str, **kwargs) -> dict:
    return {"tool": tool, "arguments": kwargs}


def _handle(tool: str, **kwargs):
    from core.mcp_server import handle_request
    return handle_request(_req(tool, **kwargs))


def _assert_envelope(resp: dict) -> None:
    assert "ok" in resp
    assert "meta" in resp
    meta = resp["meta"]
    assert "mcp_api_version" in meta
    assert "diskmanager_version" in meta
    assert "schema_version" in meta


def _assert_ok(resp: dict) -> None:
    _assert_envelope(resp)
    assert resp["ok"] is True
    assert "data" in resp


def _assert_err(resp: dict, code: str = None) -> None:
    _assert_envelope(resp)
    assert resp["ok"] is False
    assert "error" in resp
    err = resp["error"]
    assert "code" in err
    assert "message" in err
    assert "retryable" in err
    if code:
        assert err["code"] == code


# ---------------------------------------------------------------------------
# Meta envelope contract
# ---------------------------------------------------------------------------

class TestMetaEnvelope:

    def test_ok_has_meta(self):
        from core.mcp_server import _ok, MCP_API_VERSION, SCHEMA_VERSION
        resp = _ok({"x": 1})
        assert resp["meta"]["mcp_api_version"] == MCP_API_VERSION
        assert resp["meta"]["schema_version"] == SCHEMA_VERSION

    def test_err_has_meta(self):
        from core.mcp_server import _err
        resp = _err("internal_error", "test")
        assert "meta" in resp
        assert resp["ok"] is False

    def test_meta_version_strings(self):
        from core.mcp_server import MCP_API_VERSION, SCHEMA_VERSION, DISKMANAGER_VERSION
        assert isinstance(MCP_API_VERSION, str)
        assert isinstance(SCHEMA_VERSION, str)
        assert isinstance(DISKMANAGER_VERSION, str)
        assert "." in MCP_API_VERSION  # e.g. "1.0"

    def test_unknown_tool_has_envelope(self):
        resp = _handle("nonexistent_tool_xyz")
        _assert_envelope(resp)

    def test_retryable_field_in_error(self):
        from core.mcp_server import _err
        r = _err("helper_timeout", "timed out", retryable=True)
        assert r["error"]["retryable"] is True
        r2 = _err("invalid_device_path", "bad path", retryable=False)
        assert r2["error"]["retryable"] is False


# ---------------------------------------------------------------------------
# Stable error codes contract
# ---------------------------------------------------------------------------

class TestErrorCodes:

    def test_all_stable_error_codes_exported(self):
        import core.mcp_server as m
        # Collect all exported ERR_* constant values
        exported_values = {
            v for k, v in vars(m).items()
            if k.startswith("ERR_") and isinstance(v, str)
        }
        required = {
            "invalid_device_path", "device_not_found", "helper_not_found",
            "pkexec_not_found", "helper_auth_denied", "helper_auth_cancelled",
            "helper_timeout", "smartctl_failed", "hardware_diag_cooldown",
            "hardware_diag_timeout", "internal_error", "unknown_tool",
            "missing_argument",
        }
        missing = required - exported_values
        assert not missing, f"Missing error code constants: {missing}"

    def test_unknown_tool_returns_correct_code(self):
        resp = _handle("this_tool_does_not_exist")
        _assert_err(resp, "unknown_tool")

    def test_invalid_device_path_empty_string(self):
        from core.mcp_server import _validate_device_path, ERR_INVALID_DEVICE_PATH
        assert _validate_device_path("") == ERR_INVALID_DEVICE_PATH

    def test_invalid_device_path_no_dev_prefix(self):
        from core.mcp_server import _validate_device_path, ERR_INVALID_DEVICE_PATH
        assert _validate_device_path("sda") == ERR_INVALID_DEVICE_PATH

    def test_invalid_device_path_traversal(self):
        from core.mcp_server import _validate_device_path, ERR_INVALID_DEVICE_PATH
        assert _validate_device_path("/dev/../etc/passwd") == ERR_INVALID_DEVICE_PATH

    def test_valid_device_paths_pass(self):
        from core.mcp_server import _validate_device_path
        for valid in ("/dev/sda", "/dev/sdb", "/dev/nvme0n1", "/dev/hda"):
            assert _validate_device_path(valid) is None


# ---------------------------------------------------------------------------
# Tool: get_attached_disks
# ---------------------------------------------------------------------------

class TestGetAttachedDisks:

    def test_returns_ok_structure(self):
        lsblk_out = json.dumps({
            "blockdevices": [
                {"name": "sda", "type": "disk", "model": "WD Blue",
                 "serial": "ABC123", "rota": "1", "tran": "sata", "size": "500G"},
                {"name": "nvme0n1", "type": "disk", "model": "Samsung 970",
                 "serial": "XYZ", "rota": "0", "tran": "nvme", "size": "1T"},
            ]
        })
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = lsblk_out
        with patch("subprocess.run", return_value=mock_result):
            resp = _handle("get_attached_disks")
        _assert_ok(resp)
        disks = resp["data"]["disks"]
        assert isinstance(disks, list)
        assert len(disks) == 2

    def test_disk_fields_present(self):
        lsblk_out = json.dumps({
            "blockdevices": [
                {"name": "sda", "type": "disk", "model": "WD",
                 "serial": "SN1", "rota": "1", "tran": "sata", "size": "1T"}
            ]
        })
        mock_result = MagicMock()
        mock_result.returncode = 0
        mock_result.stdout = lsblk_out
        with patch("subprocess.run", return_value=mock_result):
            resp = _handle("get_attached_disks")
        disk = resp["data"]["disks"][0]
        for field in ("device_path", "model", "serial", "device_type",
                      "transport", "health_status"):
            assert field in disk, f"Missing field: {field}"

    def test_hdd_device_type(self):
        lsblk_out = json.dumps({"blockdevices": [
            {"name": "sda", "type": "disk", "model": "", "serial": "",
             "rota": "1", "tran": "sata", "size": "1T"}
        ]})
        mock_result = MagicMock(returncode=0, stdout=lsblk_out)
        with patch("subprocess.run", return_value=mock_result):
            resp = _handle("get_attached_disks")
        assert resp["data"]["disks"][0]["device_type"] == "HDD"

    def test_ssd_device_type(self):
        lsblk_out = json.dumps({"blockdevices": [
            {"name": "sdb", "type": "disk", "model": "", "serial": "",
             "rota": "0", "tran": "sata", "size": "500G"}
        ]})
        mock_result = MagicMock(returncode=0, stdout=lsblk_out)
        with patch("subprocess.run", return_value=mock_result):
            resp = _handle("get_attached_disks")
        assert resp["data"]["disks"][0]["device_type"] == "SSD"

    def test_nvme_device_type(self):
        lsblk_out = json.dumps({"blockdevices": [
            {"name": "nvme0n1", "type": "disk", "model": "", "serial": "",
             "rota": "0", "tran": "nvme", "size": "1T"}
        ]})
        mock_result = MagicMock(returncode=0, stdout=lsblk_out)
        with patch("subprocess.run", return_value=mock_result):
            resp = _handle("get_attached_disks")
        assert resp["data"]["disks"][0]["device_type"] == "NVMe"

    def test_lsblk_failure_fallback(self):
        """When lsblk fails, should fall back to /proc/partitions."""
        mock_result = MagicMock(returncode=1, stdout="")
        with patch("subprocess.run", return_value=mock_result):
            with patch("builtins.open",
                       return_value=io.StringIO("major minor  #blocks  name\n"
                                                "   8        0  488386584 sda\n")):
                resp = _handle("get_attached_disks")
        _assert_envelope(resp)  # at least envelope is present


# ---------------------------------------------------------------------------
# Tool: get_smart_telemetry
# ---------------------------------------------------------------------------

class TestGetSmartTelemetry:

    def test_missing_device_path_returns_error(self):
        resp = _handle("get_smart_telemetry")
        _assert_err(resp, "invalid_device_path")

    def test_invalid_path_returns_error(self):
        resp = _handle("get_smart_telemetry", device_path="../../etc/passwd")
        _assert_err(resp, "invalid_device_path")

    def test_helper_returns_empty_dict_returns_device_not_found(self):
        with patch("core.privileged_helper.read_smart_via_helper", return_value={}):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_err(resp, "device_not_found")

    def test_helper_returns_none_returns_device_not_found(self):
        with patch("core.privileged_helper.read_smart_via_helper", return_value=None):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_err(resp, "device_not_found")

    def test_helper_error_pkexec_not_found(self):
        with patch("core.privileged_helper.read_smart_via_helper",
                   return_value={"error": "pkexec_not_found"}):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_err(resp, "pkexec_not_found")

    def test_helper_error_timeout(self):
        with patch("core.privileged_helper.read_smart_via_helper",
                   return_value={"error": "timeout exceeded"}):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_err(resp, "helper_timeout")

    def test_helper_exception_returns_internal_error(self):
        with patch("core.privileged_helper.read_smart_via_helper",
                   side_effect=RuntimeError("crash")):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_err(resp, "internal_error")

    def test_successful_smart_response_structure(self):
        smart_raw = {
            "smart_status": {"passed": True},
            "device": {"name": "WDC WD10", "type": "HDD"},
            "serial_number": "SN999",
            "firmware_version": "01.01",
            "temperature": {"current": 38},
            "ata_smart_attributes": {"table": [
                {"id": 9, "name": "Power_On_Hours",
                 "value": 200, "worst": 200, "thresh": 0,
                 "raw": {"value": 12345}, "when_failed": ""}
            ]},
        }
        with patch("core.privileged_helper.read_smart_via_helper",
                   return_value=smart_raw):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_ok(resp)
        data = resp["data"]
        assert "device_path" in data
        assert "health_status" in data
        assert "health_status_raw" in data
        assert "temperature_c" in data
        assert "attributes" in data
        assert isinstance(data["attributes"], list)

    def test_sick_disk_is_red_with_attributes(self):
        """passed=true, но 300 нестабильных секторов: ИИ видит то же, что окно."""
        smart_raw = {
            "smart_status": {"passed": True}, "model_name": "TEST",
            "device": {"name": "/dev/sda", "type": "sat", "protocol": "ATA"},
            "serial_number": "SICK1",
            "ata_smart_attributes": {"table": [
                {"id": 197, "name": "Current_Pending_Sector",
                 "value": 1, "worst": 1, "thresh": 0,
                 "raw": {"value": 300, "string": "300"}, "when_failed": ""}
            ]},
        }
        with patch("core.privileged_helper.read_smart_via_helper",
                   return_value=smart_raw):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_ok(resp)
        assert resp["data"]["health_status"] == "red"
        assert resp["data"]["model"] == "TEST"
        assert [(a["id"], a["raw"]) for a in resp["data"]["attributes"]] == [(197, 300)]

    def test_parse_failure_is_error_not_green(self):
        with patch("core.privileged_helper.read_smart_via_helper",
                   return_value={"smart_status": {"passed": True}}), \
             patch("core.device_state_store.DeviceStateStore.snapshot_from_smart_dict",
                   side_effect=RuntimeError("crash")):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        _assert_err(resp, "internal_error")

    def test_health_status_mapped_to_colour(self):
        smart_raw = {
            "smart_status": {"passed": True},
            "device": {"name": "WDC", "type": "HDD"},
            "serial_number": "", "firmware_version": "",
            "temperature": {}, "ata_smart_attributes": {"table": []},
        }
        with patch("core.privileged_helper.read_smart_via_helper",
                   return_value=smart_raw):
            resp = _handle("get_smart_telemetry", device_path="/dev/sda")
        # health_status in response must be one of the MCP colour values
        assert resp["data"]["health_status"] in ("green", "yellow", "red", "unknown")


# ---------------------------------------------------------------------------
# Tool: get_hardware_diagnostics
# ---------------------------------------------------------------------------

class TestGetHardwareDiagnostics:

    def _reset_cooldown(self):
        from core.mcp_server import _hw_cooldown
        _hw_cooldown._last.clear()

    def test_invalid_path_returns_error(self):
        resp = _handle("get_hardware_diagnostics", device_path="")
        _assert_err(resp, "invalid_device_path")

    def test_returns_ok_with_expected_fields(self):
        self._reset_cooldown()
        with patch("subprocess.run",
                   return_value=MagicMock(returncode=0, stdout="", stderr="")):
            with patch("core.privileged_helper.sg_logs_via_helper",
                       return_value={"ok": True}):
                resp = _handle("get_hardware_diagnostics", device_path="/dev/sda")
        _assert_ok(resp)
        data = resp["data"]
        assert "device_path" in data
        assert "may_take_long_time" in data
        assert data["may_take_long_time"] is True
        assert "dmesg" in data
        assert "sysfs" in data

    def test_cooldown_enforced(self):
        self._reset_cooldown()
        from core.mcp_server import _hw_cooldown
        _hw_cooldown.mark("/dev/sdb")
        resp = _handle("get_hardware_diagnostics", device_path="/dev/sdb")
        _assert_err(resp, "hardware_diag_cooldown")
        assert resp["error"]["retryable"] is True

    def test_cooldown_lifted_after_time(self):
        self._reset_cooldown()
        from core.mcp_server import _hw_cooldown
        _hw_cooldown._last["/dev/sdc"] = time.monotonic() - 200  # long past
        with patch("subprocess.run",
                   return_value=MagicMock(returncode=0, stdout="", stderr="")):
            with patch("core.privileged_helper.sg_logs_via_helper",
                       return_value={"ok": True}):
                resp = _handle("get_hardware_diagnostics", device_path="/dev/sdc")
        assert resp["ok"] is True


# ---------------------------------------------------------------------------
# Tool: get_prognosis
# ---------------------------------------------------------------------------

class TestGetPrognosis:

    def test_invalid_path_returns_error(self):
        resp = _handle("get_prognosis", device_path="")
        _assert_err(resp, "invalid_device_path")

    def test_no_history_returns_device_not_found(self):
        hs_mock = MagicMock()
        hs_mock.prognosis_history.return_value = []
        with patch("core.history_store.HistoryStore", return_value=hs_mock):
            hs_mock.open = MagicMock()
            resp = _handle("get_prognosis", device_path="/dev/sda")
        _assert_err(resp, "device_not_found")

    def test_returns_prognosis_fields(self):
        hs_mock = MagicMock()
        hs_mock.prognosis_history.return_value = [{
            "timestamp": "2025-06-01T10:00:00+00:00",
            "risk": "Low",
            "confidence": 82,
            "lifetime_bucket": "12-24m",
        }]
        hs_mock.open = MagicMock()
        with patch("core.history_store.HistoryStore", return_value=hs_mock):
            resp = _handle("get_prognosis", device_path="/dev/sda")
        _assert_ok(resp)
        data = resp["data"]
        assert data["risk"] == "Low"
        assert data["confidence"] == 82
        assert data["lifetime_bucket"] == "12-24m"
        assert "note" in data

    def test_store_exception_returns_internal_error(self):
        with patch("core.history_store.HistoryStore",
                   side_effect=RuntimeError("db error")):
            resp = _handle("get_prognosis", device_path="/dev/sda")
        _assert_err(resp, "internal_error")

    def test_serial_keyed_history_used_when_serial_known(self, monkeypatch):
        # Заменённый диск не должен наследовать историю по букве /dev/sdX
        monkeypatch.setattr("core.mcp_server._disk_serial", lambda _p: "SN-X")
        hs_mock = MagicMock()
        hs_mock.prognosis_history_by_serial.return_value = [{
            "timestamp": "2025-06-01T10:00:00+00:00",
            "risk": "High", "confidence": 90, "lifetime_bucket": "0-6m",
        }]
        hs_mock.open = MagicMock()
        with patch("core.history_store.HistoryStore", return_value=hs_mock):
            resp = _handle("get_prognosis", device_path="/dev/sda")
        _assert_ok(resp)
        hs_mock.prognosis_history_by_serial.assert_called_once_with(
            "SN-X", limit=1)
        hs_mock.prognosis_history.assert_not_called()


# ---------------------------------------------------------------------------
# CooldownTracker
# ---------------------------------------------------------------------------

class TestCooldownTracker:

    def test_not_cooling_initially(self):
        from core.mcp_server import _CooldownTracker
        ct = _CooldownTracker(cooldown_s=5.0)
        assert ct.is_cooling("/dev/sda") is False

    def test_not_cooling_right_after_boot(self):
        from core.mcp_server import _CooldownTracker
        ct = _CooldownTracker(cooldown_s=60.0)
        with patch("core.mcp_server.time.monotonic", return_value=10.0):
            assert ct.is_cooling("/dev/sda") is False
            assert ct.remaining("/dev/sda") == 0.0

    def test_cooling_after_mark(self):
        from core.mcp_server import _CooldownTracker
        ct = _CooldownTracker(cooldown_s=60.0)
        ct.mark("/dev/sda")
        assert ct.is_cooling("/dev/sda") is True

    def test_not_cooling_after_expiry(self):
        from core.mcp_server import _CooldownTracker
        ct = _CooldownTracker(cooldown_s=0.01)
        ct.mark("/dev/sdb")
        time.sleep(0.05)
        assert ct.is_cooling("/dev/sdb") is False

    def test_remaining_decreases(self):
        from core.mcp_server import _CooldownTracker
        ct = _CooldownTracker(cooldown_s=60.0)
        ct.mark("/dev/sdc")
        r1 = ct.remaining("/dev/sdc")
        time.sleep(0.01)
        r2 = ct.remaining("/dev/sdc")
        assert r1 >= r2

    def test_no_cooldown_for_different_device(self):
        from core.mcp_server import _CooldownTracker
        ct = _CooldownTracker(cooldown_s=60.0)
        ct.mark("/dev/sda")
        assert ct.is_cooling("/dev/sdb") is False


# ---------------------------------------------------------------------------
# stdio JSON-RPC loop
# ---------------------------------------------------------------------------

class TestStdioLoop:

    def _run_loop(self, lines: list[str]) -> list[dict]:
        from core.mcp_server import run_mcp_server
        inp = io.StringIO("\n".join(lines) + "\n")
        out = io.StringIO()
        run_mcp_server(input_stream=inp, output_stream=out)
        results = []
        out.seek(0)
        for line in out:
            line = line.strip()
            if line:
                results.append(json.loads(line))
        return results

    def test_empty_input_no_output(self):
        results = self._run_loop(["", "   "])
        assert results == []

    def test_invalid_json_returns_error_envelope(self):
        results = self._run_loop(["{not valid json"])
        assert len(results) == 1
        _assert_err(results[0], "internal_error")

    def test_unknown_tool_returns_error(self):
        req = json.dumps({"tool": "does_not_exist", "arguments": {}})
        results = self._run_loop([req])
        assert len(results) == 1
        _assert_err(results[0], "unknown_tool")

    def test_multiple_requests_processed(self):
        req1 = json.dumps({"tool": "unknown_a", "arguments": {}})
        req2 = json.dumps({"tool": "unknown_b", "arguments": {}})
        results = self._run_loop([req1, req2])
        assert len(results) == 2

    def test_output_is_single_line_json(self):
        from core.mcp_server import run_mcp_server
        inp = io.StringIO(json.dumps({"tool": "no_tool", "arguments": {}}) + "\n")
        out = io.StringIO()
        run_mcp_server(input_stream=inp, output_stream=out)
        out.seek(0)
        lines = [l for l in out.readlines() if l.strip()]
        assert len(lines) == 1
        json.loads(lines[0])  # must be valid JSON


# ---------------------------------------------------------------------------
# handle_request audit logging
# ---------------------------------------------------------------------------

class TestHandleRequestAudit:

    def test_logs_tool_name(self, caplog):
        import logging
        with caplog.at_level(logging.INFO, logger="core.mcp_server"):
            _handle("unknown_tool_audit_test")
        assert "unknown_tool_audit_test" in caplog.text

    def test_logs_result_ok_or_error(self, caplog):
        import logging
        with caplog.at_level(logging.INFO, logger="core.mcp_server"):
            _handle("nonexistent_xyz")
        assert "error" in caplog.text or "ok" in caplog.text

    def test_duration_ms_logged(self, caplog):
        import logging
        with caplog.at_level(logging.INFO, logger="core.mcp_server"):
            _handle("nonexistent_xyz2")
        assert "duration_ms" in caplog.text


# ---------------------------------------------------------------------------
# Schema version stability
# ---------------------------------------------------------------------------

class TestSchemaVersionStability:

    def test_schema_version_is_1_0(self):
        from core.mcp_server import SCHEMA_VERSION
        assert SCHEMA_VERSION == "1.0"

    def test_mcp_api_version_is_1_0(self):
        from core.mcp_server import MCP_API_VERSION
        assert MCP_API_VERSION == "1.0"

    def test_response_schema_version_matches_constant(self):
        from core.mcp_server import handle_request, SCHEMA_VERSION
        resp = handle_request({"tool": "noop", "arguments": {}})
        assert resp["meta"]["schema_version"] == SCHEMA_VERSION
