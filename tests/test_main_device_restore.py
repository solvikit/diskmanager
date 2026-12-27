"""Regression test: tray re-open must not switch the selected disk (W1.1 review)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _cfg(last_device="/dev/sda", remember=True):
    cfg = MagicMock()
    cfg.last_device = last_device
    cfg.remember_last_device = remember
    return cfg


def test_reopen_keeps_current_selection():
    from main import _device_to_restore
    # Window already exists and the user picked another disk — tray must not
    # restore the saved one.
    assert _device_to_restore(_cfg(), created=False, requested=None) is None


def test_creation_restores_last_device():
    from main import _device_to_restore
    assert _device_to_restore(_cfg(), created=True, requested=None) == "/dev/sda"


def test_explicit_request_and_disabled_remember():
    from main import _device_to_restore
    assert _device_to_restore(_cfg(), created=False, requested="/dev/sdc") == "/dev/sdc"
    assert _device_to_restore(_cfg(remember=False), created=True, requested=None) is None
