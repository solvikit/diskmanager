"""Tests for core.smart_thresholds: validation, JSON/YAML loading, fallback, status evaluation.

Run: venv/bin/python3 -m pytest tests/test_smart_thresholds.py -v
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.smart_thresholds import SmartThresholds


# ---------------------------------------------------------------------------
# Default thresholds
# ---------------------------------------------------------------------------

class TestDefaults:
    def test_default_temp_warn(self):
        t = SmartThresholds(auto_load=False)
        assert t.temp_warn == 50.0

    def test_default_temp_crit(self):
        t = SmartThresholds(auto_load=False)
        assert t.temp_crit == 70.0

    def test_default_realloc_warn(self):
        t = SmartThresholds(auto_load=False)
        assert t.realloc_warn == 100

    def test_default_realloc_crit(self):
        t = SmartThresholds(auto_load=False)
        assert t.realloc_crit == 1000

    def test_default_wear_warn(self):
        t = SmartThresholds(auto_load=False)
        assert t.wear_warn == 80.0

    def test_default_wear_crit(self):
        t = SmartThresholds(auto_load=False)
        assert t.wear_crit == 95.0


# ---------------------------------------------------------------------------
# JSON config loading
# ---------------------------------------------------------------------------

class TestJsonLoading:
    def test_loads_temperature_from_json(self, tmp_path):
        cfg = {"temperature": {"warn": 45, "crit": 65}}
        p = tmp_path / "smart_thresholds.json"
        p.write_text(json.dumps(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.temp_warn == 45
        assert t.temp_crit == 65

    def test_loads_reallocated_from_json(self, tmp_path):
        cfg = {"reallocated": {"warn": 50, "crit": 500}}
        p = tmp_path / "smart_thresholds.json"
        p.write_text(json.dumps(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.realloc_warn == 50
        assert t.realloc_crit == 500

    def test_loads_wear_from_json(self, tmp_path):
        cfg = {"wear": {"warn": 70, "crit": 90}}
        p = tmp_path / "smart_thresholds.json"
        p.write_text(json.dumps(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.wear_warn == 70
        assert t.wear_crit == 90

    def test_partial_config_uses_defaults(self, tmp_path):
        cfg = {"temperature": {"warn": 45}}
        p = tmp_path / "smart_thresholds.json"
        p.write_text(json.dumps(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.temp_warn == 45
        assert t.temp_crit == 70.0  # default

    def test_invalid_json_falls_back_to_defaults(self, tmp_path):
        p = tmp_path / "smart_thresholds.json"
        p.write_text("NOT VALID JSON {{{{")
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.temp_warn == 50.0
        assert t.temp_crit == 70.0

    def test_nvme_overrides_loaded(self, tmp_path):
        cfg = {"nvme": {"temperature": {"warn": 60, "crit": 80}}}
        p = tmp_path / "smart_thresholds.json"
        p.write_text(json.dumps(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.temp_warn_nvme == 60
        assert t.temp_crit_nvme == 80

    def test_sata_overrides_loaded(self, tmp_path):
        cfg = {"sata": {"reallocated": {"warn": 10, "crit": 100}}}
        p = tmp_path / "smart_thresholds.json"
        p.write_text(json.dumps(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.realloc_warn_sata == 10
        assert t.realloc_crit_sata == 100


# ---------------------------------------------------------------------------
# YAML config loading
# ---------------------------------------------------------------------------

class TestYamlLoading:
    def test_loads_from_yaml(self, tmp_path):
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not installed")
        cfg = {"temperature": {"warn": 48, "crit": 68}}
        p = tmp_path / "smart_thresholds.yaml"
        p.write_text(yaml.dump(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.temp_warn == 48
        assert t.temp_crit == 68

    def test_invalid_yaml_falls_back_to_defaults(self, tmp_path):
        try:
            import yaml
        except ImportError:
            pytest.skip("PyYAML not installed")
        p = tmp_path / "smart_thresholds.yaml"
        p.write_text(": : : invalid yaml {{{{")
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.temp_warn == 50.0


# ---------------------------------------------------------------------------
# evaluate_temperature
# ---------------------------------------------------------------------------

class TestEvaluateTemperature:
    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def test_none_returns_unknown(self):
        assert self.t.evaluate_temperature(None) == "unknown"

    def test_normal_returns_green(self):
        assert self.t.evaluate_temperature(40.0) == "green"

    def test_warn_threshold_returns_yellow(self):
        assert self.t.evaluate_temperature(50.0) == "yellow"

    def test_crit_threshold_returns_red(self):
        assert self.t.evaluate_temperature(70.0) == "red"

    def test_nvme_uses_nvme_thresholds(self, tmp_path):
        cfg = {"nvme": {"temperature": {"warn": 60, "crit": 80}}}
        p = tmp_path / "t.json"
        p.write_text(json.dumps(cfg))
        t = SmartThresholds(config_path=p, auto_load=False)
        assert t.evaluate_temperature(55.0, "NVMe") == "green"
        assert t.evaluate_temperature(65.0, "NVMe") == "yellow"
        assert t.evaluate_temperature(85.0, "NVMe") == "red"


# ---------------------------------------------------------------------------
# evaluate_reallocated
# ---------------------------------------------------------------------------

class TestEvaluateReallocated:
    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def test_none_returns_unknown(self):
        assert self.t.evaluate_reallocated(None) == "unknown"

    def test_zero_returns_green(self):
        assert self.t.evaluate_reallocated(0) == "green"

    def test_warn_threshold_returns_yellow(self):
        assert self.t.evaluate_reallocated(100) == "yellow"

    def test_crit_threshold_returns_red(self):
        assert self.t.evaluate_reallocated(1000) == "red"


# ---------------------------------------------------------------------------
# evaluate_wear
# ---------------------------------------------------------------------------

class TestEvaluateWear:
    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def test_none_returns_unknown(self):
        assert self.t.evaluate_wear(None) == "unknown"

    def test_low_wear_returns_green(self):
        assert self.t.evaluate_wear(10.0) == "green"

    def test_warn_threshold_returns_yellow(self):
        assert self.t.evaluate_wear(80.0) == "yellow"

    def test_crit_threshold_returns_red(self):
        assert self.t.evaluate_wear(95.0) == "red"


# ---------------------------------------------------------------------------
# evaluate_critical_warning
# ---------------------------------------------------------------------------

class TestEvaluateCriticalWarning:
    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def test_none_returns_unknown(self):
        assert self.t.evaluate_critical_warning(None) == "unknown"

    def test_zero_returns_green(self):
        assert self.t.evaluate_critical_warning(0) == "green"

    def test_nonzero_returns_red(self):
        assert self.t.evaluate_critical_warning(1) == "red"
        assert self.t.evaluate_critical_warning(255) == "red"


# ---------------------------------------------------------------------------
# get_overall_status
# ---------------------------------------------------------------------------

class TestGetOverallStatus:
    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def _norm(self, **kwargs):
        base = {
            "device_type": "SATA",
            "smart_passed": None,
            "temperature_c": None,
            "reallocated_sectors": None,
            "wear_percentage": None,
            "critical_warning": None,
            "critical_attr_failed_now": False,
            "end_to_end_errors": 0,
            "reported_uncorrectable": 0,
            "current_pending_sectors": 0,
            "offline_uncorrectable": 0,
            "command_timeouts": 0,
            "udma_crc_errors": 0,
            "reallocation_events": 0,
        }
        base.update(kwargs)
        return {"normalized": base}

    def test_all_unknown_returns_unknown(self):
        result = self.t.get_overall_status(self._norm())
        assert result == "unknown"

    def test_smart_failed_returns_red(self):
        result = self.t.get_overall_status(self._norm(smart_passed=False))
        assert result == "red"

    def test_critical_attr_failed_returns_red(self):
        result = self.t.get_overall_status(self._norm(critical_attr_failed_now=True))
        assert result == "red"

    def test_high_temp_returns_red(self):
        result = self.t.get_overall_status(self._norm(temperature_c=75.0))
        assert result == "red"

    def test_warn_temp_returns_yellow(self):
        result = self.t.get_overall_status(self._norm(temperature_c=55.0))
        assert result == "yellow"

    def test_normal_temp_returns_green(self):
        result = self.t.get_overall_status(self._norm(temperature_c=40.0))
        assert result == "green"

    def test_pending_sectors_returns_red(self):
        result = self.t.get_overall_status(self._norm(current_pending_sectors=1, temperature_c=40.0))
        assert result == "red"

    def test_reallocation_events_returns_yellow(self):
        result = self.t.get_overall_status(self._norm(reallocation_events=1, temperature_c=40.0))
        assert result == "yellow"

    def test_nvme_critical_warning_returns_red(self):
        data = {
            "normalized": {
                "device_type": "NVMe",
                "smart_passed": None,
                "temperature_c": 40.0,
                "reallocated_sectors": None,
                "wear_percentage": 5.0,
                "critical_warning": 1,
                "critical_attr_failed_now": False,
            }
        }
        result = self.t.get_overall_status(data)
        assert result == "red"


# ---------------------------------------------------------------------------
# get_worst_metric consistency with get_overall_status
# ---------------------------------------------------------------------------

class TestWorstMetricConsistency:
    """The reason key must never disagree with the color the status uses."""

    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def _norm(self, **kwargs):
        base = {
            "device_type": "SATA",
            "smart_passed": None,
            "temperature_c": None,
            "reallocated_sectors": None,
            "wear_percentage": None,
            "critical_warning": None,
            "critical_attr_failed_now": False,
            "end_to_end_errors": 0,
            "reported_uncorrectable": 0,
            "current_pending_sectors": 0,
            "offline_uncorrectable": 0,
            "command_timeouts": 0,
            "udma_crc_errors": 0,
            "reallocation_events": 0,
        }
        base.update(kwargs)
        return {"normalized": base}

    CASES = [
        {},
        {"smart_passed": False},
        {"critical_attr_failed_now": True},
        {"end_to_end_errors": 5},
        {"reported_uncorrectable": 2},
        {"current_pending_sectors": 8},
        {"offline_uncorrectable": 3},
        {"command_timeouts": 15},
        {"command_timeouts": 2},
        {"udma_crc_errors": 200},
        {"udma_crc_errors": 5},
        {"reallocation_events": 3},
        {"critical_warning": 1},
        {"temperature_c": 70},
        {"temperature_c": 55},
        {"reallocated_sectors": 10},
        {"wear_percentage": 90},
        {"device_type": "NVMe", "temperature_c": 80},
        {"device_type": "NVMe", "critical_warning": 2},
        {"device_type": "NVMe", "wear_percentage": 95},
    ]

    def test_color_agreement(self):
        for kw in self.CASES:
            data = self._norm(**kw)
            color, _metric = self.t.get_worst_metric(data)
            assert color == self.t.get_overall_status(data), kw


class TestE2ETrend:
    """E2E (атр.184) — накопительный счётчик: red только пока растёт."""

    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def _data(self, e2e, growing):
        return {"normalized": {
            "device_type": "SATA", "smart_passed": None,
            "temperature_c": None, "reallocated_sectors": None,
            "wear_percentage": None, "critical_warning": None,
            "critical_attr_failed_now": False,
            "end_to_end_errors": e2e, "e2e_growing": growing,
            "reported_uncorrectable": 0, "current_pending_sectors": 0,
            "offline_uncorrectable": 0, "command_timeouts": 0,
            "udma_crc_errors": 0, "reallocation_events": 0,
        }}

    def test_e2e_growing_is_red(self):
        assert self.t.get_overall_status(self._data(6, True)) == "red"
        color, name = self.t.get_worst_metric(self._data(6, True))
        assert color == "red" and name == "end_to_end_errors"

    def test_e2e_stable_not_red(self):
        # старые ошибки, не растут — «диск может отказать» не показываем
        assert self.t.get_overall_status(self._data(6, False)) != "red"
        color, name = self.t.get_worst_metric(self._data(6, False))
        assert color != "red" and name != "end_to_end_errors"

    def test_e2e_unknown_treated_active(self):
        # нет серийника — флаг тренда не ставится вовсе, счётчик активен
        d = self._data(6, True)
        d["normalized"].pop("e2e_growing", None)
        assert self.t.get_overall_status(d) == "red"


class TestCumulativeCounterTrends:
    """Накопительные счётчики дают тревогу только пока растут."""

    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def _data(self, **kw):
        base = {
            "device_type": "SATA", "smart_passed": None,
            "temperature_c": None, "reallocated_sectors": None,
            "wear_percentage": None, "critical_warning": None,
            "critical_attr_failed_now": False,
            "end_to_end_errors": 0, "reported_uncorrectable": 0,
            "current_pending_sectors": 0, "offline_uncorrectable": 0,
            "command_timeouts": 0, "udma_crc_errors": 0,
            "reallocation_events": 0,
        }
        base.update(kw)
        return {"normalized": base}

    def test_uncorrectable_stable_not_red(self):
        d = self._data(reported_uncorrectable=2, uncorrectable_growing=False)
        assert self.t.get_overall_status(d) != "red"

    def test_uncorrectable_growing_red(self):
        d = self._data(reported_uncorrectable=2, uncorrectable_growing=True)
        assert self.t.get_overall_status(d) == "red"
        assert self.t.get_worst_metric(d)[1] == "reported_uncorrectable"

    def test_timeouts_stable_silent(self):
        d = self._data(command_timeouts=15, timeouts_growing=False)
        assert self.t.get_overall_status(d) not in ("red", "yellow")

    def test_timeouts_growing_levels(self):
        assert self.t.get_overall_status(
            self._data(command_timeouts=15, timeouts_growing=True)) == "red"
        assert self.t.get_overall_status(
            self._data(command_timeouts=2, timeouts_growing=True)) == "yellow"

    def test_offline_uncorr_stable_not_red(self):
        d = self._data(offline_uncorrectable=3, offline_uncorr_growing=False)
        assert self.t.get_overall_status(d) != "red"

    def test_offline_uncorr_growing_red(self):
        d = self._data(offline_uncorrectable=3, offline_uncorr_growing=True)
        assert self.t.get_overall_status(d) == "red"

    def test_realloc_events_stable_silent(self):
        d = self._data(reallocation_events=3, realloc_events_growing=False)
        assert self.t.get_overall_status(d) != "yellow"

    def test_realloc_events_growing_yellow(self):
        d = self._data(reallocation_events=3, realloc_events_growing=True)
        assert self.t.get_overall_status(d) == "yellow"

    def test_reallocated_stable_silent(self):
        d = self._data(reallocated_sectors=150, realloc_growing=False)
        assert self.t.get_overall_status(d) != "yellow"

    def test_reallocated_growing_yellow(self):
        d = self._data(reallocated_sectors=150, realloc_growing=True)
        assert self.t.get_overall_status(d) == "yellow"

    def test_nvme_media_stable_silent(self):
        d = self._data(device_type="NVMe", nvme_media_errors=5,
                       nvme_media_growing=False)
        assert self.t.get_overall_status(d) != "yellow"

    def test_nvme_media_growing_yellow(self):
        d = self._data(device_type="NVMe", nvme_media_errors=5,
                       nvme_media_growing=True)
        assert self.t.get_overall_status(d) == "yellow"

    def test_pending_stays_current(self):
        # 197 — самоочищающийся «текущий» счётчик: не гейтим ростом
        d = self._data(current_pending_sectors=2)
        assert self.t.get_overall_status(d) == "red"


class TestFailedAttrGating:
    """Флаг when_failed=now липнет навсегда у накопительных счётчиков —
    стабильный счётчик не должен держать красный статус."""

    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def _data(self, **kw):
        base = {
            "device_type": "SATA", "smart_passed": None,
            "temperature_c": None, "reallocated_sectors": None,
            "wear_percentage": None, "critical_warning": None,
            "end_to_end_errors": 0, "reported_uncorrectable": 0,
            "current_pending_sectors": 0, "offline_uncorrectable": 0,
            "command_timeouts": 0, "udma_crc_errors": 0,
            "reallocation_events": 0,
        }
        base.update(kw)
        return {"normalized": base}

    def test_failed_e2e_stable_not_red(self):
        d = self._data(critical_attr_failed_now=True,
                       failed_attr_ids=[184],
                       end_to_end_errors=6, e2e_growing=False)
        assert self.t.get_overall_status(d) != "red"
        assert self.t.get_worst_metric(d)[0] != "red"

    def test_failed_e2e_growing_red(self):
        d = self._data(critical_attr_failed_now=True,
                       failed_attr_ids=[184],
                       end_to_end_errors=6, e2e_growing=True)
        assert self.t.get_overall_status(d) == "red"

    def test_failed_e2e_no_trend_stays_red(self):
        # нет серийника/тренда — консервативно красный
        d = self._data(critical_attr_failed_now=True,
                       failed_attr_ids=[184], end_to_end_errors=6)
        assert self.t.get_overall_status(d) == "red"

    def test_failed_pending_always_red(self):
        # 197 — не накопительный счётчик, гейтингу не подлежит
        d = self._data(critical_attr_failed_now=True,
                       failed_attr_ids=[197],
                       current_pending_sectors=1)
        assert self.t.get_overall_status(d) == "red"

    def test_failed_realloc_stable_not_red(self):
        d = self._data(critical_attr_failed_now=True,
                       failed_attr_ids=[5],
                       reallocated_sectors=40, realloc_growing=False)
        assert self.t.get_overall_status(d) != "red"

    def test_legacy_bool_without_ids_unchanged(self):
        # старый путь без failed_attr_ids — как раньше
        d = self._data(critical_attr_failed_now=True)
        assert self.t.get_overall_status(d) == "red"

    def test_mixed_failed_one_active_red(self):
        # 184 стабилен, но 187 флагнут и растёт — красный
        d = self._data(critical_attr_failed_now=True,
                       failed_attr_ids=[184, 187],
                       end_to_end_errors=6, e2e_growing=False,
                       reported_uncorrectable=3, uncorrectable_growing=True)
        assert self.t.get_overall_status(d) == "red"


class TestStableDamage:
    """Крупные старые повреждения носителя видны, даже если не растут."""

    def setup_method(self):
        self.t = SmartThresholds(auto_load=False)

    def _check(self, expected, **kw):
        d = {"normalized": {"device_type": "SATA", "temperature_c": 35, **kw}}
        assert self.t.get_worst_metric(d) == expected
        assert self.t.get_overall_status(d) == expected[0]

    def test_many_old_errors_are_green_with_note(self):
        """Крупные, но стабильные повреждения: зелёный статус, причина
        stable_damage сохраняется как пометка."""
        damage = ("green", "stable_damage")
        self._check(damage, reallocated_sectors=5000, realloc_growing=False)
        self._check(damage, reported_uncorrectable=50, uncorrectable_growing=False)
        self._check(damage, offline_uncorrectable=50, offline_uncorr_growing=False)
        self._check(damage, device_type="NVMe", nvme_media_errors=50,
                    nvme_media_growing=False)

    def test_few_old_errors_stay_green(self):
        self._check(("green", "ok"), reported_uncorrectable=49,
                    uncorrectable_growing=False)

    def test_link_errors_stay_silent(self):
        self._check(("green", "ok"), udma_crc_errors=5000, udma_crc_growing=False,
                    end_to_end_errors=5000, e2e_growing=False)

    def test_growth_still_red(self):
        self._check(("red", "reallocated_sectors"), reallocated_sectors=5000,
                    realloc_growing=True)

    def _smart_5000_realloc(self):
        return {
            "serial_number": "USED1", "model_name": "TEST",
            "device": {"type": "sat", "protocol": "ATA"},
            "smart_status": {"passed": True}, "temperature": {"current": 35},
            "ata_smart_attributes": {"table": [{
                "id": 5, "name": "Reallocated_Sector_Ct", "value": 90, "worst": 90,
                "thresh": 10, "when_failed": "", "raw": {"value": 5000, "string": "5000"},
            }]}}

    def test_first_look_at_worn_disk(self, tmp_path, monkeypatch):
        """Весь путь: smartctl JSON незнакомого диска → снимок → прогноз.

        Первый снимок — тренд неизвестен: жёлтый «не наблюдали». После
        второго снимка без роста — стабильные 5000 > 50: зелёный
        статус, причина stable_damage сохраняется как пометка.
        """
        import core.crc_trend as ct
        from core.device_state_store import DeviceStateStore
        from core.prognosis_engine import compute_prognosis
        monkeypatch.setattr(ct, "STATE_PATH", tmp_path / "trend.json")
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sdz", self._smart_5000_realloc())
        assert (snap.health_status, snap.health_reason) == (
            "Caution", "unverified_damage")
        assert compute_prognosis(snap)["risk"] == "Moderate"
        snap2 = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sdz", self._smart_5000_realloc())
        assert (snap2.health_status, snap2.health_reason) == (
            "Good", "stable_damage")
        # Зелёный статус опускает и прогноз: рекомендация копии уходит.
        assert compute_prognosis(snap2)["risk"] == "Low"

    def test_single_pending_sector_not_green_until_observed(
            self, tmp_path, monkeypatch):
        """Один нечитаемый сектор (198) на незнакомом диске — жёлтый,
        а не «здоров»: роста ещё не видно, но и «старый» он не доказан."""
        import core.crc_trend as ct
        from core.device_state_store import DeviceStateStore
        monkeypatch.setattr(ct, "STATE_PATH", tmp_path / "trend.json")
        smart = {
            "serial_number": "SECONDHAND", "model_name": "TEST",
            "device": {"type": "sat", "protocol": "ATA"},
            "smart_status": {"passed": True}, "temperature": {"current": 35},
            "ata_smart_attributes": {"table": [{
                "id": 198, "name": "Offline_Uncorrectable", "value": 100,
                "worst": 100, "thresh": 0, "when_failed": "",
                "raw": {"value": 1, "string": "1"},
            }]}}
        snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sdz", smart)
        assert (snap.health_status, snap.health_reason) == (
            "Caution", "unverified_damage")
        snap2 = DeviceStateStore.snapshot_from_smart_dict("/dev/sdz", smart)
        assert (snap2.health_status, snap2.health_reason) == ("Good", "ok")
