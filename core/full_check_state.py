"""core/full_check_state.py — файл незавершённой полной проверки (F9).

FullCheckRunner сам вызывает on_persist на каждом переходе шага и на PAUSED
(_save_state); этот модуль — хранилище: JSON-файл full_check_state.json в
каталоге данных программы (~/.local/share/diskmanager, как у HistoryStore),
ключ — серийный номер диска.

Формат записи (то, что отдаёт runner.snapshot()):

    {"S3Z1NB0K": {"started_at": 1766570000, "device": "/dev/sda",
                  "state": "paused",
                  "steps": {"smart":   {"status": "ok", "summary": "...",
                                        "metrics": {}},
                            "surface": {"status": "paused",
                                        "resume": {"lba": 123456}}}}}

На FINISHED/STOPPED запись удаляется (make_persist), «Продолжить» —
FullCheckRunner.restore(). load() нормализует снимок, оставленный аварийно завершённым процессом:
шаг "running" -> "pending" (он не завершился), прогон "running"/"pausing" ->
"paused". Запись старше MAX_AGE_S (30 дней) считается недостоверной — диск
мог измениться — и удаляется. Битый JSON читается как «записей нет».

Подключение к раннеру — make_persist(serial):

    runner = FullCheckRunner(steps, ctx, on_persist=make_persist(serial))
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

STATE_PATH = (Path.home() / ".local" / "share" / "diskmanager"
              / "full_check_state.json")
MAX_AGE_S = 30 * 24 * 3600          # 30 дней
_ENDED = ("finished", "stopped")    # прогон закончен — продолжать нечего
_lock = threading.Lock()


def _read(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _write(path: Path, state: dict) -> None:
    """Атомарная запись: временный файл + os.replace (как в crc_trend)."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        logger.debug("full_check_state: cannot persist %s", path,
                     exc_info=True)


def save(serial: str, snapshot: dict, *, path: Optional[Path] = None) -> None:
    """Записать снимок прогона под ключом serial; другие серийники не трогает.

    Пустой серийник — общий ключ для всех дисков без серийника (USB-флешки):
    под ним LBA продолжения surface-скана одного диска смешался бы с другим,
    поэтому запись пропускается.
    """
    if not serial:
        logger.info("full_check_state: skip save, empty serial")
        return
    path = STATE_PATH if path is None else Path(path)
    with _lock:
        state = _read(path)
        state[serial] = dict(snapshot)
        _write(path, state)


def load(serial: str, *, path: Optional[Path] = None,
         now: Optional[float] = None) -> Optional[dict]:
    """Прочитать сохранённый снимок; None, если записи нет, она битая или
    старше MAX_AGE_S (тогда запись ещё и удаляется)."""
    if not serial:
        return None
    path = STATE_PATH if path is None else Path(path)
    now = time.time() if now is None else now
    with _lock:
        state = _read(path)
        rec = state.get(serial)
        if not isinstance(rec, dict):
            return None
        started_at = rec.get("started_at")
        if (rec.get("state") in _ENDED or not isinstance(started_at, (int, float))
                or isinstance(started_at, bool)
                or now - started_at > MAX_AGE_S):
            del state[serial]
            _write(path, state)
            return None
        return normalize_loaded(rec)


def clear(serial: str, *, path: Optional[Path] = None) -> None:
    """Удалить запись серийника (проверка завершена или отменена)."""
    if not serial:
        return
    path = STATE_PATH if path is None else Path(path)
    with _lock:
        state = _read(path)
        if serial not in state:
            return
        del state[serial]
        _write(path, state)


def normalize_loaded(record: dict) -> dict:
    """Нормализация снимка после аварийного выхода процесса.

    Шаг "running" -> "pending" (программа упала посреди шага, он не
    завершился); прогон "running"/"pausing" -> "paused" (точка возобновления).
    """
    record = dict(record)
    if record.get("state") in ("running", "pausing"):
        record["state"] = "paused"
    steps = record.get("steps")
    if isinstance(steps, dict):
        for st in steps.values():
            if isinstance(st, dict) and st.get("status") == "running":
                st["status"] = "pending"
    return record


def make_persist(serial: str, *,
                 path: Optional[Path] = None) -> Callable[[dict], None]:
    """on_persist-колбэк для FullCheckRunner: save(serial, runner.snapshot());
    законченный прогон (FINISHED/STOPPED) запись удаляет."""
    def _persist(snapshot: dict) -> None:
        if snapshot.get("state") in _ENDED:
            clear(serial, path=path)
            return
        save(serial, snapshot, path=path)
    return _persist
