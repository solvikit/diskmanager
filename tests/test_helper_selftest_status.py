"""Helper smartctl-selftest-status: многострочный last_result + passed (deep-review)."""

from __future__ import annotations

import importlib.util
import json
import logging
from pathlib import Path
from unittest.mock import MagicMock, patch


_HELPER_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_SPEC = importlib.util.spec_from_file_location("diskmanager_helper_selftest", _HELPER_PATH)
_HELPER = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(_HELPER)


def _log() -> logging.Logger:
    return logging.getLogger("test_helper_selftest_status")


def _status(json_stdout: str, text_stdout: str | None = None):
    """Прогон _cmd_smartctl_selftest_status: 1-й вызов smartctl -a -j,
    2-й (опционально) — текстовый fallback для smartmontools без -j."""
    responses = [MagicMock(returncode=0, stdout=json_stdout, stderr="")]
    if text_stdout is not None:
        responses.append(
            MagicMock(returncode=0, stdout=text_stdout, stderr=""))
    calls = iter(responses)
    with patch.object(_HELPER.subprocess, "run",
                      side_effect=lambda *a, **kw: next(calls)):
        out = []
        with patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = _HELPER._cmd_smartctl_selftest_status("/dev/sdzz", _log())
    return rc, json.loads("".join(out))


FAIL_JSON = json.dumps({"ata_smart_data": {"self_test": {"status": {
    "passed": False,
    "string": "The previous self-test completed having "
              "the read element of the test failed."}}}})

OK_JSON = json.dumps({"ata_smart_data": {"self_test": {"status": {
    "passed": True,
    "string": "The previous self-test routine completed "
              "without error or no self-test has ever been run."}}}})

RUNNING_JSON = json.dumps({"ata_smart_data": {"self_test": {"status": {
    "string": "Self-test routine in progress...",
    "remaining_percent": 40}}}})

FAIL_TEXT = """\
smartctl 7.4 2023-08-01 r5530 [x86_64-linux-6.8] (local build)
Self-test execution status:      ( 121) The previous self-test completed having
                                the read element of the test failed.
Self-test polling routine:       (  10) minutes.
"""

RUNNING_TEXT = """\
smartctl 7.4 2023-08-01 r5530 [x86_64-linux-6.8] (local build)
Self-test execution status:      ( 249) Self-test routine in progress...                   40% of test remaining.
"""


def test_json_failure_status_is_captured():
    """Структурированный passed=False и строка с причиной сбоя."""
    rc, payload = _status(FAIL_JSON)
    assert rc == 0
    assert payload["passed"] is False
    assert "failed" in payload["last_result"].lower()


def test_multiline_failure_captured_in_text_fallback():
    """Без валидного JSON продолжение строки статуса всё равно попадает
    в last_result (smartmontools <7)."""
    rc, payload = _status("not-json", text_stdout=FAIL_TEXT)
    assert rc == 0
    assert payload["passed"] is None
    assert "failed" in payload["last_result"].lower()


def test_ok_status_passed_true():
    rc, payload = _status(OK_JSON)
    assert payload["passed"] is True
    assert "without error" in payload["last_result"].lower()


def test_running_detected_from_json():
    rc, payload = _status(RUNNING_JSON)
    assert payload["running"] is True
    assert payload["percent_remaining"] == 40
    assert payload["passed"] is None  # исхода ещё нет


def test_running_detected_in_text_fallback():
    rc, payload = _status("not-json", text_stdout=RUNNING_TEXT)
    assert payload["running"] is True
    assert payload["percent_remaining"] == 40


def test_single_call_when_json_valid():
    """Валидный JSON — повторный вызов smartctl не нужен (бюджет таймаута)."""
    made = []

    def run(*a, **kw):
        made.append(a)
        return MagicMock(returncode=0, stdout=OK_JSON, stderr="")

    with patch.object(_HELPER.subprocess, "run", side_effect=run):
        out = []
        with patch("sys.stdout") as mock_stdout:
            mock_stdout.write = lambda s: out.append(s)
            rc = _HELPER._cmd_smartctl_selftest_status("/dev/sdzz", _log())
    assert rc == 0
    assert len(made) == 1


# ---------------------------------------------------------------------------
# NVMe: активная самопроверка (current_self_test_operation) важнее истории
# ---------------------------------------------------------------------------

NVME_RUNNING_EMPTY_HISTORY = json.dumps({
    "nvme_self_test_log": {
        "current_self_test_operation": {
            "value": 2,
            "string": "Extended self-test in progress",
        },
        "current_self_test_completion_percent": 30,
        "table": [],
    },
})

NVME_RUNNING_WITH_HISTORY = json.dumps({
    "nvme_self_test_log": {
        "current_self_test_operation": {
            "value": 1,
            "string": "Short self-test in progress",
        },
        "current_self_test_completion_percent": 55,
        "table": [{
            "self_test_code": {"value": 1, "string": "Short"},
            "self_test_result": {
                "value": 0, "string": "Completed without error"},
            "power_on_hours": 100,
        }],
    },
})

NVME_IDLE_WITH_HISTORY = json.dumps({
    "nvme_self_test_log": {
        "current_self_test_operation": {
            "value": 0,
            "string": "No self-test in progress",
        },
        "table": [{
            "self_test_code": {"value": 2, "string": "Extended"},
            "self_test_result": {
                "value": 0, "string": "Completed without error"},
            "power_on_hours": 42,
        }],
    },
})


def test_nvme_running_with_empty_history():
    """Активный NVMe-тест без истории: running=True, а не «не запущен»."""
    rc, payload = _status(NVME_RUNNING_EMPTY_HISTORY)
    assert rc == 0
    assert payload["running"] is True
    # smartctl отдаёт ЗАВЕРШЁННЫЙ процент — API отдаёт оставшийся.
    assert payload["percent_remaining"] == 70
    assert payload["passed"] is None
    assert "in progress" in payload["last_result"].lower()


def test_nvme_running_beats_stale_success_history():
    """Активный тест поверх прежнего успешного результата: running=True,
    старый «Completed without error» не должен притвориться итогом."""
    rc, payload = _status(NVME_RUNNING_WITH_HISTORY)
    assert rc == 0
    assert payload["running"] is True
    assert payload["percent_remaining"] == 45
    assert payload["passed"] is None
    assert "in progress" in payload["last_result"].lower()


def test_nvme_idle_uses_history():
    """Нет активного теста (value=0) — результат берётся из таблицы."""
    rc, payload = _status(NVME_IDLE_WITH_HISTORY)
    assert rc == 0
    assert payload["running"] is False
    assert "completed without error" in payload["last_result"].lower()
