"""core/prognosis_contracts.py — Forward-compatible contracts for the Prognosis Engine.

Status: v1 architectural foundation only.
        No ML/LLM runtime components are instantiated here.
        All runtime prognosis in v1 is performed by RulePrognosisEngine.

Design invariants (non-negotiable):
  - Rule-based engine is always authoritative.
  - Advisory (ML) engines can only ESCALATE risk, never reduce it.
  - Advisory (ML) engines can only PENALIZE confidence, never increase it.
  - LLM engines are experimental and produce text only — no risk/confidence changes.
  - DiskManager never relies exclusively on ML/LLM for disk-state decisions.

See also: docs/PROGNOSIS_FUTURE_DESIGN.md, docs/ML_LLM_PR_CHECKLIST.md
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

from core.i18n import N_, _

# ---------------------------------------------------------------------------
# Risk / lifetime / trust vocabulary
# ---------------------------------------------------------------------------

RiskLevel = Literal["Low", "Moderate", "High", "Critical", "Unknown"]
LifetimeBucket = Literal[">12m", "6-12m", "1-6m", "<1m", "Unknown"]
EngineType = Literal["rule", "ml", "llm"]
TrustLevel = Literal["authoritative", "advisory", "experimental"]

_RISK_ORDER: dict[RiskLevel, int] = {
    "Unknown":  0,
    "Low":      1,
    "Moderate": 2,
    "High":     3,
    "Critical": 4,
}

# ---------------------------------------------------------------------------
# Feature store — versioned, engine-agnostic, UI-agnostic
# ---------------------------------------------------------------------------

FEATURE_SCHEMA_VERSION = "1.0"

FEATURE_SCHEMA: dict[str, str] = {
    "power_on_hours":        "int",
    "temperature_c":         "float",
    "temperature_trend":     "float",   # °C/hour, positive = rising
    "reallocated_sectors":   "int",
    "pending_sectors":       "int",
    "uncorrectable_sectors": "int",
    "crc_errors":            "int",
    "spin_retry_count":      "int",
    "command_timeout":       "int",
    "end_to_end_errors":     "int",
    "reported_uncorrectable":"int",
    "smart_passed":          "bool",
    "controller_fault_score":"int",     # composite: sum of caution-attr raw values
}


@dataclass(frozen=True)
class FeatureStore:
    """Normalized, versioned feature vector extracted from a device snapshot.

    Rule: models adapt to schema — schema is never retrofitted to a specific model.
    """

    schema_version: str
    features: dict[str, Any]

    def get(self, key: str, default: Any = None) -> Any:
        return self.features.get(key, default)


# ---------------------------------------------------------------------------
# Structured factor (TODO 10.4 — ExplainabilityTree)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PrognosisFactor:
    """Single structured factor contributing to prognosis risk score.

    Invariant: adding PrognosisFactor is backward-compatible.
    If structured_factors=[] — no explainable factors, block hidden in UI.
    """

    attribute: str          # SMART attribute name or synthetic key, e.g. "reallocated_sectors"
    label: str              # Human-readable i18n label, e.g. "Переназначенные секторы"
    value: int | float      # Current raw value
    threshold: int | float  # Warn/critical threshold that triggered this factor
    weight: int             # Contribution to risk score, 1–5 (5 = most critical)
    category: str           # "smart" | "temperature" | "wear" | "health"


# ---------------------------------------------------------------------------
# Prognosis result types
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class PrognosisResult:
    """Output of a single PrognosisEngine.evaluate() call."""

    engine_id: str
    engine_type: EngineType
    trust_level: TrustLevel
    risk: RiskLevel
    lifetime: LifetimeBucket
    confidence: int                     # 0-100
    factors: list[str] = field(default_factory=list)
    recommendations: list[str] = field(default_factory=list)
    signals: list[str] = field(default_factory=list)   # ML/LLM advisory signals
    explanation: str = ""               # LLM-generated text (experimental)


@dataclass(frozen=True)
class FinalPrognosis:
    """Arbitrated output combining rule + advisory results.

    Invariants enforced by PrognosisArbiter:
      final_risk       = max(rule_risk, advisory_risks)
      final_confidence = min(rule_confidence, advisory_confidences)
    """

    risk: RiskLevel
    lifetime: LifetimeBucket
    confidence: int
    factors: list[str]
    recommendations: list[str]
    explanation: str
    audit: "PrognosisAudit"


@dataclass(frozen=True)
class PrognosisAudit:
    """Immutable audit record for a single prognosis run."""

    rule_risk: RiskLevel
    rule_confidence: int
    advisory_overrides: list[dict[str, Any]]   # [{engine_id, risk, confidence_penalty}]
    final_risk: RiskLevel
    final_confidence: int
    engines_used: list[str]
    timestamp: str                              # ISO-8601


# ---------------------------------------------------------------------------
# Engine Protocol
# ---------------------------------------------------------------------------

@runtime_checkable
class PrognosisEngine(Protocol):
    """Contract that every prognosis engine must satisfy.

    engine_type classification:
      "rule" -> trust_level "authoritative"   (v1 RulePrognosisEngine)
      "ml"   -> trust_level "advisory"        (v2+ only)
      "llm"  -> trust_level "experimental"    (v2+ only, text-only)
    """

    engine_id: str
    engine_type: EngineType
    trust_level: TrustLevel

    def evaluate(
        self,
        features: FeatureStore,
        context: dict[str, Any],
    ) -> PrognosisResult:
        """Evaluate prognosis from normalized features.

        Must never raise — return Unknown risk on any internal error.
        """
        ...


# ---------------------------------------------------------------------------
# Arbitration layer (mandatory safety gate)
# ---------------------------------------------------------------------------

class PrognosisArbiter:
    """Combines rule-based authoritative result with advisory engine outputs.

    Safety invariants (enforced, not configurable):
      final_risk       = max(rule_risk, all advisory risks)
      final_confidence = min(rule_confidence, all advisory confidences)

    Advisory engines can only escalate risk and penalize confidence.
    LLM engines contribute explanation text only — they do not affect risk/confidence.
    """

    DISCLAIMER = (
        N_("⚠ Это вероятностная оценка на основе исторических паттернов и текущей телеметрии. "
        "Она не является гарантией работоспособности или отказа диска.")
    )

    def combine(
        self,
        rule_result: PrognosisResult,
        advisory_results: list[PrognosisResult],
        *,
        llm_explanation: str = "",
    ) -> FinalPrognosis:
        """Arbitrate rule + advisory results into a single FinalPrognosis.

        Args:
            rule_result:       Output of the authoritative rule engine.
            advisory_results:  Outputs of advisory (ml) engines. May be empty.
            llm_explanation:   Optional LLM-generated text (experimental).
                               Does NOT influence risk or confidence.
        """
        if rule_result.trust_level != "authoritative":
            raise ValueError(
                f"rule_result must come from an authoritative engine, "
                f"got trust_level={rule_result.trust_level!r}"
            )

        final_risk = rule_result.risk
        final_confidence = rule_result.confidence
        advisory_overrides: list[dict[str, Any]] = []

        for adv in advisory_results:
            if adv.trust_level not in ("advisory", "experimental"):
                continue
            if adv.engine_type == "llm":
                continue  # LLM never changes risk/confidence

            adv_risk_order = _RISK_ORDER.get(adv.risk, 0)
            cur_risk_order = _RISK_ORDER.get(final_risk, 0)
            if adv_risk_order > cur_risk_order:
                final_risk = adv.risk

            if adv.confidence < final_confidence:
                final_confidence = adv.confidence

            advisory_overrides.append({
                "engine_id": adv.engine_id,
                "risk": adv.risk,
                "confidence": adv.confidence,
                "signals": adv.signals,
            })

        # Merge factors and recommendations (rule first, then advisory additions)
        all_factors = list(rule_result.factors)
        all_recs = list(rule_result.recommendations)
        for adv in advisory_results:
            for f in adv.factors:
                if f not in all_factors:
                    all_factors.append(f)
            for r in adv.recommendations:
                if r not in all_recs:
                    all_recs.append(r)

        # Derive lifetime from final risk (same mapping as rule engine)
        lifetime = _risk_to_lifetime(final_risk)

        audit = PrognosisAudit(
            rule_risk=rule_result.risk,
            rule_confidence=rule_result.confidence,
            advisory_overrides=advisory_overrides,
            final_risk=final_risk,
            final_confidence=final_confidence,
            engines_used=[rule_result.engine_id] + [a.engine_id for a in advisory_results],
            timestamp=datetime.datetime.now(datetime.timezone.utc).isoformat(),
        )

        explanation = llm_explanation or _(self.DISCLAIMER)

        return FinalPrognosis(
            risk=final_risk,
            lifetime=lifetime,
            confidence=final_confidence,
            factors=all_factors,
            recommendations=all_recs,
            explanation=explanation,
            audit=audit,
        )


def _risk_to_lifetime(risk: RiskLevel) -> LifetimeBucket:
    return {
        "Critical": "<1m",
        "High":     "1-6m",
        "Moderate": "6-12m",
        "Low":      ">12m",
    }.get(risk, "Unknown")


# ---------------------------------------------------------------------------
# Engine registry
# ---------------------------------------------------------------------------

class EngineRegistry:
    """Central registry of all registered prognosis engines.

    v1: only RulePrognosisEngine is registered.
    v2+: ML/LLM engines are registered here after passing the ML/LLM PR checklist.

    Registration rules:
      - Exactly one "authoritative" engine must be registered at all times.
      - "advisory" engines are optional and must satisfy PrognosisEngine Protocol.
      - "experimental" (LLM) engines are optional and disabled by default.
    """

    def __init__(self) -> None:
        self._engines: dict[str, PrognosisEngine] = {}

    def register(self, engine: PrognosisEngine) -> None:
        if not isinstance(engine, PrognosisEngine):
            raise TypeError(
                f"Engine {engine!r} does not implement PrognosisEngine Protocol"
            )
        self._engines[engine.engine_id] = engine

    def get(self, engine_id: str) -> PrognosisEngine | None:
        return self._engines.get(engine_id)

    def authoritative(self) -> PrognosisEngine | None:
        for eng in self._engines.values():
            if eng.trust_level == "authoritative":
                return eng
        return None

    def advisory(self) -> list[PrognosisEngine]:
        return [e for e in self._engines.values() if e.trust_level == "advisory"]

    def experimental(self) -> list[PrognosisEngine]:
        return [e for e in self._engines.values() if e.trust_level == "experimental"]

    def all_ids(self) -> list[str]:
        return list(self._engines.keys())


# Singleton registry — populated by prognosis_engine.py on import
ENGINE_REGISTRY = EngineRegistry()
