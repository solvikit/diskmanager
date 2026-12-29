"""Background SMART monitoring using QThread.

Periodically polls SMART data without blocking GUI.
Emits Qt signals on updates/errors.
"""

from __future__ import annotations

import configparser
import json
import logging
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import QThread, pyqtSignal, QTimer, QMutex, QMutexLocker

from core.app_config import _CONFIG_PATH
from core.mounts import disk_volumes, is_empty_slot
from core.smart_parser import read_smart, should_use_helper_first
from core.disk_device import DiskDevice
from core.smart_thresholds import SmartThresholds
from core.audit_logger import audit

logger = logging.getLogger(__name__)

# Minimum wall-clock gap between the end of one poll cycle and the
# start of the next, even when a user-queued refresh
# (_refresh_requested) is pending.  Protects drives from a smartctl
# hammering loop when F5 is held down.
_MIN_CYCLE_S = 5.0


class SmartMonitor(QThread):
    # Signals for GUI communication
    devices_discovered = pyqtSignal(list)  # List of device paths
    device_updated = pyqtSignal(str, object)  # device_path, DiskDevice
    device_unreadable = pyqtSignal(str)  # диск на месте, но опрос не удался
    error_occurred = pyqtSignal(str)  # error message
    monitoring_stopped = pyqtSignal()

    def __init__(self,
                 config_path: Optional[Path] = None,
                 thresholds: Optional[SmartThresholds] = None,
                 parent=None):
        super().__init__(parent)
        self._thresholds = thresholds or SmartThresholds()
        self._running = False
        self._refresh_requested = False
        self._last_poll_end = 0.0
        self._devices: List[str] = []
        self._mutex = QMutex()
        self._blocked_until: Dict[str, float] = {}
        self._last_health: Dict[str, str] = {}
        
        # Load configuration
        self._config = configparser.ConfigParser()
        if config_path and config_path.exists():
            self._config.read(config_path)
        else:
            # Fallback to default config
            self._config.read(_CONFIG_PATH)
        
        self._interval = self._config.getint("monitoring", "interval_seconds", fallback=300)
        self._smartctl_timeout = self._config.getint("monitoring", "smartctl_timeout", fallback=12)
        self._blocked_cooldown = self._config.getint("monitoring", "blocked_cooldown_seconds", fallback=300)
        self._d_check_interval = self._config.getfloat("monitoring", "d_check_interval_seconds", fallback=0.2)

    def set_interval(self, seconds: int):
        """Update polling interval."""
        with QMutexLocker(self._mutex):
            self._interval = seconds

    def request_refresh(self):
        """Ask the monitor loop to repoll all devices now (UI 'F5').

        Wakes the interruptible sleep once the minimum gap
        (_MIN_CYCLE_S, counted from the end of the last poll) has
        elapsed.  Safe to call when not running — the flag is consumed
        by the next cycle start.  The flag is boolean, so a burst of
        presses collapses into one pending request.
        """
        with QMutexLocker(self._mutex):
            self._refresh_requested = True

    def set_devices(self, devices: List[str]):
        """Set list of devices to monitor."""
        with QMutexLocker(self._mutex):
            self._devices = devices.copy()
            logger.info("Monitor devices set to: %s", self._devices)

    def start_monitoring(self):
        """Start background monitoring."""
        if not self.isRunning():
            self._running = True
            self.start()
            logger.info("SMART monitoring started")

    def stop_monitoring(self):
        """Stop background monitoring gracefully without terminate()."""
        with QMutexLocker(self._mutex):
            self._running = False
        if self.isRunning():
            self.wait(5000)
        logger.info("SMART monitoring stopped")

    def _sleep_interruptible(self, seconds: float):
        """Sleep in short chunks so stop_monitoring() reacts quickly."""
        remaining_ms = max(0, int(seconds * 1000))
        step_ms = 100
        while remaining_ms > 0:
            if not self._running:
                break
            with QMutexLocker(self._mutex):
                # A queued refresh wakes the sleep only once the
                # minimum cycle interval has elapsed — the request is
                # never dropped, just deferred.
                if (self._refresh_requested
                        and time.monotonic() - self._last_poll_end
                        >= _MIN_CYCLE_S):
                    break
            current_step = min(step_ms, remaining_ms)
            self.msleep(current_step)
            remaining_ms -= current_step

    @staticmethod
    def _is_present(device: str) -> bool:
        return Path(device).exists() and not is_empty_slot(device)

    def _discover_devices(self) -> List[str]:
        """Discover available block devices."""
        devices_set = set()
        try:
            # Scan /sys/block for disks (skip partitions, loops, etc.)
            sys_block = Path("/sys/block")
            for item in sys_block.iterdir():
                if item.is_dir() and not item.name.startswith(("loop", "ram", "dm-")):
                    # Check if it's a disk (not a partition)
                    device_path = f"/dev/{item.name}"
                    if self._is_present(device_path):
                        devices_set.add(device_path)
            # Also check for NVMe namespaces
            nvme_base = Path("/sys/class/nvme")
            if nvme_base.exists():
                for nvme in nvme_base.iterdir():
                    if nvme.is_dir() and nvme.name.startswith("nvme"):
                        for ns in nvme.glob("nvme*"):
                            if ns.is_dir():
                                device_path = f"/dev/{ns.name}"
                                if Path(device_path).exists():
                                    devices_set.add(device_path)
            devices = sorted(devices_set)
            logger.info("Discovered devices: %s", devices)
        except Exception as exc:
            logger.error("Failed to discover devices", exc_info=exc)
            return []
        return devices

    @staticmethod
    def _text_has_permission_error(text: str) -> bool:
        s = (text or "").lower()
        markers = (
            "permission denied",
            "operation not permitted",
            "insufficient permissions",
            "you must specify",
            "smartctl open device",
            "nvme_ioctl_admin_cmd: permission denied",
        )
        return any(m in s for m in markers)

    def _json_has_permission_error(self, data: Dict[str, Any]) -> bool:
        try:
            messages = data.get("smartctl", {}).get("messages", [])
            for msg in messages:
                text = msg.get("string", "") if isinstance(msg, dict) else str(msg)
                if self._text_has_permission_error(text):
                    return True
        except Exception:
            return False
        return False

    @staticmethod
    def _needs_parser_probe(data: Dict[str, Any]) -> bool:
        """Heuristic: payload lacks useful SMART blocks, try smart_parser auto-probing."""
        if not isinstance(data, dict):
            return True
        if "nvme_smart_health_information_log" in data:
            return False
        table = data.get("ata_smart_attributes", {}).get("table", [])
        if isinstance(table, list) and len(table) > 0:
            return False
        return True

    def _poll_device(self, device: str) -> Optional[DiskDevice]:
        """Poll single device SMART data."""
        now = time.time()
        blocked_until = self._blocked_until.get(device)
        if blocked_until and blocked_until > now:
            logger.warning("Device %s is in cooldown after D-state until %.0f", device, blocked_until)
            self.error_occurred.emit(f"Device {device} in cooldown after D-state")
            audit.smart_read(device, result="cooldown",
                             data={"reason": "d_state_cooldown"})
            return None

        try:
            raw_smart, was_blocked = self._run_smartctl_with_d_check(device)
            if was_blocked:
                self._blocked_until[device] = time.time() + self._blocked_cooldown
                msg = f"Device {device} blocked (D-state), skipping until {self._blocked_until[device]:.0f}"
                logger.warning(msg)
                self.error_occurred.emit(msg)
                audit.smart_read(device, result="blocked",
                                 data={"reason": "d_state"})
                return None

            if not raw_smart or (isinstance(raw_smart, dict) and "error" in raw_smart):
                err_msg = "Unknown error"
                if isinstance(raw_smart, dict):
                    err_msg = raw_smart.get("error", err_msg)
                logger.warning("Failed to read SMART from %s: %s", device, err_msg)
                self.error_occurred.emit(f"SMART read failed for {device}: {err_msg}")
                audit.smart_read(device, result="error",
                                 data={"error": err_msg})
                return None

            if raw_smart.get("smart_support_unavailable"):
                logger.debug("No SMART from %s, answer fields: %s", device, sorted(raw_smart))

            raw_smart["_volumes"] = disk_volumes(device)

            # Create DiskDevice with thresholds
            disk_device = DiskDevice(raw_smart, thresholds=self._thresholds)
            health = disk_device.get_health_status()
            logger.debug("Polled %s: %s", device, health)
            audit.smart_read(device, result="success",
                             data={"health": health},
                             level=logging.DEBUG)

            # Detect state transition
            prev_health = self._last_health.get(device)
            if prev_health and prev_health != health:
                audit.device_state_changed(device, old=prev_health, new=health)
            self._last_health[device] = health

            return disk_device

        except Exception as exc:
            logger.error("Exception polling device %s", device, exc_info=exc)
            self.error_occurred.emit(f"Exception polling {device}: {exc}")
            audit.error("smart_read", device, message=str(exc), exc=exc)
            return None

    def _run_smartctl_with_d_check(self, device: str) -> Tuple[Optional[Dict[str, Any]], bool]:
        """Run smartctl with D-state detection. Returns (data, was_blocked)."""
        if should_use_helper_first(device):
            # In helper-primary mode, GUI must not access /dev/* via direct smartctl.
            data = read_smart(device, timeout=self._smartctl_timeout, logger_in=logger)
            return data, False

        cmd = ["smartctl", "-a", "-j", device]
        try:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        except Exception as exc:
            logger.error("Failed to start smartctl for %s", device, exc_info=exc)
            return {"error": str(exc)}, False

        # stdout/stderr вычитываем в фоне: если smartctl выдаст больше
        # размера PIPE (64КБ), он заблокируется на записи и мы получим
        # ложный таймаут.
        out_parts: list[str] = []
        err_parts: list[str] = []

        def _drain(stream, buf):
            try:
                for chunk in iter(stream.read, ""):
                    buf.append(chunk)
            except Exception:
                pass

        t_out = threading.Thread(
            target=_drain, args=(proc.stdout, out_parts), daemon=True)
        t_err = threading.Thread(
            target=_drain, args=(proc.stderr, err_parts), daemon=True)
        t_out.start()
        t_err.start()

        deadline = time.time() + self._smartctl_timeout
        saw_d_state = False

        while time.time() < deadline:
            ret = proc.poll()
            if ret is not None:
                break

            state = self._read_proc_state(proc.pid)
            if state == "D":
                saw_d_state = True
                logger.warning("Detected D-state for smartctl pid %s on %s", proc.pid, device)
                try:
                    proc.kill()
                except Exception as _exc:
                    logger.debug("_run_smartctl_with_d_check: %s", _exc)
                break

            time.sleep(self._d_check_interval)

        if proc.poll() is None and not saw_d_state:
            # Timeout
            logger.warning("smartctl timeout for %s", device)
            try:
                proc.kill()
                proc.wait(timeout=1)  # не оставляем zombie
            except Exception as _exc:
                logger.debug("_run_smartctl_with_d_check: %s", _exc)
            saw_d_state = False
            return {"error": "smartctl timeout"}, False

        if saw_d_state:
            try:
                proc.wait(timeout=1)
            except Exception as _exc:
                logger.debug("_run_smartctl_with_d_check: %s", _exc)
            return None, True

        # Пайпы уже вычитаны фоновыми тредами — забираем буферы.
        t_out.join(timeout=1)
        t_err.join(timeout=1)
        stdout = "".join(out_parts)
        stderr = "".join(err_parts)

        try:
            data = json.loads(stdout)
        except Exception as exc:
            if self._text_has_permission_error(stderr):
                data = read_smart(device, timeout=self._smartctl_timeout, logger_in=logger)
                return data, False
            logger.error("Failed to parse smartctl JSON for %s", device, exc_info=exc)
            return {"error": stderr.strip() or str(exc)}, False

        # smartctl can return non-zero bitmask while still providing valid JSON payload.
        # Delegate all non-zero cases to read_smart() for unified helper-fallback behavior.
        if proc.returncode not in (0, 2):
            delegated = read_smart(device, timeout=self._smartctl_timeout, logger_in=logger)
            if isinstance(delegated, dict) and "error" not in delegated:
                return delegated, False
            if isinstance(delegated, dict) and "error" in delegated:
                return delegated, False
            # Fallback to parsed payload only if delegated result is malformed.
            logger.warning("smartctl returned non-zero for %s: %s", device, proc.returncode)
            return data, False

        # If JSON explicitly reports permission issues, use read_smart helper path.
        if self._json_has_permission_error(data):
            delegated = read_smart(device, timeout=self._smartctl_timeout, logger_in=logger)
            if isinstance(delegated, dict) and "error" not in delegated:
                return delegated, False
            if isinstance(delegated, dict) and "error" in delegated:
                return delegated, False
        # For sparse payloads (common on SATA behind SCSI path), run parser auto-probe.
        if self._needs_parser_probe(data):
            delegated = read_smart(device, timeout=self._smartctl_timeout, logger_in=logger)
            if isinstance(delegated, dict) and "error" not in delegated:
                return delegated, False
            if isinstance(delegated, dict) and "error" in delegated:
                return delegated, False
        return data, False

    @staticmethod
    def _read_proc_state(pid: int) -> Optional[str]:
        stat_path = Path(f"/proc/{pid}/stat")
        try:
            content = stat_path.read_text()
            parts = content.split()
            if len(parts) > 2:
                return parts[2]
        except Exception:
            return None
        return None

    def run(self):
        """Main monitoring loop."""
        logger.info("SmartMonitor thread started")

        # Discover devices on first run
        devices = self._discover_devices()
        self.devices_discovered.emit(devices)
        with QMutexLocker(self._mutex):
            self._devices = devices

        while self._running:
            with QMutexLocker(self._mutex):
                self._refresh_requested = False
            start_time = time.time()

            # Poll all devices
            with QMutexLocker(self._mutex):
                # Отключённый USB-диск выбывает; вернётся по событию udev «add»
                self._devices = [d for d in self._devices if Path(d).exists()]
                # Пустое гнездо остаётся в списке: карту могли тут же вернуть
                current_devices = [d for d in self._devices if not is_empty_slot(d)]

            # Параллельный опрос: один уснувший/таймаутящий USB-диск не
            # должен задерживать остальные NVMe/SATA на весь цикл.
            if current_devices:
                with ThreadPoolExecutor(
                        max_workers=min(4, len(current_devices))) as ex:
                    futures = {ex.submit(self._poll_device, d): d
                               for d in current_devices}
                    for fut in as_completed(futures):
                        if not self._running:
                            for f in futures:
                                f.cancel()
                            break
                        device = futures[fut]
                        try:
                            disk_device = fut.result()
                        except Exception as exc:
                            logger.error("Poll future failed for %s",
                                         device, exc_info=exc)
                            disk_device = None
                        # Диск могли отключить, пока шло чтение
                        if not self._is_present(device):
                            continue
                        if disk_device:
                            self.device_updated.emit(device, disk_device)
                        else:
                            self.device_unreadable.emit(device)

            with QMutexLocker(self._mutex):
                self._last_poll_end = time.monotonic()

            # Sleep until next interval, accounting for polling time
            elapsed = time.time() - start_time
            sleep_time = max(0, self._interval - elapsed)
            if sleep_time > 0 and self._running:
                self._sleep_interruptible(sleep_time)

        logger.info("SmartMonitor thread finished")
        self.monitoring_stopped.emit()
