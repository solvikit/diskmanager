"""core/recovery_worker.py — Background QThread worker for recovery operations.

Architecture (corrected):
  GUI -> RecoveryManager -> RecoveryWorker (QThread)
                         -> pkexec helper -> ddrescue/opensuperclone

All privileged operations go through pkexec helper (recovery-start/pause/resume/stop/status).
The worker polls the logfile written by the helper to parse ddrescue progress output.
No direct subprocess.Popen of ddrescue from the GUI process.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.i18n import _
from core.recovery_manager import (
    RecoveryProgress,
    RecoveryRequest,
    RecoveryState,
    RecoverySummary,
)
from core.privileged_helper import (
    recovery_pause_via_helper,
    recovery_resume_via_helper,
    recovery_start_via_helper,
    recovery_status_via_helper,
    recovery_stop_via_helper,
)

logger = logging.getLogger(__name__)

# How often to poll logfile for progress updates (seconds)
_POLL_INTERVAL_S = 1.0
# How long to wait for helper process to appear after recovery-start (seconds)
_START_WAIT_S = 10.0
# How long to wait after stop before declaring it done (seconds)
_STOP_POLL_S = 15.0

# ddrescue stdout progress line pattern
# Example: "   3.50 GB / 500.11 GB     0.70%   3.50 GB/s  0 B  0 / 0  0.00 B/s  0:00:01"
_DDRESCUE_PROGRESS_RE = re.compile(
    r"(?P<rescued>[\d.]+\s*\w+)\s*/\s*(?P<total>[\d.]+\s*\w+)"
    r"\s+(?P<pct>[\d.]+)%"
    r"\s+(?P<cur_rate>[\d.]+\s*\w+/s)"
    r"\s+(?P<bad_bytes>[\d.]+\s*\w*)"
    r"\s+(?P<bad_areas>\d+)\s*/\s*(?P<read_errors>\d+)"
    r"\s+(?P<avg_rate>[\d.]+\s*\w+/s)"
    r"(?:\s+(?P<remaining>[\d:]+))?",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Pure parsing helpers (no Qt, easily testable)
# ---------------------------------------------------------------------------

def _parse_bytes(value: str) -> int:
    """Parse human-readable size string to bytes. e.g. '3.50 GB' -> 3500000000"""
    value = value.strip()
    units = {
        "b": 1, "kb": 1000, "mb": 1000**2, "gb": 1000**3, "tb": 1000**4,
        "kib": 1024, "mib": 1024**2, "gib": 1024**3, "tib": 1024**4,
    }
    m = re.match(r"([\d.]+)\s*([a-z]+)?", value, re.IGNORECASE)
    if not m:
        return 0
    num = float(m.group(1))
    unit = (m.group(2) or "b").lower()
    return int(num * units.get(unit, 1))


def _parse_rate_bps(value: str) -> float:
    """Parse rate string like '3.50 GB/s' to bytes/sec."""
    return float(_parse_bytes(value.replace("/s", "").strip()))


def _parse_remaining(value: Optional[str]) -> Optional[int]:
    """Parse 'H:MM:SS' or 'MM:SS' to seconds."""
    if not value:
        return None
    parts = value.strip().split(":")
    try:
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
    except ValueError:
        pass
    return None


def parse_ddrescue_progress_line(
    line: str, phase: RecoveryState
) -> Optional[RecoveryProgress]:
    """Parse a single ddrescue status line into RecoveryProgress. Returns None if no match."""
    m = _DDRESCUE_PROGRESS_RE.search(line)
    if not m:
        return None
    try:
        rescued = _parse_bytes(m.group("rescued"))
        pct = float(m.group("pct"))
        cur_rate = _parse_rate_bps(m.group("cur_rate"))
        bad_bytes = _parse_bytes(m.group("bad_bytes")) if m.group("bad_bytes") else 0
        bad_areas = int(m.group("bad_areas"))
        read_errors = int(m.group("read_errors"))
        avg_rate = _parse_rate_bps(m.group("avg_rate"))
        remaining = _parse_remaining(m.group("remaining"))
        return RecoveryProgress(
            state=phase,
            percent=pct,
            rescued_bytes=rescued,
            bad_sector_bytes=bad_bytes,
            bad_areas=bad_areas,
            read_errors=read_errors,
            current_rate_bps=cur_rate,
            average_rate_bps=avg_rate,
            remaining_seconds=remaining,
            active_phase=phase.value,
        )
    except (ValueError, AttributeError) as exc:
        logger.debug("Progress parse error: %s | line: %s", exc, line)
        return None


# ---------------------------------------------------------------------------
# RecoveryWorker
# ---------------------------------------------------------------------------

class RecoveryWorker(QThread):
    """Background thread that orchestrates recovery via pkexec helper.

    Flow per phase:
      1. Call recovery-start via helper (pkexec) -> helper launches ddrescue,
         writes output to logfile, stores PID.
      2. Poll logfile for progress lines, emit progress_updated.
      3. Poll recovery-status via helper to detect process exit.
      4. On pause: call recovery-pause via helper (SIGINT), emit PAUSED,
         wait for resume signal.
      5. On resume: call recovery-resume via helper (re-launch with mapfile).
      6. On stop: call recovery-stop via helper (graceful -> forced).
      7. After all phases (or stop): emit finished_with_summary.

    Signals:
      state_changed(RecoveryState)
      progress_updated(RecoveryProgress)
      finished_with_summary(RecoverySummary)
      error_occurred(str)
    """

    state_changed = pyqtSignal(object)          # RecoveryState
    progress_updated = pyqtSignal(object)       # RecoveryProgress
    finished_with_summary = pyqtSignal(object)  # RecoverySummary
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        req: RecoveryRequest,
        *,
        helper_path: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._req = req
        self._helper_path = helper_path
        self._current_phase = RecoveryState.FAST_COPY
        # session_id из ответа recovery-start — закрепляет identity
        # сессии для всех status-запросов этого воркера: на заменённый
        # дескриптор helper отвечает session_changed, а не чужим
        # результатом (см. --session у recovery-status).
        self._session_id: Optional[str] = None
        self._pause_requested = False
        self._resume_requested = False
        self._stop_requested = False
        self._last_progress: Optional[RecoveryProgress] = None
        self._started_at = datetime.now(timezone.utc).isoformat()

    # ------------------------------------------------------------------
    # Control interface (called from GUI thread)
    # ------------------------------------------------------------------

    def request_pause(self) -> None:
        self._pause_requested = True
        result = recovery_pause_via_helper(
            helper_path=self._helper_path, logger_in=logger
        )
        if result.get("error"):
            logger.warning("recovery-pause helper error: %s", result)

    def request_resume(self) -> None:
        self._pause_requested = False
        self._resume_requested = True

    def request_stop(self) -> None:
        self._stop_requested = True
        result = recovery_stop_via_helper(
            helper_path=self._helper_path, logger_in=logger
        )
        if result.get("error"):
            logger.warning("recovery-stop helper error: %s", result)

    # ------------------------------------------------------------------
    # QThread.run — worker body
    # ------------------------------------------------------------------

    def run(self) -> None:
        req = self._req
        if req.tool.value == "opensuperclone":
            # Minimal OSC v1: single pass state machine.
            phases = [RecoveryState.FAST_COPY]
        else:
            phases = [
                RecoveryState.FAST_COPY,
                RecoveryState.REVERSE_COPY,
                RecoveryState.SCRAPING,
            ]

        rescued_bytes = 0
        bad_sector_bytes = 0
        bad_areas = 0
        read_errors = 0
        effective_params = ""  # resolved ddrescue argv from first successful helper start

        # Ensure logfile parent exists (non-privileged, just the dir)
        try:
            req.log_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        phase_idx = 0
        while phase_idx < len(phases):
            if self._stop_requested:
                break

            phase = phases[phase_idx]
            self._current_phase = phase
            self.state_changed.emit(phase)
            logger.info("Recovery phase start: %s", phase.value)

            # Launch via helper — pass profile for ddrescue arg selection
            result = recovery_start_via_helper(
                req.source_device,
                req.destination_target,
                str(req.mapfile_path),
                str(req.log_path),
                phase.value,
                tool=req.tool.value,
                profile=req.profile,
                max_retries=req.max_retries,
                expected_destination_serial=req.expected_dst_serial,
                expected_source_serial=req.expected_src_serial or None,
                expected_image_dev=req.expected_image_dev,
                expected_image_ino=req.expected_image_ino,
                helper_path=self._helper_path,
                logger_in=logger,
            )

            if result.get("error") or not result.get("ok"):
                err = result.get("error", "start_failed")
                details = result.get("details") or result.get("stderr") or ""
                msg = _("Не удалось запустить копирование: {err}").format(err=err)
                if details:
                    msg += f" — {details}"
                logger.error(msg)
                self.error_occurred.emit(msg)
                self.state_changed.emit(RecoveryState.FAILED)
                return

            logger.info("recovery-start ok: pid=%s phase=%s profile=%s", result.get("pid"), phase.value, req.profile)
            # Pin this run's session identity: every status poll below is
            # scoped to it, so a replaced/foreign descriptor surfaces as
            # session_changed instead of another run's exit_code.
            self._session_id = result.get("session_id")
            # Capture resolved argv from first phase for report
            if not effective_params and result.get("argv"):
                effective_params = " ".join(str(a) for a in result["argv"])
                logger.info("recovery effective_params: %s", effective_params)

            # Poll logfile + status until process exits or pause/stop
            completed_phase = self._poll_phase(phase)

            if self._stop_requested:
                break

            # Collect last progress values
            if self._last_progress is not None:
                rescued_bytes = self._last_progress.rescued_bytes
                bad_sector_bytes = self._last_progress.bad_sector_bytes
                bad_areas = self._last_progress.bad_areas
                read_errors = self._last_progress.read_errors

            if self._pause_requested:
                self.state_changed.emit(RecoveryState.PAUSED)
                logger.info("Recovery paused at phase %s", phase.value)
                # Wait for resume or stop
                while self._pause_requested and not self._stop_requested:
                    self.msleep(200)
                if self._stop_requested:
                    break
                self._pause_requested = False
                self._resume_requested = False
                # Resume same phase (re-launch; ddrescue resumes from mapfile)
                logger.info("Recovery resuming phase %s", phase.value)
                continue  # retry same phase_idx

            if not completed_phase:
                # Phase exited with error
                self.state_changed.emit(RecoveryState.FAILED)
                return

            phase_idx += 1

        # Build summary
        finished_at = datetime.now(timezone.utc).isoformat()
        if self._stop_requested:
            result_str = "failed"
            final_state = RecoveryState.FAILED
            recommendation = (
                _("Копирование остановлено вручную. Mapfile сохранён — возобновление возможно.")
            )
        elif bad_sector_bytes > 0 or bad_areas > 0:
            result_str = "partial"
            final_state = RecoveryState.COMPLETED
            recommendation = (
                _("Копирование завершено, но часть секторов не прочиталась. "
                  "Восстанавливайте файлы только с копии или образа.")
            )
        else:
            result_str = "success"
            final_state = RecoveryState.COMPLETED
            recommendation = _("Копирование завершено успешно. Проверьте целостность копии.")

        summary = RecoverySummary(
            result=result_str,
            state=final_state,
            source_device=req.source_device,
            destination_target=req.destination_target,
            tool=req.tool.value,
            mapfile_path=str(req.mapfile_path),
            log_path=str(req.log_path),
            rescued_bytes=rescued_bytes,
            bad_sector_bytes=bad_sector_bytes,
            bad_areas=bad_areas,
            read_errors=read_errors,
            started_at=self._started_at,
            finished_at=finished_at,
            recommendation=recommendation,
            profile=req.profile,
            effective_params=effective_params,
        )
        self.state_changed.emit(final_state)
        self.finished_with_summary.emit(summary)

    # ------------------------------------------------------------------
    # Internal: poll logfile + status
    # ------------------------------------------------------------------

    def _poll_phase(self, phase: RecoveryState) -> bool:
        """Poll logfile for progress and helper-status for process liveness.

        Returns True if phase completed successfully, False on error exit.
        Exits early if pause or stop is requested.
        """
        log_path = self._req.log_path
        log_offset = 0  # byte offset into logfile (avoid re-parsing old lines)

        # Wait briefly for logfile to appear
        deadline = time.monotonic() + _START_WAIT_S
        while not log_path.exists() and time.monotonic() < deadline:
            if self._pause_requested or self._stop_requested:
                return True
            self.msleep(int(_POLL_INTERVAL_S * 1000))

        while True:
            if self._pause_requested or self._stop_requested:
                return True

            # Read new lines from logfile
            try:
                if log_path.exists():
                    with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                        fh.seek(log_offset)
                        new_lines = fh.readlines()
                        log_offset = fh.tell()
                    for line in new_lines:
                        line = line.rstrip()
                        if not line:
                            continue
                        logger.debug("ddrescue[%s]: %s", phase.value, line)
                        progress = parse_ddrescue_progress_line(line, phase)
                        if progress is not None:
                            self._last_progress = progress
                            self.progress_updated.emit(progress)
            except OSError as exc:
                logger.warning("Logfile read error: %s", exc)

            # Check if helper process is still running
            status = recovery_status_via_helper(
                session_id=self._session_id,
                helper_path=self._helper_path, logger_in=logger
            )
            if status.get("error"):
                # pkexec/helper call failed — cannot determine process state.
                # Do NOT treat as successful completion: emit error and abort phase.
                err = status.get("error", "unknown")
                logger.error(
                    "recovery-status check failed (phase=%s): %s — aborting phase",
                    phase.value, err,
                )
                self.error_occurred.emit(
                    _("recovery-status недоступен ({err}). "
                      "Фаза прервана. Mapfile сохранён — возобновление возможно.").format(err=err)
                )
                self.state_changed.emit(RecoveryState.FAILED)
                return False

            if not status.get("running", True):
                # Process exited — read any remaining log lines
                try:
                    if log_path.exists():
                        with open(log_path, "r", encoding="utf-8", errors="replace") as fh:
                            fh.seek(log_offset)
                            for line in fh:
                                line = line.rstrip()
                                if not line:
                                    continue
                                progress = parse_ddrescue_progress_line(line, phase)
                                if progress is not None:
                                    self._last_progress = progress
                                    self.progress_updated.emit(progress)
                except OSError:
                    pass
                exit_code = status.get("exit_code")
                if exit_code != 0:
                    # Missing exit_code means the process vanished without a
                    # recorded result — cannot call that a success.
                    self.error_occurred.emit(
                        _("Инструмент восстановления завершился с кодом {code}. "
                          "Фаза прервана. Mapfile сохранён — возобновление возможно.").format(
                            code=exit_code if exit_code is not None else "unknown")
                    )
                    logger.error(
                        "Recovery phase %s: tool exited with code=%s",
                        phase.value, exit_code,
                    )
                    return False
                logger.info("Recovery phase %s: process exited (rc=0)", phase.value)
                return True

            self.msleep(int(_POLL_INTERVAL_S * 1000))
