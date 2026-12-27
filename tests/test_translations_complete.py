"""Все языки: полнота переводов, подстановки, справка на каждом языке.

После правки текстов: `python3 scripts/i18n_update.py`, затем перевести пустые
строки в .po и запустить его ещё раз.
"""

from __future__ import annotations

import ast
import re
import string
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import i18n_update  # noqa: E402
import core.i18n as i18n  # noqa: E402
from core.help_topics import parse_topics  # noqa: E402

LANGS = i18n.SUPPORTED_LANGUAGES
HELP = ROOT / "resources" / "help"
CYRILLIC = re.compile("[А-Яа-яЁё]")


@pytest.fixture(scope="module")
def strings():
    return i18n_update.extract()


def _catalog(lang):
    """То, что реально увидит программа: из скомпилированного .mo."""
    t = i18n._load_translation(lang)
    return {k: v for k, v in t._catalog.items() if isinstance(k, str) and k}


def _fields(text):
    """Подстановки с форматом: {n}, {x:.1f}."""
    try:
        return sorted((f, spec or "", conv or "")
                      for _t, f, spec, conv in string.Formatter().parse(text)
                      if f is not None)
    except ValueError:   # фигурные скобки не для format()
        return None


@pytest.mark.parametrize("lang", LANGS)
def test_catalog_is_complete_and_compiled(lang, strings):
    mo = _catalog(lang)
    missing = [s for s in strings if not mo.get(s)]
    assert not missing, f"{lang}: нет перевода у {len(missing)}: {missing[:5]}"
    po = i18n_update.read_po(ROOT / f"locales/{lang}/LC_MESSAGES/diskmanager.po")
    assert po == mo, f"{lang}: .mo не пересобран — scripts/i18n_update.py"


@pytest.mark.parametrize("lang", LANGS)
def test_placeholders_survive_translation(lang, strings):
    mo = _catalog(lang)
    bad = [s for s in strings if "{" in s and _fields(s) != _fields(mo[s])]
    assert not bad, f"{lang}: {bad[:5]}"


@pytest.mark.parametrize("lang", [c for c in LANGS if c not in ("ru", "uk")])
def test_no_russian_left_in_translation(lang, strings):
    mo = _catalog(lang)
    bad = [s for s in strings if CYRILLIC.search(mo[s])]
    assert not bad, f"{lang}: {bad[:5]}"


def test_missing_translation_shows_english(monkeypatch):
    monkeypatch.setattr(i18n, "_current_language", i18n.get_language())
    monkeypatch.setattr(i18n, "_translation", None)
    i18n.set_language("de")
    monkeypatch.delitem(i18n._translation._catalog, "Диагностика")
    assert i18n._("Диагностика") == _catalog("en")["Диагностика"]


# --- справка ---------------------------------------------------------------

def _help(lang):
    return (HELP / f"{lang}.md").read_text(encoding="utf-8")


def _shape(md):
    return [re.match(r"(#+|\d+\.|-|\||```)?", ln).group(0) for ln in md.splitlines()]


def test_help_exists_for_every_language_only():
    assert {p.stem for p in HELP.glob("*.md")} == set(LANGS)


@pytest.mark.parametrize("lang", LANGS)
def test_help_has_same_structure_as_russian(lang):
    md, ru = _help(lang), _help("ru")
    assert "{{" not in md
    assert _shape(md) == _shape(ru)
    assert len(parse_topics(md)) == len(parse_topics(ru))
    code = re.compile(r"`[^`\n]+`|https?://[^)\s]+")
    assert sorted(code.findall(md)) == sorted(code.findall(ru))


@pytest.mark.parametrize("lang", LANGS)
def test_help_names_buttons_as_the_interface_does(lang, strings):
    """Переименовали кнопку — справка на всех языках должна это показать."""
    mo, md = _catalog(lang), _help(lang)
    labels = {b for b in re.findall(r"\*\*(.+?)\*\*", _help("ru"))
              if b in strings or b + ":" in strings}
    assert len(labels) >= 45
    lost = [b for b in labels
            if f"**{(mo.get(b) or mo[b + ':'][:-1]).strip()}**" not in md]
    assert not lost, f"{lang}: {lost}"


@pytest.mark.parametrize("lang", LANGS)
def test_help_view_opens_help_in_active_language(lang, monkeypatch):
    from ui.views import help_view
    monkeypatch.setattr(help_view, "get_language", lambda: lang)
    assert help_view.load_help_markdown(lang) == _help(lang)


@pytest.mark.parametrize("lang", sorted(LANGS))
def test_help_images_exist(lang):
    from ui.views.help_view import HelpView
    uris = re.findall(r"\]\((file://[^)]+)\)", HelpView._absolutize_images(_help(lang)))
    assert len(uris) == 2
    for uri in uris:
        path = Path(unquote(urlparse(uri).path))
        assert path.is_file() and path.parent.name == lang


def test_help_falls_back_to_english(monkeypatch):
    from ui.views import help_view
    assert help_view.load_help_markdown("xx") == _help("en")


# --- код -------------------------------------------------------------------

def test_no_untranslated_russian_in_ui():
    """Русский текст в ui/ — только внутри _()/N_(), docstring и логов."""
    bad = []
    for file in sorted((ROOT / "ui").rglob("*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8"))
        skip = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                skip.add(node.value)
            elif isinstance(node, ast.Call):
                f = node.func
                name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
                if name in ("_", "N_", "debug", "info", "warning", "error", "exception"):
                    owner = getattr(getattr(f, "value", None), "id", "")
                    if name in ("_", "N_") or "log" in owner.lower():
                        skip.update(ast.walk(node))
        bad += [f"{file.relative_to(ROOT)}:{n.lineno}: {n.value[:50]}"
                for n in ast.walk(tree)
                if isinstance(n, ast.Constant) and isinstance(n.value, str)
                and n not in skip and CYRILLIC.search(n.value)]
    assert not bad, "\n".join(bad)


def test_arabic_lines_starting_with_latin_keep_direction():
    """Qt берёт направление строки по первой букве — нужна метка RLM."""
    bad = []
    for text in _catalog("ar").values():
        for line in re.sub(r"\u2068[^\u2069]*\u2069|<[^>]*>", "", text).split("\n"):
            first = re.search(r"[A-Za-z\u200f\u0621-\u064a]", line)
            if (first and first[0].isascii()
                    and re.search(r"[\u0621-\u064a]", line)):
                bad.append(line)
    assert not bad, bad[:5]


def test_report_and_ai_answer_follow_language(monkeypatch):
    from core.check_explain import explain
    from core.check_report import to_html
    from core.llm_explain import build_prompt
    monkeypatch.setattr(i18n, "_current_language", "ar")
    monkeypatch.setattr(i18n, "_translation", i18n._load_translation("ar"))
    row = {"id": 1, "serial": "X", "device": "/dev/sda", "kind": "surface_scan",
           "result": "passed", "started_at": "2026-01-10T12:00:00+00:00",
           "poh": 5000, "source": "app", "model": "WD", "size_bytes": 10**12,
           "metrics": {}}
    assert 'lang="ar" dir="rtl"' in to_html(explain(row), row, [])
    assert build_prompt({}).endswith("العربية.")


@pytest.mark.parametrize("lang", ["ru", "de", "fr", "es", "ar"])
def test_recovery_tile_is_tall_enough_for_wrapped_text(lang, monkeypatch):
    from PyQt6.QtWidgets import QApplication, QGridLayout, QWidget
    app = QApplication.instance() or QApplication([])
    from ui.views.recovery_hub_view import _TileButton
    text = _catalog(lang)[
        "Исправляет ошибки записи. Пишет на диск — только после копии"]
    box = QWidget()
    grid = QGridLayout(box)
    tile = _TileButton("x", text)
    grid.addWidget(tile, 0, 0)
    grid.setRowStretch(1, 1)
    box.resize(260, 400)
    box.show()
    for _i in range(4):
        app.processEvents()
    label = tile._desc_lbl
    assert label.height() >= label.heightForWidth(label.width()) > 0


def test_tray_disk_path_stays_ltr_in_arabic():
    import logging
    from PyQt6.QtWidgets import QApplication
    from main import DiskManagerTray
    app = QApplication.instance() or QApplication([])  # noqa: F841
    before = i18n.get_language()
    i18n.set_language("ar")
    try:
        tray = DiskManagerTray(logging.getLogger("t"))
        tray.update_status_menu(["/dev/sda"], {"/dev/sda": "green"}, "")
        assert tray._status_menu.actions()[0].text() == "\u2066/dev/sda\u2069"
    finally:
        i18n.set_language(before)


@pytest.mark.parametrize("lang", [x for x in LANGS if x != "en"])
def test_launcher_and_password_prompt_are_translated(lang):
    """Ярлык и окно запроса пароля: у каждого языка все тексты, без повторов."""
    import xml.etree.ElementTree as ET
    desktop = (ROOT / "packaging/diskmanager.desktop").read_text(encoding="utf-8")
    for key in ("GenericName", "Comment", "Keywords"):
        assert len(re.findall(rf"^{key}\[{lang}\]=\S", desktop, re.M)) == 1, key
    policy = ET.parse(ROOT / "packaging/org.diskmanager.smartctl.policy").getroot()
    attr = "{http://www.w3.org/XML/1998/namespace}lang"
    for action in policy.iter("action"):
        for tag in ("description", "message"):
            texts = [e.text for e in action.findall(tag) if e.get(attr) == lang]
            assert len(texts) == 1 and texts[0].strip(), (action.get("id"), tag)


def test_metainfo_is_translated_and_rebuilt():
    """Готовый metainfo совпадает с шаблоном и packaging/po/*.po."""
    import xml.etree.ElementTree as ET
    attr = "{http://www.w3.org/XML/1998/namespace}lang"
    template = ET.parse(f"{i18n_update.METAINFO}.in").getroot()
    built = ET.parse(i18n_update.METAINFO).getroot()
    for path in ("summary", "description/p"):
        source = template.findtext(path)
        want = {None: source}
        for lang in LANGS:
            if lang != "en":
                po = i18n_update.read_po(i18n_update.PACKAGING / f"po/{lang}.po")
                want[lang] = po[source]
        got = {e.get(attr): e.text for e in built.findall(path)}
        assert got == want, f"{path}: запустите scripts/i18n_update.py"
