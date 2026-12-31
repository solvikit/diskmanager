"""Выбор папки: слева — домашняя папка и все подключённые диски.

Окно Qt само показывает там только «Компьютер» и домашнюю папку.
"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QDir, QUrl
from PyQt6.QtWidgets import QDialog, QFileDialog

_ROOTS = ("/media/", "/run/media/", "/mnt/")


def _unescape(s: str) -> str:
    return (s.replace("\\040", " ").replace("\\011", "\t")
            .replace("\\012", "\n").replace("\\134", "\\"))


def writable_mounts(skip=None, table: str = "/proc/self/mounts") -> list[str]:
    """Точки подключения дисков, доступных для записи.

    Читаем только таблицу ядра, сами диски не трогаем: обращение к
    зависшей карте остановило бы окно. ``skip(устройство)`` → True —
    диск не показывать.
    """
    try:
        lines = Path(table).read_text(
            encoding="utf-8", errors="surrogateescape").splitlines()
    except OSError:
        return []
    found: list[str] = []
    for line in lines:
        fields = line.split(" ")
        if len(fields) < 4:
            continue
        dev, mp = _unescape(fields[0]), _unescape(fields[1])
        if (dev.startswith("/dev/") and mp.startswith(_ROOTS)
                and "ro" not in fields[3].split(",")
                and not (skip and skip(dev))):
            found.append(mp)
    # Подключённое внутри другого диска отдельной строкой не показываем.
    return sorted({mp for mp in found
                   if not any(mp.startswith(o + "/") for o in found)})


def pick_folder(parent, title: str, start: str = "", skip=None) -> str:
    """Путь выбранной папки или пустая строка."""
    dlg = QFileDialog(parent, title, start or QDir.homePath())
    dlg.setFileMode(QFileDialog.FileMode.Directory)
    dlg.setOption(QFileDialog.Option.ShowDirsOnly, True)
    dlg.setSidebarUrls([QUrl.fromLocalFile(p) for p in (
        "/", QDir.homePath(), *writable_mounts(skip))])
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    files = dlg.selectedFiles()
    dlg.deleteLater()
    return files[0] if ok and files else ""
