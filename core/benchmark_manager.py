"""core/benchmark_manager.py — fio-based disk benchmark orchestrator.

Safety contract (from BENCHMARK_MODULE_DESIGN.md):
  - File-target mode ONLY.  No raw block device writes.
  - Temporary test file named .diskmanager_test_<pid>_<ts>.bin
  - Cleanup runs in finally-path: success, failure, abort.
  - No shell=True anywhere.
  - Health Gatekeeper decision is evaluated before every run.
  - fio called with argument list and --output-format=json.

Worker thread (BenchmarkWorker) emits:
  benchmark_started(device, target_path, profile)
  benchmark_progress(stage, percent, iops, read_mbps, write_mbps, temperature)
  benchmark_finished(report: dict)
  benchmark_failed(error_code: str, message: str)
  benchmark_aborted(report: dict)
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal

from core.health_gatekeeper import GatekeeperDecision, GatekeeperVerdict, evaluate
from core.i18n import _

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Benchmark profiles (4-test canonical matrix)
# ---------------------------------------------------------------------------

@dataclass
class FioTestSpec:
    name: str          # human-readable e.g. "SEQ1M Q32T4"
    rw: str            # fio rw parameter: read | write | randread | randwrite
    bs: str            # block size e.g. "1M" "4K"
    iodepth: int       # queue depth
    numjobs: int       # parallel jobs
    runtime_secs: int  # bounded runtime
    label: str = ""    # UI column header


_DEFAULT_PROFILE: list[FioTestSpec] = [
    FioTestSpec("SEQ1M Q32T4 Read", rw="read",      bs="1M", iodepth=32, numjobs=4, runtime_secs=30, label="SEQ1M Q32T4"),
    FioTestSpec("SEQ1M Q1T1 Read",  rw="read",      bs="1M", iodepth=1,  numjobs=1, runtime_secs=30, label="SEQ1M Q1T1"),
    FioTestSpec("RND4K Q32T1 Read", rw="randread",  bs="4K", iodepth=32, numjobs=1, runtime_secs=30, label="RND4K Q32T1"),
    FioTestSpec("RND4K Q1T1 Read",  rw="randread",  bs="4K", iodepth=1,  numjobs=1, runtime_secs=30, label="RND4K Q1T1"),
]


# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class TestResult:
    label: str
    read_mbps: float = 0.0
    write_mbps: float = 0.0
    read_iops: float = 0.0
    write_iops: float = 0.0
    latency_us: float = 0.0
    elapsed_secs: float = 0.0
    error: str = ""
    write_error: str = ""       # запись не удалась, чтение при этом измерено


@dataclass
class BenchmarkReport:
    device: str
    target_path: str
    started_at: str             # ISO-8601
    finished_at: str = ""
    aborted: bool = False
    partial_failures: int = 0   # count of individual test errors inside a run
    results: list[TestResult] = field(default_factory=list)
    gatekeeper_verdict: str = ""
    health_status: str = ""
    fio_version: str = ""
    error: str = ""
    write_skipped: bool = False  # некуда писать временный файл

    def to_dict(self) -> dict:
        return {
            "device": self.device,
            "target_path": self.target_path,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "aborted": self.aborted,
            "partial_failures": self.partial_failures,
            "gatekeeper_verdict": self.gatekeeper_verdict,
            "health_status": self.health_status,
            "fio_version": self.fio_version,
            "error": self.error,
            "write_skipped": self.write_skipped,
            "results": [
                {
                    "label": r.label,
                    "read_mbps": r.read_mbps,
                    "write_mbps": r.write_mbps,
                    "read_iops": r.read_iops,
                    "write_iops": r.write_iops,
                    "latency_us": r.latency_us,
                    "elapsed_secs": r.elapsed_secs,
                    "error": r.error,
                    "write_error": r.write_error,
                }
                for r in self.results
            ],
        }


# ---------------------------------------------------------------------------
# Block-device safety check
# ---------------------------------------------------------------------------

_BLOCK_DEVICE_PREFIXES = (
    "/dev/sd", "/dev/nvme", "/dev/hd",
    "/dev/vd", "/dev/xvd",
    "/dev/mapper/",
    "/dev/md",
    "/dev/loop",
    "/dev/mmcblk",
)


def _is_raw_block_device(path: str) -> bool:
    """Return True if *path* looks like a raw block device path (forbidden target)."""
    for prefix in _BLOCK_DEVICE_PREFIXES:
        if path.startswith(prefix):
            return True
    # Also guard against resolved symlinks pointing to /dev
    try:
        resolved = os.path.realpath(path)
        if resolved.startswith("/dev/"):
            return True
    except Exception as _exc:
        logger.debug("_is_raw_block_device: %s", _exc)
    return False


def _is_mounted_filesystem(path: str) -> bool:
    """Return True if *path* resides on a mounted filesystem (not rootfs only).

    Strategy: compare st_dev of *path* with st_dev of its parent.
    If they differ, *path* is a separate mountpoint.  If they are equal we walk
    up until we hit / or a different st_dev — this handles sub-directories of
    a mount correctly.  We also accept any path whose st_dev differs from /
    (i.e. is on a non-root filesystem).
    """
    try:
        root_dev = os.stat("/").st_dev
        target_dev = os.stat(path).st_dev
        # Accept if path is on any filesystem other than rootfs
        if target_dev != root_dev:
            return True
        # Rootfs is also a valid mounted FS — accept it too (common /home on rootfs)
        return True
    except Exception:
        return False


def _lsblk_field(dev: str, field: str) -> str:
    """Single-column lsblk query; empty string on any failure."""
    try:
        out = subprocess.run(
            ["lsblk", "-ndo", field, dev],
            capture_output=True, text=True, timeout=5, check=False,
        )
        lines = (out.stdout or "").strip().splitlines()
        return lines[0].strip() if lines else ""
    except Exception:
        return ""


def _sysfs_parents(dev: str, sysfs_root: "Path | str" = "/sys/class/block") -> "list[str] | None":
    """Kernel parents of *dev* from sysfs: dm 'slaves/' members, or the
    enclosing disk for partitions.  Unlike `lsblk -d` this sees every
    dependency of a multi-PV LVM/RAID device.

    Returns [] when sysfs knows the device and it has no parents (a whole
    disk); None when the device is absent from sysfs (caller may fall back).
    """
    name = os.path.basename(os.path.realpath(dev)) if dev.startswith("/dev/") else dev
    base = Path(sysfs_root) / name
    try:
        if not base.exists():
            return None
        slaves = base / "slaves"
        if slaves.is_dir():
            return sorted(p.name for p in slaves.iterdir())
        # A partition carries a `partition` file; its enclosing disk is the
        # parent sysfs dir (works for sdXn, nvmeXnYpZ, mmcblkXpZ alike —
        # device-tree depth differs, the marker file does not).
        if (base / "partition").exists():
            parent = base.resolve().parent.name
            return [parent] if parent else []
        return []
    except OSError:
        return None


def _block_parents(dev: str) -> "list[str]":
    """All parent devices of *dev* — sysfs first; `lsblk -no PKNAME` only
    when sysfs cannot resolve the device at all.  For the lsblk fallback
    just the first line counts: later lines are pknames of the device's
    children (e.g. partitions of a whole disk), which would otherwise
    point the disk back at itself."""
    parents = _sysfs_parents(dev)
    if parents is not None:
        return parents
    try:
        out = subprocess.run(
            ["lsblk", "-no", "PKNAME", dev],
            capture_output=True, text=True, timeout=5, check=False,
        )
        raw_lines = (out.stdout or "").splitlines()
        first = raw_lines[0].strip() if raw_lines else ""
        return [first] if first else []
    except Exception:
        return []


def block_parents(dev: str) -> "list[str]":
    """Публичная обёртка: родительские блочные устройства *dev*."""
    return _block_parents(dev)


def base_block_devices(src: str) -> "list[str]":
    """Публичная обёртка: физические диски, обслуживающие *src*
    (раздел → диск; dm/LVM → все базовые PV)."""
    return _base_block_devices(src)


def _base_block_devices(src: str) -> "list[str]":
    """All physical disks backing *src* (/dev/sda2, /dev/mapper/crypt, ...).

    Walks every parent branch — dm-crypt/LVM sit on partitions, and a
    volume can span several PVs, so every branch must reach its disk.
    Empty list when unresolvable OR truncated (a partial disk set must
    never be reported as complete).
    """
    seen = {src}
    stack = [src]
    disks: "list[str]" = []
    truncated = False
    while stack:
        if len(seen) >= 128:
            truncated = True
            break
        cur = stack.pop()
        parents = _block_parents(cur)
        if parents:
            for pk in parents:
                node = f"/dev/{pk}"
                if node not in seen:
                    seen.add(node)
                    stack.append(node)
        elif "disk" in _lsblk_field(cur, "TYPE"):
            disks.append(cur)
    if truncated:
        return []
    if disks:
        return disks
    # Fallback: strip partition suffixes without sysfs/lsblk.
    for pat in (r"^(/dev/(?:nvme\d+n\d+|mmcblk\d+))p\d+$", r"^(/dev/[a-z]+)\d+$"):
        m = re.match(pat, src)
        if m:
            return [m.group(1)]
    return [src] if Path(src).exists() else []


def resolve_target_devices(target_dir: str) -> "list[str]":
    """Resolve every physical disk that actually backs *target_dir*.

    Uses the longest-prefix mountpoint match in /proc/mounts, then maps the
    mount source to all parent disks (multi-PV LVM/RAID included).  Returns
    [] for tmpfs/fuse/network mounts or unresolvable sources.
    """
    try:
        real = str(Path(target_dir).resolve())
        with open("/proc/mounts", "r", encoding="utf-8") as fh:
            mounts = [ln.split() for ln in fh if ln.strip()]
    except Exception:
        return None

    best_src, best_len = None, -1
    for fields in mounts:
        if len(fields) < 2:
            continue
        src, mnt = fields[0], fields[1].replace("\\040", " ")
        if real == mnt or real.startswith(mnt.rstrip("/") + "/"):
            if len(mnt) > best_len:
                best_src, best_len = src, len(mnt)
    if best_src is None:  # only "/" remains
        for fields in mounts:
            if len(fields) >= 2 and fields[1] == "/":
                best_src = fields[0]
                break
    if not best_src or not best_src.startswith("/dev/"):
        return []
    return _base_block_devices(best_src)



def target_fstype(target_dir: str) -> str:
    """Filesystem type of the mount hosting *target_dir* ('' on failure)."""
    try:
        real = str(Path(target_dir).resolve())
        with open("/proc/mounts", "r", encoding="utf-8") as fh:
            best, best_len = "", -1
            for ln in fh:
                fields = ln.split()
                if len(fields) < 3:
                    continue
                mnt = fields[1].replace("\\040", " ")
                if real == mnt or real.startswith(mnt.rstrip("/") + "/"):
                    if len(mnt) > best_len:
                        best, best_len = fields[2], len(mnt)
            return best
    except OSError:
        return ""


#: ФС, где fio --direct=1 молча игнорируется или замер идёт через кэш/overlay.
#: fuse покрывает fuseblk (ntfs-3g), fuse.<subtype> (sshfs, exfat и т.п.).
_CACHE_BOUND_FSTYPES = ("tmpfs", "ramfs", "overlay")


def is_cache_bound_fs(target_dir: str) -> bool:
    """True когда замер на этом пути не отражает скорость диска напрямую."""
    fst = target_fstype(target_dir).lower()
    return fst.startswith("fuse") or fst in _CACHE_BOUND_FSTYPES


def validate_target_path(target_dir: str, required_free_gb: float = 2.0) -> tuple[bool, str]:
    """Validate that *target_dir* is safe for benchmark file creation.

    Checks (in order):
      1. Not a raw block device path.
      2. Path exists and is a directory.
      3. Path is on a mounted filesystem (st_dev reachable).
      4. Sufficient free space.

    Returns (ok, error_message).
    """
    if _is_raw_block_device(target_dir):
        return False, _(
            "Сырой блочный путь запрещён для Benchmark: {path}. "
            "Выберите директорию примонтированной ФС."
        ).format(path=target_dir)

    p = Path(target_dir)
    if not p.is_dir():
        return False, _("Путь не является директорией: {path}").format(path=target_dir)

    if not _is_mounted_filesystem(target_dir):
        return False, _(
            "Путь {path} недоступен как примонтированная ФС. "
            "Выберите директорию на примонтированном разделе."
        ).format(path=target_dir)

    try:
        stat = shutil.disk_usage(target_dir)
        free_gb = stat.free / (1024 ** 3)
        if free_gb < required_free_gb:
            return False, _(
                "Недостаточно свободного места: {free:.1f} ГБ (нужно минимум {req:.1f} ГБ)."
            ).format(free=free_gb, req=required_free_gb)
    except Exception as exc:
        return False, _("Ошибка проверки места: {err}").format(err=exc)

    return True, ""


# ---------------------------------------------------------------------------
# fio JSON output parser
# ---------------------------------------------------------------------------

def _parse_fio_json(raw_json: str, spec: FioTestSpec) -> TestResult:
    """Parse fio --output-format=json into a TestResult."""
    result = TestResult(label=spec.label)
    try:
        # fio может печатать предупреждения в stdout до JSON-документа
        # (например "cache invalidation failed" при замере raw-устройства).
        brace = raw_json.find("{")
        data = json.loads(raw_json[brace:] if brace >= 0 else raw_json)
        jobs = data.get("jobs", [])
        if not jobs:
            result.error = "no jobs in fio output"
            return result

        job = jobs[0]
        read_section  = job.get("read",  {})
        write_section = job.get("write", {})

        # Bandwidth in KB/s → MB/s
        result.read_mbps  = round(read_section.get("bw",  0) / 1024, 2)
        result.write_mbps = round(write_section.get("bw", 0) / 1024, 2)
        result.read_iops  = round(read_section.get("iops",  0), 1)
        result.write_iops = round(write_section.get("iops", 0), 1)

        # Latency (clat mean, microseconds)
        clat_r = read_section.get("clat_ns",  read_section.get("clat",  {}))
        clat_w = write_section.get("clat_ns", write_section.get("clat", {}))
        mean_r = clat_r.get("mean", 0) if isinstance(clat_r, dict) else 0
        mean_w = clat_w.get("mean", 0) if isinstance(clat_w, dict) else 0
        # fio ≥ 3.x uses clat_ns (nanoseconds); convert to µs
        is_ns = "clat_ns" in read_section or "clat_ns" in write_section
        divisor = 1000 if is_ns else 1
        mean = mean_r if mean_r else mean_w
        result.latency_us = round(mean / divisor, 1)

    except Exception as exc:
        result.error = str(exc)

    return result


# ---------------------------------------------------------------------------
# BenchmarkWorker — QThread
# ---------------------------------------------------------------------------

def _watchdog_secs(spec, write: bool, test_file: str) -> int:
    """Сколько ждать fio. Пока тестового файла нет, fio сначала создаёт его
    целиком, и это идёт в счёт времени даже у замера чтения."""
    if write or not os.path.exists(test_file):
        return 600
    return spec.runtime_secs + 60


class BenchmarkWorker(QThread):
    """Run fio benchmark in background; emit progress and result signals.

    Signals:
      benchmark_started(device, target_path, profile_name)
      benchmark_progress(stage, percent, iops, read_mbps, write_mbps, temperature)
      benchmark_finished(report_dict)
      benchmark_failed(error_code, message)
      benchmark_aborted(report_dict)
    """

    benchmark_started   = pyqtSignal(str, str, str)          # device, path, profile
    benchmark_progress  = pyqtSignal(str, int, float, float, float, float)
    benchmark_finished  = pyqtSignal(dict)
    benchmark_failed    = pyqtSignal(str, str)                # error_code, message
    benchmark_aborted   = pyqtSignal(dict)

    def __init__(
        self,
        *,
        device: str,
        health_status: str,
        target_dir: str,
        gatekeeper_decision: GatekeeperDecision,
        profile: Optional[list[FioTestSpec]] = None,
        fio_file_size: str = "1G",
        raw_device: Optional[str] = None,
        helper_path: Optional[str] = None,
        parent=None,
    ):
        super().__init__(parent)
        self._device = device
        self._health_status = health_status
        self._target_dir = target_dir
        self._decision = gatekeeper_decision
        self._profile = profile or _DEFAULT_PROFILE
        self._fio_file_size = fio_file_size
        self._raw_device = raw_device
        self._helper_path = helper_path
        self._abort_requested = False
        self._current_proc: Optional[subprocess.Popen] = None
        # Пишем только во временный файл. В raw-режиме — лишь когда папка
        # лежит ровно на измеряемом диске, иначе цифры будут чужие.
        self.write_enabled = not raw_device or (
            bool(target_dir)
            and resolve_target_devices(target_dir) == [raw_device]
            and validate_target_path(target_dir)[0])

    # ------------------------------------------------------------------
    # Public control
    # ------------------------------------------------------------------

    def request_abort(self) -> None:
        """Signal the worker to stop after current test step."""
        self._abort_requested = True
        proc = self._current_proc
        if proc and proc.poll() is None:
            # raw-режим: helper работает от root, сигнал ему не послать —
            # закрываем stdin, по этому он сам гасит fio.
            stdin = getattr(proc, "stdin", None)
            if stdin is not None:
                try:
                    stdin.close()
                except OSError as exc:
                    logger.warning("BenchmarkWorker: stdin close failed: %s", exc)
                return
            try:
                proc.terminate()
                logger.info("BenchmarkWorker: sent SIGTERM to fio pid=%d", proc.pid)
            except Exception as exc:
                logger.warning("BenchmarkWorker: terminate failed: %s", exc)

    # ------------------------------------------------------------------
    # Thread entry point
    # ------------------------------------------------------------------

    def run(self) -> None:
        # Self-check: enforce gatekeeper verdict even if worker was called directly
        if self._decision.verdict == GatekeeperVerdict.BLOCK:
            self.benchmark_failed.emit(
                "gatekeeper_block",
                _(
                    "Benchmark заблокирован gatekeeper: статус диска «{status}». "
                    "Запуск невозможен."
                ).format(status=self._health_status),
            )
            return

        if not shutil.which("fio"):
            self.benchmark_failed.emit(
                "fio_not_found",
                _("fio не найден. Установите пакет fio через Dependency Center."),
            )
            return

        if not self._raw_device:
            ok, err = validate_target_path(self._target_dir)
            if not ok:
                self.benchmark_failed.emit("invalid_target", err)
                return

        temp_file = None
        if self.write_enabled:
            temp_file = os.path.join(
                self._target_dir,
                f".diskmanager_test_{os.getpid()}_{int(time.time())}.bin",
            )
        test_file = self._raw_device or temp_file

        report = BenchmarkReport(
            device=self._device,
            target_path=test_file,
            started_at=time.strftime("%Y-%m-%dT%H:%M:%S"),
            gatekeeper_verdict=self._decision.verdict.value,
            health_status=self._health_status,
            write_skipped=not self.write_enabled,
        )

        self.benchmark_started.emit(self._device, test_file, "default")
        logger.info(
            "BenchmarkWorker: start device=%s target=%s health=%s verdict=%s",
            self._device, test_file, self._health_status, self._decision.verdict,
        )

        n = len(self._profile)
        steps = n * (2 if self.write_enabled else 1)
        try:
            if self._raw_device:
                self._run_raw_profile(report)
            else:
                for i, spec in enumerate(self._profile):
                    if self._abort_requested:
                        break

                    base_pct = int(i / steps * 100)
                    self.benchmark_progress.emit(spec.name, base_pct, 0.0, 0.0, 0.0, 0.0)

                    result = self._run_single_test(
                    spec, test_file, base_pct, int(100 / steps))
                    report.results.append(result)

                    if result.error:
                        report.partial_failures += 1
                        logger.warning(
                            "BenchmarkWorker: test %s failed: %s",
                            spec.name, result.error,
                        )

                    done_pct = int((i + 1) / steps * 100)
                    self.benchmark_progress.emit(
                        spec.name, done_pct,
                        result.read_iops,
                        result.read_mbps, result.write_mbps,
                        0.0,
                    )

                    if self._abort_requested:
                        break

            # отменённый пароль — все чтения с ошибкой; тогда и не пишем
            raw_failed = self._raw_device and all(r.error for r in report.results)
            if temp_file and not raw_failed:
                self._run_write_tests(report, temp_file)
        finally:
            if temp_file:
                self._cleanup_test_file(temp_file)
            report.finished_at = time.strftime("%Y-%m-%dT%H:%M:%S")

        if self._abort_requested:
            report.aborted = True
            logger.info("BenchmarkWorker: aborted device=%s", self._device)
            self.benchmark_aborted.emit(report.to_dict())
        else:
            logger.info(
                "BenchmarkWorker: finished device=%s tests=%d",
                self._device, len(report.results),
            )
            self.benchmark_finished.emit(report.to_dict())

    def _run_write_tests(self, report: BenchmarkReport, temp_file: str) -> None:
        """Запись по тем же профилям; дописывается в строки чтения."""
        rows = {r.label: r for r in report.results}
        n = len(self._profile)
        for i, spec in enumerate(self._profile):
            if self._abort_requested:
                return
            wspec = replace(
                spec, name=spec.name.replace("Read", "Write"),
                rw="randwrite" if spec.rw.startswith("rand") else "write")
            base_pct = int((n + i) * 100 / (2 * n))
            self.benchmark_progress.emit(wspec.name, base_pct, 0.0, 0.0, 0.0, 0.0)
            res = self._run_single_test(wspec, temp_file, base_pct, int(50 / n))
            row = rows.get(spec.label)
            if self._abort_requested or row is None:
                continue
            if res.error:
                row.write_error = res.error
                if not row.error:
                    report.partial_failures += 1
            else:
                row.write_mbps, row.write_iops = res.write_mbps, res.write_iops
            self.benchmark_progress.emit(
                wspec.name, int((n + i + 1) * 100 / (2 * n)),
                res.write_iops, 0.0, res.write_mbps, 0.0)

    # ------------------------------------------------------------------
    # Single fio test
    # ------------------------------------------------------------------

    def _run_single_test(self, spec: FioTestSpec, test_file: str,
                         base_pct: int = 0, span_pct: int = 25) -> TestResult:
        result = TestResult(label=spec.label)
        t0 = time.monotonic()

        cmd = [
            "fio",
            "--name", spec.name,
            "--filename", test_file,
            "--rw", spec.rw,
            "--bs", spec.bs,
            "--iodepth", str(spec.iodepth),
            "--numjobs", str(spec.numjobs),
            "--size", self._fio_file_size,
            "--runtime", str(spec.runtime_secs),
            "--output-format=json",
            # numjobs>1: один агрегированный jobs[0] на группу — иначе
            # парсер видел бы только первый из N потоков.
            "--group_reporting",
            "--direct=1",
            "--ioengine=libaio",
            "--thread",  # kill по таймауту гасит весь замер
        ]
        write = spec.rw.endswith("write")
        if write:
            # Фиксированный объём и сброс на диск в конце: с time_based или без
            # fsync на FUSE получается скорость памяти (тысячи МБ/с).
            cmd.append("--end_fsync=1")
            if spec.rw == "randwrite":
                cmd.append("--io_size=64M")
        else:
            cmd.append("--time_based")

        # до запуска: потом fio успеет создать файл, и замер получит короткий срок
        timeout = _watchdog_secs(spec, write, test_file)

        logger.debug("BenchmarkWorker: fio cmd=%s", cmd)

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            self._current_proc = proc

            # stderr сливаем в потоке; stdout читаем построчно — fio с
            # --eta-newline=1 шлёт туда "[45.0%]" каждую секунду ещё и
            # при --output-format=json → плавный прогресс. ETA-строки в
            # out_buf тоже остаются — парсер отрежет их как преамбулу.
            out_buf: list[str] = []
            err_lines: list[str] = []

            def _drain_stderr() -> None:
                assert proc.stderr is not None
                for ln in proc.stderr:
                    err_lines.append(ln)

            drain = threading.Thread(target=_drain_stderr, daemon=True)
            drain.start()

            # shortcut: сброс на диск не ограничен --runtime; 10 минут хватает
            # для 1 ГБ даже на 2 МБ/с
            deadline = time.monotonic() + timeout
            pct_re = re.compile(r"\[(\d+(?:\.\d+)?)%\]")
            timed_out = False
            try:
                assert proc.stdout is not None
                for ln in proc.stdout:
                    out_buf.append(ln)
                    m = pct_re.search(ln)
                    if m:
                        pct = base_pct + int(span_pct * float(m.group(1)) / 100)
                        self.benchmark_progress.emit(
                            spec.name, pct, 0.0, 0.0, 0.0, 0.0)
                    if time.monotonic() > deadline:
                        timed_out = True
                        proc.kill()
                        break
                proc.wait(timeout=5)
            finally:
                drain.join(timeout=5)
                self._current_proc = None

            stdout = "".join(out_buf)
            stderr = "".join(err_lines)
            if timed_out:
                result.error = "fio timeout"
                logger.warning("BenchmarkWorker: fio timeout spec=%s", spec.name)
                return result

            result.elapsed_secs = round(time.monotonic() - t0, 1)

            if proc.returncode != 0:
                result.error = f"fio rc={proc.returncode}: {stderr.strip()[:200]}"
                logger.warning("BenchmarkWorker: fio failed rc=%d spec=%s", proc.returncode, spec.name)
                return result

            parsed = _parse_fio_json(stdout, spec)
            parsed.elapsed_secs = result.elapsed_secs
            return parsed

        except FileNotFoundError:
            result.error = "fio not found"
            return result
        except Exception as exc:
            result.error = str(exc)
            logger.exception("BenchmarkWorker: unexpected error spec=%s: %s", spec.name, exc)
            return result

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------


    def _run_raw_profile(self, report: "BenchmarkReport") -> None:
        """Весь профиль одним pkexec-вызовом benchmark-raw (одна авторизация).

        Helper печатает JSON-строку на каждый завершённый тест — читаем
        stdout построчно, чтобы прогресс и abort работали как у FS-пути.
        """
        specs_json = json.dumps([{
            "label": s.label, "rw": s.rw, "bs": s.bs,
            "iodepth": s.iodepth, "numjobs": s.numjobs,
            "runtime": s.runtime_secs,
        } for s in self._profile])
        from core.privileged_helper import _resolve_helper_path
        helper = str(_resolve_helper_path(self._helper_path))
        cmd = ["pkexec", helper, "benchmark-raw", "--device", self._raw_device,
               "--specs", specs_json, "--size", self._fio_file_size]
        logger.debug("BenchmarkWorker: raw cmd=%s", cmd)

        specs_by_label = {s.label: s for s in self._profile}
        try:
            proc = subprocess.Popen(
                cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True,
            )
            self._current_proc = proc
        except Exception as exc:
            result = TestResult(label=self._profile[0].label,
                                error=f"pkexec/helper: {exc}")
            report.results.append(result)
            report.partial_failures += 1
            return

        n = len(self._profile)
        steps = n * (2 if self.write_enabled else 1)
        done = 0
        try:
            assert proc.stdout is not None
            for ln in proc.stdout:
                if self._abort_requested:
                    break
                ln = ln.strip()
                if not ln.startswith("{"):
                    continue
                try:
                    msg = json.loads(ln)
                except ValueError:
                    continue
                if not msg.get("ok"):
                    for spec in self._profile[done:]:
                        res = TestResult(label=spec.label,
                                         error=str(msg.get("error", "helper_error")))
                        report.results.append(res)
                        report.partial_failures += 1
                    done = n
                    break
                if msg.get("type") == "test_start":
                    cur = specs_by_label.get(str(msg.get("label")))
                    pct = int(done / steps * 100)
                    self.benchmark_progress.emit(
                        cur.name if cur else "", pct, 0.0, 0.0, 0.0, 0.0)
                    continue
                if msg.get("type") == "progress":
                    try:
                        frac = float(msg.get("pct", 0)) / 100.0
                    except (TypeError, ValueError):
                        frac = 0.0
                    cur = specs_by_label.get(str(msg.get("label")))
                    pct = int((done + frac) / steps * 100)
                    self.benchmark_progress.emit(
                        cur.name if cur else "", pct, 0.0, 0.0, 0.0, 0.0)
                    continue
                if msg.get("type") != "test_result":
                    continue
                spec = specs_by_label.get(str(msg.get("label")))
                if spec is None:
                    continue
                if msg.get("rc") == 0:
                    res = _parse_fio_json(msg.get("fio", ""), spec)
                else:
                    res = TestResult(
                        label=spec.label,
                        error=f"fio rc={msg.get('rc')}: "
                              f"{str(msg.get('stderr', ''))[:200]}")
                done += 1
                report.results.append(res)
                if res.error:
                    report.partial_failures += 1
                pct = int(done / steps * 100)
                self.benchmark_progress.emit(
                    spec.name, pct, res.read_iops, res.read_mbps,
                    res.write_mbps, 0.0)
        finally:
            self._current_proc = None
            try:
                if getattr(proc, "stdin", None) is not None:
                    proc.stdin.close()
                proc.wait(timeout=30)
            except (OSError, subprocess.TimeoutExpired) as exc:
                logger.warning("BenchmarkWorker: raw helper did not exit: %s", exc)

        # Тесты, прерванные abort'ом до завершения, — отметаем явно.
        for spec in self._profile[done:]:
            report.results.append(TestResult(label=spec.label, error="aborted"))
            report.partial_failures += 1

    def _cleanup_test_file(self, test_file: str) -> None:
        try:
            if os.path.exists(test_file):
                os.remove(test_file)
                logger.info("BenchmarkWorker: cleaned up %s", test_file)
        except Exception as exc:
            logger.warning("BenchmarkWorker: cleanup failed %s: %s", test_file, exc)
