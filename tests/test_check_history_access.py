"""CLI и MCP читают историю проверок, журнал ошибок и тренд SMART."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import core.check_recorder as cr
from core import mcp_server
from core.check_recorder import diff_latest


@pytest.fixture(autouse=True)
def _wire(monkeypatch):
    monkeypatch.setattr("core.mcp_server._mcp_enabled", lambda: True)
    monkeypatch.setattr("core.mcp_server._open_history", lambda: cr._store)
    monkeypatch.setattr("cli.diskmanager_cli._get_history_store", lambda: cr._store)
    # История по серийнику: в тестах диск не меняется — path-фолбэк
    monkeypatch.setattr("core.mcp_server._disk_serial", lambda _p: "")


def _seed(count=6, poh=20000, attrs=()):
    cr._store.append_snapshot(SimpleNamespace(
        path="/dev/sda", serial="Z3", power_on_hours=poh, health_status="Good",
        temperature_c=30.0, smart_attributes=list(attrs),
        error_log={"count": count, "entries": [
            {"error_number": 1, "lifetime_hours": 12000, "description": "Error: UNC at LBA 5"}]},
        selftest_log=None))


def _call(tool, **args):
    return mcp_server.handle_request({"tool": tool, "arguments": args})


def test_diff_latest_reports_numeric_changes_only():
    rows = [{"started_at": "b", "result": "passed", "metrics": {"slow": 9, "t": {"mbps": 100}}},
            {"started_at": "a", "result": "passed", "metrics": {"slow": 3, "t": {"mbps": 100}}}]
    d = diff_latest(rows)
    assert d["changes"] == {"slow": {"prev": 3, "now": 9, "delta": 6}}
    assert diff_latest(rows[:1]) == {}


def test_mcp_check_history_has_change_and_estimate_flag():
    _seed()
    cr.record_check("/dev/sda", "surface_scan", "passed", {"slow_blocks": 3})
    cr._store.append_check("Z3", "/dev/sda", "surface_scan", "passed", {"slow_blocks": 9})
    r = _call("get_check_history", device_path="/dev/sda", kind="surface_scan")
    assert r["ok"]
    assert r["data"]["change_since_previous"]["surface_scan"]["changes"]["slow_blocks"]["delta"] == 6
    assert r["data"]["checks"][0]["date_estimated"] is False
    assert r["data"]["checks"][0]["title"] == "Проверка поверхности"


def test_mcp_error_log_marks_text_untrusted_and_detects_growth():
    _seed(count=6)
    _seed(count=7)
    r = _call("get_error_log", device_path="/dev/sda")["data"]
    assert r["counter_is_growing"] is True
    assert "untrusted_text" in r["events"][0] and "description" not in r["events"][0]
    assert r["events"][0]["before_observation"] is True


def test_mcp_smart_trend_lists_only_changes():
    a = lambda raw: SimpleNamespace(attr_id=199, name="UDMA_CRC_Error_Count", raw=raw, failed=False)
    for raw in (166, 166, 170):
        _seed(attrs=[a(raw)])
    r = _call("get_smart_trend", device_path="/dev/sda", attribute_id=199)["data"]
    assert [p["raw"] for p in r["changes"]] == [166, 170] and r["growing"] is True
    assert _call("get_smart_trend", device_path="/dev/sda")["ok"] is False


def test_mcp_tools_blocked_when_switch_off(monkeypatch):
    monkeypatch.setattr("core.mcp_server._mcp_enabled", lambda: False)
    assert _call("get_error_log", device_path="/dev/sda")["error"]["code"] == "mcp_disabled"
    listed = mcp_server._handle_jsonrpc_request(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, None)
    assert listed["result"]["tools"] == []


def test_cli_checks_and_errors(capsys):
    from cli.diskmanager_cli import main
    _seed()
    cr.record_check("/dev/sda", "benchmark", "info", {"seq": {"read_mbps": 120.0}})
    assert main(["--json", "checks", "--device", "/dev/sda"]) == 0
    assert json.loads(capsys.readouterr().out)["checks"][0]["kind"] == "benchmark"
    assert main(["errors", "--device", "/dev/sda"]) == 0
    assert "12000h" in capsys.readouterr().out


def test_error_log_counter_not_growing_when_only_decreasing():
    """Счётчик ошибок на диске не «растёт», если новое значение меньше (смена диска)."""
    _seed(count=6)
    cr._store.append_snapshot(SimpleNamespace(
        path="/dev/sda", serial="Z3", power_on_hours=20001, health_status="Good",
        temperature_c=30.0, smart_attributes=[],
        error_log={"count": 5, "entries": []}, selftest_log=None))
    r = _call("get_error_log", device_path="/dev/sda")["data"]
    assert r["counter_is_growing"] is False


def test_open_history_caches_store(monkeypatch):
    """Read-only инструменты не должны открывать БД и гонять DDL на каждый вызов."""
    import core.history_store as hs_mod
    created = []

    class FakeStore:
        def __init__(self):
            created.append(1)

        def open(self):
            pass

        @property
        def is_open(self):
            return True

    monkeypatch.setattr(hs_mod, "HistoryStore", FakeStore)
    mcp_server._history_singleton.cache_clear()
    try:
        a = mcp_server._history_singleton()
        assert mcp_server._history_singleton() is a and len(created) == 1
    finally:
        mcp_server._history_singleton.cache_clear()
