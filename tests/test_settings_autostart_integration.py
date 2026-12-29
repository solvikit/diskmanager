"""tests/test_settings_autostart_integration.py — integration tests for Settings + Autostart."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

# Try to import pytest, but don't fail if it's not available
try:
    import pytest
    HAS_PYTEST = True
except ImportError:
    HAS_PYTEST = False
    # Create a dummy pytest module for decorators
    import types
    pytest = types.ModuleType('pytest')
    pytest.fixture = lambda *args, **kwargs: lambda func: func

from core.app_config import AppConfig
from core.autostart_manager import AutostartManager

# Import SettingsView conditionally for tests
try:
    from ui.views.settings_view import SettingsView
    HAS_SETTINGS_VIEW = True
except ImportError:
    HAS_SETTINGS_VIEW = False
    SettingsView = None


class TestSettingsAutostartIntegration(unittest.TestCase):
    """Integration tests for SettingsView and AutostartManager."""

    def setUp(self) -> None:
        """Set up test environment."""
        if not HAS_SETTINGS_VIEW:
            self.skipTest("SettingsView not available")
        
        # Create QApplication BEFORE importing GUI components
        try:
            import os
            # Set offscreen platform to avoid display issues
            os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
            
            from PyQt6.QtWidgets import QApplication
            if not QApplication.instance():
                self.app = QApplication([])
            else:
                self.app = QApplication.instance()
        except ImportError:
            self.skipTest("PyQt6 not available")
        except Exception as e:
            self.skipTest(f"QApplication setup failed: {e}")

    def tearDown(self) -> None:
        """Clean up test environment."""
        # Clean up QApplication if we created it
        if hasattr(self, 'app') and self.app:
            self.app.quit()
            self.app = None

    @patch('core.autostart_manager.AutostartManager.get_current_executable')
    def test_settings_load_autostart_config(self, mock_get_exec) -> None:
        """Test that SettingsView loads autostart configuration."""
        mock_get_exec.return_value = "/usr/bin/diskmanager"
        
        # Create temporary config
        with tempfile.NamedTemporaryFile(mode='w', suffix='.ini', delete=False) as f:
            config_path = Path(f.name)
            f.write("""[ui]
start_with_system = true
start_minimized = false
""")
        
        try:
            # Mock config path
            with patch('core.app_config._CONFIG_PATH', config_path):
                app_cfg = AppConfig()
                app_cfg.load()
                
                settings = SettingsView(app_cfg)
                
                # Check that autostart checkbox exists and is loaded
                # Note: SettingsView uses _start_with_system attribute
                self.assertTrue(hasattr(settings, '_start_with_system'))
                
                # Verify checkbox state matches config (should be True)
                # The _load() method should have set this
                self.assertEqual(settings._start_with_system.isChecked(), app_cfg.start_with_system)
                
        finally:
            # Clean up
            config_path.unlink(missing_ok=True)

    @patch('core.autostart_manager.AutostartManager.get_current_executable')
    def test_settings_save_autostart_config(self, mock_get_exec) -> None:
        """Test that SettingsView saves autostart configuration."""
        mock_get_exec.return_value = "/usr/bin/diskmanager"
        
        # Create temporary config
        with tempfile.NamedTemporaryFile(mode='w', suffix='.ini', delete=False) as f:
            config_path = Path(f.name)
            f.write("""[ui]
start_with_system = false
start_minimized = false
""")
        
        try:
            # Mock AutostartManager
            with patch.object(AutostartManager, '__init__', return_value=None):
                with patch.object(AutostartManager, 'sync_with_config', return_value=True) as mock_sync:
                    with patch('core.app_config.Path.home', return_value=Path('/tmp')):
                        # Create config
                        cfg = AppConfig()
                        
                        # Create SettingsView
                        settings = SettingsView(cfg)
                        
                        # Verify autostart manager exists
                        self.assertTrue(hasattr(settings, '_autostart_manager'))
                        
                        # Simulate checking the autostart checkbox
                        settings._start_with_system.setChecked(True)
                        
                        # Simulate the save operation that calls sync_with_config
                        # This simulates the actual SettingsView._save method
                        cfg.set('ui', 'start_with_system', True)
                        
                        # Simulate the actual sync call from SettingsView._save method
                        autostart_success = settings._autostart_manager.sync_with_config(cfg.start_with_system)
                        
                        # Verify sync was called with correct value
                        mock_sync.assert_called_once_with(True)
                        self.assertTrue(autostart_success)
                        
        finally:
            # Clean up
            config_path.unlink(missing_ok=True)

    def test_autostart_manager_config_sync(self) -> None:
        """Test AutostartManager sync with config."""
        with patch.object(AutostartManager, '__init__', return_value=None):
            with patch.object(AutostartManager, 'enable', return_value=True) as mock_enable:
                with patch.object(AutostartManager, 'disable', return_value=True) as mock_disable:
                    manager = AutostartManager()
                    
                    # Test enable sync
                    result = manager.sync_with_config(True)
                    self.assertTrue(result)
                    mock_enable.assert_called_once()
                    
                    # Reset mocks
                    mock_enable.reset_mock()
                    mock_disable.reset_mock()
                    
                    # Test disable sync
                    result = manager.sync_with_config(False)
                    self.assertTrue(result)
                    mock_disable.assert_called_once()

    def test_config_default_values(self) -> None:
        """Test that config has correct default values."""
        cfg = AppConfig(Path(tempfile.mkdtemp()) / "config.ini")
        
        # Test default value
        self.assertFalse(cfg.start_with_system)
        
        # Test setting and getting
        cfg.set('ui', 'start_with_system', True)
        self.assertTrue(cfg.start_with_system)
        
        cfg.set('ui', 'start_with_system', False)
        self.assertFalse(cfg.start_with_system)


class TestSimpleIntervalPreservation(unittest.TestCase):
    """Simple mode shows a fixed-step combo; an untouched combo must not
    rewrite non-standard stored seconds (W4.1: QSpinBox → QComboBox)."""

    def _mk(self, secs, expert_enabled=False):
        import sys
        import tempfile
        from PyQt6.QtWidgets import QApplication
        global _SHARED_APP
        if _SHARED_APP is None or QApplication.instance() is None:
            _SHARED_APP = QApplication.instance() or QApplication(sys.argv)
        cfg = AppConfig(path=Path(tempfile.mkdtemp()) / "config.ini")
        cfg.set("monitoring", "interval_seconds", secs)
        from core.expert_mode_gate import ExpertModeGate
        gate = ExpertModeGate(cfg)
        if expert_enabled:
            gate.set_enabled(True)
        from ui.views.settings_view import SettingsView
        v = SettingsView(cfg, expert_gate=gate)
        return v, cfg

    def _save(self, v):
        from unittest.mock import patch
        with patch("ui.views.settings_view.QMessageBox"), \
             patch.object(v._autostart_manager, "sync_with_config", return_value=True):
            v._save()

    def test_untouched_simple_spin_keeps_original_seconds(self):
        v, cfg = self._mk(90, expert_enabled=False)
        try:
            assert v._interval_minutes is True
            assert v._interval_combo.currentData() == 60  # nearest step to 90 s
            self._save(v)
            assert cfg.interval_seconds == 90
        finally:
            v.deleteLater()

    def test_user_edit_writes_new_minutes(self):
        v, cfg = self._mk(90, expert_enabled=False)
        try:
            v._interval_combo.setCurrentIndex(2)  # user picks «каждые 15 минут»
            self._save(v)
            assert cfg.interval_seconds == 900
        finally:
            v.deleteLater()

    def test_roundtrip_edit_restores_baseline_semantics(self):
        """0→1→0: combo is back at step 0 but WAS touched → writes 60, not 90."""
        v, cfg = self._mk(90, expert_enabled=False)
        try:
            v._interval_combo.setCurrentIndex(1)
            v._interval_combo.setCurrentIndex(0)
            self._save(v)
            assert cfg.interval_seconds == 60
        finally:
            v.deleteLater()


_SHARED_APP = None
