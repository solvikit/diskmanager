"""Themed confirmation dialog.

`QMessageBox.question(...)` идёт в нативный task dialog на Windows и
рендерится платформенными кнопками — в тёмной теме их иконки («галочка»/
«крестик» перед «Да»/«Нет») становятся невидимыми, а текст выглядит
сдвинутым. Созданный вручную QMessageBox — обычный виджет: он берёт
нашу палитру/QSS и не получает платформенные иконки кнопок.

Сигнатура повторяет QMessageBox.question() и возвращает StandardButton,
поэтому вызовы мигрируются без изменения логики.
"""
from __future__ import annotations

from typing import Optional

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox as _MB,
    QVBoxLayout,
    QWidget,
)

from core.i18n import _

def _labels() -> dict:
    # Литералы в _() — i18n_update.py собирает только литеральные вызовы.
    return {
        _MB.StandardButton.Yes: _("Да"),
        _MB.StandardButton.No: _("Нет"),
        _MB.StandardButton.Ok: _("OK"),
        _MB.StandardButton.Cancel: _("Отмена"),
        _MB.StandardButton.Apply: _("Применить"),
        _MB.StandardButton.Close: _("Закрыть"),
        _MB.StandardButton.Abort: _("Прервать"),
        _MB.StandardButton.Retry: _("Повторить"),
        _MB.StandardButton.Ignore: _("Пропустить"),
    }


def _show(parent: Optional[QWidget], icon: "_MB.Icon", title: str,
          text: str,
          buttons: _MB.StandardButton, default: _MB.StandardButton
          ) -> _MB.StandardButton:
    box = _MB(parent)
    box.setWindowTitle(title)
    box.setText(text)
    box.setIcon(icon)
    box.setStandardButtons(buttons)
    labels = _labels()
    for std in _MB.StandardButton:
        btn = box.button(std)
        if btn is None:
            continue
        # Платформенные иконки кнопок в тёмной теме невидимы — убираем
        # их явно, даже если стиль включает SH_DialogButtonBox_ButtonsHaveIcons.
        btn.setIcon(QIcon())
        if std in labels:
            btn.setText(labels[std])
    if default != _MB.StandardButton.NoButton:
        box.setDefaultButton(default)
    return box.exec()


def question(parent: Optional[QWidget], title: str, text: str,
             buttons: _MB.StandardButton =
                 _MB.StandardButton.Yes | _MB.StandardButton.No,
             default: _MB.StandardButton = _MB.StandardButton.No
             ) -> _MB.StandardButton:
    """Drop-in replacement for QMessageBox.question with themed buttons."""
    return _show(parent, _MB.Icon.Question, title, text, buttons, default)


def warning(parent: Optional[QWidget], title: str, text: str,
            buttons: _MB.StandardButton = _MB.StandardButton.Ok,
            default: _MB.StandardButton = _MB.StandardButton.NoButton
            ) -> _MB.StandardButton:
    """Drop-in replacement for QMessageBox.warning with themed buttons."""
    return _show(parent, _MB.Icon.Warning, title, text, buttons, default)


def information(parent: Optional[QWidget], title: str, text: str,
                buttons: _MB.StandardButton = _MB.StandardButton.Ok,
                default: _MB.StandardButton = _MB.StandardButton.NoButton
                ) -> _MB.StandardButton:
    """Drop-in replacement for QMessageBox.information with themed buttons."""
    return _show(parent, _MB.Icon.Information, title, text, buttons, default)


def critical(parent: Optional[QWidget], title: str, text: str,
             buttons: _MB.StandardButton = _MB.StandardButton.Ok,
             default: _MB.StandardButton = _MB.StandardButton.NoButton
             ) -> _MB.StandardButton:
    """Drop-in replacement for QMessageBox.critical with themed buttons."""
    return _show(parent, _MB.Icon.Critical, title, text, buttons, default)


def confirm_exit(parent: Optional[QWidget],
                 offer_tray: bool = False,
                 warning: str = "") -> str:
    """«Выйти из программы?» → 'quit' | 'tray' | 'cancel'.

    Один и тот же диалог для крестика главного окна и пункта «Выход»
    трей-меню. ``offer_tray`` добавляет кнопку «Свернуть в трей»
    (когда опция minimize_to_tray включена и трей доступен).
    ``warning`` — дополнительная строка (напр., про идущие операции).
    """
    box = _MB(parent)
    box.setWindowTitle(_("Выйти из программы?"))
    box.setText(_("Завершить работу DiskManager?"))
    if warning:
        box.setInformativeText(warning)
    box.setIcon(_MB.Icon.Question)
    btn_tray = None
    if offer_tray:
        btn_tray = box.addButton(
            _("Свернуть в трей"), _MB.ButtonRole.AcceptRole)
        btn_tray.setIcon(QIcon())
    btn_quit = box.addButton(_("Выйти"), _MB.ButtonRole.DestructiveRole)
    btn_cancel = box.addButton(_("Отмена"), _MB.ButtonRole.RejectRole)
    btn_quit.setIcon(QIcon())
    btn_cancel.setIcon(QIcon())
    box.setDefaultButton(btn_cancel)
    box.exec()
    clicked = box.clickedButton()
    if btn_tray is not None and clicked is btn_tray:
        return "tray"
    if clicked is btn_quit:
        return "quit"
    return "cancel"


def get_text(parent: Optional[QWidget], title: str, label: str,
             text: str = "") -> "tuple[str, bool]":
    """Drop-in replacement for QInputDialog.getText — (text, ok).

    Стоковый QInputDialog рисует кнопки платформенным стилем: в тёмной
    теме иконки «галочка»/«крестик» невидимы. Ручной QDialog берёт нашу
    палитру, иконки кнопок сняты явно — как в _show() выше.
    """
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    dlg.setModal(True)
    layout = QVBoxLayout(dlg)
    layout.addWidget(QLabel(label))
    edit = QLineEdit(text)
    edit.setMinimumWidth(320)
    edit.selectAll()
    layout.addWidget(edit)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok
        | QDialogButtonBox.StandardButton.Cancel)
    for std in (QDialogButtonBox.StandardButton.Ok,
                QDialogButtonBox.StandardButton.Cancel):
        btn = buttons.button(std)
        if btn is not None:
            btn.setIcon(QIcon())
    buttons.button(QDialogButtonBox.StandardButton.Ok).setText(_("OK"))
    buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(_("Отмена"))
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    layout.addWidget(buttons)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    return edit.text(), ok
