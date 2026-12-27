"""Tests for core/sleep_inhibit.py — SleepInhibitor over systemd-inhibit."""

import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import core.sleep_inhibit as sleep_inhibit
from core.sleep_inhibit import SleepInhibitor

ROOT = Path(__file__).resolve().parents[1]


def _patches(monkeypatch, which_result="/usr/bin/systemd-inhibit"):
    """Подменяет shutil.which и subprocess.Popen, возвращает (popen_mock, proc)."""
    proc = MagicMock()
    proc.poll.return_value = None          # процесс «жив»
    popen = MagicMock(return_value=proc)
    monkeypatch.setattr(sleep_inhibit.shutil, "which",
                        lambda cmd: which_result)
    monkeypatch.setattr(sleep_inhibit.subprocess, "Popen", popen)
    monkeypatch.setattr("os.killpg",
                        MagicMock())        # реальный killpg на mock-pid запрещён
    return popen, proc


def test_acquire_runs_systemd_inhibit(monkeypatch):
    popen, _ = _patches(monkeypatch)
    inh = SleepInhibitor()
    assert inh.acquire("полная проверка диска") is True
    popen.assert_called_once()
    cmd = popen.call_args[0][0]
    assert cmd[0] == "systemd-inhibit"
    assert "--what=sleep:idle" in cmd
    assert "--who=DiskManager" in cmd
    assert "--why=полная проверка диска" in cmd
    assert "--mode=block" in cmd
    assert cmd[-1] == "cat"
    # Труба — страховка: программа упала → ввод закрылся → блокировка снята.
    assert popen.call_args[1]["stdin"] == sleep_inhibit.subprocess.PIPE


def test_lock_ends_when_the_program_is_killed():
    """Убитая программа не оставляет компьютер без сна (в PATH — заглушка)."""
    code = ("import os, signal\n"
            "from core.sleep_inhibit import SleepInhibitor\n"
            "i = SleepInhibitor(); assert i.acquire('x')\n"
            "print(i._proc.pid, flush=True)\n"
            "os.kill(os.getpid(), signal.SIGKILL)\n")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True, timeout=20)
    pid = int(out.stdout)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.02)
    os.kill(pid, 15)
    raise AssertionError("блокировка сна осталась")


def test_acquire_twice_spawns_one_process(monkeypatch):
    popen, _ = _patches(monkeypatch)
    inh = SleepInhibitor()
    assert inh.acquire("a") is True
    assert inh.acquire("b") is True
    assert popen.call_count == 1


def test_acquire_respawns_if_process_died(monkeypatch):
    popen, proc = _patches(monkeypatch)
    inh = SleepInhibitor()
    assert inh.acquire("a") is True
    proc.poll.return_value = 0             # процесс завершился
    assert inh.acquire("b") is True
    assert popen.call_count == 2


def test_release_without_acquire_is_safe(monkeypatch):
    _patches(monkeypatch)
    SleepInhibitor().release()             # не падает


def test_release_terminates_process(monkeypatch):
    _, proc = _patches(monkeypatch)
    inh = SleepInhibitor()
    inh.acquire("x")
    inh.release()
    proc.terminate.assert_called_once()
    proc.wait.assert_called_once()
    # повторный release безопасен и ничего не делает
    inh.release()
    proc.terminate.assert_called_once()


def test_acquire_twice_release_once(monkeypatch):
    _, proc = _patches(monkeypatch)
    inh = SleepInhibitor()
    inh.acquire("x")
    inh.acquire("x")
    inh.release()
    proc.terminate.assert_called_once()


def test_no_systemd_inhibit_returns_false(monkeypatch):
    popen, _ = _patches(monkeypatch, which_result=None)
    inh = SleepInhibitor()
    assert inh.available() is False
    assert inh.acquire("x") is False
    popen.assert_not_called()


def test_popen_oserror_returns_false(monkeypatch):
    popen, _ = _patches(monkeypatch)
    popen.side_effect = OSError("no exec")
    inh = SleepInhibitor()
    assert inh.acquire("x") is False


def test_injected_which_and_popen():
    proc = MagicMock()
    proc.poll.return_value = None
    popen = MagicMock(return_value=proc)
    inh = SleepInhibitor(which=lambda cmd: "/x", popen=popen)
    assert inh.available() is True
    assert inh.acquire("y") is True
    popen.assert_called_once()
