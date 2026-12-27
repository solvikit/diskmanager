"""ui/widgets/collapsible.py — сворачиваемый блок с ленивым содержимым (W2).

Заголовок — ``QToolButton`` со стрелкой (вправо — свёрнуто, вниз — раскрыто).
Вложенный виджет создаётся фабрикой при первом раскрытии и дальше
переиспользуется: фабрика вызывается не более одного раза.
"""

from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QSizePolicy, QToolButton, QVBoxLayout, QWidget

from ui.theme_helpers import themed


class Collapsible(QWidget):
    """Секция «заголовок + скрываемое содержимое».

    ``factory`` — callable без аргументов, возвращающий виджет содержимого.
    Вызывается лениво при первом раскрытии; созданный виджет доступен
    через ``content()``.
    """

    toggled = pyqtSignal(bool)

    def __init__(
        self,
        title: str,
        factory: Optional[Callable[[], QWidget]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._factory = factory
        self._content: Optional[QWidget] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)

        self._button = QToolButton(self)
        self._button.setText(title)
        self._button.setAccessibleName(title)
        self._button.setCheckable(True)
        self._button.setChecked(False)
        self._title = title
        self._button.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self._update_arrow(False)
        self._button.setSizePolicy(
            # Без иконки широкая кнопка ставит текст по центру
            QSizePolicy.Policy.Fixed if self.isRightToLeft()
            else QSizePolicy.Policy.Expanding,
            QSizePolicy.Policy.Fixed,
        )
        self._button.setStyleSheet(themed(
            "QToolButton { border: none; font-weight: bold; "
            "padding: 6px; text-align: left; font-size: 13px; }"
        ))
        self._button.toggled.connect(self._on_toggled)
        layout.addWidget(self._button)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def button(self) -> QToolButton:
        """Кнопка-заголовок секции."""
        return self._button

    def content(self) -> Optional[QWidget]:
        """Виджет содержимого или ``None``, если он ещё не создан."""
        return self._content

    def is_expanded(self) -> bool:
        return self._button.isChecked()

    def set_expanded(self, expanded: bool) -> None:
        self._button.setChecked(expanded)

    def set_content(self, widget: QWidget) -> None:
        """Задать содержимое явно (альтернатива фабрике)."""
        if self._content is widget:
            return
        if self._content is not None:
            self.layout().removeWidget(self._content)
            self._content.setParent(None)
        self._content = widget
        self.layout().addWidget(widget)
        widget.setVisible(self.is_expanded())

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _update_arrow(self, expanded: bool) -> None:
        if self.isRightToLeft():
            # Справа налево Qt рисует стрелку у дальнего края — ставим символом
            self._button.setText(f"{'▾' if expanded else '◂'}  {self._title}")
            return
        self._button.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )

    def _on_toggled(self, checked: bool) -> None:
        self._update_arrow(checked)
        if checked and self._content is None and self._factory is not None:
            self._content = self._factory()
            if self._content is not None:
                self.layout().addWidget(self._content)
        if self._content is not None:
            self._content.setVisible(checked)
        self.toggled.emit(checked)
