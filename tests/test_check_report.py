"""core/check_report.py — форматирование отчёта о проверке (задача R3).

HTML для браузера/печати, простой HTML для QTextDocument→PDF, текст для
буфера обмена, JSON для поддержки. Формат row — как у HistoryStore.checks()
(плюс model/size_bytes из all_checks).
"""
from __future__ import annotations

import json
import re

from core.check_explain import explain
from core.check_report import (report_filename, to_html, to_json, to_text)


def _row(kind="surface_scan", result="passed", metrics=None, **kw):
    row = {"id": 1, "serial": "Z0DEMO01", "device": "/dev/sda", "kind": kind,
           "result": result, "started_at": "2026-01-10T12:00:00+00:00",
           "poh": 5000, "source": "app", "model": "WD Blue 1TB",
           "size_bytes": 1_000_000_000_000, "metrics": metrics or {}}
    row.update(kw)
    return row


_SLOW = {"slow_blocks": 3, "bad_sectors": 0, "total_blocks": 1000}


# ---------------------------------------------------------------------------
# HTML — структура и безопасность
# ---------------------------------------------------------------------------

def test_html_basic_structure():
    row = _row(metrics=_SLOW)
    page = to_html(explain(row), row, [])
    assert page.startswith("<!DOCTYPE html>")
    assert '<meta charset="utf-8">' in page
    assert "<style>" in page
    assert "@media print" in page and ".no-print" in page
    # шапка: вердикт, вид и диск, дата
    assert "Есть замечания" in page
    assert "Проверка поверхности" in page
    assert "WD Blue 1TB" in page and "MO01" in page
    assert "2026-01-10" in page
    # разделы из 1.3
    assert "Что это значит" in page
    assert "Что делать" in page
    assert "Подробности" in page


def test_html_escapes_disk_strings():
    row = _row(model='WD <script>alert(1)</script>', metrics=_SLOW)
    page = to_html(explain(row), row, [])
    assert "<script>alert" not in page
    assert "&lt;script&gt;" in page
    # и в простом варианте тоже
    simple = to_html(explain(row), row, [], simple=True)
    assert "<script>alert" not in simple
    assert "&lt;script&gt;" in simple


def test_html_escapes_metric_strings():
    row = _row(kind="selftest_short", source="disk",
               metrics={"text": 'x"><img src=x onerror=alert(1)>',
                        "date_estimated": True})
    page = to_html(explain(row), row, [])
    assert "<img" not in page                 # тег не образовался
    assert "&lt;img" in page                  # текст остался экранированным


def test_html_no_external_links_or_scripts():
    rows = [
        _row(metrics=_SLOW),
        _row(kind="badblocks", result="failed",
             metrics={"bad_blocks": 2, "exit_code": 0}),
        _row(kind="benchmark", result="info",
             metrics={"T": {"read_mbps": 120.0}}),
        _row(kind="full_check", result="warning",
             metrics={"verdict": "attention", "duration_s": 10,
                      "steps": {"surface": {"status": "OK",
                                            "summary": "Чисто"}}}),
    ]
    for row in rows:
        for simple in (False, True):
            page = to_html(explain(row), row, [], simple=simple)
            for bad in ("http://", "https://", "file://", "<script",
                        "src=", "href="):
                assert bad not in page, f"{row['kind']} simple={simple}: {bad}"


def test_html_compare_block():
    row = _row(result="warning", metrics=_SLOW)
    prev = _row(metrics={"slow_blocks": 0, "bad_sectors": 0,
                         "total_blocks": 1000})
    prev["started_at"] = "2025-12-02T10:00:00+00:00"
    page = to_html(explain(row), row, [prev])
    assert "С прошлой проверки" in page
    assert "0 → 3" in page
    assert "хуже" in page


def test_html_no_compare_without_prev():
    row = _row(metrics=_SLOW)
    page = to_html(explain(row), row, None)
    assert "С прошлой проверки" not in page


def test_html_survives_broken_row():
    # расшифровка битой записи и пустые параметры — без падения
    page = to_html(explain({}), {}, None)
    assert "<!DOCTYPE html>" in page
    page = to_html(explain(_row(metrics={})), _row(metrics={}), [],
                   simple=True)
    assert "Подробности" not in page or "<table" in page


# ---------------------------------------------------------------------------
# simple-HTML для QTextDocument -> PDF
# ---------------------------------------------------------------------------

def test_simple_html_has_no_modern_css():
    row = _row(metrics=_SLOW)
    prev = _row(metrics={"slow_blocks": 1, "bad_sectors": 0})
    page = to_html(explain(row), row, [prev], simple=True)
    for bad in ("flex", "border-radius", "box-shadow", "@media", "<style"):
        assert bad not in page
    # таблицы и font/bgcolor-подмножество
    assert "<table" in page and "<font" in page
    assert "Есть замечания" in page
    assert "С прошлой проверки" in page


# ---------------------------------------------------------------------------
# Текст
# ---------------------------------------------------------------------------

def test_text_contains_verdict_advice_date():
    row = _row(metrics=_SLOW)
    text = to_text(explain(row), row)
    assert "Есть замечания" in text          # итог
    assert "Что делать" in text              # совет
    assert "2026-01-10" in text              # дата
    assert "Медленных участков: 3" in text   # показатель
    assert "норма: 0" in text


def test_text_disk_source_note():
    row = _row(kind="selftest_short", source="disk",
               metrics={"text": "ok", "date_estimated": True})
    text = to_text(explain(row), row)
    assert "журналу самого диска" in text
    assert "~" in text                       # примерная дата помечена


def test_text_survives_empty():
    text = to_text(explain({}), {})
    assert "Итог" in text and "Что делать" in text


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def test_json_parses_and_has_keys():
    row = _row(metrics=_SLOW)
    prev = _row(metrics={"slow_blocks": 1})
    raw = to_json(row, explain(row), prev)
    data = json.loads(raw)
    assert "Z0DEMO01" not in raw            # файл уходит в открытые задачи
    assert data["check"]["metrics"]["slow_blocks"] == 3
    assert data["explained"]["verdict"] == "attention"
    assert data["explained"]["verdict_title"] == "Есть замечания"
    assert data["previous"]["metrics"]["slow_blocks"] == 1
    assert "untrusted" in data["note"] or "disk" in data["note"]


def test_json_without_previous_and_bundle():
    data = json.loads(to_json(_row(metrics=_SLOW), explain(_row()), None))
    assert data["previous"] is None
    assert "bundle" not in data


def test_json_bundle_bytes_wrapped():
    data = json.loads(to_json(_row(), explain(_row()), None,
                              bundle=b"PK\x03\x04binary"))
    assert data["bundle"]["encoding"] == "base64"
    import base64
    assert base64.b64decode(data["bundle"]["data"]) == b"PK\x03\x04binary"


def test_json_bundle_json_bytes_parsed():
    data = json.loads(to_json(_row(), explain(_row()), None,
                              bundle=b'{"a": 1}'))
    assert data["bundle"] == {"a": 1}


# ---------------------------------------------------------------------------
# Имя файла
# ---------------------------------------------------------------------------

def test_report_filename_clean_and_dated():
    name = report_filename(_row(), "html")
    assert "/" not in name and " " not in name
    assert "2026-01-10" in name
    assert name.endswith(".html")
    assert "surface_scan" in name
    assert "MO01" in name                       # хвост серийника


def test_report_filename_other_ext_and_no_date():
    name = report_filename(_row(), ".pdf")
    assert name.endswith(".pdf")
    name = report_filename({"kind": "weird kind"}, "json")
    assert " " not in name and "/" not in name
    assert name.endswith(".json")


def test_report_filename_no_slash_in_kind():
    name = report_filename(_row(kind="a/b c"), "html")
    assert "/" not in name and " " not in name


def test_json_redacts_plain_bundle_and_keeps_zip():
    row = _row()
    for bundle in ({"serial": "Z0DEMO01", "hostname": "alice-pc"},
                   b'{"serial": "Z0DEMO01", "hostname": "alice-pc"}'):
        raw = to_json(row, explain(row), bundle=bundle)
        assert "Z0DEMO01" not in raw and "alice-pc" not in raw
    zipped = json.loads(to_json(row, explain(row), bundle=b"PK\x03\x04data"))
    assert zipped["bundle"]["data"] == "UEsDBGRhdGE="
