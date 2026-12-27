"""Значки разделов есть без системной темы, мелкий текст читается."""

import pytest
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication

from core.theme import _dark_palette, _light_palette
from ui.main_window import _get_sections, _section_icon
from ui.theme_helpers import themed

app = QApplication.instance() or QApplication([])


def test_every_section_has_bundled_icon():
    for idx, label in _get_sections():
        assert not _section_icon(idx).pixmap(20, 20).isNull(), label


def _luminance(color: str) -> float:
    parts = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
             for c in QColor(color).getRgbF()[:3]]
    return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]


@pytest.mark.parametrize("palette", [_dark_palette, _light_palette])
@pytest.mark.parametrize("source", ["#555", "#34495e", "#1b2631", "#566573"])
def test_text_is_readable_on_window(palette, source):
    old = app.palette()
    app.setPalette(palette())
    try:
        text = themed(f"color: {source};").split(":")[1].strip(" ;")
        window = palette().window().color().name()
        hi, lo = sorted((_luminance(text), _luminance(window)), reverse=True)
        assert (hi + 0.05) / (lo + 0.05) >= 4.5
    finally:
        app.setPalette(old)


@pytest.mark.parametrize("before, after", [
    (_dark_palette, _light_palette), (_light_palette, _dark_palette)])
def test_open_screens_follow_theme_change(before, after):
    """Карточка, открытая до смены темы, выглядит как открытая после неё."""
    from PyQt6.QtWidgets import QLabel

    from ui.theme_helpers import retheme_widgets, theme_colours

    qss = ("QFrame { background: #ffffff; border: 1px solid #dce0e5; color: #2c3e50; }"
           "QFrame:hover { background: #f8f9fa; color: #7f8c8d; }")
    html = "<span style='color:#c0392b'>x</span>"
    old = app.palette()
    try:
        app.setPalette(before())
        label = QLabel(themed(html))
        label.setStyleSheet(themed(qss))
        colours = theme_colours()
        app.setPalette(after())
        assert label.styleSheet() != themed(qss)
        retheme_widgets(colours)
        assert label.styleSheet() == themed(qss)
        assert label.text() == themed(html)
    finally:
        app.setPalette(old)
        label.deleteLater()


@pytest.mark.parametrize("before, after", [
    (_dark_palette, _light_palette), (_light_palette, _dark_palette)])
def test_buttons_and_selected_history_row_follow_theme(before, after):
    from PyQt6.QtGui import QPalette
    from PyQt6.QtWidgets import QPushButton

    from ui.theme_helpers import (
        primary_button_qss, retheme_widgets, semantic, theme_colours)
    from core.check_explain import explain
    from ui.views.check_history_view import _ResultItem

    row_data = {"kind": "short", "result": "ok", "connected": True}
    bases = ("#27ae60", "#f39c12", "#c0392b", "#2980b9", "#8e44ad")
    old = app.palette()
    buttons = [QPushButton() for _ in bases]
    row = None
    try:
        app.setPalette(before())
        for button, base in zip(buttons, bases):
            button.setStyleSheet(primary_button_qss(base))
        row = _ResultItem(row_data, explain(row_data))
        row.set_selected(True)
        row.show()
        colours = theme_colours()
        app.setPalette(after())
        retheme_widgets(colours)
        app.processEvents()
        for button, base in zip(buttons, bases):
            assert button.styleSheet() == primary_button_qss(base)
        text = row._disk.palette().color(QPalette.ColorRole.WindowText).name()
        assert text == semantic("highlight_text")
    finally:
        app.setPalette(old)
        for widget in (*buttons, row):
            if widget is not None:
                widget.deleteLater()


def test_light_sidebar_text_is_readable():
    from ui.theme_helpers import sidebar_qss
    import re
    old = app.palette()
    try:
        for palette in (_light_palette, _dark_palette):
            app.setPalette(palette())
            for name in ("#sidebarHeader", "QListWidget#navList {"):
                body = sidebar_qss().split(name, 1)[1].split("}")[0]
                bg = re.search(r"background: (#\w+)", body).group(1)
                fg = re.search(r"[ ;{]color: (#\w+)", body).group(1)
                hi, lo = sorted((_luminance(fg), _luminance(bg)), reverse=True)
                assert (hi + 0.05) / (lo + 0.05) >= 4.5, name
    finally:
        app.setPalette(old)
