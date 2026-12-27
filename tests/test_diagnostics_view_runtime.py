"""Runtime regression tests for DiagnosticsView.

Protects against a bug where overview labels were deleted and set_device()
raised "wrapped C/C++ object of type QLabel has been deleted".
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


def _make_snapshot(path: str = "/dev/sda"):
    from core.device_state_store import DeviceSnapshot, SmartAttributeSnapshot

    return DeviceSnapshot(
        path=path,
        model="MODEL_X",
        serial="SN0001",
        firmware="FW1",
        capacity_bytes=1000_000_000_000,
        device_type="HDD",
        transport="SATA",
        health_status="Good",
        temperature_c=33.0,
        power_on_hours=999,
        smart_enabled=True,
        smart_attributes=[
            SmartAttributeSnapshot(
                attr_id=5,
                name="Reallocated_Sector_Ct",
                value=100,
                worst=100,
                threshold=36,
                raw=0,
                failed=False,
            )
        ],
    )


def test_set_device_renders_overview_and_table_without_deleted_qt_objects():
    from core.device_state_store import DeviceStateStore
    from ui.views.diagnostics_view import DiagnosticsView

    store = DeviceStateStore()
    snap = _make_snapshot("/dev/sda")
    store._devices[snap.path] = snap

    view = DiagnosticsView(store)
    view.set_device("/dev/sda")
    QApplication.processEvents()

    assert view._overview_labels["model"].text() == "MODEL_X"
    assert view._smart_table.rowCount() == 1



def _make_view(store):
    from ui.views.diagnostics_view import DiagnosticsView
    return DiagnosticsView(store)


def test_verdict_reason_names_pending_sectors():
    """P2 fix: Failed verdict must carry the real cause, not 'last check'."""
    import time
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    view = _make_view(DeviceStateStore())
    snap = DeviceSnapshot(
        path="/dev/sda", health_status="Failed",
        health_reason="current_pending_sectors",
        last_updated_ts=time.monotonic(),
    )
    reason = view._verdict_reason_text(snap)
    assert "сектор" in reason, reason
    view.deleteLater()


def test_verdict_reason_uses_threshold_temperature():
    import time
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    view = _make_view(DeviceStateStore())
    snap = DeviceSnapshot(
        path="/dev/sda", health_status="Caution",
        health_reason="temperature", temperature_c=52.0,
        last_updated_ts=time.monotonic(),
    )
    reason = view._verdict_reason_text(snap)
    assert "52" in reason and "емператур" in reason, reason
    view.deleteLater()


def test_verdict_stale_transition_via_timer(monkeypatch):
    """P2 fix: reason must flip to 'stale' when monitoring stops updating."""
    import time
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from types import SimpleNamespace

    view = _make_view(DeviceStateStore())
    view._app_cfg = SimpleNamespace(interval_seconds=300)
    snap = DeviceSnapshot(
        path="/dev/sda", health_status="Good",
        last_updated_ts=time.monotonic() - 1000,  # >3× interval → stale
    )
    view._current_snap = snap
    view._from_cache = False
    view._re_eval_verdict()
    assert "устарел" in view._verdict_reason.text(), view._verdict_reason.text()
    view.deleteLater()


def test_cached_snapshot_reason_not_no_check():
    """P2 fix: cached snapshot must say 'saved data', not 'check never ran'."""
    from core.device_state_store import DeviceStateStore

    view = _make_view(DeviceStateStore())
    view._cache["/dev/sda"] = {
        "model": "CACHED", "health_status": "Good",
        "temperature_c": 30, "smart_attributes": [],
    }
    cached = view._snapshot_from_cache("/dev/sda")
    reason = view._verdict_reason_text(cached, from_cache=True)
    assert "Сохранённые" in reason, reason
    view.deleteLater()


def test_worst_metric_matches_overall_status():
    """The reason key must come from the same evaluation as the color."""
    from core.smart_thresholds import SmartThresholds

    t = SmartThresholds()
    norm = {"device_type": "SATA", "current_pending_sectors": 3,
            "temperature_c": 30}
    assert t.get_worst_metric({"normalized": norm}) == ("red", "current_pending_sectors")
    norm = {"device_type": "NVMe", "temperature_c": 72, "wear_percentage": 10}
    assert t.get_worst_metric({"normalized": norm}) == ("yellow", "temperature")
    norm = {"device_type": "NVMe", "temperature_c": 30, "wear_percentage": 10}
    assert t.get_worst_metric({"normalized": norm}) == ("green", "ok")
    assert t.get_worst_metric({"normalized": {}}) == ("unknown", "no_data")


def test_nvme_temperature_fills_snapshot_and_reason():
    """P2 fix: NVMe temp inside health log must reach snapshot + reason."""
    import time
    from core.device_state_store import DeviceStateStore

    smart = {
        "device": {"type": "nvme", "protocol": "NVMe"},
        "model_name": "NVME_X",
        "nvme_smart_health_information_log": {"temperature": 80},
    }
    snap = DeviceStateStore.snapshot_from_smart_dict("/dev/nvme0n1", smart, ts=time.monotonic())
    assert snap.temperature_c == 80.0
    assert snap.health_status == "Failed"
    assert snap.health_reason == "temperature"

    view = _make_view(DeviceStateStore())
    reason = view._verdict_reason_text(snap)
    assert "80" in reason and "{t}" not in reason, reason
    view.deleteLater()


def test_store_preloaded_cache_snapshot_marks_from_cache():
    """P2 fix: snapshot restored into the store keeps its cached origin."""
    import time
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    store = DeviceStateStore()
    snap = DeviceSnapshot(
        path="/dev/sda", health_status="Failed",
        health_reason="current_pending_sectors", from_cache=True,
        last_updated_ts=time.monotonic() - 1000,
    )
    store._devices[snap.path] = snap
    view = _make_view(store)
    view.set_device("/dev/sda")
    QApplication.processEvents()
    reason = view._verdict_reason.text()
    assert "сектор" in reason or "Сохранённые" in reason, reason
    assert "не выполнялась" not in reason, reason
    view.deleteLater()


def test_cache_load_drops_controller_placeholders(tmp_path, monkeypatch):
    """controller:* entries are journal-derived — stale ones must not survive."""
    import json
    import ui.views.diagnostics_view as dv

    cache_file = tmp_path / "diagnostics_last.json"
    cache_file.write_text(json.dumps({
        "controller:ata8": {"model": "X", "health_status": "ControllerFault"},
        "/dev/sda": {"model": "REAL", "health_status": "Good"},
    }), encoding="utf-8")
    monkeypatch.setattr(dv, "_CACHE_PATH", cache_file)
    view = dv.DiagnosticsView.__new__(dv.DiagnosticsView)
    loaded = dv.DiagnosticsView._load_cache(view)
    assert "controller:ata8" not in loaded
    assert loaded["/dev/sda"]["model"] == "REAL"


def test_save_snapshot_cache_skips_controller(tmp_path, monkeypatch):
    """_save_snapshot_cache must not persist journal-derived placeholders."""
    import ui.views.diagnostics_view as dv
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(dv, "_CACHE_PATH", tmp_path / "diagnostics_last.json")
    view = _make_view(DeviceStateStore())
    view._cache = {}
    view._save_snapshot_cache(DeviceSnapshot(path="controller:ata8"))
    assert "controller:ata8" not in view._cache
    assert not (tmp_path / "diagnostics_last.json").exists()
    view.deleteLater()


def test_save_cache_purges_stale_controller_entry(tmp_path, monkeypatch):
    """A pre-existing controller:* key is removed on the next cache write."""
    import json
    import ui.views.diagnostics_view as dv
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    cache_file = tmp_path / "diagnostics_last.json"
    cache_file.write_text(json.dumps({
        "controller:ata8": {"model": "X", "health_status": "ControllerFault"},
    }), encoding="utf-8")
    monkeypatch.setattr(dv, "_CACHE_PATH", cache_file)
    view = _make_view(DeviceStateStore())
    view._save_snapshot_cache(DeviceSnapshot(
        path="/dev/sda", model="REAL", health_status="Good"))
    written = json.loads(cache_file.read_text(encoding="utf-8"))
    assert "controller:ata8" not in written
    assert written["/dev/sda"]["model"] == "REAL"
    view.deleteLater()


def test_main_journal_scan_current_boot_only():
    """Controller placeholders must derive from THIS boot's kernel log —
    an old IDENTIFY failure (disk removed/BIOS-disabled since) is stale."""
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text()
    m = re.search(r'\["journalctl",\s*"([^"]+)",\s*"([^"]+)"', src)
    assert m and m.group(1) == "-k" and m.group(2) == "-b", \
        "journalctl scan must be limited to current boot (-b)"


def test_main_persist_and_preload_skip_controller_keys():
    """main.py must neither write nor reload controller:* cache entries."""
    src = (Path(__file__).resolve().parents[1] / "main.py").read_text()
    # persist writer: early return + merge purge
    persist_fn = src.split("def _persist_diag_snapshot")[1].split("telemetry_store")[0]
    assert 'snap.path.startswith("controller:")' in persist_fn
    assert 'not str(k).startswith("controller:")' in persist_fn
    # preload loop skips them
    assert 'str(_dev_path).startswith("controller:")' in src


def test_status_culprit_attribute_row_is_marked():
    """Жёлтый/красный статус должен явно указывать виновный SMART-атрибут."""
    from core.device_state_store import DeviceStateStore, SmartAttributeSnapshot
    from ui.views.diagnostics_view import DiagnosticsView

    snap = _make_snapshot("/dev/sdc")
    snap.health_status = "Caution"
    snap.health_reason = "udma_crc_errors"
    snap.smart_attributes.append(SmartAttributeSnapshot(
        attr_id=199, name="UDMA_CRC_Error_Count", value=200, worst=200, threshold=0, raw=166))
    store = DeviceStateStore()
    view = DiagnosticsView(store)
    view._refresh_smart_table(snap)
    table = view._smart_table
    status = {table.item(r, 0).text(): table.item(r, 6).text() for r in range(table.rowCount())}
    assert "Причина" in status["199"], status
    assert status["5"] == "OK"
    view.deleteLater()
