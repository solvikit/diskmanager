"""core/io_latency.py — «Диск отвечает медленно» по /proc/diskstats (W5.5).

Две выборки ``/proc/diskstats`` с интервалом ~5 с; среднее время отклика
(аналог ``await`` из iostat) считается по дельтам монотонных счётчиков::

    await_ms = Δ(ms_reading + ms_writing) / Δ(reads_completed + writes_completed)

Номера полей /proc/diskstats — по документации ядра
``Documentation/admin-guide/iostats.rst`` («I/O statistics fields»,
https://www.kernel.org/doc/html/latest/admin-guide/iostats.html):
после ``major minor name`` идут поля
  1  reads completed      -> индекс 3 в split()
  4  ms spent reading     -> индекс 6
  5  writes completed     -> индекс 7
  8  ms spent writing     -> индекс 10
Строки с меньшим числом колонок (4-полевые счётчики разделов на старых
ядрах) для расчёта await не годятся и пропускаются.

Порог «медленно» [ASSUMED — допущение ТЗ, не подтверждено измерениями]:
  HDD (rotational=1)  > 100 мс
  SSD (rotational=0)  >  20 мс

Тип диска — ``/sys/block/<name>/queue/rotational`` (1 — вращающийся HDD,
0 — SSD/NVMe/флеш). Новых пакетов не требуется (sysstat/iostat не нужен).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Mapping, Optional, Union

DISKSTATS_PATH = Path("/proc/diskstats")
SYSFS_ROOT = Path("/sys")

# Пороги «медленно», мс [ASSUMED].
HDD_SLOW_MS = 100.0
SSD_SLOW_MS = 20.0

PathLike = Union[str, Path]


@dataclass(frozen=True)
class DiskstatCounters:
    """Счётчики одного блочного устройства из /proc/diskstats."""

    name: str
    reads_completed: int
    ms_reading: int
    writes_completed: int
    ms_writing: int


@dataclass(frozen=True)
class LatencyResult:
    """Итог оценки отклика диска.

    verdict: "fast" | "slow" | "unknown"
    await_ms: среднее время на одну операцию за окно измерения
              (None — за окно операций не было или данных нет).
    """

    verdict: str
    await_ms: Optional[float]
    rotational: Optional[bool]


# ---------------------------------------------------------------------------
# Парсер /proc/diskstats
# ---------------------------------------------------------------------------

def parse_diskstats(text: str) -> Dict[str, DiskstatCounters]:
    """Разобрать содержимое /proc/diskstats в {имя: счётчики}.

    Нужны как минимум 11 колонок (major minor name + поля 1–8);
    укороченные строки разделов старых ядер пропускаются.
    """
    stats: Dict[str, DiskstatCounters] = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 11:
            continue
        try:
            stats[fields[2]] = DiskstatCounters(
                name=fields[2],
                reads_completed=int(fields[3]),
                ms_reading=int(fields[6]),
                writes_completed=int(fields[7]),
                ms_writing=int(fields[10]),
            )
        except ValueError:
            continue
    return stats


# ---------------------------------------------------------------------------
# Имя блочного устройства
# ---------------------------------------------------------------------------

_NVME_PART = re.compile(r"^(.*\d)p\d+$")   # nvme0n1p1, mmcblk0p1 -> nvme0n1
_SD_PART = re.compile(r"^([a-zA-Z]+)\d+$")  # sda1, vda12 -> sda, vda


def _candidate_names(name: str):
    yield name
    for pattern in (_NVME_PART, _SD_PART):
        m = pattern.match(name)
        if m:
            yield m.group(1)


def resolve_block_name(
    device: str, stats: Mapping[str, DiskstatCounters]
) -> Optional[str]:
    """Имя строки diskstats для /dev-устройства.

    Сначала точное имя (sda, nvme0n1, dm-0), затем родительский диск
    для разделов (sda1 -> sda, nvme0n1p1 -> nvme0n1).
    """
    name = Path(device).name
    for cand in _candidate_names(name):
        if cand in stats:
            return cand
    return None


# ---------------------------------------------------------------------------
# Чистые функции оценки
# ---------------------------------------------------------------------------

def await_between(
    prev: DiskstatCounters, cur: DiskstatCounters
) -> Optional[float]:
    """Среднее время отклика (мс) на одну операцию между двумя снимками.

    None — если за окно операций не было или счётчики сброшены
    (переподключение диска, переполнение).
    """
    d_ops = (
        (cur.reads_completed + cur.writes_completed)
        - (prev.reads_completed + prev.writes_completed)
    )
    d_ms = (
        (cur.ms_reading + cur.ms_writing)
        - (prev.ms_reading + prev.ms_writing)
    )
    if d_ops <= 0 or d_ms < 0:
        return None
    return d_ms / d_ops


def classify(await_ms: Optional[float], rotational: Optional[bool]) -> str:
    """"fast" | "slow" | "unknown" по порогу типа диска [ASSUMED]."""
    if await_ms is None or rotational is None:
        return "unknown"
    threshold = HDD_SLOW_MS if rotational else SSD_SLOW_MS
    return "slow" if await_ms > threshold else "fast"


def assess(
    prev_stats: Mapping[str, DiskstatCounters],
    cur_stats: Mapping[str, DiskstatCounters],
    device: str,
    rotational: Optional[bool],
) -> LatencyResult:
    """Оценить отклик устройства по двум снимкам diskstats."""
    name = resolve_block_name(device, cur_stats)
    prev_name = resolve_block_name(device, prev_stats)
    if name is None or prev_name is None or name != prev_name:
        return LatencyResult("unknown", None, rotational)
    await_ms = await_between(prev_stats[prev_name], cur_stats[name])
    return LatencyResult(classify(await_ms, rotational), await_ms, rotational)


# ---------------------------------------------------------------------------
# sysfs: rotational
# ---------------------------------------------------------------------------

def is_rotational(name: str, sysfs_root: PathLike = SYSFS_ROOT) -> Optional[bool]:
    """True — HDD, False — SSD/NVMe; None — данных в sysfs нет."""
    try:
        text = (
            Path(sysfs_root) / "block" / name / "queue" / "rotational"
        ).read_text().strip()
    except OSError:
        return None
    if text == "1":
        return True
    if text == "0":
        return False
    return None


# ---------------------------------------------------------------------------
# Снятие снимков (реальный /proc — только через этот класс; в тестах и UI
# подменяется инъекцией)
# ---------------------------------------------------------------------------

class DiskstatsSampler:
    """Читает /proc/diskstats и /sys/block/*/queue/rotational."""

    def __init__(
        self,
        diskstats_path: PathLike = DISKSTATS_PATH,
        sysfs_root: PathLike = SYSFS_ROOT,
    ):
        self._diskstats_path = Path(diskstats_path)
        self._sysfs_root = Path(sysfs_root)

    def sample(self) -> Dict[str, DiskstatCounters]:
        return parse_diskstats(self._diskstats_path.read_text())

    def is_rotational(self, name: str) -> Optional[bool]:
        return is_rotational(name, sysfs_root=self._sysfs_root)


def measure_latency(
    device: str,
    sampler: DiskstatsSampler,
    interval_s: float = 5.0,
    sleep=time.sleep,
) -> LatencyResult:
    """Блокирующее измерение: два снимка с интервалом ``interval_s``.

    Для GUI используется неблокирующий вариант через QTimer
    (см. ui/views/disk_details_view.py); эта функция — для CLI/диагностики.
    """
    prev = sampler.sample()
    sleep(interval_s)
    cur = sampler.sample()
    name = resolve_block_name(device, cur)
    rotational = sampler.is_rotational(name) if name else None
    return assess(prev, cur, device, rotational)
