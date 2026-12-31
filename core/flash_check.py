"""core/flash_check.py — проверка флешки на поддельный объём (W5.3).

Механика: ``f3write <точка монтирования>`` заполняет свободное место
файлами ``N.h2w``, ``f3read`` читает их обратно и считает испорченные
сектора. Обе программы работают от имени пользователя — root не нужен.
Данные пользователя не затрагиваются; после проверки файлы ``*.h2w``
удаляются. Разрушающий ``f3probe`` не используется.

Формат вывода f3read (f3 7.x/8.x, реальные прогоны)::

    F3 read 7.2
    Copyright (C) 2010 Digirati Internet LTDA.
    This is free software; see the source for copying conditions.

                      SECTORS      ok/corrupted/changed/overwritten
    Validating file 1.h2w ... 1942960/        0/      0/      0
    ...
      Data OK: 948.71 MB (1942960 sectors)
    Data LOST: 0.00 Byte (0 sectors)
             Corrupted: 0.00 Byte (0 sectors)
      Slightly changed: 0.00 Byte (0 sectors)
           Overwritten: 0.00 Byte (0 sectors)
    Average reading speed: 835.91 MB/s

Формат вывода f3write::

    Free space: 3.74 GB
    Creating file 1.h2w ... OK!
    ...
    Free space: 0.00 Byte
    Average writing speed: 2.22 MB/s

Источники формата (образцы — tests/data/f3read_*.txt, f3write_sample.txt):
  - https://fight-flash-fraud.readthedocs.io/en/latest/usage.html
  - https://3ds.hacks.guide/f3-(linux).html
  - https://kb.offsec.nl/tools/other/f3/
  - https://unix.stackexchange.com/q/438449
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# f3write пишет файлы ~1 ГБ — оценка числа файлов по «Free space».
_F3WRITE_FILE_BYTES = 1 << 30
_H2W_GLOB = "*.h2w"

ProgressFn = Callable[[dict], None]
# (argv, on_line) -> (returncode, полный текст stdout)
RunnerFn = Callable[[list, Callable[[str], None]], "tuple[int, str]"]

_UNIT_BYTES = {
    "byte": 1, "kb": 1 << 10, "mb": 1 << 20, "gb": 1 << 30, "tb": 1 << 40,
}

# «Data OK: 948.71 MB (1942960 sectors)» / «Data LOST: 119.55 MB (… sectors)»
_DATA_RE = re.compile(
    r"Data\s+(OK|LOST):\s*([\d.,]+\s*\S+)\s*\((\d+)\s*sectors?\)",
    re.IGNORECASE)
_SPEED_RE = re.compile(
    r"Average\s+(reading|writing)\s+speed:\s*(\S.*)", re.IGNORECASE)
_FREE_RE = re.compile(r"Free space:\s*([\d.,]+)\s*(\S+)", re.IGNORECASE)
_CREATE_FILE_RE = re.compile(r"Creating file\s+(\d+)\.h2w", re.IGNORECASE)
_VALIDATE_FILE_RE = re.compile(r"Validating file\s+(\d+)\.h2w", re.IGNORECASE)
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)%")


def _parse_size(num: str, unit: str) -> int:
    """«3.74 GB» → байты (f3 использует двоичные единицы с подписью MB/GB)."""
    try:
        return int(float(num.replace(",", ".")) * _UNIT_BYTES[unit.lower()])
    except (KeyError, ValueError):
        return 0


# ---------------------------------------------------------------------------
# Разбор вывода (чистые функции)
# ---------------------------------------------------------------------------

@dataclass
class F3ReadSummary:
    """Итог f3read: посекторный счёт и человеческие величины."""
    ok_sectors: Optional[int] = None
    lost_sectors: Optional[int] = None
    ok_h: str = ""            # объём целых данных, как напечатал f3
    lost_h: str = ""          # объём потерянных данных
    read_speed: str = ""
    files_seen: int = 0       # сколько файлов прошло валидацию

    @property
    def parsed(self) -> bool:
        """Итоговая строка «Data OK/Data LOST» найдена."""
        return self.ok_sectors is not None and self.lost_sectors is not None

    @property
    def fake(self) -> Optional[bool]:
        """True — данные теряются (подделка, износ или ридер —
        по выводу f3 не различить); None — вердикт неизвестен.

        None также когда проверено 0 секторов (ok=0 и lost=0): «подлинная»
        без проверенных данных — ложное заверение.
        """
        if not self.parsed:
            return None
        if self.ok_sectors + self.lost_sectors == 0:
            return None
        return self.lost_sectors > 0


@dataclass
class F3WriteSummary:
    """Итог f3write: число созданных файлов и скорость записи."""
    files_created: int = 0
    free_bytes: int = 0       # «Free space» до записи (оценка объёма проверки)
    write_speed: str = ""


def parse_f3read(text: str) -> F3ReadSummary:
    """Разбор полного вывода f3read. Не бросает исключений на «мусоре»."""
    s = F3ReadSummary()
    for m in _DATA_RE.finditer(text):
        size_h, sectors = m.group(2).strip(), int(m.group(3))
        if m.group(1).upper() == "OK":
            s.ok_h, s.ok_sectors = size_h, sectors
        else:
            s.lost_h, s.lost_sectors = size_h, sectors
    for m in _SPEED_RE.finditer(text):
        if m.group(1).lower() == "reading":
            s.read_speed = m.group(2).strip()
    files = [int(m.group(1)) for m in _VALIDATE_FILE_RE.finditer(text)]
    s.files_seen = max(files) if files else 0
    return s


def parse_f3write(text: str) -> F3WriteSummary:
    """Разбор полного вывода f3write."""
    s = F3WriteSummary()
    files = [int(m.group(1)) for m in _CREATE_FILE_RE.finditer(text)]
    s.files_created = max(files) if files else 0
    for m in _FREE_RE.finditer(text):  # первое «Free space» — до записи
        s.free_bytes = s.free_bytes or _parse_size(m.group(1), m.group(2))
    for m in _SPEED_RE.finditer(text):
        if m.group(1).lower() == "writing":
            s.write_speed = m.group(2).strip()
    return s


def f3write_file_index(line: str) -> Optional[int]:
    """Номер файла из строки «Creating file N.h2w …» — для прогресса."""
    m = _CREATE_FILE_RE.search(line)
    return int(m.group(1)) if m else None


def f3read_file_index(line: str) -> Optional[int]:
    """Номер файла из строки «Validating file N.h2w …» — для прогресса."""
    m = _VALIDATE_FILE_RE.search(line)
    return int(m.group(1)) if m else None


def f3_percent(line: str) -> Optional[float]:
    """Процент всей записи/чтения из вывода ``--show-progress=1``."""
    m = _PERCENT_RE.search(line)
    return float(m.group(1)) if m else None


def f3write_free_bytes(line: str) -> Optional[int]:
    """«Free space: 3.74 GB» → байты; иначе None."""
    m = _FREE_RE.search(line)
    return _parse_size(m.group(1), m.group(2)) if m else None


# ---------------------------------------------------------------------------
# Точка монтирования устройства (lsblk, без root)
# ---------------------------------------------------------------------------

def mountpoints_from_lsblk(json_text: str) -> list[str]:
    """Точки монтирования устройства и разделов из ``lsblk -J -o NAME,MOUNTPOINTS``.

    Поддерживает и старый формат с ключом ``mountpoint`` (строка).
    """
    out: list[str] = []
    try:
        data = json.loads(json_text)
    except ValueError:
        return out

    def _walk(nodes) -> None:
        for node in nodes or []:
            mps = node.get("mountpoints")
            if mps is None:
                mp = node.get("mountpoint")
                mps = [mp] if mp else []
            for mp in mps:
                if mp:
                    out.append(mp)
            _walk(node.get("children"))

    _walk(data.get("blockdevices"))
    return out


def mount_sources_from_lsblk(json_text: str) -> list[tuple[str, str]]:
    """Пары ``(источник, точка монтирования)`` — st_dev точки сравнивается
    именно со st_rdev источника-раздела, а не всего диска."""
    out: list[tuple[str, str]] = []
    try:
        data = json.loads(json_text)
    except ValueError:
        return out

    def _walk(nodes) -> None:
        for node in nodes or []:
            name = node.get("name")
            mps = node.get("mountpoints")
            if mps is None:
                mp = node.get("mountpoint")
                mps = [mp] if mp else []
            for mp in mps:
                if mp and name:
                    out.append((f"/dev/{name}", mp))
            _walk(node.get("children"))

    _walk(data.get("blockdevices"))
    return out


def find_mountpoint(device: str) -> Optional[str]:
    """Первая точка монтирования устройства/его разделов — без root."""
    found = find_mount_source(device)
    return found[0] if found else None


def find_mount_source(device: str) -> Optional[tuple[str, str]]:
    """``(точка монтирования, устройство-источник)`` — без root."""
    try:
        res = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,MOUNTPOINTS", device],
            capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    pairs = mount_sources_from_lsblk(res.stdout)
    if not pairs:
        return None
    src, mp = pairs[0]
    return mp, src


# ---------------------------------------------------------------------------
# Очистка тестовых файлов
# ---------------------------------------------------------------------------

def cleanup_h2w(workdir) -> int:
    """Удалить ``*.h2w`` в рабочем каталоге проверки. Возвращает число удалённых.

    Вызывать ТОЛЬКО для каталога, созданного самой проверкой: в корне точки
    монтирования могут лежать чужие ``*.h2w`` (файлы пользователя, результаты
    прошлых проверок) — их удалять нельзя.
    """
    removed = 0
    for p in Path(workdir).glob(_H2W_GLOB):
        try:
            # Каталоги не трогаем: *.h2w — только файлы f3.
            if p.is_file() and not p.is_symlink():
                p.unlink()
                removed += 1
        except OSError:
            logger.warning("flash_check: cannot remove %s", p)
    return removed


# ---------------------------------------------------------------------------
# Запуск f3write/f3read
# ---------------------------------------------------------------------------

def _default_runner(cmd: list, on_line: Callable[[str], None], *,
                    cancel_event: Optional[threading.Event] = None
                    ) -> "tuple[int, str]":
    """Запустить команду, построчно отдавать stdout (вкл. stderr) в on_line.

    cancel_event (threading.Event из UI) — просьба прервать проверку:
    процессу шлётся terminate, через grace — kill. Без него f3write/f3read
    живёт десятки минут даже после закрытия приложения, а тестовые
    *.h2w остаются на флешке.
    """
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if cancel_event is not None:
        def _watch_cancel() -> None:
            while proc.poll() is None:
                if not cancel_event.wait(0.2):
                    continue
                try:
                    proc.terminate()
                except OSError:
                    return
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                return
        threading.Thread(target=_watch_cancel, daemon=True).start()
    buf: list[str] = []
    part: list[str] = []
    assert proc.stdout is not None
    # f3 переписывает проценты на месте через \b — по строкам читать нельзя,
    # иначе прогресс виден только раз на файл в 1 ГБ.
    while ch := proc.stdout.read(1):
        buf.append(ch)
        if ch in "\b\n":
            if part:
                on_line("".join(part))
                part.clear()
        else:
            part.append(ch)
    if part:
        on_line("".join(part))
    proc.wait()
    return proc.returncode, "".join(buf)


def _emit(progress: Optional[ProgressFn], **kw) -> None:
    if progress is not None:
        try:
            progress(kw)
        except Exception:  # noqa: BLE001 — колбэк UI не должен ломать проверку
            logger.exception("flash_check: progress callback failed")


def _cleanup_workdir(workdir: str) -> int:
    """Удалить *.h2w рабочего запуска и сам каталог. Чужие файлы вне его
    не затрагиваются — каталог уникален для этого прогона."""
    removed = cleanup_h2w(workdir)
    try:
        shutil.rmtree(workdir)
    except OSError:
        logger.warning("flash_check: cannot remove workdir %s", workdir)
    return removed


def run_check(mountpoint, *, progress: Optional[ProgressFn] = None,
              cancel_event: Optional[threading.Event] = None,
              device: Optional[str] = None,
              media_device: Optional[str] = None,
              media_state: Optional[str] = None,
              _runner: Optional[RunnerFn] = None,
              _which=shutil.which) -> dict:
    """Полный цикл: f3write → f3read → удаление тестовых файлов.

    Проверка идёт в уникальном подкаталоге ``<mount>/.f3-check-XXXXXX``:
    удаляются только файлы этого запуска, чужие ``*.h2w`` в корне точки
    монтирования не трогаются ни при успехе, ни при ошибке.

    cancel_event — выставленный threading.Event просит остановить проверку:
    встроенный runner шлёт процессу terminate, между фазами цикл выходит с
    error="cancelled". Блок finally всё равно убирает рабочий каталог —
    тестовые файлы не остаются на флешке.

    Возвращает dict:
      ok       — проверка технически состоялась (обе программы отработали)
      error    — ключ ошибки: f3_missing | no_space | write_failed |
                 read_failed | run_error | cancelled
      fake     — True/False/None (None — вывод не разобран или проверено
                 0 секторов: вердикт «подлинная» не выносится)
      ok_sectors / lost_sectors, ok_h / lost_h, read_speed, write_speed
      cleaned  — сколько *.h2w удалено
    """
    if _runner is not None:
        runner = _runner
    else:
        def runner(cmd, on_line):
            return _default_runner(cmd, on_line, cancel_event=cancel_event)

    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    if not _which("f3write") or not _which("f3read"):
        return {"ok": False, "error": "f3_missing"}

    mp = str(mountpoint)
    res: dict = {"ok": False, "error": None, "fake": None,
                 "ok_sectors": None, "lost_sectors": None,
                 "ok_h": "", "lost_h": "",
                 "read_speed": "", "write_speed": "", "cleaned": 0}

    # Пин точки монтирования открытым dir-fd: между lsblk и mkdtemp флешку
    # могут размонтировать, и путь начнёт указывать в нижележащую ФС —
    # f3write заполнил бы её свободное место. Через /proc/<pid>/fd/<fd>
    # работа идёт с захваченной ФС даже после umount (запись уходит в
    # отсоединённую ФС, а не в чужой раздел).
    try:
        mp_fd = os.open(mp, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        logger.warning("flash_check: mountpoint %s is gone", mp)
        res["error"] = "mount_gone"
        return res
    try:
        return _run_check_pinned(
            mp, mp_fd, device=device, progress=progress, runner=runner,
            cancelled=_cancelled, res=res,
            media_device=media_device, media_state=media_state)
    finally:
        os.close(mp_fd)


def _run_check_pinned(mp: str, mp_fd: int, *, device: Optional[str],
                      progress, runner, cancelled, res: dict,
                      media_device: Optional[str] = None,
                      media_state: Optional[str] = None) -> dict:
    if device is not None:
        try:
            same_dev = os.fstat(mp_fd).st_dev == os.stat(device).st_rdev
        except OSError:
            same_dev = False
        if not same_dev:
            logger.warning("flash_check: %s no longer belongs to %s",
                           mp, device)
            res["error"] = "mount_mismatch"
            return res
    # Открытый dir-fd держит ФС: размонтировать и подсадить другую карту
    # под эту точку уже нельзя. Последняя сверка носителя — ПОСЛЕ пина:
    # щели «проверили → карту подменили → f3write» больше нет.
    if media_state and media_device:
        from core.media_identity import media_state as _live_state
        if _live_state(media_device) != media_state:
            res["error"] = "media_changed"
            return res
    if cancelled():
        res["error"] = "cancelled"
        return res
    try:
        workdir = f"/proc/{os.getpid()}/fd/{mp_fd}/.f3-check-{os.urandom(4).hex()}"
        os.mkdir(workdir)
    except OSError:
        logger.exception("flash_check: cannot create workdir in %s", mp)
        res["error"] = "run_error"
        return res

    try:
        # --- f3write ---
        est_total = 0
        current = 0

        def _step(phase: str, line: str, n: Optional[int], total: int) -> None:
            nonlocal current
            current = n or current
            pct = f3_percent(line)
            if current and (n or pct is not None):
                extra = {} if pct is None else {"percent": pct}
                _emit(progress, phase=phase, done=current,
                      total=max(total, current), **extra)

        def _on_write_line(line: str) -> None:
            nonlocal est_total
            free = f3write_free_bytes(line)
            if free:
                est_total = max(
                    est_total, math.ceil(free / _F3WRITE_FILE_BYTES))
                return
            _step("write", line, f3write_file_index(line), est_total)

        _emit(progress, phase="write", done=0, total=0)
        try:
            rc, write_text = runner(["f3write", workdir, "--show-progress=1"], _on_write_line)
        except Exception:  # noqa: BLE001
            logger.exception("flash_check: f3write failed to start")
            res["error"] = "run_error"
            return res
        wsum = parse_f3write(write_text)
        res["write_speed"] = wsum.write_speed
        if cancelled():
            res["error"] = "cancelled"
            return res
        if rc != 0:
            logger.warning("flash_check: f3write rc=%s: %s",
                           rc, write_text[-400:])
            res["error"] = "write_failed"
            return res
        written = list(Path(workdir).glob(_H2W_GLOB))
        if wsum.files_created == 0 and not written:
            # Ни файла не создано: ФС полная (или только для чтения) —
            # проверять нечего, вердикт «подлинная» недопустим.
            res["error"] = "no_space"
            return res

        # --- f3read ---
        total_files = len(written)
        current = 0
        _emit(progress, phase="read", done=0, total=total_files)

        def _on_read_line(line: str) -> None:
            _step("read", line, f3read_file_index(line), total_files)

        try:
            rc, read_text = runner(["f3read", workdir, "--show-progress=1"], _on_read_line)
        except Exception:  # noqa: BLE001
            logger.exception("flash_check: f3read failed to start")
            res["error"] = "run_error"
            return res
        if cancelled():
            res["error"] = "cancelled"
            return res
        if rc != 0:
            logger.warning("flash_check: f3read rc=%s: %s",
                           rc, read_text[-400:])
            res["error"] = "read_failed"
            return res

        summary = parse_f3read(read_text)
        res.update({
            "ok": True,
            "fake": summary.fake,
            "ok_sectors": summary.ok_sectors,
            "lost_sectors": summary.lost_sectors,
            "ok_h": summary.ok_h,
            "lost_h": summary.lost_h,
            "read_speed": summary.read_speed,
        })
        if not summary.parsed:
            logger.warning("flash_check: f3read output not parsed: %s",
                           read_text[-400:])
        return res
    finally:
        _emit(progress, phase="cleanup", done=0, total=0)
        res["cleaned"] = _cleanup_workdir(workdir)


def run_check_for_device(device: str, *, progress: Optional[ProgressFn] = None,
                         cancel_event: Optional[threading.Event] = None,
                         media_state: Optional[str] = None,
                         _runner: Optional[RunnerFn] = None,
                         _which=shutil.which) -> dict:
    """Найти точку монтирования устройства и выполнить run_check.

    ``media_state`` — ожидаемое ``<diskseq>-<size>`` носителя на момент
    съёма меток: f3 ПИШЕТ на карту, поэтому перед записью сверяем живой
    sysfs — подменённую между съёмом и стартом карту не трогаем."""
    if media_state:
        from core.media_identity import media_state as _live_state
        if _live_state(device) != media_state:
            return {"ok": False, "error": "media_changed"}
    found = find_mount_source(device)
    if not found:
        return {"ok": False, "error": "not_mounted"}
    mp, src = found
    # Носитель мог смениться, пока искали точку монтирования.
    if media_state:
        from core.media_identity import media_state as _live_state
        if _live_state(device) != media_state:
            return {"ok": False, "error": "media_changed"}
    # Принадлежность проверяем по источнику монтирования (разделу): st_dev
    # точки — dev_t раздела, а не всего диска. Финальная сверка носителя
    # — внутри run_check ПОСЛЕ захвата точки dir-fd.
    res = run_check(mp, progress=progress, cancel_event=cancel_event,
                    device=src, media_device=device,
                    media_state=media_state,
                    _runner=_runner, _which=_which)
    res["mountpoint"] = mp
    return res
