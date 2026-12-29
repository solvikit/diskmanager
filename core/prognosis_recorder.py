"""Фоновая запись прогноза в историю.

Раньше прогноз писался только при открытии вкладки «Прогноз», и CLI/MCP
показывали месяцами устаревший риск. Здесь пишем при смене здоровья и не реже
раза в час, чтобы «текущий» прогноз в истории был действительно текущим.
"""
from __future__ import annotations

import datetime
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_MIN_INTERVAL_S = 3600
_last_health: Dict[str, str] = {}


def _age_s(ts: str) -> Optional[float]:
    try:
        t = datetime.datetime.fromisoformat(ts)
        if t.tzinfo is None:
            t = t.replace(tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds()
    except Exception:
        return None


def record_prognosis_if_due(history_store: Any, snap: Any, app_cfg: Any = None,
                            min_interval_s: int = _MIN_INTERVAL_S) -> bool:
    """Посчитать и записать прогноз, если он устарел или здоровье изменилось."""
    path = getattr(snap, "path", "") or ""
    health = getattr(snap, "health_status", "")
    if not path or not history_store or health in ("Unknown", "NoSmart"):
        return False
    try:
        changed = _last_health.get(path) not in (None, health)
        _last_health[path] = health
        last = history_store.prognosis_history(path, limit=1)
        if last and not changed:
            age = _age_s(last[0].get("timestamp", ""))
            if age is not None and age < min_interval_s:
                return False
        from core.prognosis_engine import compute_prognosis
        result = compute_prognosis(
            snap,
            conservativeness=getattr(app_cfg, "conservativeness", "medium"),
            auto_recommend_safe_copy=getattr(app_cfg, "auto_recommend_safe_copy", True),
            history=history_store.snapshots(path, limit=50),
        )
        history_store.append_prognosis(path, result)
        return True
    except Exception:
        logger.exception("record_prognosis_if_due failed for %s", path)
        return False
