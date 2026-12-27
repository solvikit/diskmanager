"""core/app_config.py — Centralized configuration manager for DiskManager.

Provides typed access to all config.ini sections/keys with defaults,
change logging, and a single save point.
"""

from __future__ import annotations

import configparser
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def config_path_for(app_dir: Path) -> Path:
    """Файл настроек: рядом с кодом для исходников, в домашней папке для пакета.

    В /opt/diskmanager обычный пользователь писать не может.
    """
    if not (app_dir / "bin" / "diskmanager-gui").exists():  # есть только в пакете
        return app_dir / "config.ini"
    base = Path(os.environ.get("XDG_CONFIG_HOME", ""))
    if not base.is_absolute():
        base = Path.home() / ".config"
    return base / "diskmanager" / "config.ini"


_CONFIG_PATH = config_path_for(Path(__file__).resolve().parent.parent)


# ---------------------------------------------------------------------------
# Defaults — single source of truth for every key
# ---------------------------------------------------------------------------
_DEFAULTS: dict[str, dict[str, Any]] = {
    "ui": {
        "mode": "auto",
        "language": "auto",
        "theme": "system",
        "font_scale": 100,
        "start_minimized": False,
        "minimize_to_tray": True,
        "remember_last_device": True,
        "last_device": "",
        "window_mode": "tray-first",
        "first_run_done": False,
        "open_window_on_critical": True,
        "open_window_on_recovery": False,
        "start_with_system": False,
    },
    "monitoring": {
        "interval_seconds": 300,
        "smartctl_timeout": 12,
        "blocked_cooldown_seconds": 300,
        "d_check_interval_seconds": 0.2,
        "telemetry_enabled": True,
        "telemetry_interval_s": 2.0,
        "history_length": 1000,
    },
    "permissions": {
        "helper_fallback_enabled": True,
        "helper_mode": "helper_only",
        "helper_path": "/usr/libexec/diskmanager-helper.py",
    },
    "prognosis": {
        "enabled": True,
        "conservativeness": "medium",
        "auto_recommend_safe_copy": True,
        "llm_enabled": False,
        "llm_mode": "explain_only",
        "llm_endpoint": "http://127.0.0.1:11434",
        "llm_model": "",
        "llm_timeout_s": 45,
    },
    "notifications": {
        "status_change_alerts": True,
        "controller_error_alerts": True,
        "delivery_channel": "tray",
    },
    "mail": {                      # пароля здесь нет: он в хранилище паролей
        "enabled": False,
        "host": "",
        "port": 465,
        "security": "ssl",
        "login": "",
        "to": "",
    },
    "recovery": {
        "manual_mode_only": True,
        "triple_confirmation": True,
        "log_path": "",
    },
    "power_management": {
        "apply_on_startup": False,
        "anti_wakeup_shield": True,
        "profiles_json": "{}",
        "cycle_alert_threshold_24h": 15,
    },
    "advanced": {
        "debug_logging": False,
        "show_raw_smart": False,
        "expert_mode": False,
    },
    "mcp": {
        "enabled": False,
        "allow_r1": False,
        "allow_r2": False,
        "allow_r3": False,
        "entrypoint": "diskmanager-mcp",
        "transport": "stdio",
        "host": "127.0.0.1",
        "port": 8765,
        "log_level": "info",
        "strict_jsonrpc": True,
        "allow_batch_requests": True,
        "list_changed_notifications": True,
    },
}


class AppConfig:
    """Typed wrapper around configparser with defaults and change logging."""

    def __init__(self, path: Path = _CONFIG_PATH) -> None:
        self._path = path
        self._cfg = configparser.ConfigParser()
        self.load()

    # ------------------------------------------------------------------
    # Load / Save
    # ------------------------------------------------------------------
    def load(self) -> None:
        self._cfg = configparser.ConfigParser()
        if self._path.exists():
            self._cfg.read(self._path, encoding="utf-8")
            # Upgrade path: a config written before the first-run wizard
            # existed has no ui.first_run_done — the user is not new.
            if self._cfg.sections() and not self._cfg.has_option("ui", "first_run_done"):
                self.set("ui", "first_run_done", True)
        logger.debug("AppConfig loaded from %s", self._path)

    def save(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with open(self._path, "w", encoding="utf-8") as fh:
            self._cfg.write(fh)
        logger.info("AppConfig saved to %s", self._path)

    # ------------------------------------------------------------------
    # Generic typed getters
    # ------------------------------------------------------------------
    def _default(self, section: str, key: str) -> Any:
        return _DEFAULTS.get(section, {}).get(key, "")

    def get(self, section: str, key: str) -> str:
        default = str(self._default(section, key))
        return self._cfg.get(section, key, fallback=default)

    def getint(self, section: str, key: str) -> int:
        default = int(self._default(section, key))
        return self._cfg.getint(section, key, fallback=default)

    def getfloat(self, section: str, key: str) -> float:
        default = float(self._default(section, key))
        return self._cfg.getfloat(section, key, fallback=default)

    def getbool(self, section: str, key: str) -> bool:
        default = bool(self._default(section, key))
        return self._cfg.getboolean(section, key, fallback=default)

    def set(self, section: str, key: str, value: Any) -> None:
        if not self._cfg.has_section(section):
            self._cfg.add_section(section)
        old = self._cfg.get(section, key, fallback=None)
        new = str(value)
        if old != new and section == "mail":
            logger.info("Config change [mail] %s", key)   # без адресов в журнале
        elif old != new:
            logger.info("Config change [%s] %s: %r → %r", section, key, old, new)
        self._cfg.set(section, key, new)

    # ------------------------------------------------------------------
    # Convenience properties — UI
    # ------------------------------------------------------------------
    @property
    def ui_mode(self) -> str:
        return self.get("ui", "mode")

    @property
    def language(self) -> str:
        return self.get("ui", "language")

    @property
    def theme(self) -> str:
        return self.get("ui", "theme")

    @property
    def font_scale(self) -> int:
        """Масштаб шрифта приложения в процентах (для слабовидящих)."""
        try:
            return max(50, min(300, int(self.get("ui", "font_scale"))))
        except (TypeError, ValueError):
            return 100

    @property
    def first_run_done(self) -> bool:
        return self.getbool("ui", "first_run_done")

    @property
    def start_minimized(self) -> bool:
        return self.getbool("ui", "start_minimized")

    @property
    def minimize_to_tray(self) -> bool:
        return self.getbool("ui", "minimize_to_tray")

    @property
    def remember_last_device(self) -> bool:
        return self.getbool("ui", "remember_last_device")

    @property
    def last_device(self) -> str:
        return self.get("ui", "last_device")

    @property
    def window_mode(self) -> str:
        return self.get("ui", "window_mode")

    @property
    def open_window_on_critical(self) -> bool:
        return self.getbool("ui", "open_window_on_critical")

    @property
    def open_window_on_recovery(self) -> bool:
        return self.getbool("ui", "open_window_on_recovery")

    @property
    def start_with_system(self) -> bool:
        return self.getbool("ui", "start_with_system")

    # ------------------------------------------------------------------
    # Convenience properties — Monitoring
    # ------------------------------------------------------------------
    @property
    def interval_seconds(self) -> int:
        return self.getint("monitoring", "interval_seconds")

    @property
    def smartctl_timeout(self) -> int:
        return self.getint("monitoring", "smartctl_timeout")

    @property
    def telemetry_enabled(self) -> bool:
        return self.getbool("monitoring", "telemetry_enabled")

    @property
    def telemetry_interval_s(self) -> float:
        return self.getfloat("monitoring", "telemetry_interval_s")

    @property
    def history_length(self) -> int:
        return self.getint("monitoring", "history_length")

    # ------------------------------------------------------------------
    # Convenience properties — Prognosis
    # ------------------------------------------------------------------
    @property
    def prognosis_enabled(self) -> bool:
        return self.getbool("prognosis", "enabled")

    @property
    def conservativeness(self) -> str:
        return self.get("prognosis", "conservativeness")

    @property
    def auto_recommend_safe_copy(self) -> bool:
        return self.getbool("prognosis", "auto_recommend_safe_copy")

    @property
    def llm_enabled(self) -> bool:
        return self.getbool("prognosis", "llm_enabled")

    @property
    def llm_mode(self) -> str:
        return self.get("prognosis", "llm_mode")

    @property
    def llm_endpoint(self) -> str:
        return self.get("prognosis", "llm_endpoint")

    @property
    def llm_model(self) -> str:
        """Явное имя модели; пусто — первая установленная в Ollama."""
        return self.get("prognosis", "llm_model")

    @property
    def llm_timeout_s(self) -> int:
        try:
            return max(5, min(300, int(self.get("prognosis", "llm_timeout_s"))))
        except (TypeError, ValueError):
            return 45

    # ------------------------------------------------------------------
    # Convenience properties — Notifications
    # ------------------------------------------------------------------
    @property
    def status_change_alerts(self) -> bool:
        return self.getbool("notifications", "status_change_alerts")

    @property
    def controller_error_alerts(self) -> bool:
        return self.getbool("notifications", "controller_error_alerts")

    @property
    def delivery_channel(self) -> str:
        return self.get("notifications", "delivery_channel")

    # ------------------------------------------------------------------
    # Convenience properties — Recovery
    # ------------------------------------------------------------------
    @property
    def manual_mode_only(self) -> bool:
        return self.getbool("recovery", "manual_mode_only")

    @property
    def triple_confirmation(self) -> bool:
        return self.getbool("recovery", "triple_confirmation")

    @property
    def log_path(self) -> str:
        return self.get("recovery", "log_path")

    # ------------------------------------------------------------------
    # Convenience properties — Power management
    # ------------------------------------------------------------------
    @property
    def power_apply_on_startup(self) -> bool:
        return self.getbool("power_management", "apply_on_startup")

    @property
    def power_anti_wakeup_shield(self) -> bool:
        return self.getbool("power_management", "anti_wakeup_shield")

    @property
    def power_profiles_json(self) -> str:
        return self.get("power_management", "profiles_json")

    @property
    def power_cycle_alert_threshold_24h(self) -> int:
        return self.getint("power_management", "cycle_alert_threshold_24h")

    # ------------------------------------------------------------------
    # Convenience properties — Advanced
    # ------------------------------------------------------------------
    @property
    def debug_logging(self) -> bool:
        return self.getbool("advanced", "debug_logging")

    @property
    def show_raw_smart(self) -> bool:
        return self.getbool("advanced", "show_raw_smart")

    # ------------------------------------------------------------------
    # Restore defaults for a section
    # ------------------------------------------------------------------
    def restore_section_defaults(self, section: str) -> None:
        defaults = _DEFAULTS.get(section, {})
        for key, value in defaults.items():
            self.set(section, key, value)
        logger.info("AppConfig: restored defaults for [%s]", section)
