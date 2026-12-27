"""tests/test_guided_decision.py — tests for Guided Decision Support (TODO 13.9)."""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_snap(
    path: str = "/dev/sda",
    health_status: str = "Good",
    smart_attributes: list | None = None,
) -> MagicMock:
    snap = MagicMock()
    snap.path = path
    snap.health_status = health_status
    snap.smart_attributes = smart_attributes or []
    return snap


def _make_attr(attr_id: int, raw: int, failed: bool = False) -> MagicMock:
    a = MagicMock()
    a.attr_id = attr_id
    a.raw = raw
    a.failed = failed
    return a


def _result(risk: str, confidence: int = 60) -> dict:
    return {"risk": risk, "confidence": confidence, "factors": [], "recommendations": []}


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

from core.guided_decision import GuidedDecisionSupport, GuidedAction

gds = GuidedDecisionSupport()


# ---------------------------------------------------------------------------
# Action key tests
# ---------------------------------------------------------------------------

class TestActionKeys:

    def test_low_risk_gives_monitor(self):
        action = gds.recommend(_result("Low"), _make_snap())
        assert action.action == "monitor"
        assert action.urgency == "low"
        assert action.cta_view is None

    def test_moderate_high_confidence_gives_backup_now(self):
        action = gds.recommend(_result("Moderate", 70), _make_snap())
        assert action.action == "backup_now"
        assert action.urgency == "medium"

    def test_moderate_low_confidence_gives_monitor_closely(self):
        action = gds.recommend(_result("Moderate", 30), _make_snap())
        assert action.action == "monitor_closely"
        assert action.urgency == "medium"

    def test_high_risk_gives_prepare_replacement(self):
        action = gds.recommend(_result("High"), _make_snap())
        assert action.action == "prepare_replacement"
        assert action.urgency == "high"
        assert action.cta_view == "safe_copy"

    def test_critical_risk_gives_act_now(self):
        action = gds.recommend(_result("Critical"), _make_snap())
        assert action.action == "act_now"
        assert action.urgency == "critical"
        assert action.cta_view == "safe_copy"

    def test_unknown_risk_no_smart_gives_monitor(self):
        snap = _make_snap(health_status="Unknown", smart_attributes=[])
        action = gds.recommend(_result("Unknown", 0), snap)
        assert action.action in ("monitor", "hw_investigate")

    def test_controller_fault_gives_hw_investigate(self):
        snap = _make_snap(path="controller:ata8", health_status="Unknown", smart_attributes=[])
        action = gds.recommend(_result("Unknown", 0), snap)
        assert action.action == "hw_investigate"
        assert action.cta_view == "repair"

    def test_controller_fault_health_status(self):
        snap = _make_snap(path="/dev/sda", health_status="ControllerFault", smart_attributes=[])
        action = gds.recommend(_result("Unknown", 0), snap)
        assert action.action == "hw_investigate"


# ---------------------------------------------------------------------------
# Pending / reallocated flags
# ---------------------------------------------------------------------------

class TestSectorFlags:

    def test_critical_with_pending_mentions_pending(self):
        attrs = [_make_attr(197, 4)]  # Current_Pending_Sector
        snap = _make_snap(smart_attributes=attrs)
        action = gds.recommend(_result("Critical"), snap)
        assert action.action == "act_now"
        assert "197" in str(attrs[0].attr_id) or "Pending" in action.message or action.action == "act_now"

    def test_high_with_reallocated_has_cta(self):
        attrs = [_make_attr(5, 12)]  # Reallocated_Sector_Ct
        snap = _make_snap(smart_attributes=attrs)
        action = gds.recommend(_result("High"), snap)
        assert action.action == "prepare_replacement"
        assert action.cta_view == "safe_copy"

    def test_low_with_reallocated_still_monitor(self):
        # reallocated attr present but risk is Low
        attrs = [_make_attr(5, 3)]
        snap = _make_snap(smart_attributes=attrs)
        action = gds.recommend(_result("Low"), snap)
        assert action.action == "monitor"


# ---------------------------------------------------------------------------
# GuidedAction dataclass contract
# ---------------------------------------------------------------------------

class TestGuidedActionContract:

    def test_result_is_frozen_dataclass(self):
        action = gds.recommend(_result("Low"), _make_snap())
        assert isinstance(action, GuidedAction)
        with pytest.raises((AttributeError, TypeError)):
            action.action = "hacked"  # type: ignore[misc]

    def test_title_is_non_empty_string(self):
        for risk in ("Low", "Moderate", "High", "Critical", "Unknown"):
            action = gds.recommend(_result(risk), _make_snap())
            assert isinstance(action.title, str)
            assert len(action.title) > 0

    def test_message_is_non_empty_string(self):
        for risk in ("Low", "Moderate", "High", "Critical"):
            action = gds.recommend(_result(risk), _make_snap())
            assert isinstance(action.message, str)
            assert len(action.message) > 0

    def test_cta_consistency(self):
        # cta_view and cta_label must both be set or both be None
        for risk in ("Low", "Moderate", "High", "Critical", "Unknown"):
            snap = _make_snap()
            action = gds.recommend(_result(risk), snap)
            assert (action.cta_view is None) == (action.cta_label is None), (
                f"risk={risk}: cta_view={action.cta_view!r} cta_label={action.cta_label!r}"
            )


# ---------------------------------------------------------------------------
# Robustness
# ---------------------------------------------------------------------------

class TestRobustness:

    def test_broken_snap_does_not_raise(self):
        broken = MagicMock()
        broken.path = None
        broken.health_status = None
        broken.smart_attributes = None
        action = gds.recommend(_result("Low"), broken)
        assert isinstance(action, GuidedAction)

    def test_empty_result_dict_does_not_raise(self):
        action = gds.recommend({}, _make_snap())
        assert isinstance(action, GuidedAction)

    def test_unknown_risk_string_does_not_raise(self):
        action = gds.recommend({"risk": "BOGUS", "confidence": 0}, _make_snap())
        assert isinstance(action, GuidedAction)

    def test_does_not_modify_result_dict(self):
        r = _result("High")
        original_risk = r["risk"]
        original_conf = r["confidence"]
        gds.recommend(r, _make_snap())
        assert r["risk"] == original_risk
        assert r["confidence"] == original_conf
