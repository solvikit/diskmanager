"""tests/test_report_actions.py — действия с отчётом (R6).

- open_in_browser: пишет HTML в <данные>/reports/ (каталог 0o700),
  открывает через QDesktopServices.openUrl, чистит файлы старше 30 дней.
- save_pdf: диалог → QPdfWriter A4 → файл начинается с %PDF; отмена → None.
- save_json: диалог → текстовый файл; отмена → None.
- copy_text: кладёт текст в буфер обмена.
"""
from __future__ import annotations

import os
import stat
import time
from pathlib import Path

import pytest
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QApplication, QFileDialog

import ui.report_actions as ra

_app = QApplication.instance() or QApplication([])


@pytest.fixture
def reports_dir(tmp_path, monkeypatch):
    """Каталог отчётов — в tmp_path, чтобы не трогать ~/.local/share."""
    d = tmp_path / "reports"
    monkeypatch.setattr(ra, "_REPORTS_DIR", d)
    return d


def _patch_open_url(monkeypatch, captured: list):
    monkeypatch.setattr(
        QDesktopServices, "openUrl",
        staticmethod(lambda url: captured.append(url) or True),
    )


def _patch_save_dialog(monkeypatch, path: str):
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (path, "")),
    )


# ---------------------------------------------------------------- open_in_browser

def test_open_in_browser_writes_file_and_opens(reports_dir, monkeypatch):
    opened = []
    _patch_open_url(monkeypatch, opened)

    html = "<!DOCTYPE html><html><body>отчёт</body></html>"
    out = ra.open_in_browser(html, "report_2026-01-01.html")

    assert out == reports_dir / "report_2026-01-01.html"
    assert out.exists()
    assert out.read_text(encoding="utf-8") == html
    assert stat.S_IMODE(reports_dir.stat().st_mode) == 0o700
    assert len(opened) == 1
    assert opened[0].isLocalFile()
    assert opened[0].toLocalFile() == str(out)


def test_open_in_browser_strips_path_from_filename(reports_dir, monkeypatch):
    """Имя файла не должно позволять выйти за пределы reports/."""
    opened = []
    _patch_open_url(monkeypatch, opened)

    out = ra.open_in_browser("x", "../evil.html")
    assert out.parent == reports_dir
    assert out.name == "evil.html"


def test_open_in_browser_purges_old_files(reports_dir, monkeypatch):
    opened = []
    _patch_open_url(monkeypatch, opened)
    reports_dir.mkdir()

    old = reports_dir / "old.html"
    old.write_text("old", encoding="utf-8")
    old_ts = time.time() - 31 * 86400
    os.utime(old, (old_ts, old_ts))
    fresh = reports_dir / "fresh.html"
    fresh.write_text("fresh", encoding="utf-8")

    ra.open_in_browser("x", "new.html")

    assert not old.exists()
    assert fresh.exists()


def test_open_in_browser_keeps_recent_files(reports_dir, monkeypatch):
    opened = []
    _patch_open_url(monkeypatch, opened)
    reports_dir.mkdir()
    recent = reports_dir / "recent.html"
    recent.write_text("r", encoding="utf-8")
    recent_ts = time.time() - 29 * 86400
    os.utime(recent, (recent_ts, recent_ts))

    ra.open_in_browser("x", "new.html")

    assert recent.exists()


# ---------------------------------------------------------------- save_pdf

def test_save_pdf_writes_pdf_file(tmp_path, monkeypatch):
    target = tmp_path / "report.pdf"
    _patch_save_dialog(monkeypatch, str(target))

    out = ra.save_pdf(None, "<h1>Отчёт</h1><p>итог</p>", "suggested.pdf")

    assert out == target
    assert target.exists() and target.stat().st_size > 0
    with open(target, "rb") as fh:
        assert fh.read(4) == b"%PDF"


def test_save_pdf_cancel_returns_none(tmp_path, monkeypatch):
    _patch_save_dialog(monkeypatch, "")

    out = ra.save_pdf(None, "<p>x</p>", "suggested.pdf")

    assert out is None
    assert list(tmp_path.glob("*.pdf")) == []


def test_save_pdf_appends_extension(tmp_path, monkeypatch):
    """Пользователь стёр расширение в диалоге — файл всё равно .pdf."""
    target = tmp_path / "noext"
    _patch_save_dialog(monkeypatch, str(target))

    out = ra.save_pdf(None, "<p>x</p>", "suggested.pdf")

    assert out == tmp_path / "noext.pdf"
    assert out.exists()


# ---------------------------------------------------------------- save_json

def test_save_json_writes_text(tmp_path, monkeypatch):
    target = tmp_path / "report.json"
    _patch_save_dialog(monkeypatch, str(target))

    out = ra.save_json(None, '{"check": {}}', "suggested.json")

    assert out == target
    assert target.read_text(encoding="utf-8") == '{"check": {}}'


def test_save_json_cancel_returns_none(tmp_path, monkeypatch):
    _patch_save_dialog(monkeypatch, "")

    out = ra.save_json(None, "{}", "suggested.json")

    assert out is None
    assert list(tmp_path.glob("*.json")) == []


def test_save_json_appends_extension(tmp_path, monkeypatch):
    target = tmp_path / "noext"
    _patch_save_dialog(monkeypatch, str(target))

    out = ra.save_json(None, "{}", "suggested.json")

    assert out == tmp_path / "noext.json"
    assert out.exists()


# ---------------------------------------------------------------- copy_text

def test_copy_text_sets_clipboard():
    ra.copy_text("Итог: диск в норме")
    assert QApplication.clipboard().text() == "Итог: диск в норме"


def test_pdf_unwritable_path_warns(tmp_path, monkeypatch):
    """QPdfWriter молчит о недоступном пути — проверяем сами."""
    from ui import report_actions as ra
    monkeypatch.setattr(ra, "_ask_save_path",
                        lambda *a, **k: tmp_path / "нет" / "r.pdf")
    warned = []
    monkeypatch.setattr(ra, "_warn_q",
                        lambda *a, **k: warned.append(a))
    assert ra.save_pdf(None, "<p>x</p>", "r.pdf") is None
    assert warned
