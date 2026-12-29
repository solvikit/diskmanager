"""Hardware monitoring module: udev hotplug listener + Hardware Fallback Mode.

Responsibilities:
- Listen for udev block device add/remove/change events (QThread, no shell=True)
- On 'add': emit device_added signal so SmartMonitor can poll the new device
- On 'remove': emit device_removed signal
- Hardware Fallback Mode: when smartctl times out or fails, collect:
    * kernel log errors (dmesg / journalctl -k)
    * sysfs device state (/sys/block/<dev>/device/state)
    * SATA link speed (/sys/class/ata_link/*)
    * NVMe PCIe link degradation (lspci)
    * bypass-layer probe (sg_inq / nvme id-ctrl)
  and emit hardware_fault_detected(dict) with a structured report.

Signals:
    device_added(str)            -- new block device path
    device_removed(str)          -- removed block device path
    device_changed(str)          -- changed block device path
    hardware_fault_detected(dict) -- structured fault report
    listener_error(str)          -- non-fatal listener error message
"""

from __future__ import annotations

import logging
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.i18n import _
from core.mounts import is_empty_slot

logger = logging.getLogger(__name__)

# Kernel log patterns that indicate hardware-level I/O faults
_KERNEL_FAULT_RE = re.compile(
    r"(I/O error|COMRESET failed|failed command|DRDY ERR"
    r"|link is slow to respond|resetting link"
    r"|hard resetting link|exception Emask"
    r"|error: { UNC }|ata\d+\.\d+: failed to IDENTIFY"
    r"|nvme.*: I/O \d+ QID \d+ timeout"
    r"|blk_update_request: I/O error)",
    re.IGNORECASE,
)

# PCIe link width/speed degradation patterns from lspci -vvv
_LNKSTA_RE = re.compile(r"LnkSta:\s+Speed\s+([\w./]+),\s+Width\s+x(\d+)", re.IGNORECASE)
_LNKCAP_RE = re.compile(r"LnkCap:.*?Speed\s+([\w./]+),\s+Width\s+x(\d+)", re.IGNORECASE)

_CMD_TIMEOUT = 5  # seconds for all subprocess calls in fallback mode


@dataclass
class HardwareFaultReport:
    device: str
    timestamp: float = field(default_factory=time.time)
    kernel_errors: List[str] = field(default_factory=list)
    sysfs_state: Optional[str] = None
    sata_link_speed: Optional[str] = None
    pcie_lnkcap: Optional[str] = None
    pcie_lnksta: Optional[str] = None
    pcie_degraded: bool = False
    bypass_probe: Optional[str] = None
    hw_logs: Optional[str] = None
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "device": self.device,
            "timestamp": self.timestamp,
            "kernel_errors": self.kernel_errors,
            "sysfs_state": self.sysfs_state,
            "sata_link_speed": self.sata_link_speed,
            "pcie_lnkcap": self.pcie_lnkcap,
            "pcie_lnksta": self.pcie_lnksta,
            "pcie_degraded": self.pcie_degraded,
            "bypass_probe": self.bypass_probe,
            "hw_logs": self.hw_logs,
            "summary": self.summary,
        }


def _run(cmd: List[str], timeout: int = _CMD_TIMEOUT) -> str:
    """Run a command safely (no shell=True). Return stdout or '' on error."""
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        return proc.stdout or ""
    except FileNotFoundError:
        logger.debug("Command not found: %s", cmd[0])
        return ""
    except subprocess.TimeoutExpired:
        logger.debug("Command timed out: %s", cmd)
        return ""
    except Exception as exc:
        logger.debug("Command error %s: %s", cmd, exc)
        return ""


# ---------------------------------------------------------------------------
# Hardware Fallback Mode — individual collectors
# ---------------------------------------------------------------------------

def collect_kernel_errors(device: str, lines: int = 100) -> List[str]:
    """Read recent kernel log and return lines matching fault patterns."""
    dev_name = Path(device).name  # e.g. sda, nvme0
    output = _run(["journalctl", "-k", "-n", str(lines), "--no-pager", "-o", "short"])
    if not output:
        output = _run(["dmesg", "--notime"])

    matched = []
    for line in output.splitlines():
        if _KERNEL_FAULT_RE.search(line) and dev_name in line:
            matched.append(line.strip())
    # Also include lines without device name if they match fault patterns
    if not matched:
        for line in output.splitlines():
            if _KERNEL_FAULT_RE.search(line):
                matched.append(line.strip())
    return matched[:20]  # cap at 20 lines


def collect_sysfs_state(device: str) -> Optional[str]:
    """Read /sys/block/<dev>/device/state."""
    dev_name = Path(device).name
    state_path = Path(f"/sys/block/{dev_name}/device/state")
    try:
        return state_path.read_text().strip()
    except Exception:
        return None


def collect_sata_link_speed(device: str) -> Optional[str]:
    """Find SATA link speed for device via /sys/class/ata_link."""
    dev_name = Path(device).name
    # Map sda -> ata port via /sys/block/sda/device/../../ata_link
    ata_link_base = Path("/sys/class/ata_link")
    if not ata_link_base.exists():
        return None
    # Try to find the ata_link associated with this device
    block_dev = Path(f"/sys/block/{dev_name}")
    if block_dev.exists():
        try:
            resolved = block_dev.resolve()
            # Walk up to find ata_link
            for parent in resolved.parents:
                for link_dir in parent.glob("ata_link/link*"):
                    spd_file = link_dir / "sata_spd"
                    if spd_file.exists():
                        return spd_file.read_text().strip()
        except Exception as _exc:
            logger.debug("collect_sata_link_speed: %s", _exc)
    # Fallback: read all ata_link speeds
    speeds = []
    try:
        for link_dir in ata_link_base.iterdir():
            spd_file = link_dir / "sata_spd"
            if spd_file.exists():
                spd = spd_file.read_text().strip()
                if spd:
                    speeds.append(f"{link_dir.name}:{spd}")
    except Exception as _exc:
        logger.debug("collect_sata_link_speed: %s", _exc)
    return ", ".join(speeds) if speeds else None


def collect_pcie_link(device: str) -> tuple[Optional[str], Optional[str], bool]:
    """Return (lnkcap, lnksta, degraded) for NVMe device via lspci."""
    dev_name = Path(device).name
    if not dev_name.startswith("nvme"):
        return None, None, False

    # Find PCI BDF for this NVMe device
    bdf = _find_nvme_bdf(dev_name)
    if not bdf:
        return None, None, False

    output = _run(["lspci", "-s", bdf, "-vvv"])
    if not output:
        return None, None, False

    cap_m = _LNKCAP_RE.search(output)
    sta_m = _LNKSTA_RE.search(output)
    lnkcap = cap_m.group(0).strip() if cap_m else None
    lnksta = sta_m.group(0).strip() if sta_m else None

    degraded = False
    if cap_m and sta_m:
        cap_width = int(cap_m.group(2))
        sta_width = int(sta_m.group(2))
        if sta_width < cap_width:
            degraded = True
            logger.warning("NVMe %s PCIe link degraded: cap x%d -> sta x%d", device, cap_width, sta_width)

    return lnkcap, lnksta, degraded


def _find_nvme_bdf(dev_name: str) -> Optional[str]:
    """Find PCI BDF (bus:device.function) for an NVMe device."""
    # /sys/class/nvme/nvme0 -> ../../devices/pci.../0000:XX:YY.Z/nvme/nvme0
    nvme_path = Path(f"/sys/class/nvme/{dev_name}")
    if not nvme_path.exists():
        # Try nvme0n1 -> nvme0
        base = re.match(r"(nvme\d+)", dev_name)
        if base:
            nvme_path = Path(f"/sys/class/nvme/{base.group(1)}")
    if not nvme_path.exists():
        return None
    try:
        resolved = nvme_path.resolve()
        for part in reversed(resolved.parts):
            # PCI BDF pattern: 0000:XX:YY.Z
            if re.match(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f]", part, re.IGNORECASE):
                return part
    except Exception as _exc:
        logger.debug("_find_nvme_bdf: %s", _exc)
    return None


    return None


def collect_bypass_probe(device: str) -> Optional[str]:
    """Probe device bypassing block layer. Returns first line of output or None."""
    dev_name = Path(device).name
    if dev_name.startswith("nvme"):
        output = _run(["nvme", "id-ctrl", device, "-o", "normal"])
        if output:
            return output.splitlines()[0].strip()
    else:
        output = _run(["sg_inq", device])
        if output:
            return output.splitlines()[0].strip()
    return None


def collect_low_level_logs(device: str) -> Optional[str]:
    """Collect raw logs from controller (passive diagnostics).
    Note: might fail due to lack of root privileges here.
    """
    dev_name = Path(device).name
    if dev_name.startswith("nvme"):
        # NVMe error-log in JSON (only first chunk)
        output = _run(["nvme", "error-log", device, "-o", "json"])
        if output:
            try:
                import json
                data = json.loads(output)
                # Cap output for report size
                return json.dumps(data, indent=2)[:4096]
            except Exception:
                return output[:4096]
    else:
        # SCSI logs summary
        output = _run(["sg_logs", "-a", device])
        if output:
            return output[:4096]
    return None


def run_hardware_fallback(device: str) -> HardwareFaultReport:
    """Collect all hardware diagnostics for a device and return a structured report."""
    logger.info("Hardware Fallback Mode: collecting diagnostics for %s", device)
    report = HardwareFaultReport(device=device)

    report.kernel_errors = collect_kernel_errors(device)
    report.sysfs_state = collect_sysfs_state(device)
    report.sata_link_speed = collect_sata_link_speed(device)
    report.pcie_lnkcap, report.pcie_lnksta, report.pcie_degraded = collect_pcie_link(device)
    report.bypass_probe = collect_bypass_probe(device)
    report.hw_logs = collect_low_level_logs(device)

    # Build summary
    parts = []
    if report.kernel_errors:
        parts.append(_("Ошибки ядра: {n}").format(n=len(report.kernel_errors)))
    if report.sysfs_state and report.sysfs_state not in ("running", "online"):
        parts.append(f"sysfs state: {report.sysfs_state}")
    if report.pcie_degraded:
        parts.append(_("Скорость PCIe снижена: {a} -> {b}").format(
            a=report.pcie_lnkcap, b=report.pcie_lnksta))
    if report.bypass_probe:
        parts.append(f"Bypass probe: {report.bypass_probe}")

    if parts:
        report.summary = _("Обнаружены аппаратные ошибки связи с контроллером: {t}").format(
            t="; ".join(parts))
    else:
        report.summary = _("Аппаратных ошибок не обнаружено (диагностика завершена)")

    logger.info("Hardware Fallback report for %s: %s", device, report.summary)
    return report


# ---------------------------------------------------------------------------
# DeviceListener — QThread with udev monitoring
# ---------------------------------------------------------------------------

class DeviceListener(QThread):
    """Listens for udev block device events and emits Qt signals.

    Falls back to polling /sys/block if pyudev is unavailable.
    """

    device_added = pyqtSignal(str)       # new device path
    device_removed = pyqtSignal(str)     # removed device path
    device_changed = pyqtSignal(str)     # changed device path
    hardware_fault_detected = pyqtSignal(dict)  # HardwareFaultReport.to_dict()
    listener_error = pyqtSignal(str)     # non-fatal error message

    def __init__(self, poll_interval: float = 2.0, parent=None):
        super().__init__(parent)
        self._running = False
        self._poll_interval = poll_interval
        self._known_devices: set[str] = set()
        self._use_udev = self._check_udev()

    @staticmethod
    def _check_udev() -> bool:
        try:
            import pyudev  # noqa: F401
            return True
        except ImportError:
            logger.info("pyudev not available, falling back to sysfs polling")
            return False

    def start_listening(self):
        if not self.isRunning():
            self._running = True
            self.start()
            logger.info("DeviceListener started (udev=%s)", self._use_udev)

    def stop_listening(self):
        self._running = False
        if self.isRunning():
            self.wait(4000)
        logger.info("DeviceListener stopped")

    def trigger_hardware_fallback(self, device: str):
        """Call from outside thread to run Hardware Fallback Mode for a device."""
        report = run_hardware_fallback(device)
        self.hardware_fault_detected.emit(report.to_dict())

    def run(self):
        if self._use_udev:
            self._run_udev()
        else:
            self._run_sysfs_poll()

    # ------------------------------------------------------------------
    # udev-based listener
    # ------------------------------------------------------------------

    def _run_udev(self):
        try:
            import pyudev
        except ImportError:
            self._run_sysfs_poll()
            return

        context = pyudev.Context()
        monitor = pyudev.Monitor.from_netlink(context)
        monitor.filter_by(subsystem="block")
        monitor.start()

        # Snapshot current devices
        self._known_devices = self._scan_sysfs()
        logger.info("DeviceListener (udev): initial devices: %s", self._known_devices)

        while self._running:
            # poll() with timeout so we can check _running
            device = monitor.poll(timeout=0.5)
            if device is None:
                continue
            dev_path = f"/dev/{device.sys_name}"
            action = device.action
            logger.info("udev event: %s %s", action, dev_path)

            if action == "add":
                if is_empty_slot(dev_path):
                    continue
                self._known_devices.add(dev_path)
                self.device_added.emit(dev_path)
            elif action == "remove":
                self._known_devices.discard(dev_path)
                self.device_removed.emit(dev_path)
            elif action == "change":
                self._on_change(dev_path)

        logger.info("DeviceListener (udev) thread finished")

    def _on_change(self, dev_path: str) -> None:
        """Карту вставили или вынули — для программы диск появился или исчез."""
        if is_empty_slot(dev_path):
            if dev_path in self._known_devices:
                self._known_devices.discard(dev_path)
                self.device_removed.emit(dev_path)
        elif (dev_path not in self._known_devices
              and dev_path in self._scan_sysfs()):
            self._known_devices.add(dev_path)
            self.device_added.emit(dev_path)
        else:
            self.device_changed.emit(dev_path)

    # ------------------------------------------------------------------
    # sysfs polling fallback
    # ------------------------------------------------------------------

    def _run_sysfs_poll(self):
        self._known_devices = self._scan_sysfs()
        logger.info("DeviceListener (sysfs poll): initial devices: %s", self._known_devices)

        while self._running:
            self._sleep_interruptible(self._poll_interval)
            if not self._running:
                break

            current = self._scan_sysfs()
            added = current - self._known_devices
            removed = self._known_devices - current

            for dev in sorted(added):
                logger.info("Device added (poll): %s", dev)
                self._known_devices.add(dev)
                self.device_added.emit(dev)

            for dev in sorted(removed):
                logger.info("Device removed (poll): %s", dev)
                self._known_devices.discard(dev)
                self.device_removed.emit(dev)

        logger.info("DeviceListener (sysfs poll) thread finished")

    @staticmethod
    def _scan_sysfs() -> set[str]:
        """Return set of current block device paths from /sys/block."""
        devices: set[str] = set()
        try:
            sys_block = Path("/sys/block")
            for item in sys_block.iterdir():
                if item.is_dir() and not item.name.startswith(("loop", "ram", "dm-", "zram")):
                    dev_path = f"/dev/{item.name}"
                    if Path(dev_path).exists() and not is_empty_slot(dev_path):
                        devices.add(dev_path)
        except Exception as exc:
            logger.debug("sysfs scan error: %s", exc)
        return devices

    def _sleep_interruptible(self, seconds: float):
        remaining_ms = max(0, int(seconds * 1000))
        step_ms = 100
        while remaining_ms > 0 and self._running:
            self.msleep(min(step_ms, remaining_ms))
            remaining_ms -= step_ms
