"""tests/test_autostart_manager.py — tests for System Autostart Integration (TODO 10)."""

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

from core.autostart_manager import AutostartManager


class TestAutostartManager(unittest.TestCase):
    """Test suite for AutostartManager functionality."""

    def test_init_default(self) -> None:
        """Test basic initialization."""
        manager = AutostartManager("/usr/bin/diskmanager")
        assert manager._exec_cmd == "/usr/bin/diskmanager"
        assert manager._args == []
        assert "Name=DiskManager" in str(manager._desktop_content)
        assert "Exec=/usr/bin/diskmanager" in str(manager._desktop_content)

    def test_init_with_args(self) -> None:
        """Test initialization with arguments."""
        manager = AutostartManager("/usr/bin/diskmanager", ["--minimized", "--tray"])
        assert manager._exec_cmd == "/usr/bin/diskmanager"
        assert manager._args == ["--minimized", "--tray"]
        assert "--minimized --tray" in manager._desktop_content

    def test_desktop_content_format(self) -> None:
        """Test desktop entry content format."""
        manager = AutostartManager("/usr/bin/diskmanager", ["--minimized"])
        content = manager._desktop_content
        
        assert "[Desktop Entry]" in content
        assert "Type=Application" in content
        assert "Name=DiskManager" in content
        assert "Exec=/usr/bin/diskmanager --autostart --minimized" in content
        assert "Terminal=false" in content
        assert "NoDisplay=true" in content
        assert "X-GNOME-Autostart-enabled=true" in content

    def test_desktop_content_quoting(self) -> None:
        """Test proper quoting for paths with spaces."""
        manager = AutostartManager("/path with spaces/diskmanager", ["--arg with spaces"])
        content = manager._desktop_content
        
        assert '"/path with spaces/diskmanager"' in content
        assert '"--arg with spaces"' in content

    @patch('core.autostart_manager._DESKTOP_FILE')
    @patch('core.autostart_manager.Path.exists')
    def test_is_enabled_no_file(self, mock_exists, mock_desktop_file) -> None:
        """Test is_enabled when desktop file doesn't exist."""
        mock_desktop_file.exists.return_value = False
        mock_exists.return_value = False
        
        manager = AutostartManager("/usr/bin/diskmanager")
        assert not manager.is_enabled()

    @patch('core.autostart_manager._DESKTOP_FILE')
    @patch('core.autostart_manager.Path.exists')
    def test_is_enabled_file_exists(self, mock_exists, mock_desktop_file) -> None:
        """Test is_enabled when desktop file exists."""
        mock_desktop_file.exists.return_value = True
        mock_exists.return_value = True
        
        desktop_content = """[Desktop Entry]
Type=Application
Name=DiskManager
Exec=/usr/bin/diskmanager
Terminal=false
NoDisplay=true
X-GNOME-Autostart-enabled=true
"""
        
        with patch('builtins.open', mock_open(read_data=desktop_content)):
            manager = AutostartManager("/usr/bin/diskmanager")
            assert manager.is_enabled()

    @patch('core.autostart_manager._DESKTOP_FILE')
    @patch('core.autostart_manager.Path.exists')
    def test_is_enabled_hidden(self, mock_exists, mock_desktop_file) -> None:
        """Test is_enabled when desktop file is hidden."""
        mock_desktop_file.exists.return_value = True
        mock_exists.return_value = True
        
        desktop_content = """[Desktop Entry]
Type=Application
Name=DiskManager
Exec=/usr/bin/diskmanager
Terminal=false
NoDisplay=true
Hidden=true
"""
        
        with patch('builtins.open', mock_open(read_data=desktop_content)):
            manager = AutostartManager("/usr/bin/diskmanager")
            assert not manager.is_enabled()

    @patch('core.autostart_manager._DESKTOP_FILE')
    def test_enable_success(self, mock_desktop_file) -> None:
        """Test successful enable."""
        desktop_path = Path("/home/user/.config/autostart/diskmanager.desktop")
        mock_desktop_file.__truediv__ = MagicMock(return_value=desktop_path)
        
        manager = AutostartManager("/usr/bin/diskmanager")
        
        # Mock _extract_executable_path to return existing path
        exec_path = Path("/usr/bin/diskmanager")
        with patch.object(manager, '_extract_executable_path', return_value=exec_path):
            with patch.object(Path, 'exists', return_value=True):
                with patch('builtins.open', mock_open()) as mock_file:
                    assert manager.enable()
                    # Just check that open was called with correct mode and encoding
                    mock_file.assert_called_once()
                    call_args = mock_file.call_args
                    assert call_args[0][1] == "w"
                    assert call_args[1]["encoding"] == "utf-8"

    @patch('core.autostart_manager._DESKTOP_FILE')
    def test_enable_exec_not_found(self, mock_desktop_file) -> None:
        """Test enable when executable doesn't exist."""
        desktop_path = Path("/home/user/.config/autostart/diskmanager.desktop")
        mock_desktop_file.__truediv__ = MagicMock(return_value=desktop_path)
        
        manager = AutostartManager("/nonexistent/diskmanager")
        
        # Mock _extract_executable_path to return non-existent path
        nonexistent_path = Path("/nonexistent/diskmanager")
        with patch.object(manager, '_extract_executable_path', return_value=nonexistent_path):
            with patch.object(Path, 'exists', return_value=False):
                assert not manager.enable()

    @patch('core.autostart_manager._DESKTOP_FILE')
    def test_enable_python_script_success(self, mock_desktop_file) -> None:
        """Test enable with python script command."""
        desktop_path = Path("/home/user/.config/autostart/diskmanager.desktop")
        mock_desktop_file.__truediv__ = MagicMock(return_value=desktop_path)
        
        with patch('core.autostart_manager._AUTOSTART_DIR') as mock_dir:
            mock_dir.mkdir = MagicMock()
            
            manager = AutostartManager("python3 /path/to/main.py")
            
            # Mock _extract_executable_path to return a Path object that exists
            script_path = Path("/path/to/main.py")
            with patch.object(manager, '_extract_executable_path', return_value=script_path):
                # Mock Path.exists method properly
                with patch.object(Path, 'exists', return_value=True):
                    with patch('builtins.open', mock_open()) as mock_file:
                        assert manager.enable()
                        # Just check that open was called with correct mode and encoding
                        mock_file.assert_called_once()
                        call_args = mock_file.call_args
                        assert call_args[0][1] == "w"
                        assert call_args[1]["encoding"] == "utf-8"

    @patch('core.autostart_manager._DESKTOP_FILE')
    def test_disable_remove_file(self, mock_desktop_file) -> None:
        """Test disable by removing file."""
        mock_desktop_file.exists.return_value = True
        mock_desktop_file.unlink = MagicMock()
        
        manager = AutostartManager("/usr/bin/diskmanager")
        assert manager.disable()
        mock_desktop_file.unlink.assert_called_once()

    @patch('core.autostart_manager._DESKTOP_FILE')
    def test_disable_no_file(self, mock_desktop_file) -> None:
        """Test disable when file doesn't exist."""
        mock_desktop_file.exists.return_value = False
        
        manager = AutostartManager("/usr/bin/diskmanager")
        assert manager.disable()  # Should succeed (idempotent)

    def test_sync_with_config_enable(self) -> None:
        """Test sync_with_config with enabled=True."""
        manager = AutostartManager("/usr/bin/diskmanager")
        manager.enable = MagicMock(return_value=True)
        
        assert manager.sync_with_config(True)
        manager.enable.assert_called_once()

    def test_sync_with_config_disable(self) -> None:
        """Test sync_with_config with enabled=False."""
        manager = AutostartManager("/usr/bin/diskmanager")
        manager.disable = MagicMock(return_value=True)
        
        assert manager.sync_with_config(False)
        manager.disable.assert_called_once()

    @patch('sys.frozen', True, create=True)
    def test_get_current_executable_pyinstaller(self) -> None:
        """Test get_current_executable for PyInstaller bundle."""
        with patch('sys.executable', '/opt/diskmanager/diskmanager'):
            result = AutostartManager.get_current_executable()
            assert result == '/opt/diskmanager/diskmanager'

    @patch('sys.frozen', False, create=True)
    def test_get_current_executable_script(self) -> None:
        """Test get_current_executable for Python script."""
        # Mock the actual Path construction and resolve
        with patch('core.autostart_manager.Path') as mock_path_class:
            # Create mock for Path(__file__).resolve()
            mock_file_path = MagicMock()
            mock_resolved_path = MagicMock()
            mock_resolved_path.parent.parent = Path('/home/user/project/diskmanager')
            mock_file_path.resolve.return_value = mock_resolved_path
            
            # Set up Path(__file__) to return our mock
            mock_path_class.return_value = mock_file_path
            
            # Mock the script path existence check
            script_path = Path('/home/user/project/diskmanager/main.py')
            with patch.object(Path, 'exists', return_value=True):
                with patch('sys.executable', '/usr/bin/python3'):
                    result = AutostartManager.get_current_executable()
                    # Should contain python3 and script path
                    assert '/usr/bin/python3' in result
                    assert 'main.py' in result

    @patch('sys.frozen', False, create=True)
    def test_get_current_executable_fallback(self) -> None:
        """Test get_current_executable fallback."""
        # Mock the actual Path construction and resolve
        with patch('core.autostart_manager.Path') as mock_path_class:
            # Create mock for Path(__file__).resolve()
            mock_file_path = MagicMock()
            mock_resolved_path = MagicMock()
            mock_resolved_path.parent.parent = Path('/home/user/project/diskmanager')
            mock_file_path.resolve.return_value = mock_resolved_path
            
            # Set up Path(__file__) to return our mock
            mock_path_class.return_value = mock_file_path
            
            # Mock the script path existence check (script doesn't exist)
            with patch.object(Path, 'exists', return_value=False):
                with patch('sys.executable', '/usr/bin/python3'):
                    result = AutostartManager.get_current_executable()
                    # Should contain python3 and -m diskmanager
                    assert '/usr/bin/python3' in result
                    assert '-m diskmanager' in result


def mock_open(read_data=""):
    """Helper to mock open() for file operations."""
    from unittest.mock import mock_open as _mock_open
    return _mock_open(read_data=read_data)
