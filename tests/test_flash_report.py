"""Отчёт проверки медленной флешки: время на замер и читаемые числа."""
from core.benchmark_manager import _DEFAULT_PROFILE, _watchdog_secs
from core.check_explain import _num_text, explain


def test_first_read_waits_while_test_file_is_created(tmp_path):
    spec = _DEFAULT_PROFILE[0]
    test_file = tmp_path / "bench.bin"
    assert _watchdog_secs(spec, False, str(test_file)) == 600
    test_file.write_bytes(b"x")
    assert _watchdog_secs(spec, False, str(test_file)) == spec.runtime_secs + 60


def test_big_sector_count_is_not_scientific():
    assert _num_text(7109568) == "7109568"
    assert _num_text(1.5) == "1.5"


def test_tiny_write_speed_is_not_zero():
    res = explain({"kind": "benchmark", "result": "partial", "metrics": {
        "RND4K Q1T1": {"write_mbps": 0.0, "write_iops": 0.9}}})
    assert res.sections[0].lines[0].value.startswith("< 0.01")


def test_full_check_report_names_the_speed_test():
    res = explain({"kind": "full_check", "result": "passed", "metrics": {
        "verdict": "ok", "steps": {"benchmark": {
            "status": "ok", "summary": "-", "test": "SEQ1M Q1T1",
            "latency_us": 500}}}})
    labels = [ln.label for s in res.sections for ln in s.lines]
    assert any(x.endswith("· SEQ1M Q1T1") for x in labels)


def test_disk_without_data_yet_has_no_warning_triangle():
    from ui.widgets.disk_card import _ICON_BY_STATUS
    assert _ICON_BY_STATUS["Unknown"] == "dialog-information"
