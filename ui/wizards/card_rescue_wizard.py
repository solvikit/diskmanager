"""Мастер «Спасти файлы с карты» — копирование без записи на карту (2б).

Шаги: совет → подключение только для чтения и папка → копирование → отчёт.
На карту ничего не пишется: разделы подключаются ``-o ro``, копирует
отдельный процесс ``python3 -m core.card_rescue``, журнал — JSON в папке
назначения.
"""
from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QGroupBox,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from core import card_rescue, mount_guard
from core.i18n import _
from core.maintenance_manager import CallWorker
from core.media_identity import media_mark
from core.mounts import lsblk_mounts
from ui.widgets.folder_dialog import pick_folder
from ui.widgets.wizard import GuidedWizard, WizardStep, risk_box
from ui.widgets.message_box import question as _confirm_q

# В общий лог — только количество и итоги: имён файлов в нём не бывает
# (docs/FLASH_PLAN.md, итерация 2б).
logger = logging.getLogger(__name__)

_STALL_S = 60          # нет данных 60 секунд — карта «зависла»
_SUPPORTED_FS = {"vfat", "exfat", "fat", "fat32", "msdos"}


def _fstype_lsblk(node: str) -> str:
    """Тип ФС по udev-данным lsblk — без монтирования и без root.

    Нужен ДО ``mount -o ro``: журналируемая ФС (ext4 и т.п.) пишет в
    свой журнал даже при «только чтение» — больную карту это дочинит
    или добьёт, нам ни то ни другое нельзя.
    """
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-n", "-o", "FSTYPE", node],
            capture_output=True, text=True, timeout=30, check=False)
        if proc.returncode != 0:
            return ""
        data = json.loads(proc.stdout)
    except Exception:  # noqa: BLE001
        return ""
    for d in data.get("blockdevices", []):
        return d.get("fstype") or ""
    return ""


def _disk_of(part: str) -> str:
    """Имя носителя устройства: sdd1→sdd, mmcblk0p2→mmcblk0, sdd→sdd.

    Через sysfs: родитель раздела — сам носитель (у «mmcblk0p2» это
    «mmcblk0», у целой «mmcblk0» — она сама: регулярка тут ломалась,
    отрезая «0» у носителя). Без sysfs (вымышленные имена в тестах) —
    срезаем хвостовые «pN»/«N» итеративно: обе записи одного носителя
    сводятся к одному стволу («mmcblk0»/«mmcblk0p2» → «mmcblk»). Ложное
    совпадение возможно только в сторону запрета — безопасно.
    """
    name = Path(part).name
    try:
        node = Path("/sys/class/block") / name
        if node.exists():
            resolved = node.resolve()
            parent = resolved.parent.name
            if parent != resolved.name and \
                    (Path("/sys/class/block") / parent).exists():
                return parent                # раздел → его носитель
            return resolved.name             # носитель целиком
    except OSError:
        pass
    prev, cur = None, name
    while prev != cur:
        prev, cur = cur, re.sub(r"(?:p\d+|\d+)$", "", cur)
    return cur or name


def _block_of_path(path) -> str:
    """Блочное устройство, на котором лежит путь (findmnt --target)."""
    try:
        out = subprocess.run(
            ["findmnt", "-n", "-o", "SOURCE", "--target", str(path)],
            capture_output=True, text=True, timeout=5).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.splitlines()[0] if out else ""


def _part_num(part: str) -> str:
    """Номер раздела — идентичность через переименование ``/dev/sdX``.

    Безраздельная карта (ФС прямо на ``/dev/sdc``) цифрой не
    заканчивается — имя после перетыка меняется, поэтому ей даём
    константу «0»: разделов у карты нет, столкнуться константа
    не с кем."""
    m = re.search(r"(\d+)$", Path(part).name)
    return m.group(1) if m else "0"


def _part_dirname(part: str) -> str:
    """Подпапка назначения для раздела — по номеру, не по имени.

    После перетыка ``/dev/sdc1`` становится ``/dev/sdd1``: имя в пути
    потеряло бы журнал и начало копию заново. Номер раздела стабилен:
    ``sdc1 → part1``, ``mmcblk0p2 → part2``."""
    m = re.search(r"(\d+)$", Path(part).name)
    return f"part{m.group(1)}" if m else Path(part).name


def _ro_mounted(partition: str, mountpoint: str = "",
                mounts_probe=None) -> bool:
    """Раздел подключён и в опциях есть ``ro``.

    ``mountpoint`` задана — проверяем именно её опции: карта,
    подключённая дважды (одна точка ro, нужная — rw), не должна
    проходить как «только чтение» — копия пойдёт по выбранной точке.
    """
    # get_mount_points берёт lsblk — без options/fstype, проверка бы
    # всегда отвечала «нет». Нужен источник с деталями монтирования.
    probe = mounts_probe or mount_guard.get_mount_details
    try:
        for e in probe(partition) or []:
            if mountpoint and e.mountpoint != mountpoint:
                continue
            if "ro" in (e.options or "").split(","):
                return True
    except Exception:  # noqa: BLE001
        return False
    return False


def _ro_mps(partition: str, mounts_probe=None) -> list:
    """Точки раздела, подключённые именно на чтение (по их опциям)."""
    probe = mounts_probe or mount_guard.get_mount_details
    try:
        return [e.mountpoint for e in probe(partition) or []
                if "ro" in (e.options or "").split(",")]
    except Exception:  # noqa: BLE001
        return []


def _detail_mounts(p: dict, part: str) -> list:
    """Точки с опциями монтирования: ``mounts_detail``, а когда его
    нет — ``mounts`` (записи без опций тогда ro не подтвердят)."""
    fn = p.get("mounts_detail") or p.get("mounts")
    try:
        return (fn(part) or []) if fn else []
    except Exception:  # noqa: BLE001
        return []


def _fs_type(partition: str, mounts_probe=None) -> str:
    probe = mounts_probe or mount_guard.get_mount_details
    try:
        for e in probe(partition) or []:
            return e.fstype or ""
    except Exception:  # noqa: BLE001
        return ""
    return ""


def _fmt_bytes(v: float) -> str:
    for lim, unit in ((1e12, "TB"), (1e9, "GB"), (1e6, "MB"), (1e3, "KB")):
        if abs(v) >= lim:
            return f"{v / lim:.1f} {unit}"
    return f"{int(v)} B"


def _find_device_by_mark(mark: str, mark_reader=None) -> str:
    """Новое имя устройства после переподключения — ищем по метке карты.

    Ридер, вынутый и вставленный снова, получает другой ``/dev/sdX`` —
    продолжение по старому имени упиралось бы в пустоту.
    """
    if not mark:
        return ""
    read = mark_reader or media_mark
    try:
        names = sorted(p.name for p in Path("/sys/block").iterdir())
    except OSError:
        return ""
    for name in names:
        dev = f"/dev/{name}"
        try:
            if read(dev) == mark:
                return dev
        except Exception:  # noqa: BLE001
            continue
    return ""


def _removable_devices() -> list:
    """Съёмные блочные устройства (``removable=1`` в sysfs).

    Список кандидатов для «неопознанной» карты после перетыка —
    метка не читается, искать её по старому ``/dev/sdX`` бессмысленно.
    """
    out = []
    try:
        for p in sorted(Path("/sys/block").iterdir()):
            try:
                if (p / "removable").read_text().strip() == "1":
                    out.append(f"/dev/{p.name}")
            except OSError:
                continue
    except OSError:
        pass
    return out


class _CopyWorker(QThread):
    """Копирование в отдельном процессе: JSON-строки stdout → сигналы."""
    file_done = pyqtSignal(str, str)      # имя, статус (или "working")
    scan_seen = pyqtSignal(int)           # {"scan": n} — обход дерева
    counted = pyqtSignal(dict)            # {"count": этап, "done":…}
    run_done = pyqtSignal(dict)           # {"result":…, "paused":…}
    stalled = pyqtSignal(str)             # нет данных _STALL_S — имя файла
    journal_named = pyqtSignal(str)       # реальный путь журнала процесса

    def __init__(self, src_root: str, dst_root: str, journal: str,
                 mark: str = "", popen=None, cwd=None, parent=None,
                 flags=()) -> None:
        super().__init__(parent)
        self._popen = popen or subprocess.Popen
        self._args = [sys.executable, "-m", "core.card_rescue",
                      src_root, dst_root, "--journal", journal,
                      "--mark", mark, *flags]
        self._cwd = cwd
        self._proc = None
        self._stop = False

    def _kill_proc(self) -> None:
        proc = self._proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
            proc.wait(timeout=1)   # SIGTERM успевает сбросить журнал
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                pass

    def run(self) -> None:
        import select
        proc = self._popen(self._args, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL,
                           cwd=self._cwd)
        self._proc = proc
        if self._stop:                # stop() успел раньше запуска —
            self._kill_proc()         # ребёнка всё равно убиваем
            return
        last_ts = time.monotonic()
        cur = [""]
        buf = b""
        # Бинарное чтение + свой разбор строк: readahead TextIOWrapper'а
        # прятал уже пришедшие сообщения от poll() — сторож приписывал
        # зависание не тому файлу (и счётчик зависаний шёл мимо).
        fd = proc.stdout.fileno()
        try:
            os.set_blocking(fd, False)
        except OSError:
            pass
        # poll(), а не select(): fd выше 1024 у select() недоступен
        # (ValueError: filedescriptor out of range).
        poller = select.poll()
        poller.register(fd, select.POLLIN | select.POLLHUP)

        def _feed(raw: bytes) -> bool:
            """Разобранная строка; True — пришёл итог (завершение)."""
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except ValueError:
                return False
            if "result" in msg:
                self.run_done.emit(msg)
                return True
            if "journal" in msg:
                # Процесс увёл журнал на «…-N» — чужой файл на месте
                # имени по умолчанию не трогаем ни при стороже, ни в отчёте.
                self.journal_named.emit(msg["journal"])
            elif "scan" in msg:
                # Обход дерева — тоже работа: строка уже сбросила
                # сторож (last_ts), сюда попадаем для метки.
                self.scan_seen.emit(int(msg["scan"]))
            elif "count" in msg:
                self.counted.emit(msg)
            elif "working" in msg:
                cur[0] = msg["working"]
                self.file_done.emit(cur[0], "working")
            elif "file" in msg:
                cur[0] = msg["file"]
                self.file_done.emit(cur[0], msg.get("status", ""))
            return False

        def _drain() -> bool:
            """Все готовые строки буфера → разбор. True — итог пришёл."""
            nonlocal buf
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                if _feed(raw):
                    return True
            return False

        def _read_all() -> None:
            """Дочитать трубу до EOF, ограниченно (~1 с): итог мог лечь
            в буфер ядра между последним read и reap'ом процесса."""
            nonlocal buf
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                try:
                    chunk = os.read(fd, 65536)
                except BlockingIOError:
                    poller.poll(100)
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                buf += chunk

        while not self._stop:
            ready = bool(poller.poll(500))
            if ready:
                try:
                    chunk = os.read(fd, 65536)
                except (BlockingIOError, OSError):
                    chunk = b""
                if chunk:
                    buf += chunk
                    last_ts = time.monotonic()
            # Все готовые строки — сразу, независимо от poll().
            if _drain():
                return
            if proc.poll() is not None:
                # Процесс умер, но итог мог лечь в трубу между
                # последним read и reap'ом — дочитываем до EOF, иначе
                # «complete» потерялся бы в пользу ложного «hung».
                # POLLHUP держит ready=True, поэтому выход проверяем
                # безусловно — иначе цикл крутился бы вечно.
                _read_all()
                if _drain() or (buf.strip() and _feed(buf)):
                    return
                break
            if not ready and time.monotonic() - last_ts > _STALL_S:
                self._kill_proc()   # иначе старый процесс пишет журнал
                self.stalled.emit(cur[0])
                return          # мастер решит: пауза + перезапуск
        # Процесс умер без итоговой строки
        self.run_done.emit({"result": "hung", "paused": True})

    def stop(self) -> None:
        self._stop = True
        self._kill_proc()


class _IntroStep(WizardStep):
    title = _("Подготовка")

    def __init__(self, name: str, parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.addWidget(risk_box(
            _("Перед спасением"),
            [_("Если карту читает камера или телефон с кабелем — "
               "попробуйте скопировать снимки им: так быстрее и надёжнее."),
             _("Карта подключится только для чтения. Сама программа "
               "на неё ничего не пишет — ни проверки, ни лечение."),
             _("Каждый файл читается с карты дважды и сверяется: "
               "больная карта может отдать испорченные данные без ошибок.")],
            tone="info"))
        lbl = QLabel(_("Спасаем: {name}").format(name=name))
        lbl.setWordWrap(True)
        lay.addWidget(lbl)
        lay.addStretch(1)


class _PrepStep(WizardStep):
    """Подключение ro + выбор папки назначения."""
    title = _("Подключение и папка")

    def __init__(self, device: str, p: dict, parent=None) -> None:
        super().__init__(parent)
        self._device, self._p = device, p
        self.src_root = ""
        self.src_roots: list = []        # [(partition, mountpoint), …]
        self.dst_root: Optional[Path] = None
        self.fstype = ""
        self.skipped_fs: list = []       # разделы, обойдённые из-за ФС
        self._prepared = False
        self.needs_image = False
        self.image_reason = ""           # почему отчёт шлёт к образу
        self._worker: Optional[CallWorker] = None
        self._usage_worker: Optional[CallWorker] = None
        self._usage_seq = 0
        # Прокрутка: на небольшом экране и на языках с длинными словами
        # пояснения к режимам иначе обрезаются.
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        area.setWidget(body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)
        lay = QVBoxLayout(body)
        self._status = QLabel("")
        self._status.setWordWrap(True)
        lay.addWidget(self._status)
        self._btn_prepare = QPushButton(_("Подключить карту только для чтения"))
        self._btn_prepare.clicked.connect(self._prepare)
        lay.addWidget(self._btn_prepare)
        self._btn_dst = QPushButton(_("Выбрать папку для файлов…"))
        self._btn_dst.clicked.connect(self._pick_dst)
        lay.addWidget(self._btn_dst)
        self._dst_lbl = QLabel("")
        self._dst_lbl.setWordWrap(True)
        lay.addWidget(self._dst_lbl)
        self._add_modes(lay)
        lay.addStretch(1)

    # -- режим чтения ----------------------------------------------------
    def _add_modes(self, lay) -> None:
        normal = QLabel(_(
            "Обычный режим: каждый файл читается с карты дважды порциями "
            "по 1 МБ, а если чтения разошлись — в третий раз. Файл с "
            "нечитаемым местом пропускается. Начинайте с него: он быстрее "
            "и меньше нагружает карту."))
        normal.setWordWrap(True)
        lay.addWidget(normal)
        self.gentle = QGroupBox(_(
            "Щадящий режим — если обычный спас не всё (медленнее)"))
        self.gentle.setCheckable(True)
        self.gentle.setChecked(False)
        box = QVBoxLayout(self.gentle)
        self._modes = []
        for flag, name, hint in (
            ("--small", _("Мелкие порции (32 КБ)"),
             _("Когда ридер зависает или отключается. Помогает, если он "
               "сбивается на больших порциях.")),
            ("--more-reads", _("Больше повторов (до 6)"),
             _("Когда в отчёте «повреждено — чтения разошлись». Файл "
               "сверяется по кускам: кусок принят, если два чтения "
               "совпали. Сильнее нагружает карту.")),
            ("--keep-partial", _("Сохранять читаемую часть файла"),
             _("Когда файл не читается. Пустые места заполняются нулями, "
               "файл отмечается как неполный. Из RAW часто удаётся "
               "достать превью.")),
        ):
            cb = QCheckBox(name)
            cb.setChecked(True)
            cb.setAccessibleDescription(hint)
            lbl = QLabel(hint)
            lbl.setWordWrap(True)
            lbl.setIndent(24)
            box.addWidget(cb)
            box.addWidget(lbl)
            self._modes.append((flag, cb))
        lay.addWidget(self.gentle)

    def read_flags(self) -> list:
        """Ключи процесса копирования; обычный режим — пусто."""
        if not self.gentle.isChecked():
            return []
        return [flag for flag, cb in self._modes if cb.isChecked()]

    # -- подключение ro --------------------------------------------------
    def _prepare(self) -> None:
        self._btn_prepare.setEnabled(False)
        self._status.setText(_("Подключаю карту только для чтения…"))
        # lsblk/udisksctl/udevadm на больном ридере могут висеть десятки
        # секунд — только в рабочем потоке, не в GUI.
        self._worker = CallWorker(self._do_prepare, parent=self)
        self._worker.done.connect(self._prepare_done)
        # done приходит до isRunning()==False — навигацию обновляем и по
        # finished, иначе «Далее» изредка оставалась бы выключенной.
        self._worker.finished.connect(self.changed.emit)
        self._worker.start()
        self.changed.emit()             # «Далее» закрыта на время подготовки

    def _do_prepare(self) -> dict:
        """Блокирующая часть — в потоке CallWorker."""
        parts = self._p["list_parts"](self._device) or []
        if not parts:
            # Карта без таблицы разделов: ФС прямо на устройстве.
            fs = self._p["fstype_raw"](self._device)
            if fs.lower() in _SUPPORTED_FS:
                parts = [self._device]
        if not parts:
            return {"kind": "none"}
        roots, skipped = [], []
        for part in parts:
            # Тип ФС — ДО монтирования и обязательно известный: даже
            # «ro» журналируемая ФС (ext4…) пишет в свой журнал при
            # подключении, а неопознанное может оказаться ею же.
            raw = (self._p["fstype_raw"](part) or "").lower()
            if raw not in _SUPPORTED_FS:
                skipped.append(raw or "?")     # этот раздел — только образ
                continue
            for e in (self._p["mounts"](part) or []):
                if not self._p["unmount"](e.device):
                    return {"kind": "err", "err": _(
                        "раздел занят — закройте файлы с карты "
                        "и попробуйте снова")}
            err = self._p["mount_ro"](part)
            if err:
                return {"kind": "err", "err": err}
            if not self._p["is_ro"](part):
                self._p["unmount"](part)   # карту rw не оставляем
                return {"kind": "rw"}
            mps = _ro_mps(
                part, lambda p: _detail_mounts(self._p, p))
            if mps:
                roots.append((part, mps[0]))
        if not roots:
            if skipped:
                return {"kind": "unsupported", "fs": skipped[0]}
            return {"kind": "rw"}      # ro-точки не получилось
        return {"kind": "ok", "roots": roots, "skipped": skipped}

    def _prepare_done(self, res) -> None:
        if isinstance(res, Exception):
            res = {"kind": "err", "err": str(res)}
        # Результат новой попытки заменяет прошлый: удачный повтор
        # снимает путь к образу, иначе «Далее» шлёт в отчёт при
        # подключённой карте.
        self.needs_image = False
        self.image_reason = ""
        kind = res["kind"]
        if kind == "none":
            self._status.setText(
                _("На карте не нашлось разделов — забирать файлы неоткуда. "
                  "Попробуйте снять образ."))
            self.needs_image = True
            self.image_reason = _(
                "На карте не нашлось разделов — забирать файлы "
                "неоткуда, спасать нужно через образ.")
        elif kind == "err":
            self._status.setText(
                _("Не удалось подключить раздел только для чтения: {e}. "
                  "Можно попробовать снова или снять образ — кнопка "
                  "«Далее».").format(e=res["err"]))
            self.needs_image = True
            self.image_reason = _(
                "Раздел карты не подключился для чтения — спасать "
                "нужно через образ.")
        elif kind == "rw":
            self._status.setText(
                _("Раздел подключился с записью — копирование "
                  "не начинаю. Отключите карту и попробуйте снова "
                  "или снимите образ — кнопка «Далее»."))
            self.needs_image = True
            self.image_reason = _(
                "Раздел подключился только с записью — спасать нужно "
                "через образ.")
        elif kind == "unsupported":
            self.fstype = res["fs"]
            self._status.setText(
                _("Файловая система «{fs}» файлами не открывается "
                  "безопасно — дальше только через образ.")
                .format(fs=self.fstype or "?"))
            self.needs_image = True
            self.image_reason = _(
                "Файловая система карты файлами не открылась — "
                "спасать нужно через образ.")
        else:                                    # ok
            self.src_roots = res["roots"]
            self.src_root = self.src_roots[0][1]
            self.skipped_fs = list(res["skipped"])
            # Папку могли выбрать до подключения — перепроверяем,
            # что она не лежит ни на одном из разделов карты.
            if self.dst_root is not None:
                for _part, mp in res["roots"]:
                    try:
                        on_card = os.path.commonpath(
                            [os.path.realpath(self.dst_root),
                             os.path.realpath(mp)]
                        ) == os.path.realpath(mp)
                    except ValueError:
                        continue
                    if on_card:
                        self.dst_root = None
                        self._dst_lbl.setText(
                            _("Папка на той же карте — выберите место "
                              "на другом диске."))
                        break
            self._prepared = True
            text = _("Карта подключена только для чтения: {mp}") \
                .format(mp=self.src_root)
            if res["skipped"]:
                text += "\n" + _(
                    "Разделы с непонятной файловой системой пропущены "
                    "({fs}) — их спасают через образ.") \
                    .format(fs=", ".join(res["skipped"]))
            self._status.setText(text)
        logger.info("card-rescue prepare %s: kind=%s roots=%d skipped=%s",
                    self._device, kind, len(res.get("roots") or []),
                    res.get("skipped") or res.get("fs") or res.get("err")
                    or "")
        self._btn_prepare.setEnabled(not self._prepared)
        self.changed.emit()

    # -- папка назначения -------------------------------------------------
    def _pick_dst(self) -> None:
        path = self._p["pick_dir"](self)
        if not path:
            return
        dst = Path(path)
        roots = [mp for _p, mp in self.src_roots] or \
            ([self.src_root] if self.src_root else [])
        for mp in roots:
            try:
                same = os.path.commonpath(
                    [os.path.realpath(dst), os.path.realpath(mp)]
                ) == os.path.realpath(mp)
            except ValueError:
                continue                   # разные диски
            if same:
                self._dst_lbl.setText(
                    _("Папка на той же карте — выберите место "
                      "на другом диске."))
                return
        # Назначение на ДРУГОМ разделе той же карты (пропущенный,
        # смонтированный не нами) — тоже запрет: иначе спасение
        # пишет на саму карту.
        block = self._p["block_of"](dst)
        if block and _disk_of(block) == _disk_of(self._device):
            self._dst_lbl.setText(
                _("Папка на той же карте — выберите место "
                  "на другом диске."))
            return
        if not os.access(dst, os.W_OK | os.X_OK):
            self._dst_lbl.setText(
                _("В эту папку нельзя писать — выберите другую."))
            return
        self.dst_root = dst
        self._dst_lbl.setText(str(dst))
        self.changed.emit()
        # Свободное место спрашиваем в фоне: statfs на зависшей карте
        # в GUI-потоке повесил бы окно, и сторож это не ловит.
        self._usage_seq += 1
        seq = self._usage_seq
        w = CallWorker(lambda d=dst: self._probe_usage(d), parent=self)
        w.done.connect(lambda res, s=seq: self._usage_done(res, s))
        self._usage_worker = w
        w.start()

    def _probe_usage(self, dst: Path):
        import shutil
        free = shutil.disk_usage(dst).free
        used = shutil.disk_usage(self.src_root).used \
            if self.src_root else 0
        return free, used

    def _usage_done(self, res, seq: int) -> None:
        if seq != self._usage_seq or \
                getattr(self._wizard, "_cancelled", False):
            return                         # выбрали другую папку / закрыли
        if not isinstance(res, tuple):
            return                         # statfs не ответил — без цифр
        free, used = res
        if used and free < used:
            self._dst_lbl.setText(
                str(self.dst_root) + "\n" + _(
                    "Внимание: свободно {free}, на карте занято "
                    "~{used} — места может не хватить.").format(
                    free=_fmt_bytes(free), used=_fmt_bytes(used)))

    def can_continue(self) -> bool:
        # Пока идёт (повторная) подготовка, «Далее» закрыта: иначе можно
        # уйти в отчёт и завершить мастер с живым потоком на устройстве.
        if self._worker is not None and self._worker.isRunning():
            return False
        return bool((self._prepared and self.dst_root) or self.needs_image)

    def on_next(self) -> bool:
        if self.needs_image:
            self._wizard.go_to(3)        # сразу к отчёту «через образ»
            return False
        return True

    def can_go_back(self) -> bool:
        return self._btn_prepare.isEnabled()


class _RunStep(WizardStep):
    """Копирование с паузой при обрыве ридера.

    Разделов на карте может быть несколько — каждый спасается в свою
    подпапку ``dst/<имя раздела>`` со своим журналом.
    """
    title = _("Копирование")

    def __init__(self, device: str, p: dict, parent=None) -> None:
        super().__init__(parent)
        self._device, self._p = device, p
        self._worker: Optional[_CopyWorker] = None
        self._resume_worker: Optional[CallWorker] = None
        self._paused = False
        self.results: list = []            # [(journal_path, msg), …]
        self._roots: list = []             # [(part, mountpoint), …]
        self._src_idx = 0
        self._hangs_before: dict = {}      # снимок hangs до старта воркера
        self._multipart = False            # разложены ли корни по partN
        self._missing: set = set()         # номера разделов, не вернувшихся
        self._all_nums: set = set()        # все виденные номера разделов
        self._done_nums: set = set()       # номера завершённых разделов
        self._mark_worker: Optional[CallWorker] = None
        self._check_worker: Optional[CallWorker] = None
        self._starting = False             # фоновая проверка монтирования
        self._tried: set = set()           # разделы, уже начатые в этот раз
        self._expected_mark = ""           # метку читаем в фоне (udevadm виснет)
        lay = QVBoxLayout(self)
        self._bar = QProgressBar()
        self._bar.setRange(0, 0)
        lay.addWidget(self._bar)
        self._phase = "copy"
        self._count_lbl = QLabel("")
        self._count_lbl.setWordWrap(True)
        lay.addWidget(self._count_lbl)
        self._lbl = QLabel("")
        self._lbl.setWordWrap(True)
        lay.addWidget(self._lbl)
        self._btn_resume = QPushButton(_("Продолжить — карта вставлена"))
        self._btn_resume.hide()
        self._btn_resume.clicked.connect(self._resume)
        lay.addWidget(self._btn_resume)
        lay.addStretch(1)

    def restart(self) -> None:
        """Забыть итог прошлого прохода: спасение пойдёт ещё раз."""
        self._worker = None
        self._paused = False
        self.results = []
        self._roots, self._src_idx = [], 0
        for nums in (self._missing, self._all_nums, self._done_nums,
                     self._tried):
            nums.clear()

    @property
    def result(self) -> Optional[dict]:
        return self.results[-1][1] if self.results else None

    def on_enter(self) -> None:
        wiz = self._wizard
        prep = getattr(wiz, "_prep_step", None)
        if prep is None or self._worker is not None:
            return
        # Переподготовка после возврата (смена монтирования, перетык):
        # очередь строим заново — завершённые разделы не берём,
        # незавершённые пропавшие отмечаем в _missing (отчёт не скажет
        # «всё спасено»), индекс — с нуля: иначе устаревший _src_idx
        # падал бы за концом нового списка.
        now_nums = {_part_num(p) for p, _mp in prep.src_roots}
        self._missing |= (self._all_nums - now_nums) - self._done_nums
        self._all_nums |= now_nums
        self._roots = [(p, mp) for p, mp in prep.src_roots
                       if _part_num(p) not in self._done_nums]
        self._src_idx = 0
        self._multipart = self._multipart or len(self._roots) > 1
        self._dst = prep.dst_root
        if not self._roots:
            # Копировать нечего: все разделы завершены или ушли.
            self._lbl.setText(_("Копирование завершено."))
            self._wizard.go_to(3)
            return
        if self._expected_mark:
            self._start_worker()
            return
        self._lbl.setText(_("Читаю метку карты…"))
        self._mark_worker = CallWorker(
            lambda: self._p["media_mark"](self._device) or "", parent=self)
        self._mark_worker.done.connect(self._mark_done)
        self._mark_worker.start()

    def _mark_done(self, res) -> None:
        # Мастер уже закрыт — поздний ответ потока копию не запускает.
        if getattr(self._wizard, "_cancelled", False):
            return
        self._expected_mark = res if isinstance(res, str) else ""
        self._start_worker()

    def _start_worker(self) -> None:
        part, src = self._roots[self._src_idx]
        # Путь назначения не логируем: имена папок пользователя —
        # приватные данные, в общий лог им не место.
        logger.info("card-rescue copy start: dev=%s part=%s",
                    self._device, part)
        # Перепроверка точки и ro перед копией: ридер могли переткнуть
        # после подготовки — desktop перемонтировал карту на запись на
        # том же пути или точку заняла другая карта. Проверка зовёт
        # внешние команды с таймаутами — в фоне, иначе мёртвый ридер
        # морозил бы окно до старта воркера и его сторожа.
        self._starting = True
        self._check_worker = CallWorker(
            lambda: _detail_mounts(self._p, part), parent=self)
        self._check_worker.done.connect(
            lambda res: self._mount_check_done(part, src, res))
        self._check_worker.start()

    def _mount_check_done(self, part: str, src: str, res) -> None:
        self._starting = False
        self._check_worker = None
        # Мастер уже закрыт — поздний ответ потока копию не запускает.
        if getattr(self._wizard, "_cancelled", False):
            return
        # ro именно ВЫБРАННОЙ точки: вторая rw-точка той же карты не
        # должна проходить проверкой «где-то есть ro».
        entries = res if isinstance(res, list) else []
        ro_at_src = any(
            e.mountpoint == src and
            "ro" in (getattr(e, "options", "") or "").split(",")
            for e in entries)
        if not ro_at_src:
            self._paused = True
            self._worker = None
            prep = getattr(self._wizard, "_prep_step", None)
            if prep is not None:
                # Монтирование сменилось — подготовка протухла:
                # возвращаем кнопку, иначе «Далее» крутил бы ту же
                # неудачную проверку без способа перемонтировать.
                prep._prepared = False
                prep._btn_prepare.setEnabled(True)
            self._lbl.setText(
                _("Карту перемонтировали — подготовьте её заново "
                  "только для чтения."))
            self._wizard.go_to(1)
            return
        dst = Path(self._dst)
        if self._multipart:                  # несколько разделов
            dst = dst / _part_dirname(part)
            try:
                # «partN»-симлинк уводит запись за пределы выбранной
                # папки (вплоть до самой карты) — проверяем и ссылку,
                # и resolved-путь; файл на месте каталога — то же самое.
                if dst.is_symlink():
                    raise OSError("partition dir is a symlink")
                dst.mkdir(parents=True, exist_ok=True)
                if not dst.resolve().is_relative_to(
                        Path(self._dst).resolve()):
                    raise OSError("partition dir escapes destination")
            except OSError:
                self._paused = True
                # Завершённый воркер предыдущего раздела — ссылка
                # мёртвая, очищаем: иначе повторный вход в шаг
                # считал бы копирование запущенным и висел.
                self._worker = None
                self._lbl.setText(
                    _("Папку раздела «{d}» создать нельзя — она занята "
                      "файлом или ссылкой. Выберите другую папку "
                      "назначения.").format(d=dst))
                self._wizard.go_to(1)      # перевыбор назначения
                return
        self._journal = str(dst / "rescue-journal.json")
        self._capture_hangs_base()
        # Щадящий режим берётся и за файлы, отложенные прошлым запуском;
        # продолжение после паузы уже испробованные не повторяет.
        prep = getattr(self._wizard, "_prep_step", None)
        flags = prep.read_flags() if prep is not None else []
        num = _part_num(part)
        if flags and num not in self._tried:
            flags.append("--again")
        self._tried.add(num)
        logger.info("card-rescue mode: %s", " ".join(flags) or "normal")
        self._worker = _CopyWorker(
            src, str(dst), self._journal, mark=self._expected_mark,
            popen=self._p.get("popen"),
            cwd=self._p.get("cwd"), parent=self, flags=flags)
        self._worker.file_done.connect(self._on_file)
        self._worker.scan_seen.connect(self._on_scan)
        self._worker.counted.connect(self._on_count)
        self._phase = "copy"
        self._bar.setRange(0, 0)          # до подсчёта файлов доля неизвестна
        self._count_lbl.clear()
        self._worker.run_done.connect(self._on_finished)
        self._worker.stalled.connect(self._on_stalled)
        self._worker.journal_named.connect(self._journal_announced)
        self._worker.start()
        if self._multipart:
            self._lbl.setText(_("Копирую раздел {part}…").format(
                part=Path(part).name))
        else:
            self._lbl.setText(_("Копирую файлы…"))

    def _capture_hangs_base(self) -> None:
        """Снимок ``hangs`` до старта воркера — база для ``_on_stalled``."""
        try:
            jfiles, _m = card_rescue.load_journal(Path(self._journal))
            self._hangs_before = {
                n: e.get("hangs", 0) for n, e in jfiles.items()}
        except OSError:
            self._hangs_before = {}

    def _journal_announced(self, p: str) -> None:
        # Процесс объявил реальный путь журнала: при занятом имени по
        # умолчанию он берёт «rescue-journal-N.json» — базу hangs
        # переснимаем с него, иначе каждый запуск считал бы зависы
        # с нуля и лимит ретраев никогда не наступал.
        self._journal = p
        self._capture_hangs_base()

    def _status_text(self, status: str) -> str:
        return {
            "working": {"verify": _("сверяется"),
                        "mend": _("дочитывается")}.get(
                            self._phase, _("копируется")),
            "unverified": _("скопирован, ждёт сверки"),
            "copied": _("спасён"),
            "damaged": _("повреждён"),
            "failed": _("не читается"),
            "hung": _("ридер завис"),
            "paused": _("пауза"),
        }.get(status, status)

    def _on_file(self, name: str, status: str) -> None:
        self._lbl.setText(_("Файл {name}: {status}").format(
            name=name, status=self._status_text(status)))

    def _on_count(self, msg: dict) -> None:
        """Счётчик файлов: копирование — первая половина полосы, сверка —
        вторая; щадящее дочитывание — отдельная полоса с нуля."""
        self._phase, done = msg["count"], msg["done"]
        total, lost = msg["total"], msg.get("lost", 0)
        if self._phase == "copy":
            text = _("Скопировано файлов: {done} из {total}").format(
                done=done - lost, total=total)
            if lost:
                text += " · " + _("не скопировано: {n}").format(n=lost)
        elif self._phase == "verify":
            text = _("Копирование закончено, идёт сверка с картой: "
                     "{done} из {total}").format(done=done, total=total)
        else:
            text = _("Дочитываю повреждённые файлы: {done} из {total}"
                     ).format(done=done, total=total)
        if len(self._roots) > 1:
            text = _("Раздел {n} из {total}").format(
                n=self._src_idx + 1, total=len(self._roots)) + " · " + text
        self._count_lbl.setText(text)
        part = 1000 * done // max(total, 1)
        if self._phase != "mend":
            part = part // 2 + (500 if self._phase == "verify" else 0)
        self._bar.setRange(0, 1000)
        self._bar.setValue(part)

    def _on_scan(self, n: int) -> None:
        # Обход дерева на больной карте может идти минутами — показываем,
        # что процесс жив (строки scan кормят и сторож воркера).
        self._lbl.setText(
            _("Ищу файлы на карте… ({n})").format(n=n))

    def _on_stalled(self, name: str) -> None:
        # Процесс убит сторожем: если он не успел сбросить журнал,
        # пишем hung сами — иначе продолжение возьмёт этот же файл
        # и зависнет снова, а защита «два зависа → образ» не сработает.
        if name:
            base = self._hangs_before.get(name, 0)
            jpath = Path(self._journal)
            try:
                files, meta = card_rescue.load_journal(jpath)
                entry = files.setdefault(name, {})
                if entry.get("hangs", 0) <= base:
                    entry["status"] = "hung"
                    entry["hangs"] = base + 1
                    entry.setdefault("size", 0)
                    # Пишем только в наш журнал: чужой файл с этим
                    # именем не затираем.
                    if not jpath.exists() or card_rescue._journal_kind(
                            json.loads(jpath.read_text(
                                encoding="utf-8"))) is not None:
                        card_rescue.save_journal(jpath, files, meta)
            except (OSError, ValueError):
                pass
        self._paused = True
        self._lbl.setText(
            _("Ридер перестал отвечать на файле «{name}». Вытащите ридер "
              "и вставьте снова (можно в другой порт), затем "
              "«Продолжить».").format(name=name or "…"))
        self._btn_resume.show()

    def _resume(self) -> None:
        """Продолжение только на той же карте (метка файловой системы).

        Имя устройства после переподключения обычно меняется — карту
        находим по её метке, а не по старому ``/dev/sdX``. Поиск и
        перемонтирование идут в потоке (udevadm/udisksctl висят на
        больном ридере).
        """
        self._btn_resume.hide()
        self._lbl.setText(_("Ищу карту и подключаю её только "
                          "для чтения…"))
        self._resume_worker = CallWorker(self._do_resume, parent=self)
        self._resume_worker.done.connect(self._resume_done)
        self._resume_worker.start()

    def _do_resume(self) -> dict:
        # Остановка старого воркера и udevadm/udisksctl — только в этом
        # потоке: terminate()+wait() на больном ридере висели бы в GUI.
        if self._worker is not None:
            try:
                self._worker.run_done.disconnect()
            except TypeError:
                pass
            self._worker.stop()
            self._worker.wait(2000)
            self._worker = None
        dev = ""
        if self._expected_mark:
            dev = self._p["find_device"](self._expected_mark) or ""
        if not dev and self._p["media_mark"](self._device):
            dev = self._device
        if not dev:
            return {"kind": "unknown"}
        # Метку сверяем всегда, а не только при смене пути: на старом
        # /dev/sdX могла оказаться чужая карта — копия бы пополнила
        # журнал чужими файлами.
        mark = self._p["media_mark"](dev) or ""
        if not mark:
            # Устройство нашлось, но метка уже не читается — чужая ли
            # это карта, не проверить: ветка «не опознана», а не
            # доверенное продолжение с чужим журналом.
            return {"kind": "unknown"}
        if self._expected_mark and mark != self._expected_mark:
            return {"kind": "other_card"}
        # Переподключаем ro: вынутый и вставленный ридер монтирует
        # система заново — и, скорее всего, с записью.
        roots = []
        for part in self._parts_of(dev):
            # Монтируем только точно опознанную родную ФС — см. выше
            # про журналируемые ФС при «ro»-подключении.
            raw = (self._p["fstype_raw"](part) or "").lower()
            if raw not in _SUPPORTED_FS:
                continue
            if not self._p["is_ro"](part):
                # Раздел может быть вовсе не подключён (перетык без
                # автомонтирования) — unmount тогда падает зря.
                if self._p["mounts"](part) and \
                        not self._p["unmount"](part):
                    return {"kind": "err", "err": _(
                        "раздел занят — закройте файлы с карты "
                        "и попробуйте снова")}
                err = self._p["mount_ro"](part)
                if err:
                    return {"kind": "err", "err": err}
                if not self._p["is_ro"](part):
                    self._p["unmount"](part)
                    return {"kind": "rw"}
            mps = _ro_mps(
                part, lambda p: _detail_mounts(self._p, p))
            if mps:
                roots.append((part, mps[0]))
        if not roots:
            return {"kind": "no_roots"}
        return {"kind": "ok", "dev": dev, "roots": roots}

    def _parts_of(self, dev: str) -> list:
        """Разделы карты; без таблицы — само устройство при родной ФС."""
        parts = self._p["list_parts"](dev) or []
        if not parts:
            fs = self._p["fstype_raw"](dev)
            if fs.lower() in _SUPPORTED_FS:
                parts = [dev]
        return parts

    def _resume_done(self, res) -> None:
        if getattr(self._wizard, "_cancelled", False):
            return
        if isinstance(res, Exception):
            res = {"kind": "err", "err": str(res)}
        kind = res["kind"]
        logger.info("card-rescue resume: dev=%s kind=%s roots=%d",
                    self._device, kind, len(res.get("roots") or []))
        if kind == "unknown":
            if not _confirm_q(
                    self, _("Карта не опознана"),
                    _("Метку карты прочитать не удалось. Если вставлена "
                      "та же карта — продолжить? На чужой карте "
                      "одноимённые файлы получат лишние копии.")):
                self._paused = True
                self._btn_resume.show()
                return
            # Сбор точек ro — lsblk/udisksctl — тоже в фоне.
            self._lbl.setText(_("Подключаю разделы только для чтения…"))
            self._resume_worker = CallWorker(
                self._resume_unknown_roots, parent=self)
            self._resume_worker.done.connect(self._resume_done)
            self._resume_worker.start()
            return
        if kind == "other_card":
            self._paused = True
            self._lbl.setText(
                _("Это другая карта — продолжать на ней нельзя. "
                  "Вставьте ту же карту."))
            self._btn_resume.show()
            return
        if kind in ("err", "rw"):
            self._paused = True
            self._btn_resume.show()
            if kind == "rw":
                self._lbl.setText(
                    _("Раздел подключился с записью — копирование "
                      "не начинаю. Отключите карту и попробуйте снова."))
            else:
                self._lbl.setText(
                    _("Не удалось подключить карту только для "
                      "чтения: {e}").format(e=res["err"]))
            return
        if kind == "no_roots":
            self._paused = True
            self._btn_resume.show()
            self._lbl.setText(
                _("Разделы карты не подключились — вытащите ридер и "
                  "вставьте снова."))
            return
        dev = res["dev"]
        if dev != self._device:
            self._device = dev
            self._wizard._prep_step._device = dev
            # Карта вернулась под новым именем — гейт «спасение идёт»
            # держим и по новому пути.
            self._wizard._add_busy(dev)
        if res.get("untrusted"):
            # Пользователь подтвердил неопознанную карту — старую метку
            # процессу не отдаём: журнал тогда перепроверит содержимое
            # каждой «спасённой» записи, а не доверчиво пропустит её.
            self._expected_mark = ""
        # Разделы идентифицируем номером: пропавший недоделанный
        # считаем пропущенным — «Всё спасено» с ним объявлять нельзя.
        orig = self._all_nums | {
            _part_num(p) for p, _mp in self._roots}
        new_nums = {_part_num(p) for p, _mp in res["roots"]}
        self._missing = (self._missing | (orig - self._done_nums)) \
            - new_nums
        # Очередь — по номерам, а не по индексу: завершённые разделы
        # из списка убираем, прерванный оказывается первым.
        self._roots = [r for r in res["roots"]
                       if _part_num(r[0]) not in self._done_nums]
        self._wizard._prep_step.src_roots = list(self._roots)
        self._paused = False
        if not self._roots:
            # Доделывать нечего: все вернувшиеся разделы уже спасены.
            self._lbl.setText(_("Копирование завершено."))
            self._wizard.go_to(3)
            return
        self._src_idx = 0
        self._start_worker()

    def _resume_unknown_roots(self) -> dict:
        # Метку не прочитали — по старому имени карта может не
        # значиться: перетык даёт новый /dev/sdX. Пользователь
        # подтвердил «та же карта», журнал недоверенный — чужая
        # карта лишних перезаписей не получит, только свои копии.
        cands = [self._device] + [
            d for d in (self._p["removables"]() or [])
            if d != self._device]
        dev, roots = "", []
        for cand in cands:
            roots = self._do_resume_roots(cand)
            if roots:
                dev = cand
                break
        return {"kind": "ok" if roots else "no_roots",
                "untrusted": True,           # метку карты не прочитали
                "dev": dev or self._device, "roots": roots}

    def _do_resume_roots(self, device: str) -> list:
        """Только сбор точек ro (быстрый путь для «карта не опознана»)."""
        roots = []
        for part in self._parts_of(device):
            raw = (self._p["fstype_raw"](part) or "").lower()
            if raw not in _SUPPORTED_FS:
                continue                     # чужую ФС не монтируем
            if not self._p["is_ro"](part):
                if self._p["mounts"](part) and \
                        not self._p["unmount"](part):
                    continue                 # занят — не берём
                if self._p["mount_ro"](part):
                    continue                 # ro не получился — не берём
                if not self._p["is_ro"](part):
                    continue                 # rw-точку не спасаем
            mps = _ro_mps(
                part, lambda p: _detail_mounts(self._p, p))
            if mps:
                roots.append((part, mps[0]))
        return roots

    def _on_finished(self, msg: dict) -> None:
        if getattr(self._wizard, "_cancelled", False):
            return
        if msg.get("paused"):
            logger.info("card-rescue paused: dev=%s part=%s "
                        "(%s)", self._device,
                        self._roots[self._src_idx][0]
                        if self._src_idx < len(self._roots) else "?",
                        msg.get("result", "paused"))
            self._paused = True
            self._lbl.setText(
                _("Ридер отключился. Верните карту и нажмите "
                  "«Продолжить»."))
            self._btn_resume.show()
            return
        # Процесс мог увести журнал рядом (чужой файл на месте имени) —
        # берём путь, который он реально использовал.
        self._journal = msg.get("journal") or self._journal
        self.results.append((self._journal, msg))
        logger.info("card-rescue done: dev=%s result=%s journal_ok=%s",
                    self._device, msg.get("result"),
                    msg.get("journal_ok"))
        if msg.get("result") == "wrong_card":
            # Подменённая карта — не «раздел обработан»: дальше каждый
            # раздел ответит тем же, разделы не засчитываем.
            self._lbl.setText(_("Копирование остановлено."))
            self._wizard.go_to(3)
            return
        if self._src_idx < len(self._roots):
            self._done_nums.add(
                _part_num(self._roots[self._src_idx][0]))
        self._src_idx += 1
        if self._src_idx < len(self._roots):
            self._start_worker()             # следующий раздел
            return
        self._lbl.setText(_("Копирование завершено."))
        self._wizard.go_to(3)

    def can_continue(self) -> bool:
        return False          # переход только по завершении

    def can_go_back(self) -> bool:
        return False


class _ReportStep(WizardStep):
    title = _("Отчёт")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lbl = QLabel("")
        self._lbl.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.addWidget(self._lbl)
        self._advice = QLabel(
            _("Не форматируйте карту, пока не просмотрели спасённые "
              "снимки: «повреждён» значит — файл прочитался, но два чтения "
              "разошлись; нечитаемые места программа не вернёт. "
              "Для съёмки эту карту больше не берите — повторите её "
              "проверку в другом ридере или порту: если ошибки останутся, "
              "носитель заменяют."))
        self._advice.setWordWrap(True)
        lay.addWidget(self._advice)
        self.retry = QPushButton(_("Повторить в щадящем режиме"))
        self.retry.setToolTip(_(
            "Повтор займётся только повреждёнными и неспасёнными файлами."))
        self.retry.hide()
        self.retry.clicked.connect(lambda: self._wizard.retry_gentle())
        lay.addWidget(self.retry)
        self.open_image = QPushButton(_("Снять образ карты (остались "
                                        "неспасённые файлы)"))
        self.open_image.hide()
        lay.addWidget(self.open_image)
        self.open_extract = QPushButton(_(
            "Достать файлы из образа (образ уже снят)"))
        self.open_extract.hide()
        lay.addWidget(self.open_extract)
        self._osc_hint = QLabel(
            _("Образ снимает раздел «Безопасное копирование». Если он не "
              "справится — запасной способ OpenSuperClone ставится из "
              "«Настроек» и запускается отдельно, в режиме «Direct USB». "
              "Там не нажимайте «Disable USB Mass Storage Driver»: система "
              "перестанет видеть все USB-диски. Обратно его возвращает "
              "пункт «Restore USB Mass Storage Driver»."))
        self._osc_hint.setWordWrap(True)
        self._osc_hint.hide()
        lay.addWidget(self._osc_hint)
        lay.addStretch(1)

    def on_enter(self) -> None:
        wiz = self._wizard
        run = getattr(wiz, "_run_step", None)
        prep = getattr(wiz, "_prep_step", None)
        for w in (self.retry, self.open_image, self.open_extract,
                  self._osc_hint):
            w.hide()                       # отчёт после повтора — с нуля
        counts: dict = {}
        journal_ok = True
        names: dict = {}
        renamed: list = []
        if run is not None and getattr(run, "results", None):
            for jpath, _msg in run.results:
                files, _meta = card_rescue.load_journal(Path(jpath))
                for fname, e in files.items():
                    s = e.get("status", "?")
                    if s == "damaged" and e.get("holes"):
                        s = "holes"
                    if s == "copied" and e.get("dst", fname) != fname:
                        renamed.append(e["dst"])
                    counts[s] = counts.get(s, 0) + 1
                    names.setdefault(s, []).append(fname)
            journal_ok = all(
                m.get("journal_ok", True) for _j, m in run.results)
        if prep is not None and prep.needs_image:
            verdict = "use_image"
        elif run is not None and run.results:
            # худший вердикт по всем разделам
            order = {"busy": 6, "wrong_card": 5, "no_space": 4,
                     "hung": 3, "use_image": 2, "partial": 1,
                     "complete": 0}
            verdict = max(
                (m.get("result", "partial") for _j, m in run.results),
                key=lambda v: order.get(v, 0))
        else:
            verdict = "use_image"
        # Пропущенные из-за ФС разделы не должны давать «Всё спасено»:
        # данные с них остались на карте — рекомендуем образ.
        skipped_fs = getattr(prep, "skipped_fs", []) or [] \
            if prep is not None else []
        if skipped_fs and verdict in ("complete", "partial"):
            verdict = "use_image"
        # Не вернувшийся при перетыке раздел — не «Всё спасено».
        missing = getattr(run, "_missing", set()) if run else set()
        if missing and verdict == "complete":
            verdict = "partial"
        if prep is not None and prep.needs_image:
            self._lbl.setText(
                prep.image_reason or _(
                    "Файловая система карты файлами не открылась — "
                    "спасать нужно через образ."))
            self.open_image.show()
            self.open_extract.show()
            self._osc_hint.show()
            return
        logger.info("card-rescue report: verdict=%s counts=%s "
                    "journal_ok=%s", verdict, counts, journal_ok)
        copied = counts.get("copied", 0)
        damaged = counts.get("damaged", 0)
        unverified = counts.get("unverified", 0)
        lost = counts.get("failed", 0) + counts.get("hung", 0) \
            + counts.get("pending", 0)
        if not counts:
            lines = [_("На карте файлов не нашлось.")]
        else:
            lines = [_("Спасено файлов: {n}").format(n=copied)]
        def _names(key: str, cap: int = 8) -> str:
            lst = sorted(renamed if key == "renamed"
                         else names.get(key) or [])
            more = len(lst) - cap
            out = ", ".join(lst[:cap])
            return out + (" +{m}".format(m=more) if more > 0 else "")
        if damaged:
            lines.append(_("Повреждено — чтения разошлись: {n} ({f})")
                         .format(n=damaged, f=_names("damaged")))
        if counts.get("holes"):
            lines.append(_("Сохранено не полностью — внутри пустые места: "
                           "{n} ({f})").format(
                               n=counts["holes"], f=_names("holes")))
        if renamed:
            lines.append(_("Исправная копия лежит под другим именем: "
                           "{n} ({f})").format(
                               n=len(renamed), f=_names("renamed")))
        if unverified:
            lines.append(_("Скопировано без сверки: {n}")
                         .format(n=unverified))
        if lost:
            lost_names = sorted(names.get("failed") or []) \
                + sorted(names.get("hung") or []) \
                + sorted(names.get("pending") or [])
            cap, more = 8, len(lost_names) - 8
            tail = ", ".join(lost_names[:cap]) \
                + (" +{m}".format(m=more) if more > 0 else "")
            lines.append(_("Не удалось спасти: {n} ({f})")
                         .format(n=lost, f=tail))
        if skipped_fs:
            lines.append(_(
                "Разделы с непонятной файловой системой пропущены "
                "({fs}) — их спасают через образ.")
                .format(fs=", ".join(skipped_fs)))
        if missing:
            lines.append(_(
                "Разделы карты не подключились ({n}) — их файлы "
                "не спасены.")
                .format(n=", ".join(sorted(missing))))
        if verdict == "complete" and counts:
            lines.append(_("Всё спасено."))
        elif verdict == "no_space":
            lines.append(_(
                "В папке назначения кончилось место — освободите её "
                "и запустите спасение ещё раз."))
        elif verdict == "wrong_card":
            lines.append(_(
                "Продолжение пошло не на той карте — записи журнала "
                "не тронуты. Начните спасение заново."))
        elif verdict == "busy":
            lines.append(_(
                "Эта папка уже занята другим спасением — дождитесь "
                "его конца или выберите другую папку."))
        elif verdict == "use_image":
            lines.append(
                _("Часть файлов не прочиталась — осталось снять образ "
                  "карты и достать их оттуда."))
            self.open_image.show()
            self.open_extract.show()
            self._osc_hint.show()
        if (damaged or lost or counts.get("holes")) and verdict in (
                "partial", "use_image"):
            self.retry.show()
        if not journal_ok:
            lines.append(_(
                "Журнал записался не полностью — часть файлов может "
                "потребовать повтора."))
        self._lbl.setText("\n".join(lines))

    def can_go_back(self) -> bool:
        return False


_busy_devices: set = set()           # спасение этой карты уже идёт


class CardRescueWizard(GuidedWizard):
    """«Спасти файлы с больной карты» — read-only, отчёт честный."""
    image_requested = pyqtSignal(str)    # открыть «Безопасное копирование»
    extract_requested = pyqtSignal()     # открыть «Достать файлы из образа»

    @classmethod
    def is_busy(cls, device: str) -> bool:
        return device in _busy_devices

    def __init__(self, device: str, *, model: str = "",
                 providers: Optional[dict] = None,
                 parent: Optional[QWidget] = None) -> None:
        self._device = device
        self._needs_image = False
        name = model or Path(device).name
        self._p = {
            "list_parts": lambda d: [
                f"/dev/{n}" for n in _partitions(d)],
            "mounts": lambda part: mount_guard.get_mount_points(part),
            "mounts_detail": lambda part:
                mount_guard.get_mount_details(part),
            "unmount": lambda part: mount_guard.udisksctl("unmount", part),
            "mount_ro": lambda part: mount_guard.udisksctl_error(
                "mount", part, options="ro"),
            "is_ro": lambda part: _ro_mounted(part),
            "fstype": lambda part: _fs_type(part),
            "fstype_raw": lambda part: _fstype_lsblk(part),
            "pick_dir": lambda w: pick_folder(
                w, _("Папка для спасённых файлов"),
                # саму карту в списке дисков не предлагаем
                skip=lambda d: _disk_of(d) == _disk_of(w._device)),
            "block_of": lambda p: _block_of_path(p),
            "media_mark": lambda d: media_mark(d) or "",
            "find_device": lambda m: _find_device_by_mark(
                m, mark_reader=lambda d: media_mark(d) or ""),
            "removables": lambda: _removable_devices(),
            "popen": None,
            "cwd": str(Path(__file__).resolve().parents[2]),
            **(providers or {}),
        }
        self._prep_step = _PrepStep(device, self._p)
        self._run_step = _RunStep(device, self._p)
        self._report_step = _ReportStep()
        super().__init__(_("Спасти файлы с карты"), [
            _IntroStep(name), self._prep_step,
            self._run_step, self._report_step], parent)
        self.resize(760, 680)
        self._report_step.open_image.clicked.connect(
            lambda: self.image_requested.emit(self._run_step._device))
        self._report_step.open_extract.clicked.connect(
            self.extract_requested)
        # parent окна держит мастер живым и после закрытия — без
        # DeleteOnClose закрытые мастера копились бы всю сессию.
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        # Устройство может переименоваться при перетыке — держим все
        # имена, которыми карта пользовалась за сессию.
        self._busy_set = {device}
        _busy_devices.add(device)
        self.finished.connect(
            lambda *_a: _busy_devices.difference_update(self._busy_set))
        # Выход из трея прячет окна и завершает цикл без reject()
        # диалога — воркер и процесс копии тогда переживают выход.
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.reject)
        self._cancelled = False

    def _add_busy(self, dev: str) -> None:
        self._busy_set.add(dev)
        _busy_devices.add(dev)

    def retry_gentle(self) -> None:
        """Из отчёта — снова к шагу 2 с включённым щадящим режимом.

        Карту подключаем заново: пока читали отчёт, её могли переткнуть.
        """
        prep = self._prep_step
        prep.gentle.setChecked(True)
        prep._prepared = False
        self._run_step.restart()
        self.go_to(1)
        prep._prepare()

    def reject(self) -> None:
        self._finish(super().reject)

    def accept(self) -> None:
        # «Готово» на отчёте с живым фоновым потоком (повторная
        # подготовка): закрытие ждёт поток, как и «Отмена» — иначе
        # WA_DeleteOnClose разрушил бы работающий QThread.
        self._finish(super().accept)

    def _finish(self, close) -> None:
        # Флаг до ожидания: ответ потока, пришедший позже, не должен
        # запустить копирование на уже закрытом мастере.
        self._cancelled = True
        worker = self._run_step._worker
        if worker is not None:
            worker.stop()
            worker.wait(2000)
        pending = []
        for w in (self._run_step._resume_worker,
                  self._run_step._mark_worker,
                  self._run_step._check_worker,
                  self._prep_step._worker,
                  self._prep_step._usage_worker):
            if w is not None:
                try:
                    w.done.disconnect()
                except (TypeError, RuntimeError):
                    pass
                if w.isRunning():
                    w.wait(2000)
                    if w.isRunning():
                        pending.append(w)
        if pending:
            # Поток ещё занят устройством (mount/unmount блокируются
            # надолго): мастер прячем, но busy-имя держим до конца
            # всех потоков — иначе второе спасение стартовало бы на
            # ещё монтируемой карте.
            self._closing = len(pending)
            self._close_fn = close
            for w in pending:
                w.finished.connect(self._worker_gone)
            self.hide()
            return
        close()

    def _worker_gone(self) -> None:
        # Последний фоновый поток отпустил устройство — закрываемся
        # (finished освобождает busy-имя для нового спасения).
        self._closing -= 1
        if self._closing <= 0:
            self._close_fn()


def _partitions(device: str) -> list[str]:
    """Имена разделов карты через lsblk; пусто — карты нет."""
    try:
        proc = subprocess.run(
            ["lsblk", "-J", "-o", "NAME,TYPE", device],
            capture_output=True, text=True, timeout=30, check=False)
        data = json.loads(proc.stdout or "{}")
    except Exception:  # noqa: BLE001
        return []
    out = []

    def walk(node):
        for ch in node.get("children") or []:
            if ch.get("type") == "part":
                out.append(ch["name"])
            walk(ch)
    for bd in data.get("blockdevices", []):
        walk(bd)
    return out
