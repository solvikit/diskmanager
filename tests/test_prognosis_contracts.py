"""Tests for core/prognosis_contracts.py and core/prognosis_engine.py (TODO 8.7).

Covers:
  - PrognosisEngine Protocol compliance (RulePrognosisEngine)
  - PrognosisArbiter invariants (risk escalation, confidence penalty, LLM text-only)
  - EngineRegistry (register, authoritative, advisory, experimental)
  - FeatureStore / extract_features
  - compute_prognosis audit payload
  - _evaluate_from_features (feature-only path)

Run: venv/bin/python3 -m pytest tests/test_prognosis_contracts.py -v
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.prognosis_contracts import (
    ENGINE_REGISTRY,
    FEATURE_SCHEMA,
    FEATURE_SCHEMA_VERSION,
    EngineRegistry,
    FeatureStore,
    FinalPrognosis,
    PrognosisArbiter,
    PrognosisAudit,
    PrognosisEngine,
    PrognosisResult,
    _risk_to_lifetime,
)
from core.prognosis_engine import (
    RulePrognosisEngine,
    _evaluate_from_features,
    extract_features,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_result(
    engine_id: str = "rule_v1",
    engine_type: str = "rule",
    trust_level: str = "authoritative",
    risk: str = "Low",
    lifetime: str = ">12m",
    confidence: int = 60,
    factors: list[str] | None = None,
    recommendations: list[str] | None = None,
    signals: list[str] | None = None,
    explanation: str = "",
) -> PrognosisResult:
    return PrognosisResult(
        engine_id=engine_id,
        engine_type=engine_type,  # type: ignore[arg-type]
        trust_level=trust_level,  # type: ignore[arg-type]
        risk=risk,  # type: ignore[arg-type]
        lifetime=lifetime,  # type: ignore[arg-type]
        confidence=confidence,
        factors=factors or [],
        recommendations=recommendations or [],
        signals=signals or [],
        explanation=explanation,
    )


def _make_snap(
    health_status: str = "Good",
    temperature_c: float | None = None,
    power_on_hours: int | None = None,
    smart_attributes: list | None = None,
):
    """Build a minimal DeviceSnapshot-like object."""
    snap = MagicMock()
    snap.health_status = health_status
    snap.temperature_c = temperature_c
    snap.power_on_hours = power_on_hours
    snap.smart_attributes = smart_attributes or []
    return snap


def _make_attr(attr_id: int, name: str, raw: int, failed: bool = False):
    a = MagicMock()
    a.attr_id = attr_id
    a.name = name
    a.raw = raw
    a.failed = failed
    return a


# ---------------------------------------------------------------------------
# FeatureStore
# ---------------------------------------------------------------------------

class TestFeatureStore:
    def test_get_existing_key(self):
        fs = FeatureStore(schema_version="1.0", features={"power_on_hours": 1000})
        assert fs.get("power_on_hours") == 1000

    def test_get_missing_key_returns_default(self):
        fs = FeatureStore(schema_version="1.0", features={})
        assert fs.get("power_on_hours") is None
        assert fs.get("power_on_hours", 0) == 0

    def test_frozen(self):
        fs = FeatureStore(schema_version="1.0", features={})
        with pytest.raises((AttributeError, TypeError)):
            fs.schema_version = "2.0"  # type: ignore[misc]

    def test_schema_version_constant(self):
        assert FEATURE_SCHEMA_VERSION == "1.0"

    def test_schema_keys_match_spec(self):
        expected = {
            "power_on_hours", "temperature_c", "temperature_trend",
            "reallocated_sectors", "pending_sectors", "uncorrectable_sectors",
            "crc_errors", "spin_retry_count", "command_timeout",
            "end_to_end_errors", "reported_uncorrectable",
            "smart_passed", "controller_fault_score",
        }
        assert set(FEATURE_SCHEMA.keys()) == expected


# ---------------------------------------------------------------------------
# extract_features
# ---------------------------------------------------------------------------

class TestExtractFeatures:
    def test_basic_extraction(self):
        snap = _make_snap(
            health_status="Good",
            temperature_c=35.0,
            power_on_hours=5000,
            smart_attributes=[
                _make_attr(5, "Reallocated_Sector_Ct", 3),
                _make_attr(197, "Current_Pending_Sector", 1),
            ],
        )
        fs = extract_features(snap)
        assert fs.schema_version == FEATURE_SCHEMA_VERSION
        assert fs.get("temperature_c") == 35.0
        assert fs.get("power_on_hours") == 5000
        assert fs.get("reallocated_sectors") == 3
        assert fs.get("pending_sectors") == 1
        assert fs.get("smart_passed") is True

    def test_failed_health_sets_smart_passed_false(self):
        snap = _make_snap(health_status="Failed")
        fs = extract_features(snap)
        assert fs.get("smart_passed") is False

    def test_unknown_health_sets_smart_passed_false(self):
        snap = _make_snap(health_status="Unknown")
        fs = extract_features(snap)
        assert fs.get("smart_passed") is False

    def test_missing_attrs_default_to_zero(self):
        snap = _make_snap()
        fs = extract_features(snap)
        assert fs.get("reallocated_sectors") == 0
        assert fs.get("crc_errors") == 0
        assert fs.get("controller_fault_score") == 0

    def test_controller_fault_score_sums_caution_attrs(self):
        snap = _make_snap(smart_attributes=[
            _make_attr(171, "SSD_Program_Fail", 2),
            _make_attr(172, "SSD_Erase_Fail", 3),
            _make_attr(183, "Runtime_Bad_Block", 1),
        ])
        fs = extract_features(snap)
        assert fs.get("controller_fault_score") == 6

    def test_temperature_trend_is_none_in_v1(self):
        snap = _make_snap()
        fs = extract_features(snap)
        assert fs.get("temperature_trend") is None


# ---------------------------------------------------------------------------
# PrognosisResult
# ---------------------------------------------------------------------------

class TestPrognosisResult:
    def test_frozen(self):
        r = _make_result()
        with pytest.raises((AttributeError, TypeError)):
            r.risk = "High"  # type: ignore[misc]

    def test_default_lists_are_empty(self):
        r = _make_result()
        assert r.factors == []
        assert r.recommendations == []
        assert r.signals == []
        assert r.explanation == ""


# ---------------------------------------------------------------------------
# PrognosisArbiter — invariants
# ---------------------------------------------------------------------------

class TestPrognosisArbiter:
    def setup_method(self):
        self.arbiter = PrognosisArbiter()

    def _rule(self, risk="Low", confidence=70) -> PrognosisResult:
        return _make_result(
            engine_id="rule_v1", engine_type="rule",
            trust_level="authoritative", risk=risk, confidence=confidence,
        )

    def _advisory(self, risk="Low", confidence=70, engine_id="ml_v1") -> PrognosisResult:
        return _make_result(
            engine_id=engine_id, engine_type="ml",
            trust_level="advisory", risk=risk, confidence=confidence,
        )

    def _llm(self, explanation="Some text") -> PrognosisResult:
        return _make_result(
            engine_id="llm_explain", engine_type="llm",
            trust_level="experimental", risk="Unknown", confidence=0,
            explanation=explanation,
        )

    # --- Basic combine ---

    def test_no_advisory_returns_rule_result(self):
        rule = self._rule(risk="Moderate", confidence=65)
        final = self.arbiter.combine(rule, [])
        assert final.risk == "Moderate"
        assert final.confidence == 65

    def test_audit_engines_used_contains_rule(self):
        rule = self._rule()
        final = self.arbiter.combine(rule, [])
        assert "rule_v1" in final.audit.engines_used

    # --- Risk escalation invariant ---

    def test_advisory_escalates_risk(self):
        rule = self._rule(risk="Low", confidence=70)
        adv = self._advisory(risk="High", confidence=70)
        final = self.arbiter.combine(rule, [adv])
        assert final.risk == "High"

    def test_advisory_cannot_reduce_risk(self):
        rule = self._rule(risk="High", confidence=70)
        adv = self._advisory(risk="Low", confidence=70)
        final = self.arbiter.combine(rule, [adv])
        assert final.risk == "High"

    def test_multiple_advisories_take_max_risk(self):
        rule = self._rule(risk="Low", confidence=80)
        adv1 = self._advisory(risk="Moderate", confidence=80, engine_id="ml_1")
        adv2 = self._advisory(risk="Critical", confidence=80, engine_id="ml_2")
        final = self.arbiter.combine(rule, [adv1, adv2])
        assert final.risk == "Critical"

    # --- Confidence penalty invariant ---

    def test_advisory_penalizes_confidence(self):
        rule = self._rule(risk="Low", confidence=80)
        adv = self._advisory(risk="Low", confidence=50)
        final = self.arbiter.combine(rule, [adv])
        assert final.confidence == 50

    def test_advisory_cannot_increase_confidence(self):
        rule = self._rule(risk="Low", confidence=50)
        adv = self._advisory(risk="Low", confidence=90)
        final = self.arbiter.combine(rule, [adv])
        assert final.confidence == 50

    def test_multiple_advisories_take_min_confidence(self):
        rule = self._rule(risk="Low", confidence=80)
        adv1 = self._advisory(risk="Low", confidence=60, engine_id="ml_1")
        adv2 = self._advisory(risk="Low", confidence=40, engine_id="ml_2")
        final = self.arbiter.combine(rule, [adv1, adv2])
        assert final.confidence == 40

    # --- LLM text-only invariant ---

    def test_llm_does_not_change_risk(self):
        rule = self._rule(risk="Low", confidence=70)
        llm = self._llm("Disk looks fine based on patterns")
        final = self.arbiter.combine(rule, [llm])
        assert final.risk == "Low"

    def test_llm_does_not_change_confidence(self):
        rule = self._rule(risk="Low", confidence=70)
        llm = self._llm("Some explanation")
        final = self.arbiter.combine(rule, [llm])
        assert final.confidence == 70

    def test_llm_explanation_passed_through(self):
        rule = self._rule()
        final = self.arbiter.combine(rule, [], llm_explanation="Custom explanation")
        assert final.explanation == "Custom explanation"

    def test_no_llm_uses_disclaimer(self):
        rule = self._rule()
        final = self.arbiter.combine(rule, [])
        assert PrognosisArbiter.DISCLAIMER in final.explanation

    # --- Non-authoritative rule raises ---

    def test_non_authoritative_rule_raises(self):
        bad_rule = _make_result(trust_level="advisory")
        with pytest.raises(ValueError, match="authoritative"):
            self.arbiter.combine(bad_rule, [])

    # --- Audit record ---

    def test_audit_records_advisory_override(self):
        rule = self._rule(risk="Low", confidence=80)
        adv = self._advisory(risk="High", confidence=60)
        final = self.arbiter.combine(rule, [adv])
        assert len(final.audit.advisory_overrides) == 1
        override = final.audit.advisory_overrides[0]
        assert override["engine_id"] == "ml_v1"
        assert override["risk"] == "High"

    def test_audit_rule_risk_unchanged(self):
        rule = self._rule(risk="Low", confidence=80)
        adv = self._advisory(risk="Critical", confidence=30)
        final = self.arbiter.combine(rule, [adv])
        assert final.audit.rule_risk == "Low"
        assert final.audit.final_risk == "Critical"

    def test_audit_timestamp_is_iso8601(self):
        rule = self._rule()
        final = self.arbiter.combine(rule, [])
        import datetime
        datetime.datetime.fromisoformat(final.audit.timestamp)  # must not raise

    # --- Factors and recommendations merge ---

    def test_factors_merged_rule_first(self):
        rule = _make_result(
            trust_level="authoritative", engine_type="rule",
            factors=["rule_factor"], recommendations=["rule_rec"],
        )
        adv = _make_result(
            engine_id="ml_v1", engine_type="ml", trust_level="advisory",
            factors=["ml_factor"], recommendations=["ml_rec"],
        )
        final = self.arbiter.combine(rule, [adv])
        assert final.factors[0] == "rule_factor"
        assert "ml_factor" in final.factors
        assert final.recommendations[0] == "rule_rec"
        assert "ml_rec" in final.recommendations

    def test_duplicate_factors_not_repeated(self):
        rule = _make_result(
            trust_level="authoritative", engine_type="rule",
            factors=["shared_factor"],
        )
        adv = _make_result(
            engine_id="ml_v1", engine_type="ml", trust_level="advisory",
            factors=["shared_factor", "extra"],
        )
        final = self.arbiter.combine(rule, [adv])
        assert final.factors.count("shared_factor") == 1

    # --- Lifetime derived from final risk ---

    def test_lifetime_derived_from_final_risk(self):
        rule = self._rule(risk="Low")
        adv = self._advisory(risk="Critical")
        final = self.arbiter.combine(rule, [adv])
        assert final.risk == "Critical"
        assert final.lifetime == "<1m"


# ---------------------------------------------------------------------------
# _risk_to_lifetime
# ---------------------------------------------------------------------------

class TestRiskToLifetime:
    @pytest.mark.parametrize("risk,expected", [
        ("Critical", "<1m"),
        ("High",     "1-6m"),
        ("Moderate", "6-12m"),
        ("Low",      ">12m"),
        ("Unknown",  "Unknown"),
    ])
    def test_mapping(self, risk, expected):
        assert _risk_to_lifetime(risk) == expected  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# EngineRegistry
# ---------------------------------------------------------------------------

def _make_stub_engine(engine_id: str, engine_type: str, trust_level: str):
    """Create a minimal real object that satisfies the PrognosisEngine Protocol."""

    class _StubEngine:
        pass

    stub = _StubEngine()
    stub.engine_id = engine_id        # type: ignore[attr-defined]
    stub.engine_type = engine_type    # type: ignore[attr-defined]
    stub.trust_level = trust_level    # type: ignore[attr-defined]

    def evaluate(features, context):
        return _make_result(engine_id=engine_id, engine_type=engine_type,  # type: ignore[arg-type]
                            trust_level=trust_level)  # type: ignore[arg-type]

    stub.evaluate = evaluate          # type: ignore[attr-defined]
    return stub


class TestEngineRegistry:
    def test_register_and_get(self):
        reg = EngineRegistry()
        eng = _make_stub_engine("rule_v1", "rule", "authoritative")
        reg.register(eng)
        assert reg.get("rule_v1") is eng

    def test_authoritative_returns_rule_engine(self):
        reg = EngineRegistry()
        eng = _make_stub_engine("rule_v1", "rule", "authoritative")
        reg.register(eng)
        assert reg.authoritative() is eng

    def test_advisory_returns_ml_engines(self):
        reg = EngineRegistry()
        rule = _make_stub_engine("rule_v1", "rule", "authoritative")
        ml = _make_stub_engine("ml_v1", "ml", "advisory")
        reg.register(rule)
        reg.register(ml)
        assert ml in reg.advisory()
        assert rule not in reg.advisory()

    def test_experimental_returns_llm_engines(self):
        reg = EngineRegistry()
        llm = _make_stub_engine("llm_explain", "llm", "experimental")
        reg.register(llm)
        assert llm in reg.experimental()

    def test_all_ids(self):
        reg = EngineRegistry()
        reg.register(_make_stub_engine("rule_v1", "rule", "authoritative"))
        reg.register(_make_stub_engine("ml_v1", "ml", "advisory"))
        assert set(reg.all_ids()) == {"rule_v1", "ml_v1"}

    def test_no_authoritative_returns_none(self):
        reg = EngineRegistry()
        assert reg.authoritative() is None

    def test_register_non_protocol_raises(self):
        reg = EngineRegistry()
        with pytest.raises(TypeError):
            reg.register("not_an_engine")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Global ENGINE_REGISTRY — rule_v1 registered on import
# ---------------------------------------------------------------------------

class TestGlobalEngineRegistry:
    def test_rule_v1_registered(self):
        assert ENGINE_REGISTRY.get("rule_v1") is not None

    def test_rule_v1_is_authoritative(self):
        eng = ENGINE_REGISTRY.authoritative()
        assert eng is not None
        assert eng.engine_id == "rule_v1"
        assert eng.trust_level == "authoritative"

    def test_rule_v1_implements_protocol(self):
        eng = ENGINE_REGISTRY.get("rule_v1")
        assert isinstance(eng, PrognosisEngine)


# ---------------------------------------------------------------------------
# RulePrognosisEngine
# ---------------------------------------------------------------------------

class TestRulePrognosisEngine:
    def setup_method(self):
        self.engine = RulePrognosisEngine()

    def test_engine_id(self):
        assert self.engine.engine_id == "rule_v1"

    def test_engine_type(self):
        assert self.engine.engine_type == "rule"

    def test_trust_level(self):
        assert self.engine.trust_level == "authoritative"

    def test_implements_protocol(self):
        assert isinstance(self.engine, PrognosisEngine)

    def test_evaluate_with_snap_returns_result(self):
        snap = _make_snap(health_status="Good", temperature_c=35.0, power_on_hours=1000)
        fs = FeatureStore(schema_version=FEATURE_SCHEMA_VERSION, features={})
        result = self.engine.evaluate(fs, context={"snap": snap})
        assert isinstance(result, PrognosisResult)
        assert result.engine_id == "rule_v1"
        assert result.risk in ("Low", "Moderate", "High", "Critical", "Unknown")

    def test_evaluate_without_snap_uses_features(self):
        fs = FeatureStore(
            schema_version=FEATURE_SCHEMA_VERSION,
            features={"smart_passed": True, "reallocated_sectors": 0},
        )
        result = self.engine.evaluate(fs, context={})
        assert isinstance(result, PrognosisResult)
        assert result.risk in ("Low", "Moderate", "High", "Critical", "Unknown")

    def test_evaluate_failed_snap_returns_critical_or_high(self):
        snap = _make_snap(health_status="Failed")
        fs = FeatureStore(schema_version=FEATURE_SCHEMA_VERSION, features={})
        result = self.engine.evaluate(fs, context={"snap": snap})
        assert result.risk in ("Critical", "High")

    def test_evaluate_good_snap_returns_low(self):
        snap = _make_snap(health_status="Good", temperature_c=30.0, power_on_hours=100)
        fs = FeatureStore(schema_version=FEATURE_SCHEMA_VERSION, features={})
        result = self.engine.evaluate(fs, context={"snap": snap})
        assert result.risk == "Low"


# ---------------------------------------------------------------------------
# _evaluate_from_features (feature-only path)
# ---------------------------------------------------------------------------

class TestEvaluateFromFeatures:
    def _fs(self, **kwargs) -> FeatureStore:
        return FeatureStore(schema_version=FEATURE_SCHEMA_VERSION, features=kwargs)

    def test_failed_smart_gives_critical_risk(self):
        result = _evaluate_from_features(self._fs(smart_passed=False))
        assert result["risk"] in ("Critical", "High")

    def test_good_smart_no_issues_gives_low(self):
        result = _evaluate_from_features(self._fs(
            smart_passed=True,
            reallocated_sectors=0,
            pending_sectors=0,
            temperature_c=30.0,
            power_on_hours=1000,
        ))
        assert result["risk"] == "Low"

    def test_critical_temp_escalates_risk(self):
        result = _evaluate_from_features(self._fs(
            smart_passed=True,
            temperature_c=65.0,
        ))
        assert result["risk"] in ("Moderate", "High", "Critical")

    def test_high_poh_escalates_risk(self):
        result = _evaluate_from_features(self._fs(
            smart_passed=True,
            power_on_hours=55_000,
        ))
        assert result["risk"] in ("Moderate", "High", "Critical")

    def test_reallocated_sectors_escalates_risk(self):
        result = _evaluate_from_features(self._fs(
            smart_passed=True,
            reallocated_sectors=5,
        ))
        assert result["risk"] in ("Moderate", "High", "Critical")

    def test_audit_payload_present(self):
        result = _evaluate_from_features(self._fs(smart_passed=True))
        assert "audit" in result
        assert result["audit"]["engines_used"] == ["rule_v1"]
        assert "timestamp" in result["audit"]

    def test_unknown_smart_gives_unknown_risk(self):
        result = _evaluate_from_features(self._fs())
        assert result["risk"] == "Unknown"


# ---------------------------------------------------------------------------
# compute_prognosis audit payload
# ---------------------------------------------------------------------------

class TestComputePrognosisAudit:
    def test_audit_key_present(self):
        from core.prognosis_engine import compute_prognosis
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert "audit" in result

    def test_audit_engines_used(self):
        from core.prognosis_engine import compute_prognosis
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert result["audit"]["engines_used"] == ["rule_v1"]

    def test_audit_rule_risk_matches_final_risk(self):
        from core.prognosis_engine import compute_prognosis
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert result["audit"]["rule_risk"] == result["risk"]
        assert result["audit"]["final_risk"] == result["risk"]

    def test_audit_advisory_overrides_empty_in_v1(self):
        from core.prognosis_engine import compute_prognosis
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert result["audit"]["advisory_overrides"] == []

    def test_audit_timestamp_is_iso8601(self):
        import datetime
        from core.prognosis_engine import compute_prognosis
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        datetime.datetime.fromisoformat(result["audit"]["timestamp"])


# ---------------------------------------------------------------------------
# Safety invariant: advisory can only escalate, never reduce
# ---------------------------------------------------------------------------

class TestSafetyInvariants:
    """Parametric tests verifying the core safety invariants hold
    for all risk level combinations."""

    RISKS = ["Low", "Moderate", "High", "Critical"]

    @pytest.mark.parametrize("rule_risk", ["Low", "Moderate", "High", "Critical"])
    @pytest.mark.parametrize("adv_risk",  ["Low", "Moderate", "High", "Critical"])
    def test_final_risk_gte_rule_risk(self, rule_risk, adv_risk):
        arbiter = PrognosisArbiter()
        rule = _make_result(
            trust_level="authoritative", engine_type="rule",
            risk=rule_risk, confidence=70,
        )
        adv = _make_result(
            engine_id="ml_v1", engine_type="ml", trust_level="advisory",
            risk=adv_risk, confidence=70,
        )
        final = arbiter.combine(rule, [adv])
        from core.prognosis_contracts import _RISK_ORDER
        assert _RISK_ORDER[final.risk] >= _RISK_ORDER[rule_risk]

    @pytest.mark.parametrize("rule_conf", [20, 50, 80])
    @pytest.mark.parametrize("adv_conf",  [10, 50, 90])
    def test_final_confidence_lte_rule_confidence(self, rule_conf, adv_conf):
        arbiter = PrognosisArbiter()
        rule = _make_result(
            trust_level="authoritative", engine_type="rule",
            risk="Low", confidence=rule_conf,
        )
        adv = _make_result(
            engine_id="ml_v1", engine_type="ml", trust_level="advisory",
            risk="Low", confidence=adv_conf,
        )
        final = arbiter.combine(rule, [adv])
        assert final.confidence <= rule_conf


# ---------------------------------------------------------------------------
# Cumulative counters: alarm only while growing
# ---------------------------------------------------------------------------

class TestCumulativeCounterGating:
    """Накопительные счётчики не поднимают риск, когда перестали расти."""

    @pytest.fixture(autouse=True)
    def _trend_file(self, tmp_path, monkeypatch):
        import core.crc_trend as ct
        monkeypatch.setattr(ct, "STATE_PATH", tmp_path / "trend.json")

    def _snap(self, *attrs, serial="PROG1"):
        snap = _make_snap(health_status="Good", smart_attributes=list(attrs))
        snap.serial = serial
        snap.path = "/dev/sdX"
        return snap

    def test_stable_e2e_does_not_escalate(self):
        from core.crc_trend import is_counter_growing
        from core.prognosis_engine import compute_prognosis
        is_counter_growing("PROG1", "e2e", 6)          # базовая точка
        snap = self._snap(_make_attr(184, "End-to-End", 6))
        result = compute_prognosis(snap)
        assert result["risk"] in ("Low", "Unknown")
        assert not any("End-to-End" in f for f in result["factors"])

    def test_growing_e2e_escalates(self):
        from core.crc_trend import is_counter_growing
        from core.prognosis_engine import compute_prognosis
        is_counter_growing("PROG1", "e2e", 6)
        is_counter_growing("PROG1", "e2e", 8)          # рост
        snap = self._snap(_make_attr(184, "End-to-End", 8))
        result = compute_prognosis(snap)
        assert result["risk"] in ("Moderate", "High", "Critical")

    def test_no_serial_counter_stays_active(self):
        from core.prognosis_engine import compute_prognosis
        snap = self._snap(_make_attr(184, "End-to-End", 6), serial="")
        result = compute_prognosis(snap)
        assert result["risk"] in ("Moderate", "High", "Critical")

    def test_stable_timeout_does_not_escalate(self):
        from core.crc_trend import is_counter_growing
        from core.prognosis_engine import compute_prognosis
        is_counter_growing("PROG1", "timeouts", 15)
        snap = self._snap(_make_attr(188, "Command Timeout", 15))
        result = compute_prognosis(snap)
        assert result["risk"] in ("Low", "Unknown")

    def test_failed_attr_stable_does_not_score(self):
        from core.crc_trend import is_counter_growing
        from core.prognosis_engine import compute_prognosis
        is_counter_growing("PROG1", "e2e", 6)          # база — не растёт
        snap = self._snap(_make_attr(184, "End-to-End", 6, failed=True))
        result = compute_prognosis(snap)
        assert result["risk"] in ("Low", "Unknown")
        assert not any("ниже порога" in f for f in result["factors"])

    def test_failed_attr_growing_scores(self):
        from core.crc_trend import is_counter_growing
        from core.prognosis_engine import compute_prognosis
        is_counter_growing("PROG1", "e2e", 6)
        is_counter_growing("PROG1", "e2e", 9)          # рост
        snap = self._snap(_make_attr(184, "End-to-End", 9, failed=True))
        result = compute_prognosis(snap)
        assert result["risk"] in ("Moderate", "High", "Critical")
