"""Время из базы (UTC) показывается местным на всех экранах и в CLI."""
import re
import time
from pathlib import Path

import pytest

from core.freshness import local_time

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture()
def tz_plus5(monkeypatch):
    monkeypatch.setenv("TZ", "UTC-5")  # запись POSIX: минус значит восточнее
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_utc_becomes_local(tz_plus5):
    assert local_time("2026-12-27T21:30:05.123+00:00") == "2026-12-28 02:30"
    assert local_time("2026-12-27T21:30:05+00:00", seconds=True) == "2026-12-28 02:30:05"


@pytest.mark.parametrize("bad, shown", [("", ""), (None, ""), ("мусор", "мусор")])
def test_bad_value_does_not_raise(bad, shown):
    assert local_time(bad) == shown


def test_no_screen_cuts_raw_utc():
    raw = re.compile(r'\[:1[69]\]\.replace\("T"')
    found = [str(p.relative_to(ROOT)) for d in ("ui", "cli", "core")
             for p in (ROOT / d).rglob("*.py") if raw.search(p.read_text(encoding="utf-8"))]
    assert found == []
