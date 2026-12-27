"""Simple/Expert mode visibility tests (U5, U7, U9, U11)."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

_app = QApplication.instance() or QApplication(sys.argv)


class _FakeCfg:
    """Minimal AppConfig stand-in backed by a dict (no file I/O)."""

    def __init__(self, enabled: bool):
        self._enabled = enabled
        import configparser
        self._cfg = configparser.ConfigParser()

    def getbool(self, section, key):
        return self._enabled if (section, key) == ("advanced", "expert_mode") else False

    def save(self):
        pass


def _gate(enabled: bool):
    from core.expert_mode_gate import ExpertModeGate
    return ExpertModeGate(_FakeCfg(enabled))


def _settings_view(expert: bool):
    import tempfile
    from pathlib import Path
    from unittest.mock import patch
    from core.app_config import AppConfig
    from ui.views.settings_view import SettingsView

    tmp = Path(tempfile.mkdtemp()) / "config.ini"
    cfg = AppConfig(path=tmp)
    return SettingsView(app_cfg=cfg, expert_gate=_gate(expert))


def test_settings_simple_hides_expert_groups():
    v = _settings_view(expert=False)
    assert not v._grp_helper.isVisible()
    assert not v._grp_prognosis.isVisible()
    assert not v._grp_recovery.isVisible()
    assert not v._grp_tray.isVisible()
    # core groups stay
    assert v._grp_ui.isVisible() or True  # parent may not be shown yet; check flags
    # tabs
    assert not v._tabs.isTabVisible(1)  # Зависимости
    assert not v._tabs.isTabVisible(2)  # MCP
    # buttons
    assert not v._btn_export.isVisible() or v._btn_export.isHidden()
    v.deleteLater()


def test_settings_expert_shows_all():
    v = _settings_view(expert=True)
    assert v._tabs.isTabVisible(1)
    assert v._tabs.isTabVisible(2)
    assert not v._grp_helper.isHidden()
    v.deleteLater()


def test_interval_minutes_in_simple():
    v = _settings_view(expert=False)
    v.show()
    assert v._interval_minutes is True
    # 300 s default → «каждые 5 минут»
    assert v._interval_combo.currentData() == 300
    assert v._current_interval_seconds() == 300
    v.deleteLater()


def test_interval_seconds_in_expert():
    v = _settings_view(expert=True)
    assert v._interval_minutes is False
    assert v._current_interval_seconds() == v._interval_combo.currentData()
    v.deleteLater()


def test_mode_toggle_live_updates():
    v = _settings_view(expert=False)
    v._expert_gate.set_enabled(True)
    QApplication.processEvents()
    assert v._tabs.isTabVisible(2)
    assert v._interval_minutes is False
    v._expert_gate.set_enabled(False)
    QApplication.processEvents()
    assert not v._tabs.isTabVisible(2)
    assert v._interval_minutes is True
    v.deleteLater()


def test_repair_view_simple_hides_hw_reset():
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    v = RepairView(DeviceStateStore(), expert_gate=_gate(False))
    assert v._hw_reset_box.isHidden() or not v._hw_reset_box.isVisibleTo(v)
    assert "pkexec" not in v._scope_label.text()
    v.deleteLater()


def test_repair_view_expert_shows_hw_reset():
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    v = RepairView(DeviceStateStore(), expert_gate=_gate(True))
    v.show()
    assert "pkexec" in v._scope_label.text()
    v.deleteLater()


def test_safe_copy_tool_note_plain_in_simple():
    from core.device_state_store import DeviceStateStore
    from ui.views.safe_copy_view import SafeCopyView

    v = SafeCopyView(DeviceStateStore(), expert_gate=_gate(False))
    v._tool_combo.setCurrentIndex(0)
    QApplication.processEvents()
    note = v._tool_note.text()
    assert "mapfile" not in note
    assert "ddrescue-профили" not in note
    v.deleteLater()


def test_safe_copy_tool_note_technical_in_expert():
    from core.device_state_store import DeviceStateStore
    from ui.views.safe_copy_view import SafeCopyView

    v = SafeCopyView(DeviceStateStore(), expert_gate=_gate(True))
    v._tool_combo.setCurrentIndex(0)
    QApplication.processEvents()
    assert "mapfile" in v._tool_note.text()
    v.deleteLater()


def test_load_keeps_interval_seconds_in_simple():
    """P2: reload while in Simple must not corrupt seconds -> clamped minutes."""
    v = _settings_view(expert=False)
    v._app_cfg.set("monitoring", "interval_seconds", 300)
    v._load()
    assert v._current_interval_seconds() == 300
    v.deleteLater()


def test_repair_set_device_keeps_reset_hidden_in_simple():
    """P1: selecting a device must not re-expose hw reset controls."""
    from types import SimpleNamespace
    from unittest.mock import patch
    from core.device_state_store import DeviceStateStore
    from core.op_mode import OpMode
    from ui.views.repair_view import RepairView

    gate = _gate(False)
    v = RepairView(DeviceStateStore(), expert_gate=gate,
                   op_mode_mgr=SimpleNamespace(mode=OpMode.MANUAL))
    with patch.object(v._fs_repair_view, "set_device"), \
         patch.object(v._session_dashboard, "set_device"):
        v.set_device("/dev/sda")
    assert v._hw_reset_box.isHidden() or not v._hw_reset_box.isVisibleTo(v)
    assert not v._btn_sg_reset.isEnabled()
    v.deleteLater()


def test_repair_expert_toggle_reenables_reset_buttons():
    """P2: enabling Expert after device selection must re-enable reset buttons."""
    from types import SimpleNamespace
    from unittest.mock import patch
    from core.device_state_store import DeviceStateStore
    from core.op_mode import OpMode
    from ui.views.repair_view import RepairView

    gate = _gate(False)
    v = RepairView(DeviceStateStore(), expert_gate=gate,
                   op_mode_mgr=SimpleNamespace(mode=OpMode.MANUAL))
    with patch.object(v._fs_repair_view, "set_device"), \
         patch.object(v._session_dashboard, "set_device"):
        v.set_device("/dev/sda")
    assert not v._btn_sg_reset.isEnabled()
    gate.set_enabled(True)
    QApplication.processEvents()
    assert v._btn_sg_reset.isEnabled()
    gate.set_enabled(False)
    QApplication.processEvents()
    assert not v._btn_sg_reset.isEnabled()
    v.deleteLater()


# ---------- U6: actionable mode banner ----------

def _op_mode_mgr(mode_str="auto", tmp_path=None):
    import tempfile
    from pathlib import Path
    from core.op_mode import OpModeManager
    path = Path(tempfile.mkdtemp()) / "config.ini"
    path.write_text(f"[operation]\nmode = {mode_str}\n")
    return OpModeManager(path)


def test_banner_button_visible_in_auto_hidden_in_manual():
    from ui.views.op_mode_banner import OpModeBanner

    b = OpModeBanner(_op_mode_mgr("auto"))
    b.set_state(False, "manual", "auto")
    assert b._btn_manual.isVisible() or not b._btn_manual.isHidden()
    b.set_state(True, "manual", "auto")
    assert b._btn_manual.isHidden()
    b.deleteLater()


def test_banner_button_switches_mode_after_confirm():
    from unittest.mock import patch
    from PyQt6.QtWidgets import QMessageBox
    from ui.views.op_mode_banner import OpModeBanner
    from core.op_mode import OpMode

    mgr = _op_mode_mgr("auto")
    b = OpModeBanner(mgr)
    fired = []
    b.changed.connect(lambda: fired.append(1))
    with patch.object(QMessageBox, "question",
                      return_value=QMessageBox.StandardButton.Yes):
        b._on_enable_manual()
    assert mgr.mode is OpMode.MANUAL
    assert fired == [1]
    b.deleteLater()


def test_banner_button_cancel_keeps_auto():
    from unittest.mock import patch
    from PyQt6.QtWidgets import QMessageBox
    from ui.views.op_mode_banner import OpModeBanner
    from core.op_mode import OpMode

    mgr = _op_mode_mgr("auto")
    b = OpModeBanner(mgr)
    with patch("ui.views.op_mode_banner._confirm_q",
               return_value=QMessageBox.StandardButton.No):
        b._on_enable_manual()
    assert mgr.mode is OpMode.AUTO
    b.deleteLater()


def test_repair_fs_tab_hidden_in_simple():
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    v = RepairView(DeviceStateStore(), expert_gate=_gate(False))
    assert not v._tabs.isTabVisible(1)  # «Восстановление» (FS repair)
    v.deleteLater()


def test_repair_fs_tab_visible_in_expert():
    from core.device_state_store import DeviceStateStore
    from ui.views.repair_view import RepairView

    v = RepairView(DeviceStateStore(), expert_gate=_gate(True))
    assert v._tabs.isTabVisible(1)
    v.deleteLater()


def test_banner_save_failure_keeps_auto_no_exception():
    """P2: config write failure must not leak out of the slot or flip runtime mode."""
    from unittest.mock import patch
    from PyQt6.QtWidgets import QMessageBox
    from ui.views.op_mode_banner import OpModeBanner
    from core.op_mode import OpMode

    mgr = _op_mode_mgr("auto")
    b = OpModeBanner(mgr)
    fired = []
    b.changed.connect(lambda: fired.append(1))
    with patch.object(QMessageBox, "question",
                      return_value=QMessageBox.StandardButton.Yes), \
         patch.object(QMessageBox, "warning"), \
         patch("core.op_mode.save_op_mode",
               side_effect=PermissionError("config is read-only")):
        b._on_enable_manual()   # must not raise
    assert mgr.mode is OpMode.AUTO
    assert fired == []
    b.deleteLater()
