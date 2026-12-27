"""Где лежат настройки: рядом с кодом при запуске из исходников, в домашней папке — у пакета."""

from pathlib import Path

import pytest

from core import app_config
from core.op_mode import OpMode, save_op_mode


@pytest.fixture
def package(tmp_path):
    """Каталог, похожий на установленный /opt/diskmanager."""
    app = tmp_path / "opt"
    (app / "bin").mkdir(parents=True)
    (app / "bin/diskmanager-gui").touch()
    return app


def test_source_checkout_keeps_config_next_to_code(tmp_path):
    assert app_config.config_path_for(tmp_path) == tmp_path / "config.ini"


def test_package_uses_home_config(package, monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert app_config.config_path_for(package) == Path.home() / ".config/diskmanager/config.ini"


def test_package_respects_xdg_config_home(package, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    assert app_config.config_path_for(package) == tmp_path / "xdg/diskmanager/config.ini"


def test_relative_xdg_config_home_is_ignored(package, monkeypatch):
    # Спецификация XDG: относительный путь недействителен
    monkeypatch.setenv("XDG_CONFIG_HOME", "rel")
    assert app_config.config_path_for(package) == Path.home() / ".config/diskmanager/config.ini"


def test_first_save_creates_directory(tmp_path):
    path = tmp_path / "new/diskmanager/config.ini"
    cfg = app_config.AppConfig(path=path)
    cfg.set("mcp", "enabled", True)
    cfg.save()
    assert app_config.AppConfig(path=path).getbool("mcp", "enabled")


def test_op_mode_save_creates_directory(tmp_path):
    path = tmp_path / "new/diskmanager/config.ini"
    save_op_mode(path, OpMode.MANUAL)
    assert path.is_file()


def test_all_readers_use_the_same_file():
    root = Path(__file__).resolve().parents[1]
    for rel in ("main.py", "core/smart_parser.py", "modules/smart_monitor.py"):
        assert '"config.ini"' not in (root / rel).read_text(encoding="utf-8"), rel
