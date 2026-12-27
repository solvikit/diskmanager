"""core/telemetry_monitor.py — Background telemetry collection thread.

Collects telemetry data from all devices in the background, independent of UI.
Persists data to HistoryStore for long-term storage and retrospective analysis.
"""

from __future__ import annotations

import logging
import time
import threading
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from .telemetry_buffer import TelemetrySample, TelemetryStore

logger = logging.getLogger(__name__)


class TelemetryMonitor(QThread):
    """Background thread for continuous telemetry collection.
    
    Runs independently of UI, collecting telemetry data from all devices
    and persisting to HistoryStore for long-term storage.
    """
    
    # Signals for UI updates (optional)
    sample_collected = pyqtSignal(str, object)  # device, sample
    error_occurred = pyqtSignal(str, str)  # device, error message
    
    def __init__(self,
                 telemetry_store: TelemetryStore,
                 poll_interval_s: float = 2.0,
                 parent=None,
                 device_state_store=None):
        super().__init__(parent)
        self._telemetry_store = telemetry_store
        self._device_state_store = device_state_store
        self._poll_interval_s = max(1.0, min(10.0, poll_interval_s))  # 1-10 seconds
        self._running = False
        self._thread_name = f"TelemetryMonitor-{id(self)}"
        self._prev_counters: dict[str, dict] = {}
        
    def start_monitoring(self) -> None:
        """Start background telemetry collection."""
        if not self.isRunning():
            self._running = True
            self.setObjectName(self._thread_name)
            self.start()
            logger.info("TelemetryMonitor started (interval: %.1fs)", self._poll_interval_s)
    
    def stop_monitoring(self) -> None:
        """Stop background telemetry collection."""
        if self.isRunning():
            self._running = False
            self.quit()
            if not self.wait(5000):  # Wait up to 5 seconds
                logger.warning("TelemetryMonitor did not stop gracefully, terminating")
                self.terminate()
                self.wait()
            logger.info("TelemetryMonitor stopped")
    
    def run(self) -> None:
        """Main collection loop."""
        logger.info("TelemetryMonitor thread started")
        
        try:
            while self._running:
                start_time = time.time()
                
                # Collect from all known devices
                devices = self._telemetry_store.all_devices()
                if not devices:
                    # No devices yet, sleep and continue
                    self.msleep(int(self._poll_interval_s * 1000))
                    continue
                
                for device_path in devices:
                    if not self._running:
                        break
                    
                    try:
                        sample = self._collect_sample(device_path)
                        if sample:
                            # Store in buffer (which persists to HistoryStore)
                            buf = self._telemetry_store.get_or_create(device_path)
                            buf.append(sample)
                            
                            # Emit signal for UI updates
                            self.sample_collected.emit(device_path, sample)
                            
                    except Exception as e:
                        logger.debug("Failed to collect sample from %s: %s", device_path, e)
                        self.error_occurred.emit(device_path, str(e))
                
                # Calculate sleep time to maintain consistent interval
                elapsed = time.time() - start_time
                sleep_ms = max(100, int((self._poll_interval_s - elapsed) * 1000))
                self.msleep(sleep_ms)
                
        except Exception as e:
            logger.exception("TelemetryMonitor run loop failed: %s", e)
        finally:
            logger.info("TelemetryMonitor thread finished")
    
    def _collect_sample(self, device_path: str) -> Optional[TelemetrySample]:
        """Collect a single telemetry sample from device."""
        try:
            # Extract device name from path
            dev_name = device_path.split("/")[-1]
            if not dev_name:
                return None
            
            # Read /proc/diskstats
            stats = self._read_diskstats(dev_name)
            if not stats:
                return None

            now = time.time()
            prev = self._prev_counters.get(device_path)
            self._prev_counters[device_path] = stats

            read_mbps = 0.0
            write_mbps = 0.0
            read_iops = 0.0
            write_iops = 0.0
            util_pct = 0.0
            if prev:
                dt = now - float(prev["timestamp"])
                if dt > 0:
                    read_sectors = max(0, stats["read_sectors"] - prev["read_sectors"])
                    write_sectors = max(0, stats["write_sectors"] - prev["write_sectors"])
                    read_ios = max(0, stats["read_ios"] - prev["read_ios"])
                    write_ios = max(0, stats["write_ios"] - prev["write_ios"])
                    io_ticks = max(0, stats["io_ticks"] - prev["io_ticks"])
                    read_mbps = (read_sectors * 512) / (1e6 * dt)
                    write_mbps = (write_sectors * 512) / (1e6 * dt)
                    read_iops = read_ios / dt
                    write_iops = write_ios / dt
                    util_pct = min(100.0, (io_ticks / 1000.0) / dt * 100.0)

            # Read temperature from smartctl (if available)
            temp_c = self._read_temperature(device_path)

            # Create sample
            sample = TelemetrySample(
                timestamp=now,
                read_mbps=read_mbps,
                write_mbps=write_mbps,
                read_iops=read_iops,
                write_iops=write_iops,
                util_pct=util_pct,
                temperature_c=temp_c,
                error_marker=False
            )
            
            return sample
            
        except Exception as e:
            logger.debug("Error collecting sample from %s: %s", device_path, e)
            return None
    
    def _read_diskstats(self, dev_name: str) -> Optional[dict]:
        """Read disk statistics from /proc/diskstats."""
        try:
            with open("/proc/diskstats", "r", encoding="utf-8") as f:
                for line in f:
                    parts = line.strip().split()
                    if len(parts) < 14:
                        continue
                    
                    # Find our device
                    if parts[2] == dev_name:
                        # Extract relevant fields
                        # Format: major minor name read_ios read_merges read_sectors read_time
                        #                write_ios write_merges write_sectors write_time
                        #                ios_current io_total io_time_weighted
                        read_ios = int(parts[3])
                        write_ios = int(parts[7])
                        read_sectors = int(parts[5])
                        write_sectors = int(parts[9])
                        io_time = int(parts[12])  # milliseconds
                        
                        return {
                            "read_ios": read_ios,
                            "write_ios": write_ios,
                            "read_sectors": read_sectors,
                            "write_sectors": write_sectors,
                            "io_ticks": io_time,
                            "timestamp": time.time()
                        }
            
            return None
            
        except Exception as e:
            logger.debug("Failed to read diskstats for %s: %s", dev_name, e)
            return None
    
    def _read_temperature(self, device_path: str) -> Optional[float]:
        """Read device temperature from the latest DeviceSnapshot.

        The SMART access path (direct smartctl vs pkexec helper, fallback
        transports, D-state cooldowns) is owned by SmartMonitor.  Issuing a
        private `smartctl -A` here would bypass helper_only mode and hammer
        a failing device every poll interval.  The snapshot already carries
        a correctly-parsed temperature_c.
        """
        store = self._device_state_store
        if store is None:
            return None
        try:
            snap = store.device(device_path)
            if snap is None:
                return None
            return snap.temperature_c
        except Exception:
            # Temperature reading failed, but that's okay
            return None
    
    def is_monitoring(self) -> bool:
        """Check if monitoring is active."""
        return self._running and self.isRunning()


# Global instance for application-wide use
_global_monitor: Optional[TelemetryMonitor] = None
_monitor_lock = threading.Lock()


def get_global_monitor() -> Optional[TelemetryMonitor]:
    """Get the global telemetry monitor instance."""
    with _monitor_lock:
        return _global_monitor


def start_global_monitor(telemetry_store: TelemetryStore,
                        poll_interval_s: float = 2.0,
                        device_state_store=None) -> TelemetryMonitor:
    """Start the global telemetry monitor."""
    with _monitor_lock:
        global _global_monitor
        
        if _global_monitor is not None:
            _global_monitor.stop_monitoring()
        
        _global_monitor = TelemetryMonitor(
            telemetry_store, poll_interval_s, device_state_store=device_state_store
        )
        _global_monitor.start_monitoring()
        return _global_monitor


def stop_global_monitor() -> None:
    """Stop the global telemetry monitor."""
    with _monitor_lock:
        global _global_monitor
        
        if _global_monitor is not None:
            _global_monitor.stop_monitoring()
            _global_monitor = None
