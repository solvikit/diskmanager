"""CheckCard — карточка проверки на вкладке «Диагностика» (D2).

Заменяет повторяющийся код ``QGroupBox`` + описание + статус в ``_build_*_group``.
Шаблон: заголовок-вопрос, строка «зачем», метки-таблетки, одна главная кнопка,
«Ещё действия» (меню), статус-строка с цветом и значком, свёрнутые подробности.
"""
from __future__ import annotations

from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction
from PyQt6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import N_, _
from ui.theme_helpers import semantic
from ui.widgets.collapsible import Collapsible

# level → (значок, семантическая роль цвета, слово)
_LEVELS = {
    "ok":        ("✓", "ok", N_("в порядке")),
    "info":      ("ℹ", "info", N_("информация")),
    "attention": ("⚠", "warn", N_("замечания")),
    "problem":   ("✗", "error", N_("проблема")),
    "unknown":   ("?", "muted", N_("нет данных")),
    "busy":      ("⟳", "info", N_("идёт проверка")),
}

_PILL_STYLE = (
    "QLabel { border: 1px solid %(c)s; border-radius: 8px; "
    "padding: 1px 8px; font-size: 11px; color: %(c)s; }"
)


def _pill(text: str, role: str) -> QLabel:
    lab = QLabel(text)
    lab.setStyleSheet(_PILL_STYLE % {"c": semantic(role)})
    return lab


class CardAction:
    """Хэндл видимого действия карточки — тот же API, что у QAction
    (setEnabled/isEnabled/setVisible/isVisible/setToolTip), но скрывает
    и показывает всю строку «кнопка + пояснение»."""

    def __init__(self, row: QWidget, button: QPushButton) -> None:
        self._row = row
        self._btn = button

    def setEnabled(self, on: bool) -> None:
        self._btn.setEnabled(on)

    def isEnabled(self) -> bool:
        return self._btn.isEnabled()

    def setVisible(self, on: bool) -> None:
        self._row.setVisible(on)

    def isVisible(self) -> bool:
        # логическая видимость как у QAction — без учёта предков
        return not self._row.isHidden()

    def setToolTip(self, text: str) -> None:
        self._btn.setToolTip(text)


class CheckCard(QFrame):
    def __init__(self, title: str, why: str, *, safe: bool = True,
                 safe_label: str = "", duration: str = "",
                 needs_root: bool = False,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        lay.setSpacing(6)

        head = QLabel(f"<b>{title}</b>", self)
        head.setObjectName("card_title")
        head.setTextFormat(Qt.TextFormat.RichText)
        head.setWordWrap(True)
        lay.addWidget(head)

        if why:
            why_lab = QLabel(why, self)
            why_lab.setWordWrap(True)
            why_lab.setStyleSheet(f"color: {semantic('muted')};")
            lay.addWidget(why_lab)

        pills = QHBoxLayout()
        pills.setSpacing(6)
        # safe_label — честная замена стандартной метки, когда ни
        # «Безопасно», ни «Меняет настройки» не подходят (проверка
        # флешки пишет тестовые файлы, не настройки).
        safe_text = safe_label or (
            _("Безопасно") if safe else _("Меняет настройки"))
        self._pill_widgets = [_pill(safe_text, "ok" if safe else "warn")]
        # Метка времени всегда существует — set_duration() обновляет её
        # по снимку диска (оценки estimate_step_seconds, D4).
        self._duration_pill = _pill(duration, "muted")
        self._duration_pill.setVisible(bool(duration))
        self._pill_widgets.append(self._duration_pill)
        if needs_root:
            self._pill_widgets.append(
                _pill(_("нужны права администратора"), "warn"))
        for p in self._pill_widgets:
            pills.addWidget(p)
        pills.addStretch(1)
        lay.addLayout(pills)

        # статус-строка: значок + слово/заголовок + пояснение + действия
        self._result_box = QFrame(self)
        res_lay = QVBoxLayout(self._result_box)
        res_lay.setContentsMargins(0, 0, 0, 0)
        res_lay.setSpacing(2)
        row = QHBoxLayout()
        self._icon = QLabel("", self._result_box)
        self._icon.setFixedWidth(20)
        self._icon.setStyleSheet("font-weight: 700; font-size: 15px;")
        row.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        self._result_lab = QLabel(_("Не проверялось"), self._result_box)
        self._result_lab.setWordWrap(True)
        row.addWidget(self._result_lab, 1)
        res_lay.addLayout(row)
        self._actions_lab = QLabel("", self._result_box)
        self._actions_lab.setWordWrap(True)
        self._actions_lab.setContentsMargins(20, 0, 0, 0)
        res_lay.addWidget(self._actions_lab)
        self._level = ""
        lay.addWidget(self._result_box)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self._primary: Optional[QPushButton] = None
        self._more = QToolButton(self)
        self._more.setText(_("Ещё действия") + " ▸")
        self._more.setAccessibleName(_("Ещё действия"))
        self._more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._more_menu = QMenu(self._more)
        self._more.setMenu(self._more_menu)
        self._more.setVisible(False)
        btn_row.addStretch(1)
        lay.addLayout(btn_row)
        self._btn_row = btn_row

        self._details = Collapsible(_("Технические подробности"), parent=self)
        self._details.setVisible(False)
        self._details_lab = QLabel("")
        self._details_lab.setWordWrap(True)
        self._details_lab.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        self._details_lab.setStyleSheet(
            f"color: {semantic('muted')}; font-family: monospace;")
        lay.addWidget(self._details)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_primary(self, text: str, on_click: Callable[[], None]) -> QPushButton:
        """Одна главная кнопка карточки."""
        if self._primary is None:
            self._primary = QPushButton(text, self)
            self._btn_row.insertWidget(0, self._primary)
            self._btn_row.insertWidget(1, self._more)
        else:
            self._primary.setText(text)
            try:
                self._primary.clicked.disconnect()
            except TypeError:
                pass
        self._primary.setAccessibleName(text)
        self._primary.clicked.connect(on_click)
        return self._primary

    def add_more_action(self, text: str,
                        on_click: Callable[[], None]) -> QAction:
        """Действие в меню «Ещё действия». Возвращает QAction — вызывающий
        код управляет enabled/visible (условные действия)."""
        act = self._more_menu.addAction(text, on_click)
        self._more.setVisible(True)
        return act

    def add_action_row(self, text: str, desc: str,
                       on_click: Callable[[], None]) -> "CardAction":
        """Доп. действие прямо в теле карточки: кнопка + пояснение рядом.
        Видно сразу — пользователю не нужно открывать меню и гадать,
        что там спрятано."""
        row_w = QWidget(self)
        row = QHBoxLayout(row_w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        btn = QPushButton(text, row_w)
        btn.setAccessibleName(text)
        btn.clicked.connect(on_click)
        lab = QLabel(desc, row_w)
        lab.setWordWrap(True)
        lab.setStyleSheet(
            f"color: {semantic('muted')}; font-size: 11px;")
        row.addWidget(btn)
        row.addWidget(lab, 1)
        self.insert_body_widget(row_w, before_details=True)
        return CardAction(row_w, btn)

    def insert_body_widget(self, widget: QWidget, *,
                           before_details: bool = False) -> None:
        """Вставить свой виджет в тело карточки: по умолчанию перед блоком
        результата, при before_details=True — перед свёрнутыми
        подробностями (внизу карточки)."""
        anchor = self._details if before_details else self._result_box
        lay = self.layout()
        idx = lay.indexOf(anchor)
        if idx < 0:
            lay.addWidget(widget)
        else:
            lay.insertWidget(idx, widget)

    def set_result(self, level: str, title: str, meaning: str = "",
                   actions: tuple | list = ()) -> None:
        """Вывод простыми словами: значок + слово + пояснение + «что делать»."""
        icon, role, word = _LEVELS.get(level, _LEVELS["unknown"])
        self._level = level
        self._icon.setText(icon)
        self._icon.setStyleSheet(
            f"color: {semantic(role)}; font-weight: 700; font-size: 15px;")
        parts = [f"<b>{title}</b>"]
        if meaning:
            parts.append(meaning)
        self._result_lab.setTextFormat(Qt.TextFormat.RichText)
        self._result_lab.setText("<br>".join(parts))
        self._result_lab.setStyleSheet(f"color: {semantic(role)};")
        self._actions_lab.setText(
            "\n".join(f"• {a}" for a in actions))
        self._actions_lab.setHidden(not actions)
        if self._primary is not None:
            self._primary.setEnabled(True)

    def set_duration(self, text: str) -> None:
        """Обновить метку времени — оценка шага по снимку диска
        (``core.full_check.estimate_step_seconds``, D4)."""
        self._duration_pill.setText(text)
        self._duration_pill.setVisible(bool(text))

    def set_result_visible(self, visible: bool) -> None:
        """Показать/скрыть встроенную статус-строку результата.

        Блоки, переведённые на CheckCard в D4, выводят статус
        собственным StatusLine в теле карточки — встроенная строка
        «Не проверялось» им не нужна."""
        self._result_box.setVisible(visible)

    def set_details(self, text: str) -> None:
        """Свёрнутый технический вывод."""
        self._details_lab.setText(text)
        if self._details.content() is not self._details_lab:
            self._details.set_content(self._details_lab)
        self._details.setVisible(bool(text))

    def set_busy(self, text: str) -> None:
        """«Идёт…» — главная кнопка неактивна."""
        icon, role, _word = _LEVELS["busy"]
        self._level = "busy"
        self._icon.setText(icon)
        self._icon.setStyleSheet(
            f"color: {semantic(role)}; font-weight: 700; font-size: 15px;")
        self._result_lab.setText(text)
        self._actions_lab.setHidden(True)
        if self._primary is not None:
            self._primary.setEnabled(False)

    def clear_result(self) -> None:
        """Вернуть статус-строку в «Не проверялось» и скрыть подробности."""
        self._level = ""
        self._icon.setText("")
        self._result_lab.setStyleSheet("")
        self._result_lab.setText(_("Не проверялось"))
        self._actions_lab.setText("")
        self._actions_lab.setHidden(True)
        self.set_details("")
        if self._primary is not None:
            # set_busy отключал кнопку; если ответ пришёл после смены
            # диска и был отброшен по гену — кнопка не должна остаться мёртвой
            self._primary.setEnabled(True)

    # --- introspection (тесты и вкладка) ---------------------------------

    def pill_texts(self) -> list[str]:
        return [p.text() for p in self._pill_widgets]

    def result_text(self) -> str:
        parts = [self._result_lab.text()]
        if not self._actions_lab.isHidden():
            parts.append(self._actions_lab.text())
        return "\n".join(parts)

    def result_level(self) -> str:
        return self._level

    def result_icon(self) -> str:
        return self._icon.text()

    def more_button(self) -> QToolButton:
        return self._more

    def details_button(self) -> QToolButton:
        return self._details.button()

    def details_visible(self) -> bool:
        return self._details.is_expanded() and self._details.content() is not None

    def details_text(self) -> str:
        return self._details_lab.text()
