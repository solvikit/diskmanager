"""Журнал ошибок самого диска: разбор, хранение по серийному номеру, рост счётчика."""
from __future__ import annotations

from types import SimpleNamespace

from core.history_store import HistoryStore
from core.smart_parser import extract_ata_error_log


def _raw(count=6, hours=(19990, 12000)):
    table = [{"error_number": 6 - i, "lifetime_hours": h,
              "error_description": f"Error: UNC at LBA {i}"} for i, h in enumerate(hours)]
    return {"ata_smart_error_log": {"summary": {"count": count, "table": table}}}


def _snap(serial="Z0DEMO01", path="/dev/sda", poh=20000, log=None):
    return SimpleNamespace(path=path, serial=serial, power_on_hours=poh,
                           health_status="Failed", temperature_c=30.0,
                           smart_attributes=[], error_log=log)


def _store(tmp_path):
    s = HistoryStore(db_path=tmp_path / "h.db")
    s.open()
    return s


def test_extract_reads_count_and_hours():
    log = extract_ata_error_log(_raw())
    assert log["count"] == 6
    assert [e["lifetime_hours"] for e in log["entries"]] == [19990, 12000]
    assert "UNC" in log["entries"][0]["description"]


def test_extract_none_without_log_and_empty_log():
    assert extract_ata_error_log({}) is None
    assert extract_ata_error_log({"ata_smart_error_log": {"summary": {"count": 0}}}) == {
        "count": 0, "entries": []}


def test_events_saved_once_by_serial(tmp_path):
    s = _store(tmp_path)
    log = extract_ata_error_log(_raw())
    for _ in range(3):  # один и тот же журнал на каждом опросе
        s.append_snapshot(_snap(log=log))
    assert len(s.error_events("/dev/sda")) == 2


def test_history_survives_letter_change(tmp_path):
    s = _store(tmp_path)
    s.append_snapshot(_snap(path="/dev/sda", log=extract_ata_error_log(_raw())))
    s.append_snapshot(_snap(path="/dev/sdc", log=extract_ata_error_log(_raw())))  # диск стал sdc
    assert len(s.error_events("/dev/sdc")) == 2  # те же 2 записи, без дублей


def test_count_series_shows_only_changes(tmp_path):
    s = _store(tmp_path)
    for c in (6, 6, 6, 7, 7):
        s.append_snapshot(_snap(log={"count": c, "entries": []}))
    assert [c for _t, c in s.error_count_series("/dev/sda")] == [6, 7]


def test_old_database_gets_new_columns(tmp_path):
    import sqlite3
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript("CREATE TABLE smart_snapshots(id INTEGER PRIMARY KEY AUTOINCREMENT,"
                    "device TEXT,timestamp TEXT,health_status TEXT,temperature_c REAL,"
                    "power_on_hours INTEGER,attributes_json TEXT);")
    c.commit(); c.close()
    s = HistoryStore(db_path=p)
    s.open()
    s.append_snapshot(_snap(log={"count": 1, "entries": []}))
    assert s.error_count_series("/dev/sda")[0][1] == 1


# ---- T3: журнал проверок (device_checks) ------------------------------------

from core.smart_parser import extract_ata_selftest_log  # noqa: E402


def _raw_selftests():
    return {"ata_smart_self_test_log": {"standard": {"table": [
        {"num": 1, "type": {"string": "Short offline"}, "lifetime_hours": 19990,
         "status": {"string": "Completed without error", "passed": True}},
        {"num": 2, "type": {"string": "Extended offline"}, "lifetime_hours": 12000,
         "status": {"string": "Completed: read failure", "passed": False}},
    ]}}}


def test_selftest_log_parsed():
    out = extract_ata_selftest_log(_raw_selftests())
    assert [(e["kind"], e["passed"]) for e in out] == [("short", True), ("long", False)]
    assert extract_ata_selftest_log({}) == []


def test_disk_selftests_imported_once_with_estimated_date(tmp_path):
    s = _store(tmp_path)
    snap = _snap(poh=20000)
    snap.selftest_log = extract_ata_selftest_log(_raw_selftests())
    for _ in range(3):
        s.append_snapshot(snap)
    rows = s.checks("/dev/sda")
    assert sorted(r["kind"] for r in rows) == ["selftest_long", "selftest_short"]
    long_ = next(r for r in rows if r["kind"] == "selftest_long")
    assert long_["result"] == "failed" and long_["metrics"]["date_estimated"] is True
    assert long_["source"] == "disk" and long_["poh"] == 12000


def test_append_check_dedupes_rerender_but_keeps_new_result(tmp_path):
    s = _store(tmp_path)
    s.append_snapshot(_snap())  # даёт серийный номер для чтения
    assert s.append_check("Z0DEMO01", "/dev/sda", "surface_scan", "passed", {"slow": 3})
    assert not s.append_check("Z0DEMO01", "/dev/sda", "surface_scan", "passed", {"slow": 3})
    assert s.append_check("Z0DEMO01", "/dev/sda", "surface_scan", "passed", {"slow": 9})
    got = s.checks("/dev/sda", kind="surface_scan")
    assert [r["metrics"]["slow"] for r in got] == [9, 3] or len(got) == 2


def test_checks_follow_serial_across_letters(tmp_path):
    s = _store(tmp_path)
    s.append_snapshot(_snap(path="/dev/sda"))
    s.append_check("Z0DEMO01", "/dev/sda", "benchmark", "info", {"mbps": 120})
    s.append_snapshot(_snap(path="/dev/sdc"))        # тот же диск, другая буква
    assert len(s.checks("/dev/sdc", kind="benchmark")) == 1


def test_rotation_thins_old_snapshots_to_one_per_day_instead_of_deleting_history(tmp_path):
    import datetime
    s = HistoryStore(db_path=tmp_path / "r.db", max_snapshots=5)
    s.open()
    base = datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
    with s._conn:
        for d in range(3):                       # 3 дня по 4 снимка
            for h in range(4):
                ts = (base + datetime.timedelta(days=d, hours=h)).isoformat()
                s._conn.execute(
                    "INSERT INTO smart_snapshots(device,timestamp,health_status,attributes_json)"
                    " VALUES ('/dev/sda',?,'Good','[]')", (ts,))
    s._rotate_snapshots("/dev/sda")
    days = [r[0] for r in s._conn.execute(
        "SELECT substr(timestamp,1,10) FROM smart_snapshots WHERE device='/dev/sda' ORDER BY timestamp")]
    assert days[0] == "2026-02-01"               # самый старый день не стёрт
    assert days.count("2026-02-01") == 1         # но прорежен до одного снимка
    assert len(days) == 7                        # 1 + 1 (день 2) + 5 свежих


def test_real_smartctl_sample_parses_and_is_stored(tmp_path):
    """Настоящий ответ `smartctl -a -j` (Seagate ST500DM002, без серийного номера)."""
    import json
    from pathlib import Path
    raw = json.loads((Path(__file__).parent / "fixtures" /
                      "smartctl_ata_logs_real_sample.json").read_text())
    err = extract_ata_error_log(raw)
    assert err["count"] == 578 and len(err["entries"]) == 5
    assert {e["lifetime_hours"] for e in err["entries"]} == {8616}
    assert "UNC" in err["entries"][0]["description"]
    st = extract_ata_selftest_log(raw)
    assert [(e["kind"], e["passed"], e["lifetime_hours"]) for e in st] == [
        ("short", True, 20181), ("short", True, 20158)]

    s = _store(tmp_path)
    snap = _snap(poh=raw["power_on_time"]["hours"], log=err)
    snap.selftest_log = st
    s.append_snapshot(snap)
    s.append_snapshot(snap)                       # повторный опрос — без дублей
    assert len(s.error_events("/dev/sda")) == 5
    assert len(s.checks("/dev/sda")) == 2


def test_error_events_dedupe_without_error_number(tmp_path):
    """Записи без error_number (NULL) тоже дедуплицируются между опросами."""
    s = _store(tmp_path)
    raw = {"ata_smart_error_log": {"summary": {"count": 2, "table": [
        {"lifetime_hours": 100, "error_description": "x"},
        {"lifetime_hours": 200, "error_description": "y"}]}}}
    log = extract_ata_error_log(raw)
    assert log["entries"][0]["error_number"] is None
    for _ in range(2):
        s.append_snapshot(_snap(log=log))
    assert len(s.error_events("/dev/sda")) == 2


def test_selftests_same_hour_different_status_kept(tmp_path):
    """У реального smartctl нет num: дедуп по часу+тексту, разные исходы не сливаются."""
    s = _store(tmp_path)
    snap = _snap(poh=20000)
    snap.selftest_log = [
        {"lifetime_hours": 100, "kind": "short", "passed": True,
         "text": "Completed without error", "num": None},
        {"lifetime_hours": 100, "kind": "short", "passed": False,
         "text": "Completed: read failure", "num": None},
    ]
    s.append_snapshot(snap)
    assert len(s.checks("/dev/sda", kind="selftest_short")) == 2


def test_prognosis_rotation_thins_old_days(tmp_path):
    """Как у снимков: свежие храним все, старые прореживаем до одного в сутки."""
    import datetime
    s = HistoryStore(db_path=tmp_path / "p.db", max_prognosis=5)
    s.open()
    base = datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
    with s._conn:
        for d in range(3):
            for h in range(4):
                ts = (base + datetime.timedelta(days=d, hours=h)).isoformat()
                s._conn.execute(
                    "INSERT INTO prognosis_audit"
                    "(device,timestamp,risk,confidence,lifetime_bucket)"
                    " VALUES ('/dev/sda',?,'Low',90,'old')", (ts,))
    s._rotate_prognosis("/dev/sda")
    days = [r[0] for r in s._conn.execute(
        "SELECT substr(timestamp,1,10) FROM prognosis_audit"
        " WHERE device='/dev/sda' ORDER BY timestamp")]
    assert days.count("2026-02-01") == 1 and len(days) == 7


def test_first_poh_returns_earliest_observed(tmp_path):
    s = _store(tmp_path)
    s.append_snapshot(_snap(poh=20000))
    s.append_snapshot(_snap(poh=19990))
    assert s.first_poh("/dev/sda") == 19990


def test_schema_version_updates_on_reopen(tmp_path):
    """schema_version должен продвигаться, иначе миграции увидят вечную старую."""
    from core.history_store import _SCHEMA_VERSION
    p = tmp_path / "v.db"
    s = HistoryStore(db_path=p)
    s.open()
    s._conn.execute("UPDATE schema_meta SET value='0' WHERE key='schema_version'")
    s.close()
    s2 = HistoryStore(db_path=p)
    s2.open()
    v = s2._conn.execute(
        "SELECT value FROM schema_meta WHERE key='schema_version'").fetchone()
    assert v[0] == str(_SCHEMA_VERSION)
