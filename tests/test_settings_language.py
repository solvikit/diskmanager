"""Settings: комбо языка — «Язык системы» первым пунктом, сохраняет auto."""

import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from core.app_config import AppConfig  # noqa: E402
from ui.views.settings_view import SettingsView  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _view() -> SettingsView:
    cfg = AppConfig(path=Path(tempfile.mkdtemp()) / "config.ini")
    return SettingsView(app_cfg=cfg)


def test_system_language_item_is_first_and_default():
    view = _view()
    assert view._lang_combo.itemData(0) == "auto"
    # Конфиг по умолчанию = auto → выбран «Язык системы»
    assert view._lang_combo.currentData() == "auto"
    view.close()


def test_explicit_language_selected_when_configured():
    cfg = AppConfig(path=Path(tempfile.mkdtemp()) / "config.ini")
    cfg.set("ui", "language", "en")
    view = SettingsView(app_cfg=cfg)
    assert view._lang_combo.currentData() == "en"
    view.close()
