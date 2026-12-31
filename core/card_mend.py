"""Щадящее дочитывание файла по кускам (итерация 2б).

Больная карта при каждом чтении портит новое место, поэтому две суммы
целого файла могут не совпасть никогда. Сверяем куски: кусок принят, когда
его одинаково отдали два чтения. Повторы идут проходами по файлу, а не
подряд: сразу повторённое чтение ридер может отдать из своей памяти.
"""
from __future__ import annotations

import errno
import hashlib
import mmap
import os
from pathlib import Path
from typing import Callable, List, Optional

BLOCK = 32 * 1024
_MAX_ERRORS = 64          # подряд: дальше идём прыжками, не мучая карту
_MAX_STEP = 1024          # самый длинный прыжок — 32 МБ
_ZERO = bytes(BLOCK)


class CardGone(OSError):
    """Ридер или карта пропали: это пауза, а не нечитаемое место."""


def _digest(data) -> bytes:
    return hashlib.sha256(data).digest()


def _sweep(count: int, read: Callable[[int], bool]) -> None:
    """Один проход: длинное мёртвое место перепрыгиваем растущим шагом.

    Попали на живое — возвращаемся назад до первой ошибки, чтобы не
    потерять читаемое, которое перепрыгнули.
    shortcut: живой островок целиком внутри прыжка не находим; понадобится —
    снимать образ карты.
    """
    i, tried, errors, step = 0, -1, 0, 1
    while i < count:
        if read(i):
            for j in range(i - 1, tried, -1):
                if not read(j):
                    break
            errors, step = 0, 1
        else:
            errors += 1
            if errors >= _MAX_ERRORS:
                step = min(step * 2, _MAX_STEP)
        tried = i
        # Последний кусок пробуем всегда: за ним может быть живой хвост.
        i = i + step if i + step < count or i == count - 1 else count - 1


def mend_file(src: Path, fout, prev: Optional[Path], reads: int,
              tick: Callable[[int], None], gone: Callable[[], bool],
              _preadv=os.preadv) -> Optional[dict]:
    """Собрать файл в ``fout`` (открыт «w+b»); карту только читаем.

    ``prev`` — прошлая копия того же размера: её куски считаются ещё одним
    чтением, кроме пустых (нули могли остаться от нечитаемого места).
    Ответ ``{"size", "holes", "disputed"}`` в байтах: места, не
    отданные картой (в файле — нули), и места без двух совпавших чтений.
    ``None`` — прямого чтения нет: повторы пришли бы из памяти системы.
    """
    try:
        fd = os.open(str(src), os.O_RDONLY | os.O_DIRECT)
    except OSError as e:
        if e.errno in (errno.EINVAL, errno.ENOTSUP):
            return None
        raise
    try:
        size = os.fstat(fd).st_size
        count = (size + BLOCK - 1) // BLOCK
        seen: List[set] = [set() for _ in range(count)]
        done: List[Optional[bytes]] = [None] * count
        fout.truncate(size)
        if prev is not None:
            with open(prev, "rb") as fp:
                for i in range(count):
                    data = fp.read(BLOCK)
                    fout.seek(i * BLOCK)
                    fout.write(data)
                    if data != _ZERO[:len(data)]:
                        seen[i].add(_digest(data))
                    tick(len(data))
        buf = mmap.mmap(-1, BLOCK)               # выровнен по странице
        mv = memoryview(buf)

        def _read(i: int) -> bool:
            """Прочитать кусок; ``False`` — карта его не отдала."""
            if done[i] is not None:
                return True
            off = i * BLOCK
            need = min(BLOCK, size - off)
            tick(0)
            try:
                got = _preadv(fd, [mv[:(need + 511) // 512 * 512]], off)
                if got < need:
                    raise OSError(errno.EIO, "short read")
            except OSError as e:
                if e.errno != errno.EINVAL and gone():
                    raise CardGone(errno.ENODEV, "card gone") from e
                if e.errno == errno.EINVAL:
                    raise
                return False
            d = _digest(mv[:need])
            if d in seen[i] or not seen[i]:
                fout.seek(off)
                fout.write(mv[:need])
            if d in seen[i]:
                done[i] = d
            seen[i].add(d)
            return True

        for _pass in range(reads):
            try:
                _sweep(count, _read)
            except OSError as e:
                if e.errno == errno.EINVAL:
                    return None
                raise
            if all(d is not None for d in done):
                break
        fout.flush()
        os.fsync(fout.fileno())
        # На диск должно лечь именно то, что сверено.
        try:
            os.posix_fadvise(fout.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass
        holes = disputed = 0
        for i in range(count):
            need = min(BLOCK, size - i * BLOCK)
            if not seen[i]:
                holes += need
            elif done[i] is None:
                disputed += need
            else:
                fout.seek(i * BLOCK)
                if _digest(fout.read(need)) != done[i]:
                    e = OSError(errno.EIO, "destination differs")
                    e.dst_side = True
                    raise e
                tick(need)
        return {"size": size, "holes": holes, "disputed": disputed}
    finally:
        os.close(fd)
