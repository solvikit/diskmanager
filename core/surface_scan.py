"""Классы задержек и сводка результата проверки поверхности (формат NDJSON helper)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Iterable, Optional

from core.i18n import N_

BUCKET_BOUNDS_MS = (5, 20, 50, 150, 500)
BUCKET_LABELS = (N_("< 5 мс"), N_("< 20 мс"), N_("< 50 мс"), N_("< 150 мс"), N_("< 500 мс"), N_("> 500 мс"), N_("не читается"))
ERROR_BUCKET = len(BUCKET_LABELS) - 1


def classify(ms: Optional[float]) -> int:
    if ms is None:
        return ERROR_BUCKET
    for i, bound in enumerate(BUCKET_BOUNDS_MS):
        if ms < bound:
            return i
    return len(BUCKET_BOUNDS_MS)


@dataclass
class ScanSummary:
    serial: str = ""
    total_blocks: int = 0
    done_blocks: int = 0
    counts: list[int] = field(default_factory=lambda: [0] * len(BUCKET_LABELS))
    bad_sectors: list[int] = field(default_factory=list)
    finished: bool = False
    error: str = ""


def summarize(lines: Iterable[str]) -> ScanSummary:
    s = ScanSummary()
    blocks: dict[int, Optional[float]] = {}
    bad: set[int] = set()
    for line in lines:
        try:
            rec = json.loads(line)
        except ValueError:
            continue  # недописанная последняя строка при чтении «на ходу»
        kind = rec.get("kind")
        if kind == "meta":
            s.serial = str(rec.get("serial", ""))
            s.total_blocks = int(rec.get("total_blocks", 0))
        elif kind in ("block", "recheck"):
            # при продолжении с места блок мог быть перечитан — последняя запись важнее
            blocks[int(rec["lba"])] = None if "error" in rec else float(rec["ms"])
        elif kind == "sector" and "error" in rec:
            bad.add(int(rec["lba"]))
        elif kind == "done":
            s.finished = True
        elif kind == "fatal":
            s.error = str(rec.get("error", "unknown"))
    s.done_blocks = len(blocks)
    for ms in blocks.values():
        s.counts[classify(ms)] += 1
    s.bad_sectors = sorted(bad)
    return s


def resume_lba(lines: Iterable[str]) -> Optional[int]:
    """С какого сектора продолжить. None — продолжать нечего (нет meta, уже done, fatal)."""
    meta, last_block_lba, last_block_err = None, None, False
    for raw in lines:
        try:
            rec = json.loads(raw)
        except ValueError:
            continue  # битая строка: последняя строка может быть оборвана
        kind = rec.get("kind")
        if kind == "meta":
            meta = rec
            last_block_lba = None  # новый сегмент после продолжения
            last_block_err = False
        elif kind == "block":
            last_block_lba = int(rec["lba"])
            last_block_err = "error" in rec
        elif kind in ("done", "fatal"):
            return None
    if meta is None:
        return None
    if last_block_lba is None:
        return int(meta.get("resumed_from", 0))
    if last_block_err:
        # блок с ошибкой мог оборваться посреди посекторного перечитывания —
        # читаем его заново, иначе часть плохих секторов потеряется
        return last_block_lba
    step = int(meta["block_sectors"]) * max(1, int(meta.get("logical", 512)) // 512)
    return last_block_lba + step
