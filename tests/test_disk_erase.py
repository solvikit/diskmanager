"""Стирание диска: только файлы-заглушки, реальных дисков здесь нет."""
from __future__ import annotations

import errno
import importlib.util
import io
import json
import logging
import os
from importlib.machinery import SourceFileLoader
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from core import privileged_helper  # noqa: E402
from ui.wizards import erase_wizard as W  # noqa: E402

_app = QApplication.instance() or QApplication([])
_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_loader(
    "dm_helper_erase", SourceFileLoader("dm_helper_erase", str(_PATH)))
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)

MIB = 1024 * 1024
SIZE = 9 * MIB + 8192
LOG = logging.getLogger("t")


@pytest.fixture
def disk(tmp_path, monkeypatch):
    f = tmp_path / "disk.img"
    f.write_bytes(b"\xa5" * SIZE)
    real_open = os.open

    def fake_open(path, flags, *a):
        # Подмена пути: до настоящего /dev тест дойти не может.
        if str(path).startswith("/dev/"):
            return real_open(f, flags & ~(os.O_EXCL | os.O_DIRECT))
        return real_open(path, flags, *a)
    monkeypatch.setattr(H.os, "open", fake_open)
    monkeypatch.setattr(H, "_get_mounts_for_device", lambda d: [])
    monkeypatch.setattr(H, "_device_serial_smartctl", lambda d: "SER1234")
    monkeypatch.setattr(H, "_device_path_same", lambda fd, d: True)
    monkeypatch.setattr(H, "_try_device_op_lock", lambda d: (99, None))
    monkeypatch.setattr(H, "_release_device_op_lock", lambda fd: None)
    monkeypatch.setattr(H, "_erase_stop_requested", lambda: False)
    monkeypatch.setattr(H.fcntl, "ioctl", lambda *a: 0)
    return f


def _erase(capsys, device="/dev/sdzz", serial="SER1234", size=SIZE):
    rc = H._cmd_disk_erase(device, serial, size, LOG)
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines()]
    return rc, lines[-1]


def test_everything_is_zeroed_and_verified(disk, capsys):
    rc, out = _erase(capsys)
    assert rc == 0 and out["ok"] and out["erased"] == SIZE and out["verify_bad"] == 0
    assert disk.read_bytes() == b"\0" * SIZE


@pytest.mark.parametrize("patch,kw,err", [
    ({"_get_mounts_for_device": lambda d: [{"mountpoint": "/"}]}, {}, "system_disk_blocked"),
    ({"_get_mounts_for_device": lambda d: [{"mountpoint": "/media/x"}]}, {}, "device_mounted"),
    ({"_get_mounts_for_device": lambda d: [{"mountpoint": "[SWAP]"}]}, {}, "device_mounted"),
    ({"_device_serial_smartctl": lambda d: "OTHER"}, {}, "serial_mismatch"),
    ({"_device_serial_smartctl": lambda d: None}, {}, "serial_unknown"),
    ({"_device_path_same": lambda fd, d: False}, {}, "device_changed"),
    ({"_try_device_op_lock": lambda d: (None, "device_busy")}, {}, "device_busy"),
    ({}, {"size": SIZE - 512}, "size_mismatch"),
    ({}, {"serial": " "}, "serial_unknown"),
    ({}, {"device": "/dev/sdzz1"}, "invalid_device"),
    ({}, {"device": "/dev/../etc/passwd"}, "invalid_device"),
])
def test_refusals_leave_disk_untouched(disk, capsys, monkeypatch, patch, kw, err):
    for name, fn in patch.items():
        monkeypatch.setattr(H, name, fn)
    rc, out = _erase(capsys, **kw)
    assert rc == 2 and out["error"] == err and not out.get("started")
    assert disk.read_bytes() == b"\xa5" * SIZE


def test_disk_is_claimed_exclusively(disk, capsys, monkeypatch):
    seen = []

    def busy(path, flags, *a):
        seen.append(flags)
        raise OSError(errno.EBUSY, "busy")
    monkeypatch.setattr(H.os, "open", busy)
    rc, out = _erase(capsys)
    assert out["error"] == "device_busy" and seen[0] & os.O_EXCL


def test_stop_keeps_the_rest(disk, capsys, monkeypatch):
    calls = iter([False, True])
    monkeypatch.setattr(H, "_erase_stop_requested", lambda: next(calls))
    _rc, out = _erase(capsys)
    assert out["error"] == "stopped" and out["started"] and not out["ok"]
    assert out["erased"] == 4 * MIB and disk.read_bytes()[4 * MIB:] == b"\xa5" * (SIZE - 4 * MIB)


def test_bad_place_is_skipped_and_reported(disk, capsys, monkeypatch):
    real = os.pwrite

    def pwrite(fd, data, off):
        if off <= 5 * MIB < off + len(data):
            raise OSError(errno.EIO, "io")
        return real(fd, data, off)
    monkeypatch.setattr(H.os, "pwrite", pwrite)
    _rc, out = _erase(capsys)
    assert out["failed_bytes"] == 64 * 1024 and not out["ok"] and out["error"] is None
    assert out["verify_bad"] >= 1
    assert disk.read_bytes().count(0xA5) == 64 * 1024


def test_stop_works_inside_a_bad_place(disk, capsys, monkeypatch):
    writes = []

    def pwrite(fd, data, off):
        writes.append(off)
        raise OSError(errno.EIO, "io")
    monkeypatch.setattr(H.os, "pwrite", pwrite)
    monkeypatch.setattr(H, "_erase_stop_requested", lambda: len(writes) >= 3)
    _rc, out = _erase(capsys)
    assert out["error"] == "stopped" and len(writes) == 3


def test_stop_during_verification_is_not_success(disk, capsys, monkeypatch):
    reads, real = [], os.preadv

    def preadv(fd, bufs, off):
        reads.append(off)
        return real(fd, bufs, off)
    monkeypatch.setattr(H.os, "preadv", preadv)
    monkeypatch.setattr(H, "_erase_stop_requested", lambda: len(reads) >= 5)
    _rc, out = _erase(capsys)
    assert len(reads) == 5 and out["error"] == "stopped" and not out["ok"]


def test_unplugged_disk_stops(disk, capsys, monkeypatch):
    def gone(*_a):
        raise OSError(errno.ENXIO, "gone")
    monkeypatch.setattr(H.os, "pwrite", gone)
    _rc, out = _erase(capsys)
    assert out["error"] == "device_gone" and not out["ok"]


def test_closed_stdin_means_stop():
    r, w = os.pipe()
    saved = os.dup(0)
    try:
        os.dup2(r, 0)
        assert H._erase_stop_requested() is False
        os.close(w)
        assert H._erase_stop_requested() is True
    finally:
        os.dup2(saved, 0)
        os.close(saved)
        os.close(r)


def test_auto_mode_blocks_launch(monkeypatch, tmp_path):
    helper = tmp_path / "h.py"
    helper.write_text("")
    monkeypatch.setattr(privileged_helper.shutil, "which", lambda n: "/usr/bin/" + n)
    monkeypatch.setattr(privileged_helper, "_manual_gate", lambda: False)
    monkeypatch.setattr(privileged_helper.subprocess, "Popen",
                        lambda *a, **k: pytest.fail("стирание запущено в авто-режиме"))
    res = privileged_helper.disk_erase_popen("/dev/sdzz", "S", 1, helper_path=str(helper))
    assert res["error"] == "op_mode_blocked"


def test_ai_has_no_erase_tool():
    root = Path(__file__).resolve().parent.parent
    for name in ("core/mcp_server.py", "core/mcp_access.py"):
        text = (root / name).read_text(encoding="utf-8")
        assert "disk-erase" not in text and "disk_erase" not in text


# --- мастер ---------------------------------------------------------------

class _Proc:
    def __init__(self, lines, rc=0):
        self.stdout = iter(json.dumps(x) + "\n" for x in lines)
        self.stdin = io.StringIO()
        self._rc = rc

    def wait(self):
        return self._rc


@pytest.fixture
def wizard(monkeypatch):
    saved = []
    monkeypatch.setattr(W, "record_check", lambda *a, **k: saved.append(a))
    monkeypatch.setattr(W.SleepInhibitor, "acquire", lambda self, why: True)

    def make(lines=(), rc=0, **providers):
        base = {"manual_ok": lambda: True, "list_mounts": lambda: [],
                "start": lambda: _Proc(lines, rc)}
        wiz = W.EraseWizard("/dev/sdzz", "SER1234", SIZE, model="X",
                            providers={**base, **providers})
        # Без потока: выполняем работу сразу.
        monkeypatch.setattr(W.EraseWorker, "start", lambda self: self.run())
        return wiz, saved
    return make


def _confirm(wiz, tail="1234"):
    wiz.go_to(1)
    wiz._steps[1].consent.setChecked(True)
    wiz._steps[1].edit.setText(tail)
    return wiz.next_button.isEnabled()


def test_confirm_needs_every_condition(wizard):
    assert _confirm(wizard()[0])
    assert not _confirm(wizard()[0], "9999")
    assert not _confirm(wizard(manual_ok=lambda: False)[0])
    assert not _confirm(wizard(list_mounts=lambda: None)[0])
    assert not _confirm(wizard(list_mounts=lambda: [
        {"device": "/dev/sdzz1", "mountpoint": "/"}])[0])
    assert not _confirm(wizard(list_mounts=lambda: [
        {"device": "/dev/sdzz1", "mountpoint": "/media/x"}])[0])
    wiz, _s = wizard()
    assert _confirm(wiz)
    wiz._steps[1].consent.setChecked(False)
    assert not wiz.next_button.isEnabled()


def test_success_is_shown_and_recorded(wizard):
    wiz, saved = wizard([{"progress": 5 * MIB, "failed": 0},
                         {"ok": True, "started": True, "error": None, "erased": SIZE,
                          "failed_bytes": 0, "verify_bad": 0}])
    assert _confirm(wiz)
    wiz.next_button.click()
    assert wiz.step_index == 3 and wiz._result_step.status.level() == "ok"
    assert saved[0][1:3] == ("disk_erase", "passed")


@pytest.mark.parametrize("lines,rc,level,recorded", [
    ([], 126, "error", None),                                    # отказ от пароля
    ([{"ok": False, "error": "device_busy"}], 2, "error", None),
    ([{"progress": 1, "failed": 0}], 137, "warn", "aborted"),    # helper убит
    ([{"ok": False, "started": True, "error": None, "erased": SIZE,
       "failed_bytes": 65536, "verify_bad": 1}], 0, "error", "failed"),
])
def test_bad_outcomes_never_look_like_success(wizard, lines, rc, level, recorded):
    wiz, saved = wizard(lines, rc)
    assert _confirm(wiz)
    wiz.next_button.click()
    assert wiz._result_step.status.level() == level
    assert [a[2] for a in saved] == ([recorded] if recorded else [])


def test_closing_window_asks_and_stops(wizard, monkeypatch):
    wiz, _s = wizard()
    w = W.EraseWorker(lambda: None)
    w._proc = _Proc([])
    wiz._worker = w
    monkeypatch.setattr(W, "_confirm_q", lambda *a: QMessageBox.StandardButton.No)
    wiz.reject()
    assert not w._proc.stdin.closed
    monkeypatch.setattr(W, "_confirm_q", lambda *a: QMessageBox.StandardButton.Yes)
    wiz.reject()
    assert w._proc.stdin.closed
    wiz._worker = None
