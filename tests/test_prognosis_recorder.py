from __future__ import annotations

import datetime
from types import SimpleNamespace

from core import prognosis_recorder as pr


class _Store:
    def __init__(self, last_age_s=None):
        ts = None
        if last_age_s is not None:
            ts = (datetime.datetime.now(datetime.timezone.utc)
                  - datetime.timedelta(seconds=last_age_s)).isoformat()
        self.rows = [{"timestamp": ts}] if ts else []
        self.written = []

    def prognosis_history(self, d, limit=1):
        return self.rows

    def snapshots(self, d, limit=50):
        return []

    def append_prognosis(self, d, r):
        self.written.append(d)


def _snap(health="Good"):
    return SimpleNamespace(path="/dev/x", health_status=health)


def _patch(monkeypatch):
    pr._last_health.clear()
    monkeypatch.setattr("core.prognosis_engine.compute_prognosis", lambda *a, **k: {"risk": "Low"})


def test_writes_when_no_record(monkeypatch):
    _patch(monkeypatch)
    s = _Store()
    assert pr.record_prognosis_if_due(s, _snap()) is True and s.written


def test_skips_when_fresh(monkeypatch):
    _patch(monkeypatch)
    s = _Store(last_age_s=60)
    pr.record_prognosis_if_due(s, _snap())            # запоминает здоровье
    assert pr.record_prognosis_if_due(s, _snap()) is False


def test_writes_when_stale(monkeypatch):
    _patch(monkeypatch)
    assert pr.record_prognosis_if_due(_Store(last_age_s=9 * 30 * 86400), _snap()) is True


def test_writes_on_health_change_even_if_fresh(monkeypatch):
    _patch(monkeypatch)
    s = _Store(last_age_s=60)
    pr.record_prognosis_if_due(s, _snap("Failed"))
    assert pr.record_prognosis_if_due(s, _snap("Good")) is True


def test_unknown_health_is_ignored(monkeypatch):
    _patch(monkeypatch)
    assert pr.record_prognosis_if_due(_Store(), _snap("Unknown")) is False
