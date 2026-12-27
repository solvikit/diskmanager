"""core/mdstat.py — состояние программных RAID-массивов (W5.6).

Только чтение /proc/mdstat, без прав root и без каких-либо действий:
чистый разбор текста. Умеет: имя массива, уровень (raid1/raid5/…),
сколько дисков на месте ([2/1] [U_] → один отсутствует), прогресс
перестроения (resync/recovery/reshape/check) и отложенное перестроение.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Union

MDSTAT_PATH = "/proc/mdstat"

# Начало блока массива: «md0 : active raid1 sda1[0] sdb1[1]».
# Строки-продолжения идут с отступом, поэтому якоримся на начало строки.
_START_RE = re.compile(r"^(md\S+)\s*:\s*(\w+)(.*)$")
# Состав: «[2/1]» — должно быть 2 диска, работает 1.
_RATIO_RE = re.compile(r"\[(\d+)/(\d+)\]")
# Карта устройств: «[UU_]» — U = на месте, _ = отсутствует/отказал.
_BITMAP_RE = re.compile(r"\[([Uu_]+)\]")
# Прогресс: «resync = 52.5% (…)» / «recovery = 0.5%» / «check = 3.2%».
_PROGRESS_RE = re.compile(
    r"\b(resync|recovery|reshape|check)\s*=\s*([\d.]+)\s*%", re.I)
# Отложено: «resync=DELAYED» / «resync=PENDING».
_PENDING_RE = re.compile(r"\b(resync|recovery|reshape|check)\s*=\s*(DELAYED|PENDING)", re.I)
# Уровень из строки блоков: «level 5, 64k chunk, …».
_LEVEL_RE = re.compile(r"\blevel\s+(\d+)")
# Уровень словом в строке массива: raid0/1/4/5/6/10, linear и т.п.
_LEVEL_WORD_RE = re.compile(r"\b(raid\d+|linear|multipath|faulty|container)\b")


@dataclass
class MdArray:
    """Один mdadm-массив из /proc/mdstat."""

    name: str = ""                    # «md0»
    level: str = ""                   # «raid1», «raid5», …; может быть пустым
    active: bool = True               # False → собран, но не запущен
    devices_expected: int = 0         # из [N/M]: сколько дисков должно быть
    devices_present: int = 0          # из [N/M]: сколько работает
    resync_kind: str = ""             # resync | recovery | reshape | check
    resync_percent: Optional[float] = None
    resync_pending: bool = False      # resync=DELAYED / PENDING

    @property
    def missing_devices(self) -> int:
        """Сколько дисков массива отсутствует/отказало."""
        return max(0, self.devices_expected - self.devices_present)


def status_key(arr: MdArray) -> str:
    """Однословный статус для экрана: ok | degraded | resyncing | pending | inactive."""
    if arr.resync_percent is not None:
        return "resyncing"
    if arr.missing_devices > 0:
        return "degraded"
    if arr.resync_pending:
        return "pending"
    if not arr.active:
        return "inactive"
    return "ok"


def parse(text: str) -> List[MdArray]:
    """Разобрать содержимое /proc/mdstat → список MdArray."""
    arrays: List[MdArray] = []
    cur: Optional[MdArray] = None
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("unused devices"):
            cur = None
            continue
        # Новая запись массива — только с нулевой колонки.
        m = _START_RE.match(raw) if not raw[0].isspace() else None
        if m:
            cur = MdArray()
            cur.name = m.group(1)
            cur.active = m.group(2).lower() == "active"
            lm = _LEVEL_WORD_RE.search(m.group(3))
            if lm:
                cur.level = lm.group(1)
            arrays.append(cur)
            continue
        if cur is None:
            continue
        # Строки-продолжения: состав, уровень, прогресс.
        rm = _RATIO_RE.search(stripped)
        if rm:
            cur.devices_expected = int(rm.group(1))
            cur.devices_present = int(rm.group(2))
        bm = _BITMAP_RE.search(stripped)
        if bm and cur.devices_expected == 0:
            bitmap = bm.group(1).lower()
            cur.devices_expected = len(bitmap)
            cur.devices_present = bitmap.count("u")
        if not cur.level:
            lm = _LEVEL_RE.search(stripped)
            if lm:
                cur.level = "raid" + lm.group(1)
        pm = _PROGRESS_RE.search(stripped)
        if pm:
            cur.resync_kind = pm.group(1).lower()
            try:
                cur.resync_percent = float(pm.group(2))
            except ValueError:  # pragma: no cover - защита от мусора
                pass
        pend = _PENDING_RE.search(stripped)
        if pend:
            cur.resync_pending = True
            if not cur.resync_kind:
                cur.resync_kind = pend.group(1).lower()
    return arrays


def read_mdstat(path: Union[str, Path] = MDSTAT_PATH) -> List[MdArray]:
    """Прочитать и разобрать mdstat; при любой ошибке чтения → []."""
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return parse(text)
