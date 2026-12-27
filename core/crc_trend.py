"""core/crc_trend.py — растёт ли UDMA CRC (атрибут 199) у диска.

CRC — накопительный счётчик за всю жизнь; сам по себе 166 старых ошибок не тревога.
Тревожит только рост: значит, кабель/порт плохой сейчас. Храним последнее значение и
время последнего роста по серийному номеру в JSON; «растёт» = рост был < 7 суток назад.
Первое наблюдение — базовая точка, не рост.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import logging
import threading
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

STATE_PATH = Path.home() / ".local" / "share" / "diskmanager" / "crc_trend.json"
GROWTH_WINDOW_S = 7 * 24 * 3600
_lock = threading.Lock()


@contextlib.contextmanager
def _file_lock():
    """Один писатель на все процессы (окно и MCP): иначе записи теряются."""
    try:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        fh = open(STATE_PATH.with_suffix(".lock"), "w")
    except OSError:
        yield   # каталог недоступен для записи — сохранить тренд всё равно нельзя
        return
    with fh:    # закрытие файла снимает блокировку
        try:
            fcntl.flock(fh, fcntl.LOCK_EX)
        except OSError:
            logger.debug("crc_trend: file lock unavailable", exc_info=True)
        yield


def is_counter_growing(serial: str, counter: str, value: int,
                       *, now: Optional[float] = None) -> Optional[bool]:
    """Общий тренд накопительного счётчика (например, «e2e» — атр.184).

    Ключ ``serial`` отдан истории CRC-записей старого формата; остальные
    счётчики хранятся как ``serial:counter``.

    Возвращает ``True`` — растёт, ``False`` — наблюдали и роста нет,
    ``None`` — первое наблюдение: база только записана, о тренде судить
    ещё нельзя (по ней жёлтый статус, а не «здоров»).
    """
    key = serial if counter == "crc" else f"{serial}:{counter}"
    now = time.time() if now is None else now
    with _lock, _file_lock():
        try:
            state = json.loads(STATE_PATH.read_text())
        except (OSError, ValueError):
            state = {}
        rec = state.get(key)
        first_obs = not (isinstance(rec, dict)
                         and isinstance(rec.get("value"), int))
        if first_obs:
            rec = {"value": value, "grew_at": 0.0}      # первое наблюдение
        elif value > rec["value"]:
            rec = {"value": value, "grew_at": now}      # рост
        elif value < rec["value"]:
            rec = {"value": value, "grew_at": rec.get("grew_at", 0.0)}  # сброс счётчика
        if state.get(key) != rec:
            state[key] = rec
            try:
                tmp = STATE_PATH.with_suffix(".tmp")
                tmp.write_text(json.dumps(state))
                tmp.replace(STATE_PATH)
            except OSError:
                logger.debug("crc_trend: cannot persist state", exc_info=True)
        if first_obs:
            return None
        return bool(rec.get("grew_at")) and now - rec["grew_at"] < GROWTH_WINDOW_S


def is_crc_growing(serial: str, value: int, *, now: Optional[float] = None) -> bool:
    return is_counter_growing(serial, "crc", value, now=now)
