"""Tests for core.telemetry_buffer.

Run: venv/bin/python3 -m pytest tests/test_telemetry_buffer.py -v
"""

from __future__ import annotations

import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.telemetry_buffer import TelemetryBuffer, TelemetrySample, TelemetryStore


def _sample(ts: float, read_mbps: float = 0.0, write_mbps: float = 0.0,
            util_pct: float = 0.0, temp: float = None, error: bool = False) -> TelemetrySample:
    return TelemetrySample(
        timestamp=ts,
        read_mbps=read_mbps,
        write_mbps=write_mbps,
        util_pct=util_pct,
        temperature_c=temp,
        error_marker=error,
    )


class TestTelemetryBuffer:
    def test_initially_empty(self):
        buf = TelemetryBuffer("/dev/sda")
        assert len(buf) == 0
        assert buf.all_samples() == []

    def test_append_and_retrieve(self):
        buf = TelemetryBuffer("/dev/sda")
        s = _sample(1.0, read_mbps=10.0)
        buf.append(s)
        assert len(buf) == 1
        assert buf.all_samples()[0] is s

    def test_capacity_enforced(self):
        buf = TelemetryBuffer("/dev/sda", max_minutes=1, poll_interval_s=1.0)
        # capacity = 60 samples
        for i in range(80):
            buf.append(_sample(float(i)))
        assert len(buf) == buf.capacity
        assert buf.capacity == 60

    def test_oldest_dropped_when_full(self):
        buf = TelemetryBuffer("/dev/sda", max_minutes=1, poll_interval_s=1.0)
        for i in range(70):
            buf.append(_sample(float(i), read_mbps=float(i)))
        samples = buf.all_samples()
        # First sample should have ts >= 10 (oldest 10 dropped)
        assert samples[0].timestamp >= 10.0

    def test_last_n(self):
        buf = TelemetryBuffer("/dev/sda")
        for i in range(20):
            buf.append(_sample(float(i)))
        last5 = buf.last_n(5)
        assert len(last5) == 5
        assert last5[-1].timestamp == 19.0

    def test_last_n_larger_than_buffer(self):
        buf = TelemetryBuffer("/dev/sda")
        for i in range(5):
            buf.append(_sample(float(i)))
        assert len(buf.last_n(100)) == 5

    def test_window_seconds(self):
        buf = TelemetryBuffer("/dev/sda")
        for i in range(10):
            buf.append(_sample(float(i)))
        # cutoff = 9.0 - 5.0 = 4.0; samples with ts >= 4.0: 4,5,6,7,8,9 = 6 items
        window = buf.window_seconds(5.0)
        assert len(window) == 6
        assert window[0].timestamp == 4.0

    def test_window_seconds_empty_buffer(self):
        buf = TelemetryBuffer("/dev/sda")
        assert buf.window_seconds(60.0) == []

    def test_averages_basic(self):
        buf = TelemetryBuffer("/dev/sda")
        buf.append(_sample(1.0, read_mbps=10.0, write_mbps=20.0, util_pct=50.0, temp=40.0))
        buf.append(_sample(2.0, read_mbps=20.0, write_mbps=40.0, util_pct=100.0, temp=50.0))
        avg = buf.averages()
        assert avg["read_mbps"] == pytest.approx(15.0)
        assert avg["write_mbps"] == pytest.approx(30.0)
        assert avg["util_pct"] == pytest.approx(75.0)
        assert avg["temperature_c"] == pytest.approx(45.0)
        assert avg["sample_count"] == 2

    def test_averages_no_temp(self):
        buf = TelemetryBuffer("/dev/sda")
        buf.append(_sample(1.0, read_mbps=5.0))
        avg = buf.averages()
        assert avg["temperature_c"] is None

    def test_averages_empty(self):
        buf = TelemetryBuffer("/dev/sda")
        avg = buf.averages()
        assert avg["sample_count"] == 0
        assert avg["read_mbps"] == 0.0
        assert avg["temperature_c"] is None

    def test_peak(self):
        buf = TelemetryBuffer("/dev/sda")
        buf.append(_sample(1.0, read_mbps=5.0, temp=35.0))
        buf.append(_sample(2.0, read_mbps=50.0, temp=55.0))
        buf.append(_sample(3.0, read_mbps=20.0, temp=40.0))
        peak = buf.peak()
        assert peak["read_mbps"] == pytest.approx(50.0)
        assert peak["temperature_c"] == pytest.approx(55.0)

    def test_peak_empty(self):
        buf = TelemetryBuffer("/dev/sda")
        peak = buf.peak()
        assert peak["read_mbps"] == 0.0
        assert peak["temperature_c"] is None

    def test_error_count(self):
        buf = TelemetryBuffer("/dev/sda")
        buf.append(_sample(1.0))
        buf.append(_sample(2.0, error=True))
        buf.append(_sample(3.0, error=True))
        assert buf.error_count() == 2

    def test_error_count_window(self):
        buf = TelemetryBuffer("/dev/sda")
        for i in range(10):
            buf.append(_sample(float(i), error=(i >= 8)))
        # Last 3 seconds: ts 7,8,9 — 2 errors
        assert buf.error_count(seconds=3.0) == 2

    def test_mark_error_existing_sample(self):
        buf = TelemetryBuffer("/dev/sda")
        buf.append(_sample(10.0))
        buf.append(_sample(11.0))
        buf.mark_error(10.2)  # within 5s of ts=10.0
        assert buf.all_samples()[0].error_marker is True

    def test_mark_error_no_nearby_sample(self):
        buf = TelemetryBuffer("/dev/sda")
        buf.append(_sample(0.0))
        buf.mark_error(100.0)  # far away — appends new sample
        assert buf.error_count() == 1
        assert len(buf) == 2

    def test_mark_error_empty_buffer(self):
        buf = TelemetryBuffer("/dev/sda")
        buf.mark_error(5.0)
        assert len(buf) == 1
        assert buf.all_samples()[0].error_marker is True

    def test_clear(self):
        buf = TelemetryBuffer("/dev/sda")
        for i in range(5):
            buf.append(_sample(float(i)))
        buf.clear()
        assert len(buf) == 0

    def test_repr(self):
        buf = TelemetryBuffer("/dev/sda")
        r = repr(buf)
        assert "/dev/sda" in r
        assert "0/" in r

    def test_averages_with_window(self):
        buf = TelemetryBuffer("/dev/sda")
        for i in range(20):
            buf.append(_sample(float(i), read_mbps=float(i)))
        # cutoff = 19.0 - 5.0 = 14.0; samples ts 14..19 (6 items), avg = (14+15+16+17+18+19)/6 = 16.5
        avg = buf.averages(seconds=5.0)
        assert avg["read_mbps"] == pytest.approx(16.5)

    def test_cycle_delta_prefers_193(self):
        buf = TelemetryBuffer("/dev/sda")
        base = time.time()
        buf.append_cycle_counter(base - 10, 193, 100)
        buf.append_cycle_counter(base, 193, 120)
        # 4 also exists, but 193 is preferred.
        buf.append_cycle_counter(base - 10, 4, 50)
        buf.append_cycle_counter(base, 4, 80)
        d = buf.cycle_delta(hours=24)
        assert d["attr_id"] == 193
        assert d["delta"] == 20

    def test_cycle_delta_fallback_to_4(self):
        buf = TelemetryBuffer("/dev/sdb")
        base = time.time()
        buf.append_cycle_counter(base - 10, 4, 200)
        buf.append_cycle_counter(base, 4, 210)
        d = buf.cycle_delta(hours=24)
        assert d["attr_id"] == 4
        assert d["delta"] == 10

    def test_cycle_delta_handles_no_data(self):
        buf = TelemetryBuffer("/dev/sdc")
        d = buf.cycle_delta(hours=24)
        assert d["delta"] == 0
        assert d["attr_id"] is None


class TestTelemetryStore:
    def test_get_or_create(self):
        store = TelemetryStore()
        buf1 = store.get_or_create("/dev/sda")
        buf2 = store.get_or_create("/dev/sda")
        assert buf1 is buf2

    def test_different_devices(self):
        store = TelemetryStore()
        buf_a = store.get_or_create("/dev/sda")
        buf_b = store.get_or_create("/dev/sdb")
        assert buf_a is not buf_b

    def test_get_returns_none_for_unknown(self):
        store = TelemetryStore()
        assert store.get("/dev/nonexistent") is None

    def test_get_returns_existing(self):
        store = TelemetryStore()
        store.get_or_create("/dev/sda")
        assert store.get("/dev/sda") is not None

    def test_all_devices(self):
        store = TelemetryStore()
        store.get_or_create("/dev/sda")
        store.get_or_create("/dev/sdb")
        devs = store.all_devices()
        assert "/dev/sda" in devs
        assert "/dev/sdb" in devs

    def test_remove(self):
        store = TelemetryStore()
        store.get_or_create("/dev/sda")
        store.remove("/dev/sda")
        assert store.get("/dev/sda") is None

    def test_remove_nonexistent_noop(self):
        store = TelemetryStore()
        store.remove("/dev/nonexistent")  # should not raise

    def test_clear_all(self):
        store = TelemetryStore()
        store.get_or_create("/dev/sda")
        store.get_or_create("/dev/sdb")
        store.clear_all()
        assert store.all_devices() == []

    def test_max_minutes_propagated(self):
        store = TelemetryStore(max_minutes=5)
        buf = store.get_or_create("/dev/sda")
        # 5 min * 60s / 2s poll = 150 samples
        assert buf.capacity == 150
