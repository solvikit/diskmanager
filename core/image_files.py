"""Достать файлы из образа карты — только чтение образа (итерация 2в).

Цепочка по плану: раздел ro (ФС цела) → ``tsk_recover -a`` → ``-e`` →
PhotoRec → сверка каждого снимка. Образ — обычный файл: команды пишут
только в выбранную папку и в сам образ при пометке пропусков.
"""
from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

METHODS = ("tsk_all", "tsk_deleted", "photorec")
DONE = "done"

# Статусы сверки снимка.
OK, DAMAGED, UNCHECKED = "ok", "damaged", "unchecked"

_CHUNK = 1024 * 1024

# RAW-форматы, которые умеет LibRaw; JPEG проверяет Qt; прочее — «не проверен».
_RAW_EXT = {
    ".3fr", ".ari", ".arw", ".bay", ".crw", ".cr2", ".cr3", ".cap",
    ".dcs", ".dcr", ".dng", ".drf", ".eip", ".erf", ".fff", ".gpr",
    ".iiq", ".k25", ".kdc", ".mef", ".mos", ".mrw", ".nef", ".nrw",
    ".obm", ".orf", ".pef", ".ptx", ".pxn", ".r3d", ".raf", ".raw",
    ".rwl", ".rw2", ".rwz", ".sr2", ".srf", ".srw", ".x3f",
}
_JPEG_EXT = {".jpg", ".jpeg", ".jpe"}

# Предупреждения libjpeg о порче: Qt при них всё равно отдаёт картинку.
_JPEG_BAD = re.compile(r"corrupt jpeg|premature end|unsupported marker", re.I)
# Несколько лишних байт в конце пишут и исправные камеры; порча — от сектора.
_JPEG_STRAY = re.compile(r"(\d+) extraneous bytes")
_jpeg_lock = threading.Lock()

# Тексты, при которых даже код 0 означает порчу (LibRaw пишет их в stderr).
_ERR_MARKERS = re.compile(
    r"corrupt|error|cannot decode|cannot proceed|unexpected end|not (a )?raw",
    re.IGNORECASE)

# Имена находок PhotoRec: f0000001.jpg (b… — битые, t… — превью) — без исходных
# имён.
_CARVED_NAME = re.compile(r"^[fbt]\d+\.[a-z0-9]+$", re.IGNORECASE)


def next_method(found: int, tried: List[str],
                want_deleted: bool = False) -> str:
    """Очередной способ по правилам плана: -a → -e → PhotoRec → готово.

    ``tsk_all`` всегда первый. Найденное им («found > 0») и без заявки на
    удалённые — хватит; иначе ``tsk_deleted``, а если и он пуст — PhotoRec.
    Удалённые просили — PhotoRec нужен всегда: после форматирования камера
    сразу пишет свой служебный файл, и «что-то нашлось» ничего не значит.
    """
    done = set(tried)
    if "tsk_all" not in done:
        return "tsk_all"
    if found <= 0:
        if "tsk_deleted" not in done:
            return "tsk_deleted"
        if "photorec" not in done:
            return "photorec"
        return DONE
    if want_deleted:
        for method in ("tsk_deleted", "photorec"):
            if method not in done:
                return method
    return DONE


def photo_status(decoder_code: int, stderr: str) -> str:
    """Вердикт по коду и stderr декодера: код 0 ≠ целость, смотрим текст."""
    if decoder_code != 0:
        return DAMAGED
    if stderr and _ERR_MARKERS.search(stderr):
        return DAMAGED
    return OK


def ensure_regular_image(path: Path) -> Path:
    """Образ обязан быть обычным файлом и не устройством: ddrescue/photorec
    не должны писать в /dev. Выбрасывает ValueError с причиной."""
    p = Path(path)
    try:
        st = p.stat()
    except OSError as exc:
        raise ValueError(f"not a readable file: {exc}") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("not a regular file")
    try:
        real = p.resolve()
    except OSError:
        real = p
    if str(real).startswith("/dev/"):
        raise ValueError("block device is not an image")
    return p


def partition_offset(image: Path) -> int:
    """Первый сектор первого раздела MBR-образа (0 — таблицы нет/битая).

    Свой разбор: mmls может не стоять, а формат MBR — четыре записи
    по 16 байт с 0x1BE, старт раздела — u32 LE со смещения 8 записи.
    """
    try:
        with open(image, "rb") as f:
            mbr = f.read(512)
    except OSError as exc:
        logger.warning("image-files mbr read failed: %s", exc)
        return 0
    if len(mbr) < 512 or mbr[510:512] != b"\x55\xaa":
        return 0
    for i in range(4):
        ent = mbr[0x1BE + i * 16: 0x1BE + (i + 1) * 16]
        ptype = ent[4]
        lba = struct.unpack("<I", ent[8:12])[0]
        if ptype == 0xEE:
            return _gpt_first_lba(image)      # защитный MBR — смотрим GPT
        if ptype != 0 and lba:
            return lba
    return 0


def _gpt_first_lba(image: Path) -> int:
    """Первый LBA первого раздела GPT-диска (0 — разобрать не вышло).

    Заголовок «EFI PART» на LBA 1: массив записей — u64 @72, число
    записей — u32 @80, размер записи — u32 @84; в записи первый LBA
    раздела — u64 @32, пустая запись — тип из нулей.
    """
    try:
        with open(image, "rb") as f:
            f.seek(512)
            hdr = f.read(512)
            if hdr[:8] != b"EFI PART":
                return 0
            arr_lba = struct.unpack("<Q", hdr[72:80])[0]
            count = struct.unpack("<I", hdr[80:84])[0]
            esz = struct.unpack("<I", hdr[84:88])[0]
            # Запись GPT по спецификации ≥128 байт; поля в записи читаем
            # до смещения 40 — меньшее esz и чудовищные значения отсекаем.
            size = f.seek(0, os.SEEK_END)
            if esz < 40 or esz > 4096 or not (0 < count <= 1024) \
                    or arr_lba <= 0 or arr_lba * 512 >= size:
                return 0
            f.seek(arr_lba * 512)
            entries = f.read(esz * min(count, 128))
    except (OSError, struct.error, OverflowError) as exc:
        logger.warning("image-files gpt read failed: %s", exc)
        return 0
    for i in range(len(entries) // esz):
        ent = entries[i * esz:(i + 1) * esz]
        if len(ent) < 40 or ent[:16] == b"\0" * 16:
            continue
        lba = struct.unpack("<Q", ent[32:40])[0]
        if lba:
            return lba
    return 0


def new_marker(workdir: Path) -> bytes:
    """Случайная метка пропусков: своя на каждый запуск (план 2в).

    Имя файла тоже уникально — два параллельных прогона в одной папке
    не разделят hole.marker.
    """
    tag = secrets.token_hex(4)
    marker = b"\x00DISKMANAGER-HOLE-" + tag.encode() + b"\x00"
    (Path(workdir) / f"hole-{tag}.marker").write_bytes(marker)
    return marker


def mark_unreadable(image: Path, mapfile: Path, workdir: Path,
                    runner: Callable = subprocess.run) -> Optional[bytes]:
    """`ddrescue --fill-mode='?*/-' метка образ mapfile`: непрочитанные
    места — узнаваемые байты, а не неотличимые нули (план 2б → 2в).

    Образ правится на месте — но он и есть рабочая копия. Возвращает байты
    метки; None, если пометить не вышло или mapfile нет.
    """
    image = ensure_regular_image(image)
    mf = Path(mapfile)
    if not mf.is_file() or mf.stat().st_size == 0:
        return None
    marker = new_marker(Path(workdir))
    tag = marker.split(b"-")[-1].rstrip(b"\x00").decode()
    marker_file = Path(workdir) / f"hole-{tag}.marker"
    t0 = __import__("time").monotonic()
    try:
        proc = runner(
            ["ddrescue", "--fill-mode=?*/-", str(marker_file),
             str(image), str(mf)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=3600)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("image-files fill-mode launch failed: %s",
                       type(exc).__name__)
        return None
    secs = __import__("time").monotonic() - t0
    logger.info("image-files fill-mode rc=%s secs=%.1f", proc.returncode, secs)
    if proc.returncode != 0:
        err = (proc.stderr or b"")[:500]
        logger.warning("image-files fill-mode failed: %s",
                       err.decode("utf-8", "replace"))
        return None
    return marker


def file_has_marker(path: Path, marker: bytes) -> bool:
    """Метка ddrescue внутри файла → он собран из нулей-заглушек."""
    if not marker:
        return False
    try:
        with open(path, "rb") as f:
            prev = b""
            while True:
                chunk = f.read(_CHUNK)
                if not chunk:
                    return False
                if marker in (prev + chunk):
                    return True
                prev = chunk[-len(marker):]
    except OSError:
        return False


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(_CHUNK), b""):
            h.update(chunk)
    return h.hexdigest()


def _has_name(path: Path) -> bool:
    """Настоящее имя (tsk) предпочтительнее имени-заготовки PhotoRec."""
    return not _CARVED_NAME.match(path.name)


def dedupe(paths: List[Path],
           should_stop: Optional[Callable[[], bool]] = None
           ) -> Tuple[List[Path], int]:
    """Одинаковые по SHA-256 файлы — один раз; вариант с именем важнее."""
    best: Dict[str, Path] = {}
    dups = 0
    for p in sorted(paths, key=lambda x: (not _has_name(x), str(x))):
        if should_stop is not None and should_stop():
            break
        digest = sha256_file(p)
        if digest in best:
            dups += 1
            continue
        best[digest] = p
    return sorted(best.values(), key=lambda x: str(x)), dups


def collect_files(root: Path) -> List[Path]:
    out: List[Path] = []
    for base, _dirs, names in os.walk(root):
        for n in names:
            p = Path(base) / n
            try:
                # Симлинки пропускаем: абсолютный линк внутри образа
                # вытащил бы чужой файл с машины в папку спасённых.
                if p.is_symlink():
                    continue
                if p.is_file():
                    out.append(p)
            except OSError:
                continue
    return out


def _decoder() -> Optional[str]:
    return shutil.which("dcraw_emu")


def _jpeg_status(path: Path) -> str:
    """JPEG целиком через Qt: пустая картинка или жалоба libjpeg — порча.

    Читаем уменьшенным в 8 раз: данные разбираются все, а предел памяти Qt
    (256 МБ) не объявляет битыми исправные снимки больше 67 Мп.
    """
    try:
        from PyQt6.QtCore import QSize, qInstallMessageHandler
        from PyQt6.QtGui import QImageReader
    except ImportError:
        return UNCHECKED
    me = threading.get_ident()
    said: List[str] = []

    def _catch(mode, ctx, text):
        if threading.get_ident() == me:
            said.append(text or "")
        elif previous is not None:
            previous(mode, ctx, text)
        else:
            print(text, file=sys.stderr)

    with _jpeg_lock:
        previous = qInstallMessageHandler(_catch)
        try:
            reader = QImageReader(str(path))
            size = reader.size()
            if size.isValid():
                reader.setScaledSize(QSize(max(1, size.width() // 8),
                                           max(1, size.height() // 8)))
            empty = reader.read().isNull()
        finally:
            qInstallMessageHandler(previous)
    if empty:
        return DAMAGED
    for text in said:
        stray = _JPEG_STRAY.search(text)
        if stray and int(stray.group(1)) < 512:
            continue
        if _JPEG_BAD.search(text):
            return DAMAGED
    return OK


def verify_photo(path: Path, marker: bytes = b"",
                 runner: Callable = subprocess.run,
                 qimage=None) -> str:
    """Сверка одного снимка: метка пропусков → декодер.

    RAW — LibRaw (порчу видит декодирование, не заголовок); JPEG — Qt;
    прочее и отсутствующий декодер — UNCHECKED («не проверен»).
    """
    if marker and file_has_marker(path, marker):
        return DAMAGED
    ext = path.suffix.lower()
    if ext in _JPEG_EXT:
        if qimage is None:
            return _jpeg_status(path)
        try:
            return OK if qimage(str(path)).isNull() is False else DAMAGED
        except Exception as exc:  # Qt падает на битом файле = порча
            logger.warning("image-files jpeg check failed: %s",
                           type(exc).__name__)
            return DAMAGED
    if ext not in _RAW_EXT:
        return UNCHECKED
    exe = _decoder()
    if not exe:
        return UNCHECKED
    # -Z - — картинка в stdout, рядом с файлом ничего не создаётся;
    # -h — вдвое быстрее, а сжатые данные разбираются все.
    cmd = [exe, "-h", "-Z", "-", str(path)]
    try:
        proc = runner(cmd, stdout=subprocess.DEVNULL,
                      stderr=subprocess.PIPE, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        # Не запустился или завис — о самом снимке это ничего не говорит.
        logger.warning("image-files decoder failed: %s", type(exc).__name__)
        return UNCHECKED
    stderr = (proc.stderr or b"").decode("utf-8", "replace")
    return photo_status(proc.returncode, stderr)


def run_method(method: str, image: Path, outdir: Path,
               offset: int = 0,
               runner: Callable = subprocess.run,
               status: Optional[dict] = None) -> List[Path]:
    """Прогон одного способа в свою подпапку outdir/<method>.

    tsk_recover не монтирует ничего и работает от пользователя; PhotoRec —
    только на файле-образе (на больной карте он перечитал бы её всю).
    Возвращает список найденных файлов — в том числе частично добытых,
    если инструмент упал посередине. В `status` (если передан) кладётся
    {"ok": bool, "error": str} — чтобы «способ не отработал» отличать от
    «способ ничего не нашёл».
    """
    # Своя папка на способ; занятую не перезаписываем — прежние находки
    # остаются нетронутыми (план 2в).
    dest = fresh_dir(Path(outdir).absolute(), method)
    image = ensure_regular_image(image).absolute()
    # PhotoRec пишет находки не в саму <d>, а в соседние <d>.1, <d>.2…
    # Папку dest не трогаем — поэтому новые соседи отличаем от оставленных
    # прежними прогонами.
    siblings_before = set(dest.parent.glob(f"{dest.name}.[0-9]*")) \
        if method == "photorec" else set()

    def _collected() -> List[Path]:
        if method == "photorec":
            found: List[Path] = []
            for recup in sorted(dest.parent.glob(f"{dest.name}.[0-9]*")):
                if recup not in siblings_before:
                    found += collect_files(recup)
            return [p for p in found + collect_files(dest)
                    if p.name not in ("report.xml", "photorec.se", "photorec.ses")]
        return collect_files(dest)

    if method == "photorec":
        cmd = ["photorec", "/d", str(dest), "/cmd",
               str(image), "options,paranoid,keep_corrupted_file,search"]
    else:
        flags = "-a" if method == "tsk_all" else "-e"
        cmd = ["tsk_recover", flags]
        if offset:
            cmd += ["-o", str(offset)]
        cmd += [str(image), str(dest)]
    t0 = __import__("time").monotonic()
    try:
        # cwd: PhotoRec кладёт служебные файлы в текущую папку.
        # Клавиши: когда место кончилось, PhotoRec спрашивает другую папку и
        # ждёт вечно; «q» — выйти, при обычном поиске она ничего не значит.
        with tempfile.TemporaryFile(dir=dest) as keys:
            keys.write(b"q" * 1_000_000)
            keys.seek(0)
            proc = runner(cmd, stdin=keys, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, cwd=str(dest),
                          timeout=6 * 3600)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("image-files %s launch failed: %s", method, exc)
        if status is not None:
            status.update(ok=False,
                          error=f"{type(exc).__name__}: {exc}")
        return _collected()
    secs = __import__("time").monotonic() - t0
    logger.info("image-files %s rc=%s secs=%.1f",
                method, proc.returncode, secs)
    if status is not None:
        status.update(ok=proc.returncode == 0,
                      disk_full=b"select another directory"
                      in (proc.stdout or b""))
    if proc.returncode != 0:
        err = (proc.stderr or b"")[:500].decode("utf-8", "replace")
        logger.warning("image-files %s stderr: %s", method, err)
        if status is not None:
            status["error"] = f"rc={proc.returncode}"
    return _collected()


def fresh_dir(root: Path, name: str) -> Path:
    """Свежая подпапка root/<name>[_N]: занятую не трогаем — прежние
    результаты остаются нетронутыми (план 2в). Папка резервируется
    эксклюзивным mkdir — два параллельных прогона не разделят её."""
    n = 1
    while True:
        dest = Path(root) / name if n == 1 else Path(root) / f"{name}_{n}"
        try:
            dest.mkdir(parents=True, exist_ok=False)
            return dest
        except FileExistsError:
            n += 1


def copy_mounted(mount_root: Path, dst_root: Path,
                 progress: Optional[Callable] = None,
                 should_stop: Optional[Callable[[], bool]] = None
                 ) -> List[dict]:
    """ФС образа цела и подключена ro: забираем файлы обычным копированием
    с записью через .part + переименование (как в спасении)."""
    copied: List[dict] = []
    files = collect_files(mount_root)
    for i, src in enumerate(files):
        if should_stop is not None and should_stop():
            break
        rel = src.relative_to(mount_root)
        dst = Path(dst_root) / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        # Уникальное временное имя: исходник 'x.part' рядом с 'x' не должен
        # затереть уже спасённое 'x.part' своим временным файлом.
        part = dst.with_name(
            f"{dst.name}.part-{secrets.token_hex(4)}")
        ok = "copied"
        try:
            fin_fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
            with os.fdopen(fin_fd, "rb") as fin, \
                    open(part, "wb") as fout:
                shutil.copyfileobj(fin, fout, _CHUNK)
                fout.flush()
                os.fsync(fout.fileno())
            os.replace(part, dst)
        except OSError as exc:
            ok = "failed"
            logger.warning("image-files copy failed: %s",
                           type(exc).__name__)
            try:
                part.unlink()
            except OSError:
                pass
        copied.append({"name": str(rel), "status": ok,
                       "method": "mounted",
                       "path": str(dst) if ok == "copied" else ""})
        if progress:
            progress(i + 1, len(files), str(rel))
    return copied
