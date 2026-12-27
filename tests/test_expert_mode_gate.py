"""tests/test_expert_mode_gate.py — Tests for ExpertModeGate + ExpertModePanel (TODO 10.6)."""

from __future__ import annotations

import os
import sys
import pytest
from unittest.mock import MagicMock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_cfg(expert_mode: bool = False):
    cfg = MagicMock()
    cfg.getbool.return_value = expert_mode
    cfg._cfg = MagicMock()
    cfg._cfg.has_section.return_value = True
    cfg.save = MagicMock()
    return cfg


def _make_gate(expert_mode: bool = False):
    from core.expert_mode_gate import ExpertModeGate
    return ExpertModeGate(_make_cfg(expert_mode))


# ---------------------------------------------------------------------------
# ExpertModeGate
# ---------------------------------------------------------------------------

class TestExpertModeGate:

    def test_initial_state_from_config(self):
        gate = _make_gate(expert_mode=False)
        assert gate.enabled is False

    def test_initial_state_on(self):
        gate = _make_gate(expert_mode=True)
        assert gate.enabled is True

    def test_set_enabled_true(self):
        gate = _make_gate(False)
        gate.set_enabled(True)
        assert gate.enabled is True

    def test_set_enabled_false(self):
        gate = _make_gate(True)
        gate.set_enabled(False)
        assert gate.enabled is False

    def test_set_enabled_same_value_noop(self):
        gate = _make_gate(False)
        signal_received = []
        gate.changed.connect(lambda v: signal_received.append(v))
        gate.set_enabled(False)  # same value
        assert signal_received == []

    def test_set_enabled_emits_changed_signal(self):
        gate = _make_gate(False)
        received = []
        gate.changed.connect(lambda v: received.append(v))
        gate.set_enabled(True)
        assert received == [True]

    def test_toggle_flips_state(self):
        gate = _make_gate(False)
        result = gate.toggle()
        assert result is True
        assert gate.enabled is True

    def test_toggle_twice_returns_original(self):
        gate = _make_gate(False)
        gate.toggle()
        gate.toggle()
        assert gate.enabled is False

    def test_set_enabled_saves_to_config(self):
        cfg = _make_cfg(False)
        from core.expert_mode_gate import ExpertModeGate
        gate = ExpertModeGate(cfg)
        gate.set_enabled(True)
        cfg.save.assert_called()

    def test_register_widget_hidden_when_off(self):
        from PyQt6.QtWidgets import QPushButton
        gate = _make_gate(False)
        btn = QPushButton("Expert")
        btn.setVisible(True)
        gate.register(btn)
        assert btn.isHidden()

    def test_register_widget_visible_when_on(self):
        from PyQt6.QtWidgets import QPushButton
        gate = _make_gate(True)
        btn = QPushButton("Expert")
        btn.setVisible(False)
        gate.register(btn)
        assert not btn.isHidden()

    def test_enable_shows_registered_widgets(self):
        from PyQt6.QtWidgets import QPushButton
        gate = _make_gate(False)
        btn = QPushButton("Expert")
        gate.register(btn)
        assert btn.isHidden()
        gate.set_enabled(True)
        assert not btn.isHidden()

    def test_disable_hides_registered_widgets(self):
        from PyQt6.QtWidgets import QPushButton
        gate = _make_gate(True)
        btn = QPushButton("Expert")
        gate.register(btn)
        assert not btn.isHidden()
        gate.set_enabled(False)
        assert btn.isHidden()

    def test_unregister_stops_updates(self):
        from PyQt6.QtWidgets import QPushButton
        gate = _make_gate(False)
        btn = QPushButton("Expert")
        gate.register(btn)
        gate.unregister(btn)
        gate.set_enabled(True)
        # btn should NOT have been shown (unregistered)
        assert btn.isHidden()

    def test_register_same_widget_twice_no_duplicate(self):
        from PyQt6.QtWidgets import QPushButton
        gate = _make_gate(False)
        btn = QPushButton()
        gate.register(btn)
        gate.register(btn)
        assert gate._widgets.count(btn) == 1

    def test_multiple_widgets(self):
        from PyQt6.QtWidgets import QPushButton, QLabel
        gate = _make_gate(False)
        w1 = QPushButton()
        w2 = QLabel()
        gate.register(w1)
        gate.register(w2)
        gate.set_enabled(True)
        assert not w1.isHidden()
        assert not w2.isHidden()


# ---------------------------------------------------------------------------
# apply_expert_gate helper
# ---------------------------------------------------------------------------

class TestApplyExpertGate:

    def test_registers_widget(self):
        from PyQt6.QtWidgets import QLabel
        from core.expert_mode_gate import apply_expert_gate
        gate = _make_gate(False)
        lbl = QLabel()
        apply_expert_gate(lbl, gate)
        assert lbl in gate._widgets

    def test_widget_hidden_when_off(self):
        from PyQt6.QtWidgets import QLabel
        from core.expert_mode_gate import apply_expert_gate
        gate = _make_gate(False)
        lbl = QLabel()
        lbl.setVisible(True)
        apply_expert_gate(lbl, gate)
        assert lbl.isHidden()


# ---------------------------------------------------------------------------
# ExpertModePanel widget
# ---------------------------------------------------------------------------

class TestExpertModePanelWidget:

    def _make_panel(self, expert_mode: bool = False):
        from ui.views.expert_mode_panel import ExpertModePanel
        gate = _make_gate(expert_mode)
        panel = ExpertModePanel(gate)
        # Enable test mode to skip modal dialogs
        panel._test_mode = True
        return panel, gate

    def test_panel_creates_without_error(self):
        panel, _ = self._make_panel()
        assert panel is not None

    def test_toggle_button_exists(self):
        panel, _ = self._make_panel()
        assert panel._toggle_btn is not None

    def test_initial_status_label_off(self):
        panel, _ = self._make_panel(False)
        assert "ыкл" in panel._status_label.text()  # Выключен

    def test_initial_status_label_on(self):
        panel, _ = self._make_panel(True)
        assert "лючён" in panel._status_label.text()  # Включён

    def test_toggle_button_click_enables(self):
        panel, gate = self._make_panel(False)
        panel._toggle_btn.click()
        assert gate.enabled is True
        assert "лючён" in panel._status_label.text()

    def test_toggle_button_click_disables(self):
        panel, gate = self._make_panel(True)
        panel._toggle_btn.click()
        assert gate.enabled is False
        assert "ыкл" in panel._status_label.text()

    def test_desc_label_changes_on_toggle(self):
        panel, gate = self._make_panel(False)
        desc_before = panel._desc_label.text()
        panel._toggle_btn.click()
        desc_after = panel._desc_label.text()
        assert desc_before != desc_after

    def test_gate_changed_signal_updates_panel(self):
        panel, gate = self._make_panel(False)
        gate.set_enabled(True)
        assert "лючён" in panel._status_label.text()

    def test_wrong_phrase_shows_warning_and_stays_off(self, monkeypatch):
        import ui.views.expert_mode_panel as emp
        panel, gate = self._make_panel(False)
        panel._test_mode = False  # идём реальным путём с мокнутыми диалогами
        warned = []
        monkeypatch.setattr(emp, "_crit_q", lambda *a, **k: None)
        monkeypatch.setattr(emp, "_warn_q", lambda *a, **k: warned.append(a))
        monkeypatch.setattr(emp, "_get_text",
                            lambda *a, **k: ("I KNOW I AM DOING", True))
        panel._toggle_btn.click()
        assert gate.enabled is False
        assert warned, "неверная фраза должна показывать предупреждение"
        assert "ыкл" in panel._status_label.text()

    def test_correct_phrase_enables_expert_mode(self, monkeypatch):
        import ui.views.expert_mode_panel as emp
        panel, gate = self._make_panel(False)
        panel._test_mode = False
        monkeypatch.setattr(emp, "_crit_q", lambda *a, **k: None)
        monkeypatch.setattr(emp, "_warn_q", lambda *a, **k: None)
        monkeypatch.setattr(emp, "_get_text",
                            lambda *a, **k: ("i know what i am doing", True))
        panel._toggle_btn.click()
        assert gate.enabled is True
        assert panel._toggle_btn.text() == "Выключить"

    def test_cancel_phrase_dialog_does_nothing(self, monkeypatch):
        import ui.views.expert_mode_panel as emp
        panel, gate = self._make_panel(False)
        panel._test_mode = False
        monkeypatch.setattr(emp, "_crit_q", lambda *a, **k: None)
        monkeypatch.setattr(emp, "_get_text", lambda *a, **k: ("", False))
        panel._toggle_btn.click()
        assert gate.enabled is False


# ---------------------------------------------------------------------------
# AppConfig expert_mode default
# ---------------------------------------------------------------------------

class TestAppConfigExpertModeDefault:

    def test_expert_mode_default_false(self):
        from core.app_config import AppConfig
        cfg = AppConfig.__new__(AppConfig)
        from unittest.mock import MagicMock
        import configparser
        cfg._path = MagicMock()
        cfg._path.exists.return_value = False
        cfg._cfg = configparser.ConfigParser()
        result = cfg.getbool("advanced", "expert_mode")
        assert result is False
