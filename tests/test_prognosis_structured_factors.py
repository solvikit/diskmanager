"""tests/test_prognosis_structured_factors.py — Unit tests for TODO 10.4 structured factors."""

from __future__ import annotations

from unittest.mock import MagicMock
import pytest

from core.prognosis_contracts import PrognosisFactor
from core.prognosis_engine import compute_prognosis


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_snap(
    health_status: str = "Good",
    smart_attributes: list | None = None,
    temperature_c: float | None = None,
    power_on_hours: int | None = None,
    path: str = "/dev/sda",
) -> MagicMock:
    snap = MagicMock()
    snap.path = path
    snap.health_status = health_status
    snap.smart_attributes = smart_attributes or []
    snap.temperature_c = temperature_c
    snap.power_on_hours = power_on_hours
    snap.model = ""
    snap.model_family = ""
    return snap


def _make_attr(attr_id: int, raw: int, name: str = "TestAttr", failed: bool = False) -> MagicMock:
    a = MagicMock()
    a.attr_id = attr_id
    a.raw = raw
    a.name = name
    a.failed = failed
    return a


# ---------------------------------------------------------------------------
# Backward compatibility
# ---------------------------------------------------------------------------

class TestBackwardCompat:

    def test_result_still_has_factors_list(self):
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert "factors" in result
        assert isinstance(result["factors"], list)

    def test_result_still_has_recommendations(self):
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert "recommendations" in result

    def test_result_still_has_risk_confidence_lifetime(self):
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert "risk" in result
        assert "confidence" in result
        assert "lifetime" in result

    def test_structured_factors_key_present(self):
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert "structured_factors" in result

    def test_structured_factors_empty_for_good_disk(self):
        snap = _make_snap(health_status="Good")
        result = compute_prognosis(snap)
        assert isinstance(result["structured_factors"], list)
        assert result["structured_factors"] == []


# ---------------------------------------------------------------------------
# PrognosisFactor population
# ---------------------------------------------------------------------------

class TestStructuredFactorsPopulation:

    def test_failed_health_status_produces_factor(self):
        snap = _make_snap(health_status="Failed")
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        assert len(sf) >= 1
        health_factors = [f for f in sf if f.attribute == "health_status"]
        assert len(health_factors) == 1
        assert health_factors[0].weight == 5
        assert health_factors[0].category == "health"

    def test_bad_health_status_weight_4(self):
        snap = _make_snap(health_status="Bad")
        result = compute_prognosis(snap)
        hf = [f for f in result["structured_factors"] if f.attribute == "health_status"]
        assert hf[0].weight == 4

    def test_caution_health_status_weight_3(self):
        snap = _make_snap(health_status="Caution")
        result = compute_prognosis(snap)
        hf = [f for f in result["structured_factors"] if f.attribute == "health_status"]
        assert hf[0].weight == 3

    def test_critical_smart_attr_produces_factor(self):
        attrs = [_make_attr(197, 8, "Current_Pending_Sector")]  # critical attr ID
        snap = _make_snap(smart_attributes=attrs)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        attr_factors = [f for f in sf if "197" in f.attribute]
        assert len(attr_factors) >= 1
        assert attr_factors[0].category == "smart"
        assert attr_factors[0].value == 8

    def test_caution_smart_attr_produces_factor_weight_1(self):
        attrs = [_make_attr(11, 3, "Recalibration_Retries")]  # caution attr ID
        snap = _make_snap(smart_attributes=attrs)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        attr_factors = [f for f in sf if "11" in f.attribute]
        assert len(attr_factors) >= 1
        assert attr_factors[0].weight == 1

    def test_failed_attr_produces_separate_factor(self):
        attrs = [_make_attr(5, 99, "Reallocated_Sectors", failed=True)]
        snap = _make_snap(smart_attributes=attrs)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        failed_factors = [f for f in sf if "failed" in f.attribute]
        assert len(failed_factors) >= 1
        assert failed_factors[0].weight == 4

    def test_critical_temperature_produces_factor(self):
        snap = _make_snap(temperature_c=65.0)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        temp_factors = [f for f in sf if f.attribute == "temperature_c"]
        assert len(temp_factors) == 1
        assert temp_factors[0].category == "temperature"
        assert temp_factors[0].threshold == 60.0
        assert temp_factors[0].weight == 3

    def test_warn_temperature_produces_factor_weight_1(self):
        snap = _make_snap(temperature_c=52.0)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        temp_factors = [f for f in sf if f.attribute == "temperature_c"]
        assert len(temp_factors) == 1
        assert temp_factors[0].weight == 1
        assert temp_factors[0].threshold == 50.0

    def test_normal_temperature_no_factor(self):
        snap = _make_snap(temperature_c=38.0)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        assert not any(f.attribute == "temperature_c" for f in sf)

    def test_critical_poh_produces_factor(self):
        snap = _make_snap(power_on_hours=55000)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        poh_factors = [f for f in sf if f.attribute == "power_on_hours"]
        assert len(poh_factors) == 1
        assert poh_factors[0].weight == 3
        assert poh_factors[0].category == "wear"

    def test_warn_poh_produces_factor_weight_2(self):
        snap = _make_snap(power_on_hours=35000)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        poh_factors = [f for f in sf if f.attribute == "power_on_hours"]
        assert len(poh_factors) == 1
        assert poh_factors[0].weight == 2

    def test_low_poh_no_factor(self):
        snap = _make_snap(power_on_hours=1000)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        assert not any(f.attribute == "power_on_hours" for f in sf)


# ---------------------------------------------------------------------------
# PrognosisFactor contract
# ---------------------------------------------------------------------------

class TestPrognosisFactorContract:

    def test_prognosis_factor_is_frozen(self):
        f = PrognosisFactor(
            attribute="test", label="Test", value=1,
            threshold=0, weight=3, category="smart"
        )
        with pytest.raises((AttributeError, TypeError)):
            f.weight = 5  # type: ignore[misc]

    def test_all_factors_have_required_fields(self):
        attrs = [
            _make_attr(5, 10, "Reallocated_Sector_Ct"),
            _make_attr(197, 2, "Current_Pending_Sector"),
        ]
        snap = _make_snap(health_status="Bad", smart_attributes=attrs, temperature_c=62.0,
                          power_on_hours=52000)
        result = compute_prognosis(snap)
        for f in result["structured_factors"]:
            assert isinstance(f.attribute, str) and f.attribute
            assert isinstance(f.label, str) and f.label
            assert isinstance(f.value, (int, float))
            assert isinstance(f.threshold, (int, float))
            assert isinstance(f.weight, int) and 1 <= f.weight <= 5
            assert f.category in ("smart", "temperature", "wear", "health")

    def test_factors_sorted_by_weight_descending(self):
        attrs = [_make_attr(197, 5, "Pending")]
        snap = _make_snap(health_status="Failed", smart_attributes=attrs,
                          temperature_c=65.0, power_on_hours=52000)
        result = compute_prognosis(snap)
        sf = result["structured_factors"]
        weights = [f.weight for f in sf]
        assert weights == sorted(weights, reverse=True), f"Not sorted: {weights}"

    def test_controller_path_returns_empty_structured_factors(self):
        snap = _make_snap(path="controller:ata3", health_status="ControllerFault")
        result = compute_prognosis(snap)
        assert result["structured_factors"] == []


@pytest.mark.parametrize("health,temperature", [("Good", 35.0), ("Warning", 58.0)])
@pytest.mark.parametrize("model", ["ST3000DM001", "HDS724040ALE640", "ST31500341AS"])
def test_risk_does_not_depend_on_disk_model(model, health, temperature):
    """Удалённая база-заготовка AFR повышала риск этим трём моделям."""
    def prognosis(name):
        snap = _make_snap(health_status=health, temperature_c=temperature)
        snap.model = snap.model_family = name
        result = compute_prognosis(snap)
        result["audit"].pop("timestamp")
        return result

    assert prognosis(model) == prognosis("")
