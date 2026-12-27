"""core/theme.py — Runtime theme application for DiskManager.

Supports three modes: system (default Qt palette), light, dark.
Call apply_theme(app, theme) once at startup and after settings change.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from PyQt6.QtWidgets import QApplication

from PyQt6.QtGui import QColor, QFont, QIcon, QPalette
from PyQt6.QtWidgets import QProxyStyle, QStyle

logger = logging.getLogger(__name__)


class _NoDialogButtonIconsStyle(QProxyStyle):
    """Прячет стандартные иконки кнопок диалогов (OK/Отмена/Да/Нет/…).

    Эти иконки берутся из системной иконки-темы ОС — на тёмном фоне
    приложения они тёмные и неразличимы. Текстовые подписи кнопок
    остаются и читаемы в любой теме.
    """

    _DIALOG_BUTTON_ICONS = frozenset(
        m for m in QStyle.StandardPixmap if m.name.startswith("SP_Dialog"))

    def standardIcon(self, standard_icon, option=None, widget=None):
        if standard_icon in self._DIALOG_BUTTON_ICONS:
            return QIcon()
        return super().standardIcon(standard_icon, option, widget)


def install_dialog_icon_filter(app: "QApplication") -> None:
    """Прокси-стиль поверх текущего: гасит иконки кнопок во всех
    стандартных диалогах Qt (QFileDialog, QMessageBox, QInputDialog…).

    Ставить до первого apply_theme: тогда QSS-стиль оборачивает прокси,
    и фильтр работает и под стилем из stylesheet."""
    if not isinstance(app.style(), _NoDialogButtonIconsStyle):
        app.setStyle(_NoDialogButtonIconsStyle(app.style()))

# ---------------------------------------------------------------------------
# Dark palette colours
# ---------------------------------------------------------------------------
_DARK_QSS = """
QWidget {
    background-color: #0e1621;
    color: #dde4ea;
}
QMainWindow, QDialog {
    background-color: #0e1621;
}
QMenuBar {
    background-color: #17212b;
    color: #dde4ea;
}
QMenuBar::item:selected {
    background-color: #242f3d;
}
QMenu {
    background-color: #17212b;
    color: #dde4ea;
    border: 1px solid #3a4b5e;
}
QMenu::item:selected {
    background-color: #2d6a9f;
}
QToolBar {
    background-color: #17212b;
    border: none;
}
QStatusBar {
    background-color: #17212b;
    color: #8a97a5;
}
QGroupBox {
    border: 1px solid #3a4b5e;
    border-radius: 4px;
    margin-top: 8px;
    color: #dde4ea;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
    color: #aac8e8;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit {
    background-color: #17212b;
    color: #dde4ea;
    border: 1px solid #3a4b5e;
    border-radius: 3px;
    padding: 2px 4px;
    selection-background-color: #2d6a9f;
}
QComboBox { padding-right: 20px; }
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox::down-arrow {
    image: url("@COMBO_ARROW@");
    width: 12px;
    height: 12px;
}
QComboBox QAbstractItemView {
    background-color: #17212b;
    color: #dde4ea;
    selection-background-color: #2d6a9f;
}
QPushButton {
    background-color: #242f3d;
    color: #dde4ea;
    border: 1px solid #3a4b5e;
    border-radius: 4px;
    padding: 4px 12px;
    /* QSS-кнопки по умолчанию выравнивают текст влево — центрируем явно */
    text-align: center;
}
QPushButton:hover {
    background-color: #2d3a4c;
}
QPushButton:pressed {
    background-color: #1b2531;
}
QPushButton:disabled {
    color: #5d6b7a;
    background-color: #17212b;
}
QCheckBox {
    color: #dde4ea;
    spacing: 6px;
}
QCheckBox::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid #3a4b5e;
    border-radius: 2px;
    background-color: #17212b;
}
QCheckBox::indicator:checked {
    background-color: #2d6a9f;
    border-color: #2d6a9f;
}
QRadioButton::indicator {
    width: 14px;
    height: 14px;
    border: 1px solid #5d6b7a;
    border-radius: 8px;
    background-color: #17212b;
}
QRadioButton::indicator:checked {
    background-color: qradialgradient(cx:0.5, cy:0.5, radius:0.5,
        fx:0.5, fy:0.5, stop:0.45 #ffffff, stop:0.55 #2d6a9f);
    border-color: #2d6a9f;
}
QScrollBar:vertical {
    background: #17212b;
    width: 10px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #3a4b5e;
    border-radius: 4px;
    min-height: 20px;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar:horizontal {
    background: #17212b;
    height: 10px;
}
QScrollBar::handle:horizontal {
    background: #3a4b5e;
    border-radius: 4px;
    min-width: 20px;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QTabWidget::pane {
    border: 1px solid #3a4b5e;
}
QTabBar::tab {
    background: #17212b;
    color: #9aa7b4;
    padding: 6px 14px;
    border: 1px solid #3a4b5e;
    border-bottom: none;
}
QTabBar::tab:selected {
    background: #0e1621;
    color: #dde4ea;
}
QHeaderView::section {
    background-color: #17212b;
    color: #dde4ea;
    border: 1px solid #3a4b5e;
    padding: 4px;
}
QTableWidget, QTreeWidget, QListWidget {
    background-color: #0e1621;
    color: #dde4ea;
    gridline-color: #26323f;
    alternate-background-color: #111a24;
}
QTableWidget::item:selected, QTreeWidget::item:selected, QListWidget::item:selected {
    background-color: #2d6a9f;
    color: white;
}
QLabel {
    color: #dde4ea;
}
QSplitter::handle {
    background-color: #3a4b5e;
}
QScrollArea {
    border: none;
}
QFrame[frameShape="6"] {
    border: 1px solid #3a4b5e;
    border-radius: 4px;
}
QFrame[frameShape="4"] { border: none; border-top: 1px solid #3a4b5e; }
QFrame[frameShape="5"] { border: none; border-left: 1px solid #3a4b5e; }
"""


def _frame_border_qss(border: str) -> str:
    """StyledPanel/HLine/VLine borders readable on dark palettes.

    The native style draws these frames with palette Dark/Light roles,
    which collapse into the background on dark themes — the QSS selector
    overrides just the frame shapes, not other widgets.
    """
    return (
        f'QFrame[frameShape="6"] {{ border: 1px solid {border};'
        " border-radius: 4px; }"
        f'QFrame[frameShape="4"] {{ border: none; border-top: 1px solid'
        f" {border}; }}"
        f'QFrame[frameShape="5"] {{ border: none; border-left: 1px solid'
        f" {border}; }}"
    )

_LIGHT_QSS = """
QWidget {
    background-color: #f5f5f5;
    color: #1a1a1a;
}
QGroupBox {
    border: 1px solid #ccc;
    border-radius: 4px;
    margin-top: 8px;
    color: #1a1a1a;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 8px;
    padding: 0 4px;
    color: #1a5276;
}
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QTextEdit, QPlainTextEdit {
    background-color: #ffffff;
    color: #1a1a1a;
    border: 1px solid #bbb;
    border-radius: 3px;
    padding: 2px 4px;
}
QComboBox { padding-right: 20px; }
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox::down-arrow {
    image: url("@COMBO_ARROW@");
    width: 12px;
    height: 12px;
}
QPushButton {
    background-color: #e8e8e8;
    color: #1a1a1a;
    border: 1px solid #bbb;
    border-radius: 4px;
    padding: 4px 12px;
    /* QSS-кнопки по умолчанию выравнивают текст влево — центрируем явно */
    text-align: center;
}
QPushButton:hover {
    background-color: #d8d8d8;
}
QHeaderView::section {
    background-color: #e8e8e8;
    color: #1a1a1a;
    border: 1px solid #ccc;
    padding: 4px;
}
QTableWidget, QTreeWidget, QListWidget {
    background-color: #ffffff;
    alternate-background-color: #f0f0f0;
    gridline-color: #ddd;
}
QTableWidget::item:selected, QTreeWidget::item:selected, QListWidget::item:selected {
    background-color: #2980b9;
    color: white;
}
"""


def _dark_palette() -> QPalette:
    """QPalette matching _DARK_QSS — keeps palette-derived helpers in sync."""
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#0e1621"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#dde4ea"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#17212b"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#111a24"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#dde4ea"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#242f3d"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#dde4ea"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#2d6a9f"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#3a4b5e"))
    pal.setColor(QPalette.ColorRole.Dark, QColor("#0a1016"))
    pal.setColor(QPalette.ColorRole.Link, QColor("#5dade2"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#5d6b7a"))
    pal.setColor(QPalette.ColorGroup.Disabled,
                 QPalette.ColorRole.WindowText, QColor("#5d6b7a"))
    pal.setColor(QPalette.ColorGroup.Disabled,
                 QPalette.ColorRole.Text, QColor("#5d6b7a"))
    pal.setColor(QPalette.ColorGroup.Disabled,
                 QPalette.ColorRole.ButtonText, QColor("#5d6b7a"))
    return pal


def _light_palette() -> QPalette:
    """QPalette matching _LIGHT_QSS."""
    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window, QColor("#f5f5f5"))
    pal.setColor(QPalette.ColorRole.WindowText, QColor("#1a1a1a"))
    pal.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#f0f0f0"))
    pal.setColor(QPalette.ColorRole.Text, QColor("#1a1a1a"))
    pal.setColor(QPalette.ColorRole.Button, QColor("#e8e8e8"))
    pal.setColor(QPalette.ColorRole.ButtonText, QColor("#1a1a1a"))
    pal.setColor(QPalette.ColorRole.Highlight, QColor("#2980b9"))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
    pal.setColor(QPalette.ColorRole.Mid, QColor("#bbbbbb"))
    pal.setColor(QPalette.ColorRole.Dark, QColor("#808080"))
    pal.setColor(QPalette.ColorRole.Link, QColor("#1a5276"))
    pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#808080"))
    pal.setColor(QPalette.ColorGroup.Disabled,
                 QPalette.ColorRole.WindowText, QColor("#9e9e9e"))
    pal.setColor(QPalette.ColorGroup.Disabled,
                 QPalette.ColorRole.Text, QColor("#9e9e9e"))
    pal.setColor(QPalette.ColorGroup.Disabled,
                 QPalette.ColorRole.ButtonText, QColor("#9e9e9e"))
    return pal


_BASE_POINT_SIZE = None


def apply_font_scale(app: "QApplication", scale_percent: int = 100) -> None:
    """Масштаб шрифта приложения: база = системный размер + 1pt.

    База фиксируется один раз — повторные вызовы (смена настроек/темы)
    не накапливают рост.
    """
    global _BASE_POINT_SIZE
    f = app.font()
    if _BASE_POINT_SIZE is None:
        _BASE_POINT_SIZE = f.pointSizeF() if f.pointSizeF() > 0 else 10.0
    nf = QFont(f)
    nf.setPointSizeF((_BASE_POINT_SIZE + 1.0) * scale_percent / 100.0)
    app.setFont(nf)


def apply_theme(app: "QApplication", theme: str,
                font_scale: int = 100) -> None:
    """Apply theme to the QApplication instance.

    Sets BOTH the widget stylesheet and the QPalette so palette-derived
    helpers (ui/theme_helpers.semantic) agree with what is on screen.

    Args:
        app: The running QApplication.
        theme: One of 'system', 'light', 'dark'.
        font_scale: font size multiplier in percent (100 = default).
    """
    theme = (theme or "system").lower().strip()
    apply_font_scale(app, font_scale)
    res_dir = Path(__file__).resolve().parent.parent / "resources"
    if theme == "dark":
        qss = _DARK_QSS.replace(
            "@COMBO_ARROW@", str(res_dir / "combo-arrow-dark.svg"))
        app.setPalette(_dark_palette())
        app.setStyleSheet(qss)
        logger.info("Theme applied: dark")
    elif theme == "light":
        qss = _LIGHT_QSS.replace(
            "@COMBO_ARROW@", str(res_dir / "combo-arrow-light.svg"))
        app.setPalette(_light_palette())
        app.setStyleSheet(qss)
        logger.info("Theme applied: light")
    else:
        # A default-constructed palette has resolveMask == 0: Qt clears
        # every explicit role, so widgets fall back to the platform
        # palette and keep following OS colour-scheme changes (unlike
        # copying a snapshot, which freezes it).
        app.setPalette(QPalette())
        pal = app.palette()
        window = pal.color(QPalette.ColorRole.Window)
        if window.lightness() < 128:
            # System dark theme: native frame borders are invisible —
            # patch only frame shapes, keeping all other styling native.
            text = pal.color(QPalette.ColorRole.WindowText)
            mix = lambda a, b: a + (b - a) * 45 // 100
            border = QColor(mix(window.red(), text.red()),
                            mix(window.green(), text.green()),
                            mix(window.blue(), text.blue()))
            app.setStyleSheet(_frame_border_qss(border.name()))
        else:
            app.setStyleSheet("")
        logger.info("Theme applied: system (default)")
