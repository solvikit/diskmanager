"""ui/views/expert_mode_panel.py — Expert Mode Gate UI panel (TODO 13.6).

A compact toggle panel that enables/disables Expert Mode application-wide.
When Expert Mode is ON, advanced widgets registered with ExpertModeGate
become visible; when OFF they are hidden.

Designed to be embedded in a settings/preferences view or as a standalone
QGroupBox inside any existing view.
"""

from __future__ import annotations

import logging
from typing import Optional, TYPE_CHECKING

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core.i18n import N_, _
from ui.theme_helpers import themed, semantic, primary_button_qss
from ui.widgets.message_box import critical as _crit_q
from ui.widgets.message_box import warning as _warn_q
from ui.widgets.message_box import get_text as _get_text

if TYPE_CHECKING:
    from core.expert_mode_gate import ExpertModeGate

logger = logging.getLogger(__name__)

_DESC_ON = (
    N_("Режим эксперта включён. Отображаются расширенные элементы управления: "
    "сырые данные SMART, технические параметры прогноза и дополнительные "
    "инструменты диагностики.")
)
_DESC_OFF = (
    N_("Режим эксперта выключен. Интерфейс упрощён для обычного пользователя. "
    "Включите режим эксперта, чтобы получить доступ к расширенным функциям.")
)


class ExpertModePanel(QWidget):
    """Toggle widget for enabling/disabling Expert Mode via ExpertModeGate."""

    def __init__(
        self,
        gate: "ExpertModeGate",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._gate = gate
        self._build_ui()
        self._refresh_ui()
        gate.changed.connect(self._on_gate_changed)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        box = QGroupBox(_("Режим эксперта"))
        box.setStyleSheet(themed(
            "QGroupBox { font-weight: bold; font-size: 12px; color: #2c3e50; "
            "border: 1px solid #bdc3c7; border-radius: 6px; margin-top: 6px; padding: 8px; }"
            "QGroupBox::title { subcontrol-origin: margin; left: 10px; padding: 0 4px; }"
        ))
        box_layout = QVBoxLayout(box)
        box_layout.setSpacing(8)

        # Status row
        status_row = QHBoxLayout()
        self._status_icon = QLabel()
        self._status_icon.setFixedWidth(20)
        status_row.addWidget(self._status_icon)

        self._status_label = QLabel()
        self._status_label.setStyleSheet(themed("font-weight: bold; font-size: 12px;"))
        status_row.addWidget(self._status_label)
        status_row.addStretch()

        self._toggle_btn = QPushButton()
        self._toggle_btn.setMinimumWidth(120)
        self._toggle_btn.setStyleSheet(primary_button_qss("#2980b9", "#3498db"))
        self._toggle_btn.clicked.connect(self._on_toggle)
        status_row.addWidget(self._toggle_btn)
        box_layout.addLayout(status_row)

        # Description
        self._desc_label = QLabel()
        self._desc_label.setWordWrap(True)
        self._desc_label.setStyleSheet(
            "font-size: 11px; color: {c}; padding-left: 24px;".format(
                c=semantic("muted")))
        box_layout.addWidget(self._desc_label)

        # Warning note
        warning = QLabel(
            _("⚠ Расширенные функции предназначены для опытных пользователей. "
              "Неправильное использование может привести к потере данных.")
        )
        warning.setWordWrap(True)
        warning.setStyleSheet(themed(
            "font-size: 10px; color: #e67e22; padding: 4px 8px; "
            "background: #fef9e7; border-radius: 3px;"
        ))
        box_layout.addWidget(warning)

        root.addWidget(box)

    # ------------------------------------------------------------------
    # State refresh
    # ------------------------------------------------------------------

    def _refresh_ui(self) -> None:
        on = self._gate.enabled
        if on:
            self._status_icon.setText("🔓")
            self._status_label.setText(_("Включён"))
            self._status_label.setStyleSheet(themed("font-weight: bold; font-size: 12px; color: #e74c3c;"))
            self._toggle_btn.setText(_("Выключить"))
            self._toggle_btn.setStyleSheet(primary_button_qss("#e74c3c", "#c0392b"))
            self._desc_label.setText(_(_DESC_ON))
        else:
            self._status_icon.setText("🔒")
            self._status_label.setText(_("Выключен"))
            self._status_label.setStyleSheet(themed("font-weight: bold; font-size: 12px; color: #27ae60;"))
            self._toggle_btn.setText(_("Включить"))
            self._toggle_btn.setStyleSheet(primary_button_qss("#27ae60", "#1e8449"))
            self._desc_label.setText(_(_DESC_OFF))

    # ------------------------------------------------------------------
    # Slots
    # ------------------------------------------------------------------

    def _on_toggle(self) -> None:
        # Expert Mode gate with challenge (TODO 13.6)
        current_state = self._gate.enabled
        
        if not current_state:
            # Enabling Expert Mode - require confirmation
            # Check if we're in test mode (no GUI interaction)
            if hasattr(self, '_test_mode') and self._test_mode:
                # In test mode, skip confirmation dialogs
                self._gate.toggle()
                return
            
            # Show critical warning first
            _crit_q(
                self,
                _("Предупреждение"),
                _("Expert Mode разблокирует расширенные функции восстановления, которые могут привести к потере данных при неправильном использовании.")
            )
            
            # Require explicit confirmation
            text, ok = _get_text(
                self,
                _("Подтверждение включения Expert Mode"),
                _("Введите фразу 'I KNOW WHAT I AM DOING' для включения:"),
            )
            
            if not ok:
                return
            if text.strip().upper() == "I KNOW WHAT I AM DOING":
                self._gate.toggle()
            else:
                # Фраза не совпала — раньше диалог просто закрывался, и
                # было непонятно, почему режим не включился.
                _warn_q(
                    self,
                    _("Режим эксперта не включён"),
                    _("Введённая фраза не совпадает. "
                      "Режим эксперта остаётся выключенным."),
                )
        else:
            # Disabling Expert Mode - no confirmation needed
            self._gate.toggle()

    def _on_gate_changed(self, enabled: bool) -> None:
        self._refresh_ui()
