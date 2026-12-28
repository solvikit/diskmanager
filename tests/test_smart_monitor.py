"""Smoke tests for modules.smart_monitor.SmartMonitor.

Tests D-state/timeout handling, thread start/stop, signal emission.
Run: venv/bin/python3 -m pytest tests/test_smart_monitor.py -v
"""

from __future__ import annotations

import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# PyQt6 required for QThread
try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
except Exception:
    pytest.skip("PyQt6 not available", allow_module_level=True)

from modules.smart_monitor import SmartMonitor


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_monitor(interval: int = 1) -> SmartMonitor:
    m = SmartMonitor()
    m._interval = interval
    m._smartctl_timeout = 2
    return m


def _wait_until(predicate, timeout: float = 2.0, step: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        _app.processEvents()
        if predicate():
            return True
        time.sleep(step)
    _app.processEvents()
    return bool(predicate())


# ---------------------------------------------------------------------------
# Thread start / stop
# ---------------------------------------------------------------------------

class TestStartStop:
    def test_starts_and_stops_cleanly(self):
        m = _make_monitor(interval=1)
        m.start_monitoring()
        assert m.isRunning()
        m.stop_monitoring()
        finished = m.wait(3000)
        assert finished, "SmartMonitor did not stop within 3s"

    def test_double_start_does_not_crash(self):
        m = _make_monitor(interval=1)
        m.start_monitoring()
        m.start_monitoring()  # second call should be no-op
        m.stop_monitoring()
        m.wait(3000)

    def test_stop_before_start_does_not_crash(self):
        m = _make_monitor(interval=1)
        m.stop_monitoring()  # should not raise


# ---------------------------------------------------------------------------
# D-state / timeout handling
# ---------------------------------------------------------------------------

class TestDStateHandling:
    def test_blocked_device_is_skipped(self):
        m = _make_monitor(interval=1)
        dev = "/dev/sda"
        # Mark device as blocked for 10 minutes
        m._blocked_until[dev] = time.time() + 600
        m._devices = [dev]

        with patch.object(m, "_discover_devices", return_value=[dev]), \
             patch.object(m, "_run_smartctl_with_d_check") as run_smartctl:
            m.start_monitoring()
            time.sleep(1.5)
            m.stop_monitoring()
            m.wait(3000)

        # Device should not have been polled while blocked
        run_smartctl.assert_not_called()

    def test_timeout_error_sets_blocked(self):
        """If _run_smartctl_with_d_check returns timeout, device goes into cooldown."""
        m = _make_monitor(interval=60)
        dev = "/dev/sda"
        m._devices = [dev]

        with patch.object(m, "_run_smartctl_with_d_check",
                          return_value=(None, "timeout")):
            result = m._poll_device(dev)

        assert result is None
        assert dev in m._blocked_until
        assert m._blocked_until[dev] > time.time()


# ---------------------------------------------------------------------------
# Signal emission
# ---------------------------------------------------------------------------

class TestSignals:
    def test_devices_discovered_emitted(self):
        m = _make_monitor(interval=60)
        received = []
        m.devices_discovered.connect(lambda devs: received.append(devs))

        with patch.object(m, "_discover_devices", return_value=["/dev/null"]), \
             patch.object(m, "_poll_device", return_value=None):
            m.start_monitoring()
            assert _wait_until(lambda: len(received) > 0, timeout=2.0)
            m.stop_monitoring()
            m.wait(3000)

        assert any(len(d) > 0 for d in received), "devices_discovered not emitted with devices"

    def test_error_occurred_emitted_on_poll_error(self):
        m = _make_monitor(interval=60)
        errors = []
        m.error_occurred.connect(lambda msg: errors.append(msg))

        with patch.object(m, "_discover_devices", return_value=["/dev/null"]), \
             patch.object(m, "_run_smartctl_with_d_check", side_effect=Exception("boom")):
            m.start_monitoring()
            assert _wait_until(lambda: len(errors) > 0, timeout=2.0)
            m.stop_monitoring()
            m.wait(3000)

        # error_occurred should have been emitted
        assert len(errors) > 0


# ---------------------------------------------------------------------------
# No thread leak
# ---------------------------------------------------------------------------

class TestNoLeak:
    def test_thread_not_running_after_stop(self):
        m = _make_monitor(interval=1)
        # No real device discovery/smartctl: makes stop timing deterministic
        with patch.object(m, "_discover_devices", return_value=[]):
            m.start_monitoring()
            assert _wait_until(lambda: m.isRunning(), timeout=2.0)
            m.stop_monitoring()
            finished = m.wait(4000)
        assert finished
        assert not m.isRunning()


class TestRequestRefresh:
    def test_refresh_flag_set(self):
        m = SmartMonitor()
        m.request_refresh()
        assert m._refresh_requested

    def test_refresh_flag_idempotent(self):
        """Repeated presses collapse into one pending flag — no
        silent drops, no unbounded queue."""
        m = SmartMonitor()
        m.request_refresh()
        m.request_refresh()
        m.request_refresh()
        assert m._refresh_requested is True

    def test_min_cycle_defers_wake(self, monkeypatch):
        """A queued refresh must not cut the poll-to-poll gap below
        _MIN_CYCLE_S: the sleep breaks only after the window elapses."""
        import modules.smart_monitor as sm
        monkeypatch.setattr(sm, "_MIN_CYCLE_S", 0.3)
        m = SmartMonitor()
        m._running = True
        m._refresh_requested = True
        m._last_poll_end = time.monotonic()   # just finished a poll
        t0 = time.monotonic()
        m._sleep_interruptible(10)            # would sleep 10 s w/o flag
        waited = time.monotonic() - t0
        assert 0.2 < waited < 5, f"woke after {waited:.2f}s — expected ~0.3s"

    def test_wake_immediate_after_min_cycle(self):
        m = SmartMonitor()
        m._running = True
        m._refresh_requested = True
        m._last_poll_end = 0.0                # long ago
        t0 = time.monotonic()
        m._sleep_interruptible(10)
        assert time.monotonic() - t0 < 1.0


# ---------------------------------------------------------------------------
# Hot-unplug: отключённый диск не возвращается карточкой «Нет данных»
# ---------------------------------------------------------------------------

def _run_two_cycles(monitor, devices, poll):
    """Прогнать run() в текущем потоке: два круга опроса, без ожидания."""
    updated = []
    monitor.device_updated.connect(lambda path, _disk: updated.append(path))
    cycles = []

    def fake_sleep(_seconds):
        cycles.append(1)
        monitor._running = len(cycles) < 2

    monitor._running = True
    with patch.object(monitor, "_discover_devices", return_value=devices), \
            patch.object(monitor, "_poll_device", side_effect=poll), \
            patch.object(monitor, "_sleep_interruptible", side_effect=fake_sleep):
        monitor.run()
    return updated


def test_unplugged_device_leaves_polling(tmp_path):
    kept, gone = tmp_path / "sda", tmp_path / "sdd"
    kept.touch()
    polled = []

    def poll(device):
        polled.append(device)
        return object()

    updated = _run_two_cycles(_make_monitor(), [str(kept), str(gone)], poll)
    assert polled == updated == [str(kept)] * 2


def test_device_unplugged_during_poll_is_not_published(tmp_path):
    disk = tmp_path / "sdd"
    disk.touch()

    def poll(_device):
        disk.unlink()
        return object()

    assert _run_two_cycles(_make_monitor(), [str(disk)], poll) == []
