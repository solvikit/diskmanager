"""tests/test_diagnostic_bundle.py — tests for Diagnostic Bundle Export (TODO 13.3)."""

from __future__ import annotations

import io
import json
import zipfile
from unittest.mock import MagicMock

import pytest

from core.diagnostic_bundle import DiagnosticBundle, build_bundle, _to_json, _sanitise


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_snap(path="/dev/sda", health="Good", model="WDC WD10"):
    snap = MagicMock()
    snap.path = path
    snap.health_status = health
    snap.model = model
    snap.__dict__ = {
        "path": path,
        "health_status": health,
        "model": model,
        "temperature_c": 38,
        "power_on_hours": 12345,
        "attributes": {},
    }
    return snap


def _make_store(smart_rows=None, prognosis_rows=None):
    hs = MagicMock()
    hs.snapshot_history.return_value = smart_rows or []
    hs.prognosis_history.return_value = prognosis_rows or []
    return hs


def _open_zip(data: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(data))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestDiagnosticBundleStructure:

    def test_build_returns_bytes(self):
        b = DiagnosticBundle("/dev/sda").build()
        assert isinstance(b, bytes)
        assert len(b) > 0

    def test_zip_contains_required_files(self):
        b = DiagnosticBundle("/dev/sda").build()
        names = _open_zip(b).namelist()
        for required in ["manifest.json", "device_snapshot.json",
                         "smart_history.json", "prognosis_history.json",
                         "prognosis_result.json"]:
            assert required in names

    def test_manifest_has_device_path(self):
        b = DiagnosticBundle("/dev/sda").build()
        manifest = json.loads(_open_zip(b).read("manifest.json"))
        assert manifest["device_path"] == "/dev/sda"

    def test_manifest_has_timestamp(self):
        b = DiagnosticBundle("/dev/sda").build()
        manifest = json.loads(_open_zip(b).read("manifest.json"))
        assert "export_timestamp" in manifest
        assert manifest["export_timestamp"]  # non-empty

    def test_manifest_has_app_version(self):
        b = DiagnosticBundle("/dev/sda", app_version="2.5").build()
        manifest = json.loads(_open_zip(b).read("manifest.json"))
        assert manifest["app_version"] == "2.5"

    def test_manifest_lists_sections(self):
        b = DiagnosticBundle("/dev/sda").build()
        manifest = json.loads(_open_zip(b).read("manifest.json"))
        assert isinstance(manifest["sections"], list)
        # Updated to match current implementation: 9 sections
        assert len(manifest["sections"]) == 9


class TestDiagnosticBundleDeviceSnapshot:

    def test_snapshot_included(self):
        snap = _make_snap(path="/dev/sdb", health="Caution")
        b = DiagnosticBundle("/dev/sdb", snap=snap).build()
        data = json.loads(_open_zip(b).read("device_snapshot.json"))
        assert data.get("health_status") == "Caution"

    def test_no_snapshot_empty_dict(self):
        b = DiagnosticBundle("/dev/sda").build()
        data = json.loads(_open_zip(b).read("device_snapshot.json"))
        assert isinstance(data, dict)
        assert data == {}

    def test_snapshot_model_included(self):
        snap = _make_snap(model="Samsung 870 EVO")
        b = DiagnosticBundle("/dev/sda", snap=snap).build()
        data = json.loads(_open_zip(b).read("device_snapshot.json"))
        assert data.get("model") == "Samsung 870 EVO"


class TestDiagnosticBundleHistory:

    def test_smart_history_written(self):
        rows = [{"device": "/dev/sda", "timestamp": "2025-06-01T12:00:00", "attrs": {}}]
        hs = _make_store(smart_rows=rows)
        b = DiagnosticBundle("/dev/sda", history_store=hs).build()
        data = json.loads(_open_zip(b).read("smart_history.json"))
        assert len(data) == 1
        assert data[0]["device"] == "/dev/sda"

    def test_smart_history_empty_when_no_store(self):
        b = DiagnosticBundle("/dev/sda").build()
        data = json.loads(_open_zip(b).read("smart_history.json"))
        assert data == []

    def test_prognosis_history_written(self):
        rows = [{"device": "/dev/sda", "risk": "Low", "confidence": 85}]
        hs = _make_store(prognosis_rows=rows)
        b = DiagnosticBundle("/dev/sda", history_store=hs).build()
        data = json.loads(_open_zip(b).read("prognosis_history.json"))
        assert len(data) == 1
        assert data[0]["risk"] == "Low"

    def test_smart_history_exception_produces_empty_list(self):
        hs = MagicMock()
        hs.snapshot_history.side_effect = RuntimeError("db error")
        hs.prognosis_history.return_value = []
        b = DiagnosticBundle("/dev/sda", history_store=hs).build()
        data = json.loads(_open_zip(b).read("smart_history.json"))
        assert data == []

    def test_prognosis_history_exception_produces_empty_list(self):
        hs = MagicMock()
        hs.snapshot_history.return_value = []
        hs.prognosis_history.side_effect = RuntimeError("db error")
        b = DiagnosticBundle("/dev/sda", history_store=hs).build()
        data = json.loads(_open_zip(b).read("prognosis_history.json"))
        assert data == []

    def test_history_queries_correct_limits(self):
        hs = _make_store()
        DiagnosticBundle("/dev/sda", history_store=hs).build()
        hs.snapshot_history.assert_called_once_with("/dev/sda", limit=50)
        # prognosis_history is called twice: once for prognosis_history.json, once for fault_reports.json
        assert hs.prognosis_history.call_count == 2
        hs.prognosis_history.assert_any_call("/dev/sda", limit=30)


class TestDiagnosticBundlePrognosisResult:

    def test_prognosis_result_included(self):
        result = {"risk": "Moderate", "confidence": 70, "lifetime": "6-12m"}
        b = DiagnosticBundle("/dev/sda", prognosis_result=result).build()
        data = json.loads(_open_zip(b).read("prognosis_result.json"))
        assert data["risk"] == "Moderate"
        assert data["confidence"] == 70

    def test_no_prognosis_result_empty_dict(self):
        b = DiagnosticBundle("/dev/sda").build()
        data = json.loads(_open_zip(b).read("prognosis_result.json"))
        assert data == {}

    def test_prognosis_result_with_dataclass_factors(self):
        """PrognosisFactor dataclass instances must be serialised without error."""
        from core.prognosis_contracts import PrognosisFactor
        factor = PrognosisFactor(
            attribute="Reallocated_Sector_Ct",
            label="Переназначенные секторы",
            value=5,
            threshold=0,
            weight=4,
            category="sector",
        )
        result = {"risk": "High", "structured_factors": [factor]}
        b = DiagnosticBundle("/dev/sda", prognosis_result=result).build()
        data = json.loads(_open_zip(b).read("prognosis_result.json"))
        assert data["risk"] == "High"
        assert isinstance(data["structured_factors"], list)


class TestDiagnosticBundleSave:

    def test_save_writes_file(self, tmp_path):
        path = str(tmp_path / "bundle.zip")
        DiagnosticBundle("/dev/sda").save(path)
        import os
        assert os.path.exists(path)
        assert os.path.getsize(path) > 0

    def test_saved_file_is_valid_zip(self, tmp_path):
        path = str(tmp_path / "bundle.zip")
        DiagnosticBundle("/dev/sda").save(path)
        assert zipfile.is_zipfile(path)


class TestBuildBundleConvenience:

    def test_build_bundle_returns_bytes(self):
        b = build_bundle("/dev/sda")
        assert isinstance(b, bytes)

    def test_build_bundle_with_all_params(self):
        snap = _make_snap()
        hs = _make_store()
        result = {"risk": "Low"}
        b = build_bundle("/dev/sda", snap=snap, history_store=hs,
                         prognosis_result=result, app_version="3.0")
        assert isinstance(b, bytes)
        manifest = json.loads(_open_zip(b).read("manifest.json"))
        assert manifest["app_version"] == "3.0"


class TestHelpers:

    def test_to_json_sorted_keys(self):
        s = _to_json({"z": 1, "a": 2})
        assert s.index('"a"') < s.index('"z"')

    def test_sanitise_handles_nested_dict(self):
        result = _sanitise({"a": {"b": 1}})
        assert result == {"a": {"b": 1}}

    def test_sanitise_handles_dataclass(self):
        from dataclasses import dataclass
        @dataclass
        class Foo:
            x: int = 1
            y: str = "hello"
        result = _sanitise(Foo())
        assert result == {"x": 1, "y": "hello"}

    def test_sanitise_unknown_type_falls_back(self):
        # Objects with __dict__ are converted to dict; primitives pass through.
        # Verify that a plain object with __dict__ is handled (returns a dict).
        class Obj:
            x = 42
        result = _sanitise(Obj())
        # __dict__ is empty for class-level attrs, but result must be JSON-serialisable
        assert isinstance(result, (dict, str))

    def test_json_default_str_fallback(self):
        from core.diagnostic_bundle import _json_default
        class NoDict:
            __slots__ = ()
        result = _json_default(NoDict())
        assert isinstance(result, str)


def test_bundle_hides_serial_host_and_user(tmp_path, monkeypatch):
    """Архив прикладывают к открытым задачам: ни в одном файле нет номера диска
    (и прежнего диска на том же пути), имени компьютера и пользователя."""
    import platform
    from core.device_state_store import DeviceSnapshot
    monkeypatch.setattr(platform, "node", lambda: "alice-laptop")
    monkeypatch.setenv("HOME", str(tmp_path))
    snap = DeviceSnapshot(
        path="/dev/disk/by-id/ata-WDC_WD10-Z0DEMO01", model="WDC WD10",
        serial="Z0DEMO01", temperature_c=38,
        error_message="Z0DEMO01: open failed, see /home/alice/x.log",
        hardware_fault={"mount": "/run/media/alice/DATA", "note": "/media/alice/D"})
    hs = _make_store(
        smart_rows=[{"serial": "OLDDISK77", "raw": '{"sn": "OLDDISK77"}'}],
        prognosis_rows=[{"risk": "High", "factors": ["Z0DEMO01 grows"]}])
    zf = _open_zip(build_bundle(snap.path, snap=snap, history_store=hs,
                                prognosis_result={"text": "disk Z0DEMO01"}))
    for name in zf.namelist():
        text = zf.read(name).decode("utf-8")
        for private in ("Z0DEMO01", "OLDDISK77", "alice"):
            assert private not in text, (name, private)
    data = json.loads(zf.read("device_snapshot.json"))
    assert data["model"] == "WDC WD10" and data["temperature_c"] == 38


def test_redact_keeps_empty_and_short_values():
    from core.diagnostic_bundle import redact
    assert redact({"serial": "", "n": 0}) == {"serial": "", "n": 0}
    assert redact({"serial": "0", "t": "100 C"})["t"] == "100 C"


def test_redact_short_serial_and_home_with_space(monkeypatch):
    from core.diagnostic_bundle import redact
    monkeypatch.setenv("HOME", "/home/Alice Smith")
    out = redact({"serial": "AB123", "path": "/dev/disk/by-id/usb-V_AB123-0:0",
                  "other": "XAB1234", "log": "/home/Alice Smith/x.log"})
    assert out["path"] == "/dev/disk/by-id/usb-V_[hidden]-0:0"
    assert out["other"] == "XAB1234"
    assert out["log"] == "/home/[hidden]/x.log"
    assert redact({"serial": "unknown", "t": "unknown"})["t"] == "unknown"
