"""tests/test_help_topics.py — W5.2: модель тем справки, поиск, экран.

- parse_topics() разбивает resources/help/ru.md на темы по заголовкам `## `.
- render_document() вставляет <a name> якоря, согласованные с моделью.
- search_topics() — регистронезависимый поиск по всем словам запроса;
  попадание в заголовок ставит тему раньше.
- resources/help/ru.md содержит обязательные темы W5.2 и ссылки на системные
  программы резервного копирования (Déjà Dup / Timeshift).
- HelpView строит оглавление из модели и фильтрует его по строке поиска.
"""

from __future__ import annotations

import os
import sys
import zipfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent

from core.help_topics import (  # noqa: E402
    HelpTopic,
    parse_topics,
    render_document,
    search_topics,
    slugify,
)

SAMPLE_MD = """# Верхний заголовок файла

## Цвета

Зелёный — всё в порядке.
Красный — опасно.

## Диски

HDD медленнее SSD. Про цвета тоже слово есть.

## Цвета

Повторный раздел с тем же именем.
"""

PREAMBLE_MD = """Вводный текст до первого раздела.

## Раздел

Тело.
"""


# ---------------------------------------------------------------------------
# Модель: разбор markdown на темы
# ---------------------------------------------------------------------------

def test_parse_topics_basic():
    topics = parse_topics(SAMPLE_MD)
    assert [t.title for t in topics] == ["Цвета", "Диски", "Цвета"]
    assert all(isinstance(t, HelpTopic) for t in topics)
    assert "Зелёный" in topics[0].body_md
    assert "## " not in topics[0].body_md  # заголовок не входит в тело


def test_parse_topics_anchors_unique_for_duplicate_titles():
    topics = parse_topics(SAMPLE_MD)
    anchors = [t.anchor for t in topics]
    assert len(set(anchors)) == len(anchors)
    assert anchors[0] == slugify("Цвета")
    assert anchors[2] == f"{slugify('Цвета')}-2"


def test_parse_topics_ignores_non_h2_boundaries():
    md = "## Тема\n\n### Подраздел остаётся в теле\n\ntext\n\n## Другая\n\nx"
    topics = parse_topics(md)
    assert [t.title for t in topics] == ["Тема", "Другая"]
    assert "### Подраздел остаётся в теле" in topics[0].body_md


def test_parse_topics_preamble_becomes_intro_topic():
    topics = parse_topics(PREAMBLE_MD)
    assert topics[0].title == "Введение"
    assert "Вводный текст" in topics[0].body_md
    assert [t.title for t in topics][1] == "Раздел"


def test_render_document_injects_matching_anchors():
    rendered, topics = render_document(SAMPLE_MD)
    for t in topics:
        assert f'<a name="{t.anchor}"></a>' in rendered
    # якорь стоит непосредственно перед своей строкой-заголовком
    lines = rendered.splitlines()
    for i, line in enumerate(lines):
        if line.startswith('<a name="'):
            assert lines[i + 1].startswith("## ")


def test_render_document_ignores_headings_in_code_fences():
    """P2-регрессия: `## ` внутри ```-фенса не заголовок и не ломает якоря."""
    md = "Вводный абзац.\n\n## Real\n\n```md\n## Example\n```\n\ntail\n"
    rendered, topics = render_document(md)
    assert [t.title for t in topics] == ["Введение", "Real"]
    assert rendered.count('<a name="') == 2  # intro + Real, без Example
    lines = rendered.splitlines()
    fenced_h2 = lines.index("## Example")
    assert not lines[fenced_h2 - 1].startswith('<a name="')


def test_render_document_fenced_h2_without_preamble():
    md = "## Real\n\n```\n## Fake\n```\n"
    rendered, topics = render_document(md)
    assert [t.title for t in topics] == ["Real"]
    assert rendered.count('<a name="') == 1


def test_slugify_rules():
    assert slugify("Чем отличается HDD от SSD?") == "чем-отличается-hdd-от-ssd"
    assert slugify("  ") == "section"
    assert slugify("Déjà Dup / Timeshift") == "déjà-dup--timeshift" or \
        slugify("Déjà Dup / Timeshift") == "déjà-dup-timeshift"


# ---------------------------------------------------------------------------
# Модель: поиск по темам
# ---------------------------------------------------------------------------

def test_search_empty_query_returns_all_in_order():
    topics = parse_topics(SAMPLE_MD)
    assert search_topics("", topics) == topics
    assert search_topics("   ", topics) == topics


def test_search_finds_by_title_and_body():
    topics = parse_topics(SAMPLE_MD)
    hits = search_topics("hdd", topics)
    assert [t.title for t in hits] == ["Диски"]
    hits = search_topics("цвета", topics)
    assert len(hits) == 3  # две темы «Цвета» + «Диски» со словом в теле


def test_search_title_match_ranks_first():
    topics = parse_topics(SAMPLE_MD)
    hits = search_topics("цвета", topics)
    # темы «Цвета» (совпадение в заголовке) идут раньше «Диски» (только тело)
    assert hits[-1].title == "Диски"


def test_search_requires_all_words():
    topics = parse_topics(SAMPLE_MD)
    assert search_topics("зелёный красный", topics)[0].title == "Цвета"
    assert search_topics("зелёный ssd", topics) == []


def test_search_case_insensitive():
    topics = parse_topics(SAMPLE_MD)
    assert search_topics("HDD", topics) == search_topics("hdd", topics)


# ---------------------------------------------------------------------------
# Реальный resources/help/ru.md — обязательные темы W5.2
# ---------------------------------------------------------------------------

def _real_topics():
    md = (ROOT / "resources/help/ru.md").read_text(encoding="utf-8")
    return md, parse_topics(md)


@pytest.mark.parametrize("fragment", [
    "что значат цвета",
    "что делать, если диск может отказать",
    "hdd от ssd",
    "через usb",
    "сообщить о проблеме",
    "резервное копирование",
])
def test_user_help_has_required_topics(fragment):
    _md, topics = _real_topics()
    titles = [t.title.casefold() for t in topics]
    assert any(fragment in t for t in titles), (
        f"нет темы, содержащей {fragment!r}: {titles}"
    )


def test_user_help_backup_topic_links_system_tools():
    md, topics = _real_topics()
    backup = next(
        t for t in topics if "резервное копирование" in t.title.casefold()
    )
    assert "Déjà Dup" in backup.body_md or "Deja Dup" in backup.body_md
    assert "Timeshift" in backup.body_md
    # никаких своих расписаний: только ссылки на системные программы
    assert "http" in backup.body_md


def test_user_help_report_topic_describes_bundle_flow():
    _md, topics = _real_topics()
    report = next(
        t for t in topics if "сообщить о проблеме" in t.title.casefold()
    )
    body = report.body_md.casefold()
    assert "архив" in body or "zip" in body
    assert "личн" in body  # пояснение: без личных файлов


def test_user_help_topics_render_consistently():
    md, _topics = _real_topics()
    rendered, topics = render_document(md)
    assert len(topics) >= 6
    for t in topics:
        assert f'<a name="{t.anchor}"></a>' in rendered


# ---------------------------------------------------------------------------
# Экран: оглавление из модели + фильтр поиском
# ---------------------------------------------------------------------------

try:
    from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

requires_qt = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@requires_qt
def test_help_view_toc_matches_topics():
    from ui.views.help_view import HelpView
    w = HelpView()
    try:
        assert w._toc.topLevelItemCount() == len(w._topics)
        for i, topic in enumerate(w._topics):
            item = w._toc.topLevelItem(i)
            assert item.text(0) == topic.title
    finally:
        w.deleteLater()


@requires_qt
def test_help_view_search_filters_toc():
    from ui.views.help_view import HelpView
    w = HelpView()
    try:
        w._search_edit.setText("usb")
        QApplication.processEvents()
        shown = w._toc.topLevelItemCount()
        assert 0 < shown < len(w._topics)
        expected = search_topics("usb", w._topics)
        assert shown == len(expected)
        for i, topic in enumerate(expected):
            assert w._toc.topLevelItem(i).text(0) == topic.title
    finally:
        w.deleteLater()


@requires_qt
def test_help_view_search_empty_restores_all():
    from ui.views.help_view import HelpView
    w = HelpView()
    try:
        w._search_edit.setText("hdd")
        QApplication.processEvents()
        w._search_edit.setText("")
        QApplication.processEvents()
        assert w._toc.topLevelItemCount() == len(w._topics)
    finally:
        w.deleteLater()


@requires_qt
def test_help_view_search_no_match_shows_hint():
    from ui.views.help_view import HelpView
    w = HelpView()
    try:
        w._search_edit.setText("такойтемынет12345")
        QApplication.processEvents()
        assert w._toc.topLevelItemCount() == 1
        assert not w._toc.topLevelItem(0).data(0, 0x0100)  # UserRole: no anchor
    finally:
        w.deleteLater()


@requires_qt
def test_help_view_report_problem_saves_bundle(tmp_path, monkeypatch):
    """«Сообщить о проблеме» пишет реальный диагностический ZIP
    через core.diagnostic_bundle.build_bundle."""
    from ui.views.help_view import HelpView
    import core.diagnostic_bundle as db

    called = {}
    real = db.build_bundle

    def spy(device_path, **kw):
        called["device_path"] = device_path
        return real(device_path, **kw)

    monkeypatch.setattr(db, "build_bundle", spy)
    out = tmp_path / "report.zip"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (str(out), "ZIP-архив (*.zip)")),
    )
    monkeypatch.setattr(
        QMessageBox, "information",
        staticmethod(lambda *a, **k: None),
    )
    w = HelpView()
    try:
        w._report_problem()
    finally:
        w.deleteLater()
    assert "device_path" in called  # сборка пошла через build_bundle
    assert out.exists() and out.stat().st_size > 0
    with zipfile.ZipFile(out) as zf:
        assert "manifest.json" in zf.namelist()


@requires_qt
def test_help_view_report_uses_selected_device(tmp_path, monkeypatch):
    """P2: при нескольких дисках в отчёт идёт выбранный (set_device),
    а не всегда первый из списка."""
    from ui.views.help_view import HelpView
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    import core.diagnostic_bundle as db

    store = DeviceStateStore()
    for p in ("/dev/sda", "/dev/sdb"):
        store._devices[p] = DeviceSnapshot(
            path=p, model="M", health_status="Good",
        )

    captured = {}
    real = db.build_bundle

    def spy(device_path, **kw):
        captured["device_path"] = device_path
        return real(device_path, **kw)

    monkeypatch.setattr(db, "build_bundle", spy)
    out = tmp_path / "report.zip"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (str(out), "ZIP-архив (*.zip)")),
    )
    monkeypatch.setattr(
        QMessageBox, "information",
        staticmethod(lambda *a, **k: None),
    )
    w = HelpView(store=store)
    try:
        w.set_device("/dev/sdb")
        w._report_problem()
    finally:
        w.deleteLater()
    assert captured["device_path"] == "/dev/sdb"


@requires_qt
def test_help_view_report_falls_back_to_first_device(tmp_path, monkeypatch):
    """Без выбора (set_device не вызывался) — первый диск из списка."""
    from ui.views.help_view import HelpView
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    import core.diagnostic_bundle as db

    store = DeviceStateStore()
    for p in ("/dev/sda", "/dev/sdb"):
        store._devices[p] = DeviceSnapshot(
            path=p, model="M", health_status="Good",
        )

    captured = {}
    real = db.build_bundle

    def spy(device_path, **kw):
        captured["device_path"] = device_path
        return real(device_path, **kw)

    monkeypatch.setattr(db, "build_bundle", spy)
    out = tmp_path / "report.zip"
    monkeypatch.setattr(
        QFileDialog, "getSaveFileName",
        staticmethod(lambda *a, **k: (str(out), "ZIP-архив (*.zip)")),
    )
    monkeypatch.setattr(
        QMessageBox, "information",
        staticmethod(lambda *a, **k: None),
    )
    w = HelpView(store=store)
    try:
        w._report_problem()
    finally:
        w.deleteLater()
    assert captured["device_path"] == "/dev/sda"
