"""R0b: запись итогов действий из мастеров RemapWizard/ResetWizard.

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


# ---------------------------------------------------------------------------
# remap — RemapWizard._on_run_finished
# ---------------------------------------------------------------------------

def _mk_remap(run_remap, sectors=(19, 20)):
    from ui.wizards.remap_wizard import RemapWizard

    w = RemapWizard(
        "/dev/sdb",
        "SN1",
        list(sectors),
        manual_required=False,
        providers={
            "list_mounts": lambda: [],
            "unmount": lambda dev: True,
            "is_system_disk": lambda m: False,
            "disk_responds": lambda: True,
            "has_backup": lambda: False,
            "lba_files": lambda lba: None,
            "run_remap": run_remap,
        },
    )
    w.show()  # _on_run_finished пишет только для видимого мастера
    QApplication.processEvents()
    return w


def _close(w):
    w.close()
    w.deleteLater()


def test_remap_all_remapped_recorded_as_passed(monkeypatch):
    """Все сектора отремонтированы → 'remap'/'passed' со счётчиками."""
    recorded = _record_spy(monkeypatch)
    w = _mk_remap(
        lambda lba: {"ok": True, "results": [{"lba": lba, "action": "remapped"}]})
    try:
        w._run_step._work()
        assert len(recorded) == 1
        args, _ = recorded[0]
        assert args[0] == "/dev/sdb"
        assert args[1] == "remap"
        assert args[2] == "passed"
        m = args[3]
        assert m["sectors"] == 2
        assert m["processed"] == 2
        assert m["remapped"] == 2
        assert m["skipped"] == 0
        assert m["failed"] == 0
    finally:
        _close(w)


def test_remap_failed_action_recorded_as_failed(monkeypatch):
    """Сектор дошёл до helper'а, но не отремонтировался → 'failed'."""
    recorded = _record_spy(monkeypatch)

    def run_remap(lba):
        if lba == 19:
            return {"ok": True, "results": [{"lba": 19, "action": "remapped"}]}
        return {"ok": True, "results": [{"lba": 20, "action": "failed"}]}

    w = _mk_remap(run_remap)
    try:
        w._run_step._work()
        args, _ = recorded[0]
        assert args[1] == "remap"
        assert args[2] == "failed"
        assert args[3]["remapped"] == 1
        assert args[3]["failed"] == 1
    finally:
        _close(w)


def test_remap_sector_error_counts_failed(monkeypatch):
    """Часть секторов выполнена, часть вернула res.error → 'failed'."""
    recorded = _record_spy(monkeypatch)

    def run_remap(lba):
        if lba == 19:
            return {"ok": True, "results": [{"lba": 19, "action": "remapped"}]}
        return {"ok": False, "error": "device_busy"}

    w = _mk_remap(run_remap)
    try:
        w._run_step._work()
        args, _ = recorded[0]
        assert args[1] == "remap"
        assert args[2] == "failed"
        assert args[3]["processed"] == 2
        assert args[3]["remapped"] == 1
        assert args[3]["failed"] == 1
    finally:
        _close(w)


def test_remap_stopped_recorded_as_aborted(monkeypatch):
    """«Остановить» после первого сектора → 'aborted', processed=1."""
    recorded = _record_spy(monkeypatch)
    holder = {}

    def run_remap(lba):
        holder["w"]._run_step._stop.set()
        return {"ok": True, "results": [{"lba": lba, "action": "remapped"}]}

    w = _mk_remap(run_remap)
    holder["w"] = w
    try:
        w._run_step._work()
        args, _ = recorded[0]
        assert args[1] == "remap"
        assert args[2] == "aborted"
        assert args[3]["sectors"] == 2
        assert args[3]["processed"] == 1
        assert args[3]["remapped"] == 1
    finally:
        _close(w)


def test_remap_exec_error_not_recorded(monkeypatch):
    """res.error на всех секторах (pkexec/helper) — действие не выполнялось."""
    recorded = _record_spy(monkeypatch)
    for err in ("helper_auth_denied", "helper_not_found"):
        w = _mk_remap(lambda lba, e=err: {"ok": False, "error": e})
        try:
            w._run_step._work()
        finally:
            _close(w)
    assert recorded == []


def test_remap_stop_before_start_not_recorded(monkeypatch):
    """Отмена до запуска: очередь пуста — записи нет."""
    recorded = _record_spy(monkeypatch)
    w = _mk_remap(
        lambda lba: {"ok": True, "results": [{"lba": lba, "action": "remapped"}]})
    try:
        w._run_step._stop.set()
        w._run_step._work()
        assert recorded == []
    finally:
        _close(w)


# ---------------------------------------------------------------------------
# hw_reset — ResetWizard._on_run_finished
# ---------------------------------------------------------------------------

def _mk_reset(*, kind="hdd", responds=None, run_reset=None, extra=None):
    from ui.wizards.reset_wizard import ResetWizard

    responds_iter = iter(responds if responds is not None else [True])

    def _responds():
        try:
            return next(responds_iter)
        except StopIteration:
            return True

    providers = {
        "affected_devices": lambda: ["/dev/sdb"],
        "list_mounts": lambda dev: [],
        "unmount": lambda dev: True,
        "is_system_disk": lambda m: False,
        "disk_busy": lambda: False,
        "manual_ok": lambda: True,
        "run_reset": run_reset or (lambda key: {"ok": True, "returncode": 0}),
        "disk_responds": _responds,
    }
    providers.update(extra or {})
    return ResetWizard(
        "/dev/sdb", kind=kind, model="TestDisk", providers=providers)


def _run(w):
    """Прогнать лестницу синхронно → run_finished → _on_run_finished."""
    w._steps[3]._work()


def test_hw_reset_answered_recorded_as_passed(monkeypatch):
    """Диск ответил после первого шага → 'hw_reset'/'passed'."""
    recorded = _record_spy(monkeypatch)
    w = _mk_reset(responds=[True])
    try:
        _run(w)
        assert len(recorded) == 1
        args, _ = recorded[0]
        assert args[0] == "/dev/sdb"
        assert args[1] == "hw_reset"
        assert args[2] == "passed"
        m = args[3]
        assert m["reset_type"] == "sg-reset"
        assert m["returncode"] == 0
        assert m["steps"] == 3
        assert m["executed"] == 1
        assert m["answered"] == 1
    finally:
        _close(w)


def test_hw_reset_no_answer_recorded_as_failed(monkeypatch):
    """Вся лестница выполнена, диск не ответил → 'failed'."""
    recorded = _record_spy(monkeypatch)
    w = _mk_reset(responds=[False] * 4)
    try:
        _run(w)
        args, _ = recorded[0]
        assert args[1] == "hw_reset"
        assert args[2] == "failed"
        m = args[3]
        assert m["reset_type"] == "sg-reset,ata-host-reset,sata-soft-plug"
        assert m["executed"] == 3
        assert m["answered"] == 0
    finally:
        _close(w)


def test_hw_reset_nvme_reset_types(monkeypatch):
    """reset_type — имена repair_view через дефис, returncode последнего шага."""
    recorded = _record_spy(monkeypatch)
    w = _mk_reset(
        kind="nvme",
        responds=[False, True],
        run_reset=lambda key: {"ok": True, "returncode": 0},
    )
    try:
        _run(w)
        args, _ = recorded[0]
        assert args[2] == "passed"
        assert args[3]["reset_type"] == "nvme-reset,pcie-flr"
        assert args[3]["steps"] == 2
        assert args[3]["executed"] == 2
    finally:
        _close(w)


def test_hw_reset_returncode_from_last_step(monkeypatch):
    """returncode берётся из последнего выполненного шага."""
    recorded = _record_spy(monkeypatch)

    def run_reset(key):
        return {"ok": True, "returncode": 0} if key == "sg_reset" else \
            {"ok": False, "returncode": 3}

    w = _mk_reset(responds=[False] * 4, run_reset=run_reset)
    try:
        _run(w)
        args, _ = recorded[0]
        assert args[2] == "failed"
        assert args[3]["returncode"] == 3
    finally:
        _close(w)


def test_hw_reset_stop_after_command_recorded_as_aborted(monkeypatch):
    """«Остановить» после команды (проверка ответа не делалась) → 'aborted'."""
    recorded = _record_spy(monkeypatch)
    holder = {}

    def run_reset(key):
        holder["w"]._steps[3]._stop.set()
        return {"ok": True}

    w = _mk_reset(responds=[True], run_reset=run_reset)
    holder["w"] = w
    try:
        _run(w)
        args, _ = recorded[0]
        assert args[1] == "hw_reset"
        assert args[2] == "aborted"
        assert args[3]["executed"] == 1
        assert args[3]["answered"] == 0
    finally:
        _close(w)


def test_hw_reset_preflight_block_not_recorded(monkeypatch):
    """Preflight-отказ (диск занят) до первой команды — не пишется."""
    recorded = _record_spy(monkeypatch)
    w = _mk_reset(extra={"disk_busy": lambda: True})
    try:
        _run(w)
        assert recorded == []
    finally:
        _close(w)


def test_hw_reset_exec_error_not_recorded(monkeypatch):
    """Защитный отказ/helper-error на каждом шаге — действие не выполнялось."""
    recorded = _record_spy(monkeypatch)
    # защитный отказ helper'а — лестница обрывается после первого шага
    w = _mk_reset(responds=[False] * 4,
                  run_reset=lambda key: {"error": "device_mounted"})
    try:
        _run(w)
    finally:
        _close(w)
    # helper не ответил — все шаги с error
    w = _mk_reset(responds=[False] * 4,
                  run_reset=lambda key: {"error": "helper_timeout"})
    try:
        _run(w)
    finally:
        _close(w)
    assert recorded == []
