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


def test_listener_gets_result_and_media_mark(tmp_path):
    """Слушатель записи получает итог и метку носителя — main.py по ним
    решает, снимать ли липкое предупреждение о сбоях (круг 3)."""
    calls = []
    cr.add_recorded_listener(lambda *a: calls.append(a))
    try:
        _seed()
        cr.record_check("/dev/sda", "flash_f3", "passed",
                        media_mark="UUID-1", media_state=None)
        assert calls and calls[-1][0] == "/dev/sda"
        assert calls[-1][2] == "passed"            # result
        assert calls[-1][3] == "UUID-1"            # media_mark
    finally:
        cr._recorded_listeners.clear()


def test_scan_result_keeps_marks_across_panel_hide(tmp_path):
    """hideEvent бампит _scan_dev_gen — но метки привязаны к скану, не к
    видимости виджета: продолжающийся скан не теряет media_mark."""
    from ui.widgets.surface_scan_panel import SurfaceScanPanel
    _seed(device="/dev/sdr", serial="")
    calls = []
    p = SimpleNamespace(
        _scan_recorded=False, _scan_meta_verified=True, _device="/dev/sdr",
        _scan_media=("/dev/sdr", "5-999", "UUID-7"), _scan_dev_gen=1,
        _scan_bad=[], _scan_total=10, _scan_seen_pid=77,
        slow_block_count=lambda: 0, _places=lambda: [])
    import unittest.mock as m
    with m.patch.object(cr, "record_check",
                        lambda *a, **k: calls.append(k) or True):
        p._scan_dev_gen += 1       # hideEvent во время скана
        SurfaceScanPanel._record_scan_result(p)
    assert calls[-1]["media_mark"] == "UUID-7"
    assert calls[-1]["media_state"] == "5-999"


def test_scan_result_uses_meta_marks_when_panel_detached():
    """Панель подключилась к уже идущему скану: меток при старте нет, но
    они есть в meta-записи файла (хелпер кладёт их от старта сессии) —
    итог всё равно пишется по карте (круг 4)."""
    from ui.widgets.surface_scan_panel import SurfaceScanPanel
    _seed(device="/dev/sdr", serial="")
    calls = []
    p = SimpleNamespace(
        _scan_recorded=False, _scan_meta_verified=True, _device="/dev/sdr",
        _scan_media=None, _scan_meta_media=("5-999", "UUID-7"),
        _scan_meta_device="/dev/sdr",
        _scan_bad=[], _scan_total=10, _scan_seen_pid=77,
        slow_block_count=lambda: 0, _places=lambda: [])
    import unittest.mock as m
    with m.patch.object(cr, "record_check",
                        lambda *a, **k: calls.append(k) or True):
        SurfaceScanPanel._record_scan_result(p)
    assert calls[-1]["media_mark"] == "UUID-7"
    assert calls[-1]["media_state"] == "5-999"


def test_meta_marks_not_used_for_other_device():
    """Meta-метки применяются только к своему диску и только при
    подтверждённой сессии (_scan_meta_verified)."""
    from ui.widgets.surface_scan_panel import SurfaceScanPanel
    calls = []
    p = SimpleNamespace(
        _scan_recorded=False, _scan_meta_verified=False,
        _device="/dev/sdr", _scan_media=None,
        _scan_meta_media=("5-999", "UUID-7"), _scan_meta_device="/dev/sdr",
        _scan_bad=[], _scan_total=10, _scan_seen_pid=77,
        slow_block_count=lambda: 0, _places=lambda: [])
    import unittest.mock as m
    with m.patch.object(cr, "record_check",
                        lambda *a, **k: calls.append(k) or True):
        SurfaceScanPanel._record_scan_result(p)   # meta не подтверждена — return
    assert not calls


def test_same_dedupe_key_different_cards_both_recorded(tmp_path):
    """dedupe_key привязан к сессии скана — две карты в одном ридере с
    «тем же» ключом сессии не должны гасить друг друга: метка входит в
    область уникальности (круг 6)."""
    s = cr._store
    _seed(device="/dev/sdr", serial="READER1")   # ридер с серийником —
    assert cr.record_check("/dev/sdr", "surface_scan", "failed", {"a": 1},
                           dedupe_key="scan:77",
                           media_mark="CARD-A", media_state=None)
    assert cr.record_check("/dev/sdr", "surface_scan", "passed", {"a": 1},
                           dedupe_key="scan:77",
                           media_mark="CARD-B", media_state=None)
    assert len(s.checks_by_mark("CARD-A")) == 1
    assert len(s.checks_by_mark("CARD-B")) == 1


def test_identical_result_new_session_not_window_suppressed(tmp_path):
    """Чистая проверка → провал → та же чистая проверка за 600 с: новая
    сессия (другой dedupe_key) не глотается окном дедупликации — иначе
    предупреждение о карте не снять (круг 6)."""
    _seed(device="/dev/sdr", serial="")
    assert cr.record_check("/dev/sdr", "surface_scan", "passed", {"b": 1},
                           dedupe_key="scan:1",
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sdr", "flash_f3", "failed", {},
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sdr", "surface_scan", "passed", {"b": 1},
                           dedupe_key="scan:2",
                           media_mark="M", media_state=None)
    rows = cr._store.checks_by_mark("M")
    assert [r["result"] for r in rows][:3] == ["passed", "failed", "passed"]


def test_repeated_failure_within_window_recorded(tmp_path):
    """Провал → чистая проверка → тот же провал за 600 с: второй провал
    НЕ глотается окном дедупликации — иначе предупреждение о карте
    останется скрытым за свежей «passed» (круг 7)."""
    _seed(device="/dev/sdr", serial="R1")
    assert cr.record_check("/dev/sdr", "flash_f3", "failed", {"x": 1},
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sdr", "surface_scan", "passed", {},
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sdr", "flash_f3", "failed", {"x": 1},
                           media_mark="M", media_state=None)
    rows = cr._store.checks_by_mark("M")
    assert [r["result"] for r in rows] == ["failed", "passed", "failed"]


def test_identical_passed_within_window_still_deduped(tmp_path):
    """Дубль «passed» при перерисовке по-прежнему гасится окном."""
    _seed(device="/dev/sdr", serial="R1")
    assert cr.record_check("/dev/sdr", "benchmark", "passed", {"mb": 1},
                           media_mark="M", media_state=None)
    assert not cr.record_check("/dev/sdr", "benchmark", "passed", {"mb": 1},
                               media_mark="M", media_state=None)


def test_new_passed_after_other_kind_failure_recorded(tmp_path):
    """passed → failed другого вида → такой же passed за 600 с: второй
    passed пишется — между ними был итог другой проверки, это новый
    прогон, а не перерисовка (круг 8)."""
    _seed(device="/dev/sdr", serial="R1")
    assert cr.record_check("/dev/sdr", "benchmark", "passed", {"mb": 1},
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sdr", "flash_f3", "failed", {},
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sdr", "benchmark", "passed", {"mb": 1},
                           media_mark="M", media_state=None)
    rows = [r for r in cr._store.checks_by_mark("M")
            if r["kind"] == "benchmark"]
    assert len(rows) == 2


def test_passed_after_cross_reader_failure_recorded(tmp_path):
    """Карта ходит по ридерам: passed(ридер A) → failed(ридер B) →
    такой же passed(A) — последний не глотается: вставляющий итог
    ищется по метке через ВСЕ серийники (круг 9)."""
    _seed(device="/dev/sdr", serial="R1")
    _seed(device="/dev/sds", serial="R2")
    assert cr.record_check("/dev/sdr", "benchmark", "passed", {"mb": 1},
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sds", "flash_f3", "failed", {},
                           media_mark="M", media_state=None)
    assert cr.record_check("/dev/sdr", "benchmark", "passed", {"mb": 1},
                           media_mark="M", media_state=None)
    rows = [r for r in cr._store.checks_by_mark("M")
            if r["kind"] == "benchmark"]
    assert len(rows) == 2
