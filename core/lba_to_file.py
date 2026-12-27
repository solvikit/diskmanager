"""core/lba_to_file.py — map a disk LBA to files (pure parsing functions).

Парсеры работают с текстовым выводом `debugfs icheck/ncheck` (ext2-4) и
`ntfscluster -s` (NTFS) — без root. Сам запуск команд — helper `lba-to-file`
(только чтение). XFS/btrfs и прочие ФС не поддерживаются: вызывающий код
возвращает files=None → UI «не удалось определить, какие файлы затронуты».
"""

from __future__ import annotations

import re


def fs_block_for_lba(lba: int, part_start: int, fs_block_size: int) -> int | None:
    """lba и part_start — в секторах по 512 байт (так их отдают sysfs и наш скан)."""
    if lba < part_start:
        return None
    return (lba - part_start) * 512 // fs_block_size


def parse_debugfs_icheck(text: str) -> dict[int, int]:
    """'Block\tInode number\n123\t45\n124\t<block not found>' -> {123: 45}"""
    out = {}
    for line in text.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].strip().isdigit():
            out[int(parts[0])] = int(parts[1])
    return out


def parse_debugfs_ncheck(text: str) -> dict[int, str]:
    """'Inode\tPathname\n45\t/Архив/IMG.jpg' -> {45: '/Архив/IMG.jpg'}"""
    out = {}
    for line in text.splitlines()[1:]:
        parts = line.split("\t", 1)
        if len(parts) == 2 and parts[0].strip().isdigit():
            out[int(parts[0])] = parts[1].strip()
    return out


_NTFS_ATTR_SUFFIX = re.compile(r"/\$[A-Z_]+$")


def parse_ntfscluster(text: str) -> dict[int, str]:
    """Вывод `ntfscluster -s <сектор> <раздел>` -> {inode: путь}.

    Образец реального вывода (tests/data/ntfscluster_sample.txt)::

        Searching for sector 0
        Inode 7 /$Boot/$DATA
        * one inode found

    Строки вида «Inode <n> <путь>/<$ATTR>»; суффикс атрибута (/$DATA и т.п.)
    отрезается — пользователю нужен путь файла, а не имя атрибута.
    """
    out: dict[int, str] = {}
    for line in text.splitlines():
        m = re.match(r"^Inode\s+(\d+)\s+(.+)$", line.strip())
        if not m:
            continue
        ino = int(m.group(1))
        path = _NTFS_ATTR_SUFFIX.sub("", m.group(2).strip())
        out.setdefault(ino, path)
    return out
