"""Тёмный confirm-диалог: регрессии на иконки и ответ кнопок."""
import sys

import pytest

pytest.importorskip("PyQt6")


_APP = None


def _app():
    """QApplication-синглтон — PyQt-обёртка должна жить, иначе C++-объект
    уничтожается сборщиком и следующий QWidget падает с abort."""
    global _APP
    from PyQt6.QtWidgets import QApplication
    if _APP is None:
        _APP = QApplication.instance() or QApplication(sys.argv)
    return _APP


def _icon_style_on():
    """Включаем SH_DialogButtonBox_ButtonsHaveIcons — стили с платформенными
    иконками кнопок (именно они невидимы в тёмной теме)."""
    from PyQt6.QtWidgets import QProxyStyle, QStyle

    class _IconStyle(QProxyStyle):
        def styleHint(self, hint, option=None, widget=None, returnData=None):
            if hint == QStyle.StyleHint.SH_DialogButtonBox_ButtonsHaveIcons:
                return 1
            return super().styleHint(hint, option, widget, returnData)

    app = _app()
    style = _IconStyle("Fusion")
    app.setStyle(style)
    app._test_icon_style = style  # PyQt: держим Python-ссылку, иначе UAF


def test_question_buttons_have_no_platform_icons(monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from ui.widgets import message_box

    _icon_style_on()
    captured = {}

    def _exec(self):
        captured["icons"] = [b.icon().isNull() for b in self.buttons()]
        captured["texts"] = [b.text() for b in self.buttons()]
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "exec", _exec)
    reply = message_box.question(None, "t", "t")
    assert reply == QMessageBox.StandardButton.Yes
    assert captured["icons"] and all(captured["icons"])
    # Переведённые метки кнопок на месте
    assert any("Да" in t or "Yes" in t for t in captured["texts"])


def test_question_returns_clicked_button(monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from ui.widgets import message_box

    _app()
    monkeypatch.setattr(
        QMessageBox, "exec",
        lambda self: QMessageBox.StandardButton.No)
    reply = message_box.question(None, "t", "t")
    assert reply == QMessageBox.StandardButton.No
