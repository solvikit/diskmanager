"""Строка «Диск: [▾]  тип · подключение  вердикт» над разделами 1–4."""
from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import pyqtSignal, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QComboBox, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget)

from core.i18n import _
from ui.theme_helpers import semantic

# health_status → семантическая роль цвета (как в карточках сводки)
_HEALTH_DOT_ROLES = {
    "Good": "ok",
    "Caution": "warn",
    "Bad": "error",
    "Failed": "error",
    "ControllerFault": "text",
    "Unknown": "muted",
}


def _dot_icon(role: str) -> QIcon:
    """Цветной кружок статуса для пункта выпадающего списка."""
    pm = QPixmap(12, 12)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(semantic(role)))
    p.drawEllipse(1, 1, 10, 10)
    p.end()
    return QIcon(pm)


class DiskSelector(QWidget):
    """Один выбранный диск на все разделы; сигнал при смене."""

    device_changed = pyqtSignal(str)  # путь /dev/...

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        column = QVBoxLayout(self)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(2)
        row = QHBoxLayout()
        column.addLayout(row)
        row.addWidget(QLabel(_("Диск:")))
        self._combo = QComboBox()
        self._combo.setAccessibleName(_("Выбор диска"))
        self._combo.setMinimumWidth(260)
        row.addWidget(self._combo)
        self._kind = QLabel()
        self._kind.setStyleSheet(f"color: {semantic('muted')};")
        # Мета может сжиматься (обрезаться) — иначе длинная строка
        # выталкивает вердикт за правый край окна.
        self._kind.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._verdict = QLabel()
        row.addWidget(self._verdict)
        row.addStretch()
        # Отдельной строкой: рядом со списком ей не хватало ширины.
        column.addWidget(self._kind)
        self._combo.currentIndexChanged.connect(self._emit_current)

    def set_devices(self, items: list) -> None:
        """items: [(path, title)] или [(path, title, health_status)];
        при переданном статусе пункт получает цветной кружок.
        Выбор сохраняется, если путь остался."""
        current = self.current_device()
        self._combo.blockSignals(True)
        self._combo.clear()
        for item in items:
            path, title = item[0], item[1]
            health = item[2] if len(item) > 2 else None
            if health is None:
                self._combo.addItem(title, path)
            else:
                role = _HEALTH_DOT_ROLES.get(health, "muted")
                self._combo.addItem(_dot_icon(role), title, path)
        idx = self._combo.findData(current) if current else -1
        self._combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._combo.blockSignals(False)
        self._emit_current()

    def set_status(self, kind_text: str, verdict_text: str,
                   verdict_role: str = "") -> None:
        self._kind.setText(kind_text)
        self._verdict.setText(verdict_text)
        if verdict_role:
            self._verdict.setStyleSheet(
                f"color: {semantic(verdict_role)}; font-weight: bold;")
        else:
            self._verdict.setStyleSheet(f"color: {semantic('muted')};")

    def current_device(self) -> str:
        return self._combo.currentData() or ""

    def select_device(self, path: str) -> None:
        """Программно выбрать диск по пути; эмитит device_changed при смене."""
        idx = self._combo.findData(path)
        if idx >= 0 and idx != self._combo.currentIndex():
            self._combo.setCurrentIndex(idx)

    def _emit_current(self, *_args) -> None:
        path = self.current_device()
        if path:
            self.device_changed.emit(path)
