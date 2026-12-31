"""Спасение файлов с больной карты — только чтение с карты (итерация 2б).

Карта владельца портит данные без ошибок чтения, поэтому каждый файл
читается с карты дважды и сверяется по SHA-256: сумма, совпавшая у двух
чтений, — годная. ``copied`` означает «два чтения совпали», а не «файл
записан».
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import stat
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from core.card_mend import CardGone, mend_file

# Мастер завершает процесс SIGTERM'ом — по флагу делаем честную паузу
# (сброс журнала), иначе несохранённые записи уйдут в «чужие» файлы.
_TERM_REQUESTED = False


class _PauseRequested(OSError):
    """SIGTERM от мастера во время чтения/копии — выйти на паузу и
    сбросить журнал до того, как сторож добьёт процесс SIGKILL."""

_CHUNK = 1024 * 1024
_SMALL_CHUNK = 32 * 1024
_SMALL = False              # щадящий режим: мелкие порции в обход кэша
READS, READS_MORE = 3, 6    # проходов по куску при дочитывании
_JOURNAL_SAVE_S = 2.0        # журнал на диск не чаще раза в 2 с (O(N) файлов)
_SCAN_TICK_S = 0.5           # heartbeat при обходе дерева — не чаще 2/с
JOURNAL_VERSION = 2          # формат {"version","meta","files"}

# Статусы записи журнала (см. docs/FLASH_PLAN.md, итерация 2б):
#   copied     — два чтения с карты совпали
#   unverified — скопирован, сверки ещё не было
#   damaged    — чтения разошлись, файл сохранён как есть
#   failed     — ошибка чтения, диск на месте
#   hung       — диск пропал / нет данных 60 с
#   pending    — ещё не пробовали
COPY_STATUSES = ("copied", "unverified", "damaged",
                 "failed", "hung", "pending")


def copy_order(files: List[str], journal: Dict[str, dict]) -> List[str]:
    """Очередь копирования: ещё не пробованные, затем зависшие один раз.

    ``unverified`` сюда не попадают — их дочитывает второй проход.
    ``failed`` и дважды зависшие — только через образ.
    """
    pending, hung = [], []
    for name in files:
        entry = journal.get(name) or {}
        status, hangs = entry.get("status", "pending"), entry.get("hangs", 0)
        if status == "pending" or status == "hung" and hangs == 1:
            (hung if status == "hung" else pending).append(name)
    return pending + hung


def rescue_verdict(statuses: List[str], listing_ok: bool = True) -> str:
    """Итог спасения: complete | partial | use_image."""
    if not listing_ok:
        return "use_image"
    if any(s in ("hung", "failed") for s in statuses):
        return "use_image"
    if any(s in ("damaged", "unverified", "pending") for s in statuses):
        return "partial"
    return "complete"


def agreed_hash(hashes: List[str]) -> Optional[str]:
    """Сумма, совпавшая хотя бы у двух чтений; иначе None."""
    seen = set()
    for h in hashes:
        if h in seen:
            return h
        seen.add(h)
    return None


# ---------------------------------------------------------------------------
# Журнал (JSON в папке назначения; в общий лог имена не пишем)
# ---------------------------------------------------------------------------

def _claims_path(path: Path) -> Path:
    """Append-only журнал владения temp-файлами рядом с основным.

    Запись ``{n,d,p}`` (имя файла, цель, temp) — одна строка, O(1);
    полный сброс журнала на каждый файл дал бы O(N²) записей.
    """
    return Path(path).with_name(Path(path).name + ".claims")


def _claims_ours(path: Path) -> bool:
    """Сайдкар наш: каждая непустая строка — JSON-claim ``{n,d?,p?}``.

    Чужой файл с этим именем не читаем, не дополняем и не удаляем.
    """
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    c = json.loads(line)
                except ValueError:
                    return False
                if not isinstance(c, dict) or \
                        not isinstance(c.get("n"), str):
                    return False
        return True
    except OSError:
        return False


def load_journal(path: Path) -> Tuple[Dict[str, dict], dict]:
    """``(files, meta)``: meta — привязка журнала к карте (``mark``).

    Формат v1 (весь словарь — файлы) читается как ``(data, {})``.
    Поверх основного журнала сливаем claims — записи владения
    temp-файлами, сделанные после последнего полного сброса.
    """
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    kind = _journal_kind(data)
    if kind == "v2":
        files, meta = data["files"], dict(data.get("meta") or {})
    elif kind == "v1":
        files, meta = data, {}
    else:
        files, meta = {}, {}
    try:
        cpath = _claims_path(path)
        if cpath.exists() and _claims_ours(cpath):
            with open(cpath, encoding="utf-8") as f:
                for line in f:
                    try:
                        c = json.loads(line)
                    except ValueError:
                        continue
                    n = c.get("n") if isinstance(c, dict) else None
                    if not isinstance(n, str):
                        continue
                    ent = files.setdefault(n, {})
                    if c.get("d"):              # запись новее журнала
                        ent["dst"] = c["d"]
                    if c.get("p"):
                        ent["part"] = c["p"]
                    if c.get("i") is not None:   # личность temp-файла
                        ent["part_ino"] = c["i"]
                    if c.get("v") is not None:
                        ent["part_dev"] = c["v"]
    except OSError:
        pass
    return files, meta


def _journal_kind(data) -> Optional[str]:
    """«v2»/«v1» — наш журнал; ``None`` — чужой JSON, его не трогаем."""
    if not isinstance(data, dict) or not data:
        return None
    if "files" in data:
        return ("v2" if data.get("version") == JOURNAL_VERSION
                and isinstance(data.get("files"), dict) else None)
    # v1: весь словарь — записи файлов; у нашей записи есть статус
    # из известного набора. Словарь без единого статуса — чужой JSON.
    if not all(isinstance(v, dict) for v in data.values()):
        return None
    if any(v.get("status") in COPY_STATUSES for v in data.values()):
        return "v1"
    return None


def save_journal(path: Path, files: Dict[str, dict],
                 meta: Optional[dict] = None) -> None:
    path = Path(path)
    payload = {"version": JOURNAL_VERSION, "meta": meta or {},
               "files": files}
    # Уникальное имя: фиксированный «…json.tmp» затирал бы чужой файл
    # (или спасённый с карты одноимённый) при каждом сбросе журнала.
    fd, tmpname = tempfile.mkstemp(dir=str(path.parent),
                                   prefix=path.name + ".",
                                   suffix=".tmp")
    tmp = Path(tmpname)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(payload, ensure_ascii=False, indent=1))
        os.replace(tmp, path)
        try:
            # Полный журнал уже содержит все claim'ы — сайдкар снят.
            # Чужой файл с этим именем не удаляем.
            cpath = _claims_path(path)
            if _claims_ours(cpath):
                cpath.unlink()
        except OSError:
            pass
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def resolve_journal_path(journal_path: Path) -> Path:
    """Где вести журнал: сам путь или свободное «имя-N» рядом.

    Чужой файл на месте имени не затираем — уходим на ``…-N``. «Свой»
    ``…-N`` от прошлого прогона заново используем: журнал возобновления
    остаётся тем же файлом.
    """
    journal_path = Path(journal_path)

    def _ours(p: Path) -> bool:
        try:
            return _journal_kind(json.loads(
                p.read_text(encoding="utf-8"))) is not None
        except (OSError, ValueError):
            return False

    def _claims_free(p: Path) -> bool:
        # Сайдкар кандидата свободен или наш — чужой «.claims» не
        # дополняем и не удаляем.
        c = _claims_path(p)
        return not c.exists() or _claims_ours(c)

    if (not journal_path.exists() or _ours(journal_path)) \
            and _claims_free(journal_path):
        return journal_path
    n = 0
    while True:
        n += 1
        alt = journal_path.with_name(
            f"{journal_path.stem}-{n}{journal_path.suffix}")
        if (not alt.exists() or _ours(alt)) and _claims_free(alt):
            return alt


# ---------------------------------------------------------------------------
# Чтение и копирование
# ---------------------------------------------------------------------------

def _read_chunk(fobj) -> bytes:
    return fobj.read(_CHUNK)


def use_small_reads() -> None:
    """Читать карту порциями по 32 КБ (на весь процесс спасения)."""
    global _CHUNK, _SMALL
    _CHUNK, _SMALL = _SMALL_CHUNK, True


def _read_failed(e: Exception) -> bool:
    """Карта не отдала данные (а не «прямое чтение недоступно»).

    При мелких порциях обычным чтением не повторяем: система снова
    попросила бы у ридера большой кусок.
    """
    return _SMALL and getattr(e, "errno", None) not in (
        None, errno.EINVAL, errno.ENOTSUP)


def _hash_direct(path: Path, h, on_chunk) -> bool:
    """Чтение через ``O_DIRECT`` в выровненный буфер (``os.readv``).

    Только это — настоящее чтение с устройства в обход страничного
    кэша: ``posix_fadvise(DONTNEED)`` — лишь пожелание ядру и от
    занятой/отображённой страницы не избавляет. Возвращает True, когда
    файл дочитан до конца; иначе False — вызывающая сторона читает
    обычно (без свидетельства «свежего» чтения).
    """
    import mmap
    if not getattr(os, "O_DIRECT", 0) or not hasattr(os, "readv"):
        return False
    try:
        fd = os.open(str(path), os.O_RDONLY | os.O_DIRECT)
    except OSError:
        return False
    try:
        size = os.fstat(fd).st_size
        buf = mmap.mmap(-1, _CHUNK)            # страничное выравнивание
        mv = memoryview(buf)
        try:
            off = 0
            while off < size:
                # длина/смещение кратны блоку ФС; хвост округляем вверх —
                # ядро отдаст фактический остаток коротким чтением
                want = min(_CHUNK, ((size - off + 511) // 512) * 512)
                got = os.readv(fd, [mv[:want]])
                if got <= 0:
                    return False             # не дочли — обычное чтение
                h.update(mv[:got])
                off += got
                if on_chunk:
                    on_chunk(got)
                if got < want:
                    return off >= size       # хвост у EOF — нормально
            return True
        finally:
            try:
                mv.release()
            except ValueError:
                pass
            # buf.close() не зовём: живые срезы-буферы (кадр летящего
            # исключения держит их) дадут BufferError — закроет GC.
    except _PauseRequested:
        raise
    except (OSError, AttributeError) as e:
        if _read_failed(e):
            raise
        return False                         # readv/O_DIRECT не вышло
    finally:
        os.close(fd)


def hash_file(path: Path, direct: bool = True,
              on_chunk: Optional[Callable[[int], None]] = None,
              _uncached: Optional[bool] = None,
              fresh_out: Optional[list] = None) -> str:
    """SHA-256 файла; ``direct`` — без страничного кэша (второе чтение).

    ``fresh_out`` — список-флаг: пополняется только когда чтение
    гарантированно обошло страничный кэш (удачный O_DIRECT-проход).
    Буферное чтение — даже с ``fadvise(DONTNEED)`` — флага не даёт:
    независимое перечитывание не доказано и сверке верить нельзя.
    """
    if direct:
        # Отдельный digest: прямое чтение может обновить h и сломаться
        # посередине — фолбэк иначе считал бы «кусок + весь файл».
        hd = hashlib.sha256()
        if _hash_direct(Path(path), hd, on_chunk):
            if fresh_out is not None:
                fresh_out.append(True)
            return hd.hexdigest()
    h = hashlib.sha256()
    uncached = direct if _uncached is None else _uncached
    fd = os.open(str(path), os.O_RDONLY)
    try:
        if uncached:
            try:
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
            except (OSError, AttributeError, TypeError):
                pass
        off = 0
        with os.fdopen(fd, "rb") as f:
            while chunk := _read_chunk(f):
                h.update(chunk)
                if on_chunk:
                    on_chunk(len(chunk))
                if uncached:
                    # Сбрасываем прочитанное из кэша по ходу — лучше,
                    # чем ничего, хотя «свежим» такое чтение не считаем.
                    try:
                        os.posix_fadvise(fd, off, len(chunk),
                                         os.POSIX_FADV_DONTNEED)
                    except (OSError, AttributeError, TypeError):
                        uncached = False
                off += len(chunk)
    except _PauseRequested:
        raise                            # пауза — не ошибка чтения
    return h.hexdigest()


def _copy_direct(src: Path, fout, on_chunk) -> Optional[int]:
    """Копия источника через ``O_DIRECT`` в обход страничного кэша.

    Переписывание после согласованного прямого чтения буферным
    ``open`` может отдать протухшие страницы первого прохода —
    на диск лягут не те байты, что сверены. ``None`` — прямое чтение
    недоступно/оборвалось: читаем обычно.
    """
    import mmap
    if not getattr(os, "O_DIRECT", 0) or not hasattr(os, "readv"):
        return None
    try:
        fd = os.open(str(src), os.O_RDONLY | os.O_DIRECT)
    except OSError:
        return None
    try:
        size = os.fstat(fd).st_size
        buf = mmap.mmap(-1, _CHUNK)            # страничное выравнивание
        mv = memoryview(buf)
        total = 0
        try:
            off = 0
            while off < size:
                want = min(_CHUNK, ((size - off + 511) // 512) * 512)
                got = os.readv(fd, [mv[:want]])
                if got <= 0:
                    return None              # не дочли — обычное чтение
                try:
                    fout.write(mv[:got])
                except OSError as e:
                    e.dst_side = True
                    raise
                total += got
                off += got
                if on_chunk:
                    on_chunk(got)
                if got < want:
                    break                    # хвост у EOF — нормально
            return total if off >= size else None
        finally:
            try:
                mv.release()
            except ValueError:
                pass
            # buf.close() не зовём — живые срезы-буферы дадут
            # BufferError; закроет сборщик.
    except _PauseRequested:
        raise
    except (OSError, AttributeError) as e:
        if getattr(e, "dst_side", False) or _read_failed(e):
            raise
        return None                          # readv/O_DIRECT не вышло
    finally:
        os.close(fd)


# ``renameat2(RENAME_NOREPLACE)`` по архитектурам (include/uapi/
# asm-generic/unistd.h и arch-специфичные таблицы): хардлинков нет,
# а «проверил-свободно-и-переименовал» — гонка, затирающая посторонний
# файл, появившийся между проверкой и replace.
_RENAME_NOREPLACE = 1
_AT_FDCWD = -100
_RENAMEAT2_NR = {
    "x86_64": 316, "aarch64": 276, "riscv64": 259, "i386": 353,
    "i686": 353, "armv7l": 382, "armv6l": 382, "ppc64le": 275,
    "ppc64": 275, "s390x": 304, "mips64": 5300 + 326,
    "mips": 4000 + 326,
}


def _rename_noreplace(src: Path, dst: Path) -> Optional[bool]:
    """Атомарное «переименовать, если цель свободна» (FAT/exFAT).

    ``True`` — переименовали; ``False`` — цель занята (EEXIST);
    ``None`` — syscall/флаг недоступен или упал по иной причине:
    вызывающая сторона тогда честно отказывается, а не затирает
    чужой файл проверкой-после.
    """
    import ctypes
    import platform
    nr = _RENAMEAT2_NR.get(platform.machine())
    if nr is None:
        return None
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        rc = libc.syscall(
            ctypes.c_long(nr), ctypes.c_int(_AT_FDCWD),
            ctypes.c_char_p(os.fsencode(src)),
            ctypes.c_int(_AT_FDCWD),
            ctypes.c_char_p(os.fsencode(dst)),
            ctypes.c_uint(_RENAME_NOREPLACE))
    except (OSError, AttributeError):
        return None
    if rc == 0:
        return True
    err = ctypes.get_errno()
    if err == errno.EEXIST:
        return False
    return None                       # ENOSYS/EINVAL/прочее — «нет»


def publish(src: Path, part: Path, dst: Path, owned: bool) -> None:
    """Готовый ``part`` → под имя ``dst``; чужой файл не затирается."""
    try:
        shutil.copystat(src, part)       # дата файла сохраняется
    except OSError:
        pass                             # FAT/exFAT могут не дать — не критично
    if owned:
        try:
            os.replace(part, dst)
        except OSError as e:
            e.dst_side = True
            raise
    else:
        try:
            # Хардлинк — единственная атомарная «публикация без
            # замены»: имя занял посторонний между выбором и
            # переименованием — его файл не трогаем.
            os.link(part, dst)
            os.unlink(part)
        except FileExistsError as e:
            e.dst_side = True
            e.publish_conflict = True    # имя занято — берём запасное
            raise
        except OSError:
            # ФС назначения без хардлинков (FAT/exFAT): атомарная
            # публикация без замены — renameat2(RENAME_NOREPLACE).
            # Проверка «свободно ли имя» до обычного переименования —
            # гонка: посторонний файл, появившийся между проверкой и
            # replace, затирался. syscall нет — честный сбой вместо
            # затирания (повторим под другим именем/позже).
            rc = _rename_noreplace(part, dst)
            if rc is True:
                pass
            elif rc is False:
                e = FileExistsError(errno.EEXIST,
                                    "destination exists", str(dst))
                e.dst_side = True
                e.publish_conflict = True
                raise e
            else:
                e = OSError(errno.ENOTSUP,
                            "no atomic publish on destination", str(dst))
                e.dst_side = True
                raise e


def copy_one(src: Path, dst: Path,
             on_chunk: Optional[Callable[[int], None]] = None,
             part: Optional[Path] = None, owned: bool = False,
             direct: bool = False,
             on_part: Optional[Callable[[int, int], None]] = None
             ) -> int:
    """Копия через ``имя.part`` + fsync; возвращает размер.

    Обрыв оставляет только ``.part`` — обрезка под обычным именем не будет.
    ``part`` — явное имя temp-файла (выбирает вызывающий и записывает в
    журнал ДО копии); без него берём первое свободное «.partN» сами.
    ``owned`` — цель записана нашей прошлой копией (проверено по
    размеру): её можно заменить. Без него публикация атомарна и
    чужой файл, появившийся под именем цели, не затирается —
    ``FileExistsError`` отдаёт наверх за новым именем.
    ``direct`` — читать источник через ``O_DIRECT``: переписывание
    после согласованного прямого чтения не должно брать байты из
    протухшего страничного кэша. Недоступен — читаем обычно.
    """
    src, dst = Path(src), Path(dst)

    def _mark_dst(f, *a, **k):
        # Ошибка на стороне назначения помечается «dst_side»: запись —
        # повторяемый сбой (pending), а не «файл карты не читается».
        try:
            return f(*a, **k)
        except OSError as e:
            e.dst_side = True
            raise

    _mark_dst(dst.parent.mkdir, parents=True, exist_ok=True)
    if part is None:
        part = dst.with_name(dst.name + ".part")
        if part.exists() or part.is_symlink():
            # «имя.part» уже есть — чужой файл или обрыв чужой копии:
            # затирать нельзя, берём свободное «.partN». Открытие «xb»
            # эксклюзивно — гонка и симлинк-подмена безопасны.
            for i in range(1, 1000):
                alt = dst.with_name(f"{dst.name}.part{i}")
                if not alt.exists() and not alt.is_symlink():
                    part = alt
                    break
            else:
                raise OSError("no free .part name")
    else:
        part = Path(part)
    total = 0
    try:
        with _mark_dst(open, part, "xb") as fout:
            if on_part is not None:
                st = os.fstat(fout.fileno())
                on_part(st.st_dev, st.st_ino)
            got = _copy_direct(src, fout, on_chunk) if direct else None
            if got is None:
                if direct:
                    fout.seek(0)
                    fout.truncate(0)   # хвост неудавшегося direct-прохода
                got = 0
                with open(src, "rb") as fin:
                    while chunk := _read_chunk(fin):
                        _mark_dst(fout.write, chunk)
                        got += len(chunk)
                        if on_chunk:
                            on_chunk(len(chunk))
            total = got
            _mark_dst(fout.flush)
            _mark_dst(os.fsync, fout.fileno())
    except BaseException:
        raise                            # .part остаётся — признак обрыва
    publish(src, part, dst, owned)
    if _mark_dst(dst.stat).st_size != total:
        e = OSError("short write")
        e.dst_side = True
        raise e
    return total


def verify_copy(src: Path, dst: Path,
                on_chunk: Optional[Callable[[int], None]] = None
                ) -> Tuple[Optional[bool], Optional[str], Optional[str]]:
    """Второе чтение с карты без кэша vs сумма копии на диске.

    ``(match, src_hash, dst_hash)``: ``src_hash`` None — карта не отдала
    файл; ``dst_hash`` None — копия на диске не читается (диск
    назначения отвалили); ``match`` None — независимое перечитывание
    гарантировать не вышло (ни O_DIRECT, ни fadvise): сверке верить
    нельзя, файл остаётся «не досверенным». Решение принимает
    вызывающая сторона.
    """
    try:
        dst_hash = hash_file(dst, direct=False, on_chunk=on_chunk)
    except _PauseRequested:
        raise
    except OSError:
        return False, None, None
    fresh: List[bool] = []
    try:
        src_hash = hash_file(src, direct=True, on_chunk=on_chunk,
                             fresh_out=fresh)
    except _PauseRequested:
        raise
    except OSError:
        return False, None, dst_hash
    if not fresh:
        return None, src_hash, dst_hash
    return src_hash == dst_hash, src_hash, dst_hash


# ---------------------------------------------------------------------------
# Оркестрация спасения (вызывает мастер в отдельном процессе)
# ---------------------------------------------------------------------------

def _dst_lock(dst_root: Path):
    """Эксклюзивный flock на папку назначения на весь прогон.

    Без него два спасения с разных карт в одну папку выбрали бы одно и
    то же имя и перезаписали файлы друг друга. ``False`` — занято;
    ``None`` — платформа без fcntl (тогда без блокировки).
    """
    try:
        import fcntl
    except ImportError:                          # не-POSIX
        return None
    try:
        fd = os.open(dst_root / ".diskmanager-rescue.lock",
                     os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    return fd


def list_files(root: Path, on_scan=None) -> Tuple[List[str], bool]:
    """``(файлы, listing_ok)``: ``False`` — часть каталогов не прочиталась.

    ``os.walk`` без ``onerror`` глотает ошибки листинга: нечитаемая
    папка тогда давала бы «всё спасено» с нулём файлов — так карту
    отформатируют вместе с оставшимися снимками. ``on_scan(n)`` зовётся
    на каждый каталог: обход больной карты может идти минуты, без
    отчётности сторож прибил бы процесс раньше первого файла.
    """
    root = Path(root)
    out, errs = [], []

    def _onerr(_e: OSError) -> None:
        errs.append(_e)

    try:
        for dirpath, dirs, names in os.walk(root, onerror=_onerr):
            if on_scan:
                on_scan(len(out))
            dirs.sort()
            for name in sorted(names):
                if on_scan:
                    # lstat каждого файла на больной карте — тоже долго:
                    # большой каталог не должен сжечь сторож.
                    on_scan(len(out))
                p = Path(dirpath) / name
                try:
                    # Только обычные файлы: симлинк увёл бы чтение
                    # за пределы карты, а FIFO повесил бы open().
                    if not stat.S_ISREG(p.lstat().st_mode):
                        continue
                except OSError as e:
                    # Метаданные не дались — файл потерян из списка:
                    # листинг неполный, «всё спасено» нельзя.
                    errs.append(e)
                    continue
                try:
                    out.append(p.relative_to(root).as_posix())
                except ValueError:
                    continue
    except OSError as e:
        errs.append(e)
    return out, not errs


def run_rescue(src_root: Path, dst_root: Path, journal_path: Path,
               mark: str = "", on_progress=None, is_gone=None,
               on_tick=None, on_scan=None, on_count=None,
               gentle: bool = False,
               reads: int = READS, keep_partial: bool = False,
               again: bool = False) -> dict:
    """Два прохода: копирование, затем сверка вторым чтением.

    ``gentle`` — третий проход: повреждённые и нечитаемые файлы (и из
    прошлых запусков) дочитываются по кускам, ``reads`` раз.
    ``keep_partial`` — сохранять файл с нечитаемыми местами (нули).
    ``again`` — новый запуск, а не продолжение после паузы: такие файлы
    пробуем снова.

    ``is_gone()`` → True, когда ридер пропал (останавливаемся, hung).
    ``mark`` — метка карты: журнал привязан к ней, чужой журнал →
    ``wrong_card``. ``on_tick(name)`` — heartbeat на каждый прочитанный
    кусок (сторож в мастере по нему отличает «копируется долго» от
    «ридер завис»). ``on_scan(n)`` — heartbeat при обходе дерева.
    ``on_count(этап, готово, всего, не скопировано)`` — счётчик файлов;
    этапы ``copy``, ``verify``, ``mend``.
    Возвращает ``{"journal", "verdict", "listing_ok",
    "paused", "journal_ok"}``.
    """
    src_root, dst_root = Path(src_root), Path(dst_root)
    # Папку назначения держим под flock весь прогон — до загрузки
    # журнала: параллельное спасение с другой карты в ту же папку
    # иначе выбрало бы те же имена и перезаписало чужие копии.
    lock_fd = _dst_lock(dst_root)
    if lock_fd is False:
        return {"journal": {}, "verdict": "busy", "listing_ok": False,
                "paused": False, "journal_ok": True,
                "journal_path": str(journal_path)}
    journal_path = resolve_journal_path(journal_path)
    try:
        journal, meta = load_journal(journal_path)
    except BaseException:
        if lock_fd is not None:
            os.close(lock_fd)
        raise
    if mark:
        bound = meta.get("mark", "")
        if bound and bound != mark:
            if lock_fd is not None:
                os.close(lock_fd)
            return {"journal": journal, "verdict": "wrong_card",
                    "listing_ok": False, "paused": False,
                    "journal_ok": True,
                    "journal_path": str(journal_path)}
        meta["mark"] = mark
        trusted = bool(bound)
    else:
        trusted = False
        # Карту не опознали — привязку прошлой карты снимаем до
        # обработки: вернувшаяся карта A иначе доверила бы записям,
        # сделанным под неопознанной B, без сверки содержимого.
        meta.pop("mark", None)
    if not trusted:
        # Журнал без метки (или метку карты не прочитали) — ему не
        # доверяем: записи могут быть от другой карты. «Спасённые»
        # понижаем до unverified — второй проход проверит содержимое.
        # Любая записанная цель dst — чужой файл: сверить её можно,
        # а перезаписать нельзя — иначе одноимённый файл другой карты
        # уничтожил бы прошлую спасённую копию.
        for e in journal.values():
            if e.get("dst"):
                e["foreign"] = True
            st = e.get("status")
            if st == "copied":
                e["status"] = "unverified"
            elif st in ("damaged", "failed") or \
                    (st == "hung" and e.get("hangs", 0) >= 2):
                # Терминальный статус чужой карты не должен навсегда
                # отменять спасение одноимённого файла этой карты —
                # пробуем заново; чужая цель уже помечена «foreign».
                e["status"] = "pending"
                e.pop("hangs", None)

    journal_ok = [True]
    _last_save = [0.0]
    _src_names = [set()]      # имена файлов карты — цели для _pick_part

    def _flush() -> None:
        try:
            save_journal(journal_path, journal, meta)
        except OSError:
            journal_ok[0] = False

    def _progress(name: str, status: str) -> None:
        # Перезаписывать журнал целиком после каждого файла — O(N²) записи;
        # пишем с троттлингом и обязательно сбрасываем перед выходом.
        if time.monotonic() - _last_save[0] > _JOURNAL_SAVE_S:
            _last_save[0] = time.monotonic()
            _flush()
        if on_progress:
            on_progress(name, status)

    def _count(phase: str, done: int, total: int, lost: int = 0) -> None:
        if on_count:
            on_count(phase, done, total, lost)

    def _finish(verdict: str, paused: bool) -> dict:
        _flush()
        return {"journal": journal, "verdict": verdict,
                "listing_ok": _listing_ok[0], "paused": paused,
                "journal_ok": journal_ok[0],
                "journal_path": str(journal_path)}

    def _tick_for(name: str):
        def _tick(_n: int) -> None:
            if _TERM_REQUESTED:          # прерываем файл посередине
                raise _PauseRequested()
            if on_tick:
                on_tick(name)
        return _tick

    _last_scan = [0.0]

    def _scan(n: int) -> None:
        """Heartbeat обхода дерева: SIGTERM уважаем на каждый каталог,
        наружу отчитываемся с троттлингом (сторож накормлен, pipe не
        забит)."""
        if _TERM_REQUESTED:
            raise _PauseRequested()
        now = time.monotonic()
        if on_scan and now - _last_scan[0] > _SCAN_TICK_S:
            _last_scan[0] = now
            on_scan(n)

    try:
        _dst_st = dst_root.stat()
        _dst_ident0 = (_dst_st.st_dev, _dst_st.st_ino)
    except OSError:
        _dst_ident0 = None

    def _gone() -> bool:
        if _TERM_REQUESTED:
            return True                   # мастер нас останавливает — пауза
        try:
            src_gone = bool(is_gone()) if is_gone \
                else not src_root.exists()
        except Exception:  # noqa: BLE001
            return True
        if src_gone:
            return True
        # Папку назначения подменили или её диск отключился: писать в
        # нижележащую ФС и рапортовать «всё спасено» нельзя — пауза.
        try:
            st = dst_root.stat()
            return (st.st_dev, st.st_ino) != _dst_ident0
        except OSError:
            return True

    def _inside(cand: Path) -> bool:
        """Цель остаётся внутри папки назначения (через симлинки тоже)."""
        try:
            return cand.resolve().is_relative_to(dst_root.resolve())
        except OSError:
            return False

    def _dst_side(e: OSError, name: str) -> bool:
        """Ошибка на стороне назначения — повторяемая (pending), не
        «файл не читается»: файл на месте каталога, ro-диск, занятое
        temp-имя, запрет записи, сбой записи/fsync (метка copy_one).
        Конфликт пользователь уберёт — следующий запуск докопирует."""
        if getattr(e, "dst_side", False):
            return True
        if e.errno in (errno.ENOTDIR, errno.EROFS, errno.EEXIST,
                       errno.ENAMETOOLONG):
            return True
        if e.errno in (errno.EACCES, errno.EPERM):
            # Запрет мог дать и источник — проверяем читаемость файла.
            try:
                return os.access(src_root / name, os.R_OK)
            except OSError:
                return False
        return False

    def _dst_for(name: str, entry: dict) -> Path:
        """Цель копии; чужой файл под тем же именем не перезаписываем.

        «Свой» файл — тот, что уже есть в журнале (любой статус): при
        продолжении после паузы он дописывается под своим именем, иначе
        каждая пауза плодила бы дубликаты ``.rescueN``.
        """
        saved = entry.get("dst")
        if saved and not entry.get("needs_alt"):
            # Путь из журнала проверяем: «../x», абсолютный путь или
            # симлинк наружу не должен увести запись за пределы папки.
            rel = Path(saved)
            cand = dst_root / saved
            if not rel.is_absolute() and ".." not in rel.parts \
                    and _inside(cand):
                return cand
            entry.pop("dst", None)        # вырожденная цель — не наша
        dst = dst_root / name
        if not _inside(dst):
            # Каталог в имени файла — симлинк наружу: пишем «плоским»
            # именем в корень назначения, за пределы не выходим.
            dst = dst_root / name.replace("/", "__")
        # Право на перезапись — только записанный dst (выше) или
        # «сирота» на сверке. Голый статус права не даёт: hung-запись
        # появляется до начала копии, а под именем может лежать чужой
        # файл — os.replace его бы уничтожил.
        known = bool(entry.get("orphan")) and not entry.get("needs_alt")
        # Имена журнала и claims-сайдкара зарезервированы: файл карты с
        # таким именем уходит под «.rescueN» — иначе он затёр бы сам
        # журнал, а наш append испортил бы спасённую копию.
        if dst == journal_path or dst == _claims_path(journal_path) \
                or (dst.exists() and not known):
            entry.pop("needs_alt", None)
            rel = dst.relative_to(dst_root)   # имя меняем только у файла
            n = 0
            while n < 999:
                n += 1
                alt = rel.with_name(
                    f"{rel.stem}.rescue{n}{rel.suffix}").as_posix()
                cand = dst_root / alt
                if cand != journal_path and not cand.exists() \
                        and _inside(cand):
                    entry["dst"] = alt
                    return cand
            raise OSError(errno.EIO, "no safe destination name")
        # Фиксируем, куда реально ляжет копия (имя могло стать «плоским»
        # или вернуться от «сироты» при сверке).
        entry["dst"] = dst.relative_to(dst_root).as_posix()
        return dst

    def _pick_part(dst_path: Path, entry: dict) -> Path:
        """Temp-файл копии; имя пишем в журнал ДО записи данных.

        Свой недописанный temp (записан в ДОВЕРЕННОМ журнале тем же
        именем) переиспользуем — иначе каждый обрыв большого видео
        копил бы гигабайты ``.partN``. Записанное имя — то, что реально
        откроем: иначе продолжение «забрало» бы чужой файл, занявший
        имя по умолчанию, пока наш temp был ``.part1``.
        """
        def _is_final(p: Path) -> bool:
            # Temp не должен пересекаться с финальной целью: файл карты
            # «a.part» спасается под тем же именем — «забрать» его как
            # temp по устаревшему claim = уничтожить спасённую копию.
            try:
                rel = p.relative_to(dst_root).as_posix()
            except ValueError:
                return False
            return rel in _src_names[0] or any(
                e.get("dst") == rel for e in journal.values())

        rec = entry.get("part", "")
        if trusted and rec and rec == Path(rec).name:
            cand = dst_path.with_name(rec)
            if cand.exists() and not cand.is_symlink() \
                    and not _is_final(cand):
                # Записанное имя доказывает намерение, но не личность:
                # файл под этим именем мог создать посторонний —
                # переиспользуем temp только когда dev+ino сошлись с
                # записанными при его создании, иначе удаление чужих
                # данных было бы потерей.
                mine = False
                try:
                    st = cand.stat()
                    mine = (entry.get("part_ino") is not None
                            and entry.get("part_dev") is not None
                            and st.st_ino == entry["part_ino"]
                            and st.st_dev == entry["part_dev"])
                except OSError:
                    mine = False
                if mine:
                    cand.unlink()        # наш temp — переиспользуем
                    entry["part"] = rec
                    return cand
                entry.pop("part", None)  # чужой файл — не трогаем
                entry.pop("part_ino", None)
                entry.pop("part_dev", None)
        part = dst_path.with_name(dst_path.name + ".part")
        if part.exists() or part.is_symlink() or _is_final(part):
            for i in range(1, 1000):
                alt = dst_path.with_name(f"{dst_path.name}.part{i}")
                if not alt.exists() and not alt.is_symlink() \
                        and not _is_final(alt):
                    part = alt
                    break
            else:
                raise OSError("no free .part name")
        entry["part"] = part.name        # имя = реально созданный temp
        return part

    def _dst_is(src_p: Path, dst_p: Path, entry: dict,
                name: str) -> bool:
        """На месте цели уже лежат байты источника?

        Право перезаписи по размеру неверно: посторонний файл того же
        размера под журнальным именем — чужой, затирать нельзя. Даём
        только «нечего писать»: содержимое совпало — копия на месте.
        """
        rec = entry.get("size")
        if not rec:
            return False
        try:
            if dst_p.stat().st_size != rec:
                return False
            return hash_file(
                dst_p, direct=False,
                on_chunk=_tick_for(name)) == hash_file(
                    src_p, on_chunk=_tick_for(name))
        except OSError:
            return False

    def _copy(src_p: Path, dst_p: Path, name: str,
              entry: dict, direct: bool = False) -> int:
        for _try in range(100):
            if _dst_is(src_p, dst_p, entry, name):
                # Цель уже содержит наши байты — писать нечего,
                # перезапись вообще не нужна.
                entry.pop("needs_alt", None)
                return dst_p.stat().st_size
            part = _pick_part(dst_p, entry)
            # Владение temp-файлом — на диске ДО записи данных: SIGKILL
            # посреди копии иначе оставляет `.part` сиротой, и
            # продолжение плодит `.partN` мусора (журнальная запись —
            # наш единственный признак «этот temp можно забрать»).
            # Пишем в append-only claims: полный сброс журнала на
            # каждый файл — O(N²) записей.
            try:
                cfd = os.open(_claims_path(journal_path),
                              os.O_WRONLY | os.O_APPEND | os.O_CREAT
                              | getattr(os, "O_NOFOLLOW", 0), 0o644)
                with os.fdopen(cfd, "a", encoding="utf-8") as f:
                    f.write(json.dumps(
                        {"n": name, "d": entry.get("dst"),
                         "p": entry.get("part")},
                        ensure_ascii=False) + "\n")
            except OSError:
                journal_ok[0] = False
            def _note_part(dv: int, ino: int) -> None:
                entry["part_dev"], entry["part_ino"] = dv, ino
                try:
                    cfd = os.open(_claims_path(journal_path),
                                  os.O_WRONLY | os.O_APPEND | os.O_CREAT
                                  | getattr(os, "O_NOFOLLOW", 0), 0o644)
                    with os.fdopen(cfd, "a", encoding="utf-8") as f:
                        f.write(json.dumps(
                            {"n": name, "i": ino, "v": dv},
                            ensure_ascii=False) + "\n")
                except OSError:
                    journal_ok[0] = False

            try:
                size = copy_one(src_p, dst_p, on_chunk=_tick_for(name),
                                part=part, direct=direct,
                                on_part=_note_part)
            except FileExistsError as e:
                if not getattr(e, "publish_conflict", False):
                    raise                # конфликт каталога и пр. — наверх
                # Цель занял посторонний файл между выбором имени и
                # публикацией: не затираем — уходим под запасное имя.
                try:
                    part.unlink()
                except OSError:
                    pass
                entry.pop("part", None)
                entry.pop("dst", None)
                entry["needs_alt"] = True
                dst_p = _dst_for(name, entry)
                entry["dst"] = dst_p.relative_to(dst_root).as_posix()
                continue
            entry.pop("part", None)      # успех — temp под финальным именем
            entry.pop("needs_alt", None)
            try:
                entry["smtime"] = src_p.stat().st_mtime
            except OSError:
                entry.pop("smtime", None)
            return size
        raise OSError(errno.EIO, "no free destination name")

    def _snap(path: Path) -> Optional[tuple]:
        try:
            st = path.lstat()
        except OSError:
            return None
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns,
                st.st_ctime_ns)

    def _mend(name: str, entry: dict) -> None:
        """Дочитать файл по кускам; прошлую копию меняем только на лучшую."""
        src_p = src_root / name
        saved = {k: entry.get(k) for k in ("part_dev", "part_ino")}
        old = snap = None
        if entry.get("dst"):
            cand = _dst_for(name, entry)
            try:
                st, sst = cand.stat(), src_p.stat()
                # Дополнять и заменять можно только файл, который создали
                # мы и никто не менял: тот же inode и дата снимка с карты.
                if (cand.is_file() and not cand.is_symlink()
                        and not entry.get("foreign")
                        and st.st_size == sst.st_size
                        and (st.st_dev, st.st_ino) == (
                            saved["part_dev"], saved["part_ino"])
                        and entry.get("smtime") is not None
                        and abs(st.st_mtime - entry["smtime"]) < 2
                        and abs(sst.st_mtime - entry["smtime"]) < 2):
                    old, snap = cand, _snap(cand)
            except OSError:
                pass
        keep_dst = entry.get("dst")
        if keep_dst and not old:
            entry["needs_alt"] = True
        dst_p = _dst_for(name, entry)
        dst_p.parent.mkdir(parents=True, exist_ok=True)
        part = _pick_part(dst_p, entry)
        published = False
        try:
            with open(part, "x+b") as fout:
                st = os.fstat(fout.fileno())
                entry["part_dev"], entry["part_ino"] = st.st_dev, st.st_ino
                entry["mended"] = True   # завис здесь — не ходить по кругу
                _flush()
                res = mend_file(
                    src_p, fout,
                    old, reads, _tick_for(name), _gone)
            if res is None or res["size"] and res["holes"] == res["size"]:
                return
            bad = res["holes"] + res["disputed"]
            if res["holes"] and not keep_partial:
                return
            if bad and keep_dst and entry.get("bad") and \
                    (res["holes"], bad) >= (entry.get("holes", 0),
                                            entry["bad"]):
                return                       # прошлая копия не хуже
            if old and _snap(old) != snap:
                # Пока читали карту, копию изменили — кладём рядом.
                old = None
                entry["needs_alt"] = True
                dst_p = _dst_for(name, entry)
            publish(src_p, part, dst_p, old is not None)
            published = True
            entry["size"] = res["size"]
            entry["smtime"] = src_p.stat().st_mtime
            for k in ("foreign", "orphan", "holes", "bad", "hash"):
                entry.pop(k, None)
            if bad:
                entry.update(status="damaged", bad=bad)
                if res["holes"]:
                    entry["holes"] = res["holes"]
            else:
                entry.update(status="copied", hash=hash_file(
                    dst_p, direct=False, on_chunk=_tick_for(name)))
        except _PauseRequested:
            entry.pop("mended", None)        # прервали мы, не карта
            raise
        finally:
            entry.pop("part", None)
            entry.pop("needs_alt", None)
            if not published:
                part.unlink(missing_ok=True)
                entry.update(saved)
                if keep_dst:
                    entry["dst"] = keep_dst
                else:
                    entry.pop("dst", None)

    def _hang(name: str, entry: dict) -> dict:
        entry["status"] = "hung"
        entry["hangs"] = entry.get("hangs", 0) + 1
        entry.setdefault("size", 0)
        _progress(name, "hung")
        return _finish("hung", True)

    def _halt(name: str, entry: dict) -> dict:
        """Ридер пропал → hung; SIGTERM от мастера → обычная пауза.

        Закрытие мастера или перезапуск — не зависание: ``hangs`` не
        крутим, ``unverified`` не роняем, иначе два безобидных
        прерывания навсегда выкидывали бы файл в «снимай образ».
        """
        if _TERM_REQUESTED:
            _progress(name, "paused")
            return _finish("hung", True)
        return _hang(name, entry)

    _listing_ok = [True]

    def _run() -> dict:
        try:
            files, _listing_ok[0] = list_files(src_root, on_scan=_scan)
        except _PauseRequested:
            return _finish("hung", True)
        if not files and _gone():
            # Пустая точка подключения при вытащенном ридере — не
            # «пустая карта»: «всё спасено» тут объявлять нельзя.
            # При непустом списке обрыв ловится пофайловой проверкой —
            # она же пишет hung для текущего файла.
            return _finish("hung", True)

        # Весь список с карты — сразу в журнал как pending: ранний выход
        # (ENOSPC, обрыв) иначе не считал бы необработанные файлы
        # несохранёнными.
        _src_names[0] = set(files)
        for name in files:
            journal.setdefault(name, {"status": "pending"})
            journal[name].setdefault("status", "pending")

        # «Спасён» из прошлого прогона — доверяем только живой копии:
        # стёртую перекопируем, обрезанную — досверим и перезапишем.
        for name, entry in journal.items():
            if entry.get("status") != "copied":
                continue
            # Источник заменили после спасения (размер или mtime иной):
            # старую копию не трогаем — файл спасаем заново, публикация
            # без права замены сама уведёт его под запасное имя.
            try:
                sst = (src_root / name).stat()
                src_changed = (
                    entry.get("size") is not None
                    and sst.st_size != entry["size"]) or (
                    entry.get("smtime") is not None
                    and sst.st_mtime != entry["smtime"])
            except OSError:
                src_changed = False
            if src_changed:
                entry["status"] = "pending"
                for k in ("dst", "hash", "size", "smtime",
                          "orphan", "foreign", "needs_alt"):
                    entry.pop(k, None)
                continue
            # «copied» — запись о ЗАВЕРШЁННОЙ нами копии: имя за нами,
            # фиксируем это (старое имя по умолчанию — само имя файла).
            entry.setdefault("dst", name)
            dpath = dst_root / entry["dst"]
            try:
                same = dpath.stat().st_size == entry.get("size")
            except OSError:
                same = False
            if same and entry.get("hash"):
                # Совпал только размер — подменённое или испорченное
                # содержимое по-прежнему пошло бы за «спасённое» перед
                # форматом карты: сверяем с записанным хэшем. Чтение —
                # с heartbeat: куча здоровых копий на резюме без тиков
                # сожгла бы сторож мастера.
                try:
                    same = hash_file(dpath, direct=False,
                                     on_chunk=_tick_for(name)) == \
                        entry["hash"]
                except _PauseRequested:
                    return _finish("hung", True)
                except OSError:
                    same = False
            if not same:
                entry["status"] = ("unverified" if dpath.exists()
                                   else "pending")

        for entry in journal.values() if gentle else ():
            if again:
                entry.pop("mended", None)
                # зависшему файлу — ещё одна попытка
                entry["hangs"] = int(entry.get("status") == "hung")
            elif entry.get("status") == "hung" and entry.get("mended"):
                # Ридер завис на дочитывании: прежняя копия цела, это
                # не «не скопирован». Второй раз подряд — пропускаем.
                has = entry.get("dst") and \
                    (dst_root / entry["dst"]).is_file()
                entry["status"] = "damaged" if has else "failed"
                if entry.get("hangs", 0) < 2:
                    entry.pop("mended")

        _flush()                                # привязать метку сразу

        # Первый проход — копируем, сверка позже (карта может умереть в пути).
        queue = copy_order(files, journal)
        total, ready = len(files), len(files) - len(queue)
        lost = sum(journal[n].get("status") in ("failed", "hung")
                   for n in set(files) - set(queue))
        for i, name in enumerate(queue):
            _count("copy", ready + i, total, lost)
            entry = journal.setdefault(name, {})
            if on_tick:
                on_tick(name)           # имя файла — до блокирующего open:
                                        # иначе сторож припишет вис другому
            if _gone():
                return _halt(name, entry)
            # Осиротевшая копия прошлого обрыва: файл на диске есть, а цель
            # в журнале не записана (сторож убил процесс между сбросами,
            # или запись hung появилась до начала копии). Если размер
            # сошёлся — почти наверняка она наша: сверим содержимое во
            # втором проходе вместо дубликата .rescueN. Чужой файл с тем
            # же именем, но другим размером — «чужой», уходит под запасное.
            if not entry.get("dst"):
                dst = dst_root / name
                try:
                    if dst != journal_path and _inside(dst) and \
                            dst.exists() and \
                            dst.stat().st_size == \
                            (src_root / name).stat().st_size:
                        entry["status"] = "unverified"
                        entry["size"] = dst.stat().st_size
                        entry["orphan"] = True      # чужой ли — решит сверка
                        _progress(name, "unverified")
                        continue
                except OSError:
                    pass
            if entry.pop("foreign", None):
                # Недоверенный журнал: записанная цель — чужой файл,
                # её не перезаписываем — берём запасное имя.
                entry["needs_alt"] = True
            try:
                dst_path = _dst_for(name, entry)
                # Записываем цель ДО копии — только она даёт право
                # перезаписать файл при продолжении.
                entry.setdefault(
                    "dst", dst_path.relative_to(dst_root).as_posix())
                size = _copy(src_root / name, dst_path, name, entry,
                             direct=_SMALL)
            except _PauseRequested:
                return _finish("hung", True)
            except OSError as e:
                if e.errno == errno.ENOSPC:
                    return _finish("no_space", False)
                if _gone():
                    return _halt(name, entry)
                if _dst_side(e, name):
                    # Сбой назначения (файл на месте каталога и т.п.) —
                    # повторим при следующем запуске, не «не читается».
                    entry["status"] = "pending"
                else:
                    entry["status"] = "failed"
                    entry.setdefault("size", 0)
                lost += 1
                _progress(name, entry["status"])
                continue
            keeps = {"hangs": entry.get("hangs", 0)}
            if entry.get("dst"):
                keeps["dst"] = entry["dst"]
            for k in ("smtime", "part_dev", "part_ino"):
                if entry.get(k) is not None:
                    keeps[k] = entry[k]
            journal[name] = {"status": "unverified", "size": size, **keeps}
            _progress(name, "unverified")
        if queue:
            _count("copy", total, total, lost)

        # Второй проход — читаем с карты ещё раз и сверяем с копией.
        queue = [n for n in files
                 if journal[n].get("status") == "unverified"]
        total -= lost
        for i, name in enumerate(queue):
            _count("verify", total - len(queue) + i, total)
            entry = journal[name]
            if on_tick:
                on_tick(name)
            if _gone():
                return _halt(name, entry)
            try:
                ok, src_hash, dst_hash = verify_copy(
                    src_root / name, _dst_for(name, entry),
                    on_chunk=_tick_for(name))
            except _PauseRequested:
                return _finish("hung", True)
            if ok is None:
                # Ни O_DIRECT, ни fadvise — независимое перечитывание
                # не гарантировано: честное «не досверено», а не
                # «спасён по кэшу».
                if entry.pop("orphan", None) or \
                        entry.pop("foreign", None):
                    # «Сироту»/чужую цель без сверки не усыновляем: это
                    # может быть чужой файл с совпавшим размером — байты
                    # карты тогда не легли бы никуда. Чужой файл
                    # остаётся на месте, копию пишем под запасным именем.
                    entry["needs_alt"] = True
                    try:
                        dst_path = _dst_for(name, entry)
                        entry["dst"] = dst_path.relative_to(
                            dst_root).as_posix()
                        entry["size"] = _copy(
                            src_root / name, dst_path, name, entry,
                            direct=True)
                    except _PauseRequested:
                        return _finish("hung", True)
                    except OSError as e:
                        if e.errno == errno.ENOSPC:
                            _progress(name, entry["status"])
                            return _finish("no_space", False)
                        if _gone():
                            return _halt(name, entry)
                        # Копию не записали — повторим при продолжении.
                        entry.update(status="pending")
                _progress(name, entry["status"])
                continue
            if ok:
                entry.update(status="copied", hash=dst_hash)
                entry.pop("foreign", None)      # содержимое наше — цель своя
            elif dst_hash is None:               # копия не читается
                # Чужая цель из недоверенного журнала или «сирота» без
                # подтверждённого содержимого — не трогаем, пишем под
                # запасным именем.
                if entry.pop("foreign", None) or \
                        entry.pop("orphan", None):
                    entry["needs_alt"] = True
                # Диск назначения отвалился — пробуем переписать файл;
                # при неудаче pending: следующий запуск повторит.
                try:
                    dst_path = _dst_for(name, entry)
                    size = _copy(src_root / name, dst_path, name, entry,
                                 direct=True)
                    new_dst = hash_file(
                        dst_root / entry["dst"], direct=False,
                        on_chunk=_tick_for(name))
                    fresh: List[bool] = []
                    new_src = hash_file(src_root / name, direct=True,
                                        on_chunk=_tick_for(name),
                                        fresh_out=fresh)
                    if not fresh:
                        new_src = None    # по кэшу не сверяем
                    if new_src is not None and new_dst == new_src:
                        entry.update(status="copied", hash=new_dst,
                                     size=size)
                    elif new_src is not None:
                        entry.update(status="damaged")
                    # new_src None — остаётся «не досверено»
                except _PauseRequested:
                    return _finish("hung", True)
                except OSError as e:
                    if e.errno == errno.ENOSPC:
                        _progress(name, entry["status"])
                        return _finish("no_space", False)
                    if _gone():
                        return _halt(name, entry)
                    # Диск назначения не пишется — повторим файл при
                    # следующем запуске (pending → снова в очередь).
                    entry.update(status="pending")
            elif src_hash is None:                 # карта не отдала файл
                if _gone():
                    return _halt(name, entry)
                entry.update(status="failed")
            else:
                # Третье чтение: годится сумма, совпавшая у двух чтений.
                # Без обхода кэша оно повторит первое — не считаем.
                try:
                    fresh = []
                    third = hash_file(src_root / name,
                                      on_chunk=_tick_for(name),
                                      fresh_out=fresh)
                    if not fresh:
                        third = None
                except _PauseRequested:
                    return _finish("hung", True)
                except OSError:
                    third = None
                hashes = [dst_hash, src_hash] + ([third] if third else [])
                agreed = agreed_hash(hashes)
                if agreed == dst_hash:
                    entry.update(status="copied", hash=dst_hash)
                    entry.pop("foreign", None)
                elif agreed is None:
                    # Сирота или чужая цель с чужим содержимым остаётся
                    # чужим файлом.
                    if entry.pop("orphan", None) or \
                            entry.pop("foreign", None):
                        # Чужой файл на месте не трогаем, но байты с карты
                        # всё же сохраняем под «.rescueN» — иначе после
                        # «damaged» файл остался бы совсем неспасённым.
                        entry["needs_alt"] = True
                        try:
                            dst_path = _dst_for(name, entry)
                            entry.setdefault("dst", dst_path.relative_to(
                                dst_root).as_posix())
                            _copy(src_root / name, dst_path, name, entry,
                                  direct=True)
                        except _PauseRequested:
                            return _finish("hung", True)
                        except OSError as e:
                            if e.errno == errno.ENOSPC:
                                _progress(name, entry["status"])
                                return _finish("no_space", False)
                            if _gone():
                                return _halt(name, entry)
                            entry.update(
                                status="pending"
                                if _dst_side(e, name) else "failed")
                        else:
                            entry.update(status="damaged")
                    else:
                        entry.update(status="damaged")
                else:
                    # Копия на диске записана с порченого чтения — переписываем
                    # и требуем, чтобы на диске легла совпавшая сумма.
                    try:
                        if entry.pop("orphan", None) or \
                                entry.pop("foreign", None):
                            # «Сирота»/чужая цель оказалась чужим файлом:
                            # он остаётся на месте, копию пишем под
                            # запасным именем. status не трогаем — иначе
                            # ENOSPC ниже ронял бы процесс KeyError.
                            entry["needs_alt"] = True
                        dst_path = _dst_for(name, entry)
                        size = _copy(src_root / name, dst_path, name,
                                     entry, direct=True)
                        if hash_file(dst_root / entry["dst"],
                                     direct=False,
                                     on_chunk=_tick_for(name)) == agreed:
                            entry.update(status="copied", hash=agreed,
                                         size=size)
                        else:
                            entry.update(status="damaged")
                    except OSError as e:
                        if e.errno == errno.ENOSPC:
                            _progress(name, entry["status"])
                            return _finish("no_space", False)
                        if _gone():
                            return _halt(name, entry)
                        entry.update(
                            status="pending"
                            if _dst_side(e, name) else "failed")
            _progress(name, entry["status"])
        if queue:
            _count("verify", total, total)

        if gentle:
            queue = [n for n in files if not journal[n].get("mended")
                     and journal[n].get("status") in ("damaged", "failed")]
            for i, name in enumerate(queue):
                _count("mend", i, len(queue))
                entry = journal[name]
                if on_tick:
                    on_tick(name)
                if _gone():
                    return _halt(name, entry)
                try:
                    _mend(name, entry)
                except _PauseRequested:
                    return _finish("hung", True)
                except OSError as e:
                    if e.errno == errno.ENOSPC:
                        return _finish("no_space", False)
                    if isinstance(e, CardGone) or _gone():
                        # Прежний статус верен; второй обрыв на этом
                        # файле — дальше без него.
                        entry["hangs"] = entry.get("hangs", 0) + 1
                        if entry["hangs"] < 2:
                            entry.pop("mended", None)
                        return _finish("hung", True)
                    # Не вышло — остаётся прежний честный статус.
                _progress(name, entry["status"])
            if queue:
                _count("mend", len(queue), len(queue))

        if _gone():
            # Карта ушла между последним файлом и итогом — честная
            # пауза, а не «complete» по недочитанной карте.
            return _finish("hung", True)
        statuses = [j.get("status", "pending")
                    for j in journal.values()]
        verdict = rescue_verdict(statuses, _listing_ok[0])
        if verdict == "partial" and any(
                e.get("holes") for e in journal.values()):
            verdict = "use_image"       # недостающее может дать образ
        return _finish(verdict, False)

    try:
        return _run()
    finally:
        _flush()       # журнал сохраняется даже при неожиданном падении
        if lock_fd is not None:
            os.close(lock_fd)


def _mount_src(root: str) -> str:
    """Устройство, смонтированное в ``root`` ('' — не смонтировано)."""
    def _dec(s: str) -> str:
        # В /proc/mounts пробел/таб/перевод строки/обратный слеш
        # экранированы восьмерично (\040 → пробел). «\\134» снимаем
        # последним: «\134040» — это буквальная строка «\040», а не
        # пробел.
        return (s.replace("\\040", " ").replace("\\011", "\t")
                 .replace("\\012", "\n").replace("\\134", "\\"))
    try:
        with open("/proc/mounts", encoding="utf-8") as f:
            for line in f:
                p = line.split()
                if len(p) > 1 and _dec(p[1]) == root:
                    return p[0]
    except OSError:
        return "?"              # таблица не читается — считаем «ушло»
    return ""


def _diskseq(dev: str) -> str:
    """``diskseq`` носителя устройства (раздел → родитель); '' — нет."""
    name = Path(dev).name
    try:
        node = Path("/sys/class/block") / name
        cands = [node / "diskseq"]
        if node.exists():
            parent = node.resolve().parent.name
            if parent != node.resolve().name:
                cands.append(
                    Path("/sys/class/block") / parent / "diskseq")
        for f in cands:
            if f.exists():
                return f.read_text().strip()
    except OSError:
        pass
    return ""


def _disk_of_dev(part: str) -> str:
    """Родительский диск раздела через sysfs: /dev/sdc1 → /dev/sdc,
    /dev/mmcblk0p2 → /dev/mmcblk0. Цельное устройство — '' (метку
    считают от самого устройства)."""
    name = Path(part).name
    try:
        real = (Path("/sys/class/block") / name).resolve()
        parent = real.parent.name
        if parent and parent != "block":
            return f"/dev/{parent}"
    except OSError:
        pass
    return ""


def main(argv=None) -> int:
    """CLI для отдельного процесса копирования: JSON-строки в stdout."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="card_rescue")
    ap.add_argument("src_root")
    ap.add_argument("dst_root")
    ap.add_argument("--journal", default=None)
    ap.add_argument("--mark", default="")
    ap.add_argument("--small", action="store_true")
    ap.add_argument("--more-reads", action="store_true")
    ap.add_argument("--keep-partial", action="store_true")
    ap.add_argument("--again", action="store_true")
    args = ap.parse_args(argv)

    if args.small:
        use_small_reads()
    import signal

    def _on_term(*_a):                    # мастер завершает — пауза с журналом
        global _TERM_REQUESTED
        _TERM_REQUESTED = True

    signal.signal(signal.SIGTERM, _on_term)
    dst = Path(args.dst_root)
    dst.mkdir(parents=True, exist_ok=True)
    jpath = Path(args.journal) if args.journal else dst / "rescue-journal.json"
    jpath = resolve_journal_path(jpath)
    # Путь журнала объявляем ДО копии: мастер пишет в него при зависании
    # сторожа — с именем по умолчанию он затёр бы чужой файл, который
    # мы только что обошли.
    sys.stdout.write(json.dumps({"journal": str(jpath)}) + "\n")
    sys.stdout.flush()

    def _emit(name: str, status: str) -> None:
        sys.stdout.write(json.dumps(
            {"file": name, "status": status}, ensure_ascii=False) + "\n")
        sys.stdout.flush()

    last = ["", 0.0]

    def _tick(name: str) -> None:
        # Heartbeat: сторож мастера по нему отличает «файл копируется
        # долго» от «ридер завис». Не чаще 2 раз в секунду на файл:
        # мелкие порции иначе засыпали бы окно строками.
        now = time.monotonic()
        if name == last[0] and now - last[1] < _SCAN_TICK_S:
            return
        last[:] = [name, now]
        sys.stdout.write(json.dumps({"working": name},
                                    ensure_ascii=False) + "\n")
        sys.stdout.flush()

    def _scan(n: int) -> None:
        # Heartbeat обхода дерева: медленный листинг больной карты не
        # должен выглядеть для сторожа как зависший процесс.
        sys.stdout.write(json.dumps({"scan": n}) + "\n")
        sys.stdout.flush()

    def _count(phase: str, done: int, total: int, lost: int) -> None:
        sys.stdout.write(json.dumps({"count": phase, "done": done,
                                     "total": total, "lost": lost}) + "\n")
        sys.stdout.flush()

    # «Карта пропала» — по точке подключения и личности носителя:
    # каталог после вытаскивания ридера остаётся, а mountpoint — уже
    # нет; подмена карты на той же точке меняет устройство/diskseq —
    # файлы разных карт под журналом первой не мешаем.
    def _ident() -> str:
        dev = _mount_src(args.src_root)
        return f"{dev}@{_diskseq(dev)}" if dev else ""

    ident0 = _ident()
    # Карту могли подменить между подготовкой и запуском: метка живого
    # устройства обязана совпасть с ожидаемой — иначе чужие байты лягут
    # под журналом первой карты. Пустая живая метка (ридер умер до
    # чтения) — тоже «не та карта».
    if args.mark:
        from core.media_identity import media_mark
        live = ""
        try:
            pdev = _mount_src(args.src_root)
            disk = _disk_of_dev(pdev) if pdev else ""
            live = media_mark(disk or pdev or "") or ""
        except Exception:
            live = ""
        if live != args.mark:
            sys.stdout.write(json.dumps(
                {"result": "wrong_card", "paused": False,
                 "journal_ok": True,
                 "journal": str(jpath)}) + "\n")
            sys.stdout.flush()
            return 0
    result = run_rescue(
        args.src_root, dst, jpath, mark=args.mark,
        # Пустая стартовая идентичность — «карта уже отвалилась»:
        # '' == '' на каждой проверке не должен значить «жива».
        is_gone=lambda: not ident0 or _ident() != ident0,
        on_progress=_emit, on_tick=_tick, on_scan=_scan,
        on_count=_count, gentle=args.small or args.more_reads or args.keep_partial,
        reads=READS_MORE if args.more_reads else READS,
        keep_partial=args.keep_partial, again=args.again)
    sys.stdout.write(json.dumps(
        {"result": result["verdict"], "paused": result.get("paused", False),
         "journal_ok": result.get("journal_ok", True),
         "journal": result.get("journal_path") or str(jpath)}) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

