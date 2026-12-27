"""Настройка размера шрифта для слабовидящих (ui.font_scale)."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication  # noqa: E402

from unittest.mock import patch  # noqa: E402

from core.app_config import AppConfig  # noqa: E402
from ui.views.settings_view import SettingsView  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _view(tmp_path):
    path = tmp_path / "cfg.ini"
    return SettingsView(app_cfg=AppConfig(path=path)), path


class TestFontScaleConfig:
    def test_default_100(self, tmp_path):
        assert AppConfig(path=tmp_path / "c.ini").font_scale == 100

    def test_saved_value_read_back(self, tmp_path):
        path = tmp_path / "c.ini"
        cfg = AppConfig(path=path)
        cfg.set("ui", "font_scale", 150)
        cfg.save()
        assert AppConfig(path=path).font_scale == 150


class TestFontScaleCombo:
    def test_options(self, tmp_path):
        v, _ = _view(tmp_path)
        data = [v._font_combo.itemData(i)
                for i in range(v._font_combo.count())]
        assert data == [100, 125, 150, 200]

    def test_save_writes_scale(self, tmp_path):
        v, path = _view(tmp_path)
        idx = next(i for i in range(v._font_combo.count())
                   if v._font_combo.itemData(i) == 150)
        v._font_combo.setCurrentIndex(idx)
        with patch("ui.views.settings_view.QMessageBox"):
            v._save()
        assert AppConfig(path=path).font_scale == 150

    def test_saved_value_selected_in_combo(self, tmp_path):
        path = tmp_path / "cfg.ini"
        cfg = AppConfig(path=path)
        cfg.set("ui", "font_scale", 200)
        cfg.save()
        v, _ = _view(tmp_path)
        assert v._font_combo.currentData() == 200

    def test_apply_without_edit_keeps_saved_value(self, tmp_path):
        # Apply без правки комбо не затирает сохранённое значение,
        # даже если оно нестандартное и комбо его не отобразило.
        path = tmp_path / "cfg.ini"
        cfg = AppConfig(path=path)
        cfg.set("ui", "font_scale", 140)
        cfg.save()
        v, _ = _view(tmp_path)
        with patch("ui.views.settings_view.QMessageBox"):
            v._save()
        assert AppConfig(path=path).font_scale == 140


class TestApplyFontScale:
    def test_scale_applies_and_does_not_accumulate(self, monkeypatch):
        import core.theme as th
        monkeypatch.setattr(th, "_BASE_POINT_SIZE", None)
        base = _app.font().pointSizeF()
        th.apply_font_scale(_app, 150)
        assert _app.font().pointSizeF() == (base + 1.0) * 1.5
        th.apply_font_scale(_app, 100)
        assert _app.font().pointSizeF() == base + 1.0
        # повторный вызов не наращивает базу
        th.apply_font_scale(_app, 200)
        assert _app.font().pointSizeF() == (base + 1.0) * 2.0


class TestLiveFontRefit:
    def test_refit_sidebar_follows_font_scale(self, monkeypatch):
        import core.theme as th
        from PyQt6.QtGui import QFont
        # детерминированная база: другие тесты могли оставить шрифт увеличенным
        _app.setFont(QFont(_app.font().family(), 9))
        monkeypatch.setattr(th, "_BASE_POINT_SIZE", None)
        th.apply_font_scale(_app, 100)
        from core.device_state_store import DeviceStateStore
        from ui.main_window import DiskDiagnosticsCenterWindow, _get_sections

        store = DeviceStateStore()
        win = DiskDiagnosticsCenterWindow(store)
        try:
            w_before = win._sidebar.width()
            th.apply_font_scale(_app, 200)
            win._refit_font_layout()
            fm = win.fontMetrics()
            want = max(220, max(fm.horizontalAdvance(l)
                                for _, l in _get_sections()) + 20 + 40)
            assert win._sidebar.width() == want
            assert win._sidebar.width() > w_before
            # возврат к 100% сужает обратно
            th.apply_font_scale(_app, 100)
            win._refit_font_layout()
            assert win._sidebar.width() == w_before
        finally:
            th.apply_font_scale(_app, 100)
            win.close()
            win.deleteLater()
