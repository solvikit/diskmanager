"""GuidedWizard frame contract (W3 common skeleton)."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QLabel, QVBoxLayout

_app = QApplication.instance() or QApplication(sys.argv)


def _step(title: str, can: bool = True):
    from ui.widgets.wizard import WizardStep

    step = WizardStep()
    step.title = title
    step._can = can
    step.entered = 0
    step.can_continue = lambda: step._can
    step.on_enter = lambda: setattr(step, "entered", step.entered + 1)
    lay = QVBoxLayout(step)
    lay.addWidget(QLabel(title))
    return step


def _wizard(steps):
    from ui.widgets.wizard import GuidedWizard

    return GuidedWizard("Тест", steps)


def test_next_disabled_until_can_continue():
    s1 = _step("Шаг 1")
    s2 = _step("Шаг 2")
    w = _wizard([s1, s2])
    assert w.next_button.isEnabled()
    s1._can = False
    s1.changed.emit()
    QApplication.processEvents()
    assert not w.next_button.isEnabled()
    s1._can = True
    s1.changed.emit()
    QApplication.processEvents()
    assert w.next_button.isEnabled()
    w.deleteLater()


def test_on_enter_called_on_show_and_next_advances():
    s1 = _step("Шаг 1")
    s2 = _step("Шаг 2")
    w = _wizard([s1, s2])
    w.show()
    QApplication.processEvents()
    assert s1.entered == 1
    w.next_button.click()
    QApplication.processEvents()
    assert s2.entered == 1
    # back returns to step 1 and calls on_enter again
    w.back_button.click()
    QApplication.processEvents()
    assert s1.entered == 2
    w.close()
    w.deleteLater()


def test_last_step_next_accepts():
    s1 = _step("Шаг 1")
    w = _wizard([s1])
    assert w.next_button.text()  # any label (Готово)
    w.next_button.click()
    QApplication.processEvents()
    assert w.result() == w.DialogCode.Accepted
    w.deleteLater()


def test_risk_box_and_check_row_helpers():
    from PyQt6.QtWidgets import QHBoxLayout, QPushButton

    from ui.widgets.wizard import check_row, risk_box

    box = risk_box("Чем рискуете", ["один", "два"], tone="warn")
    labels = [w.text() for w in box.findChildren(QLabel)]
    assert any("Чем рискуете" in t for t in labels)
    assert any("один" in t for t in labels)

    btn = QPushButton("Действие")
    row = check_row("warn", "Разделы подключены", action=btn)
    assert isinstance(row, QHBoxLayout)
