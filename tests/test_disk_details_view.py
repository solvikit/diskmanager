"""tests/test_disk_details_view.py — Unit tests for DiskDetailsView + Collapsible (W2.2).

Covers:
  - Collapsible: collapsed by default, lazy content creation (factory once).
  - DiskDetailsView: back_requested signal, verdict by health_status,
    4 metric tiles, 4 collapsible sections with embedded views.
"""

from __future__ import annotations

import os
import sys
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication, QLabel, QTableWidget
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_store(health_status: str = "Good", attrs=None):
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="TEST_DISK", health_status=health_status,
        capacity_bytes=256_000_000_000, device_type="SSD",
        transport="SATA", temperature_c=33.0, power_on_hours=1234,
        smart_attributes=attrs if attrs is not None else [],
        smart_enabled=True,
    )
    return store


def _make_attr(attr_id: int, raw: int, name: str = "TestAttr", failed: bool = False):
    from core.device_state_store import SmartAttributeSnapshot
    return SmartAttributeSnapshot(
        attr_id=attr_id, name=name, value=100, worst=100,
        threshold=10, raw=raw, failed=failed,
    )


def _make_history(prev_raw: int = 0, cur_raw: int = 2):
    """HistoryStore mock: two snapshots, attr 5 changed 0 -> 2."""
    hs = MagicMock()
    hs.latest_two_snapshots.return_value = (
        {
            "device": "/dev/sda",
            "timestamp": "2025-06-01T12:00:00+00:00",
            "health_status": "Good",
            "temperature_c": 33.0,
            "power_on_hours": 1234,
            "attributes": [{"id": 5, "name": "Reallocated_Sector_Ct", "raw": cur_raw}],
        },
        {
            "device": "/dev/sda",
            "timestamp": "2025-06-01T11:00:00+00:00",
            "health_status": "Good",
            "temperature_c": 30.0,
            "power_on_hours": 1200,
            "attributes": [{"id": 5, "name": "Reallocated_Sector_Ct", "raw": prev_raw}],
        },
    )
    return hs


def _make_view(health_status: str = "Good", attrs=None, history=None):
    from ui.views.disk_details_view import DiskDetailsView
    store = _make_store(health_status=health_status, attrs=attrs)
    view = DiskDetailsView(store, history_store=history)
    view.set_device("/dev/sda")
    return view


# ---------------------------------------------------------------------------
# Collapsible
# ---------------------------------------------------------------------------

class TestCollapsible:
    def _make(self, factory=None):
        from ui.widgets.collapsible import Collapsible
        return Collapsible("Section", factory=factory or (lambda: QLabel("x")))

    def test_collapsed_by_default(self):
        c = self._make()
        assert not c.is_expanded()
        assert c.content() is None  # nothing created before first expand

    def test_expand_creates_content_lazily_once(self):
        calls = []

        def factory():
            calls.append(1)
            return QLabel("inner")

        c = self._make(factory)
        c.set_expanded(True)
        first = c.content()
        assert first is not None
        assert len(calls) == 1
        assert not first.isHidden()

        c.set_expanded(False)
        assert first.isHidden()

        c.set_expanded(True)
        assert c.content() is first          # same instance — created once
        assert len(calls) == 1

    def test_arrow_follows_state(self):
        c = self._make()
        assert c.button().arrowType() == Qt.ArrowType.RightArrow
        c.set_expanded(True)
        assert c.button().arrowType() == Qt.ArrowType.DownArrow

    def test_content_created_on_toggle_click(self):
        c = self._make()
        c.button().click()
        assert c.is_expanded()
        assert c.content() is not None


# ---------------------------------------------------------------------------
# DiskDetailsView
# ---------------------------------------------------------------------------

class TestDiskDetailsView:
    SECTION_KEYS = ("smart", "telemetry", "prognosis", "technical", "diagnostics")

    def test_four_sections_all_collapsed_initially(self):
        view = _make_view()
        try:
            assert set(view._sections.keys()) == set(self.SECTION_KEYS)
            for key, section in view._sections.items():
                assert not section.is_expanded(), f"{key} should start collapsed"
                assert section.content() is None, f"{key} must be lazy (no widget yet)"
        finally:
            view.deleteLater()

    def test_expand_creates_expected_view_once(self):
        from ui.views.telemetry_view import TelemetryView
        view = _make_view()
        try:
            sec = view._sections["telemetry"]
            sec.set_expanded(True)
            widget = sec.content()
            assert isinstance(widget, TelemetryView)
            sec.set_expanded(False)
            sec.set_expanded(True)
            assert sec.content() is widget  # created once, reused
        finally:
            view.deleteLater()

    def test_each_section_embeds_right_class(self):
        from ui.views.prognosis_view import PrognosisView
        from ui.views.technical_info_view import TechnicalInfoView
        from ui.views.telemetry_view import TelemetryView
        view = _make_view()
        try:
            expected = {
                "telemetry": TelemetryView,
                "prognosis": PrognosisView,
                "technical": TechnicalInfoView,
            }
            for key, cls in expected.items():
                view._sections[key].set_expanded(True)
                assert isinstance(view._sections[key].content(), cls), key
            view._sections["smart"].set_expanded(True)
            smart = view._sections["smart"].content()
            assert smart is not None
            assert smart.findChildren(QTableWidget), "SMART section needs a table"
        finally:
            view.deleteLater()

    def test_back_button_emits_back_requested(self):
        view = _make_view()
        try:
            seen = []
            view.back_requested.connect(lambda: seen.append(1))
            view._btn_back.click()
            assert seen == [1]
        finally:
            view.deleteLater()

    @pytest.mark.parametrize("status,title", [
        ("Good", "Всё хорошо"),
        ("Caution", "Нужно внимание"),
        ("Bad", "Диск может отказать"),
        ("Failed", "Диск может отказать"),
        ("ControllerFault", "Проблема с контроллером или кабелем"),
    ])
    def test_verdict_title_by_health_status(self, status, title):
        view = _make_view(health_status=status)
        try:
            assert title in view._verdict_title.text()
        finally:
            view.deleteLater()

    def test_verdict_action_button_emits_signal(self):
        view = _make_view(health_status="Bad")
        try:
            seen = []
            view.action_requested.connect(lambda a, p: seen.append((a, p)))
            view._btn_verdict.click()
            assert seen == [("backup", "/dev/sda")]
        finally:
            view.deleteLater()

    def test_tiles_show_snapshot_values(self):
        view = _make_view()
        try:
            assert "33" in view._tiles["temperature"].text()
            poh = view._tiles["poh"].text()
            for ch in (" ", "\u00a0", ","):
                poh = poh.replace(ch, "")
            assert "1234" in poh
            for key in ("damaged", "prognosis"):
                assert view._tiles[key].text().strip(), f"tile {key} empty"
        finally:
            view.deleteLater()

    def test_device_name_shown(self):
        view = _make_view()
        try:
            assert "TEST_DISK" in view._device_name.text()
        finally:
            view.deleteLater()

    def test_smart_section_has_change_column(self):
        attrs = [_make_attr(5, 2, "Reallocated_Sector_Ct"), _make_attr(9, 1234, "Power_On_Hours")]
        view = _make_view(attrs=attrs, history=_make_history())
        try:
            view._sections["smart"].set_expanded(True)
            panel = view._sections["smart"].content()
            table = panel.findChildren(QTableWidget)[0]
            headers = [
                table.horizontalHeaderItem(i).text()
                for i in range(table.columnCount())
            ]
            assert "Изменение" in headers
            change_col = headers.index("Изменение")
            # attr 5 raw 2, previous raw 0 → "+2"
            row_texts = [
                table.item(r, 0).text() for r in range(table.rowCount())
            ]
            row5 = row_texts.index("5")
            assert table.item(row5, change_col).text() == "+2"
        finally:
            view.deleteLater()

    def test_smart_section_no_history_shows_dash(self):
        attrs = [_make_attr(5, 2, "Reallocated_Sector_Ct")]
        view = _make_view(attrs=attrs, history=None)
        try:
            view._sections["smart"].set_expanded(True)
            panel = view._sections["smart"].content()
            table = panel.findChildren(QTableWidget)[0]
            change_col = table.columnCount() - 1
            assert table.item(0, change_col).text() == "—"
        finally:
            view.deleteLater()

    def test_expanded_section_gets_device(self):
        """set_device before expansion → embedded view sees the device."""
        view = _make_view()
        try:
            view._sections["technical"].set_expanded(True)
            tech = view._sections["technical"].content()
            assert tech._current_path == "/dev/sda"
        finally:
            view.deleteLater()


# ---------------------------------------------------------------------------
# Review W2.2 — defect regression tests
# ---------------------------------------------------------------------------

class TestReviewFixes:
    """Regression tests for codex-review defects (W2.2)."""

    # --- D1: prognosis tile must use the same history/app_cfg as PrognosisView ---

    def _make_growth_history(self):
        """HistoryStore mock: oldest snapshot has zero error counters,
        so attrs 5/197 show growth → risk escalation (trend factors)."""
        hs = MagicMock()
        hs.snapshots.return_value = [
            {
                "device": "/dev/sda",
                "timestamp": "2025-05-01T12:00:00+00:00",
                "health_status": "Good",
                "temperature_c": 30.0,
                "power_on_hours": 1000,
                "attributes": [
                    {"id": 5, "name": "Reallocated_Sector_Ct", "raw": 0},
                    {"id": 197, "name": "Current_Pending_Sector", "raw": 0},
                ],
            },
        ]
        hs.latest_two_snapshots.return_value = (None, None)
        return hs

    def test_prognosis_tile_uses_history_like_panel(self):
        """Tile must match PrognosisView: growing 5/197 counters escalate risk."""
        attrs = [
            _make_attr(5, 10, "Reallocated_Sector_Ct"),
            _make_attr(197, 10, "Current_Pending_Sector"),
        ]
        view = _make_view(attrs=attrs, history=self._make_growth_history())
        try:
            view._sections["prognosis"].set_expanded(True)
            panel = view._sections["prognosis"].content()
            tile_text = view._tiles["prognosis"].text()
            panel_text = panel._lifetime_label.text()
            assert tile_text == panel_text, (
                f"tile {tile_text!r} diverges from panel {panel_text!r}"
            )
            # sanity: history must actually matter for this fixture
            assert tile_text != "—"
        finally:
            view.deleteLater()

    def test_prognosis_tile_differs_without_history(self):
        """Same fixture w/o history gives a milder estimate — proves history
        is really fed into the tile's computation."""
        from ui.views.prognosis_view import _lifetime_label
        attrs = [
            _make_attr(5, 10, "Reallocated_Sector_Ct"),
            _make_attr(197, 10, "Current_Pending_Sector"),
        ]
        view_no_hist = _make_view(attrs=attrs, history=None)
        view_hist = _make_view(attrs=attrs, history=self._make_growth_history())
        try:
            no_hist_text = view_no_hist._tiles["prognosis"].text()
            hist_text = view_hist._tiles["prognosis"].text()
            assert no_hist_text != hist_text
            assert hist_text == _lifetime_label("<1m")
        finally:
            view_no_hist.deleteLater()
            view_hist.deleteLater()

    # --- D2: switching to a missing device must clear previous state ---

    def test_missing_device_clears_verdict_and_tiles(self):
        view = _make_view(health_status="Bad")
        try:
            assert view._tiles["temperature"].text() != "—"
            view.set_device("/dev/nonexistent")
            # header shows the new path
            assert "/dev/nonexistent" in view._device_name.text()
            # verdict reset to "no data"
            assert "Нет данных" in view._verdict_title.text()
            # all tiles cleared
            for key, lbl in view._tiles.items():
                assert lbl.text() == "—", f"tile {key} not cleared: {lbl.text()!r}"
            # action button must not emit the new path with old verdict
            assert not view._btn_verdict.isEnabled()
        finally:
            view.deleteLater()

    def test_switch_back_to_real_device_reenables_button(self):
        view = _make_view()
        try:
            view.set_device("/dev/nonexistent")
            assert not view._btn_verdict.isEnabled()
            view.set_device("/dev/sda")
            assert view._btn_verdict.isEnabled()
        finally:
            view.deleteLater()

    # --- D3: freshness re-evaluated periodically without new snapshots ---

    def test_verdict_reevaluated_on_timer(self):
        """Crossing the stale threshold without a new snapshot must update
        the reason label — same timer pattern as DiagnosticsView."""
        import time
        from core.device_state_store import DeviceSnapshot, DeviceStateStore
        cfg = MagicMock()
        cfg.interval_seconds = 60
        store = DeviceStateStore()
        store._devices["/dev/sda"] = DeviceSnapshot(
            path="/dev/sda", model="TEST_DISK", health_status="Good",
            capacity_bytes=256_000_000_000, device_type="SSD",
            transport="SATA", temperature_c=33.0, smart_enabled=True,
            last_updated_ts=time.monotonic(),
        )
        from ui.views.disk_details_view import DiskDetailsView
        view = DiskDetailsView(store, app_cfg=cfg)
        try:
            view.set_device("/dev/sda")
            assert view._verdict_timer.isActive(), "freshness re-eval timer missing"
            assert "устарел" not in view._verdict_reason.text()
            # monitoring stopped: data becomes stale without any new snapshot
            store._devices["/dev/sda"].last_updated_ts -= 7200
            view._re_eval_verdict()  # what the timer calls
            assert "устарел" in view._verdict_reason.text()
        finally:
            view.deleteLater()

    # --- D4: absent SMART counters must not render as green "0" ---

    def _damaged_tile(self, attrs):
        view = _make_view(attrs=attrs)
        try:
            return view, view._tiles["damaged"]
        except Exception:
            view.deleteLater()
            raise

    def test_damaged_tile_no_counters_shows_no_data(self):
        attrs = [_make_attr(9, 1234, "Power_On_Hours")]  # no damage counters
        view, lbl = self._damaged_tile(attrs)
        try:
            assert lbl.text() != "0", "empty SMART must not look like '0 damaged'"
            assert "Нет данных" in lbl.text() or lbl.text() == "—"
        finally:
            view.deleteLater()

    def test_damaged_tile_zero_counters_shows_green_zero(self):
        attrs = [
            _make_attr(5, 0, "Reallocated_Sector_Ct"),
            _make_attr(197, 0, "Current_Pending_Sector"),
        ]
        view, lbl = self._damaged_tile(attrs)
        try:
            assert lbl.text() == "0"
            from ui.theme_helpers import semantic as _sem
            assert _sem("ok") in lbl.styleSheet()
        finally:
            view.deleteLater()

    def test_damaged_tile_counts_real_counters(self):
        attrs = [
            _make_attr(5, 3, "Reallocated_Sector_Ct"),
            _make_attr(197, 4, "Current_Pending_Sector"),
        ]
        view, lbl = self._damaged_tile(attrs)
        try:
            assert lbl.text() == "7"
            from ui.theme_helpers import semantic as _sem
            assert _sem("error") in lbl.styleSheet()
        finally:
            view.deleteLater()


# ---------------------------------------------------------------------------
# W5.5 — плитка «Отклик диска» (/proc/diskstats, DI-проба; реальный /proc
# в тестах не читается)
# ---------------------------------------------------------------------------

# Минимальные строки diskstats: sda, поля reads/…/ms_read/writes/…/ms_write.
# snap B: +100 reads (+5000 мс), +100 writes (+10000 мс) → await = 75 мс.
_LAT_SNAP_A = "   8       0 sda 1000 0 0 4000 500 0 0 9000 0 0 0\n"
_LAT_SNAP_B = "   8       0 sda 1100 0 0 9000 600 0 0 19000 0 0 0\n"


class _FakeLatencyProbe:
    """Отдаёт заранее разобранные снимки diskstats; /proc не трогает."""

    def __init__(self, samples, rotational=True):
        from core import io_latency
        self._samples = [io_latency.parse_diskstats(t) for t in samples]
        self._rotational = rotational

    def sample(self):
        if len(self._samples) > 1:
            return self._samples.pop(0)
        return self._samples[0]

    def is_rotational(self, name):
        return self._rotational


def _make_latency_view(probe, **store_kw):
    from ui.views.disk_details_view import DiskDetailsView
    store = _make_store(**store_kw)
    view = DiskDetailsView(store, latency_probe=probe)
    view.set_device("/dev/sda")
    return view


class TestIoLatencyTile:
    def test_pending_then_fast_verdict(self):
        probe = _FakeLatencyProbe([_LAT_SNAP_A, _LAT_SNAP_B], rotational=True)
        view = _make_latency_view(probe)
        try:
            tile = view._tiles["io_latency"]
            assert "Измерен" in tile.text()
            view._latency_tick(view._latency_gen)  # то, что вызовет QTimer через 5 с
            assert tile.text() == "Диск отвечает быстро"
        finally:
            view.deleteLater()

    def test_slow_verdict_shows_ms(self):
        # SSD: 75 мс > порога 20 мс [ASSUMED]
        probe = _FakeLatencyProbe([_LAT_SNAP_A, _LAT_SNAP_B], rotational=False)
        view = _make_latency_view(probe)
        try:
            view._latency_tick(view._latency_gen)
            tile = view._tiles["io_latency"]
            assert "медленно" in tile.text()
            assert "75" in tile.text()
            from ui.theme_helpers import semantic as _sem
            assert _sem("error") in tile.styleSheet()
        finally:
            view.deleteLater()

    def test_device_absent_from_diskstats(self):
        probe = _FakeLatencyProbe(
            ["   8      16 sdb 1 0 0 1 1 0 0 1 0 0 0\n"], rotational=True
        )
        view = _make_latency_view(probe)
        try:
            assert view._tiles["io_latency"].text() == "Нет данных"
        finally:
            view.deleteLater()

    def test_no_io_during_window_shows_no_data(self):
        same = "   8       0 sda 100 0 0 400 50 0 0 900 0 0 0\n"
        probe = _FakeLatencyProbe([same, same], rotational=True)
        view = _make_latency_view(probe)
        try:
            view._latency_tick(view._latency_gen)
            assert view._tiles["io_latency"].text() == "Нет данных"
        finally:
            view.deleteLater()

    def test_rotational_fallback_to_snapshot_type(self):
        """sysfs молчит (rotational None) -> тип берём из device_type снимка."""
        probe = _FakeLatencyProbe(
            [_LAT_SNAP_A, _LAT_SNAP_B], rotational=None
        )
        view = _make_latency_view(probe)  # _make_store: device_type="SSD"
        try:
            view._latency_tick(view._latency_gen)
            # SSD-порог 20 мс: 75 мс -> медленно; при HDD-пороге было бы быстро
            assert "медленно" in view._tiles["io_latency"].text()
        finally:
            view.deleteLater()

    def test_stale_tick_ignored_after_device_switch(self):
        probe = _FakeLatencyProbe([_LAT_SNAP_A, _LAT_SNAP_B], rotational=True)
        view = _make_latency_view(probe)
        try:
            # новое устройство до второй выборки — старый тик отбрасывается
            view.set_device("/dev/nonexistent")
            view._latency_tick(view._latency_gen)
            assert view._tiles["io_latency"].text() != "Диск отвечает быстро"
        finally:
            view.deleteLater()


class _FailSecondProbe:
    """Первая выборка есть, вторая падает — имитация сбоя выполнения."""

    def __init__(self):
        from core import io_latency
        self._first = io_latency.parse_diskstats(_LAT_SNAP_A)
        self._calls = 0

    def sample(self):
        self._calls += 1
        if self._calls > 1:
            raise OSError("diskstats unavailable")
        return self._first

    def is_rotational(self, name):
        return True


def _spy_record_check(monkeypatch):
    calls = []
    monkeypatch.setattr(
        "core.check_recorder.record_check",
        lambda *a, **kw: calls.append((a, kw)) or True,
    )
    return calls


class TestIoLatencyRecording:
    """R0b: итог замера отклика пишется в историю проверок."""

    def test_fast_verdict_recorded_as_passed(self, monkeypatch):
        calls = _spy_record_check(monkeypatch)
        probe = _FakeLatencyProbe([_LAT_SNAP_A, _LAT_SNAP_B], rotational=True)
        view = _make_latency_view(probe)
        try:
            view._latency_tick(view._latency_gen)
            assert len(calls) == 1
            args, _kw = calls[0]
            device, kind, result, metrics = args[:4]
            assert device == "/dev/sda"
            assert kind == "latency"
            assert result == "passed"
            assert metrics["verdict"] == "fast"
            assert metrics["await_ms"] == pytest.approx(75.0)
        finally:
            view.deleteLater()

    def test_slow_verdict_recorded_as_warning(self, monkeypatch):
        calls = _spy_record_check(monkeypatch)
        # SSD: 75 мс > порога 20 мс
        probe = _FakeLatencyProbe([_LAT_SNAP_A, _LAT_SNAP_B], rotational=False)
        view = _make_latency_view(probe)
        try:
            view._latency_tick(view._latency_gen)
            assert len(calls) == 1
            args, _kw = calls[0]
            assert args[1] == "latency"
            assert args[2] == "warning"
            assert args[3]["verdict"] == "slow"
            assert args[3]["await_ms"] == pytest.approx(75.0)
        finally:
            view.deleteLater()

    def test_unknown_verdict_recorded_as_info(self, monkeypatch):
        calls = _spy_record_check(monkeypatch)
        # За окно операций не было -> await_ms None -> verdict "unknown"
        same = "   8       0 sda 100 0 0 400 50 0 0 900 0 0 0\n"
        probe = _FakeLatencyProbe([same, same], rotational=True)
        view = _make_latency_view(probe)
        try:
            view._latency_tick(view._latency_gen)
            assert len(calls) == 1
            args, _kw = calls[0]
            assert args[1] == "latency"
            assert args[2] == "info"
            assert args[3]["verdict"] == "unknown"
            assert args[3]["await_ms"] is None
        finally:
            view.deleteLater()

    def test_execution_error_not_recorded(self, monkeypatch):
        """Падение второй выборки — ошибка выполнения, в историю не пишем."""
        calls = _spy_record_check(monkeypatch)
        view = _make_latency_view(_FailSecondProbe())
        try:
            view._latency_tick(view._latency_gen)
            assert view._tiles["io_latency"].text() == "Нет данных"
            assert calls == []
        finally:
            view.deleteLater()


def test_flash_hides_what_it_cannot_fill():
    from core.device_state_store import DeviceSnapshot, FaultEvent
    from ui.views.disk_details_view import DiskDetailsView
    store = _make_store()
    store._devices["/dev/sdx"] = DeviceSnapshot(
        path="/dev/sdx", model="UDisk", health_status="NoSmart", device_type="Flash",
        transport="USB", volumes=[{"name": "MY", "fstype": "exfat", "size": 8 * 10**9,
                                   "used": 6 * 10**9, "free": 2 * 10**9}])
    view = DiskDetailsView(store, latency_probe=MagicMock(sample=MagicMock(return_value={})))

    def visible():
        return ({k for k, b in view._tile_boxes.items() if not b.isHidden()},
                {k for k, s in view._sections.items() if not s.isHidden()})

    view.set_device("/dev/sdx")
    assert visible() == (set(), {"telemetry", "technical"})
    assert "MY" in view._space_lbl.text() and not view._space_box.isHidden()
    view._latency_verdict = "fast"                      # отклик измерен — плитка появилась
    view._refresh_tiles(store.device("/dev/sdx"))
    assert visible()[0] == {"io_latency"}

    # у сбойной флешки журнал ошибок остаётся доступен
    snap = store.device("/dev/sdx")
    snap.hardware_fault = {"summary": "I/O"}
    view._refresh_tiles(snap)
    assert visible()[1] == {"telemetry", "technical", "diagnostics"}
    snap.hardware_fault = None
    store.record_fault(FaultEvent("/dev/sdx", "2026-01-01T00:00:00", "critical", "io", "x"))
    view._refresh_tiles(snap)
    assert "diagnostics" in visible()[1]

    # обычный диск после флешки показан целиком, и пустой экран тоже
    everything = (set(view._tile_boxes), set(view._sections))
    view.set_device("/dev/sda")
    assert visible() == everything and view._space_box.isHidden()
    view.set_device("/dev/sdx")
    view.set_device("/dev/none")
    assert visible() == everything and view._space_box.isHidden()


# ---------------------------------------------------------------------------
# Кнопка «Проверить ридер и карту» (FLASH_PLAN, итерация 2)
# ---------------------------------------------------------------------------

def _make_flash_view():
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from ui.views.disk_details_view import DiskDetailsView
    store = DeviceStateStore()
    store._devices["/dev/sdc"] = DeviceSnapshot(
        path="/dev/sdc", model="CF Card", device_type="Flash",
        transport="USB", capacity_bytes=16_000_000_000,
        health_status="Good",
    )
    view = DiskDetailsView(store)
    view.set_device("/dev/sdc")
    return view


class TestReaderProbeButton:
    def test_button_only_for_flash_media(self):
        ssd = _make_view()
        try:
            assert ssd._btn_reader_probe.isHidden()
        finally:
            ssd.deleteLater()
        flash = _make_flash_view()
        try:
            assert not flash._btn_reader_probe.isHidden()
        finally:
            flash.deleteLater()

    OK = {"ok": True, "inquiry_ok": True, "ready": True, "sense": "",
          "capacity_bytes": 32_000_000_000, "read_ok": True}

    def _done(self, path="/dev/sdc", **over):
        view = _make_flash_view()
        view._on_reader_probe_done((path, {**self.OK, **over}))
        return view

    def test_click_shows_progress(self, monkeypatch):
        """Нажатие сразу видно: блок с ходом проверки и подпись на кнопке."""
        import core.maintenance_manager as mm
        monkeypatch.setattr(mm.CallWorker, "start", lambda self: None)
        view = _make_flash_view()
        try:
            view._btn_reader_probe.click()
            assert not view._probe_box.isHidden() and not view._probe_bar.isHidden()
            assert "Идёт проверка" in view._btn_reader_probe.text()
            assert not view._btn_reader_probe.isEnabled()
            assert "Ответ ридера" in view._probe_steps_lbl.text()
            view._on_reader_probe_done(("/dev/sdc", dict(self.OK)))
            assert view._probe_bar.isHidden() and view._btn_reader_probe.isEnabled()
            assert view._btn_reader_probe.text() == "Проверить ридер и карту"
        finally:
            view._reader_probe_worker = None
            view.deleteLater()

    def test_healthy_medium_lists_steps_without_rescue(self):
        view = self._done()
        try:
            assert "быстрая проверка" in view._probe_title.text()
            assert view._probe_steps_lbl.text().count("✓") == 4
            assert "32 GB" in view._probe_steps_lbl.text()
            assert view._btn_probe_rescue.isHidden()
        finally:
            view.deleteLater()

    def test_dead_medium_offers_rescue(self):
        view = self._done(read_ok=False)
        emitted = []
        view.action_requested.connect(lambda *a: emitted.append(a))
        try:
            text = view._probe_steps_lbl.text()
            assert text.count("✓") == 3 and text.count("✗") == 1
            assert not emitted
            view._btn_probe_rescue.click()
            assert emitted == [("rescue_files", "/dev/sdc")]
        finally:
            view.deleteLater()

    def test_active_bypass_is_named(self):
        """Обход уже включён: не «всё хорошо», а объяснение без кнопки обхода."""
        view = self._done(read_ok=True, bypass=True, media_state="7-62500000",
                          link={"reads": 22, "good": 2, "wrong_tag": 20})
        try:
            assert "обход уже включён" in view._probe_title.text()
            assert "чужим номером 20" in view._probe_steps_lbl.text()
            assert view._btn_reader_bypass.isHidden()
            assert not view._btn_probe_rescue.isHidden()
        finally:
            view.deleteLater()

    def test_reader_bug_offers_bypass(self, monkeypatch):
        """Ошибка ридера: видно, что ответил ридер, и есть кнопка обхода."""
        import core.maintenance_manager as mm
        monkeypatch.setattr(mm.CallWorker, "start", lambda self: None)
        view = self._done(read_ok=False, media_state="7-62500000",
                          link={"reads": 20, "good": 3, "wrong_tag": 17})
        try:
            assert "чужим номером 17" in view._probe_steps_lbl.text()
            assert view._btn_probe_rescue.isHidden()
            assert not view._btn_reader_bypass.isHidden()
            view._btn_reader_bypass.click()
            assert view._btn_reader_bypass.isHidden() and not view._btn_reader_probe.isEnabled()
            view._on_reader_bypass_done(
                ("/dev/sdc", "62500000", {"error": "device_mounted"}))
            assert "файловом менеджере" in view._probe_title.text()
            assert not view._btn_reader_bypass.isHidden()
            view._on_reader_bypass_done(
                ("/dev/sdc", "62500000", {"ok": True, "device": "/dev/sdc"}))
            view._on_device_removed("/dev/sdc")      # событие пришло позже ответа
            assert not view._probe_box.isHidden()
            assert "только для чтения" in view._probe_title.text()
            assert not view._btn_probe_rescue.isHidden()
            assert view._btn_reader_bypass.isHidden() and view._btn_reader_probe.isEnabled()
        finally:
            view._reader_probe_worker = None
            view.deleteLater()

    def test_detached_message_instead_of_reader_dead(self):
        view = self._done(inquiry_ok=False, ready=False, capacity_bytes=0,
                          read_ok=None, detached=True)
        try:
            assert "отключено во время проверки" in view._probe_title.text()
            assert "✗" not in view._probe_steps_lbl.text()
        finally:
            view.deleteLater()

    def test_failures_are_not_silent(self):
        view = _make_flash_view()
        try:
            view._on_reader_probe_done(
                ("/dev/sdc", {"ok": False, "error": "helper_timeout"}))
            assert "helper_timeout" in view._probe_title.text()
            view._on_reader_probe_done(RuntimeError("boom"))
            assert "boom" in view._probe_title.text()
        finally:
            view.deleteLater()

    def test_stale_path_answer_ignored(self):
        view = self._done(path="/dev/sda")
        try:
            assert view._probe_box.isHidden()
        finally:
            view.deleteLater()

    def test_changed_card(self):
        """Карту сменили: чужой итог не показываем, старый — убираем."""
        view = _make_flash_view()
        try:
            snap = view._store.device("/dev/sdc")
            snap.media_state = "8-1"
            view._on_reader_probe_done(("/dev/sdc", {**self.OK, "media_state": "7-2"}))
            assert "Карту сменили" in view._probe_title.text()
            assert view._probe_steps_lbl.isHidden()
            view._on_reader_probe_done(("/dev/sdc", {**self.OK, "media_state": "8-1"}))
            assert not view._probe_box.isHidden()
            snap.media_state = "9-1"
            view._on_device_updated(snap)
            assert view._probe_box.isHidden()
        finally:
            view.deleteLater()

    def test_flapping_reader_shows_result(self):
        """Ридер сбоит, номер карты растёт сам — итог виден и не исчезает."""
        view = _make_flash_view()
        try:
            snap = view._store.device("/dev/sdc")
            for snap_state, lost in (("324-1", True), ("340-1", False)):
                snap.media_state = snap_state
                view._on_reader_probe_done(("/dev/sdc", {
                    **self.OK, "media_state": "330-1", "link_lost": lost,
                    "read_ok": False}))
                assert "обрывается" in view._probe_title.text()
                assert view._probe_steps_lbl.text().count("✗") == 1
                snap.media_state = "350-1"
                view._on_device_updated(snap)
                assert not view._probe_box.isHidden()
                snap.media_state = "351-2"       # карта другого объёма
                view._on_device_updated(snap)
                assert view._probe_box.isHidden()
            # снимок просто отстал, сама проба прошла без обрывов
            snap.media_state = "324-1"
            view._on_reader_probe_done(
                ("/dev/sdc", {**self.OK, "media_state": "330-1"}))
            assert "быстрая проверка" in view._probe_title.text()
        finally:
            view.deleteLater()

    def test_media_warning_replaces_all_is_normal(self):
        view = _make_flash_view()
        try:
            view._store.set_media_note("/dev/sdc", {"kind": "warn", "text": "Сбоят"})
            assert view._verdict_reason.text() == "Сбоят"
            view._store.set_media_note("/dev/sdc", {"kind": "unchecked", "text": "Нет"})
            assert view._verdict_reason.text() not in ("Сбоят", "Нет")
        finally:
            view.deleteLater()

    def test_removed_device(self):
        """Устройство вынули: старый итог убран, поздний ответ не хвалит карту."""
        view = self._done()
        try:
            view._store.remove_device("/dev/sdc")
            assert view._probe_box.isHidden()
            view._on_reader_probe_done(("/dev/sdc", dict(self.OK)))
            assert "отключено во время проверки" in view._probe_title.text()
            assert "✓" not in view._probe_steps_lbl.text()
        finally:
            view.deleteLater()


class TestReaderInfoBox:
    """Блок «Картридер»: имя ридера и гнёзда (итерация 2а)."""

    def test_reader_info_shown_for_flash(self, monkeypatch):
        from core import reader_info as ri
        monkeypatch.setattr(
            ri, "reader_info",
            lambda d, sysfs=None: {
                "vid_pid": "058f:6366", "name": "Generic Card Reader",
                "maker": "Alcor Micro Corp. — Multi Flash Reader",
                "port": "1-2",
                "slots": [{"device": "sdc", "has_card": True},
                          {"device": "sdd", "has_card": False}]})
        view = _make_flash_view()
        try:
            assert not view._reader_box.isHidden()
            text = view._reader_lbl.text()
            assert "Generic Card Reader" in text
            assert "Alcor Micro Corp. — Multi Flash Reader" in text
            assert "Производитель карты: неизвестен" in text
            assert "sdc" in text and "sdd" in text
        finally:
            view.deleteLater()

    def test_reader_info_hidden_for_ssd(self):
        view = _make_view()
        try:
            assert view._reader_box.isHidden()
        finally:
            view.deleteLater()

    def test_reader_info_failure_safe(self, monkeypatch):
        from core import reader_info as ri
        def _boom(*a, **k):
            raise RuntimeError("sysfs gone")
        monkeypatch.setattr(ri, "reader_info", _boom)
        view = _make_flash_view()
        try:
            assert view._reader_box.isHidden()
        finally:
            view.deleteLater()
