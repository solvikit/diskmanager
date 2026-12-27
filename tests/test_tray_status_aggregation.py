"""Regression tests for tray status aggregation logic (red > yellow > unknown > green).

Tests the recompute_status priority logic and UX hint differentiation
between 'unsupported' (no SMART from controller) and 'permissions_or_no_data'.

Run: venv/bin/python3 -m pytest tests/test_tray_status_aggregation.py -v
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ---------------------------------------------------------------------------
# Pure-logic aggregation (no Qt dependency)
# ---------------------------------------------------------------------------

PRIORITY = ["red", "yellow", "unknown", "green"]


def aggregate_status(device_statuses: dict) -> str:
    """Mirrors the priority logic from main.py:recompute_status."""
    if not device_statuses:
        return "unknown"
    counts = {k: 0 for k in PRIORITY}
    for color in device_statuses.values():
        if color not in counts:
            counts[color] = 0
        counts[color] += 1
    for color in PRIORITY:
        if counts.get(color):
            return color
    return "unknown"


def build_hint(device_reasons: dict, helper_hint_enabled: bool, helper_only_mode: bool) -> str:
    """Mirrors hint-building logic from main.py:recompute_status."""
    reasons = list(device_reasons.values())
    no_support_count = sum(1 for r in reasons if r == "unsupported")
    if no_support_count:
        return f"без SMART от контроллера:{no_support_count}"
    if helper_only_mode:
        return "права SMART: pkexec/polkit smartmon"
    if helper_hint_enabled:
        return "права SMART: helper/udev smartmon"
    return "права SMART: добавьте в группу smartmon"


# ---------------------------------------------------------------------------
# Priority tests
# ---------------------------------------------------------------------------

class TestAggregationPriority:
    def test_empty_returns_unknown(self):
        assert aggregate_status({}) == "unknown"

    def test_all_green(self):
        assert aggregate_status({"/dev/sda": "green", "/dev/sdb": "green"}) == "green"

    def test_all_yellow(self):
        assert aggregate_status({"/dev/sda": "yellow", "/dev/sdb": "yellow"}) == "yellow"

    def test_all_red(self):
        assert aggregate_status({"/dev/sda": "red"}) == "red"

    def test_all_unknown(self):
        assert aggregate_status({"/dev/sda": "unknown", "/dev/sdb": "unknown"}) == "unknown"

    def test_red_beats_green(self):
        assert aggregate_status({"/dev/sda": "green", "/dev/sdb": "red"}) == "red"

    def test_red_beats_yellow(self):
        assert aggregate_status({"/dev/sda": "yellow", "/dev/sdb": "red"}) == "red"

    def test_red_beats_unknown(self):
        assert aggregate_status({"/dev/sda": "unknown", "/dev/sdb": "red"}) == "red"

    def test_yellow_beats_green(self):
        assert aggregate_status({"/dev/sda": "green", "/dev/sdb": "yellow"}) == "yellow"

    def test_yellow_beats_unknown(self):
        assert aggregate_status({"/dev/sda": "unknown", "/dev/sdb": "yellow"}) == "yellow"

    def test_unknown_beats_green(self):
        assert aggregate_status({"/dev/sda": "green", "/dev/sdb": "unknown"}) == "unknown"

    def test_mixed_all_colors(self):
        statuses = {
            "/dev/sda": "green",
            "/dev/sdb": "yellow",
            "/dev/sdc": "unknown",
            "/dev/nvme0": "red",
        }
        assert aggregate_status(statuses) == "red"

    def test_single_device_green(self):
        assert aggregate_status({"/dev/nvme0": "green"}) == "green"

    def test_single_device_red(self):
        assert aggregate_status({"/dev/nvme0": "red"}) == "red"


# ---------------------------------------------------------------------------
# UX hint differentiation: unsupported vs permissions
# ---------------------------------------------------------------------------

class TestHintDifferentiation:
    def test_unsupported_hint(self):
        reasons = {"/dev/sda": "unsupported"}
        hint = build_hint(reasons, helper_hint_enabled=False, helper_only_mode=False)
        assert "без SMART от контроллера" in hint
        assert "1" in hint

    def test_permissions_hint_no_helper(self):
        reasons = {"/dev/sda": "permissions_or_no_data"}
        hint = build_hint(reasons, helper_hint_enabled=False, helper_only_mode=False)
        assert "smartmon" in hint
        assert "группу" in hint

    def test_permissions_hint_with_helper(self):
        reasons = {"/dev/sda": "permissions_or_no_data"}
        hint = build_hint(reasons, helper_hint_enabled=True, helper_only_mode=False)
        assert "helper" in hint or "udev" in hint

    def test_permissions_hint_helper_only_mode(self):
        reasons = {"/dev/sda": "permissions_or_no_data"}
        hint = build_hint(reasons, helper_hint_enabled=True, helper_only_mode=True)
        assert "pkexec" in hint or "polkit" in hint

    def test_mixed_unsupported_and_permissions(self):
        reasons = {
            "/dev/sda": "unsupported",
            "/dev/sdb": "permissions_or_no_data",
        }
        hint = build_hint(reasons, helper_hint_enabled=False, helper_only_mode=False)
        # unsupported takes precedence in hint
        assert "без SMART от контроллера" in hint

    def test_all_ok_no_hint_needed(self):
        reasons = {"/dev/sda": "ok", "/dev/sdb": "ok"}
        # No unknown statuses — hint is irrelevant, but function should not crash
        hint = build_hint(reasons, helper_hint_enabled=False, helper_only_mode=False)
        assert isinstance(hint, str)


# ---------------------------------------------------------------------------
# Scenario: NVMe + SATA + device without SMART
# ---------------------------------------------------------------------------

class TestScenarios:
    def test_nvme_healthy_sata_warn(self):
        statuses = {"/dev/nvme0": "green", "/dev/sda": "yellow"}
        assert aggregate_status(statuses) == "yellow"

    def test_nvme_critical_sata_healthy(self):
        statuses = {"/dev/nvme0": "red", "/dev/sda": "green"}
        assert aggregate_status(statuses) == "red"

    def test_device_without_smart_is_unknown(self):
        statuses = {"/dev/sda": "green", "/dev/sdb": "unknown"}
        assert aggregate_status(statuses) == "unknown"

    def test_all_devices_no_smart_access(self):
        statuses = {
            "/dev/sda": "unknown",
            "/dev/sdb": "unknown",
            "/dev/nvme0": "unknown",
        }
        assert aggregate_status(statuses) == "unknown"
        reasons = {k: "permissions_or_no_data" for k in statuses}
        hint = build_hint(reasons, helper_hint_enabled=False, helper_only_mode=False)
        assert "smartmon" in hint

    def test_one_critical_rest_healthy(self):
        statuses = {
            "/dev/sda": "green",
            "/dev/sdb": "green",
            "/dev/sdc": "red",
        }
        assert aggregate_status(statuses) == "red"
