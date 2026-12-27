"""DiskDevice abstraction over SMART JSON.

Depends only on core.smart_parser.normalize_smart output or raw smartctl JSON.
Provides unified getters for GUI/logic.
"""

from __future__ import annotations

import logging

from typing import Any, Dict, Optional

from .smart_parser import normalize_smart
from .smart_thresholds import SmartThresholds
from pathlib import Path

logger = logging.getLogger(__name__)


class DiskDevice:
    def __init__(self, raw_smart: Dict[str, Any], *, thresholds: Optional[SmartThresholds] = None):
        # If caller provided normalized block, use it; else compute.
        if raw_smart is None:
            self._raw = None
            self._normalized = {}
            self._type = "Unknown"
            self._thresholds = thresholds or SmartThresholds()
            return

        if "normalized" in raw_smart and "raw" in raw_smart:
            # Already normalized structure
            self._raw = raw_smart.get("raw")
            self._normalized = raw_smart.get("normalized", {})
            self._type = raw_smart.get("device_type", self._normalized.get("device_type", "Unknown"))
        else:
            self._raw = raw_smart
            normalized = normalize_smart(raw_smart)
            self._normalized = normalized.get("normalized", {})
            self._type = normalized.get("device_type", "Unknown")
        self._thresholds = thresholds or SmartThresholds()

    def get_device_type(self) -> str:
        return self._type or "Unknown"

    def get_temperature(self) -> float:
        """Всегда float для соответствия минимальному API (nan если нет данных)."""
        val = self._normalized.get("temperature_c")
        return float(val) if val is not None else float("nan")

    def get_health_status(self) -> str:
        """Status based on thresholds: red/yellow/green/unknown."""
        status = self._thresholds.get_overall_status({"normalized": self._normalized})
        mapping = {"red": "Fail", "yellow": "Warning", "green": "OK", "unknown": "Unknown"}
        return mapping.get(status, "Unknown")

    def get_overall_status_color(self) -> str:
        """Return raw color code from thresholds (red/yellow/green/unknown)."""
        return self._thresholds.get_overall_status({"normalized": self._normalized})

    def get_worst_metric(self) -> tuple:
        """Return (color, metric_key) for the metric driving the status."""
        return self._thresholds.get_worst_metric({"normalized": self._normalized})

    def counter_growth(self) -> dict:
        """Флаги роста накопительных счётчиков (см. core/crc_trend.py)."""
        return {k: v for k, v in self._normalized.items()
                if k.endswith("_growing")}

    def get_wear_percentage(self) -> Optional[float]:
        val = self._normalized.get("wear_percentage")
        return float(val) if val is not None else None

    def get_reallocated_sectors(self) -> int:
        val = self._normalized.get("reallocated_sectors")
        try:
            return int(val) if val is not None else 0
        except Exception:
            return 0

    def get_spin_up_time(self) -> Optional[int]:
        val = self._normalized.get("spin_up_time")
        return int(val) if val is not None else None

    def get_temperature_sensors(self) -> Optional[Any]:
        return self._normalized.get("temperature_sensors")

    def get_raw(self) -> Optional[Dict[str, Any]]:
        return self._raw

    def resolve_pci_bdf(self, device_path: str) -> Optional[str]:
        """Find PCI BDF (bus:device.function) for an NVMe device."""
        import re
        dev_name = Path(device_path).name
        # Handle partition names like nvme0n1p1 -> nvme0n1 -> nvme0
        base = re.match(r"(nvme\d+)", dev_name)
        if base:
            dev_name = base.group(1)
        
        nvme_path = Path(f"/sys/class/nvme/{dev_name}")
        if not nvme_path.exists():
            return None
        try:
            resolved = nvme_path.resolve()
            # leaf → root: ближайший предок с BDF-именем — само устройство,
            # а не его родительский мост.
            for part in (resolved, *resolved.parents):
                node_name = part.name
                if re.match(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-9a-f]", node_name, re.IGNORECASE):
                    return node_name
        except Exception as _exc:
            logger.debug("resolve_pci_bdf: %s", _exc)
        return None

    def resolve_scsi_host_target(self, device_path: str) -> tuple[Optional[str], Optional[str]]:
        """Find SCSI host and target for a SATA/SAS device."""
        # Fallback for controller:ataX synthetic entries
        if device_path.startswith("controller:"):
            port = device_path.split(":", 1)[1]  # e.g. "ata8"
            if port.startswith("ata"):
                try:
                    # Search for ata8 in /sys/devices and find host inside
                    import subprocess as _sp
                    # Find the ata8 device path
                    result = _sp.run(["find", "/sys/devices", "-name", port, "-type", "d"], 
                                  capture_output=True, text=True, timeout=4)
                    if result.returncode == 0:
                        for line in result.stdout.strip().splitlines():
                            ata_path = Path(line)
                            device_path = ata_path / "device"
                            if device_path.exists():
                                # Find any host subdirectory (numbers may not match, e.g., ata8 -> host7)
                                for child in device_path.iterdir():
                                    if child.name.startswith("host") and child.is_dir():
                                        return child.name, None  # target not needed for soft-plug
                except Exception as _exc:
                    logger.debug("resolve_scsi_host_target: %s", _exc)
            return None, None

        dev_name = Path(device_path).name
        sys_path = Path(f"/sys/block/{dev_name}")
        if not sys_path.exists():
            return None, None
        
        host, target = None, None
        try:
            resolved = sys_path.resolve()
            # leaf → root: target лежит ВНУТРИ host — доходим до него раньше.
            for part in (resolved, *resolved.parents):
                name = part.name
                if name.startswith("target"):
                    target = name
                elif name.startswith("host"):
                    host = name
                    break
        except Exception as _exc:
            logger.debug("resolve_scsi_host_target: %s", _exc)
        return host, target
