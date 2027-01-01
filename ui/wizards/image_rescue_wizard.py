"""ui/wizards/image_rescue_wizard.py — «Достать файлы из образа» (итерация 2в).

Работа только с файлом-образом: карта больше не нужна. Цепочка по плану:
образ ro через loop (ФС цела) → tsk_recover -a → -e → PhotoRec → сверка
каждого снимка. Образ — обычный файл; в /dev мастер не пишет никогда.
"""
from __future__ import annotations

import logging
import shlex
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit,
    QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from core.i18n import _
from core import image_files
from ui.widgets.folder_dialog import pick_folder
from ui.widgets.wizard import GuidedWizard, WizardStep
from ui.wizards.card_rescue_wizard import _fmt_bytes

logger = logging.getLogger(__name__)


# Идущие потоки: окно можно закрыть раньше, чем поток закончит. Общий
# keep_alive не подходит — при выходе он обрывает поток через terminate(), и
# остались бы работающий PhotoRec и подключённый образ.
_LIVE_WORKERS: set = set()


_DISK_FULL = 1024 * 1024          # tsk_recover молча обрывает файлы на полном диске


class _Stopped(Exception):
    """Человек нажал «Отмена» — поток выходит штатно."""


class _Worker(QThread):
    """Прогон цепочки способов в фоне; окно живёт своей жизнью."""

    stage = pyqtSignal(str)                     # человеческое описание шага
    done = pyqtSignal(object)                   # dict результата

    def __init__(self, p: dict) -> None:
        super().__init__()                      # без родителя: _LIVE_WORKERS
        self._p = p
        self._stop = False
        self._proc: Optional[subprocess.Popen] = None

    def stop(self) -> None:
        self._stop = True
        proc = self._proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def launch(self) -> None:
        _LIVE_WORKERS.add(self)
        self.finished.connect(lambda: _LIVE_WORKERS.discard(self))
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.shutdown)
        self.start()

    def shutdown(self) -> None:
        """Выход из программы: погасить внешнее и дождаться уборки."""
        self.stop()
        self.wait(15000)

    def _is_stopped(self) -> bool:
        return self._stop

    def _runner(self):
        """Запуск внешних программ с отменой: по стопу процесс гасится.

        Провайдер-заглушка в тестах отвечает мгновенно — её зовём как есть.
        """
        real = self._p["runner"]
        if real is not subprocess.run:
            return real
        worker = self

        def _run(cmd, **kw):
            timeout = kw.pop("timeout", 6 * 3600)
            # Каналы передаём как просили: dcraw_emu -c отдаёт снимок в
            # stdout и без вычитки заполнит трубу и встанет.
            proc = subprocess.Popen(cmd, **kw)
            worker._proc = proc
            try:
                deadline = time.monotonic() + timeout
                while True:
                    try:
                        # communicate читает каналы по мере поступления —
                        # ребёнок не встаёт на полной трубе.
                        out, err = proc.communicate(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        if worker._stop:
                            proc.terminate()
                            try:
                                out, err = proc.communicate(timeout=3)
                            except subprocess.TimeoutExpired:
                                proc.kill()
                                out, err = proc.communicate()
                            break
                        if time.monotonic() > deadline:
                            proc.kill()
                            proc.communicate()
                            raise subprocess.TimeoutExpired(cmd, timeout)
                return subprocess.CompletedProcess(
                    cmd, proc.returncode, out, err)
            finally:
                worker._proc = None
        return _run

    def run(self) -> None:  # noqa: C901 — линейная цепочка этапов
        p = self._p
        outdir = Path(p["dst"])
        res: dict = {"methods": [], "files": [], "error": "",
                     "mounted": False, "marker": False,
                     "want_deleted": bool(p.get("want_deleted"))}
        runner = self._runner()
        loop_dev = ""
        mounted_at = ""
        mounted_dev = ""
        try:
            image = image_files.ensure_regular_image(Path(p["image"]))

            # 0. Метка непрочитанных мест ddrescue — файл с меткой → damaged.
            marker = b""
            mapfile = p.get("mapfile")
            from core.recovery_manager import image_destination_in_use
            if mapfile and image_destination_in_use(image):
                # Образ ещё пишется «Безопасным копированием»: его карта на
                # диске отстаёт от уже спасённых секторов — метка легла бы
                # поверх свежедобытых данных. Пометку пропускаем.
                logger.info("image-rescue: %s busy — skip hole marking",
                            image.name)
                res["dest_busy"] = True
            elif mapfile:
                self.stage.emit(_("Помечаю непрочитанные места образа…"))
                marker = image_files.mark_unreadable(
                    image, Path(mapfile), outdir, runner=runner) or b""
            res["marker"] = bool(marker)

            # 1. Образ ro через loop — если ФС цела, обычное копирование.
            self.stage.emit(_("Пробую открыть образ как диск…"))
            try:
                loop_dev = p["loop_setup"](image) or ""
                if loop_dev:
                    mnt = p["loop_mount_ro"](loop_dev) or ""
                    if isinstance(mnt, tuple):
                        mounted_at, mounted_dev = mnt
                    else:
                        mounted_at, mounted_dev = mnt, loop_dev
            except Exception as exc:
                logger.warning("image-rescue loop mount failed: %s", exc)

            found_all: List[Path] = []
            extra: List[dict] = []
            tried: List[str] = []
            if mounted_at:
                res["mounted"] = True
                # С удалёнными живые снимки придут трижды: копированием,
                # tsk_recover -e и PhotoRec. Это минимум: сколько удалённых
                # найдётся, заранее не узнать.
                need = shutil.disk_usage(mounted_at).used * (
                    3 if p.get("want_deleted") else 1)
                free = shutil.disk_usage(outdir).free
                if free < need:
                    raise ValueError(_(
                        "в папке свободно {free}, а нужно не меньше {need}. "
                        "Выберите папку на другом диске.").format(
                            free=_fmt_bytes(free), need=_fmt_bytes(need)))
                self.stage.emit(_("Копирую файлы…"))
                dst = image_files.fresh_dir(outdir, "mounted")
                copied = image_files.copy_mounted(
                    Path(mounted_at), dst, should_stop=self._is_stopped)
                for rec in copied:
                    if rec["status"] == "copied" and rec.get("path"):
                        found_all.append(Path(rec["path"]))
                    else:
                        extra.append(rec)
                res["methods"].append(
                    {"method": "mounted", "found": len(copied)})
                if p["loop_umount"](mounted_dev, loop_dev) is False:
                    res["still_mounted"] = mounted_at
                mounted_at, mounted_dev, loop_dev = "", "", ""
                # Удалённые просят отдельно: живые уже сняты, дальше
                # цепочка начинается с tsk_deleted. Пустой подъём —
                # обычная цепочка с tsk_all. Часть файлов не скопировалась —
                # цепочку тоже гоняем с начала: tsk может достать то, что
                # обычному копированию не далось.
                if found_all and not extra and not p.get("want_deleted"):
                    tried = list(image_files.METHODS)
                elif found_all and not extra:
                    tried = ["tsk_all"]

            # 2–4. Цепочка tsk_all → tsk_deleted → photorec.
            offset = image_files.partition_offset(image)
            stage_names = {
                "tsk_all": _("Ищу файлы по записям файловой системы…"),
                "tsk_deleted": _("Ищу вместе с удалёнными файлами…"),
                "photorec": _("Ищу снимки по содержимому…"),
            }
            while not self._stop:
                method = image_files.next_method(
                    len(found_all), tried, p.get("want_deleted", False))
                if method == image_files.DONE:
                    break
                self.stage.emit(stage_names[method])
                st: dict = {}
                found = image_files.run_method(
                    method, image, outdir, offset, runner=runner,
                    status=st)
                tried.append(method)
                res["methods"].append(
                    {"method": method, "found": len(found),
                     "ok": st.get("ok", True)})
                found_all.extend(found)
                if st.get("disk_full") \
                        or shutil.disk_usage(outdir).free < _DISK_FULL:
                    res["disk_full"] = True
                    break
                if method == "tsk_all" and found \
                        and not p.get("want_deleted"):
                    break
                p["sleep"](0.05)
            if self._stop:
                raise _Stopped()
            # Одинаковые по SHA-256 — один раз, вариант с именем важнее.
            unique, dups = image_files.dedupe(found_all, self._is_stopped)
            res["duplicates"] = dups
            res["files"] = [
                {"name": str(f.relative_to(outdir)), "status": "copied",
                 "method": Path(f).parent.name, "path": str(f)}
                for f in unique] + extra
            self._verify(res, marker)
        except _Stopped:
            res["error"] = _("Поиск остановлен.")
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            res["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001 — итог обязан дойти до окна
            logger.exception("image-rescue worker failed")
            res["error"] = str(exc)
        finally:
            if mounted_at or mounted_dev or loop_dev:
                try:
                    p["loop_umount"](mounted_dev or mounted_at, loop_dev)
                except Exception as exc:
                    logger.warning("image-rescue loop cleanup: %s", exc)
        self.done.emit(res)

    def _verify(self, res: dict, marker: bytes) -> None:
        """Сверка каждого снимка — всегда (шаг 5 плана)."""
        outdir = Path(self._p["dst"])
        files = res.get("files") or []
        for i, f in enumerate(files, 1):
            if self._stop:
                raise _Stopped()
            self.stage.emit(_("Проверяю снимки: {i} из {n}").format(
                i=i, n=len(files)))
            if f.get("status") != "copied":
                continue
            path = Path(f.get("path") or outdir / f["name"])
            st = image_files.verify_photo(path, marker,
                                          runner=self._runner(),
                                          qimage=self._p.get("qimage"))
            if st != image_files.OK:
                f["status"] = st
            self._p["sleep"](0.01)


class _IntroStep(WizardStep):
    title = _("Образ")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(_(
            "Мастер достаёт файлы из образа карты. Карта больше не нужна — "
            "образ не изменится, кроме пометки непрочитанных мест, если "
            "рядом лежит его карта спасения.")))
        lay.itemAt(0).widget().setWordWrap(True)
        row = QHBoxLayout()
        self.image_edit = QLineEdit()
        self.image_edit.setPlaceholderText(_("Путь к файлу образа…"))
        pick = QPushButton(_("Выбрать…"))
        pick.clicked.connect(self._pick_image)
        row.addWidget(self.image_edit, 1)
        row.addWidget(pick)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        self.dst_edit = QLineEdit()
        self.dst_edit.setPlaceholderText(_("Папка для спасённых файлов…"))
        pick2 = QPushButton(_("Выбрать…"))
        pick2.clicked.connect(self._pick_dst)
        row2.addWidget(self.dst_edit, 1)
        row2.addWidget(pick2)
        lay.addLayout(row2)
        self.want_deleted = QCheckBox(
            _("Искать и удалённые файлы (дольше)"))
        lay.addWidget(self.want_deleted)
        hint = QLabel(_(
            "Поиск удалённых может занять места до трёх размеров карты. Если "
            "оно кончится, поиск остановится, найденное останется."))
        hint.setWordWrap(True)
        lay.addWidget(hint)
        for w in (self.image_edit, self.dst_edit):
            w.textChanged.connect(self.changed)
        self.want_deleted.toggled.connect(self.changed)
        lay.addStretch(1)

    def _pick_image(self) -> None:
        fn, _flt = QFileDialog.getOpenFileName(
            self, _("Файл образа"), "",
            _("Образы дисков (*.img *.dd *.raw *.ima);;Все файлы (*)"))
        if fn:
            self.image_edit.setText(fn)
            if not self.dst_edit.text().strip():
                self.dst_edit.setText(str(Path(fn).parent / "rescued"))

    def _pick_dst(self) -> None:
        d = pick_folder(self, _("Папка для спасённых файлов"))
        if d:
            self.dst_edit.setText(d)

    def can_continue(self) -> bool:
        img = Path(self.image_edit.text().strip())
        dst = self.dst_edit.text().strip()
        return bool(img.is_file() and dst)


class _RunStep(WizardStep):
    title = _("Поиск")

    def __init__(self, p: dict, parent=None) -> None:
        super().__init__(parent)
        self._p = p
        self._worker: Optional[_Worker] = None
        self.result: Optional[dict] = None
        self._lbl = QLabel("")
        self._lbl.setWordWrap(True)
        self._bar = QProgressBar()
        self._bar.setRange(0, 0)
        lay = QVBoxLayout(self)
        lay.addWidget(self._lbl)
        lay.addWidget(self._bar)
        lay.addStretch(1)

    def on_enter(self) -> None:
        wiz = self._wizard
        intro = wiz._intro if wiz else None
        if intro is None:
            return
        self._p["image"] = str(
            Path(intro.image_edit.text().strip()).absolute())
        dst = Path(intro.dst_edit.text().strip()).absolute()
        try:
            dst.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self._lbl.setText(
                _("Папка назначения недоступна: {e}").format(e=exc))
            self.result = {"methods": [], "files": [],
                           "error": str(exc), "mounted": False}
            self.changed.emit()
            return
        self._p["dst"] = str(dst)
        self._p["want_deleted"] = intro.want_deleted.isChecked()
        # Карта спасения ищется заново: чужой .map от прошлого образа —
        # ddrescue пометил бы в новом образе чужие пропуски.
        self._p.pop("mapfile", None)
        img = Path(self._p["image"])
        mapfile = find_mapfile_for_image(img, providers=self._p)
        if mapfile:
            self._p["mapfile"] = str(mapfile)
        self._lbl.setText("")
        self._bar.show()
        self.result = None
        self._worker = _Worker(dict(self._p))
        self._worker.stage.connect(self._lbl.setText)
        self._worker.done.connect(self._done)
        self._worker.launch()
        logger.info("image-rescue start has_mapfile=%s want_deleted=%s",
                    bool(self._p.get("mapfile")), self._p["want_deleted"])
        self.changed.emit()

    def _done(self, res: dict) -> None:
        self.result = res
        self._bar.hide()
        err = res.get("error")
        self._lbl.setText(err or _("Поиск завершён."))
        logger.info("image-rescue done methods=%s files=%d err=%s",
                    res.get("methods"), len(res.get("files") or []), err)
        self.changed.emit()

    def stop(self) -> None:
        if self._worker is not None:
            self._worker.stop()
            # Внешние программы гасятся по стопу — ждать осталось недолго;
            # не успел — поток доработает сам (_LIVE_WORKERS).
            self._worker.wait(5000)

    def can_continue(self) -> bool:
        # Отчёт объясняет и пустой итог, и ошибку — вести туда всегда.
        return self.result is not None

    def can_go_back(self) -> bool:
        return self._worker is None or not self._worker.isRunning()


class _ReportStep(WizardStep):
    title = _("Отчёт")

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lbl = QLabel("")
        self._lbl.setWordWrap(True)
        lay = QVBoxLayout(self)
        lay.addWidget(self._lbl)
        self._note = QLabel(_(
            "«Повреждён» значит — файл прочитался не полностью или "
            "декодер нашёл порчу; такие файлы не удаляются, в снимке "
            "часто цело превью. «Не проверен» — формат, который "
            "программа сверить не умеет."))
        self._note.setWordWrap(True)
        lay.addWidget(self._note)
        lay.addStretch(1)

    def on_enter(self) -> None:
        run = getattr(self._wizard, "_run_step", None)
        res = (run.result or {}) if run else {}
        files = res.get("files") or []
        methods = res.get("methods") or []
        def _names(key, cap=8):
            lst = sorted(f["name"] for f in files if f["status"] == key)
            more = len(lst) - cap
            out = ", ".join(lst[:cap])
            return out + (" +{m}".format(m=more) if more > 0 else "")
        copied = [f for f in files if f["status"] == "copied"]
        damaged = [f for f in files if f["status"] == image_files.DAMAGED]
        unchecked = [f for f in files if f["status"] == image_files.UNCHECKED]
        failed = [f for f in files if f["status"] == "failed"]
        lines: List[str] = []
        if res.get("error"):
            lines.append(_("Не вышло: {e}").format(e=res["error"]))
        elif not files:
            broken = [x for x in methods if x.get("ok") is False]
            if broken:
                lines.append(_(
                    "Способ не отработал до конца: {m} — добытое "
                    "сохранено.").format(m=", ".join(
                        x["method"] for x in broken)))
            else:
                lines.append(_("В образе файлов не нашлось — если карту "
                               "заполнили заново, возвращать нечего."))
        else:
            if res.get("duplicates"):
                lines.append(_(
                    "Одинаковые файлы из разных способов показаны один "
                    "раз: ещё {n} дубликатов.").format(n=res["duplicates"]))
            if res.get("mounted"):
                lines.append(_(
                    "Файловая система образа оказалась целой — "
                    "файлы скопированы обычным способом."))
            elif methods:
                used = {"tsk_all": _("по записям ФС"),
                        "tsk_deleted": _("вместе с удалёнными"),
                        "photorec": _("по содержимому")}
                lines.append(_("Способы: {m}").format(m=", ".join(
                    "{n} — {c}".format(n=used.get(x["method"], x["method"]),
                                       c=x["found"]) for x in methods)))
            lines.append(_("Спасено файлов: {n}").format(n=len(copied)))
            if failed:
                lines.append(_("Не спасено: {n} ({f})").format(
                    n=len(failed), f=_names("failed")))
            broken = [x for x in methods if x.get("ok") is False]
            if broken:
                lines.append(_(
                    "Способ не отработал до конца: {m} — добытое "
                    "сохранено.").format(m=", ".join(
                        x["method"] for x in broken)))
            if damaged:
                lines.append(_("Повреждено: {n} ({f})").format(
                    n=len(damaged), f=_names(image_files.DAMAGED)))
            if unchecked:
                lines.append(_("Не проверено: {n} ({f})").format(
                    n=len(unchecked), f=_names(image_files.UNCHECKED)))
        if res.get("marker"):
            lines.append(_(
                "Непрочитанные места образа помечены — файлы из этих "
                "мест отмечены «повреждён»."))
        if (not res.get("error") and not res.get("want_deleted", True)
                and "photorec" not in [x["method"] for x in methods]):
            lines.append(_(
                "Удалённые и стёртые форматированием снимки не искались. Если "
                "чего-то не хватает, повторите поиск с галочкой «Искать и "
                "удалённые файлы»."))
        if res.get("disk_full"):
            lines.append(_(
                "Место на диске закончилось — найдено не всё. Повторите поиск "
                "в папку на другом диске."))
        if res.get("still_mounted"):
            lines.append(_(
                "Образ остался подключён: {p}. Закройте окна с этой папкой и "
                "отключите его в файловом менеджере.").format(
                    p=res["still_mounted"]))
        if res.get("dest_busy"):
            lines.append(_(
                "Образ сейчас дозаписывается «Безопасным копированием» — "
                "непрочитанные места не помечались."))
        self._lbl.setText("\n".join(lines))

    def can_go_back(self) -> bool:
        return False


def _map_belongs_to_image(mapfile: Path, image: Path, st) -> bool:
    """Карта принадлежит именно этому файлу-образу: метка <mapfile>.identity
    (её пишет helper при открытии образа) хранит dev/ino назначения. Без
    метки связь не проверить — чужую карту не берём: fill-mode по ней
    переписал бы живые места образа."""
    from core.recovery_manager import image_identity_marker
    marker = image_identity_marker(str(mapfile))
    if not marker:
        return False
    try:
        real = str(Path(image).resolve())
    except OSError:
        real = str(image)
    dest = marker.get("destination") or ""
    if dest and str(Path(dest).resolve()) != real:
        return False
    return (marker.get("dest_dev") == st.st_dev
            and marker.get("dest_ino") == st.st_ino)


def find_mapfile_for_image(image: Path,
                           providers: Optional[dict] = None) -> Optional[Path]:
    """Карта спасения образа: рядом (<образ>.map…) или по журналу сессий —
    «Безопасное копирование» кладёт .map в папку отчётов, не рядом.
    Кандидат берётся только с подтверждённой идентичностью образа —
    перезаписанный card.img чужую карту не получит."""
    try:
        st = Path(image).stat()
    except OSError:
        return None
    for suf in (".map", ".mapfile", "-mapfile"):
        cand = Path(str(image) + suf)
        if cand.is_file() and _map_belongs_to_image(cand, image, st):
            return cand
    sessions = (providers or {}).get("sessions_path") or (
        Path.home() / ".local" / "share" / "diskmanager"
        / "recovery_sessions.jsonl")
    try:
        lines = Path(sessions).read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    import json as _json
    from core.recovery_manager import session_image_identity
    try:
        real = str(Path(image).resolve())
    except OSError:
        real = str(image)
    for line in reversed(lines):
        try:
            rec = _json.loads(line)
        except ValueError:
            continue
        mf = rec.get("mapfile") or ""
        if not mf or not Path(mf).is_file():
            continue
        dest = rec.get("destination") or ""
        if not dest or str(Path(dest).resolve()) != real:
            continue
        # dev/ino из записи сессии, а когда прогон умер до её записи —
        # из метки <mapfile>.identity. Ни того ни другого — связь не
        # проверить, чужую карту не берём.
        exp_dev, exp_ino = session_image_identity(rec)
        if exp_dev is None or exp_ino is None:
            continue
        if exp_dev != st.st_dev or exp_ino != st.st_ino:
            continue
        return Path(mf)
    return None


def _loop_setup(image: Path) -> str:
    """udisksctl loop-setup -r -f <образ> → /dev/loopN или ''."""
    try:
        proc = subprocess.run(
            ["udisksctl", "loop-setup", "-r", "-f", str(image)],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("image-rescue loop-setup failed: %s", exc)
        return ""
    # Ответ вида: "Mapped file card.img as /dev/loop0."
    for word in proc.stdout.split():
        if word.startswith("/dev/loop"):
            return word.rstrip(".")
    logger.info("image-rescue loop-setup rc=%s out=%s",
                proc.returncode, (proc.stdout + proc.stderr).strip()[:200])
    return ""


def _parse_mount_output(out: str) -> tuple:
    """'Mounted /dev/loop9p1 at /media/u/CF.' → (точка, устройство)."""
    if " at " not in out:
        return "", ""
    mp = out.split(" at ", 1)[1].strip().rstrip(".")
    dev = ""
    for word in out.split(" at ", 1)[0].split():
        if word.startswith("/dev/"):
            dev = word
    return mp, dev


def _loop_mount_ro(loop_dev: str) -> tuple:
    """Первый раздел loop-устройства ro → (точка подключения, /dev/…) или
    ('','')."""
    parts = sorted(Path("/dev").glob(Path(loop_dev).name + "p*"))
    for part in ([str(x) for x in parts] or [loop_dev]):
        try:
            proc = subprocess.run(
                ["udisksctl", "mount", "-b", part, "-o", "ro"],
                capture_output=True, text=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            mp, dev = _parse_mount_output(proc.stdout)
            if mp:
                return mp, dev or part
    return "", ""


def _udisks(action: str, dev: str) -> bool:
    try:
        proc = subprocess.run(
            ["udisksctl", action, "-b", dev, "--no-user-interaction"],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("image-rescue %s failed: %s", action,
                       type(exc).__name__)
        return False
    if proc.returncode != 0:
        logger.info("image-rescue %s rc=%s", action, proc.returncode)
    return proc.returncode == 0


def _loop_umount(block_dev: str, loop_dev: str) -> bool:
    """Отключить и убрать loop — в конце всегда (план 2б → 2в).

    `udisksctl unmount -b` принимает блочное устройство, не точку
    подключения. Сразу после подключения рабочий стол ещё просматривает
    диск («target is busy») — повторяем. False — образ остался подключён.
    """
    gone = not block_dev
    for attempt in range(5):
        if gone:
            break
        if attempt:
            time.sleep(1)
        gone = _udisks("unmount", block_dev)
    if loop_dev:
        # Ответ не важен: после отключения loop часто убирает само ядро.
        _udisks("loop-delete", loop_dev)
    return gone


class ImageRescueWizard(GuidedWizard):
    """«Достать файлы из образа»: образ + папка → цепочка способов → отчёт."""

    def __init__(self, *, providers: Optional[dict] = None,
                 parent: Optional[QWidget] = None) -> None:
        self._p: Dict[str, object] = {
            "runner": subprocess.run,
            "loop_setup": _loop_setup,
            "loop_mount_ro": _loop_mount_ro,
            "loop_umount": _loop_umount,
            "sleep": time.sleep,
            "qimage": None,
            **(providers or {}),
        }
        self._intro = _IntroStep()
        self._run_step = _RunStep(self._p)
        self._report_step = _ReportStep()
        super().__init__(_("Достать файлы из образа"),
                         [self._intro, self._run_step, self._report_step],
                         parent)
        self.resize(760, 560)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        app = QApplication.instance()
        if app is not None:
            app.aboutToQuit.connect(self.reject)

    def _close_when_done(self, fn) -> None:
        """Остановить поиск и закрыть окно; поток окну не принадлежит."""
        worker = self._run_step._worker
        if worker is not None and worker.isRunning():
            self._run_step.stop()
        fn()

    def reject(self) -> None:
        self._close_when_done(super().reject)

    def accept(self) -> None:
        self._close_when_done(super().accept)
