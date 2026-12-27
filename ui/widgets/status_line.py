"""ui/widgets/status_line.py — строка статуса «значок + текст + цвет».

Выделено из DiagnosticsByTypeView для переиспользования панелями
(правило экранов W2).
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtWidgets import QHBoxLayout, QLabel, QWidget
from PyQt6.QtGui import QIcon

from ui.theme_helpers import semantic


class StatusLine(QWidget):
    """Статус = значок + текст + цвет (правило экранов W2)."""

    _ICONS = {
        "ok": "emblem-success",
        "warn": "emblem-warning",
        "error": "emblem-error",
    }
    _COLOR_ROLE = {"ok": "ok", "warn": "warn", "error": "error", "info": "muted"}

    def __init__(self, accessible_name: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._level = "info"
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self._icon = QLabel()
        self._icon.setFixedSize(16, 16)
        self._icon.setVisible(False)
        self._text = QLabel("")
        self._text.setWordWrap(True)
        self._text.setAccessibleName(accessible_name)
        row.addWidget(self._icon)
        row.addWidget(self._text, stretch=1)

    def set_status(self, level: str, text: str) -> None:
        self._level = level
        icon_name = self._ICONS.get(level, "")
        if icon_name:
            pm = QIcon.fromTheme(icon_name).pixmap(16, 16)
            self._icon.setPixmap(pm)
            self._icon.setVisible(not pm.isNull())
        else:
            self._icon.clear()
            self._icon.setVisible(False)
        color = semantic(self._COLOR_ROLE.get(level, "muted"))
        self._text.setStyleSheet(f"color: {color}; font-size: 12px;")
        self._text.setText(text)

    def text(self) -> str:
        return self._text.text()

    def level(self) -> str:
        return self._level
