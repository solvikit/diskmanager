"""ui/wizards/remap_wizard.py — мастер ремонта повреждённых секторов (W3.1).

5 шагов по flows/f_remap_1..5.png:
1. Что сделаем + чем рискуете.
2. Проверки безопасности (системный диск / отвечает / разделы отключены / копия).
3. Подтверждение: сектора и затронутые файлы, ввод слова РЕМОНТ.
4. Журнал ремонта + «Остановить».
5. Итог.

Все внешние действия (монты, unmount через udisksctl без root, lba-to-file,
сам ремап через helper) приходят через `providers` — в тестах подменяются.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Optional

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QCheckBox,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core import privileged_helper
from core.i18n import N_, _
from core.mounts import lsblk_mounts
from ui.widgets.wizard import GuidedWizard, WizardStep, check_row, risk_box

logger = logging.getLogger(__name__)

_SYSTEM_MPS = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var"}
_CONFIRM_WORD = N_("РЕМОНТ")


# ---------------------------------------------------------------------------
# default providers (real system)
# ---------------------------------------------------------------------------

def _udisksctl_unmount(part_device: str) -> bool:
    """Отключить раздел без root (udisksctl через polkit)."""
    try:
        proc = subprocess.run(
            ["udisksctl", "unmount", "-b", part_device],
            capture_output=True, text=True, timeout=60, check=False,
        )
        return proc.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return False


def _partition_for_lba(device: str, lba: int) -> Optional[str]:
    """Раздел, содержащий диск-абсолютный LBA — по sysfs start/size
    (512-байтовые секторы, как и адресация скана)."""
    try:
        base = Path("/sys/block") / Path(device).name
        for part in base.iterdir():
            try:
                start = int((part / "start").read_text().strip())
                size = int((part / "size").read_text().strip())
            except (OSError, ValueError):
                continue
            if start <= lba < start + size:
                return f"/dev/{part.name}"
    except OSError:
        pass
    return None


def _lba_files_default(device: str, lba: int) -> Optional[list]:
    """Продовый lba_files: LBA → раздел → lba_to_file_via_helper
    (debugfs icheck/ncheck через pkexec). None = «не удалось определить» —
    UI показывает нейтральную строку."""
    part = _partition_for_lba(device, lba)
    if part is None:
        return None
    try:
        res = privileged_helper.lba_to_file_via_helper(part, lba)
    except Exception:  # noqa: BLE001 — ошибка lookup не блокирует ремап
        return None
    if not isinstance(res, dict) or not res.get("ok"):
        return None
    return res.get("files")


def _default_providers(device: str, serial: str, no_backup_ack: Callable[[], bool],
                       op_mode_mgr=None, manual_required: bool = True):
    return {
        # Ремап — деструктивная запись: только ручной режим (паттерн
        # ResetWizard; manual_mode_only=False в конфиге отключает гейт).
        "manual_ok": lambda: (
            not manual_required
            or bool(op_mode_mgr is not None and op_mode_mgr.is_manual())
        ),
        "list_mounts": lambda: lsblk_mounts(device) or [],
        "unmount": _udisksctl_unmount,
        "is_system_disk": lambda mounts: any(
            m.get("mountpoint") in _SYSTEM_MPS for m in mounts
        ),
        "disk_responds": lambda: (Path("/sys/block") / Path(device).name).exists(),
        "has_backup": lambda: False,
        "lba_files": lambda lba: _lba_files_default(device, lba),
        "run_remap": lambda lba: privileged_helper.sector_remap_via_helper(
            device, serial, lba, no_backup_ack=no_backup_ack()
        ),
    }


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------

class _IntroStep(WizardStep):
    title = _("Что это и чем рискуете")

    def __init__(self, count: int, model: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        head = QLabel(_("Что сделаем"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)
        text = QLabel(
            _(
                "Проверка поверхности нашла {n} сектора, которые диск не может "
                "прочитать. Программа запишет в них нули. Получив запись, диск "
                "сам заменит повреждённые секторы резервными — это и называется "
                "ремап. Займёт около минуты."
            ).format(n=count)
        )
        text.setWordWrap(True)
        lay.addWidget(text)
        lay.addWidget(
            risk_box(
                _("Чем рискуете"),
                [
                    _(
                        "Данные в этих {n} секторах пропадут. Обычно их уже нельзя "
                        "прочитать, но если это часть файла — файл будет повреждён. "
                        "На шаге 3 покажем, какие файлы затронуты."
                    ).format(n=count),
                    _("Ремонт нагружает диск. Если диск уже слабый, он может отказать быстрее."),
                    _(
                        "Ремонт не лечит причину. Если повреждённых секторов "
                        "становится больше — диск пора менять."
                    ),
                ],
                tone="warn",
            )
        )
        note = QLabel(
            _(
                "Чего мы не сделаем никогда: не будем писать никуда, кроме "
                "найденных секторов, и не тронем системный диск."
            )
        )
        note.setWordWrap(True)
        note.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(note)
        lay.addStretch(1)


class _ChecksStep(WizardStep):
    title = _("Проверки")

    def __init__(self, providers: dict, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._p = providers
        self._system_ok = False
        self._responds = False
        self._mounts: list[dict[str, str]] = []
        self._backup = False
        self._manual_ok = True

        lay = QVBoxLayout(self)
        head = QLabel(_("Проверки безопасности"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)

        self._rows_host = QWidget()
        self._rows = QVBoxLayout(self._rows_host)
        self._rows.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._rows_host)

        self.consent_box = QCheckBox(
            _("Продолжить без копии: я понимаю, что могу потерять данные")
        )
        self.consent_box.toggled.connect(lambda _v: self.changed.emit())
        lay.addWidget(self.consent_box)

        self.hint = QLabel(
            _(
                "Пока разделы подключены, дальше нельзя: система может писать "
                "на диск одновременно с ремонтом. Системный диск ремонтировать "
                "нельзя совсем — загрузитесь с флешки."
            )
        )
        self.hint.setWordWrap(True)
        self.hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(self.hint)
        lay.addStretch(1)

        self.unmount_button: Optional[QPushButton] = None
        self.copy_button: Optional[QPushButton] = None

    # -- providers ----------------------------------------------------
    def refresh(self) -> None:
        mounts = self._p["list_mounts"]()
        self._mounts = mounts
        self._system_ok = not self._p["is_system_disk"](mounts)
        self._responds = bool(self._p["disk_responds"]())
        self._backup = bool(self._p["has_backup"]())
        self._manual_ok = bool(self._p["manual_ok"]())
        self._rebuild_rows()
        self.changed.emit()

    def _rebuild_rows(self) -> None:
        while self._rows.count():
            item = self._rows.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
            elif item.layout():
                # вложенные layout'ы уничтожаем через их виджеты
                while item.layout().count():
                    sub = item.layout().takeAt(0)
                    if sub.widget():
                        sub.widget().deleteLater()

        self._rows.addLayout(
            check_row(
                "ok" if self._manual_ok else "fail",
                _("Разрешён ручной режим работы")
                if self._manual_ok
                else _("Только в ручном режиме — переключите его "
                       "в «Настройках»"),
            )
        )
        self._rows.addLayout(
            check_row(
                "ok" if self._system_ok else "fail",
                _("Это не системный диск")
                if self._system_ok
                else _("Это системный диск — ремонтировать нельзя"),
            )
        )
        self._rows.addLayout(
            check_row(
                "ok" if self._responds else "fail",
                _("Диск исправно отвечает, копирование и проверки сейчас не идут")
                if self._responds
                else _("Диск не отвечает — попробуйте переподключить его"),
            )
        )
        if self._mounts:
            names = ", ".join(
                f"«{m.get('mountpoint') or m.get('device')}»" for m in self._mounts
            )
            self.unmount_button = QPushButton(_("Отключить разделы"))
            self.unmount_button.clicked.connect(self._unmount_all)
            self._rows.addLayout(
                check_row("warn", _("Разделы диска подключены: {names}").format(names=names),
                          action=self.unmount_button)
            )
        else:
            self.unmount_button = None
            self._rows.addLayout(check_row("ok", _("Разделы диска отключены")))

        if self._backup:
            self.copy_button = None
            self._rows.addLayout(check_row("ok", _("Резервная копия диска есть")))
        else:
            self.copy_button = QPushButton(_("Сначала сделать копию"))
            self.copy_button.clicked.connect(self._open_copy)
            self._rows.addLayout(
                check_row("warn", _("Резервной копии этого диска нет"), action=self.copy_button)
            )
        self.consent_box.setVisible(not self._backup)

    def _unmount_all(self) -> None:
        if self.unmount_button is not None:
            # Отмонтирование — синхронные вызовы udisksctl: показать
            # «работаю» и заодно закрыть повторные клики на время цикла.
            self.unmount_button.setEnabled(False)
            self.unmount_button.setText(_("Отключаю разделы…"))
            self.unmount_button.repaint()
        for m in self._mounts:
            dev = m.get("device")
            if dev:
                self._p["unmount"](dev)
        self.refresh()

    def _open_copy(self) -> None:
        wiz = self._wizard
        if wiz is not None and hasattr(wiz, "open_copy_wizard"):
            wiz.open_copy_wizard.emit()

    # -- gate ----------------------------------------------------------
    def on_enter(self) -> None:
        self.refresh()

    def no_backup_acknowledged(self) -> bool:
        return (not self._backup) and self.consent_box.isChecked()

    def can_continue(self) -> bool:
        return (
            self._manual_ok
            and self._system_ok
            and self._responds
            and not self._mounts
            and (self._backup or self.consent_box.isChecked())
        )


class _ConfirmStep(WizardStep):
    title = _("Подтверждение")
    next_text = _("Начать ремонт")

    _lookup_done = pyqtSignal(dict, int)
    _lookup_progress = pyqtSignal(int, int, int)

    def __init__(self, sectors: list[int], providers: dict,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._sectors = sectors
        self._p = providers
        self._lookup_gen = 0
        self._lookup_thread: Optional[threading.Thread] = None
        self._lookup_done.connect(self._apply_lookup)
        self._lookup_progress.connect(self._on_lookup_progress)
        lay = QVBoxLayout(self)

        head = QLabel(_("Будут отремонтированы"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)
        self._list = QLabel()
        self._list.setWordWrap(True)
        self._list.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(self._list)
        self._risk_host = QVBoxLayout()
        lay.addLayout(self._risk_host)

        lab = QLabel(_("Для подтверждения введите слово {w}:").format(w=_(_CONFIRM_WORD)))
        lay.addWidget(lab)
        self.confirm_edit = QLineEdit()
        self.confirm_edit.setPlaceholderText(_(_CONFIRM_WORD))
        self.confirm_edit.setMaxLength(32)
        self.confirm_edit.textChanged.connect(lambda _t: self.changed.emit())
        lay.addWidget(self.confirm_edit)
        note = QLabel(_("Потребуется пароль администратора."))
        note.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        lay.addWidget(note)
        lay.addStretch(1)

    def on_enter(self) -> None:
        # lba_files — это pkexec + файловые утилиты на каждый сектор:
        # синхронный прогон сотен секторов заморозит весь интерфейс.
        # Ищем в фоне, с прогрессом; generation counter отменяет устаревшие
        # результаты при уходе с шага или повторном входе.
        self._lookup_gen += 1
        gen = self._lookup_gen
        sectors = list(self._sectors)
        provider = self._p["lba_files"]
        self._list.setText(
            _("Определяю, какие файлы затронуты (0/{n})…").format(
                n=len(sectors)))
        while self._risk_host.count():
            item = self._risk_host.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        def _work() -> None:
            results: dict[int, Any] = {}
            for i, lba in enumerate(sectors, 1):
                if self._lookup_gen != gen:
                    return  # поиск отменён — результат устарел
                try:
                    results[lba] = provider(lba)
                except Exception:
                    results[lba] = None
                self._lookup_progress.emit(i, len(sectors), gen)
            self._lookup_done.emit(results, gen)

        self._lookup_thread = threading.Thread(target=_work, daemon=True)
        self._lookup_thread.start()

    def hideEvent(self, event) -> None:
        self._lookup_gen += 1  # устаревшие ответы фонового поиска игнорируем
        super().hideEvent(event)

    def _on_lookup_progress(self, done: int, total: int, gen: int) -> None:
        if gen != self._lookup_gen:
            return
        self._list.setText(
            _("Определяю, какие файлы затронуты ({done}/{total})…").format(
                done=done, total=total))

    def _apply_lookup(self, results: dict, gen: int) -> None:
        if gen != self._lookup_gen:
            return
        lines = []
        damaged_files: list[str] = []
        metadata_lbas: set[int] = set()
        for lba in self._sectors:
            files = results.get(lba)
            if files is None:
                lines.append(
                    _("Сектор {lba} — не читается, не удалось определить, "
                      "какие файлы затронуты").format(lba=lba)
                )
            elif not files:
                lines.append(
                    _("Сектор {lba} — не читается, свободное место, файлов нет").format(lba=lba)
                )
            else:
                for item in files:
                    path = item.get("path") if isinstance(item, dict) else item
                    owner = item.get("owner") if isinstance(item, dict) else None
                    if owner == "metadata":
                        metadata_lbas.add(lba)
                        lines.append(
                            _("Сектор {lba} — не читается, занят служебными "
                              "данными файловой системы").format(lba=lba)
                        )
                    elif path:
                        lines.append(
                            _("Сектор {lba} — не читается, затронут файл «{f}»").format(
                                lba=lba, f=path
                            )
                        )
                        damaged_files.append(path)
                    elif owner:
                        # owner задан, но мы его не знаем: честнее «не смогли
                        # определить», чем ложное «свободное место».
                        lines.append(
                            _("Сектор {lba} — не читается, не удалось определить, "
                              "какие файлы затронуты").format(lba=lba)
                        )
                    else:
                        lines.append(
                            _("Сектор {lba} — не читается, свободное место, файлов нет").format(
                                lba=lba
                            )
                        )
        self._list.setText("\n".join(f"• {ln}" for ln in lines))
        while self._risk_host.count():
            item = self._risk_host.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        if metadata_lbas:
            self._risk_host.addWidget(
                risk_box(
                    _("В {n} секторах — служебные данные файловой системы").format(
                        n=len(metadata_lbas)
                    ),
                    [
                        _(
                            "Их замена может повредить саму файловую систему — "
                            "это опаснее потери одного файла. Если можете, "
                            "отмените и сначала сделайте копию диска."
                        )
                    ],
                    tone="danger",
                )
            )
        if damaged_files:
            names = ", ".join(Path(f).name for f in damaged_files)
            self._risk_host.addWidget(
                risk_box(
                    _("После ремонта {f} будет повреждён").format(f=names),
                    [
                        _(
                            "Если эти файлы важны, отмените и попробуйте «Найти "
                            "удалённые файлы» — иногда удаётся достать уцелевшую часть."
                        )
                    ],
                    tone="danger",
                )
            )

    def can_continue(self) -> bool:
        return self.confirm_edit.text().strip().upper() == _(_CONFIRM_WORD)


class _RunStep(WizardStep):
    title = _("Ремонт")
    next_text = _("Остановить")

    log_line = pyqtSignal(str)
    progress_value = pyqtSignal(int)

    def __init__(self, sectors: list[int], providers: dict,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._sectors = sectors
        self._p = providers
        self._stop = threading.Event()
        self._results: list[dict] = []
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._started = False

        lay = QVBoxLayout(self)
        self.progress = QProgressBar()
        self.progress.setRange(0, max(1, len(sectors)))
        lay.addWidget(self.progress)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        lay.addWidget(self.log_view, 1)
        self.log_line.connect(self.log_view.append)
        self.progress_value.connect(self.progress.setValue)
        note = QLabel(
            _(
                "Не выключайте компьютер и не отсоединяйте диск. Остановить "
                "можно в любой момент: уже отремонтированные секторы останутся "
                "отремонтированными."
            )
        )
        note.setWordWrap(True)
        lay.addWidget(note)

    def on_enter(self) -> None:
        if self._running:
            return  # повторный вход во время работы не должен плодить потоки
        if getattr(self._wizard, "_cancel_pending", False):
            return  # отмена уже запрошена — второй прогон не начинать
        if self._started:
            # One-shot: «Назад» со страницы итога заходил сюда снова и
            # без спроса запускал ремонт повторно. Второй прогон — только
            # через новый мастер с новым подтверждением.
            return
        self._started = True
        self._stop.clear()
        self._results = []
        self.progress.setValue(0)
        self.log_view.clear()
        self._running = True
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()
        self.changed.emit()  # пересчитать «Назад»/«Остановить» под running=True

    def can_continue(self) -> bool:
        # «Остановить» должна быть доступна во время работы.
        return True

    def can_go_back(self) -> bool:
        # «Назад» во время записи секторов запрещена: поток нельзя оставить
        # без присмотра и нельзя перезапустить.
        return not self._running

    def on_next(self) -> bool:
        self._stop.set()
        return False  # не переходим дальше — это стоп-кнопка

    def _work(self) -> None:
        try:
            for i, lba in enumerate(self._sectors):
                if self._stop.is_set():
                    self._append(f"— {_('Остановлено пользователем')}")
                    break
                # Precheck мог устареть — режим переключают в любой момент
                # (трей/настройки); право на запись перепроверяем перед
                # КАЖДЫМ сектором.
                if not self._p["manual_ok"]():
                    self._append(f"— {_('Прервано: ручной режим отключён')}")
                    self._results.append({"lba": lba, "result": {
                        "ok": False, "error": "manual_mode_off"}})
                    break
                res = self._p["run_remap"](lba)
                self._results.append({"lba": lba, "result": res})
                self._append(
                    f"{_('Сектор')} {lba}: "
                    + (self._describe(res) if isinstance(res, dict) else str(res))
                )
                self.progress_value.emit(i + 1)
            wiz = self._wizard
            if wiz is not None:
                # перейти к итогу из UI-потока через сигнал
                try:
                    wiz.run_finished.emit()
                except AttributeError:
                    pass
        finally:
            self._running = False

    def _append(self, line: str) -> None:
        self.log_line.emit(line)

    @staticmethod
    def _describe(res: dict) -> str:
        if res.get("ok"):
            actions = {
                "remapped": _("отремонтирован (диск заменил его резервным)"),
                "skipped_readable": _("уже читается, запись не понадобилась"),
                "failed": _("не удалось отремонтировать"),
            }
            parts = [actions.get(r.get("action"), str(r.get("action")))
                     for r in res.get("results", [])]
            return "; ".join(parts) or _("готово")
        return _("ошибка: {e}").format(e=res.get("error", "unknown"))


class _ResultStep(WizardStep):
    title = _("Итог")

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        self.head = QLabel()
        self.head.setStyleSheet("font-weight: 700; font-size: 15px;")
        lay.addWidget(self.head)
        self.body = QLabel()
        self.body.setWordWrap(True)
        lay.addWidget(self.body)
        lay.addWidget(
            risk_box(
                _("Что дальше"),
                [
                    _(
                        "Через неделю проверьте поверхность ещё раз. Если число "
                        "заменённых секторов растёт — диск пора менять, ремонт "
                        "лишь отсрочит отказ."
                    )
                ],
                tone="warn",
            )
        )
        lay.addStretch(1)

    def fill(self, results: list[dict], total: int, stopped: bool) -> None:
        """Итог только по факту: успех — вся очередь без ошибок и без отмены."""
        # Единые счётчики для заголовка и тела: верхнеуровневая ошибка helper'а
        # считается неудачей сектора, как и per-LBA action=failed.
        remapped = sum(
            1
            for r in results
            for it in (r.get("result") or {}).get("results", [])
            if it.get("action") == "remapped"
        )
        skipped = sum(
            1
            for r in results
            for it in (r.get("result") or {}).get("results", [])
            if str(it.get("action") or "").startswith("skipped")
        )
        failed = sum(
            1
            for r in results
            for it in (r.get("result") or {}).get("results", [])
            if it.get("action") == "failed"
        ) + sum(
            1 for r in results if not (r.get("result") or {}).get("ok")
        )
        processed = len(results)
        if stopped or processed < total:
            self.head.setText(
                _("Ремонт остановлен: обработано {p} из {t} секторов").format(
                    p=processed, t=total
                )
            )
        elif failed:
            self.head.setText(
                _("Завершено с ошибками: не удалось обработать {f} секторов").format(
                    f=failed
                )
            )
        else:
            self.head.setText(_("✓ Готово: секторы отремонтированы"))
        self.body.setText(
            _("Что изменилось:\n• Отремонтировано резервными: {r}\n"
              "• Пропущено: {s}\n• Не удалось: {f}").format(
                r=remapped, s=skipped, f=failed
            )
        )


# ---------------------------------------------------------------------------
# wizard
# ---------------------------------------------------------------------------

class RemapWizard(GuidedWizard):
    """5-шаговый мастер ремапа. `open_copy_wizard` — открыть мастер копирования."""

    open_copy_wizard = pyqtSignal()
    run_finished = pyqtSignal()

    def __init__(
        self,
        device: str,
        serial: str,
        sectors: list[int],
        *,
        model: str = "",
        providers: Optional[dict[str, Callable]] = None,
        op_mode_mgr=None,
        manual_required: bool = True,
        media_state: str = "",
        media_mark: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        checks = _ChecksStep({})
        merged = _default_providers(
            device, serial, checks.no_backup_acknowledged,
            op_mode_mgr=op_mode_mgr, manual_required=manual_required)
        merged.update(providers or {})
        checks._p = merged

        run = _RunStep(list(sectors), merged)
        result = _ResultStep()
        steps = [
            _IntroStep(len(sectors), model),
            checks,
            _ConfirmStep(list(sectors), merged),
            run,
            result,
        ]
        super().__init__(_("Ремонт повреждённых секторов"), steps, parent)
        self._device = device
        self._serial = serial
        self._media_state = media_state
        self._media_mark = media_mark
        self._run_step = run
        self._result_step = result
        self._cancel_timer: Optional[QTimer] = None
        self._cancel_pending = False
        self._cancel_logged = False
        self._cancel_was_partial = False  # stop был взведён ДО запроса отмены
        self._cancel_partial_captured = False  # фиксируем один раз, на 1-м запросе
        self.run_finished.connect(self._on_run_finished)

    def _on_run_finished(self) -> None:
        if self._cancel_pending or not self.isVisible():
            # отмена в процессе: не переходить к итогу — навигация мертва,
            # повторный заход на RunStep рестартовал бы ремонт.
            return
        self._record_run()
        self._result_step.fill(
            self._run_step._results,
            len(self._run_step._sectors),
            self._run_step._stop.is_set(),
        )
        self.go_to(4)

    def _record_run(self) -> None:
        """Итог ремонта — в историю действий (kind "remap").

        Не пишем, если ни один сектор не дошёл до helper'а: отмена до
        запуска или отказы (pkexec/ручной режим) на всех LBA — действие
        не выполнялось, а res.error — не его результат."""
        run = self._run_step
        payloads = [
            r.get("result") for r in (run._results or [])
            if isinstance(r, dict) and isinstance(r.get("result"), dict)
        ]
        executed = [res for res in payloads if not res.get("error")]
        if not executed:
            return
        items = [
            it for res in executed for it in (res.get("results") or [])
            if isinstance(it, dict)
        ]
        remapped = sum(1 for it in items if it.get("action") == "remapped")
        skipped = sum(
            1 for it in items
            if str(it.get("action") or "").startswith("skipped"))
        # Как в итоге мастера: ошибка верхнего уровня считается
        # неудачей сектора наравне с per-LBA action=failed.
        failed = (
            sum(1 for it in items if it.get("action") == "failed")
            + sum(1 for res in payloads if not res.get("ok"))
        )
        total = len(run._sectors or [])
        processed = len(run._results or [])
        if run._stop.is_set() or processed < total:
            outcome = "aborted"
        elif failed:
            outcome = "failed"
        else:
            outcome = "passed"
        from core.check_recorder import record_check
        record_check(
            self._device, "remap", outcome, {
                "sectors": total,
                "processed": processed,
                "remapped": remapped,
                "skipped": skipped,
                "failed": failed,
            },
            media_mark=getattr(self, "_media_mark", "") or None,
            media_state=getattr(self, "_media_state", "") or None)

    def _request_cancel(self) -> bool:
        """Просьба закрыться. True → закрывать сразу; False → поток ещё жив,
        окно скрыто и реальный reject придёт по таймеру после его завершения
        (без join в UI-потоке — интерфейс не морозится)."""
        run = self._run_step
        # «Остановить» пользователя vs наш собственный _stop.set() ниже:
        # аудит отмены должен видеть состояние ДО запроса отмены. Фиксируем
        # один раз — повторный вызов прочитал бы уже взведённый _stop.
        if not self._cancel_partial_captured:
            self._cancel_was_partial = run._stop.is_set()
            self._cancel_partial_captured = True
        run._stop.set()
        t = run._thread
        if t is None or not t.is_alive():
            return True
        self._cancel_pending = True
        # НЕ вызывать hide(): для модального exec() скрытие завершает цикл —
        # вызывающий код удалил бы диалог пока поток жив (RuntimeError).
        # Окно остаётся видимым с заблокированными кнопками.
        self.cancel_button.setEnabled(False)
        self.cancel_button.setText(_("Завершение текущей операции…"))
        self.back_button.setEnabled(False)
        self.next_button.setEnabled(False)
        if self._cancel_timer is None:
            self._cancel_timer = QTimer(self)
            self._cancel_timer.setInterval(200)
            self._cancel_timer.timeout.connect(self._finish_cancel)
        self._cancel_timer.start()
        return False

    def _clear_cancel_state(self) -> None:
        """Снять отложенную отмену: таймер остановлен, pending сброшен.

        Без этого reject() на мёртвом потоке закрыл бы окно, а живой таймер
        вызвал бы _finish_cancel → второй finished-сигнал."""
        if self._cancel_timer is not None:
            self._cancel_timer.stop()
        self._cancel_pending = False

    def _log_cancel_outcome(self) -> None:
        """Аудит отмены: сделанные ремапы не должны теряться молча.

        Защита: однократно (closeEvent→reject не дублирует), только при
        реальной неполноте (успешный прогон — не «cancelled»), и никогда
        не падает — исключение здесь повесило бы диалог до reject()."""
        if self._cancel_logged:
            return
        self._cancel_logged = True
        try:
            run = self._run_step
            if run._thread is None:
                return  # отмена до запуска ремонта — аудировать нечего
            results = run._results if isinstance(run._results, list) else []
            total = len(run._sectors or [])
            processed = len(results)
            if processed >= total and not self._cancel_was_partial:
                return  # всё отработало — «cancelled» писать неправда
            remapped = sum(
                1
                for r in results
                if isinstance(r, dict)
                for it in (
                    (r.get("result") or {}).get("results", [])
                    if isinstance(r.get("result"), dict)
                    else []
                )
                if isinstance(it, dict) and it.get("action") == "remapped"
            )
            logger.warning(
                "remap wizard cancelled: processed %d of %d sectors, %d remapped",
                processed, total, remapped,
            )
        except Exception:
            logger.exception("remap cancel outcome logging failed")

    def _finish_cancel(self) -> None:
        t = self._run_step._thread
        if t is not None and t.is_alive():
            return  # поток ещё внутри вызова — ждём следующий тик
        self._clear_cancel_state()
        self._log_cancel_outcome()
        super().reject()

    def reject(self) -> None:
        if self._request_cancel():
            self._clear_cancel_state()
            self._log_cancel_outcome()
            super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802 — Qt API
        if self._request_cancel():
            self._clear_cancel_state()
            self._log_cancel_outcome()
            super().closeEvent(event)
        else:
            event.ignore()  # окно уже скрыто; закроется после потока
