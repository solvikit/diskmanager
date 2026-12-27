"""Tests for core.op_mode — Auto/Manual operational mode manager.

Run: venv/bin/python3 -m pytest tests/test_op_mode.py -v
"""

from __future__ import annotations

import configparser
import sys
from pathlib import Path


import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.op_mode import OpMode, OpModeManager, load_op_mode, save_op_mode


# ---------------------------------------------------------------------------
# OpMode enum
# ---------------------------------------------------------------------------

class TestOpMode:
    def test_auto_value(self):
        assert OpMode.AUTO.value == "auto"

    def test_manual_value(self):
        assert OpMode.MANUAL.value == "manual"

    def test_from_str_auto(self):
        assert OpMode.from_str("auto") is OpMode.AUTO

    def test_from_str_manual(self):
        assert OpMode.from_str("manual") is OpMode.MANUAL

    def test_from_str_case_insensitive(self):
        assert OpMode.from_str("AUTO") is OpMode.AUTO
        assert OpMode.from_str("Manual") is OpMode.MANUAL

    def test_from_str_strips_whitespace(self):
        assert OpMode.from_str("  auto  ") is OpMode.AUTO

    def test_from_str_unknown_falls_back_to_auto(self):
        assert OpMode.from_str("garbage") is OpMode.AUTO


# ---------------------------------------------------------------------------
# load_op_mode / save_op_mode
# ---------------------------------------------------------------------------

class TestLoadSaveOpMode:
    def test_load_auto_from_file(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        assert load_op_mode(cfg_file) is OpMode.AUTO

    def test_load_manual_from_file(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = manual\n")
        assert load_op_mode(cfg_file) is OpMode.MANUAL

    def test_load_missing_section_defaults_auto(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[ui]\nmode = window\n")
        assert load_op_mode(cfg_file) is OpMode.AUTO

    def test_load_missing_file_defaults_auto(self, tmp_path):
        cfg_file = tmp_path / "nonexistent.ini"
        assert load_op_mode(cfg_file) is OpMode.AUTO

    def test_save_creates_section(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[ui]\nmode = window\n")
        save_op_mode(cfg_file, OpMode.MANUAL)
        cfg = configparser.ConfigParser()
        cfg.read(cfg_file)
        assert cfg.get("operation", "mode") == "manual"

    def test_save_overwrites_existing(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        save_op_mode(cfg_file, OpMode.MANUAL)
        assert load_op_mode(cfg_file) is OpMode.MANUAL

    def test_save_preserves_other_sections(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[ui]\nmode = window\n[operation]\nmode = auto\n")
        save_op_mode(cfg_file, OpMode.MANUAL)
        cfg = configparser.ConfigParser()
        cfg.read(cfg_file)
        assert cfg.get("ui", "mode") == "window"
        assert cfg.get("operation", "mode") == "manual"


# ---------------------------------------------------------------------------
# OpModeManager
# ---------------------------------------------------------------------------

class TestOpModeManager:
    def test_initial_mode_from_file(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = manual\n")
        mgr = OpModeManager(cfg_file)
        assert mgr.mode is OpMode.MANUAL

    def test_initial_mode_override(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        mgr = OpModeManager(cfg_file, initial_mode=OpMode.MANUAL)
        assert mgr.mode is OpMode.MANUAL

    def test_is_auto(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        mgr = OpModeManager(cfg_file)
        assert mgr.is_auto() is True
        assert mgr.is_manual() is False

    def test_is_manual(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = manual\n")
        mgr = OpModeManager(cfg_file)
        assert mgr.is_manual() is True
        assert mgr.is_auto() is False

    def test_set_mode_persists(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        mgr = OpModeManager(cfg_file)
        mgr.set_mode(OpMode.MANUAL)
        assert load_op_mode(cfg_file) is OpMode.MANUAL

    def test_set_mode_same_is_noop(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        mgr = OpModeManager(cfg_file)
        mtime_before = cfg_file.stat().st_mtime
        mgr.set_mode(OpMode.AUTO)  # same mode — should not write
        assert cfg_file.stat().st_mtime == mtime_before

    def test_toggle_auto_to_manual(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        mgr = OpModeManager(cfg_file)
        result = mgr.toggle()
        assert result is OpMode.MANUAL
        assert mgr.is_manual()

    def test_toggle_manual_to_auto(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = manual\n")
        mgr = OpModeManager(cfg_file)
        result = mgr.toggle()
        assert result is OpMode.AUTO
        assert mgr.is_auto()

    def test_toggle_persists(self, tmp_path):
        cfg_file = tmp_path / "config.ini"
        cfg_file.write_text("[operation]\nmode = auto\n")
        mgr = OpModeManager(cfg_file)
        mgr.toggle()
        assert load_op_mode(cfg_file) is OpMode.MANUAL
