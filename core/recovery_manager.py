"""core/recovery_manager.py — Recovery orchestrator for DiskManager v1.

Architecture:
  GUI (Manual-mode) -> RecoveryManager -> RecoveryWorker (QThread)
                    -> pkexec helper   -> ddrescue

Public API:
  RecoveryManager.precheck(req)  -> RecoveryPrecheckReport
  RecoveryManager.start(req)     -> None  (transitions IDLE -> PRECHECK -> FAST_COPY)
  RecoveryManager.pause()        -> None
  RecoveryManager.resume()       -> None
  RecoveryManager.stop()         -> None
  RecoveryManager.current_state()-> RecoveryState

Constraints (from design doc):
  - No shell=True anywhere.
  - No recovery operations from GUI thread.
  - No operation on mounted source/destination.
  - Recovery only in Manual-mode.
  - DiskManager is an orchestrator, not a recovery engine.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import List, Optional

from PyQt6.QtCore import QObject, pyqtSignal

from core.audit_logger import audit as _audit
from core.i18n import N_, _

logger = logging.getLogger(__name__)

# Helper работает от root без переводов и отвечает по-английски — переводим здесь.
_HELPER_BLOCKERS = (
    (r"Tool '(.+)' not found\. Install: (sudo .+)", N_("Не найдена программа {0}. Установите: {1}")),
    (r"Tool '(.+)' not found\. Install: .+",
     N_("Не найдена программа {0}. Установите её через раздел зависимостей.")),
    (r"Source (\S+) is mounted at: (.+)", N_("Диск-источник {0} подключён: {1}. Отмонтируйте его.")),
    (r"Destination (\S+) is mounted at: (.+)",
     N_("Диск назначения {0} подключён: {1}. Отмонтируйте его.")),
    (r"Source and destination must be different\.", N_("Источник и назначение должны различаться.")),
    (r"Destination \((\d+) GB\) smaller than source \((\d+) GB\)\.",
     N_("Назначение ({0} ГБ) меньше источника ({1} ГБ).")),
)


def translate_blocker(text: str) -> str:
    """Причина отказа от helper на языке программы; незнакомая — как есть."""
    for pattern, message in _HELPER_BLOCKERS:
        match = re.fullmatch(pattern, text)
        if match:
            return _(message).format(*match.groups())
    return text

# ---------------------------------------------------------------------------
# Enums
# ---------------------------------------------------------------------------

class RecoveryTool(str, Enum):
    DDRESCUE = "ddrescue"


class RecoveryState(str, Enum):
    IDLE = "IDLE"
    PRECHECK = "PRECHECK"
    FAST_COPY = "FAST_COPY"
    REVERSE_COPY = "REVERSE_COPY"
    SCRAPING = "SCRAPING"
    PAUSED = "PAUSED"
    FAILED = "FAILED"
    COMPLETED = "COMPLETED"


# Valid state transitions (from -> set of allowed targets)
_TRANSITIONS: dict[RecoveryState, set[RecoveryState]] = {
    RecoveryState.IDLE:         {RecoveryState.PRECHECK},
    RecoveryState.PRECHECK:     {RecoveryState.FAST_COPY, RecoveryState.FAILED},
    RecoveryState.FAST_COPY:    {RecoveryState.REVERSE_COPY, RecoveryState.PAUSED,
                                 RecoveryState.FAILED, RecoveryState.COMPLETED},
    RecoveryState.REVERSE_COPY: {RecoveryState.SCRAPING, RecoveryState.PAUSED,
                                 RecoveryState.FAILED, RecoveryState.COMPLETED},
    RecoveryState.SCRAPING:     {RecoveryState.PAUSED, RecoveryState.FAILED,
                                 RecoveryState.COMPLETED},
    RecoveryState.PAUSED:       {RecoveryState.FAST_COPY, RecoveryState.REVERSE_COPY,
                                 RecoveryState.SCRAPING, RecoveryState.FAILED},
    RecoveryState.FAILED:       {RecoveryState.IDLE},
    RecoveryState.COMPLETED:    {RecoveryState.IDLE},
}

# Active phases that can be paused/resumed
_ACTIVE_PHASES = {RecoveryState.FAST_COPY, RecoveryState.REVERSE_COPY, RecoveryState.SCRAPING}

# Образы-назначения, в которые прямо сейчас пишет «Безопасное копирование»
# (и PAUSED — возобновление в любой момент). Мастер «Достать файлы из
# образа» не должен помечать непрочитанные места fill-mode, пока запись
# идёт: карта на диске отстаёт от уже спасённых секторов, и метка легла бы
# поверх свежедобытых данных.
_ACTIVE_IMAGE_DESTINATIONS: set[str] = set()


def register_image_destination(dest: str) -> None:
    try:
        _ACTIVE_IMAGE_DESTINATIONS.add(str(Path(dest).resolve()))
    except OSError:
        _ACTIVE_IMAGE_DESTINATIONS.add(str(dest))


def unregister_image_destination(dest: str) -> None:
    try:
        key = str(Path(dest).resolve())
    except OSError:
        key = str(dest)
    _ACTIVE_IMAGE_DESTINATIONS.discard(key)


def image_destination_in_use(image) -> bool:
    """Образ сейчас является назначением активного «Безопасного копирования»."""
    try:
        key = str(Path(image).resolve())
    except OSError:
        key = str(image)
    return key in _ACTIVE_IMAGE_DESTINATIONS


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RecoveryRequest:
    source_device: str
    destination_target: str          # block device or image file path
    tool: RecoveryTool
    mapfile_path: Path
    log_path: Path
    manual_mode_required: bool = True
    profile: str = "balanced"        # safe | balanced | deep (RecoveryProfile value)
    max_retries: int = -1            # -1 = по профилю; 0-10 = override ddrescue -r
    expected_dst_serial: str = ""    # S/N назначения при старте — helper
                                     # сверяет перед записью (диск могли
                                     # заменить на том же /dev-узле)
    expected_src_serial: str = ""    # S/N источника при старте — иначе
                                     # замена диска на пути источника
                                     # смешает чужие данные с mapfile
    expected_src_state: str = ""     # core.media_identity.media_state: серийник
    expected_dst_state: str = ""     # ридера один на все карты
    expected_image_dev: Optional[int] = None   # st_dev файла-образа —
    expected_image_ino: Optional[int] = None   # st_ino при записи сессии:
                                     # подмена образа файлом той же длины
                                     # не должна пройти resume-гарду


@dataclass(frozen=True)
class RecoveryPrecheckReport:
    ok: bool
    source_model: str
    source_serial: str
    destination_model: str
    source_bytes: int
    destination_bytes: int
    mounted_violations: List[str]
    blockers: List[str]


@dataclass(frozen=True)
class RecoveryProgress:
    state: RecoveryState
    percent: float
    rescued_bytes: int
    bad_sector_bytes: int
    bad_areas: int
    read_errors: int
    current_rate_bps: float
    average_rate_bps: float
    remaining_seconds: Optional[int]
    active_phase: str
    total_bytes: int = 0


@dataclass
class RecoverySummary:
    result: str                  # success | partial | failed
    state: RecoveryState
    source_device: str
    destination_target: str
    tool: str
    mapfile_path: str
    log_path: str
    rescued_bytes: int
    bad_sector_bytes: int
    bad_areas: int
    read_errors: int
    started_at: str
    finished_at: str
    recommendation: str
    profile: str = "balanced"    # safe | balanced | deep — selected recovery profile
    effective_params: str = ""    # resolved ddrescue argv snapshot (logged at start)

    def to_dict(self) -> dict:
        return {
            "result": self.result,
            "state": self.state.value,
            "tool": self.tool,
            "profile": self.profile,
            "effective_params": self.effective_params,
            "source": self.source_device,
            "destination": self.destination_target,
            "mapfile": self.mapfile_path,
            "log": self.log_path,
            "rescued_bytes": self.rescued_bytes,
            "bad_sector_bytes": self.bad_sector_bytes,
            "bad_areas": self.bad_areas,
            "read_errors": self.read_errors,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "recommendation": self.recommendation,
        }

    def save(self, report_path: Path) -> None:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=2, ensure_ascii=False)
        logger.info("Recovery report saved: %s", report_path)


# ---------------------------------------------------------------------------
# State machine helper
# ---------------------------------------------------------------------------

class InvalidTransitionError(RuntimeError):
    def __init__(self, from_state: RecoveryState, to_state: RecoveryState):
        super().__init__(
            f"Invalid recovery state transition: {from_state.value} -> {to_state.value}"
        )
        self.from_state = from_state
        self.to_state = to_state


def validate_transition(from_state: RecoveryState, to_state: RecoveryState) -> None:
    allowed = _TRANSITIONS.get(from_state, set())
    if to_state not in allowed:
        raise InvalidTransitionError(from_state, to_state)


# ---------------------------------------------------------------------------
# Precheck helpers (pure functions, no Qt dependency)
# ---------------------------------------------------------------------------

def _partition_parent_name(name: str) -> str:
    """Parent block device for a partition: sda1→sda, nvme0n1p1→nvme0n1,
    mmcblk0p1→mmcblk0, loop0p1→loop0. Для диска (sda, nvme0n1) вернёт
    обрезанное имя — используется только в fallback-пути, где несуществующий
    путь безвреден."""
    import re
    return re.sub(r"(?:(?<=\d)p\d+|\d+)$", "", name)


def _get_block_device_bytes(device: str) -> Optional[int]:
    """Return size in bytes for a block device via /sys/block or lsblk."""
    # Try /sys/block/<name>/size (512-byte sectors)
    name = Path(device).name
    sys_size = Path(f"/sys/block/{name}/size")
    if not sys_size.exists():
        # Try partition path: /sys/block/<parent>/<name>/size
        # e.g. /dev/sda1 -> /sys/block/sda/sda1/size,
        # nvme0n1p1 -> nvme0n1, mmcblk0p1 -> mmcblk0
        parent = _partition_parent_name(name)
        sys_size = Path(f"/sys/block/{parent}/{name}/size")
    if sys_size.exists():
        try:
            sectors = int(sys_size.read_text().strip())
            return sectors * 512
        except (ValueError, OSError):
            pass

    # Fallback: lsblk
    try:
        import subprocess
        proc = subprocess.run(
            ["lsblk", "-b", "-n", "-o", "SIZE", device],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if proc.returncode == 0:
            line = proc.stdout.strip().splitlines()[0].strip()
            return int(line)
    except Exception as _exc:
        logger.debug("_get_block_device_bytes: %s", _exc)
    return None


def _get_device_meta(device: str) -> dict:
    """Return {model, serial} for a block device via lsblk.

    JSON output — models contain spaces; whitespace-split parsing would
    leak the model tail into `serial` and break S/N verification.
    """
    try:
        import json as _json
        import subprocess
        proc = subprocess.run(
            ["lsblk", "-J", "--nodeps", "-o", "MODEL,SERIAL", device],
            capture_output=True, text=True, timeout=5, check=False,
        )
        if proc.returncode == 0:
            devs = _json.loads(proc.stdout).get("blockdevices", [])
            if devs:
                node = devs[0]
                return {
                    "model": (node.get("model") or "").strip(),
                    "serial": (node.get("serial") or "").strip(),
                }
    except Exception as _exc:
        logger.debug("_get_device_meta: %s", _exc)
    return {"model": "", "serial": ""}


def run_precheck(
    req: RecoveryRequest,
    *,
    is_manual_mode: bool,
) -> RecoveryPrecheckReport:
    """Run all pre-start safety checks without Qt dependency.

    Returns a RecoveryPrecheckReport with ok=False and populated blockers
    if any hard constraint is violated.
    """
    from core.mount_guard import get_mount_points

    blockers: List[str] = []
    mounted_violations: List[str] = []

    # 1. Manual-mode gate
    if req.manual_mode_required and not is_manual_mode:
        blockers.append("Recovery requires Manual-mode. Switch mode in tray menu.")

    # 2. Tool availability
    tool_bin = req.tool.value
    if not shutil.which(tool_bin):
        blockers.append(
            f"Recovery tool '{tool_bin}' not found. Install: sudo apt install gddrescue")

    # 3. Source != destination
    src = str(Path(req.source_device).resolve())
    dst = str(Path(req.destination_target).resolve())
    if src == dst:
        blockers.append("Source and destination must be different devices.")

    # 4. Mount checks
    try:
        src_mounts = get_mount_points(req.source_device)
        if src_mounts:
            pts = ", ".join(e.mountpoint for e in src_mounts)
            mounted_violations.append(f"Source {req.source_device} is mounted at: {pts}")
            blockers.append(f"Source device is mounted ({pts}). Unmount before recovery.")
    except Exception as exc:
        logger.warning("Mount check failed for source %s: %s", req.source_device, exc)

    # Check destination only if it looks like a block device (not an image file)
    dst_path = Path(req.destination_target)
    if dst_path.is_block_device() or req.destination_target.startswith("/dev/"):
        try:
            dst_mounts = get_mount_points(req.destination_target)
            if dst_mounts:
                pts = ", ".join(e.mountpoint for e in dst_mounts)
                mounted_violations.append(f"Destination {req.destination_target} is mounted at: {pts}")
                blockers.append(f"Destination device is mounted ({pts}). Unmount before recovery.")
        except Exception as exc:
            logger.warning("Mount check failed for destination %s: %s", req.destination_target, exc)

    # 5. Size check (destination >= source) — only for block device destinations
    src_bytes = _get_block_device_bytes(req.source_device) or 0
    dst_bytes = 0
    if dst_path.is_block_device() or req.destination_target.startswith("/dev/"):
        dst_bytes = _get_block_device_bytes(req.destination_target) or 0
        if src_bytes > 0 and dst_bytes > 0 and dst_bytes < src_bytes:
            gb_src = src_bytes / 1e9
            gb_dst = dst_bytes / 1e9
            blockers.append(
                f"Destination ({gb_dst:.1f} GB) is smaller than source ({gb_src:.1f} GB)."
            )

    # 6. Mapfile parent directory must be writable
    try:
        req.mapfile_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        blockers.append(f"Cannot create mapfile directory: {exc}")

    # Collect device metadata
    src_meta = _get_device_meta(req.source_device)
    dst_meta = _get_device_meta(req.destination_target) if dst_path.is_block_device() else {}

    return RecoveryPrecheckReport(
        ok=len(blockers) == 0,
        source_model=src_meta.get("model", ""),
        source_serial=src_meta.get("serial", ""),
        destination_model=dst_meta.get("model", ""),
        source_bytes=src_bytes,
        destination_bytes=dst_bytes,
        mounted_violations=mounted_violations,
        blockers=blockers,
    )


# ---------------------------------------------------------------------------
# RecoveryManager — Qt-aware orchestrator
# ---------------------------------------------------------------------------

class RecoveryManager(QObject):
    """Orchestrates recovery sessions via a background worker thread.

    Signals (all emitted from the GUI thread via worker -> signal bridge):
      state_changed(RecoveryState)
      progress_updated(RecoveryProgress)
      session_finished(RecoverySummary)
      error_occurred(str)
    """

    state_changed = pyqtSignal(object)       # RecoveryState
    progress_updated = pyqtSignal(object)    # RecoveryProgress
    session_finished = pyqtSignal(object)    # RecoverySummary
    error_occurred = pyqtSignal(str)

    def __init__(
        self,
        *,
        report_dir: Optional[Path] = None,
        helper_path: Optional[str] = None,
        parent: Optional[QObject] = None,
    ):
        super().__init__(parent)
        self._state = RecoveryState.IDLE
        self._prev_active_phase = RecoveryState.FAST_COPY
        self._worker = None          # RecoveryWorker (imported lazily)
        self._current_req: Optional[RecoveryRequest] = None
        self._summary: Optional[RecoverySummary] = None
        self._started_at: Optional[str] = None
        self._helper_path = helper_path
        self._report_dir = report_dir or (
            Path.home() / ".local" / "share" / "diskmanager" / "recovery"
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def current_state(self) -> RecoveryState:
        return self._state

    def precheck(self, req: RecoveryRequest, *, is_manual_mode: bool) -> RecoveryPrecheckReport:
        """Run safety prechecks synchronously (called from GUI thread)."""
        return run_precheck(req, is_manual_mode=is_manual_mode)

    def start(self, req: RecoveryRequest, *, is_manual_mode: bool) -> None:
        """Transition IDLE -> PRECHECK -> FAST_COPY and launch worker.

        Precondition: caller (SafeCopyView) has already run recovery-precheck
        via the pkexec helper and verified it passed.  The local run_precheck
        is intentionally NOT repeated here to keep the helper as the single
        source of truth and avoid divergence between local and helper logic.
        """
        # Inner safety net: callers may have verified Manual mode before an
        # async gap (e.g. pkexec precheck) — refuse rather than write to a
        # destination without the mode gate (recovery_hub resume path).
        if req.manual_mode_required and not is_manual_mode:
            msg = _("Восстановление доступно только в ручном режиме.")
            logger.error("start() refused: manual mode required, got %s",
                         is_manual_mode)
            self.error_occurred.emit(msg)
            return
        validate_transition(self._state, RecoveryState.PRECHECK)
        self._current_req = req
        if not req.destination_target.startswith("/dev/"):
            register_image_destination(req.destination_target)
        self._started_at = datetime.now(timezone.utc).isoformat()
        _audit.recovery_event(
            req.source_device,
            action="start",
            result="ok",
            profile=req.profile if hasattr(req, "profile") else "",
            data={"destination": req.destination_target,
                  "manual_mode": is_manual_mode},
        )
        self._transition(RecoveryState.PRECHECK)
        self._launch_worker(req)

    def pause(self) -> None:
        if self._state not in _ACTIVE_PHASES:
            logger.warning("pause() called in non-active state: %s", self._state)
            return
        self._prev_active_phase = self._state
        if self._worker is not None:
            self._worker.request_pause()

    def resume(self) -> None:
        if self._state is not RecoveryState.PAUSED:
            logger.warning("resume() called outside PAUSED state: %s", self._state)
            return
        if self._worker is not None:
            self._worker.request_resume()

    def stop(self) -> None:
        if self._state in (RecoveryState.IDLE, RecoveryState.COMPLETED):
            return
        if self._worker is not None:
            self._worker.request_stop()

    def reset(self) -> None:
        """Return to IDLE from FAILED or COMPLETED."""
        if self._state not in (RecoveryState.FAILED, RecoveryState.COMPLETED):
            logger.warning("reset() called in state %s — ignored", self._state)
            return
        self._transition(RecoveryState.IDLE)
        self._current_req = None
        self._summary = None
        self._worker = None

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _transition(self, new_state: RecoveryState) -> None:
        validate_transition(self._state, new_state)
        logger.info("Recovery state: %s -> %s", self._state.value, new_state.value)
        self._state = new_state
        if new_state in (RecoveryState.FAILED, RecoveryState.COMPLETED,
                         RecoveryState.IDLE) and self._current_req is not None:
            unregister_image_destination(
                self._current_req.destination_target)
        self.state_changed.emit(new_state)

    def _launch_worker(self, req: RecoveryRequest) -> None:
        from core.recovery_worker import RecoveryWorker
        worker = RecoveryWorker(req, helper_path=self._helper_path, parent=self)
        worker.state_changed.connect(self._on_worker_state)
        worker.progress_updated.connect(self._on_worker_progress)
        worker.finished_with_summary.connect(self._on_worker_finished)
        worker.error_occurred.connect(self._on_worker_error)
        self._worker = worker
        worker.start()

    # ------------------------------------------------------------------
    # Worker signal handlers
    # ------------------------------------------------------------------

    def _on_worker_state(self, state: RecoveryState) -> None:
        if state == self._state:
            return
        try:
            self._transition(state)
            if state in _ACTIVE_PHASES:
                self._prev_active_phase = state
        except InvalidTransitionError as exc:
            logger.error("Worker sent invalid transition: %s", exc)

    def _on_worker_progress(self, progress: RecoveryProgress) -> None:
        self.progress_updated.emit(progress)

    def _on_worker_finished(self, summary: RecoverySummary) -> None:
        self._summary = summary
        # Persist report
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        src_name = Path(summary.source_device).name
        dst_name = Path(summary.destination_target).name
        report_path = self._report_dir / f"recovery_{src_name}_to_{dst_name}_{ts}.json"
        try:
            summary.save(report_path)
        except Exception as exc:
            logger.error("Failed to save recovery report: %s", exc)
        _audit.recovery_event(
            summary.source_device,
            action="finished",
            result=summary.overall_result if hasattr(summary, "overall_result") else "ok",
            data={
                "destination": summary.destination_target,
                "rescued_bytes": getattr(summary, "rescued_bytes", None),
                "report": str(report_path),
            },
        )
        self.session_finished.emit(summary)

    def _on_worker_error(self, msg: str) -> None:
        logger.error("RecoveryWorker error: %s", msg)
        device = ""
        if self._current_req is not None:
            device = self._current_req.source_device
        _audit.error("recovery", device, message=msg)
        if self._state not in (RecoveryState.FAILED, RecoveryState.COMPLETED,
                                RecoveryState.IDLE):
            try:
                self._transition(RecoveryState.FAILED)
            except InvalidTransitionError:
                pass
        self.error_occurred.emit(msg)


def mapfile_max_rescued_end(mapfile: str) -> Optional[int]:
    """Макс. конец (pos+size) диапазонов '+' в ddrescue mapfile — до этой
    позиции resume считает данные спасёнными; образ короче — повреждён.
    None — файл не прочитан."""
    try:
        lines = Path(mapfile).read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    max_end = 0
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        try:
            pos = int(parts[0], 16)
            size = int(parts[1], 16)
        except ValueError:
            continue
        if parts[2].startswith("+"):
            max_end = max(max_end, pos + size)
    return max_end


def mapfile_totals(mapfile: str) -> Optional[tuple[int, int, int, int]]:
    """(спасено, не прочиталось, участков, не пробовали) в байтах по mapfile.
    None — файл не прочитан или в нём нет ни одного участка."""
    try:
        text = Path(mapfile).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    blocks = re.findall(
        r"^0x[0-9A-Fa-f]+\s+(0x[0-9A-Fa-f]+)\s+([?*/+-])\s*$", text, re.M)
    if not blocks:
        return None
    sizes = [(int(size, 16), status) for size, status in blocks]
    bad = [size for size, status in sizes if status in "*/-"]
    return (sum(s for s, st in sizes if st == "+"), sum(bad), len(bad),
            sum(s for s, st in sizes if st == "?"))


# FS_IOC_GETFSUUID — _IOR(0x15, 0, struct fsuuid2), Linux >= 6.8:
# uuid ФС файла. struct fsuuid2 = { __u8 len; __u8 uuid[16]; }.
_FS_IOC_GETFSUUID = 0x80111500


def fs_uuid_of_file(path: str) -> Optional[str]:
    """Стабильная идентичность ФС, в которой лежит файл: uuid раздела не
    зависит от st_dev (тот меняется при перемонтировании/перезагрузке).
    None — ФС без uuid или ioctl не поддержан (tmpfs, overlay, Fuse)."""
    import fcntl
    fd = -1
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        buf = bytearray(17)  # struct fsuuid2: len + uuid[16]
        fcntl.ioctl(fd, _FS_IOC_GETFSUUID, buf, True)
        length = buf[0]
        if not 0 < length <= 16:
            return None
        return bytes(buf[1:1 + length]).hex()
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)


def image_identity(path: str) -> Optional[tuple[int, int]]:
    """(st_dev, st_ino) файла — идентичность образа назначения для
    resume-гарды. None — файл недоступен/не прочитан."""
    try:
        st = Path(path).stat()
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def image_identity_marker(mapfile: str) -> Optional[dict]:
    """Метка идентичности образа, записанная helper'ом рядом с mapfile
    (<mapfile>.identity) — переживает крэш UI. None — нет/не прочитана."""
    try:
        data = json.loads(
            Path(mapfile + ".identity").read_text(
                encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    if not isinstance(data.get("dest_ino"), int):
        return None
    return data


def session_image_identity(session: dict) -> tuple:
    """(dest_dev, dest_ino) ожидаемого файла-образа.

    Сначала поля записи сессии; если их нет (первый прогон умер до того,
    как UI записал идентичность) — долговременная метка <mapfile>.identity,
    которую helper оставил при открытии образа. Метка считается только для
    того же пути назначения."""
    exp_dev = session.get("dest_dev")
    exp_ino = session.get("dest_ino")
    if exp_ino is None and exp_dev is None:
        marker = image_identity_marker(session.get("mapfile") or "")
        if marker and marker.get("destination") == session.get("destination"):
            exp_dev = marker.get("dest_dev")
            exp_ino = marker.get("dest_ino")
    return exp_dev, exp_ino
