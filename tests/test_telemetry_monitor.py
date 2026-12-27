"""Tests for core.telemetry_monitor."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from core.telemetry_buffer import TelemetryStore
from core.telemetry_monitor import TelemetryMonitor, start_global_monitor, stop_global_monitor


def test_collect_sample_first_point_returns_zero_rates():
    store = TelemetryStore()
    monitor = TelemetryMonitor(store, poll_interval_s=2.0)

    with patch.object(monitor, "_read_diskstats", return_value={
        "read_ios": 100,
        "write_ios": 50,
        "read_sectors": 2000,
        "write_sectors": 1000,
        "io_ticks": 500,
        "timestamp": 100.0,
    }), patch.object(monitor, "_read_temperature", return_value=35.0), patch(
        "core.telemetry_monitor.time.time", return_value=100.0
    ):
        sample = monitor._collect_sample("/dev/sda")

    assert sample is not None
    assert sample.read_mbps == 0.0
    assert sample.write_mbps == 0.0
    assert sample.read_iops == 0.0
    assert sample.write_iops == 0.0
    assert sample.util_pct == 0.0
    assert sample.temperature_c == 35.0


def test_collect_sample_second_point_computes_deltas():
    store = TelemetryStore()
    monitor = TelemetryMonitor(store, poll_interval_s=2.0)

    monitor._prev_counters["/dev/sda"] = {
        "read_ios": 100,
        "write_ios": 200,
        "read_sectors": 1000,
        "write_sectors": 2000,
        "io_ticks": 1000,
        "timestamp": 100.0,
    }

    with patch.object(monitor, "_read_diskstats", return_value={
        "read_ios": 120,
        "write_ios": 240,
        "read_sectors": 2024,
        "write_sectors": 4048,
        "io_ticks": 1500,
        "timestamp": 101.0,
    }), patch.object(monitor, "_read_temperature", return_value=None), patch(
        "core.telemetry_monitor.time.time", return_value=101.0
    ):
        sample = monitor._collect_sample("/dev/sda")

    assert sample is not None
    assert sample.read_mbps == pytest.approx(0.524288, abs=1e-9)
    assert sample.write_mbps == pytest.approx(1.048576, abs=1e-9)
    assert sample.read_iops == 20.0
    assert sample.write_iops == 40.0
    assert sample.util_pct == 50.0


def test_collect_sample_clamps_negative_counter_resets():
    store = TelemetryStore()
    monitor = TelemetryMonitor(store, poll_interval_s=2.0)
    monitor._prev_counters["/dev/sda"] = {
        "read_ios": 1000,
        "write_ios": 1000,
        "read_sectors": 10000,
        "write_sectors": 10000,
        "io_ticks": 10000,
        "timestamp": 100.0,
    }

    with patch.object(monitor, "_read_diskstats", return_value={
        "read_ios": 10,
        "write_ios": 20,
        "read_sectors": 100,
        "write_sectors": 200,
        "io_ticks": 300,
        "timestamp": 102.0,
    }), patch.object(monitor, "_read_temperature", return_value=None), patch(
        "core.telemetry_monitor.time.time", return_value=102.0
    ):
        sample = monitor._collect_sample("/dev/sda")

    assert sample is not None
    assert sample.read_mbps == 0.0
    assert sample.write_mbps == 0.0
    assert sample.read_iops == 0.0
    assert sample.write_iops == 0.0
    assert sample.util_pct == 0.0


def test_global_monitor_start_stop_uses_singleton():
    store = TelemetryStore()
    with patch.object(TelemetryMonitor, "start_monitoring") as start_mock, patch.object(
        TelemetryMonitor, "stop_monitoring"
    ) as stop_mock:
        mon = start_global_monitor(store, 2.0)
        assert isinstance(mon, TelemetryMonitor)
        start_mock.assert_called_once()
        stop_global_monitor()
        stop_mock.assert_called_once()
