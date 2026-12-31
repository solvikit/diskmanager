"""ui/wizards/badblocks_wizard.py — мастер проверки записью без потери данных (W3.2).

5 шагов по правилу текстов мастеров (макет flows/f_badblocks_1.png):
1. Что сделаем + чем рискуете.
2. Проверки безопасности (системный диск / отвечает / разделы отключены / копия).
3. Подтверждение: ввод слова ПРОВЕРКА.
4. Журнал проверки + «Остановить».
5. Итог.

Проверка НЕ разрушает данные: в каждый участок пишется тестовый шаблон,
читается обратно, затем исходное содержимое восстанавливается. Найденные
плохие участки helper дописывает в файл поверхности диска — их увидит
мастер ремонта секторов.

Все внешние действия (монты, unmount через udisksctl без root, запуск и
опрос проверки) приходят через `providers` — в тестах подменяются.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QCheckBox,
    QLabel,
    QLineEdit,
    QMessageBox,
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
from ui.widgets.message_box import question as _confirm_q

logger = logging.getLogger(__name__)

_SYSTEM_MPS = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var"}
_CONFIRM_WORD = N_("ПРОВЕРКА")
# [ASSUMED] приблизительная оценка: три прохода по ~30 МБ/с — уточнить по
# первому реальному прогону (см. UX_V1_IMPLEMENTATION_PLAN W3.2).
_ESTIMATE_BYTES_PER_SEC = 30 * 1024 * 1024
_ESTIMATE_PASSES = 3


def estimate_seconds(size_bytes: int) -> int:
    """Приблизительная длительность проверки в секундах (3 прохода, ~30 МБ/с)."""
    if size_bytes <= 0:
        return 0
    return int(size_bytes / _ESTIMATE_BYTES_PER_SEC * _ESTIMATE_PASSES)


def format_estimate(size_bytes: int) -> str:
    """Человекочитаемая приблизительная оценка длительности."""
    seconds = estimate_seconds(size_bytes)
    if seconds <= 0:
        return _("несколько часов (точнее сказать нельзя)")
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    if hours <= 0:
        return _("приблизительно {m} мин").format(m=max(1, minutes))
    if minutes == 0:
        return _("приблизительно {h} ч").format(h=hours)
    return _("приблизительно {h} ч {m} мин").format(h=hours, m=minutes)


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


def _err_text(code: str) -> str:
    """Человекочитаемый код отказа helper'а; незнакомый — как есть."""
    return {
        "media_changed": _("носитель на этом месте сменился — если вы меняли "
                           "карту, откройте мастер заново"),
    }.get(code, code)


def _default_providers(device: str, serial: str,
                       media_state: str = "", media_mark: str = "",
                       op_mode_mgr=None, manual_required: bool = True) -> dict:
    return {
        # badblocks -n пишет паттерном на весь диск: только ручной режим
        # (паттерн ResetWizard; manual_mode_only=False отключает гейт).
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
        "start_scan": lambda: privileged_helper.badblocks_start_via_helper(
            device, serial,
            media_state=media_state or None,
            # Пустая метка — тоже значение: помощник сверяет её как есть.
            media_mark=media_mark),
        "status_scan": lambda: privileged_helper.badblocks_status_via_helper(),
        "stop_scan": lambda expect_pid=None: (
            privileged_helper.badblocks_stop_via_helper(expect_pid=expect_pid)
        ),
        "clear_scan": lambda: privileged_helper.badblocks_clear_via_helper(),
    }


# ---------------------------------------------------------------------------
# steps
# ---------------------------------------------------------------------------

class _IntroStep(WizardStep):
    title = _("Что это и чем рискуете")

    def __init__(self, model: str, size_bytes: int,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        head = QLabel(_("Что сделаем"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)
        text = QLabel(
            _(
                "Программа запишет в каждый участок диска тестовые данные и "
                "прочитает их обратно — так находят места, которые плохо "
                "записываются, до того как туда попадут ваши файлы. Ваши "
                "данные не удаляются: после проверки участка его содержимое "
                "восстанавливается. Это займёт {estimate}."
            ).format(estimate=format_estimate(size_bytes))
        )
        text.setWordWrap(True)
        lay.addWidget(text)
        lay.addWidget(
            risk_box(
                _("Чем рискуете"),
                [
                    _(
                        "Проверка долго и сильно нагружает диск. Если диск уже "
                        "слабый, он может отказать прямо во время проверки — "
                        "тогда данные придётся спасать."
                    ),
                    _(
                        "Во время проверки компьютер будет работать медленнее. "
                        "Нельзя выключать компьютер и отсоединять диск."
                    ),
                    _(
                        "Проверка находит плохие места, но не чинит их — "
                        "починить их можно следующим шагом, мастером ремонта "
                        "секторов."
                    ),
                ],
                tone="warn",
            )
        )
        note = QLabel(
            _(
                "Чего мы не сделаем никогда: не тронем системный диск и диск, "
                "подключённый через USB-переходник — там запись искажается."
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
            _("Продолжить без копии: я понимаю, что диск может отказать во время проверки")
        )
        self.consent_box.toggled.connect(lambda _v: self.changed.emit())
        lay.addWidget(self.consent_box)

        self.hint = QLabel(
            _(
                "Пока разделы подключены, дальше нельзя: система может писать "
                "на диск одновременно с проверкой и исказить результат. "
                "Системный диск проверять нельзя совсем — загрузитесь с флешки."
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
                else _("Это системный диск — проверять нельзя"),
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
    next_text = _("Начать проверку")

    def __init__(self, device: str, model: str, size_bytes: int,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)

        head = QLabel(_("Что будет проверено"))
        head.setStyleSheet("font-weight: 700;")
        lay.addWidget(head)
        desc = QLabel(
            _(
                "Диск «{name}» целиком, {size:.0f} ГБ. Все три прохода займут "
                "{estimate} — оценка приблизительная: слабые места диск "
                "перечитывает дольше."
            ).format(
                name=model or device,
                size=size_bytes / 10**9,
                estimate=format_estimate(size_bytes),
            )
        )
        desc.setWordWrap(True)
        lay.addWidget(desc)
        lay.addWidget(
            risk_box(
                _("Не прерывайте проверку"),
                [
                    _(
                        "Программа пишет в каждый участок и сразу "
                        "восстанавливает данные. Внезапное отключение питания "
                        "посередине участка может оставить в нём тестовые "
                        "данные вместо ваших."
                    )
                ],
                tone="danger",
            )
        )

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

    def can_continue(self) -> bool:
        return self.confirm_edit.text().strip().upper() == _(_CONFIRM_WORD)


class _RunStep(WizardStep):
    title = _("Проверка")
    next_text = _("Остановить")

    log_line = pyqtSignal(str)
    progress_value = pyqtSignal(int)

    def __init__(self, providers: dict, poll_interval: float = 2.0,
                 stop_timeout: float = 90.0,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._p = providers
        self._poll = poll_interval
        self._stop_timeout = stop_timeout
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._started = False
        self._stop_result: Optional[dict] = None
        self._reported_unknown = False
        self._run_pid: Optional[int] = None
        self._stop_req = 0  # ++ на каждый клик «Остановить» — детект повтора
        self._cancelled = threading.Event()  # диалог закрыт — гасить опрос
        self.result: Optional[dict] = None

        lay = QVBoxLayout(self)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        lay.addWidget(self.progress)
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        lay.addWidget(self.log_view, 1)
        self.log_line.connect(self.log_view.append)
        self.progress_value.connect(self.progress.setValue)
        note = QLabel(
            _(
                "Не выключайте компьютер и не отсоединяйте диск. Остановить "
                "можно в любой момент: уже проверенная часть диска останется "
                "нетронутой."
            )
        )
        note.setWordWrap(True)
        lay.addWidget(note)

    def on_enter(self) -> None:
        # Однократный запуск на сессию мастера: «Назад» к этому шагу после
        # завершения не должен запускать проверку заново и не должен
        # показывать «Остановить» — иначе клик убьёт ЧУЖУЮ проверку.
        # Промежуточный итог (running=True) — не финал: «Остановить»
        # остаётся доступной для повтора.
        if self._started:
            if self._result_final():
                self.next_text = None  # шаг завершён — обычный «Далее»
                self.changed.emit()
            return
        self._started = True
        self._stop.clear()
        self.result = None
        self._stop_result = None
        self._reported_unknown = False
        self.progress.setValue(0)
        self.log_view.clear()
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def can_continue(self) -> bool:
        # «Остановить» должна быть доступна во время работы.
        return True

    def can_go_back(self) -> bool:
        # Пока проверка идёт (включая промежуточный итог stop_timeout) —
        # назад нельзя: там ChecksStep с «Отключить разделы».
        return self._result_final()

    def _result_final(self) -> bool:
        """Финальный итог — проверка завершена. running=True (stop_timeout) —
        промежуточный: проверка жива, наблюдение и повторная остановка идут."""
        r = self.result
        return r is not None and r.get("running") is not True

    def _is_foreign_run(self, st: dict) -> bool:
        """status называет pid другого worker'а — это уже не наша проверка.
        Консервативно: наш pid известен, а их pid не назван — чужой."""
        if self._run_pid is None:
            return False  # свой pid неизвестен — сверить не с чем
        pid = st.get("pid")
        if pid is None:
            return True
        try:
            return int(pid) != self._run_pid
        except (TypeError, ValueError):
            return True

    def _is_foreign_terminal(self, st: dict) -> bool:
        """Терминальный итог с pid другой сессии — чужой результат (наша
        проверка завершилась, после неё запустили и закончили новую).
        pid отсутствует → старый формат статуса, проверить нечем — принимаем."""
        if self._run_pid is None:
            return False
        pid = st.get("pid")
        if pid is None:
            return False
        try:
            return int(pid) != self._run_pid
        except (TypeError, ValueError):
            return True

    def on_next(self) -> bool:
        if self._result_final():
            return True  # проверка завершена — просто перейти к итогу
        # Проверка сессии и отправка stop — в рабочем потоке: status через
        # pkexec может занимать десятки секунд, GUI-поток блокировать нельзя.
        self._stop_req += 1
        self._stop.set()
        self._append(f"— {_('Останавливаю…')}")
        return False  # не переходим дальше — это стоп-кнопка

    def cancel(self) -> None:
        """Диалог закрыт — гасить фоновый опрос (сама проверка продолжается)."""
        self._cancelled.set()
        self._stop.set()

    def _send_stop(self) -> None:
        if self._run_pid is None:
            # pid нашего запуска неизвестен — без expect-pid хелпер убил бы
            # любую текущую сессию; слепой stop не отправляем.
            self._stop_result = {"ok": False, "error": "session_unknown"}
            self._append(
                _(
                    "Не удалось подтвердить, что проверка ещё наша — "
                    "остановку не отправил."
                )
            )
            return
        try:
            # expect-pid: helper откажет, если сессия сменилась на чужую —
            # так даже слепой stop безопасен.
            self._stop_result = self._p["stop_scan"](self._run_pid)
        except Exception as exc:
            self._stop_result = {"ok": False, "error": str(exc)}
        if isinstance(self._stop_result, dict) and self._stop_result.get("error"):
            self._append(
                _("Не удалось отправить команду остановки: {e}").format(
                    e=self._stop_result["error"]
                )
            )

    def _stop_orphan(self) -> None:
        """Гашение прогона, осиротевшего при закрытии во время старта.

        expect-pid позволяет хелперу отказать чужой сессии. Отказ
        авторизации — один повтор (первый диалог могли закрыть вместе с
        окном); дальше молча уходим — навязчивых запросов не делаем, а
        хуже от отказа не станет: сессию сверяет хелпер.
        """
        for _attempt in range(2):
            try:
                self._send_stop()
            except RuntimeError:
                break  # C++-объект шага уже удалён — журнал недоступен
            res = self._stop_result
            if not (isinstance(res, dict)
                    and "auth_denied" in str(res.get("error") or "")):
                break

    def _work(self) -> None:
        # Precheck мог устареть: режим переключают в любой момент — право
        # на запись перепроверяем непосредственно перед стартом проверки.
        if not self._p["manual_ok"]():
            self.result = {"ok": False, "error": "manual_mode_off"}
            self._append(_("Прервано: ручной режим отключён — включите "
                           "его в «Настройках» и запустите заново."))
            self._finish()
            return
        res = self._p["start_scan"]()
        if not isinstance(res, dict) or not res.get("ok"):
            self.result = res if isinstance(res, dict) else {"ok": False}
            self._append(
                _("Не удалось запустить проверку: {e}").format(
                    e=_err_text(str(self.result.get("error", "unknown")))
                )
            )
            self._finish()
            return
        try:
            self._run_pid = int(res["pid"]) if res.get("pid") is not None else None
        except (TypeError, ValueError):
            self._run_pid = None
        if self._cancelled.is_set():
            # Диалог закрыли ДО подтверждения старта — в отличие от
            # закрытия посреди проверки это решение неосознанное: окно
            # авторизации могло остаться, и позднее введённый пароль
            # оставил бы многочасовую проверку без наблюдателя. Поэтому
            # именно здесь сироту гасим; закрытие ПОСЛЕ подтверждённого
            # старта проверку по-прежнему не останавливает (см. цикл).
            self._stop_orphan()
            return
        self._append(_("Проверка запущена. Это надолго — можно свернуть окно."))
        last_percent = -1
        while not self._cancelled.is_set():
            while not self._stop.is_set() and not self._cancelled.is_set():
                st = self._poll_status()
                if st.get("ok") and st.get("running") is True:
                    if self._is_foreign_run(st):
                        # Наша проверка уже ушла — сессию занял другой
                        # запуск; чужой прогресс показывать нельзя.
                        self.result = {
                            "ok": True, "running": False,
                            "note": "stale_session",
                        }
                        break
                    pct = st.get("percent")
                    if pct is not None and int(float(pct)) != last_percent:
                        last_percent = int(float(pct))
                        self.progress_value.emit(last_percent)
                        self._append(_("Проверено {p}%").format(p=last_percent))
                elif st.get("ok") and st.get("running") is False:
                    if self._is_foreign_terminal(st):
                        # Итог принадлежит другому прогону — сессию заняла
                        # проверка, запущенная после нашей.
                        self.result = {"ok": True, "running": False,
                                       "note": "stale_session"}
                    else:
                        self.result = st
                    break
                else:
                    # «неизвестно» (отказ/таймаут опроса) — не завершение:
                    # продолжаем опрашивать, пока пользователь не остановит.
                    if not self._reported_unknown:
                        self._reported_unknown = True
                        self._append(
                            _("Нет ответа о ходе проверки — продолжаю опрашивать…")
                        )
                self._stop.wait(self._poll)
            if self._cancelled.is_set() or self._result_final():
                break
            # «Остановить»: проверка сессии и отправка — здесь, не в GUI.
            sent_req = self._stop_req
            st = self._poll_status()
            if st.get("ok") and st.get("running") is False:
                if self._is_foreign_terminal(st):
                    self.result = {"ok": True, "running": False,
                                   "note": "stale_session"}
                else:
                    self.result = st  # завершилась сама
                break
            if st.get("ok") and st.get("running") is True \
                    and self._is_foreign_run(st):
                self.result = {
                    "ok": True, "running": False, "note": "stale_session",
                }
                self._append(
                    _("Сейчас идёт другая проверка — остановить её нельзя.")
                )
                break
            # Статус неизвестен/ошибка или та же проверка — stop всё равно
            # безопасен: хелпер сверяет expect-pid с сессией.
            self._send_stop()
            # badblocks -n восстанавливает текущий участок перед выходом —
            # ждём ПОДТВЕРЖДЁННОГО завершения, а не синтезируем его.
            deadline = time.monotonic() + self._stop_timeout
            while (time.monotonic() < deadline
                    and not self._cancelled.is_set()):
                if self._stop_req != sent_req:
                    # повторный клик «Остановить» — переотправка, окно заново
                    sent_req = self._stop_req
                    self._send_stop()
                    deadline = time.monotonic() + self._stop_timeout
                st = self._poll_status()
                if st.get("ok") and st.get("running") is False:
                    if self._is_foreign_terminal(st):
                        self.result = {"ok": True, "running": False,
                                       "note": "stale_session"}
                    else:
                        self.result = st
                    break
                if st.get("ok") and st.get("running") is True \
                        and self._is_foreign_run(st):
                    self.result = {
                        "ok": True, "running": False,
                        "note": "stale_session",
                    }
                    self._append(
                        _("Сейчас идёт другая проверка — остановить её нельзя.")
                    )
                    break
                time.sleep(min(0.5, self._poll))
            if self._cancelled.is_set() or self._result_final():
                break
            # Не дождались: проверка фактически жива — это ПРОМЕЖУТОЧНЫЙ
            # итог. Опрос продолжается и «Остановить» остаётся для повтора.
            self.result = {
                "ok": True,
                "running": True,
                "note": "stop_timeout",
                "error": (self._stop_result or {}).get("error"),
            }
            self._stop.clear()
            # клик в зазоре между таймаутом и сбросом — не терять:
            if self._stop_req != sent_req:
                self._stop.set()
            self._finish()  # итог покажет «не удалось остановить», поток жив
        if not self._cancelled.is_set():
            self._finish()

    def _poll_status(self) -> dict:
        try:
            st = self._p["status_scan"]()
        except Exception:
            st = None
        return st if isinstance(st, dict) else {"ok": False}

    def _finish(self) -> None:
        wiz = self._wizard
        if wiz is not None:
            try:
                wiz.run_finished.emit()
            except (AttributeError, RuntimeError):
                # RuntimeError — C++-объект мастера уже удалён (закрыт).
                pass

    def _append(self, line: str) -> None:
        self.log_line.emit(line)


class _ResultStep(WizardStep):
    title = _("Итог")

    def __init__(self, providers: Optional[dict] = None,
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._p = providers or {}
        lay = QVBoxLayout(self)
        self.head = QLabel()
        self.head.setStyleSheet("font-weight: 700; font-size: 15px;")
        lay.addWidget(self.head)
        self.body = QLabel()
        self.body.setWordWrap(True)
        lay.addWidget(self.body)
        self._box_host = QVBoxLayout()
        lay.addLayout(self._box_host)
        self.clear_button = QPushButton(_("Очистить состояние проверки"))
        self.clear_button.setVisible(False)
        self.clear_button.clicked.connect(self._on_clear_clicked)
        lay.addWidget(self.clear_button)
        lay.addStretch(1)
        # в тестах подменяется — подтверждение потери сохранённого списка
        self._confirm_clear = self._ask_clear

    def _ask_clear(self) -> bool:
        answer = _confirm_q(
            self,
            _("Очистка состояния проверки"),
            _(
                "Сохранённый список найденных мест прошлой проверки будет "
                "удалён и НЕ попадёт на карту диска. Продолжить?"
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return answer == QMessageBox.StandardButton.Yes

    def _on_clear_clicked(self) -> None:
        if not self._confirm_clear():
            return
        clear = self._p.get("clear_scan")
        try:
            res = clear() if clear else {"error": "unavailable"}
        except Exception as exc:
            res = {"error": str(exc)}
        if isinstance(res, dict) and res.get("ok"):
            self.clear_button.setVisible(False)
            self._box_host.addWidget(
                risk_box(
                    _("Состояние проверки очищено"),
                    [
                        _(
                            "Сохранённый список найденных мест удалён — "
                            "можно начать новую проверку."
                        )
                    ],
                    tone="ok",
                )
            )
        else:
            err = res.get("error", "unknown") if isinstance(res, dict) else "unknown"
            self._box_host.addWidget(
                risk_box(
                    _("Не удалось очистить состояние"),
                    [_("Причина: {e}").format(e=err)],
                    tone="warn",
                )
            )

    def fill(self, result: Optional[dict]) -> None:
        while self._box_host.count():
            item = self._box_host.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        result = result or {}
        pending = bool(result.get("import_pending"))
        # «Очистить» — путь выхода из вечного pending/import_failed:
        # удаляет сохранённый список и статус (с подтверждением потери).
        self.clear_button.setVisible(
            (pending or result.get("error") == "import_failed")
            and self._p.get("clear_scan") is not None
        )
        if not result.get("ok"):
            self.head.setText(_("Проверка не выполнена"))
            if result.get("error") == "import_failed":
                self.body.setText(
                    _(
                        "Не удалось сохранить список найденных мест от прошлой "
                        "проверки — новую не запускаю, чтобы не потерять его. "
                        "Если ошибка повторяется — очистите состояние проверки "
                        "и запустите её заново."
                    )
                )
            else:
                self.body.setText(
                    _("Причина: {e}").format(
                        e=_err_text(str(result.get("error", "unknown"))))
                )
            return
        note = result.get("note")
        bad = result.get("bad_blocks") or 0
        stopped = bool(result.get("stop_requested")) or note == "stopped_by_user"
        exit_code = result.get("exit_code")
        if note == "stop_timeout":
            if result.get("error"):
                self.head.setText(_("Не удалось остановить — проверка продолжается"))
                self.body.setText(
                    _(
                        "Команда остановки не выполнена: {e}. Проверка идёт — "
                        "не отсоединяйте диск."
                    ).format(e=result["error"])
                )
            else:
                self.head.setText(_("Проверка ещё останавливается…"))
                self.body.setText(
                    _(
                        "Диск завершает восстановление последнего проверенного "
                        "участка — не отсоединяйте его. Эта страница обновится "
                        "сама, когда проверка завершится."
                    )
                )
            return
        if stopped:
            self.head.setText(_("Проверка остановлена"))
            self.body.setText(
                _("Плохих участков найдено до остановки: {n}").format(n=bad)
            )
            if pending:
                self._pending_box()
            return
        if note == "stale_session" or (exit_code is None and note != "finished"):
            self.head.setText(_("Проверка прервана"))
            self.body.setText(
                _(
                    "Процесс завершился без отчёта — результат может быть "
                    "неполным. Плохих участков найдено: {n}"
                ).format(n=bad)
            )
            if pending:
                self._pending_box()
            return
        if exit_code not in (None, 0):
            self.head.setText(_("Проверка завершилась с ошибкой"))
            self.body.setText(
                _("Код завершения: {c}\n• Плохих участков найдено: {n}").format(
                    c=exit_code, n=bad
                )
            )
            if pending:
                self._pending_box()
            return
        if bad:
            self.head.setText(
                _("Найдены участки, которые плохо записываются: {n}").format(n=bad)
            )
        else:
            self.head.setText(_("✓ Проверка завершена: плохих участков не найдено"))
        lines = [
            _("Проверено участков с плохой записью: {n}").format(n=bad),
        ]
        self.body.setText("\n".join(f"• {ln}" for ln in lines))
        if bad:
            self._box_host.addWidget(
                risk_box(
                    _("Что дальше"),
                    [
                        # при pending список ещё НЕ на карте — не утверждаем
                        # обратное рядом с предупреждением ниже
                        _(
                            "Найденные места уже записаны на карту поверхности "
                            "диска — их можно отремонтировать мастером «Ремонт "
                            "повреждённых секторов»."
                        )
                        if not pending
                        else _(
                            "Список найденных мест сохранён, но ещё не записан "
                            "на карту диска — см. предупреждение ниже."
                        ),
                        _(
                            "Если таких мест много или они появляются снова — "
                            "диск пора менять. Сначала сделайте копию данных."
                        ),
                    ],
                    tone="warn",
                )
            )
        else:
            self._box_host.addWidget(
                risk_box(
                    _("Что дальше"),
                    [
                        _(
                            "Повторяйте проверку примерно раз в полгода или "
                            "после сбоев питания — так плохие места находят "
                            "раньше ваших файлов."
                        )
                    ],
                    tone="ok",
                )
            )
        if pending:
            self._pending_box()

    def _pending_box(self) -> None:
        self._box_host.addWidget(
            risk_box(
                _("Внимание"),
                [
                    _(
                        "Список найденных мест пока не записан на карту "
                        "диска — он сохранён и будет добавлен автоматически "
                        "при следующей проверке. Если предупреждение "
                        "повторяется — очистите состояние кнопкой ниже и "
                        "запустите проверку заново."
                    )
                ],
                tone="warn",
            )
        )


# ---------------------------------------------------------------------------
# wizard
# ---------------------------------------------------------------------------

class BadblocksWizard(GuidedWizard):
    """5-шаговый мастер проверки записью. `open_copy_wizard` — открыть мастер копирования."""

    open_copy_wizard = pyqtSignal()
    run_finished = pyqtSignal()

    def __init__(
        self,
        device: str,
        serial: str,
        *,
        model: str = "",
        size_bytes: int = 0,
        providers: Optional[dict[str, Callable]] = None,
        poll_interval: float = 2.0,
        stop_timeout: float = 90.0,
        op_mode_mgr=None,
        manual_required: bool = True,
        media_state: str = "",
        media_mark: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        merged = _default_providers(
            device, serial, media_state=media_state, media_mark=media_mark,
            op_mode_mgr=op_mode_mgr, manual_required=manual_required)
        merged.update(providers or {})

        run = _RunStep(merged, poll_interval=poll_interval, stop_timeout=stop_timeout)
        result = _ResultStep(merged)
        steps = [
            _IntroStep(model, size_bytes),
            _ChecksStep(merged),
            _ConfirmStep(device, model, size_bytes),
            run,
            result,
        ]
        super().__init__(_("Проверка записью без потери данных"), steps, parent)
        self._device = device
        self._serial = serial
        self._media_state = media_state
        self._media_mark = media_mark
        self._run_step = run
        self._result_step = result
        self.run_finished.connect(self._on_run_finished)

    def _on_run_finished(self) -> None:
        self._record_run(self._run_step.result)
        self._result_step.fill(self._run_step.result)
        self.go_to(4)

    def _record_run(self, res) -> None:
        """Итог проверки — в историю (проверка ещё идёт при stop_timeout — не пишем)."""
        res = res or {}
        note = res.get("note")
        if not res.get("ok") or note == "stop_timeout":
            return
        bad = res.get("bad_blocks") or 0
        code = res.get("exit_code")
        if res.get("stop_requested") or note in ("stopped_by_user", "stale_session"):
            outcome = "aborted"
        elif code not in (None, 0):
            outcome = "failed"
        else:
            outcome = "failed" if bad else "passed"
        from core.check_recorder import record_check
        record_check(self._device, "badblocks", outcome,
                     {"bad_blocks": bad, "exit_code": code},
                     media_mark=getattr(self, "_media_mark", "") or None,
                     media_state=getattr(self, "_media_state", "") or None)

    # Закрытие мастера гасит фоновый опрос — иначе поток живёт часами.
    # Сама проверка при этом продолжается: она управляется хелпером.

    def closeEvent(self, event) -> None:
        self._run_step.cancel()
        super().closeEvent(event)

    def reject(self) -> None:
        self._run_step.cancel()
        super().reject()

    def accept(self) -> None:
        self._run_step.cancel()
        super().accept()
