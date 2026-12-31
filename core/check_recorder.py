"""Запись итогов проверок диска в историю (device_checks).

Один вход для всех экранов: record_check(device, kind, result, metrics).
Ошибка записи никогда не ломает интерфейс — проверка уже выполнена.
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

_store = None


def _media_state_reader(device: str) -> str:
    """``<diskseq>-<size>`` из sysfs — без подпроцессов, можно в UI-потоке."""
    from core.media_identity import media_state
    return media_state(device)


def _on_recorded(device: str, kind: str, result: str,
                 media_mark=None, metrics=None) -> None:
    """Слушатели записи итога (media_watch пересчитывает пометки карт).
    ``result``/``media_mark``/``metrics`` нужны слушателю, чтобы понять,
    квалифицируется ли итог как чистая проверка ЭТОЙ карты."""
    for cb in list(_recorded_listeners):
        try:
            cb(device, kind, result, media_mark, metrics)
        except Exception:
            logger.debug("recorded listener failed", exc_info=True)


_recorded_listeners = []


def add_recorded_listener(cb) -> None:
    _recorded_listeners.append(cb)


def _get_store():
    global _store
    if _store is None:
        from core.history_store import HistoryStore
        _store = HistoryStore()
        _store.open()
    return _store


def record_check(device: str, kind: str, result: str,
                 metrics: Optional[dict] = None,
                 dedupe_key: Optional[str] = None,
                 media_mark: Optional[str] = None,
                 media_state: Optional[str] = None) -> bool:
    """Записать итог проверки для диска (по серийному номеру из последнего снимка).

    ``media_mark`` — метка съёмного носителя, снятая в начале проверки:
    итог тогда находится и по карте, а не только по серийнику ридера.
    ``media_state`` — то же состояние ``<diskseq>-<size>`` на старте:
    сверяем по sysfs перед записью (это чтение файла, без подпроцессов —
    не вешает UI). Сменилось — носитель подменили, итог не пишем.
    """
    try:
        if media_state is not None and _media_state_reader(device) != media_state:
            logger.info("record_check: media at %s changed since check "
                        "start — skipped", device)
            return False
        store = _get_store()
        serial = store.serial_for(device)
        if not serial and media_mark:
            # У картридера серийника нет — карта запоминается по метке.
            serial = f"media:{media_mark}"
        if not serial:
            logger.info("record_check: no serial for %s yet — skipped", device)
            return False
        snaps = store.snapshots(device, limit=1)
        poh = snaps[0].get("power_on_hours") if snaps else None
        ok = store.append_check(serial, device, kind, result, metrics,
                                poh=poh, dedupe_key=dedupe_key,
                                media_mark=media_mark or None)
        if ok:
            _on_recorded(device, kind, result, media_mark, metrics)
        return ok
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
