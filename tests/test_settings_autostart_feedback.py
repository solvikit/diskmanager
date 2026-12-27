"""Settings: ошибка автозапуска видна пользователю; «без окна» не дублирует «Трей-первый»."""

import os
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from core.app_config import AppConfig  # noqa: E402
from ui.views.settings_view import SettingsView  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _view() -> SettingsView:
    cfg = AppConfig(path=Path(tempfile.mkdtemp()) / "config.ini")
    return SettingsView(app_cfg=cfg)


def test_start_minimized_disabled_in_tray_first():
    # W4.1: отдельного чекбокса «не открывать окно» больше нет — радиокнопка
    # «вместе с системой, значок в трее» сама фиксирует tray-first +
    # start_minimized; «окно» — window-first + окно при старте.
    v = _view()
    with patch.object(QMessageBox, "information"), \
         patch.object(v._autostart_manager, "sync_with_config", return_value=True), \
         patch.object(v._autostart_manager, "is_enabled", return_value=True):
        v._radio_auto_tray.setChecked(True)
        v._save()
        assert v._app_cfg.window_mode == "tray-first"
        assert v._app_cfg.start_minimized
        v._radio_auto_window.setChecked(True)
        v._save()
        assert v._app_cfg.window_mode == "window-first"
        assert not v._app_cfg.start_minimized


def test_autostart_failure_shows_warning():
    v = _view()
    v._start_with_system.setChecked(True)
    with patch.object(v._autostart_manager, "sync_with_config", return_value=False), \
         patch("ui.views.settings_view._warn_q") as warn, \
         patch("ui.views.settings_view._info_q"):
        v._save()
    assert warn.called


def test_autostart_ok_no_warning():
    v = _view()
    v._start_with_system.setChecked(True)
    with patch.object(v._autostart_manager, "sync_with_config", return_value=True), \
         patch.object(v._autostart_manager, "is_enabled", return_value=True), \
         patch.object(QMessageBox, "warning") as warn, \
         patch.object(QMessageBox, "information"):
        v._save()
    assert not warn.called
