"""SMART через USB-адаптеры, которых smartctl не знает сам."""
from __future__ import annotations

import importlib.util
import json
import logging
import subprocess
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import smart_parser

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_loader(
    "dm_helper_usb", SourceFileLoader("dm_helper_usb", str(_PATH)))
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)


@pytest.fixture
def bridge(monkeypatch):
    """Диск отвечает только при типе `works`; возвращает список вызовов."""
    def make(vendor, works):
        calls = []

        def run(cmd, **_kw):
            dtype = cmd[cmd.index("-d") + 1] if "-d" in cmd else None
            calls.append((cmd[1], dtype))
            if works == "hang":
                raise subprocess.TimeoutExpired(cmd, 10)
            data = {"serial_number": "S1"} if dtype == works else {}
            return SimpleNamespace(stdout=json.dumps(data), stderr="", returncode=0)
        monkeypatch.setattr(H, "_usb_vendor", lambda d: vendor)
        monkeypatch.setattr(H, "_validate_device", lambda d: True)
        monkeypatch.setattr(H.subprocess, "run", run)
        return calls
    return make


def test_vendor_type_is_found_and_used_everywhere(bridge, capsys):
    calls = bridge("0bda", "sntrealtek")
    assert H._selftest_target("/dev/sdb") == ["-d", "sntrealtek", "/dev/sdb"]
    assert H._device_serial_smartctl("/dev/sdb") == "S1"
    assert H._cmd_smart_read("/dev/sdb", 10, logging.getLogger("t")) == 0
    assert calls[-1] == ("-a", "sntrealtek")
    assert json.loads(capsys.readouterr().out)["data"]["serial_number"] == "S1"


def test_foreign_vendor_commands_are_never_sent(bridge):
    calls = bridge("1234", "sntrealtek")
    assert H._smart_target("/dev/sdb") == ["/dev/sdb"]
    assert [d for _f, d in calls] == [None, "sat", "sat,12"]


def test_known_bridge_stays_automatic(bridge):
    calls = bridge("152d", None)
    assert H._smart_target("/dev/sdb") == ["/dev/sdb"] and len(calls) == 1


def test_internal_disk_is_not_probed(bridge):
    calls = bridge(None, "sat")
    assert H._smart_target("/dev/sda") == ["/dev/sda"] and calls == []


def test_silent_bridge_gets_no_more_commands(bridge):
    calls = bridge("152d", "hang")
    assert H._smart_target("/dev/sdb") == ["/dev/sdb"] and len(calls) == 1


def test_device_type_is_validated(bridge, capsys):
    calls = bridge(None, None)
    for bad in ("-x", "sat;id", "a" * 60):
        assert H._cmd_smart_read("/dev/sda", 10, logging.getLogger("t"), bad) == 2
    assert calls == []


def test_vendor_is_read_from_parent_usb_node(tmp_path, monkeypatch):
    usb = tmp_path / "usb1" / "1-2"
    disk = usb / "1-2:1.0" / "host9" / "9:0:0:0"
    disk.mkdir(parents=True)
    (usb / "idVendor").write_text("0BDA\n")
    (tmp_path / "sdb").mkdir()
    (tmp_path / "sdb" / "device").symlink_to(disk)
    real = Path
    monkeypatch.setattr(
        H, "Path", lambda p: tmp_path if p == "/sys/block" else real(p))
    assert H._usb_vendor("/dev/sdb") == "0bda"


def test_replugged_disk_gets_full_probe(monkeypatch):
    """Тип прошлого диска не должен быть единственной попыткой."""
    monkeypatch.setitem(smart_parser._DEVICE_TYPE_HINTS, "/dev/sdz", "scsi")
    got = smart_parser._candidate_device_types("/dev/sdz")
    assert got[:2] == ["scsi", None] and "sat" in got
