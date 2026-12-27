"""Запись итогов проверок диска в историю (device_checks).

Один вход для всех экранов: record_check(device, kind, result, metrics).
Ошибка записи никогда не ломает интерфейс — проверка уже выполнена.
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

_store = None


def _get_store():
    global _store
    if _store is None:
        from core.history_store import HistoryStore
        _store = HistoryStore()
        _store.open()
    return _store


def record_check(device: str, kind: str, result: str,
                 metrics: Optional[dict] = None,
                 dedupe_key: Optional[str] = None) -> bool:
    """Записать итог проверки для диска (по серийному номеру из последнего снимка)."""
    try:
        store = _get_store()
        serial = store.serial_for(device)
        if not serial:
            logger.info("record_check: no serial for %s yet — skipped", device)
            return False
        snaps = store.snapshots(device, limit=1)
        poh = snaps[0].get("power_on_hours") if snaps else None
        return store.append_check(serial, device, kind, result, metrics,
                                  poh=poh, dedupe_key=dedupe_key)
    except Exception:
        logger.exception("record_check failed for %s/%s", device, kind)
        return False


def _flat(metrics: dict, prefix: str = "") -> dict:
    out: dict = {}
    for k, v in (metrics or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            out[key] = v
    return out


def diff_latest(rows: list) -> dict:
    """Сравнение двух последних прогонов одного вида (rows — новые первыми).

    {"latest": date, "previous": date, "changes": {метрика: {"prev", "now", "delta"}}}.
    Пусто, если прогонов меньше двух.
    """
    if len(rows) < 2:
        return {}
    now, prev = _flat(rows[0].get("metrics")), _flat(rows[1].get("metrics"))
    changes = {k: {"prev": prev[k], "now": now[k], "delta": round(now[k] - prev[k], 3)}
               for k in now if k in prev and now[k] != prev[k]}
    return {"latest": rows[0]["started_at"], "previous": rows[1]["started_at"],
            "result_changed": rows[0]["result"] != rows[1]["result"], "changes": changes}
