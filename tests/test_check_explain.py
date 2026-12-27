"""core/check_explain.py — расшифровка строки истории проверок (задача R2).

Формат row — как у HistoryStore.checks(): id, serial, device, kind, result,
started_at, poh, source, metrics (уже разобранный dict).
"""
from __future__ import annotations

from core.check_explain import compare, explain


def _row(kind="surface_scan", result="passed", metrics=None, **kw):
    row = {"id": 1, "serial": "Z0DEMO01", "device": "/dev/sda", "kind": kind,
           "result": result, "started_at": "2026-01-10T12:00:00+00:00",
           "poh": 5000, "source": "app", "metrics": metrics or {}}
    row.update(kw)
    return row


def _line(ex, key):
    for s in ex.sections:
        for ln in s.lines:
            if ln.key == key:
                return ln
    return None


# ---------------------------------------------------------------------------
# surface_scan
# ---------------------------------------------------------------------------

def test_surface_scan_ok():
    ex = explain(_row(metrics={"slow_blocks": 0, "bad_sectors": 0,
                               "total_blocks": 1000}))
    assert ex.verdict == "ok"
    assert ex.kind_title == "Проверка поверхности"
    assert _line(ex, "bad_sectors").value == "0"
    assert _line(ex, "bad_sectors").state == "ok"
    assert _line(ex, "bad_sectors").worse_if == "up"


def test_surface_scan_attention_on_slow_blocks():
    ex = explain(_row(metrics={"slow_blocks": 7, "bad_sectors": 0,
                               "total_blocks": 1000}))
    assert ex.verdict == "attention"
    assert _line(ex, "slow_blocks").state == "warn"


def test_surface_scan_problem_even_on_single_bad_sector():
    ex = explain(_row(result="failed",
                      metrics={"slow_blocks": 0, "bad_sectors": 1,
                               "total_blocks": 1000}))
    assert ex.verdict == "problem"
    assert _line(ex, "bad_sectors").state == "fail"


def test_surface_scan_slow_hint_uses_classify_threshold():
    """Число в подсказке — из BUCKET_BOUNDS_MS, а не вписано вручную."""
    from core.surface_scan import BUCKET_BOUNDS_MS
    ex = explain(_row(metrics={"slow_blocks": 3, "bad_sectors": 0}))
    hint = _line(ex, "slow_blocks").hint
    assert str(int(BUCKET_BOUNDS_MS[3])) in hint


# ---------------------------------------------------------------------------
# badblocks
# ---------------------------------------------------------------------------

def test_badblocks_ok():
    ex = explain(_row(kind="badblocks",
                      metrics={"bad_blocks": 0, "exit_code": 0}))
    assert ex.verdict == "ok"


def test_badblocks_problem_on_bad_blocks():
    ex = explain(_row(kind="badblocks", result="failed",
                      metrics={"bad_blocks": 1, "exit_code": 0}))
    assert ex.verdict == "problem"


def test_badblocks_incomplete_on_nonzero_exit():
    ex = explain(_row(kind="badblocks", result="failed",
                      metrics={"bad_blocks": 0, "exit_code": 3}))
    assert ex.verdict == "incomplete"


def test_badblocks_aborted_result_is_incomplete():
    ex = explain(_row(kind="badblocks", result="aborted",
                      metrics={"bad_blocks": 0, "exit_code": None}))
    assert ex.verdict == "incomplete"


# ---------------------------------------------------------------------------
# selftest_*
# ---------------------------------------------------------------------------

def test_selftest_passed():
    ex = explain(_row(kind="selftest_short",
                      metrics={"text": "Completed without error",
                               "date_estimated": True},
                      source="disk"))
    assert ex.verdict == "ok"
    assert ex.estimated_date is True
    assert "примерная" in ex.meaning


def test_selftest_failed():
    ex = explain(_row(kind="selftest_long", result="failed",
                      metrics={"text": "read failure"},
                      source="disk"))
    assert ex.verdict == "problem"
    assert ex.estimated_date is True  # записи с диска — всегда примерная дата


def test_selftest_aborted_is_incomplete():
    ex = explain(_row(kind="selftest_conveyance", result="aborted",
                      metrics={"text": "Aborted by host"}))
    assert ex.verdict == "incomplete"
    assert ex.estimated_date is False  # записан приложением — дата точная


# ---------------------------------------------------------------------------
# benchmark
# ---------------------------------------------------------------------------

_BENCH = {"SEQ1M Q8T1": {"read_mbps": 150.0, "write_mbps": 140.0,
                        "latency_us": 800},
          "RND4K Q1T1": {"read_iops": 9000}}


def test_benchmark_is_info_and_keys_are_flat():
    ex = explain(_row(kind="benchmark", result="info", metrics=_BENCH))
    assert ex.verdict == "info"
    assert _line(ex, "SEQ1M Q8T1.read_mbps").worse_if == "down"
    assert _line(ex, "SEQ1M Q8T1.latency_us").worse_if == "up"
    assert _line(ex, "RND4K Q1T1.read_iops").worse_if == "down"


def test_benchmark_norm_is_dash_without_transport():
    """В строке истории нет transport — эталон честно показываем как «—»."""
    ex = explain(_row(kind="benchmark", result="info", metrics=_BENCH))
    assert _line(ex, "SEQ1M Q8T1.read_mbps").norm == "—"


# ---------------------------------------------------------------------------
# recovery
# ---------------------------------------------------------------------------

def test_recovery_passed():
    ex = explain(_row(kind="recovery",
                      metrics={"rescued_bytes": 5_000_000_000,
                               "read_errors": 0, "bad_sector_bytes": 0,
                               "duration_seconds": 120}))
    assert ex.verdict == "ok"
    assert "скопир" in (ex.headline + ex.verdict_title).lower()


def test_recovery_attention_on_read_errors():
    ex = explain(_row(kind="recovery", result="partial",
                      metrics={"rescued_bytes": 4_000_000_000,
                               "read_errors": 12, "bad_sector_bytes": 1048576,
                               "duration_seconds": 300}))
    assert ex.verdict == "attention"
    # байты — в понятных единицах, не голое число
    assert "МБ" in ex.meaning or "МБ" in ex.advice or "МБ" in _line(
        ex, "bad_sector_bytes").value


def test_recovery_failed_is_problem():
    ex = explain(_row(kind="recovery", result="failed",
                      metrics={"rescued_bytes": 0, "read_errors": 5,
                               "bad_sector_bytes": 512, "duration_seconds": 10}))
    assert ex.verdict == "problem"


# ---------------------------------------------------------------------------
# full_check
# ---------------------------------------------------------------------------

_FC = {"verdict": "attention",
       "steps": {"surface": {"status": "OK", "summary": "Поверхность чистая",
                             "bad_sectors": 0},
                 "selftest_short": {"status": "WARN",
                                    "summary": "Есть старые ошибки"}},
       "duration_s": 305, "stopped_by_user": False}


def test_full_check_uses_metrics_verdict():
    ex = explain(_row(kind="full_check", result="warning", metrics=_FC))
    assert ex.verdict == "attention"
    results = next(s for s in ex.sections if s.title == "Результаты проверок")
    states = {ln.label: ln.state for ln in results.lines}
    assert states["Проверка поверхности"] == "ok"  # alias surface→surface_scan
    assert states["Самопроверка (короткая)"] == "warn"
    found = next(s for s in ex.sections if s.title == "Что обнаружено")
    assert [ln.label for ln in found.lines] == ["Самопроверка (короткая)"]


def test_full_check_incomplete():
    ex = explain(_row(kind="full_check", result="aborted",
                      metrics={"verdict": "incomplete", "steps": {},
                               "duration_s": 5, "stopped_by_user": True}))
    assert ex.verdict == "incomplete"


def test_full_check_llm_explanation_rendered():
    fc = {"verdict": "ok", "duration_s": 60, "stopped_by_user": False,
          "steps": {"prognosis": {"status": "OK", "summary": "риск низкий",
                                  "risk": "Low",
                                  "llm_explanation": "диск здоров"}}}
    ex = explain(_row(kind="full_check", result="passed", metrics=fc))
    sec = next(s for s in ex.sections if s.title == "Результаты проверок")
    line = next(l for l in sec.lines if l.label == "Объяснение ИИ")
    assert line.value == "диск здоров" and line.state == "info"


def test_full_check_verdict_fallback_to_result():
    ex = explain(_row(kind="full_check", result="passed",
                      metrics={"steps": {}, "duration_s": 10}))
    assert ex.verdict == "ok"


# ---------------------------------------------------------------------------
# flash_f3
# ---------------------------------------------------------------------------

def test_flash_f3_ok():
    ex = explain(_row(kind="flash_f3",
                      metrics={"ok_sectors": 1000, "lost_sectors": 0,
                               "ok_h": "512 МБ", "lost_h": "0 Б",
                               "read_speed": "20 МБ/с",
                               "write_speed": "10 МБ/с"}))
    assert ex.verdict == "ok"
    assert ex.kind_title == "Проверка флешки на подделку"
    assert _line(ex, "lost_sectors").state == "ok"
    assert _line(ex, "lost_sectors").worse_if == "up"
    assert _line(ex, "ok_sectors").worse_if == "down"


def test_flash_f3_problem_on_single_lost_sector():
    ex = explain(_row(kind="flash_f3", result="failed",
                      metrics={"ok_sectors": 999, "lost_sectors": 1,
                               "lost_h": "512 Б"}))
    assert ex.verdict == "problem"
    assert _line(ex, "lost_sectors").state == "fail"


def test_flash_f3_aborted_is_incomplete():
    ex = explain(_row(kind="flash_f3", result="aborted",
                      metrics={"ok_sectors": 10, "lost_sectors": 0}))
    assert ex.verdict == "incomplete"


# ---------------------------------------------------------------------------
# seek_test
# ---------------------------------------------------------------------------

def test_seek_test_ok():
    ex = explain(_row(kind="seek_test",
                      metrics={"count": 500, "errors": 0, "min_ms": 2.0,
                               "avg_ms": 8.0, "p50_ms": 7.0,
                               "p95_ms": 14.0, "max_ms": 20.0,
                               "pattern": "random"}))
    assert ex.verdict == "ok"
    assert _line(ex, "errors").state == "ok"
    assert _line(ex, "p95_ms").worse_if == "up"


def test_seek_test_problem_on_errors():
    ex = explain(_row(kind="seek_test", result="warning",
                      metrics={"count": 500, "errors": 2, "p50_ms": 7.0,
                               "p95_ms": 14.0}))
    assert ex.verdict == "problem"
    assert _line(ex, "errors").state == "fail"


def test_seek_test_attention_on_spread():
    ex = explain(_row(kind="seek_test", result="warning",
                      metrics={"count": 500, "errors": 0, "p50_ms": 7.0,
                               "p95_ms": 25.0}))
    assert ex.verdict == "attention"
    assert _line(ex, "p95_ms").state == "warn"


# ---------------------------------------------------------------------------
# read_zones
# ---------------------------------------------------------------------------

def test_read_zones_clean_is_info():
    ex = explain(_row(kind="read_zones", result="info",
                      metrics={"hpa_enabled": 0, "dco_available": 1,
                               "sec_supported": 1, "sec_enabled": 0,
                               "sec_locked": 0, "sec_frozen": 0,
                               "sec_expired": 0}))
    assert ex.verdict == "info"
    assert _line(ex, "hpa_enabled").state == "ok"


def test_read_zones_attention_on_hpa():
    ex = explain(_row(kind="read_zones", result="warning",
                      metrics={"hpa_enabled": 1, "hpa_max_current": 100,
                               "hpa_max_native": 200, "sec_locked": 0,
                               "sec_expired": 0}))
    assert ex.verdict == "attention"
    assert _line(ex, "hpa_enabled").state == "warn"
    assert _line(ex, "hpa_max_native").value == "200"


def test_read_zones_attention_on_locked():
    ex = explain(_row(kind="read_zones", result="warning",
                      metrics={"hpa_enabled": 0, "sec_locked": 1,
                               "sec_expired": 0}))
    assert ex.verdict == "attention"


# ---------------------------------------------------------------------------
# interface_test — проверка порта и действие над очередью
# ---------------------------------------------------------------------------

def test_interface_check_ok():
    ex = explain(_row(kind="interface_test",
                      metrics={"crc_errors": 0, "e2e_errors": 0,
                               "kernel_events": 0, "reason": "none"}))
    assert ex.verdict == "ok"
    assert _line(ex, "crc_errors").worse_if == "up"


def test_interface_check_problem_on_growing_crc():
    ex = explain(_row(kind="interface_test", result="failed",
                      metrics={"crc_errors": 40, "e2e_errors": 0,
                               "kernel_events": 0, "reason": "cable"}))
    assert ex.verdict == "problem"
    assert _line(ex, "crc_errors").state == "warn"


def test_interface_check_without_reason_uses_result():
    ex = explain(_row(kind="interface_test", result="warning",
                      metrics={"crc_errors": 0, "e2e_errors": 0,
                               "kernel_events": 3}))
    assert ex.verdict == "attention"


def test_interface_action_qd_limit():
    ex = explain(_row(kind="interface_test",
                      metrics={"action": "qd_limit", "depth": 1,
                               "prev_depth": 32, "error": ""}))
    assert ex.verdict == "ok"
    assert "очеред" in ex.headline.lower()
    assert _line(ex, "prev_depth").value == "32"


def test_interface_action_qd_restore_failed():
    ex = explain(_row(kind="interface_test", result="failed",
                      metrics={"action": "qd_restore", "depth": None,
                               "prev_depth": 32, "error": "helper_fail"}))
    assert ex.verdict == "problem"


# ---------------------------------------------------------------------------
# error_log
# ---------------------------------------------------------------------------

def test_error_log_empty_is_ok():
    ex = explain(_row(kind="error_log",
                      metrics={"lines": 0, "entries": 0}))
    assert ex.verdict == "ok"
    assert _line(ex, "entries").state == "ok"


def test_error_log_attention_on_entries():
    ex = explain(_row(kind="error_log", result="warning",
                      metrics={"lines": 12, "entries": 3}))
    assert ex.verdict == "attention"
    assert _line(ex, "entries").state == "warn"


def test_error_log_failed_is_problem():
    # repair_view пишет другой набор ключей: entries + log_chars
    ex = explain(_row(kind="error_log", result="failed",
                      metrics={"entries": 0, "log_chars": 0}))
    assert ex.verdict == "problem"


def test_error_log_raw_output_is_info():
    ex = explain(_row(kind="error_log", result="info",
                      metrics={"lines": 20}))
    assert ex.verdict == "info"


# ---------------------------------------------------------------------------
# fs_check / fs_repair
# ---------------------------------------------------------------------------

def test_fs_check_ok():
    ex = explain(_row(kind="fs_check",
                      metrics={"tool": "e2fsck", "returncode": 0,
                               "uncorrected_errors": 0, "error": ""}))
    assert ex.verdict == "ok"


def test_fs_check_attention_on_fixable():
    ex = explain(_row(kind="fs_check", result="warning",
                      metrics={"tool": "e2fsck", "returncode": 1,
                               "uncorrected_errors": 0, "error": ""}))
    assert ex.verdict == "attention"


def test_fs_check_problem_on_uncorrected():
    ex = explain(_row(kind="fs_check", result="failed",
                      metrics={"tool": "e2fsck", "returncode": 4,
                               "uncorrected_errors": 1,
                               "error": "fsck_uncorrected"}))
    assert ex.verdict == "problem"
    assert _line(ex, "uncorrected_errors").state == "fail"


def test_fs_repair_done():
    ex = explain(_row(kind="fs_repair",
                      metrics={"tool": "e2fsck", "returncode": 0,
                               "uncorrected_errors": 0, "error": ""}))
    assert ex.verdict == "ok"
    assert "исправ" in (ex.headline + ex.verdict_title).lower()


def test_fs_repair_failed():
    ex = explain(_row(kind="fs_repair", result="failed",
                      metrics={"tool": "xfs_repair", "returncode": 1,
                               "uncorrected_errors": 1,
                               "error": "fsck_failed"}))
    assert ex.verdict == "problem"


# ---------------------------------------------------------------------------
# firmware_check
# ---------------------------------------------------------------------------

def test_firmware_up_to_date():
    ex = explain(_row(kind="firmware_check",
                      metrics={"state": "up_to_date",
                               "current_version": "1.2",
                               "latest_version": "", "updates_available": 0,
                               "critical_updates": 0}))
    assert ex.verdict == "ok"


def test_firmware_critical_update_is_attention():
    ex = explain(_row(kind="firmware_check", result="warning",
                      metrics={"state": "update_available",
                               "current_version": "1.2",
                               "latest_version": "1.3",
                               "updates_available": 2,
                               "critical_updates": 1}))
    assert ex.verdict == "attention"
    assert _line(ex, "critical_updates").state == "warn"


def test_firmware_no_releases_is_info():
    ex = explain(_row(kind="firmware_check", result="info",
                      metrics={"state": "no_releases",
                               "current_version": "1.2",
                               "updates_available": 0,
                               "critical_updates": 0}))
    assert ex.verdict == "info"


# ---------------------------------------------------------------------------
# latency
# ---------------------------------------------------------------------------

def test_latency_fast_is_ok():
    ex = explain(_row(kind="latency",
                      metrics={"await_ms": 5.2, "verdict": "fast"}))
    assert ex.verdict == "ok"
    assert _line(ex, "await_ms").worse_if == "up"


def test_latency_slow_is_attention():
    ex = explain(_row(kind="latency", result="warning",
                      metrics={"await_ms": 480.0, "verdict": "slow"}))
    assert ex.verdict == "attention"
    assert _line(ex, "await_ms").state == "warn"


def test_latency_unknown_is_info():
    ex = explain(_row(kind="latency", result="info",
                      metrics={"await_ms": None, "verdict": "unknown"}))
    assert ex.verdict == "info"


# ---------------------------------------------------------------------------
# remap
# ---------------------------------------------------------------------------

def test_remap_attention_on_remapped():
    ex = explain(_row(kind="remap",
                      metrics={"sectors": 10, "processed": 10,
                               "remapped": 3, "skipped": 7, "failed": 0}))
    assert ex.verdict == "attention"
    assert _line(ex, "remapped").worse_if == "up"
    assert "3" in ex.headline


def test_remap_problem_on_failed():
    ex = explain(_row(kind="remap", result="failed",
                      metrics={"sectors": 10, "processed": 10,
                               "remapped": 2, "skipped": 6, "failed": 2}))
    assert ex.verdict == "problem"
    assert _line(ex, "failed").state == "fail"


def test_remap_aborted_is_incomplete():
    ex = explain(_row(kind="remap", result="aborted",
                      metrics={"sectors": 10, "processed": 4,
                               "remapped": 1, "skipped": 3, "failed": 0}))
    assert ex.verdict == "incomplete"
    assert "4" in ex.headline and "10" in ex.headline


def test_remap_all_skipped_is_ok():
    ex = explain(_row(kind="remap",
                      metrics={"sectors": 5, "processed": 5,
                               "remapped": 0, "skipped": 5, "failed": 0}))
    assert ex.verdict == "ok"


# ---------------------------------------------------------------------------
# hw_reset
# ---------------------------------------------------------------------------

def test_hw_reset_answered():
    ex = explain(_row(kind="hw_reset",
                      metrics={"reset_type": "sg-reset,nvme-reset",
                               "returncode": 0, "steps": 4,
                               "executed": 2, "answered": 1}))
    assert ex.verdict == "ok"
    assert "2" in ex.headline
    assert _line(ex, "answered").state == "ok"


def test_hw_reset_no_answer_is_problem():
    ex = explain(_row(kind="hw_reset", result="failed",
                      metrics={"reset_type": "sg-reset", "returncode": 1,
                               "steps": 4, "executed": 4, "answered": 0}))
    assert ex.verdict == "problem"
    assert _line(ex, "answered").state == "fail"


def test_hw_reset_aborted_is_incomplete():
    ex = explain(_row(kind="hw_reset", result="aborted",
                      metrics={"reset_type": "sg-reset", "returncode": 0,
                               "steps": 4, "executed": 1, "answered": 0}))
    assert ex.verdict == "incomplete"


def test_hw_reset_single_step_from_repair_view():
    # repair_view пишет только reset_type/returncode — без лестницы
    ex = explain(_row(kind="hw_reset",
                      metrics={"reset_type": "nvme-reset",
                               "returncode": 0}))
    assert ex.verdict == "ok"


# ---------------------------------------------------------------------------
# общий отчёт и битые данные
# ---------------------------------------------------------------------------

def test_unknown_kind_goes_generic():
    ex = explain(_row(kind="weird_known_kind",
                      metrics={"fake_bytes": 1024, "note": "ok"}))
    assert ex.verdict == "ok"                      # по result=passed
    assert ex.kind_title == "weird_known_kind"
    assert _line(ex, "fake_bytes").value == "1024"


def test_unknown_kind_title_is_raw_key():
    ex = explain(_row(kind="weird_kind", metrics={"x": 1}))
    assert ex.kind_title == "weird_kind"


def test_empty_metrics_is_info_not_crash():
    for kind in ("surface_scan", "badblocks", "benchmark", "recovery",
                 "selftest_short", "full_check", "weird",
                 "flash_f3", "seek_test", "read_zones", "interface_test",
                 "error_log", "fs_check", "fs_repair", "firmware_check",
                 "latency", "remap", "hw_reset"):
        ex = explain(_row(kind=kind, metrics={}))
        assert ex.verdict == "info", kind


def test_broken_metrics_is_info_not_crash():
    ex = explain(_row(metrics={"bad_sectors": "abc", "slow_blocks": 0}))
    assert ex.verdict == "info"
    ex = explain(_row(metrics="oops"))
    assert ex.verdict == "info"
    ex = explain({})
    assert ex.verdict == "info"
    # строки вместо чисел в новых видах — тоже «info», без падения
    for kind, metrics in (
            ("flash_f3", {"lost_sectors": "abc"}),
            ("seek_test", {"p95_ms": "oops"}),
            ("read_zones", {"hpa_enabled": "yes?"}),
            ("error_log", {"entries": "many"}),
            ("fs_check", {"returncode": "n/a"}),
            ("firmware_check", {"updates_available": "some"}),
            ("latency", {"await_ms": "slow"}),
            ("remap", {"remapped": "few"}),
            ("hw_reset", {"answered": "maybe"})):
        ex = explain(_row(kind=kind, metrics=metrics))
        assert ex.verdict == "info", kind


# ---------------------------------------------------------------------------
# compare
# ---------------------------------------------------------------------------

def test_compare_worse_better_same():
    now = explain(_row(result="failed",
                       metrics={"slow_blocks": 5, "bad_sectors": 3,
                                "total_blocks": 1000}))
    prev = _row(metrics={"slow_blocks": 5, "bad_sectors": 1,
                         "total_blocks": 1000})
    out = {line.key: (was, became, d)
           for line, was, became, d in compare(now, prev)}
    assert out["bad_sectors"][2] == "worse"   # 1 → 3, worse_if=up
    assert out["bad_sectors"][0] == "1"
    assert out["bad_sectors"][1] == "3"
    assert out["slow_blocks"][2] == "same"    # 5 → 5
    assert "total_blocks" not in out          # worse_if не задан


def test_compare_benchmark_speed_down_is_better():
    now = explain(_row(kind="benchmark", result="info",
                       metrics={"T": {"read_mbps": 120.0,
                                      "latency_us": 900}}))
    prev = _row(kind="benchmark", result="info",
                metrics={"T": {"read_mbps": 100.0, "latency_us": 700}})
    out = {t[0].key: t[3] for t in compare(now, prev)}
    assert out["T.read_mbps"] == "better"     # скорость выросла
    assert out["T.latency_us"] == "worse"     # задержка выросла


def test_compare_without_previous_is_empty():
    now = explain(_row(metrics={"bad_sectors": 1}))
    assert compare(now, {}) == []
    assert compare(now, {"metrics": "oops"}) == []


# ---------------------------------------------------------------------------
# словарь запрещённых терминов
# ---------------------------------------------------------------------------

_BANNED = ("lba", "smart", "errno")


def test_no_jargon_in_meaning_and_advice():
    rows = [
        _row(metrics={"slow_blocks": 5, "bad_sectors": 1}),
        _row(metrics={"slow_blocks": 0, "bad_sectors": 0}),
        _row(kind="badblocks", result="failed",
             metrics={"bad_blocks": 2, "exit_code": 0}),
        _row(kind="selftest_long", result="failed",
             metrics={"text": "read failure"}, source="disk"),
        _row(kind="benchmark", result="info", metrics=_BENCH),
        _row(kind="recovery", result="partial",
             metrics={"rescued_bytes": 1, "read_errors": 3,
                      "bad_sector_bytes": 512, "duration_seconds": 5}),
        _row(kind="full_check", result="warning", metrics=_FC),
        _row(kind="flash_f3", result="failed",
             metrics={"ok_sectors": 1, "lost_sectors": 1}),
        _row(kind="seek_test", result="warning",
             metrics={"count": 10, "errors": 1, "p50_ms": 1.0,
                      "p95_ms": 5.0}),
        _row(kind="read_zones", result="warning",
             metrics={"hpa_enabled": 1, "sec_locked": 0,
                      "sec_expired": 0}),
        _row(kind="interface_test", result="failed",
             metrics={"crc_errors": 5, "reason": "cable"}),
        _row(kind="interface_test",
             metrics={"action": "qd_limit", "depth": 1,
                      "prev_depth": 32}),
        _row(kind="error_log", result="warning",
             metrics={"lines": 3, "entries": 3}),
        _row(kind="fs_check", result="failed",
             metrics={"tool": "e2fsck", "returncode": 4,
                      "uncorrected_errors": 1, "error": "fsck_failed"}),
        _row(kind="fs_repair",
             metrics={"tool": "e2fsck", "returncode": 0,
                      "uncorrected_errors": 0, "error": ""}),
        _row(kind="firmware_check", result="warning",
             metrics={"state": "update_available", "critical_updates": 1}),
        _row(kind="latency", result="warning",
             metrics={"await_ms": 400.0, "verdict": "slow"}),
        _row(kind="remap", result="failed",
             metrics={"sectors": 2, "processed": 2, "remapped": 0,
                      "skipped": 0, "failed": 2}),
        _row(kind="hw_reset", result="failed",
             metrics={"reset_type": "sg-reset", "returncode": 1,
                      "steps": 4, "executed": 4, "answered": 0}),
    ]
    for row in rows:
        ex = explain(row)
        text = (ex.meaning + " " + ex.advice).lower()
        for w in _BANNED:
            assert w not in text, f"{row['kind']}: в тексте термин {w!r}"


def test_full_check_passport_and_failed_attribute():
    """Паспорт с серийным номером — в шапке; проваленный атрибут виден всегда."""
    fc = {"verdict": "attention", "steps": {}, "passport": [{
        "model": "ST500", "power_on_hours": 100, "error_count": 2,
        "error_hours": [90],
        "attributes": [[184, "End-to-End_Error", 94, 94, 99, 6, True],
                       [188, "Command_Timeout", 100, 98, 0, 85900656745, False]],
    }]}
    ex = explain(_row(kind="full_check", metrics=fc, serial="TESTSN01"))
    head = next(s for s in ex.sections if s.header)
    assert "TESTSN01" in [ln.value for ln in head.lines]
    health = next(s for s in ex.sections if s.title == "Здоровье диска")
    values = {ln.value: ln.state for ln in health.lines}
    assert values["6"] == "fail"
    assert values["105"] == "fail"  # младшее слово raw; ≥10 — красный, как в мониторинге


def _health(passport, steps=None):
    ex = explain(_row(kind="full_check", metrics={
        "verdict": "attention", "steps": steps or {}, "passport": [passport]}))
    return ex, {s.title: {ln.label: ln for ln in s.lines} for s in ex.sections}


def test_same_number_does_not_hide_other_problem():
    """Запись в журнале «1» не должна прятать сектор под подозрением «1»."""
    _ex, sec = _health(
        {"error_count": 1, "attributes": [
            [197, "Current_Pending_Sector", 100, 100, 0, 1, False]]},
        {"error_log": {"status": "WARN", "summary": "записей: 1", "count": 1}})
    found = sec["Что обнаружено"]
    assert "Сектора под подозрением" in found
    assert "Записей об ошибках за всю жизнь диска" not in found   # повтор шага


def test_health_follows_monitoring_rules():
    """Пороги отчёта — те же, что у общего статуса диска."""
    realloc = [[5, "Reallocated_Sector_Ct", 100, 100, 10, 3, False]]
    label = "Переназначенные сектора"
    for growing, state in ((False, "info"), (None, "warn"), (True, "warn")):
        _ex, sec = _health({"attributes": realloc,
                            "growing": {"realloc_growing": growing}})
        assert sec["Здоровье диска"][label].state == state
    _ex, sec = _health({"temperature_c": 47, "attributes": realloc})
    assert sec["Здоровье диска"]["Температура"].state == "warn"   # SATA: с 45 °C


def test_smart_raw_decoded_only_when_name_matches():
    _ex, sec = _health({"model": "WDC WD10", "attributes": [
        [190, "SATA_Error_Ct", 100, 100, 0, 300, False],
        [194, "Temperature_Celsius", 100, 100, 0, 0x2D0000001E, False],
        [188, "Command_Timeout", 100, 100, 0, 65536, False]]})
    smart = sec["Все показатели SMART"]
    assert smart["190 · SATA_Error_Ct"].value == "300"
    assert smart["194 · Temperature_Celsius"].value.startswith("30 °C")
    assert smart["188 · Command_Timeout"].value == "65536"


def test_full_check_keeps_all_measured_numbers():
    def row(write, lost):
        return _row(kind="full_check", metrics={"verdict": "ok", "steps": {
            "benchmark": {"status": "OK", "summary": "ok", "read_mbps": 500,
                          "write_mbps": write, "read_iops": 0,
                          "latency_us": 90},
            "flash_f3": {"status": "OK", "summary": "ok",
                         "ok_sectors": 10, "lost_sectors": lost},
            "surface": {"status": "OK", "summary": "ok", "bad": 0, "slow": 2}}})
    now, prev = row(200, 5), row(400, 0)
    keys = {ln.key for s in explain(now).sections for ln in s.lines}
    assert {"steps.benchmark.write_mbps", "steps.benchmark.latency_us",
            "steps.flash_f3.lost_sectors", "steps.surface.slow"} <= keys
    assert "steps.benchmark.read_iops" not in keys      # 0 — не измеряли
    diff = {ln.key: d for ln, _a, _b, d in compare(explain(now), prev)}
    assert diff["steps.benchmark.write_mbps"] == "worse"
    assert diff["steps.flash_f3.lost_sectors"] == "worse"
