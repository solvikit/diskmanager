"""Где на диске медленные и нечитаемые участки и как это изменилось.

Проверка записывает в историю смещения участков (байты от начала диска):
``metrics["places"] = [{"slow": [...], "bad": [...], "block": N}]``, где slow —
начала участков по block байт, bad — отдельные секторы. Список, а не словарь —
чтобы _flat/diff_latest не сравнивали адреса как числа.
"""
from __future__ import annotations

from typing import Optional

PLACES_MAX = 5000  # больше — диск рассыпается, и так видно по счётчикам
_SHOWN = 20


def pack(slow: list, bad: list, block: int = 1 << 20) -> list:
    """Значение для metrics["places"]; [] — мест слишком много, не храним."""
    if len(slow) > PLACES_MAX or len(bad) > PLACES_MAX:
        return []
    return [{"slow": sorted(slow), "bad": sorted(bad), "block": block}]


def unpack(metrics) -> Optional[dict]:
    """{"slow": set, "bad": set, "block": int} или None — в записи мест нет."""
    try:
        p = metrics["places"][0]
        out = {k: {int(x) for x in p[k]} for k in ("slow", "bad")}
        out["block"] = int(p.get("block") or 1 << 20)
        return out
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def positions(offsets) -> str:
    """«12.3, 45.6 ГБ» (без единицы — её добавляет вызывающий)."""
    # соседние участки по 1 МБ округляются одинаково — повторы не печатаем
    items = list(dict.fromkeys(f"{o / 1e9:.1f}" for o in sorted(offsets)))
    text = ", ".join(items[:_SHOWN])
    return text + (" …" if len(items) > _SHOWN else "")
