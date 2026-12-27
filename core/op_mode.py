"""core/op_mode.py — Operational mode manager (Auto / Manual).

Auto-mode  : read-only monitoring; destructive operations are blocked.
Manual-mode: destructive operations require explicit user confirmation.

The current mode is persisted in config.ini under [operation] / mode.
"""

from __future__ import annotations

import configparser
import logging
from enum import Enum
from pathlib import Path
from typing import Optional

from core.i18n import _

logger = logging.getLogger(__name__)

_CONFIG_SECTION = "operation"
_CONFIG_KEY = "mode"


class OpMode(str, Enum):
    AUTO = "auto"
    MANUAL = "manual"

    @classmethod
    def from_str(cls, value: str) -> "OpMode":
        """Parse case-insensitively; unknown values fall back to AUTO."""
        try:
            return cls(value.strip().lower())
        except ValueError:
            logger.warning("Unknown op_mode value %r — falling back to auto", value)
            return cls.AUTO


def load_op_mode(config_path: Path) -> OpMode:
    """Read op_mode from *config_path*.  Returns AUTO if section/key absent."""
    cfg = configparser.ConfigParser()
    cfg.read(config_path)
    raw = cfg.get(_CONFIG_SECTION, _CONFIG_KEY, fallback=OpMode.AUTO.value)
    return OpMode.from_str(raw)


def save_op_mode(config_path: Path, mode: OpMode) -> None:
    """Persist *mode* to *config_path* (creates section if needed)."""
    cfg = configparser.ConfigParser()
    cfg.read(config_path)
    if not cfg.has_section(_CONFIG_SECTION):
        cfg.add_section(_CONFIG_SECTION)
    cfg.set(_CONFIG_SECTION, _CONFIG_KEY, mode.value)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with open(config_path, "w", encoding="utf-8") as fh:
        cfg.write(fh)
    logger.info("op_mode saved: %s -> %s", config_path, mode.value)


class OpModeManager:
    """Runtime holder for the current operational mode.

    Provides helpers used by the GUI layer:
      - ``is_auto()`` / ``is_manual()``
      - ``confirm_destructive(operation, device, parent)`` — shows a
        QMessageBox in Manual-mode; always blocks in Auto-mode.
      - ``toggle()`` — switch between AUTO and MANUAL and persist.
    """

    def __init__(self, config_path: Path, initial_mode: Optional[OpMode] = None):
        self._config_path = config_path
        self._mode: OpMode = initial_mode if initial_mode is not None else load_op_mode(config_path)
        logger.info("OpModeManager initialised: mode=%s", self._mode.value)

    # ------------------------------------------------------------------
    # Accessors
    # ------------------------------------------------------------------

    @property
    def mode(self) -> OpMode:
        return self._mode

    def is_auto(self) -> bool:
        return self._mode is OpMode.AUTO

    def is_manual(self) -> bool:
        return self._mode is OpMode.MANUAL

    # ------------------------------------------------------------------
    # Mode switching
    # ------------------------------------------------------------------

    def set_mode(self, mode: OpMode) -> None:
        if mode is self._mode:
            return
        # Persist first: on write failure the runtime mode must stay unchanged,
        # otherwise UI and manager disagree about the active mode.
        save_op_mode(self._config_path, mode)
        self._mode = mode
        logger.info("op_mode changed to: %s", mode.value)

    def toggle(self) -> OpMode:
        """Switch AUTO <-> MANUAL, persist, return new mode."""
        new = OpMode.MANUAL if self._mode is OpMode.AUTO else OpMode.AUTO
        self.set_mode(new)
        return new
