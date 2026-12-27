"""Data-freshness helpers shared by the main window and the tray icon.

Timestamps use ``time.monotonic()`` (DeviceSnapshot.last_updated_ts), so
ages are immune to wall-clock changes and only meaningful within the
current process.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Optional

from core.i18n import _

STALE_FACTOR = 3  # age > 3× polling interval ⇒ stale


def age_seconds(last_updated_ts: float, now: Optional[float] = None) -> Optional[float]:
    """Seconds since *last_updated_ts* (monotonic base); None when never updated."""
    if not last_updated_ts:
        return None
    return max(0.0, (time.monotonic() if now is None else now) - last_updated_ts)


def is_stale(last_updated_ts: float, interval_s: float,
             now: Optional[float] = None) -> bool:
    """True when the last update is older than 3× polling interval (or absent)."""
    age = age_seconds(last_updated_ts, now)
    return True if age is None else age > STALE_FACTOR * interval_s


def local_time(iso: str, *, seconds: bool = False) -> str:
    """Время из базы (ISO, UTC) → местное для показа человеку."""
    try:
        text = datetime.fromisoformat(iso).astimezone().isoformat()
    except (TypeError, ValueError):
        text = str(iso or "")
    return text[:19 if seconds else 16].replace("T", " ")


def fmt_age(seconds: float) -> str:
    """Human-readable age: 'только что' / 'N мин. назад' / 'N ч. M мин. назад'."""
    if seconds < 60:
        return _("только что")
    m = int(seconds // 60)
    if m < 60:
        return _("{n} мин. назад").format(n=m)
    h, rem = divmod(m, 60)
    return _("{h} ч. {m} мин. назад").format(h=h, m=rem)
