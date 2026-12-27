"""Tests for the first-run wizard (10.7): all-present, missing smartctl,
declined pkexec password."""

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QApplication

from core.app_config import AppConfig
from core.dependency_checker import (
    DependencyItem,
    DepSeverity,
    DepStatus,
    InstallSource,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(sys.argv)


def _cfg(tmp_path):
    cfg = AppConfig(path=Path(tmp_path) / "config.ini")
    cfg.load()
    return cfg


def _item(name: str, status: DepStatus, installable: bool = True,
          severity: DepSeverity = DepSeverity.WARNING) -> DependencyItem:
    sources = []
    if installable:
        sources.append(InstallSource(
            label="APT", source_type="apt", package=name,
        ))
    return DependencyItem(
        binary=name, display_name=name, profile="runtime-core",
        severity=severity, install_sources=sources, status=status,
        impact="тестовое влияние",
    )


def _wizard(cfg, items):
    from ui.first_run_wizard import FirstRunWizard
    with patch("ui.first_run_wizard.list_dependencies", return_value=items):
        return FirstRunWizard(cfg)


def test_all_components_present(app, tmp_path):
    w = _wizard(_cfg(tmp_path), [
        _item("smartctl", DepStatus.INSTALLED),
        _item("ddrescue", DepStatus.INSTALLED),
    ])
    assert not w._install_btn.isEnabled()
    assert "на месте" in w._dep_status.text()
    w.deleteLater()


def test_missing_smartctl_enables_install(app, tmp_path):
    w = _wizard(_cfg(tmp_path), [
        _item("smartmontools (smartctl)", DepStatus.MISSING,
              severity=DepSeverity.HARD),
    ])
    assert w._install_btn.isEnabled()
    assert w._dep_list.count() == 1
    assert "✗" in w._dep_list.item(0).text()
    w.deleteLater()


def test_install_runs_installer(app, tmp_path):
    """Clicking «Установить недостающее» starts DepInstaller."""
    w = _wizard(_cfg(tmp_path), [
        _item("smartmontools", DepStatus.MISSING,
              severity=DepSeverity.HARD),
    ])
    fake = MagicMock()
    with patch("ui.first_run_wizard.DepInstaller", return_value=fake) as cls:
        w._install_missing()
        cls.assert_called_once()
        assert cls.call_args.args[0] == "smartmontools"
        fake.start.assert_called_once()
    w.deleteLater()


def test_password_decline_keeps_wizard_usable(app, tmp_path):
    """«Отказ в пароле» (pkexec cancel) → failure shown, wizard stays open."""
    w = _wizard(_cfg(tmp_path), [
        _item("smartmontools", DepStatus.MISSING,
              severity=DepSeverity.HARD),
    ])
    fake = MagicMock()
    with patch("ui.first_run_wizard.DepInstaller", return_value=fake):
        w._install_missing()
        w._on_install_finished(False, "pkexec: authentication failed")
        assert w._install_failed
        assert "authentication failed" in w._dep_status.text()
    # wizard not accepted — still operable
    assert w.result() != w.DialogCode.Accepted
    w.deleteLater()


def test_finish_persists_choices(app, tmp_path):
    cfg = _cfg(tmp_path)
    w = _wizard(cfg, [_item("smartctl", DepStatus.INSTALLED)])
    idx = w._lang_combo.findData("en")
    w._lang_combo.setCurrentIndex(idx)
    idx = w._theme_combo.findData("dark")
    w._theme_combo.setCurrentIndex(idx)
    w._finish()
    cfg2 = _cfg(tmp_path)
    assert cfg2.get("ui", "language") == "en"
    assert cfg2.get("ui", "theme") == "dark"
    assert cfg2.first_run_done
    w.deleteLater()


def test_double_click_starts_single_install(app, tmp_path):
    """Second click while a worker runs must not spawn a parallel install."""
    w = _wizard(_cfg(tmp_path), [
        _item("smartmontools", DepStatus.MISSING,
              severity=DepSeverity.HARD),
    ])
    fake = MagicMock()
    with patch("ui.first_run_wizard.DepInstaller", return_value=fake) as cls:
        w._install_missing()
        w._install_missing()
        assert cls.call_count == 1
        fake.start.assert_called_once()
        assert not w._install_btn.isEnabled()
        assert not w._start_btn.isEnabled()
    w.deleteLater()


def test_finish_blocked_while_installing(app, tmp_path):
    """Closing the wizard mid-install would kill a live QThread — blocked."""
    w = _wizard(_cfg(tmp_path), [
        _item("smartmontools", DepStatus.MISSING,
              severity=DepSeverity.HARD),
    ])
    fake = MagicMock()
    with patch("ui.first_run_wizard.DepInstaller", return_value=fake):
        w._install_missing()
        w._finish()
        assert w.result() != w.DialogCode.Accepted
        assert "Дождитесь" in w._dep_status.text()
        rejected = []
        w.rejected.connect(lambda: rejected.append(1))
        w.reject()
        assert not rejected
        # once the worker finishes, finish works again
        w._on_install_finished(True, "done")
        w._finish()
        assert w.result() == w.DialogCode.Accepted
    w.deleteLater()


def test_installer_gets_helper_path(app, tmp_path):
    """DepInstaller must receive the same helper_path used for checking."""
    from ui.first_run_wizard import FirstRunWizard
    cfg = _cfg(tmp_path)
    with patch("ui.first_run_wizard.list_dependencies",
               return_value=[_item("smartmontools", DepStatus.MISSING,
                                   severity=DepSeverity.HARD)]):
        w = FirstRunWizard(cfg, helper_path="/custom/helper.py")
    fake = MagicMock()
    with patch("ui.first_run_wizard.DepInstaller", return_value=fake) as cls:
        w._install_missing()
        assert cls.call_args.kwargs.get("helper_path") == "/custom/helper.py"
    w.deleteLater()


def test_close_event_ignored_while_installing(app, tmp_path):
    from PyQt6.QtGui import QCloseEvent
    w = _wizard(_cfg(tmp_path), [
        _item("smartmontools", DepStatus.MISSING,
              severity=DepSeverity.HARD),
    ])
    fake = MagicMock()
    with patch("ui.first_run_wizard.DepInstaller", return_value=fake):
        w._install_missing()
        ev = QCloseEvent()
        w.closeEvent(ev)
        assert not ev.isAccepted()
    w.deleteLater()


def test_thread_crash_unblocks_wizard(app, tmp_path):
    """If the worker dies without install_finished, the safety net on
    QThread.finished must reset the wizard state."""
    from PyQt6.QtCore import QThread

    class _DeadThread(QThread):
        def run(self):
            return  # exits instantly, never emits install_finished

    w = _wizard(_cfg(tmp_path), [_item("smartctl", DepStatus.INSTALLED)])
    dead = _DeadThread(w)
    w._installer = dead
    w._install_btn.setEnabled(False)
    w._start_btn.setEnabled(False)
    dead.finished.connect(w._on_install_thread_done)
    dead.start()
    assert dead.wait(3000)
    app.processEvents()
    assert w._installer is None
    assert w._start_btn.isEnabled()
    w.deleteLater()


def test_reject_marks_first_run_done(app, tmp_path):
    cfg = _cfg(tmp_path)
    w = _wizard(cfg, [_item("smartctl", DepStatus.INSTALLED)])
    w.reject()
    assert cfg.first_run_done is True
    cfg2 = AppConfig(path=cfg._path)
    cfg2.load()
    assert cfg2.first_run_done is True
    w.deleteLater()


def test_existing_config_migrates_first_run_done(tmp_path):
    # Upgrade path: config written before the wizard existed has
    # sections but no first_run_done key → user is not new.
    p = Path(tmp_path) / "config.ini"
    p.write_text("[ui]\nlanguage = ru\n[monitoring]\ninterval_seconds = 300\n")
    cfg = AppConfig(path=p)
    assert cfg.first_run_done is True


def test_fresh_install_shows_wizard(tmp_path):
    # Fresh install: config.ini.example content WITH the key → not done.
    p = Path(tmp_path) / "config.ini"
    p.write_text("[ui]\nlanguage = ru\nfirst_run_done = false\n")
    cfg = AppConfig(path=p)
    assert cfg.first_run_done is False


def test_example_config_declares_first_run_done():
    example = Path(__file__).resolve().parent.parent / "config.ini.example"
    assert "first_run_done" in example.read_text()
