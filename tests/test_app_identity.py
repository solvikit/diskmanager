"""Иконка окна: связь с ярлыком и файл иконки (KDE/Wayland)."""

import os
import re
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parents[1]
MAIN = (ROOT / "main.py").read_text(encoding="utf-8")


def test_desktop_file_name_matches_installed_desktop_entry():
    # Wayland ищет ярлык по app_id: имя должно совпадать с файлом .desktop
    app_id = re.search(r'app\.setDesktopFileName\("([^"]+)"\)', MAIN).group(1)
    entry = ROOT / "packaging" / f"{app_id}.desktop"
    assert "Icon=diskmanager\n" in entry.read_text(encoding="utf-8")


def test_window_icon_file_is_loadable():
    pytest.importorskip("PyQt6.QtWidgets")
    from PyQt6.QtGui import QIcon
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    name = re.search(r'setWindowIcon\(.*"resources" / "([^"]+)"', MAIN).group(1)
    path = ROOT / "resources" / name
    assert path.is_file()
    assert not QIcon(str(path)).pixmap(64, 64).isNull()
