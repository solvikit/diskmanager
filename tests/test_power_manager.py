"""Tests for core.power_manager."""

from __future__ import annotations

import configparser
import tempfile
from pathlib import Path

from core.app_config import AppConfig, _DEFAULTS
from core.mount_guard import MountEntry
from core.power_manager import (
    apply_power_settings_via_helper,
    get_power_profile,
    is_system_mount_gate_blocked,
    run_anti_wakeup_shield,
    set_power_profile,
    spindown_minutes_to_raw,
    spindown_raw_to_minutes,
)


def _make_cfg() -> AppConfig:
    with tempfile.NamedTemporaryFile(suffix=".ini", delete=False, mode="w") as f:
        cp = configparser.ConfigParser()
        for section, keys in _DEFAULTS.items():
            cp[section] = {k: str(v) for k, v in keys.items()}
        cp.write(f)
        p = Path(f.name)
    return AppConfig(path=p)


def test_spindown_mapping_roundtrip():
    pairs = {
        0: 0,
        10: 120,
        20: 240,
        30: 241,
        60: 242,
        120: 244,
    }
    for minutes, raw in pairs.items():
        assert spindown_minutes_to_raw(minutes) == raw
        assert spindown_raw_to_minutes(raw) == minutes


def test_system_mount_gate_blocks_root(monkeypatch):
    def _fake_get_mounts(_dev):
        return [MountEntry(device="/dev/sda1", mountpoint="/")]

    monkeypatch.setattr("core.power_manager.get_mount_points", _fake_get_mounts)
    blocked, blocking, all_mounts = is_system_mount_gate_blocked("/dev/sda")
    assert blocked is True
    assert "/" in blocking
    assert "/" in all_mounts


def test_system_mount_gate_allows_non_system_mount(monkeypatch):
    def _fake_get_mounts(_dev):
        return [MountEntry(device="/dev/sdb1", mountpoint="/mnt/archive")]

    monkeypatch.setattr("core.power_manager.get_mount_points", _fake_get_mounts)
    blocked, blocking, all_mounts = is_system_mount_gate_blocked("/dev/sdb")
    assert blocked is False
    assert blocking == []
    assert "/mnt/archive" in all_mounts


def test_persistence_profile_save_and_load():
    cfg = _make_cfg()
    assert get_power_profile(cfg, "/dev/sdb") is None
    set_power_profile(cfg, device="/dev/sdb", apm_level=180, spindown_raw=241, persist=True)
    p = get_power_profile(cfg, "/dev/sdb")
    assert p is not None
    assert int(p["apm_level"]) == 180
    assert int(p["spindown_raw"]) == 241
    set_power_profile(cfg, device="/dev/sdb", apm_level=180, spindown_raw=241, persist=False)
    assert get_power_profile(cfg, "/dev/sdb") is None


def test_apply_power_settings_blocked_for_system_mount(monkeypatch):
    def _fake_get_mounts(_dev):
        return [MountEntry(device="/dev/sda1", mountpoint="/")]

    monkeypatch.setattr("core.power_manager.get_mount_points", _fake_get_mounts)
    result = apply_power_settings_via_helper(device="/dev/sda", apm_level=128, spindown_raw=240)
    assert result["ok"] is False
    assert result["error"] == "system_mount_blocked"


def test_baloo_shield_returns_error_when_missing(monkeypatch):
    monkeypatch.setattr("core.power_manager.shutil.which", lambda _bin: None)
    result = run_anti_wakeup_shield(["/mnt/archive"])
    assert result["ok"] is False
    assert result["error"] == "balooctl6_not_found"

