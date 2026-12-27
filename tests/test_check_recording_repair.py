"""R0b: запись итогов проверок из RepairView (error_log, hw_reset).

record_check импортируется внутри обработчиков — подменяем атрибут
модуля core.check_recorder.
"""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


def _record_spy(monkeypatch):
    """Подменить record_check шпионом; вернуть список вызовов."""
    recorded = []
    import core.check_recorder as cr
    monkeypatch.setattr(
        cr, "record_check",
        lambda *a, **kw: recorded.append((a, kw)) or True)
    return recorded


def _view():
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    return RepairView(DeviceStateStore())


# ---------------------------------------------------------------------------
# error_log — _on_error_log_finished
# ---------------------------------------------------------------------------

def test_error_log_sg_stdout_recorded_as_info(monkeypatch):
    """sg_logs отдал сырые страницы журнала → записано 'info'."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/sda"
        view._on_error_log_finished(
            {"ok": True, "returncode": 0,
             "stdout": "Error counter page:\n  read   0"})
        assert len(recorded) == 1
        args, _ = recorded[0]
        assert args[0] == "/dev/sda"
        assert args[1] == "error_log"
        assert args[2] == "info"
        assert args[3]["entries"] == 0
        assert args[3]["log_chars"] > 0
    finally:
        view.close()
        view.deleteLater()


def test_error_log_nvme_entries_recorded_as_warning(monkeypatch):
    """NVMe data с записями об ошибках → 'warning', entries из data."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/nvme0n1"
        view._on_error_log_finished({
            "ok": True, "returncode": 0,
            "stdout": "{...}",
            "data": {"errors": [{"error_count": 0, "status_field": 1},
                                {"error_count": 1, "status_field": 2}]},
        })
        assert len(recorded) == 1
        args, _ = recorded[0]
        assert args[1] == "error_log"
        assert args[2] == "warning"
        assert args[3]["entries"] == 2
    finally:
        view.close()
        view.deleteLater()


def test_error_log_nvme_no_entries_recorded_as_passed(monkeypatch):
    """NVMe data без записей об ошибках → 'passed'."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/nvme0n1"
        view._on_error_log_finished({
            "ok": True, "returncode": 0,
            "stdout": "{}",
            "data": {"errors": []},
        })
        args, _ = recorded[0]
        assert args[1] == "error_log"
        assert args[2] == "passed"
        assert args[3]["entries"] == 0
    finally:
        view.close()
        view.deleteLater()


def test_error_log_empty_recorded_as_passed(monkeypatch):
    """Пустой журнал (ни stdout, ни stderr) → 'passed'."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/sda"
        view._on_error_log_finished({"ok": True, "returncode": 0, "stdout": ""})
        args, _ = recorded[0]
        assert args[1] == "error_log"
        assert args[2] == "passed"
        assert args[3]["entries"] == 0
        assert args[3]["log_chars"] == 0
    finally:
        view.close()
        view.deleteLater()


def test_error_log_command_failed_recorded_as_failed(monkeypatch):
    """Команда дошла до диска и вернула ошибку (stderr без stdout) → 'failed'."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/sda"
        view._on_error_log_finished({
            "ok": False, "returncode": 1, "code": 1,
            "stdout": "", "stderr": "sg_logs: illegal request",
        })
        args, _ = recorded[0]
        assert args[1] == "error_log"
        assert args[2] == "failed"
    finally:
        view.close()
        view.deleteLater()


def test_error_log_exec_error_not_recorded(monkeypatch):
    """res.error (helper/pkexec/auth) — ошибка выполнения, не пишется."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/sda"
        view._on_error_log_finished({"error": "helper_auth_denied"})
        view._on_error_log_finished({"error": "helper_not_found"})
        view._on_error_log_finished({"error": "helper_timeout"})
        assert recorded == []
    finally:
        view.close()
        view.deleteLater()


def test_error_log_uses_launched_device(monkeypatch):
    """Диск сменили, пока читался журнал — запись на исходный диск."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._errlog_device = "/dev/sda"   # захвачено при запуске
        view._current_path = "/dev/sdb"    # выбор сменился до ответа
        view._on_error_log_finished(
            {"ok": True, "returncode": 0, "stdout": "log"})
        assert recorded[0][0][0] == "/dev/sda"
    finally:
        view.close()
        view.deleteLater()


# ---------------------------------------------------------------------------
# hw_reset — _on_hw_reset_finished
# ---------------------------------------------------------------------------

def test_hw_reset_ok_recorded_as_passed(monkeypatch):
    """Сброс выполнен → 'passed', в metrics тип сброса и returncode."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/sda"
        view._hw_reset_type = "sg-reset"
        view._log_dmesg_after_reset = lambda: None
        view._on_hw_reset_finished({"ok": True, "returncode": 0})
        assert len(recorded) == 1
        args, _ = recorded[0]
        assert args[0] == "/dev/sda"
        assert args[1] == "hw_reset"
        assert args[2] == "passed"
        assert args[3]["reset_type"] == "sg-reset"
        assert args[3]["returncode"] == 0
        assert view._hw_reset_type is None
    finally:
        view.close()
        view.deleteLater()


def test_hw_reset_command_failed_recorded_as_failed(monkeypatch):
    """Команда сброса выполнилась и вернула ошибку → 'failed'."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/sda"
        view._hw_reset_type = "sata-soft-plug"
        view._log_dmesg_after_reset = lambda: None
        view._on_hw_reset_finished({
            "ok": False, "returncode": 1, "stderr": "write failed",
        })
        args, _ = recorded[0]
        assert args[1] == "hw_reset"
        assert args[2] == "failed"
        assert args[3]["reset_type"] == "sata-soft-plug"
        assert args[3]["returncode"] == 1
    finally:
        view.close()
        view.deleteLater()


def test_hw_reset_exec_error_not_recorded(monkeypatch):
    """res.error (отказ helper, лок, монтирование) — действие не выполнялось."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._current_path = "/dev/sda"
        view._log_dmesg_after_reset = lambda: None
        for res in ({"ok": False, "error": "helper_auth_denied"},
                    {"ok": False, "error": "device_mounted"},
                    {"ok": False, "error": "device_busy"},
                    {"error": "helper_timeout"}):
            view._on_hw_reset_finished(res)
        assert recorded == []
    finally:
        view.close()
        view.deleteLater()


def test_hw_reset_uses_launched_device(monkeypatch):
    """Диск сменили во время лестницы сброса — запись на исходный диск."""
    recorded = _record_spy(monkeypatch)
    view = _view()
    try:
        view._hw_reset_device = "/dev/sda"   # захвачено при запуске
        view._hw_reset_type = "sg-reset"
        view._current_path = "/dev/sdb"      # выбор сменился до ответа
        view._log_dmesg_after_reset = lambda: None
        view._on_hw_reset_finished({"ok": True, "returncode": 0})
        assert recorded[0][0][0] == "/dev/sda"
        assert view._hw_reset_device is None
    finally:
        view.close()
        view.deleteLater()
