"""tests/test_history_store.py — tests for Persistent History Store (TODO 13.1)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core.history_store import HistoryStore


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store(tmp_path: Path) -> HistoryStore:
    store = HistoryStore(db_path=tmp_path / "history.db")
    store.open()
    return store


def _make_snap(
    path: str = "/dev/sda",
    health_status: str = "Good",
    temperature_c: float | None = 35.0,
    power_on_hours: int | None = 1000,
    attrs: list | None = None,
) -> MagicMock:
    snap = MagicMock()
    snap.path = path
    snap.health_status = health_status
    snap.temperature_c = temperature_c
    snap.power_on_hours = power_on_hours
    snap.smart_attributes = attrs or []
    return snap


def _make_attr(attr_id: int, raw: int, name: str = "TestAttr", failed: bool = False) -> MagicMock:
    a = MagicMock()
    a.attr_id = attr_id
    a.raw = raw
    a.name = name
    a.failed = failed
    return a


def _make_result(risk: str = "Low", confidence: int = 60) -> dict:
    return {
        "risk": risk,
        "confidence": confidence,
        "lifetime": ">12m",
        "structured_factors": [],
        "audit": {"engines_used": ["rule_v1"], "timestamp": "2025-01-01T00:00:00+00:00"},
    }


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------

class TestLifecycle:

    def test_open_creates_db_file(self, tmp_path):
        store = _make_store(tmp_path)
        assert (tmp_path / "history.db").exists()
        store.close()

    def test_is_open_after_open(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.is_open
        store.close()

    def test_is_not_open_after_close(self, tmp_path):
        store = _make_store(tmp_path)
        store.close()
        assert not store.is_open

    def test_double_open_is_safe(self, tmp_path):
        store = _make_store(tmp_path)
        store.open()  # second call should be no-op
        assert store.is_open
        store.close()

    def test_methods_safe_when_not_open(self, tmp_path):
        store = HistoryStore(db_path=tmp_path / "notopened.db")
        # No open() called — all methods must not raise
        store.append_snapshot(_make_snap())
        store.append_prognosis("/dev/sda", _make_result())
        assert store.snapshots("/dev/sda") == []
        assert store.prognosis_history("/dev/sda") == []
        assert store.known_devices() == []


# ---------------------------------------------------------------------------
# append_snapshot / snapshots
# ---------------------------------------------------------------------------

class TestSnapshots:

    def test_append_and_retrieve(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_snapshot(_make_snap("/dev/sda", health_status="Good"))
        rows = store.snapshots("/dev/sda")
        assert len(rows) == 1
        assert rows[0]["health_status"] == "Good"
        assert rows[0]["device"] == "/dev/sda"
        store.close()

    def test_temperature_and_poh_stored(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_snapshot(_make_snap(temperature_c=42.5, power_on_hours=5000))
        rows = store.snapshots("/dev/sda")
        assert rows[0]["temperature_c"] == pytest.approx(42.5)
        assert rows[0]["power_on_hours"] == 5000
        store.close()

    def test_smart_attributes_serialized(self, tmp_path):
        store = _make_store(tmp_path)
        attrs = [_make_attr(5, 12, "Reallocated_Sector_Ct", failed=False)]
        store.append_snapshot(_make_snap(attrs=attrs))
        rows = store.snapshots("/dev/sda")
        assert len(rows[0]["attributes"]) == 1
        a = rows[0]["attributes"][0]
        assert a["id"] == 5
        assert a["raw"] == 12
        assert a["failed"] is False
        store.close()

    def test_multiple_devices_isolated(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_snapshot(_make_snap("/dev/sda"))
        store.append_snapshot(_make_snap("/dev/sdb"))
        assert len(store.snapshots("/dev/sda")) == 1
        assert len(store.snapshots("/dev/sdb")) == 1
        store.close()

    def test_snapshots_newest_first(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_snapshot(_make_snap(health_status="Good"))
        store.append_snapshot(_make_snap(health_status="Caution"))
        rows = store.snapshots("/dev/sda")
        assert rows[0]["health_status"] == "Caution"  # newest first
        store.close()

    def test_limit_respected(self, tmp_path):
        store = _make_store(tmp_path)
        for _ in range(5):
            store.append_snapshot(_make_snap())
        rows = store.snapshots("/dev/sda", limit=3)
        assert len(rows) == 3
        store.close()

    def test_empty_device_returns_empty(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.snapshots("/dev/nonexistent") == []
        store.close()


# ---------------------------------------------------------------------------
# latest_two_snapshots
# ---------------------------------------------------------------------------

class TestLatestTwo:

    def test_one_snapshot(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_snapshot(_make_snap())
        latest, previous = store.latest_two_snapshots("/dev/sda")
        assert latest is not None
        assert previous is None
        store.close()

    def test_two_snapshots(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_snapshot(_make_snap(health_status="Good"))
        store.append_snapshot(_make_snap(health_status="Caution"))
        latest, previous = store.latest_two_snapshots("/dev/sda")
        assert latest["health_status"] == "Caution"
        assert previous["health_status"] == "Good"
        store.close()

    def test_no_snapshots(self, tmp_path):
        store = _make_store(tmp_path)
        latest, previous = store.latest_two_snapshots("/dev/sda")
        assert latest is None
        assert previous is None
        store.close()


# ---------------------------------------------------------------------------
# append_prognosis / prognosis_history
# ---------------------------------------------------------------------------

class TestPrognosisHistory:

    def test_append_and_retrieve(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_prognosis("/dev/sda", _make_result("High", 75))
        rows = store.prognosis_history("/dev/sda")
        assert len(rows) == 1
        assert rows[0]["risk"] == "High"
        assert rows[0]["confidence"] == 75
        assert rows[0]["lifetime_bucket"] == ">12m"
        store.close()

    def test_audit_json_parsed(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_prognosis("/dev/sda", _make_result())
        rows = store.prognosis_history("/dev/sda")
        assert isinstance(rows[0]["audit"], dict)
        assert "engines_used" in rows[0]["audit"]
        store.close()

    def test_newest_first(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_prognosis("/dev/sda", _make_result("Low"))
        store.append_prognosis("/dev/sda", _make_result("High"))
        rows = store.prognosis_history("/dev/sda")
        assert rows[0]["risk"] == "High"
        store.close()

    def test_empty_returns_empty(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.prognosis_history("/dev/nonexistent") == []
        store.close()


# ---------------------------------------------------------------------------
# known_devices
# ---------------------------------------------------------------------------

class TestKnownDevices:

    def test_known_devices_after_appends(self, tmp_path):
        store = _make_store(tmp_path)
        store.append_snapshot(_make_snap("/dev/sda"))
        store.append_snapshot(_make_snap("/dev/nvme0n1"))
        devices = store.known_devices()
        assert "/dev/sda" in devices
        assert "/dev/nvme0n1" in devices
        store.close()

    def test_known_devices_empty_initially(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.known_devices() == []
        store.close()


# ---------------------------------------------------------------------------
# Ring-buffer rotation
# ---------------------------------------------------------------------------

class TestRotation:

    def test_rotation_keeps_max_snapshots(self, tmp_path):
        store = HistoryStore(db_path=tmp_path / "history.db", max_snapshots=5)
        store.open()
        for _ in range(10):
            store.append_snapshot(_make_snap())
        rows = store.snapshots("/dev/sda", limit=100)
        # свежие max_snapshots + по одному снимку в сутки от старых (тренд за месяцы)
        assert len(rows) <= 5 + 1
        store.close()

    def test_rotation_keeps_max_prognosis(self, tmp_path):
        store = HistoryStore(db_path=tmp_path / "history.db", max_prognosis=5)
        store.open()
        for _ in range(10):
            store.append_prognosis("/dev/sda", _make_result())
        rows = store.prognosis_history("/dev/sda", limit=100)
        # Прореживание по суткам: 5 свежих + 1 представитель дня.
        assert len(rows) <= 6
        store.close()

    def test_rotation_keeps_newest(self, tmp_path):
        store = HistoryStore(db_path=tmp_path / "history.db", max_snapshots=3)
        store.open()
        for i in range(5):
            snap = _make_snap(health_status=f"Status{i}")
            store.append_snapshot(snap)
        rows = store.snapshots("/dev/sda", limit=100)
        statuses = {r["health_status"] for r in rows}
        assert "Status1" not in statuses  # старые за тот же день прорежены
        assert "Status4" in statuses      # newest kept
        assert "Status0" in statuses      # первый снимок суток остаётся для долгого тренда
        store.close()


# ---------------------------------------------------------------------------
# Robustness
# ---------------------------------------------------------------------------

class TestRobustness:

    def test_append_snap_with_none_path_is_safe(self, tmp_path):
        store = _make_store(tmp_path)
        snap = _make_snap(path="")
        store.append_snapshot(snap)  # must not raise
        store.close()

    def test_append_snap_broken_attrs_is_safe(self, tmp_path):
        store = _make_store(tmp_path)
        snap = _make_snap()
        snap.smart_attributes = [None, "bad"]  # broken data
        store.append_snapshot(snap)  # must not raise (catches internally)
        store.close()

    def test_persistence_across_reopen(self, tmp_path):
        path = tmp_path / "history.db"
        s1 = HistoryStore(db_path=path)
        s1.open()
        s1.append_snapshot(_make_snap(health_status="Bad"))
        s1.close()

        s2 = HistoryStore(db_path=path)
        s2.open()
        rows = s2.snapshots("/dev/sda")
        assert len(rows) == 1
        assert rows[0]["health_status"] == "Bad"
        s2.close()


# ---------------------------------------------------------------------------
# disk_info (R1): модель и размер диска для записей истории
# ---------------------------------------------------------------------------

def _disk_info_rows(db_path: Path) -> list[dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT serial, model, size_bytes, updated_at FROM disk_info")]
    conn.close()
    return rows


def _insert_check(db_path: Path, serial: str = "SN1", device: str = "/dev/sda",
                  kind: str = "surface_scan",
                  started_at: str = "2025-01-01T00:00:00+00:00",
                  result: str = "passed", metrics: dict | None = None,
                  source: str = "app") -> None:
    """Строка device_checks с точным started_at (append_check ставит «сейчас»)."""
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """INSERT INTO device_checks
           (serial, device, kind, started_at, result, poh, host_id,
            source, dedupe, metrics_json)
           VALUES (?, ?, ?, ?, ?, NULL, '', ?, NULL, ?)""",
        (serial, device, kind, started_at, result, source,
         json.dumps(metrics or {})))
    conn.commit()
    conn.close()


def _make_full_snap(serial: str = "SN42", model: str = "Samsung SSD 870",
                    capacity_bytes: int = 500107862016) -> SimpleNamespace:
    return SimpleNamespace(
        path="/dev/sda", serial=serial, model=model,
        capacity_bytes=capacity_bytes, health_status="Good",
        temperature_c=30.0, power_on_hours=100,
        smart_attributes=[], error_log=None, selftest_log=None)


class TestDiskInfo:

    def test_table_created_on_fresh_db(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        conn = sqlite3.connect(str(db_path))
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
        assert "disk_info" in names
        store.close()

    def test_table_created_on_old_db_migration(self, tmp_path):
        """База, созданная старой версией (без disk_info), получает таблицу
        при open() — как колонка serial в smart_snapshots."""
        db_path = tmp_path / "history.db"
        conn = sqlite3.connect(str(db_path))
        conn.execute("""CREATE TABLE device_checks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            serial TEXT NOT NULL, device TEXT NOT NULL, kind TEXT NOT NULL,
            started_at TEXT NOT NULL, result TEXT NOT NULL,
            poh INTEGER, host_id TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'app', dedupe TEXT,
            metrics_json TEXT NOT NULL DEFAULT '{}',
            UNIQUE(serial, kind, dedupe))""")
        conn.execute(
            "INSERT INTO device_checks (serial, device, kind, started_at, result) "
            "VALUES ('OLD', '/dev/sda', 'surface_scan', '2024-01-01T00:00:00+00:00', 'passed')")
        conn.commit()
        conn.close()

        store = HistoryStore(db_path=db_path)
        store.open()
        rows = _disk_info_rows(db_path)
        # таблица появилась, старые проверки на месте
        assert rows == []
        assert store.all_checks(serial="OLD")[0]["serial"] == "OLD"
        store.close()

    def test_snapshot_with_model_updates_disk_info(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        store.append_snapshot(_make_full_snap())
        rows = _disk_info_rows(db_path)
        assert len(rows) == 1
        assert rows[0]["serial"] == "SN42"
        assert rows[0]["model"] == "Samsung SSD 870"
        assert rows[0]["size_bytes"] == 500107862016
        store.close()

    def test_snapshot_updates_existing_disk_info(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        store.append_snapshot(_make_full_snap(model="Old Model"))
        store.append_snapshot(_make_full_snap(model="New Model"))
        rows = _disk_info_rows(db_path)
        assert len(rows) == 1
        assert rows[0]["model"] == "New Model"
        store.close()


# ---------------------------------------------------------------------------
# all_checks / check_by_id / previous_check / check_kinds / checked_disks (R1)
# ---------------------------------------------------------------------------

class TestAllChecks:

    def test_newest_first_across_serials(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", kind="surface_scan",
                      started_at="2025-01-01T00:00:00+00:00")
        _insert_check(db_path, "SN2", kind="benchmark",
                      started_at="2025-01-03T00:00:00+00:00")
        _insert_check(db_path, "SN1", kind="selftest_short",
                      started_at="2025-01-02T00:00:00+00:00")
        rows = store.all_checks()
        assert [r["started_at"] for r in rows] == [
            "2025-01-03T00:00:00+00:00",
            "2025-01-02T00:00:00+00:00",
            "2025-01-01T00:00:00+00:00"]
        assert rows[0]["metrics"] == {}
        store.close()

    def test_limit_and_offset(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        for i in range(5):
            _insert_check(db_path, "SN1",
                          started_at=f"2025-01-0{i + 1}T00:00:00+00:00")
        page1 = store.all_checks(limit=2)
        page2 = store.all_checks(limit=2, offset=2)
        assert len(page1) == 2 and len(page2) == 2
        assert page1[0]["started_at"] > page2[0]["started_at"]
        assert {r["id"] for r in page1}.isdisjoint({r["id"] for r in page2})
        store.close()

    def test_filter_serial(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1")
        _insert_check(db_path, "SN2")
        rows = store.all_checks(serial="SN1")
        assert len(rows) == 1 and rows[0]["serial"] == "SN1"
        store.close()

    def test_filter_kind(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", kind="surface_scan")
        _insert_check(db_path, "SN1", kind="benchmark",
                      started_at="2025-01-02T00:00:00+00:00")
        rows = store.all_checks(kind="benchmark")
        assert len(rows) == 1 and rows[0]["kind"] == "benchmark"
        store.close()

    def test_filter_since_iso(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", started_at="2025-01-01T00:00:00+00:00")
        _insert_check(db_path, "SN1", started_at="2025-02-01T00:00:00+00:00")
        rows = store.all_checks(since_iso="2025-01-15T00:00:00+00:00")
        assert len(rows) == 1
        assert rows[0]["started_at"] == "2025-02-01T00:00:00+00:00"
        store.close()

    def test_filter_only_issues(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        for i, res in enumerate(("passed", "failed", "warning",
                                 "partial", "aborted", "info")):
            _insert_check(db_path, "SN1", result=res,
                          started_at=f"2025-01-0{i + 1}T00:00:00+00:00")
        rows = store.all_checks(only_issues=True)
        assert {r["result"] for r in rows} == {
            "failed", "warning", "partial", "aborted"}
        store.close()

    def test_metrics_parsed(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", metrics={"slow_blocks": 3})
        rows = store.all_checks()
        assert rows[0]["metrics"] == {"slow_blocks": 3}
        assert "metrics_json" not in rows[0]
        store.close()

    def test_model_joined_from_disk_info(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        store.append_snapshot(_make_full_snap(serial="SN42"))
        _insert_check(db_path, "SN42", started_at="2025-01-02T00:00:00+00:00")
        _insert_check(db_path, "NOINFO", started_at="2025-01-01T00:00:00+00:00")
        rows = store.all_checks()
        by_serial = {r["serial"]: r for r in rows}
        assert by_serial["SN42"]["model"] == "Samsung SSD 870"
        assert by_serial["SN42"]["size_bytes"] == 500107862016
        assert by_serial["NOINFO"]["model"] is None
        assert by_serial["NOINFO"]["size_bytes"] is None
        store.close()

    def test_empty_store_returns_empty(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.all_checks() == []
        store.close()


class TestCheckById:

    def test_returns_row_with_metrics_and_model(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        store.append_snapshot(_make_full_snap(serial="SN42"))
        _insert_check(db_path, "SN42", metrics={"slow_blocks": 7})
        row = store.all_checks()[0]
        got = store.check_by_id(row["id"])
        assert got is not None
        assert got["id"] == row["id"]
        assert got["metrics"] == {"slow_blocks": 7}
        assert got["model"] == "Samsung SSD 870"
        store.close()

    def test_missing_id_returns_none(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.check_by_id(999999) is None
        store.close()


class TestPreviousCheck:

    def test_returns_earlier_same_serial_and_kind(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", kind="surface_scan",
                      started_at="2025-01-01T00:00:00+00:00",
                      metrics={"slow_blocks": 3})
        _insert_check(db_path, "SN1", kind="surface_scan",
                      started_at="2025-01-05T00:00:00+00:00",
                      metrics={"slow_blocks": 9})
        row = store.all_checks()[0]  # новая — 05.01
        prev = store.previous_check(row)
        assert prev is not None
        assert prev["started_at"] == "2025-01-01T00:00:00+00:00"
        assert prev["metrics"] == {"slow_blocks": 3}
        store.close()

    def test_ignores_other_kind_and_serial_and_self(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", kind="benchmark",
                      started_at="2025-01-01T00:00:00+00:00")   # другой kind
        _insert_check(db_path, "SN2", kind="surface_scan",
                      started_at="2025-01-02T00:00:00+00:00")   # другой serial
        _insert_check(db_path, "SN1", kind="surface_scan",
                      started_at="2025-01-03T00:00:00+00:00")   # сама строка
        row = store.all_checks(serial="SN1", kind="surface_scan")[0]
        assert store.previous_check(row) is None
        store.close()

    def test_picks_nearest_earlier(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", started_at="2025-01-01T00:00:00+00:00")
        _insert_check(db_path, "SN1", started_at="2025-01-03T00:00:00+00:00")
        _insert_check(db_path, "SN1", started_at="2025-01-05T00:00:00+00:00")
        row = store.all_checks()[0]  # 05.01
        prev = store.previous_check(row)
        assert prev["started_at"] == "2025-01-03T00:00:00+00:00"
        store.close()


class TestCheckKindsAndDisks:

    def test_check_kinds(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        _insert_check(db_path, "SN1", kind="surface_scan")
        _insert_check(db_path, "SN1", kind="surface_scan",
                      started_at="2025-01-02T00:00:00+00:00")
        _insert_check(db_path, "SN2", kind="benchmark",
                      started_at="2025-01-03T00:00:00+00:00")
        kinds = store.check_kinds()
        assert sorted(kinds) == ["benchmark", "surface_scan"]
        store.close()

    def test_check_kinds_empty(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.check_kinds() == []
        store.close()

    def test_checked_disks_returns_serial_and_model(self, tmp_path):
        db_path = tmp_path / "history.db"
        store = _make_store(tmp_path)
        store.append_snapshot(_make_full_snap(serial="SN42"))
        _insert_check(db_path, "SN42")
        _insert_check(db_path, "NOINFO", started_at="2025-01-02T00:00:00+00:00")
        disks = store.checked_disks()
        by_serial = {d["serial"]: d for d in disks}
        assert set(by_serial) == {"SN42", "NOINFO"}
        assert by_serial["SN42"]["model"] == "Samsung SSD 870"
        assert by_serial["NOINFO"]["model"] is None
        store.close()

    def test_checked_disks_empty(self, tmp_path):
        store = _make_store(tmp_path)
        assert store.checked_disks() == []
        store.close()
