"""ui/widgets/wizard.py — shared guided-wizard frame for dangerous operations (W3).

Steps run left to right. «Далее» is enabled only while the current step's
``can_continue()`` returns True; a step asks for a re-check by emitting
``changed``. Per-step hooks:

- ``title``     — breadcrumb label.
- ``next_text`` — optional footer label («Начать ремонт», «Остановить»…).
- ``on_enter()`` — called every time the step becomes current.
- ``on_next()`` — optional; return True to advance, False to stay (e.g. a
  stop-button step consumes the click).
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.i18n import _
from ui.theme_helpers import semantic

logger = logging.getLogger(__name__)

# Semantic role names, resolved per call so the active palette is honoured.
_TONE_STYLES = {
    "warn": ("warn_bg", "warn", "⚠"),
    "danger": ("error_bg", "error", "✗"),
    "ok": ("ok_bg", "ok", "✓"),
    "info": ("info_bg", "info", "ℹ"),
}
_STATE_ICONS = {"ok": "✓", "warn": "⚠", "fail": "✗", "pending": "•"}
_STATE_ROLES = {"ok": "ok", "warn": "warn", "fail": "error", "pending": "muted"}


class WizardStep(QWidget):
    """One wizard page. Recompute gate via ``changed`` signal."""

    changed = pyqtSignal()

    title: str = ""
    next_text: Optional[str] = None  # footer label override for this step

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._wizard: Optional["GuidedWizard"] = None

    def can_continue(self) -> bool:
        return True

    def can_go_back(self) -> bool:
        """False блокирует «Назад» (например, пока идёт операция)."""
        return True

    def on_enter(self) -> None:
        """Called every time this step becomes visible."""

    def on_next(self) -> bool:
        """Consume the footer «Далее» click. True → advance, False → stay."""
        return True


class GuidedWizard(QDialog):
    """Sequential wizard: «Далее» активна, только когда step.can_continue() == True."""

    def __init__(self, title: str, steps: list[WizardStep], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        if not steps:
            raise ValueError("GuidedWizard needs at least one step")
        self._steps = steps
        for s in steps:
            s._wizard = self
            s.changed.connect(self._refresh_nav)

        self.setWindowTitle(title)
        self.resize(760, 560)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(10)

        header = QLabel(title)
        header.setStyleSheet("font-size: 18px; font-weight: 700;")
        root.addWidget(header)

        self._counter = QLabel()
        self._counter.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        root.addWidget(self._counter)

        self._crumbs = QLabel()
        self._crumbs.setTextFormat(Qt.TextFormat.RichText)
        self._crumbs.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        root.addWidget(self._crumbs)

        self._stack = QStackedWidget()
        for s in steps:
            self._stack.addWidget(s)
        root.addWidget(self._stack, 1)

        footer = QHBoxLayout()
        self.cancel_button = QPushButton(_("Отмена"))
        self.cancel_button.clicked.connect(self.reject)
        footer.addWidget(self.cancel_button)
        footer.addStretch(1)
        self.back_button = QPushButton(_("Назад"))
        self.back_button.clicked.connect(self._on_back)
        footer.addWidget(self.back_button)
        self.next_button = QPushButton(_("Далее"))
        self.next_button.setDefault(True)
        self.next_button.clicked.connect(self._on_next)
        footer.addWidget(self.next_button)
        root.addLayout(footer)

        self._index = 0
        self._show_step(0)

    # ------------------------------------------------------------------
    @property
    def current_step(self) -> WizardStep:
        return self._steps[self._index]

    @property
    def step_index(self) -> int:
        return self._index

    def _show_step(self, index: int) -> None:
        self._index = index
        self._stack.setCurrentWidget(self._steps[index])
        crumbs = []
        for i, s in enumerate(self._steps):
            name = s.title or str(i + 1)
            label = f"{i + 1}. {name}"
            if i < index:
                crumbs.append(
                    f'<span style="color:{semantic("muted")}">✓ {label}</span>')
            elif i == index:
                crumbs.append(
                    f'<b style="color:{semantic("link")}">{label}</b>')
            else:
                crumbs.append(
                    f'<span style="color:{semantic("muted")}">{label}</span>')
        self._crumbs.setText(" — ".join(crumbs))
        self._refresh_nav()
        self._steps[index].on_enter()

    def _refresh_nav(self) -> None:
        step = self.current_step
        last = self._index == len(self._steps) - 1
        self._counter.setText(_("Шаг {n} из {m}").format(n=self._index + 1, m=len(self._steps)))
        self.back_button.setVisible(self._index > 0)
        self.back_button.setEnabled(step.can_go_back())
        self.next_button.setText(step.next_text or (_("Готово") if last else _("Далее")))
        self.next_button.setEnabled(step.can_continue())

    def _on_back(self) -> None:
        if self._index > 0 and self.current_step.can_go_back():
            self._show_step(self._index - 1)

    def _on_next(self) -> None:
        step = self.current_step
        if not step.can_continue():
            self._refresh_nav()
            return
        if not step.on_next():
            self._refresh_nav()
            return
        if self._index == len(self._steps) - 1:
            self.accept()
        else:
            self._show_step(self._index + 1)

    def go_to(self, index: int) -> None:
        """Jump to a step (used by the run step after finishing)."""
        if 0 <= index < len(self._steps):
            self._show_step(index)


def risk_box(title: str, items: list[str], tone: str = "warn") -> QFrame:
    """Colored box: bold title + bullet list. tone: warn|danger|ok|info."""
    bg_role, fg_role, icon = _TONE_STYLES.get(tone, _TONE_STYLES["warn"])
    bg, fg = semantic(bg_role), semantic(fg_role)
    frame = QFrame()
    frame.setFrameShape(QFrame.Shape.StyledPanel)
    frame.setStyleSheet(
        f"QFrame {{ background: {bg}; border: 1px solid {fg}; border-radius: 6px; }}"
    )
    lay = QVBoxLayout(frame)
    head = QLabel(f"{icon}  <b>{title}</b>")
    head.setTextFormat(Qt.TextFormat.RichText)
    head.setStyleSheet(f"color: {fg}; border: none;")
    head.setWordWrap(True)
    lay.addWidget(head)
    for item in items:
        lab = QLabel(f"• {item}")
        lab.setWordWrap(True)
        lab.setStyleSheet("border: none;")
        lay.addWidget(lab)
    return frame


def check_row(state: str, text: str, action: Optional[QPushButton] = None) -> QHBoxLayout:
    """One safety-check line: status icon + text + optional fix button.

    state: ok | warn | fail | pending.
    """
    row = QHBoxLayout()
    icon = QLabel(_STATE_ICONS.get(state, "•"))
    icon.setStyleSheet(
        f"color: {semantic(_STATE_ROLES.get(state, 'muted'))};"
        " font-weight: 700; font-size: 16px;"
    )
    icon.setFixedWidth(22)
    row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
    lab = QLabel(text)
    lab.setWordWrap(True)
    row.addWidget(lab, 1)
    if action is not None:
        row.addWidget(action, 0, Qt.AlignmentFlag.AlignTop)
    return row
