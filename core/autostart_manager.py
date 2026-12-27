"""core/autostart_manager.py — System autostart integration (user-session only).

Manages ~/.config/autostart/diskmanager.desktop for user-session autostart.
No privileged operations, no system-wide services.

Safety invariant: only user-session autostart, no root/pkexec required.
"""

from __future__ import annotations

import logging
import shlex
from pathlib import Path
from typing import Optional

from core.i18n import _

logger = logging.getLogger(__name__)

# Autostart directory for user session
_AUTOSTART_DIR = Path.home() / ".config" / "autostart"
_DESKTOP_FILE = _AUTOSTART_DIR / "diskmanager.desktop"


class AutostartManager:
    """Manages user-session autostart for DiskManager."""
    
    def __init__(self, exec_cmd: str, args: list[str] | None = None) -> None:
        """Initialize autostart manager.
        
        Args:
            exec_cmd: Path to DiskManager executable
            args: Additional arguments for autostart
        """
        self._exec_cmd = exec_cmd
        self._args = args or []
        self._desktop_content = self._generate_desktop_content()
    
    @staticmethod
    def _quote_desktop_arg(part: str) -> str:
        # Desktop Exec quoting: wrap a single argument, escape inner quotes.
        escaped = part.replace('"', '\\"')
        return f'"{escaped}"' if ' ' in escaped else escaped

    def _exec_tokens(self) -> list[str]:
        """Split exec_cmd into argv tokens.

        exec_cmd is either a single executable path (possibly containing
        spaces) or "<python> <script>" as produced by
        get_current_executable(). Extra arguments belong in `args`.
        """
        exe = self._exec_cmd.strip()
        try:
            parts = shlex.split(exe)
        except ValueError:
            parts = []
        if len(parts) > 1 and Path(parts[0]).name.startswith("python"):
            if parts[1].startswith("-"):
                return parts  # e.g. "python3 -m diskmanager"
            tail = " ".join(parts[1:])
            if Path(tail).exists():
                return [parts[0], tail]  # script path with unquoted spaces
            return parts
        # A single executable: extra words are part of a spaced path.
        return [exe] if len(parts) > 1 else (parts or [exe])

    def _generate_desktop_content(self) -> str:
        """Generate desktop entry content."""
        exec_line = " ".join(self._quote_desktop_arg(p) for p in self._exec_tokens())

        # --autostart: main() различает запуск из автозагрузки и ручной —
        # только на автостарте ждёт трей-хост и глушит модальные диалоги.
        if "--autostart" not in self._args:
            exec_line += " --autostart"

        if self._args:
            exec_line += " " + " ".join(self._quote_desktop_arg(a) for a in self._args)
        
        return f"""[Desktop Entry]
Type=Application
Name=DiskManager
Comment={_("Мониторинг здоровья дисков, диагностика и безопасный ремонт")}
Exec={exec_line}
Terminal=false
NoDisplay=true
X-GNOME-Autostart-enabled=true
X-KDE-autostart-phase=2
"""
    
    def is_enabled(self) -> bool:
        """Check if autostart is enabled."""
        try:
            if not _DESKTOP_FILE.exists():
                return False
            
            # Check if Hidden=true (disabled)
            with open(_DESKTOP_FILE, "r", encoding="utf-8") as f:
                content = f.read()
                for line in content.splitlines():
                    if line.strip().startswith("Hidden="):
                        return not line.strip().endswith("true")
                    if line.strip().startswith("X-GNOME-Autostart-enabled="):
                        return line.strip().endswith("true")
            
            # If no explicit disable flag, assume enabled
            return True
        except Exception as e:
            logger.exception("Failed to check autostart status: %s", e)
            return False
    
    def enable(self) -> bool:
        """Enable autostart by creating/updating desktop file."""
        try:
            _AUTOSTART_DIR.mkdir(parents=True, exist_ok=True)
            
            # Extract executable path from command string for validation
            exec_path = self._extract_executable_path()
            if not exec_path.exists():
                logger.error("Executable path does not exist: %s", exec_path)
                return False
            
            # Write desktop file
            with open(_DESKTOP_FILE, "w", encoding="utf-8") as f:
                f.write(self._desktop_content)
            
            logger.info("Autostart enabled: %s", _DESKTOP_FILE)
            return True
        except Exception as e:
            logger.exception("Failed to enable autostart: %s", e)
            return False
    
    def _extract_executable_path(self) -> Path:
        """Extract the actual executable path from command string."""
        # Handle "python3 /path/to/script.py" format; shlex keeps quoted
        # paths with spaces intact.
        try:
            parts = shlex.split(self._exec_cmd)
        except ValueError:
            parts = []
        if len(parts) >= 2 and Path(parts[0]).name.startswith("python"):
            tail = " ".join(parts[1:])
            return Path(tail if Path(tail).exists() else parts[1])
        return Path(self._exec_cmd.strip()) if len(parts) > 1 else Path(parts[0] if parts else self._exec_cmd)
    
    def disable(self) -> bool:
        """Disable autostart by removing or hiding desktop file."""
        try:
            if _DESKTOP_FILE.exists():
                # Option 1: Remove file completely
                _DESKTOP_FILE.unlink()
                logger.info("Autostart disabled: file removed")
                return True
            else:
                # File doesn't exist - already disabled, consider it successful
                logger.info("Autostart disabled: file doesn't exist")
                return True
            
        except Exception as e:
            logger.exception("Failed to disable autostart: %s", e)
            return False
    
    def sync_with_config(self, enabled: bool) -> bool:
        """Synchronize autostart status with config setting."""
        if enabled:
            return self.enable()
        else:
            return self.disable()
    
    @staticmethod
    def get_current_executable() -> str:
        """Get current executable path for autostart."""
        import sys
        import os
        
        # Try to get real executable path
        if hasattr(sys, 'frozen') and getattr(sys, 'frozen', False):
            # PyInstaller bundle
            return sys.executable
        else:
            # Python script - use current interpreter to run.
            # Quote each token: interpreter/script paths may contain spaces
            # (e.g. project dir under "~/Рабочий стол").
            script_path = Path(__file__).resolve().parent.parent / "main.py"
            if script_path.exists():
                return f'"{sys.executable}" "{script_path}"'
            else:
                # Fallback to current interpreter
                return f'"{sys.executable}" -m diskmanager'
