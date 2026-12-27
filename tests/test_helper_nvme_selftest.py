"""Самотест NVMe: журнал читается только по общему (broadcast) NSID.

Без этого часть дисков отвечает smartctl 7.4 «Read Self-test Log failed:
Invalid Field in Command», и самотест не запускается (smartmontools #1741).
"""

from __future__ import annotations

import importlib.util
import logging
from pathlib import Path
from unittest.mock import MagicMock

import pytest

_path = Path(__file__).resolve().parent.parent / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_file_location("diskmanager_helper_st", _path)
_helper = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_helper)


@pytest.mark.parametrize("call", [
    lambda dev, log: _helper._cmd_smartctl_selftest(dev, "short", log),
    _helper._cmd_smartctl_selftest_abort,
    _helper._cmd_smartctl_selftest_status,
])
@pytest.mark.parametrize("device,extra", [
    ("/dev/nvme1n1", ["-d", "nvme,0xffffffff"]),
    ("/dev/sda", []),
])
def test_selftest_uses_broadcast_nsid_for_nvme(monkeypatch, call, device, extra):
    run = MagicMock(return_value=MagicMock(returncode=0, stdout="{}", stderr=""))
    monkeypatch.setattr(_helper.subprocess, "run", run)
    monkeypatch.setattr(_helper, "_validate_device", lambda d: True)

    call(device, logging.getLogger("test"))

    cmd = run.call_args_list[0].args[0]
    assert cmd[-1 - len(extra):] == [*extra, device]
    assert ("-d" in cmd) == bool(extra)
