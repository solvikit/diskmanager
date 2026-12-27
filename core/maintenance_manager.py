"""core/maintenance_manager.py — SSD maintenance operations (TRIM).

Provides:
  - get_trim_targets(device_path) -> list of mount points eligible for fstrim
  - TrimWorker(QThread) for async fstrim execution via pkexec helper
  - TrimResult dataclass for structured results

All privileged operations go through privileged_helper (pkexec).
No shell=True, no direct subprocess calls to fstrim.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import List, Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.mount_guard import get_mount_points, MountEntry
from core.privileged_helper import fstrim_via_helper

logger = logging.getLogger(__name__)


@dataclass
class TrimResult:
    """Result of a single fstrim operation on one mount point."""
    mountpoint: str
    ok: bool
    trimmed_bytes: int = 0
    error: str = ""
    duration_s: float = 0.0
    stdout: str = ""


@dataclass
class TrimReport:
    """Aggregated result of TRIM across all mount points of a device."""
    device: str
    results: List[TrimResult] = field(default_factory=list)
    total_trimmed_bytes: int = 0
    total_duration_s: float = 0.0

    @property
    def all_ok(self) -> bool:
        return all(r.ok for r in self.results) and len(self.results) > 0

    @property
    def partial_ok(self) -> bool:
        return any(r.ok for r in self.results) and not self.all_ok


def get_trim_targets(device_path: str) -> List[MountEntry]:
    """Return mounted partitions of *device_path* eligible for fstrim.

    Uses the existing mount_guard infrastructure (lsblk -> findmnt -> /proc/mounts).
    Only returns entries that have a real mountpoint (non-empty).
    """
    entries = get_mount_points(device_path)
    # раздел, подключённый в нескольких местах, чистим один раз
    return list({e.device: e for e in reversed(entries)
                 if e.mountpoint and e.mountpoint != "[SWAP]"}.values())[::-1]


def is_trim_supported(device_type: str) -> bool:
    """Return True if device type supports TRIM (SSD/NVMe only)."""
    if not device_type:
        return False
    dt = device_type.upper()
    return dt in ("SSD", "NVME", "SOLID STATE DEVICE", "NVME SSD")


class CallWorker(QThread):
    """Выполняет fn() в потоке и отдаёт результат (или исключение) сигналом done."""
    done = pyqtSignal(object)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.done.emit(self._fn())
        except Exception as exc:  # noqa: BLE001 — UI покажет текст ошибки
            logger.exception("CallWorker failed")
            self.done.emit(exc)


class TrimWorker(QThread):
    """Async worker that runs fstrim on each mount point via pkexec helper."""

    progress = pyqtSignal(str)          # status message per mount point
    trim_finished = pyqtSignal(object)  # TrimReport

    def __init__(
        self,
        device_path: str,
        mount_points: List[str],
        *,
        helper_path: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._device = device_path
        self._mount_points = list(mount_points)
        self._helper_path = helper_path

    def run(self) -> None:
        report = TrimReport(device=self._device)
        t0 = time.monotonic()

        for mp in self._mount_points:
            self.progress.emit(f"TRIM: {mp} ...")
            logger.info("fstrim start mountpoint=%s device=%s", mp, self._device)
            mp_t0 = time.monotonic()

            result = fstrim_via_helper(
                mp,
                helper_path=self._helper_path,
                logger_in=logger,
            )

            duration = time.monotonic() - mp_t0
            ok = result.get("ok", False)
            trimmed = result.get("trimmed_bytes", 0)
            error = result.get("error", "")
            stdout = result.get("stdout", "")

            tr = TrimResult(
                mountpoint=mp,
                ok=ok,
                trimmed_bytes=trimmed,
                error=error,
                duration_s=round(duration, 2),
                stdout=stdout,
            )
            report.results.append(tr)
            report.total_trimmed_bytes += trimmed

            if ok:
                logger.info(
                    "fstrim ok mountpoint=%s trimmed=%d duration=%.1fs",
                    mp, trimmed, duration,
                )
            else:
                logger.warning(
                    "fstrim failed mountpoint=%s error=%s duration=%.1fs",
                    mp, error, duration,
                )

        report.total_duration_s = round(time.monotonic() - t0, 2)
        self.trim_finished.emit(report)
