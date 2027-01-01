"""core/recovery_worker.py — Background QThread worker for recovery operations.

Architecture (corrected):
  GUI -> RecoveryManager -> RecoveryWorker (QThread)
                         -> pkexec helper -> ddrescue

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
    mapfile_totals,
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

# ddrescue каждую секунду печатает блок «имя: значение» на шести строках;
# строка «pct rescued» — последняя из нужных нам.
_DDRESCUE_FIELD_RE = re.compile(
    r"(bad-sector|current rate|average rate|pct rescued|rescued|bad areas|"
    r"read errors|remaining time):\s*([^,]+)")
_DDRESCUE_TOTAL_RE = re.compile(r"About to copy\s+([\d.]+\s*[a-zA-Z]*B)ytes")
_TIME_UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}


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
    """Parse ddrescue time like '1h  2m' or '17m' to seconds; 'n/a' -> None."""
    parts = re.findall(r"(\d+)\s*([dhms])\b", value or "")
    if not parts:
        return None
    return sum(int(num) * _TIME_UNITS[unit] for num, unit in parts)


class DdrescueLogParser:
    """Собирает ход копирования из журнала ddrescue.

    Журнал читается кусками, и кусок может оборваться посреди строки или
    блока — остаток и уже прочитанные поля ждут следующего вызова.
    """

    def __init__(self, phase: RecoveryState):
        self._phase = phase
        self._tail = ""
        self._fields: dict[str, str] = {}
        self._total = 0

    def feed(self, text: str) -> Optional[RecoveryProgress]:
        """Последнее состояние из этого куска; None — полного блока нет."""
        *lines, self._tail = (self._tail + text).split("\n")
        last = None
        for line in lines:
            total = _DDRESCUE_TOTAL_RE.search(line)
            if total:
                self._total = _parse_bytes(total.group(1))
            self._fields.update(_DDRESCUE_FIELD_RE.findall(line))
            if "pct rescued:" in line:
                last = self._progress() or last
        return last

    def _progress(self) -> Optional[RecoveryProgress]:
        get = self._fields.get
        try:
            return RecoveryProgress(
                state=self._phase,
                percent=float(get("pct rescued", "").strip().rstrip("%")),
                rescued_bytes=_parse_bytes(get("rescued", "")),
                bad_sector_bytes=_parse_bytes(get("bad-sector", "")),
                bad_areas=int(get("bad areas", "0")),
                read_errors=int(get("read errors", "0")),
                current_rate_bps=_parse_rate_bps(get("current rate", "")),
                average_rate_bps=_parse_rate_bps(get("average rate", "")),
                remaining_seconds=_parse_remaining(get("remaining time")),
                active_phase=self._phase.value,
                total_bytes=self._total,
            )
        except ValueError as exc:
            logger.debug("Progress parse error: %s | %s", exc, self._fields)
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
        self._log_offset = 0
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

            # Журнал общий для всех запусков: старые записи не перечитываем.
            self._last_progress = None
            try:
                self._log_offset = req.log_path.stat().st_size
            except OSError:
                self._log_offset = 0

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
                expected_source_state=req.expected_src_state or None,
                expected_destination_state=req.expected_dst_state or None,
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
                if str(err).endswith("_media_changed"):
                    msg = _("Диск {dev} отключали или заменили. Нажмите «Обновить "
                            "данные», проверьте выбор и запустите копирование "
                            "заново.").format(dev=result.get("device", ""))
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

            # Collect last progress values
            if self._last_progress is not None:
                rescued_bytes = self._last_progress.rescued_bytes
                bad_sector_bytes = self._last_progress.bad_sector_bytes
                bad_areas = self._last_progress.bad_areas
                # ddrescue считает ошибки заново при каждом запуске.
                read_errors += self._last_progress.read_errors

            if self._stop_requested:
                break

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

        # Итог — по mapfile: там точные байты и все непрочитанные участки, а
        # на экран ddrescue выводит округлённое и только часть из них.
        totals = mapfile_totals(str(req.mapfile_path))
        if totals is not None:
            rescued_bytes, bad_sector_bytes, bad_areas, untried = totals
            if untried and not self._stop_requested:
                bad_sector_bytes += untried
                bad_areas += 1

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

    def _read_log(self, parser: DdrescueLogParser) -> None:
        """Дочитать журнал с прошлого места и показать последнее состояние."""
        try:
            with open(self._req.log_path, "rb") as fh:
                fh.seek(self._log_offset)
                data = fh.read()
        except FileNotFoundError:
            return
        except OSError as exc:
            logger.warning("Logfile read error: %s", exc)
            return
        self._log_offset += len(data)
        progress = parser.feed(data.decode("ascii", errors="replace"))
        if progress is not None:
            self._last_progress = progress
            self.progress_updated.emit(progress)

    def _poll_phase(self, phase: RecoveryState) -> bool:
        """Poll logfile for progress and helper-status for process liveness.

        Returns True if phase completed successfully, False on error exit.
        Exits early if pause or stop is requested.
        """
        log_path = self._req.log_path
        parser = DdrescueLogParser(phase)

        # Wait briefly for logfile to appear
        deadline = time.monotonic() + _START_WAIT_S
        while not log_path.exists() and time.monotonic() < deadline:
            if self._pause_requested or self._stop_requested:
                return True
            self.msleep(int(_POLL_INTERVAL_S * 1000))

        while True:
            if self._pause_requested or self._stop_requested:
                return True

            self._read_log(parser)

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
                self._read_log(parser)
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
