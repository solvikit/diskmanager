"""ui/views/op_mode_banner.py — Auto/Manual mode banner with action button (U6).

Shows the current operation mode and, in Auto mode, a button that lets the
user switch to Manual after a confirmation dialog — no more dead-end banner.
"""

from __future__ import annotations

from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton

from core.i18n import _
from ui.theme_helpers import themed
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import warning as _warn_q

_BASE_STYLE = (
    "QFrame { font-size: 13px; font-weight: bold; border-radius: 4px; }"
    "QLabel { color: white; }"
)


class OpModeBanner(QFrame):
    """Mode banner: current mode label + 'Включить ручной режим' in Auto."""

    changed = pyqtSignal()  # emitted after a confirmed switch to MANUAL

    def __init__(self, op_mode_mgr=None, parent: Optional[QFrame] = None) -> None:
        super().__init__(parent)
        self._op_mode_mgr = op_mode_mgr
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 8, 4)
        lay.setSpacing(10)

        self._label = QLabel()
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._label, 1)

        self._btn_manual = QPushButton(_("Включить ручной режим"))
        self._btn_manual.setStyleSheet(themed(
            "QPushButton { background: #ffffff; color: #2c3e50; font-weight: bold;"
            " padding: 4px 12px; border-radius: 3px; }"
        ))
        self._btn_manual.clicked.connect(self._on_enable_manual)
        lay.addWidget(self._btn_manual)

    def set_state(self, is_manual: bool, manual_text: str, auto_text: str) -> None:
        if is_manual:
            self._label.setText(manual_text)
            self.setStyleSheet(themed(_BASE_STYLE + "QFrame { background: #f39c12; }"))
            self._btn_manual.setVisible(False)
        else:
            self._label.setText(auto_text)
            self.setStyleSheet(themed(_BASE_STYLE + "QFrame { background: #7f8c8d; }"))
            self._btn_manual.setVisible(self._op_mode_mgr is not None)

    def _on_enable_manual(self) -> None:
        if self._op_mode_mgr is None:
            return
        reply = _confirm_q(
            self,
            _("Включить ручной режим"),
            _("Ручной режим разрешает запуск проверок и операций с дисками. "
              "Выполняйте их только если понимаете последствия.\n\n"
              "Включить ручной режим?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        from core.op_mode import OpMode
        try:
            self._op_mode_mgr.set_mode(OpMode.MANUAL)
        except Exception as exc:
            _warn_q(
                self,
                _("Включить ручной режим"),
                _("Не удалось сохранить режим: {err}").format(err=exc),
            )
            return
        self.changed.emit()
