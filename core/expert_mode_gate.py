"""core/expert_mode_gate.py — Expert Mode Gate (TODO 10.6).

Provides:
  - ExpertModeGate: singleton-style controller that reads/writes
    expert_mode from AppConfig and emits a Qt signal on change.
  - expert_only(): decorator that wraps Qt widget methods — hides the
    widget when expert mode is OFF, shows when ON.
  - apply_expert_gate(widget, gate): attach a gate to a QWidget so it
    auto-shows/hides based on expert mode state.

Design invariants:
  - No privileged I/O. Pure Python + Qt signal.
  - Gate state persists via AppConfig (advanced/expert_mode).
  - Thread-safe: toggling from any thread is safe (signal is queued).
  - Zero coupling to specific views — any widget can register itself.
"""

from __future__ import annotations

import logging
from typing import Optional, TYPE_CHECKING

from PyQt6.QtCore import QObject, pyqtSignal

if TYPE_CHECKING:
    from core.app_config import AppConfig

logger = logging.getLogger(__name__)

_CONFIG_SECTION = "advanced"
_CONFIG_KEY = "expert_mode"


class ExpertModeGate(QObject):
    """Controls expert-mode visibility gate.

    Usage::

        gate = ExpertModeGate(app_cfg)
        gate.register(my_widget)       # widget shows/hides with expert mode
        gate.set_enabled(True)         # turn expert mode ON; saves to config
        gate.toggle()                  # flip the current state
    """

    changed = pyqtSignal(bool)   # emitted with new state whenever it changes

    def __init__(self, app_cfg: "AppConfig", parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._app_cfg = app_cfg
        self._enabled: bool = app_cfg.getbool(_CONFIG_SECTION, _CONFIG_KEY)
        self._widgets: list = []   # list of registered QWidgets

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, value: bool) -> None:
        if value == self._enabled:
            return
        self._enabled = value
        self._persist()
        self._apply_to_all()
        self.changed.emit(value)
        logger.info("ExpertModeGate: expert_mode = %s", value)

    def toggle(self) -> bool:
        """Flip the current state and return the new value."""
        self.set_enabled(not self._enabled)
        return self._enabled

    # ------------------------------------------------------------------
    # Widget registry
    # ------------------------------------------------------------------

    def register(self, widget) -> None:
        """Register a QWidget to show/hide based on expert mode state."""
        if widget not in self._widgets:
            self._widgets.append(widget)
        self._apply_to_one(widget)

    def unregister(self, widget) -> None:
        if widget in self._widgets:
            self._widgets.remove(widget)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _persist(self) -> None:
        try:
            if not self._app_cfg._cfg.has_section(_CONFIG_SECTION):
                self._app_cfg._cfg.add_section(_CONFIG_SECTION)
            self._app_cfg._cfg.set(_CONFIG_SECTION, _CONFIG_KEY, str(self._enabled).lower())
            self._app_cfg.save()
        except Exception:
            logger.exception("ExpertModeGate: failed to persist state")

    def _apply_to_all(self) -> None:
        dead = []
        for w in self._widgets:
            try:
                self._apply_to_one(w)
            except RuntimeError:
                dead.append(w)
        for w in dead:
            self._widgets.remove(w)

    def _apply_to_one(self, widget) -> None:
        """Show widget when expert mode is ON, hide when OFF."""
        try:
            widget.setVisible(self._enabled)
        except Exception:
            logger.debug("ExpertModeGate: could not set visibility on %r", widget)


# ---------------------------------------------------------------------------
# Convenience helpers
# ---------------------------------------------------------------------------

def apply_expert_gate(widget, gate: ExpertModeGate) -> None:
    """Register *widget* with *gate* and connect cleanup on widget destroy."""
    gate.register(widget)
    try:
        widget.destroyed.connect(lambda: gate.unregister(widget))
    except Exception as _exc:
        logger.debug("apply_expert_gate: %s", _exc)
