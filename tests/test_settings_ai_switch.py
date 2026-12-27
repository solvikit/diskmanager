"""Settings: тумблер «Доступ ИИ» сразу пишет [mcp] enabled в config.ini."""
import os
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from core.app_config import AppConfig  # noqa: E402
from ui.views.settings_view import SettingsView  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _view():
    path = Path(tempfile.mkdtemp()) / "config.ini"
    return SettingsView(app_cfg=AppConfig(path=path)), path


def test_default_is_off():
    v, _ = _view()
    assert v._ai_access.isChecked() is False


def test_toggle_saves_immediately_without_apply():
    v, path = _view()
    v._ai_access.setChecked(True)
    assert AppConfig(path=path).getbool("mcp", "enabled") is True
    v._ai_access.setChecked(False)
    assert AppConfig(path=path).getbool("mcp", "enabled") is False


def test_reload_does_not_write_config():
    v, path = _view()
    v._load()
    assert not path.exists()


def test_save_failure_reverts_toggle_and_hint():
    """Ошибка save(): переключатель и hint возвращаются к сохранённому
    состоянию — «выключено» показывается только после успешной записи."""
    from unittest.mock import patch
    v, path = _view()
    v._ai_access.setChecked(True)
    assert AppConfig(path=path).getbool("mcp", "enabled") is True

    with patch.object(v._app_cfg, "save", side_effect=PermissionError("ro")):
        with patch("ui.views.settings_view.QMessageBox.warning"):
            v._ai_access.setChecked(False)  # попытка выключить — save падает

    assert v._ai_access.isChecked() is True
    assert v._app_cfg.getbool("mcp", "enabled") is True
    assert "Включено" in v._ai_access_hint.text()
