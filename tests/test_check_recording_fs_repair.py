"""R0b: запись итогов fsck (fs_check / fs_repair) в историю проверок.

Пишется только реальный прогон инструмента (payload содержит returncode).
Ошибки выполнения — нет прав, helper не ответил, раздел смонтирован —
не являются результатом проверки и не записываются.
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


def _view():
    from core.device_state_store import DeviceStateStore
    from ui.views.fs_repair_view import FSRepairView

    return FSRepairView(DeviceStateStore())


def _capture_done(view, run):
    """Запустить run() с подменённым _start_op — вернуть done-callback."""
    captured = {}
    view._start_op = lambda job, done: captured.update(job=job, done=done)  # type: ignore[method-assign]
    run()
    return captured.get("done")


def _armed_repair_view(view):
    """Заполнить подтверждение риска, чтобы _run_repair дошёл до _start_op."""
    view._target_edit.setText("/dev/sda1")
    view._risk_checkbox.setChecked(True)
    view._risk_phrase.setText("FS-REPAIR")
    view._serial_edit.setText("/dev/sda1")


@pytest.fixture
def recorded(monkeypatch):
    """Подмена record_check + детерминированный раздел→диск."""
    calls = []
    monkeypatch.setattr(
        "core.check_recorder.record_check",
        lambda device, kind, result, metrics=None, dedupe_key=None: calls.append(
            {"device": device, "kind": kind, "result": result, "metrics": metrics}
        ) or True,
    )
    monkeypatch.setattr(
        "ui.views.fs_repair_view.base_block_devices",
        lambda d: ["/dev/sda"] if d == "/dev/sda1" else [])
    return calls


def test_fs_check_records_passed(recorded):
    view = _view()
    try:
        view._target_edit.setText("/dev/sda1")
        done = _capture_done(view, view._run_safe_check)
        assert done is not None
        done({"ok": True, "tool": "e2fsck", "readonly": True,
              "partition": "/dev/sda1", "returncode": 0,
              "uncorrected_errors": False, "error": None})
        assert len(recorded) == 1
        rec = recorded[0]
        assert rec["device"] == "/dev/sda"      # раздел → базовый диск
        assert rec["kind"] == "fs_check"
        assert rec["result"] == "passed"
        assert rec["metrics"]["tool"] == "e2fsck"
        assert rec["metrics"]["returncode"] == 0
        assert rec["metrics"]["uncorrected_errors"] == 0
        assert rec["metrics"]["error"] == ""
    finally:
        view.close()
        view.deleteLater()


def test_fs_check_records_failed_on_uncorrected(recorded):
    view = _view()
    try:
        view._target_edit.setText("/dev/sda1")
        done = _capture_done(view, view._run_safe_check)
        done({"ok": False, "tool": "xfs_repair", "readonly": True,
              "partition": "/dev/sda1", "returncode": 1,
              "error": "fsck_failed"})
        assert recorded[0]["kind"] == "fs_check"
        assert recorded[0]["result"] == "failed"
        assert recorded[0]["metrics"]["returncode"] == 1
        assert recorded[0]["metrics"]["error"] == "fsck_failed"
    finally:
        view.close()
        view.deleteLater()


def test_fs_check_records_warning_on_correctable_errors(recorded):
    """e2fsck -n rc=1/2: ok=True, но ошибки найдены — «есть замечания»."""
    view = _view()
    try:
        view._target_edit.setText("/dev/sda1")
        done = _capture_done(view, view._run_safe_check)
        done({"ok": True, "tool": "e2fsck", "readonly": True,
              "partition": "/dev/sda1", "returncode": 1,
              "uncorrected_errors": False, "error": None})
        assert recorded[0]["result"] == "warning"
        assert recorded[0]["metrics"]["returncode"] == 1
    finally:
        view.close()
        view.deleteLater()


@pytest.mark.parametrize("payload", [
    {"ok": False, "error": "device_mounted",
     "mount_points": [{"device": "/dev/sda1", "mountpoint": "/data"}]},
    {"error": "helper_auth_denied", "code": 127},
    {"ok": False, "error": "exception", "details": "boom"},
    {"ok": False, "error": "fs_type_unknown", "partition": "/dev/sda1"},
    {"ok": False, "error": "tool_not_found", "tool": "e2fsck"},
])
def test_fs_check_execution_error_not_recorded(recorded, payload):
    view = _view()
    try:
        view._target_edit.setText("/dev/sda1")
        done = _capture_done(view, view._run_safe_check)
        done(payload)
        assert recorded == []
    finally:
        view.close()
        view.deleteLater()


def test_fs_repair_records_passed(recorded):
    view = _view()
    try:
        _armed_repair_view(view)
        done = _capture_done(view, view._run_repair)
        assert done is not None
        # e2fsck -f -p rc=1: ошибки были и исправлены — ремонт удался.
        done({"ok": True, "tool": "e2fsck", "readonly": False,
              "partition": "/dev/sda1", "returncode": 1,
              "uncorrected_errors": False, "error": None})
        assert len(recorded) == 1
        rec = recorded[0]
        assert rec["kind"] == "fs_repair"
        assert rec["result"] == "passed"
        assert rec["metrics"]["returncode"] == 1
    finally:
        view.close()
        view.deleteLater()


def test_fs_repair_records_failed(recorded):
    view = _view()
    try:
        _armed_repair_view(view)
        done = _capture_done(view, view._run_repair)
        done({"ok": False, "tool": "ntfsfix", "partition": "/dev/sda1",
              "returncode": 8, "error": "fsck_failed"})
        assert recorded[0]["kind"] == "fs_repair"
        assert recorded[0]["result"] == "failed"
        assert recorded[0]["metrics"]["tool"] == "ntfsfix"
    finally:
        view.close()
        view.deleteLater()


@pytest.mark.parametrize("payload", [
    {"ok": False, "error": "auto_mode_blocks_write", "action": "fs_repair"},
    {"ok": False, "error": "system_mount_blocked",
     "mount_points": [{"device": "/dev/sda1", "mountpoint": "/"}]},
    {"ok": False, "error": "timeout", "tool": "e2fsck"},
    {"ok": False, "error": "device_busy", "target": "/dev/sda1"},
])
def test_fs_repair_execution_error_not_recorded(recorded, payload):
    view = _view()
    try:
        _armed_repair_view(view)
        done = _capture_done(view, view._run_repair)
        done(payload)
        assert recorded == []
    finally:
        view.close()
        view.deleteLater()


def test_testdisk_and_photorec_do_not_record(recorded):
    """TestDisk/PhotoRec — не проверки ФС, запись им не положена (R0b)."""
    view = _view()
    try:
        view._target_edit.setText("/dev/sda1")
        view._photorec_output.setText("/tmp/photorec-out")
        view._is_removable_target = lambda _t: False  # type: ignore[method-assign]
        for run in (view._run_testdisk, view._run_photorec):
            done = _capture_done(view, run)
            assert done is not None
            done({"ok": True, "tool": "testdisk", "returncode": 0})
        assert recorded == []
    finally:
        view.close()
        view.deleteLater()


def test_fs_check_uses_launched_target(recorded):
    """Выбор сменили после старта fsck — запись на захваченный target."""
    view = _view()
    try:
        view._target_edit.setText("/dev/sda1")
        done = _capture_done(view, view._run_safe_check)
        view._target_edit.setText("/dev/sdb9")  # выбор сменился до ответа
        done({"ok": True, "tool": "e2fsck", "returncode": 0,
              "uncorrected_errors": False})
        assert recorded[0]["device"] == "/dev/sda"
    finally:
        view.close()
        view.deleteLater()


def test_photorec_on_image_file_goes_unprivileged(recorded, tmp_path):
    """Находка 9: файл-образ — PhotoRec без помощника, прямым прогоном."""
    view = _view()
    img = tmp_path / "card.img"
    img.write_bytes(b"\0" * 512)
    try:
        view._target_edit.setText(str(img))
        view._photorec_output.setText(str(tmp_path / "out"))
        seen = {}
        view._manager.run_photorec = lambda *a, **k: seen.update(helper=True)  # type: ignore[method-assign]
        done = _capture_done(view, view._run_photorec)
        assert done is not None, "операция не запустилась"
        assert "helper" not in seen, "файл-образ ушёл в привилегированный помощник"
    finally:
        view.deleteLater()
