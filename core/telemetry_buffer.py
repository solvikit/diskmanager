"""core/telemetry_buffer.py — In-memory ring buffer for disk telemetry.

Stores up to `max_minutes` minutes of per-device telemetry samples.
Thread-safe (uses threading.Lock — no Qt dependency).

Sample structure (TelemetrySample dataclass):
  - timestamp: float (monotonic)
  - read_mbps, write_mbps: float
  - read_iops, write_iops: float
  - util_pct: float          (0-100)
  - temperature_c: Optional[float]
  - error_marker: bool       (True if a fault event coincides with this sample)

Usage:
  buf = TelemetryBuffer(device_path="/dev/sda", max_minutes=30)
  buf.append(sample)
  recent = buf.last_n(60)          # last 60 samples
  window = buf.window_seconds(300) # last 5 minutes
"""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, List, Optional


@dataclass
class TelemetrySample:
    """Single telemetry measurement for one device."""
    timestamp: float          # time.monotonic()
    read_mbps: float = 0.0
    write_mbps: float = 0.0
    read_iops: float = 0.0
    write_iops: float = 0.0
    util_pct: float = 0.0
    temperature_c: Optional[float] = None
    error_marker: bool = False   # True if a fault event was recorded at this time


@dataclass
class CycleCounterSample:
    """SMART cycle-counter sample used for wear alerts (attr 193 / 4)."""
    timestamp: float
    attr_id: int
    value: int


class TelemetryBuffer:
    """Fixed-capacity ring buffer for one device's telemetry.

    Capacity is expressed in minutes; at a 2-second poll interval that is
    ``max_minutes * 30`` samples.  The buffer never grows beyond this limit —
    oldest samples are silently dropped.
    """

    DEFAULT_POLL_INTERVAL_S = 2.0

    def __init__(
        self,
        device_path: str,
        *,
        max_minutes: int = 30,
        poll_interval_s: float = DEFAULT_POLL_INTERVAL_S,
        history_store=None,  # Optional HistoryStore for persistent storage
    ):
        self.device_path = device_path
        self._max_samples = int(max_minutes * 60 / max(poll_interval_s, 0.1))
        self._buf: Deque[TelemetrySample] = deque(maxlen=self._max_samples)
        # Keep enough SMART cycle history for >=24h checks at sparse polling.
        self._cycle_buf: Deque[CycleCounterSample] = deque(maxlen=2048)
        self._lock = threading.Lock()
        self._history_store = history_store  # Store reference for persistent storage

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def append(self, sample: TelemetrySample) -> None:
        """Append a sample; oldest is dropped automatically when full.
        
        Also persists to HistoryStore if available.
        """
        with self._lock:
            self._buf.append(sample)
        
        # Persist to HistoryStore if available
        if self._history_store:
            self._history_store.append_telemetry_sample(self.device_path, sample)

    def mark_error(self, timestamp: float) -> None:
        """Mark the sample closest to *timestamp* as an error marker.

        If no sample is within 5 seconds, appends a zero-value error sample.
        """
        with self._lock:
            if not self._buf:
                self._buf.append(TelemetrySample(timestamp=timestamp, error_marker=True))
                return
            closest = min(self._buf, key=lambda s: abs(s.timestamp - timestamp))
            if abs(closest.timestamp - timestamp) <= 5.0:
                # Replace in-place (deque items are mutable dataclasses)
                closest.error_marker = True
            else:
                self._buf.append(TelemetrySample(timestamp=timestamp, error_marker=True))

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()
            self._cycle_buf.clear()

    def append_cycle_counter(self, timestamp: float, attr_id: int, value: int) -> None:
        """Append SMART cycle counter sample (attr 193 or 4)."""
        with self._lock:
            self._cycle_buf.append(
                CycleCounterSample(timestamp=timestamp, attr_id=int(attr_id), value=int(value))
            )

    # ------------------------------------------------------------------
    # Read (returns copies to avoid race conditions)
    # ------------------------------------------------------------------

    def all_samples(self) -> List[TelemetrySample]:
        """Return all samples in chronological order."""
        with self._lock:
            return list(self._buf)

    def last_n(self, n: int) -> List[TelemetrySample]:
        """Return the last *n* samples (or fewer if buffer is smaller)."""
        with self._lock:
            buf = list(self._buf)
        return buf[-n:] if n < len(buf) else buf

    def window_seconds(self, seconds: float) -> List[TelemetrySample]:
        """Return samples from the last *seconds* seconds."""
        with self._lock:
            buf = list(self._buf)
        if not buf:
            return []
        cutoff = buf[-1].timestamp - seconds
        return [s for s in buf if s.timestamp >= cutoff]

    # ------------------------------------------------------------------
    # Aggregates
    # ------------------------------------------------------------------

    def averages(self, seconds: Optional[float] = None) -> dict:
        """Return average metrics over the last *seconds* (or all samples).

        Returns dict with keys: read_mbps, write_mbps, read_iops, write_iops,
        util_pct, temperature_c (None if no temp data), sample_count.
        """
        samples = self.window_seconds(seconds) if seconds else self.all_samples()
        if not samples:
            return {
                "read_mbps": 0.0, "write_mbps": 0.0,
                "read_iops": 0.0, "write_iops": 0.0,
                "util_pct": 0.0, "temperature_c": None,
                "sample_count": 0,
            }
        n = len(samples)
        temps = [s.temperature_c for s in samples if s.temperature_c is not None]
        return {
            "read_mbps":    sum(s.read_mbps  for s in samples) / n,
            "write_mbps":   sum(s.write_mbps for s in samples) / n,
            "read_iops":    sum(s.read_iops  for s in samples) / n,
            "write_iops":   sum(s.write_iops for s in samples) / n,
            "util_pct":     sum(s.util_pct   for s in samples) / n,
            "temperature_c": sum(temps) / len(temps) if temps else None,
            "sample_count": n,
        }

    def peak(self, seconds: Optional[float] = None) -> dict:
        """Return peak (max) values over the window."""
        samples = self.window_seconds(seconds) if seconds else self.all_samples()
        if not samples:
            return {
                "read_mbps": 0.0, "write_mbps": 0.0,
                "read_iops": 0.0, "write_iops": 0.0,
                "util_pct": 0.0, "temperature_c": None,
            }
        temps = [s.temperature_c for s in samples if s.temperature_c is not None]
        return {
            "read_mbps":    max(s.read_mbps  for s in samples),
            "write_mbps":   max(s.write_mbps for s in samples),
            "read_iops":    max(s.read_iops  for s in samples),
            "write_iops":   max(s.write_iops for s in samples),
            "util_pct":     max(s.util_pct   for s in samples),
            "temperature_c": max(temps) if temps else None,
        }

    def error_count(self, seconds: Optional[float] = None) -> int:
        """Count samples with error_marker=True in the window."""
        samples = self.window_seconds(seconds) if seconds else self.all_samples()
        return sum(1 for s in samples if s.error_marker)

    def cycle_delta(self, *, hours: float = 24.0, preferred_attr: tuple[int, ...] = (193, 4)) -> dict:
        """Return cycle counter delta for the selected time window.

        Chooses first available attr from *preferred_attr* with >=2 samples.
        """
        with self._lock:
            samples = list(self._cycle_buf)
        if not samples:
            return {"attr_id": None, "delta": 0, "samples": 0}

        latest_ts = samples[-1].timestamp
        cutoff = latest_ts - (hours * 3600.0)
        window = [s for s in samples if s.timestamp >= cutoff]
        if not window:
            return {"attr_id": None, "delta": 0, "samples": 0}

        grouped: dict[int, list[CycleCounterSample]] = {}
        for s in window:
            grouped.setdefault(s.attr_id, []).append(s)

        selected_attr = None
        selected_list: list[CycleCounterSample] = []
        for attr_id in preferred_attr:
            lst = grouped.get(attr_id, [])
            if len(lst) >= 2:
                selected_attr = attr_id
                selected_list = lst
                break

        if selected_attr is None:
            # Fallback: any attr with at least 2 points.
            for attr_id, lst in grouped.items():
                if len(lst) >= 2:
                    selected_attr = attr_id
                    selected_list = lst
                    break

        if selected_attr is None:
            return {"attr_id": None, "delta": 0, "samples": 0}

        start_val = selected_list[0].value
        end_val = selected_list[-1].value
        delta = max(0, end_val - start_val)
        return {
            "attr_id": selected_attr,
            "delta": delta,
            "samples": len(selected_list),
            "start": start_val,
            "end": end_val,
            "hours": hours,
        }

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def capacity(self) -> int:
        return self._max_samples

    @property
    def size(self) -> int:
        with self._lock:
            return len(self._buf)

    def __len__(self) -> int:
        return self.size

    def __repr__(self) -> str:
        return (
            f"TelemetryBuffer(device={self.device_path!r}, "
            f"size={self.size}/{self._max_samples})"
        )


class TelemetryStore:
    """Registry of per-device TelemetryBuffers.

    Used by TelemetryView and TelemetryMonitor to share a single buffer
    per device across the application lifetime.
    """

    def __init__(self, *, max_minutes: int = 30):
        self._max_minutes = max_minutes
        self._buffers: dict[str, TelemetryBuffer] = {}
        self._lock = threading.Lock()

    def get_or_create(self, device_path: str, history_store=None) -> TelemetryBuffer:
        with self._lock:
            if device_path not in self._buffers:
                self._buffers[device_path] = TelemetryBuffer(
                    device_path, 
                    max_minutes=self._max_minutes,
                    history_store=history_store
                )
            return self._buffers[device_path]

    def get(self, device_path: str) -> Optional[TelemetryBuffer]:
        with self._lock:
            return self._buffers.get(device_path)

    def all_devices(self) -> List[str]:
        with self._lock:
            return list(self._buffers.keys())

    def remove(self, device_path: str) -> None:
        with self._lock:
            self._buffers.pop(device_path, None)

    def clear_all(self) -> None:
        with self._lock:
            self._buffers.clear()
