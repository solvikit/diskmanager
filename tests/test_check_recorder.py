"""Запись итогов проверок из интерфейса в историю."""
from __future__ import annotations

from types import SimpleNamespace

import core.check_recorder as cr


def _seed(serial="Z0DEMO01", device="/dev/sda"):
    cr._store.append_snapshot(SimpleNamespace(
        path=device, serial=serial, power_on_hours=20000, health_status="Good",
        temperature_c=30.0, smart_attributes=[], error_log=None, selftest_log=None))


def test_record_needs_known_serial_and_never_raises():
    assert cr.record_check("/dev/nope", "benchmark", "info", {}) is False


def test_record_writes_with_poh():
    _seed()
    assert cr.record_check("/dev/sda", "surface_scan", "passed", {"slow_blocks": 2})
    row = cr._store.checks("/dev/sda", kind="surface_scan")[0]
    assert row["poh"] == 20000 and row["metrics"]["slow_blocks"] == 2


def test_tests_do_not_touch_real_home(tmp_path):
    from pathlib import Path
    assert str(Path.home()).startswith(str(tmp_path))


def test_benchmark_report_recorded():
    from ui.views.benchmark_view import BenchmarkView
    _seed()
    BenchmarkView._record_report({"device": "/dev/sda", "partial_failures": 0, "results": [
        {"label": "seq", "read_mbps": 120.0, "write_mbps": 110.0, "read_iops": 1, "write_iops": 1,
         "latency_us": 50, "error": None},
        {"label": "bad", "error": "x"}]})
    row = cr._store.checks("/dev/sda", kind="benchmark")[0]
    assert list(row["metrics"]) == ["seq"] and row["result"] == "info"


def test_badblocks_run_recorded():
    from ui.wizards.badblocks_wizard import BadblocksWizard
    _seed()
    w = SimpleNamespace(_device="/dev/sda")
    BadblocksWizard._record_run(w, {"ok": True, "bad_blocks": 3, "exit_code": 0, "note": "finished"})
    BadblocksWizard._record_run(w, {"ok": True, "note": "stop_timeout"})   # ещё идёт — не пишем
    rows = cr._store.checks("/dev/sda", kind="badblocks")
    assert len(rows) == 1 and rows[0]["result"] == "failed"


def test_surface_scan_done_recorded_once():
    from ui.widgets.surface_scan_panel import SurfaceScanPanel
    _seed()
    p = SimpleNamespace(_scan_recorded=False, _scan_meta_verified=True, _device="/dev/sda",
                        _scan_seen_pid=1, _scan_bad=[5], _scan_total=100,
                        slow_block_count=lambda: 4,
                        _places=lambda: [{"slow": [0], "bad": [2560]}])
    SurfaceScanPanel._record_scan_result(p)
    SurfaceScanPanel._record_scan_result(p)       # повторное чтение файла — без дубля
    rows = cr._store.checks("/dev/sda", kind="surface_scan")
    assert len(rows) == 1 and rows[0]["result"] == "failed"
    assert rows[0]["metrics"] == {"slow_blocks": 4, "bad_sectors": 1, "total_blocks": 100,
                                  "places": [{"slow": [0], "bad": [2560]}]}


def test_default_store_path_isolated(tmp_path):
    """HistoryStore() по умолчанию не должен смотреть в настоящую history.db."""
    from core.history_store import HistoryStore
    s = HistoryStore()
    s.open()
    assert str(tmp_path) in str(s._db_path)


def test_generic_serial_does_not_key_history():
    """Шаблонный серийник (000000 и т.п.) не должен склеивать историю разных дисков."""
    from types import SimpleNamespace as SN
    cr._store.append_snapshot(SN(
        path="/dev/sda", serial="000000", power_on_hours=1, health_status="Good",
        temperature_c=30.0, smart_attributes=[], error_log=None, selftest_log=None))
    assert cr._store.serial_for("/dev/sda") == ""
    assert cr.record_check("/dev/sda", "benchmark", "info", {}) is False


def test_dedupe_key_blocks_replay_beyond_time_window(tmp_path):
    """Ключ сессии дедупит навсегда, а не 10 минут: перечитанный done не пишется."""
    from core.history_store import HistoryStore
    s = HistoryStore(db_path=tmp_path / "k.db")
    s.open()
    s.append_snapshot(SimpleNamespace(
        path="/dev/sda", serial="Z0DEMO01", power_on_hours=1, health_status="Good",
        temperature_c=30.0, smart_attributes=[], error_log=None, selftest_log=None))
    assert s.append_check("Z0DEMO01", "/dev/sda", "surface_scan", "passed",
                          {"slow": 1}, dedupe_key="pid:111")
    # Другие метрики обходят 10-минутное окно — ключ всё равно отсекает дубль
    assert not s.append_check("Z0DEMO01", "/dev/sda", "surface_scan", "passed",
                              {"slow": 2}, dedupe_key="pid:111")
    assert s.append_check("Z0DEMO01", "/dev/sda", "surface_scan", "passed",
                          {"slow": 2}, dedupe_key="pid:222")
    assert len(s.checks("/dev/sda", kind="surface_scan")) == 2


def test_surface_scan_replay_after_restart_no_duplicate():
    """Новый экземпляр панели (рестарт) перечитывает done — строка не дублируется."""
    from ui.widgets.surface_scan_panel import SurfaceScanPanel
    _seed()
    def fresh_panel():
        return SimpleNamespace(_scan_recorded=False, _scan_meta_verified=True,
                               _device="/dev/sda", _scan_seen_pid=4242,
                               _scan_bad=[], _scan_total=10,
                               slow_block_count=lambda: 0, _places=lambda: [])
    SurfaceScanPanel._record_scan_result(fresh_panel())
    p2 = fresh_panel()                      # «рестарт»: новый экземпляр, тот же pid
    p2._scan_bad = [1, 2, 3]                # метрики другие — окно 10 минут не спасёт
    SurfaceScanPanel._record_scan_result(p2)
    assert len(cr._store.checks("/dev/sda", kind="surface_scan")) == 1


def test_recovery_partial_recorded_as_partial():
    from ui.views.safe_copy_view import _recovery_check_result
    assert _recovery_check_result("success") == "passed"
    assert _recovery_check_result("partial") == "partial"
    assert _recovery_check_result("failed") == "failed"
    assert _recovery_check_result("in_progress") == "failed"
