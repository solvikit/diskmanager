"""Tests for core.device_state_store and core.prognosis_engine.

Run: venv/bin/python3 -m pytest tests/test_device_state_store.py -v
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Qt application required for QObject signals
from PyQt6.QtWidgets import QApplication
_app = QApplication.instance() or QApplication(sys.argv)

from core.device_state_store import (
    DeviceSnapshot,
    DeviceStateStore,
    FaultEvent,
    SmartAttributeSnapshot,
)
from core.prognosis_engine import compute_prognosis


# ---------------------------------------------------------------------------
# DeviceStateStore — read/write API
# ---------------------------------------------------------------------------

class TestDeviceStateStore:
    def _store(self) -> DeviceStateStore:
        return DeviceStateStore()

    def test_initially_empty(self):
        s = self._store()
        assert s.all_devices() == []
        assert s.device_paths() == []

    def test_publish_snapshot_adds_device(self):
        s = self._store()
        snap = DeviceSnapshot(path="/dev/sda", model="TestDisk", health_status="Good")
        s.publish_snapshot(snap)
        assert "/dev/sda" in s.device_paths()
        assert s.device("/dev/sda") is snap

    def test_publish_snapshot_updates_existing(self):
        s = self._store()
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda", health_status="Good"))
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda", health_status="Caution"))
        assert s.device("/dev/sda").health_status == "Caution"
        assert len(s.all_devices()) == 1

    def test_device_added_signal_emitted_once(self):
        s = self._store()
        added = []
        s.device_added.connect(added.append)
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda"))
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda"))  # update, not add
        assert added == ["/dev/sda"]

    def test_device_updated_signal_emitted_on_each_publish(self):
        s = self._store()
        updated = []
        s.device_updated.connect(updated.append)
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda"))
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda"))
        assert len(updated) == 2

    def test_remove_device(self):
        s = self._store()
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda"))
        removed = []
        s.device_removed.connect(removed.append)
        s.remove_device("/dev/sda")
        assert "/dev/sda" not in s.device_paths()
        assert removed == ["/dev/sda"]

    def test_remove_nonexistent_is_noop(self):
        s = self._store()
        removed = []
        s.device_removed.connect(removed.append)
        s.remove_device("/dev/sdb")
        assert removed == []

    def test_clear_all(self):
        s = self._store()
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda"))
        s.publish_snapshot(DeviceSnapshot(path="/dev/sdb"))
        cleared = []
        s.devices_cleared.connect(lambda: cleared.append(True))
        s.clear_all()
        assert s.all_devices() == []
        assert cleared == [True]

    def test_all_devices_sorted_by_path(self):
        s = self._store()
        s.publish_snapshot(DeviceSnapshot(path="/dev/sdc"))
        s.publish_snapshot(DeviceSnapshot(path="/dev/sda"))
        s.publish_snapshot(DeviceSnapshot(path="/dev/sdb"))
        paths = [d.path for d in s.all_devices()]
        assert paths == ["/dev/sda", "/dev/sdb", "/dev/sdc"]

    def test_record_fault(self):
        s = self._store()
        event = FaultEvent(
            device_path="/dev/sda",
            timestamp="2024-01-01T00:00:00Z",
            severity="critical",
            category="smart",
            message="Reallocated sectors > 0",
        )
        recorded = []
        s.fault_recorded.connect(recorded.append)
        s.record_fault(event)
        assert len(recorded) == 1
        assert s.recent_faults(device_path="/dev/sda") == [event]

    def test_recent_faults_filtered_by_device(self):
        s = self._store()
        s.record_fault(FaultEvent("/dev/sda", "t", "warning", "smart", "msg1"))
        s.record_fault(FaultEvent("/dev/sdb", "t", "info", "io", "msg2"))
        assert len(s.recent_faults(device_path="/dev/sda")) == 1
        assert len(s.recent_faults()) == 2

    def test_has_critical_fault(self):
        s = self._store()
        assert not s.has_critical_fault()
        s.record_fault(FaultEvent("/dev/sda", "t", "critical", "smart", "fail"))
        assert s.has_critical_fault()
        assert s.has_critical_fault("/dev/sda")
        assert not s.has_critical_fault("/dev/sdb")

    def test_fault_buffer_capped(self):
        s = self._store()
        s._max_faults = 5
        for i in range(10):
            s.record_fault(FaultEvent("/dev/sda", "t", "info", "io", f"msg{i}"))
        assert len(s.recent_faults()) == 5

    def test_device_returns_none_for_unknown(self):
        s = self._store()
        assert s.device("/dev/nonexistent") is None


# ---------------------------------------------------------------------------
# DeviceStateStore.snapshot_from_smart_dict
# ---------------------------------------------------------------------------

class TestSnapshotFromSmartDict:
    def _make_smart(self, **overrides) -> dict:
        base = {
            "model_name": "TestDisk 500GB",
            "serial_number": "SN123456",
            "firmware_version": "FW01",
            "user_capacity": {"bytes": 500_000_000_000},
            "rotation_rate": 7200,
            "smart_status": {"passed": True},
            "temperature": {"current": 35},
            "power_on_time": {"hours": 1000},
            "ata_smart_attributes": {"table": []},
            "device": {"type": "ata"},
        }
        base.update(overrides)
        return base

    def test_basic_fields(self):
        snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sda", self._make_smart())
        assert snap.path == "/dev/sda"
        assert snap.model == "TestDisk 500GB"
        assert snap.serial == "SN123456"
        assert snap.firmware == "FW01"
        assert snap.capacity_bytes == 500_000_000_000
        assert snap.health_status == "Good"
        assert snap.temperature_c == 35.0
        assert snap.power_on_hours == 1000

    def test_hdd_classification(self):
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sda", self._make_smart(rotation_rate=7200)
        )
        assert snap.device_type == "HDD"

    def test_ssd_classification(self):
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sda", self._make_smart(rotation_rate=0, device={"type": "ata"})
        )
        assert snap.device_type == "SSD"

    def test_nvme_classification(self):
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/nvme0n1", self._make_smart(device={"type": "nvme"})
        )
        assert snap.device_type == "NVMe"
        assert snap.transport == "NVMe"

    def test_failed_health(self):
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sda", self._make_smart(smart_status={"passed": False})
        )
        assert snap.health_status == "Failed"

    def test_caution_from_failed_attr(self):
        attrs = [{"id": 5, "name": "Reallocated_Sector_Ct",
                  "value": 100, "worst": 100, "thresh": 36,
                  "raw": {"value": 5}, "when_failed": "now",
                  "flags": {}}]
        smart = self._make_smart(
            smart_status={"passed": True},
            ata_smart_attributes={"table": attrs},
        )
        snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sda", smart)
        # when_failed=now липнет навсегда у накопительных счётчиков:
        # первая точка тренда — база, тренд неизвестен → жёлтый, не красный
        assert snap.health_status == "Caution"
        assert snap.smart_attributes[0].failed is True
        # второй снимок без роста — счётчик подтверждённо стабилен → зелёный
        snap2 = DeviceStateStore.snapshot_from_smart_dict("/dev/sda", smart)
        assert snap2.health_status == "Good"

    def test_failed_attr_red_when_counter_grows(self):
        from core.crc_trend import is_counter_growing
        is_counter_growing("SN123456", "realloc", 5)
        is_counter_growing("SN123456", "realloc", 8)   # рост зафиксирован
        attrs = [{"id": 5, "name": "Reallocated_Sector_Ct",
                  "value": 100, "worst": 100, "thresh": 36,
                  "raw": {"value": 8}, "when_failed": "now",
                  "flags": {}}]
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sda",
            self._make_smart(
                smart_status={"passed": True},
                ata_smart_attributes={"table": attrs},
            ),
        )
        assert snap.health_status == "Failed"

    def test_extended_sata_errors_map_to_failed_like_tray(self):
        from core.crc_trend import is_counter_growing
        is_counter_growing("SN123456", "e2e", 3)  # база 3 < 6 — счётчик растёт
        attrs = [
            {"id": 184, "name": "End-to-End_Error", "value": 90, "worst": 90, "thresh": 99,
             "raw": {"value": 6}, "when_failed": "", "flags": {}},
            {"id": 199, "name": "UDMA_CRC_Error_Count", "value": 200, "worst": 180, "thresh": 0,
             "raw": {"value": 120}, "when_failed": "", "flags": {}},
        ]
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sda",
            self._make_smart(
                smart_status={"passed": True},
                ata_smart_attributes={"table": attrs},
                device={"type": "ata"},
            ),
        )
        assert snap.health_status == "Failed"

    def test_e2e_errors_stable_not_failed(self):
        """E2E — накопительный счётчик: не растёт → «может отказать» нет."""
        attrs = [
            {"id": 184, "name": "End-to-End_Error", "value": 90, "worst": 90, "thresh": 99,
             "raw": {"value": 6}, "when_failed": "", "flags": {}},
        ]
        snap = DeviceStateStore.snapshot_from_smart_dict(
            "/dev/sda",
            self._make_smart(
                smart_status={"passed": True},
                ata_smart_attributes={"table": attrs},
                device={"type": "ata"},
            ),
        )
        assert snap.health_status == "Good"

    def test_empty_smart_dict(self):
        snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sda", {})
        assert snap.path == "/dev/sda"
        assert snap.health_status == "Unknown"


# ---------------------------------------------------------------------------
# prognosis_engine.compute_prognosis
# ---------------------------------------------------------------------------

class TestPrognosisEngine:
    def _snap(self, **kwargs) -> DeviceSnapshot:
        defaults = dict(
            path="/dev/sda",
            model="TestDisk",
            health_status="Good",
            smart_attributes=[],
        )
        defaults.update(kwargs)
        return DeviceSnapshot(**defaults)

    def test_good_disk_low_risk(self):
        result = compute_prognosis(self._snap())
        assert result["risk"] == "Low"
        assert result["lifetime"] == ">12m"
        assert result["confidence"] > 0

    def test_failed_health_critical_risk(self):
        result = compute_prognosis(self._snap(health_status="Failed"))
        assert result["risk"] == "Critical"
        assert result["lifetime"] == "<1m"
        assert any("FAILED" in f for f in result["factors"])

    def test_bad_health_high_risk(self):
        result = compute_prognosis(self._snap(health_status="Bad"))
        assert result["risk"] in ("High", "Critical")

    def test_caution_health_moderate_risk(self):
        result = compute_prognosis(self._snap(health_status="Caution"))
        assert result["risk"] in ("Moderate", "High")

    def test_critical_temperature(self):
        result = compute_prognosis(self._snap(temperature_c=65.0))
        assert result["risk"] in ("Moderate", "High", "Critical")
        assert any("температура" in f.lower() or "Температура" in f for f in result["factors"])

    def test_high_poh_increases_risk(self):
        result_low = compute_prognosis(self._snap(power_on_hours=1000))
        result_high = compute_prognosis(self._snap(power_on_hours=55000))
        # High POH should produce higher or equal risk
        risk_order = ["Low", "Moderate", "High", "Critical", "Unknown"]
        assert risk_order.index(result_high["risk"]) >= risk_order.index(result_low["risk"])

    def test_critical_smart_attr_increases_risk(self):
        bad_attr = SmartAttributeSnapshot(
            attr_id=197,  # Current Pending Sector Count
            name="Current_Pending_Sector",
            value=100, worst=100, threshold=0,
            raw=10, failed=False,
        )
        result = compute_prognosis(self._snap(smart_attributes=[bad_attr]))
        assert result["risk"] in ("Moderate", "High", "Critical")

    def test_failed_attr_increases_risk(self):
        failed_attr = SmartAttributeSnapshot(
            attr_id=5, name="Reallocated_Sector_Ct",
            value=50, worst=50, threshold=36,
            raw=5, failed=True,
        )
        result = compute_prognosis(self._snap(smart_attributes=[failed_attr]))
        assert result["risk"] in ("Moderate", "High", "Critical")

    def test_unknown_health_returns_unknown_risk(self):
        result = compute_prognosis(self._snap(health_status="Unknown"))
        assert result["risk"] == "Unknown"
        assert result["lifetime"] == "Unknown"

    def test_controller_fault_is_unknown(self):
        result = compute_prognosis(
            self._snap(path="controller:ata8", health_status="ControllerFault")
        )
        assert result["risk"] == "Unknown"
        assert result["lifetime"] == "Unknown"
        assert result["confidence"] == 0

    def test_result_has_all_keys(self):
        result = compute_prognosis(self._snap())
        for key in ("risk", "lifetime", "confidence", "factors", "recommendations"):
            assert key in result

    def test_confidence_in_range(self):
        result = compute_prognosis(self._snap())
        assert 0 <= result["confidence"] <= 100

    def test_recommendations_not_empty_for_high_risk(self):
        result = compute_prognosis(self._snap(health_status="Failed"))
        assert len(result["recommendations"]) > 0

    def test_safe_copy_recommended_for_critical(self):
        result = compute_prognosis(self._snap(health_status="Failed"))
        all_text = " ".join(result["recommendations"])
        assert "Safe Copy" in all_text or "резервн" in all_text.lower()


def test_snapshot_nvme_temperature_kelvin_normalized():
    """P2: NVMe Kelvin readings must be normalized like the health eval path."""
    import time
    smart = {
        "device": {"type": "nvme", "protocol": "NVMe"},
        "nvme_smart_health_information_log": {"temperature": 303},
    }
    snap = DeviceStateStore.snapshot_from_smart_dict("/dev/nvme0n1", smart, ts=time.monotonic())
    assert snap.temperature_c == 30.0
    assert snap.health_status == "Good"


def test_snapshot_nvme_temperature_nested_dict():
    smart = {
        "device": {"type": "nvme", "protocol": "NVMe"},
        "nvme_smart_health_information_log": {"temperature": {"current": 80}},
    }
    snap = DeviceStateStore.snapshot_from_smart_dict("/dev/nvme0n1", smart)
    assert snap.temperature_c == 80.0


class TestWorstMetricIsolation:
    """A get_worst_metric failure must not clobber the computed status."""

    def test_worst_metric_failure_keeps_status(self):
        from unittest.mock import patch
        from core.device_state_store import DeviceStateStore

        smart = {
            "device": {"name": "/dev/sda", "type": "sat"},
            "model_name": "Disk",
            "smart_status": {"passed": True},
            "ata_smart_attributes": {"table": [
                {"id": 5, "name": "Reallocated_Sector_Ct",
                 "value": 1, "worst": 1, "thresh": 10,
                 "raw": {"value": 50, "string": "50"}},
            ]},
        }

        def _boom(self, *a, **kw):
            raise RuntimeError("worst-metric boom")

        with patch("core.disk_device.DiskDevice.get_worst_metric", _boom):
            snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sda", smart)
        # status still computed from thresholds — pending/realloc → not "Good" fallback path
        assert snap.health_status in ("Good", "Caution", "Failed")
        assert snap.health_reason == ""


def test_snapshot_zero_temperature_is_absent():
    """Картридер сообщает temperature.current=0 — заглушка, а не замер."""
    smart = {
        "model_name": "Card Reader",
        "device": {"type": "sat"},
        "temperature": {"current": 0},
    }
    snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sdc", smart)
    assert snap.temperature_c is None


def test_snapshot_flash_usb_temperature_ignored(tmp_path, monkeypatch):
    """У флешки/карты в USB-ридере «температура» — показания моста, не носителя."""
    import core.device_state_store as dss
    blk = tmp_path / "sys_block" / "sdc"
    (blk / "queue").mkdir(parents=True)
    (blk / "device").mkdir()
    (blk / "removable").write_text("1")
    (blk / "queue" / "rotational").write_text("0")
    (blk / "device" / "type").write_text("0")
    monkeypatch.setattr(dss, "_SYS_BLOCK", tmp_path / "sys_block")
    smart = {
        "model_name": "CFast Card",
        "device": {"type": "scsi", "protocol": "USB"},
        "user_capacity": {"bytes": 16_000_000_000},
        "temperature": {"current": 45},
    }
    snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sdc", smart)
    assert snap.device_type == "Flash"
    assert snap.transport == "USB"
    assert snap.temperature_c is None
