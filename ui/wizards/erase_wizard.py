"""ui/wizards/erase_wizard.py — мастер безвозвратного стирания диска.

Шаги: чем рискуете → проверки и подтверждение → стирание → итог.
Подтверждение — последние знаки серийного номера: так человек сверяет, что
выбран именно тот диск. Все запреты ещё раз проверяет helper.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from core import mount_guard, privileged_helper
from core.check_explain import explain
from core.check_recorder import record_check
from core.i18n import _
from core.mounts import lsblk_mounts
from core.sleep_inhibit import SleepInhibitor
from ui.widgets import surface_scan_panel as _workers
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.status_line import StatusLine
from ui.widgets.wizard import GuidedWizard, WizardStep, check_row, risk_box

_SYSTEM_MPS = {"/", "/boot", "/boot/efi", "/home", "/usr", "/var"}
_TAIL = 4       # сколько знаков серийного номера вводит человек


def _error_text(code: str) -> str:
    return {
        "system_disk_blocked": _("Это системный диск — стирать его нельзя."),
        "device_mounted": _("Разделы диска снова подключены. Отключите их и повторите."),
        "device_busy": _("Диск занят другой программой, проверкой, RAID, LVM или "
                         "шифрованием. Освободите его и повторите."),
        "serial_mismatch": _("Под этим именем теперь другой диск. Ничего не стёрто."),
        "size_mismatch": _("Под этим именем теперь другой диск. Ничего не стёрто."),
        "device_changed": _("Под этим именем теперь другой диск. Ничего не стёрто."),
        "media_changed": _("Носитель на этом месте сменился. Ничего не стёрто. "
                           "Если вы меняли карту — откройте мастер заново."),
        "serial_unknown": _("Диск не назвал серийный номер, поэтому стирание "
                            "запрещено: можно перепутать диски."),
        "op_mode_blocked": _("Стирание работает только в ручном режиме."),
        "helper_auth_cancelled": _("Пароль не введён. Ничего не стёрто."),
        "helper_auth_denied": _("Пароль не принят. Ничего не стёрто."),
    }.get(code, _("Стирание не запустилось: {e}").format(e=code or "—"))


class EraseWorker(QThread):
    progress = pyqtSignal(object, object)      # байты: больше 2 ГБ, int не вмещает
    done = pyqtSignal(object)

    def __init__(self, start_fn) -> None:
        super().__init__()
        self._start_fn = start_fn
        self._proc = None
        self._stop = False

    def stop(self) -> None:
        """Попросить helper остановиться: он следит за своим stdin."""
        self._stop = True
        proc = self._proc
        if proc is not None:
            try:
                proc.stdin.close()
            except (OSError, ValueError):
                pass

    def run(self) -> None:
        try:
            self.done.emit(self._run())
        except Exception as exc:  # noqa: BLE001 — мастер обязан узнать об исходе
            self.stop()
            self.done.emit({"error": str(exc)})

    def _run(self) -> dict:
        proc = self._start_fn()
        if isinstance(proc, dict):
            return proc
        self._proc = proc
        if self._stop:
            self.stop()
        last: dict = {}
        started = False
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            if "progress" in msg:
                started = True
                self.progress.emit(msg["progress"], msg.get("failed", 0))
            else:
                last = msg
        rc = proc.wait()
        if last:
            return last
        if started:        # helper убит посреди работы
            return {"started": True, "error": "stopped"}
        return {"error": {126: "helper_auth_cancelled",
                          127: "helper_auth_denied"}.get(rc, f"exit {rc}")}


class _RiskStep(WizardStep):
    title = _("Чем рискуете")

    def __init__(self, name: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        text = QLabel(_(
            "Программа заполнит нулями весь диск «{name}»: все разделы, файлы "
            "и системы на нём исчезнут. На больших дисках это занимает много "
            "часов.").format(name=name))
        text.setWordWrap(True)
        lay.addWidget(text)
        lay.addWidget(risk_box(_("Вернуть данные будет нельзя"), [
            _("Ни эта, ни другая программа не восстановит стёртое. Сначала "
              "скопируйте всё нужное на другой диск."),
            _("Если остановить стирание на середине, старые данные частично "
              "останутся, но диск уже не будет открываться."),
            _("SSD и флешки держат запасные ячейки, до которых программа не "
              "достаёт. Там могут остаться обрывки старых данных. Для "
              "секретных данных этого стирания мало."),
        ], tone="danger"))
        lay.addStretch(1)


class _ConfirmStep(WizardStep):
    title = _("Проверки и подтверждение")
    next_text = _("Стереть безвозвратно")

    def __init__(self, device: str, serial: str, size: int, name: str,
                 providers: dict, identity: str = "",
                 parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._p = providers
        self._device = device
        self._serial = serial.strip()
        self._identity = identity
        self._size = size
        self._ok = False
        self._mounts: list = []
        lay = QVBoxLayout(self)
        info = QLabel(_("Диск: {name}, {size:.0f} ГБ, {dev}\n"
                        "Серийный номер: {serial}").format(
            name=name, size=size / 10**9, dev=device, serial=self._serial or "—"))
        info.setWordWrap(True)
        info.setStyleSheet("font-weight: 700;")
        lay.addWidget(info)
        self._rows_host = QWidget()
        QVBoxLayout(self._rows_host).setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._rows_host)
        self.consent = QCheckBox(_("Нужные данные скопированы, остальное можно уничтожить"))
        self.consent.toggled.connect(lambda _v: self.changed.emit())
        lay.addWidget(self.consent)
        if len(self._serial) >= _TAIL:
            label = QLabel(_("Введите последние {n} знака серийного номера — "
                             "сверьте их с наклейкой на диске:").format(n=_TAIL))
        else:
            # Серийного у носителя нет (карта памяти): подтверждение —
            # имя устройства из списка дисков слева.
            label = QLabel(_("У этого носителя нет серийного номера. Введите "
                             "имя диска «{dev}» — оно показано выше и в "
                             "списке дисков:").format(
                dev=Path(device).name))
        label.setWordWrap(True)
        lay.addWidget(label)
        self.edit = QLineEdit()
        self.edit.setMaxLength(32)
        self.edit.setAccessibleName(
            _("Последние знаки серийного номера")
            if len(self._serial) >= _TAIL else _("Имя диска"))
        self.edit.textChanged.connect(lambda _t: self.changed.emit())
        lay.addWidget(self.edit)
        lay.addStretch(1)

    def on_enter(self) -> None:
        self.consent.setChecked(False)
        self.edit.clear()
        self.refresh()

    def refresh(self) -> None:
        mounts = self._p["list_mounts"]()
        manual = bool(self._p["manual_ok"]())
        # Нет ответа о разделах — считаем, что стирать нельзя.
        system = mounts is None or bool(self._p["is_system_disk"](mounts))
        known = self._size > 0 and (
            len(self._serial) >= _TAIL or bool(self._identity))
        self._mounts = mounts or []
        self._ok = manual and not system and known and not self._mounts

        old = self._rows_host
        self._rows_host = QWidget()
        rows = QVBoxLayout(self._rows_host)
        rows.setContentsMargins(0, 0, 0, 0)
        self.layout().replaceWidget(old, self._rows_host)
        old.hide()
        old.deleteLater()
        rows.addLayout(check_row("ok" if manual else "fail",
                                 _("Разрешён ручной режим работы") if manual else
                                 _("Только в ручном режиме — переключите его "
                                   "в «Настройках»")))
        rows.addLayout(check_row("fail" if system else "ok",
                                 _("Это системный диск — стирать его нельзя.")
                                 if system else _("Это не системный диск")))
        if not known:
            rows.addLayout(check_row("fail", _error_text("serial_unknown")))
        if self._mounts and not system:
            btn = QPushButton(_("Отключить разделы"))
            btn.clicked.connect(self._unmount_all)
            rows.addLayout(check_row(
                "warn", _("Разделы диска подключены: {names}").format(
                    names=", ".join(m["mountpoint"] for m in self._mounts)), btn))
        elif not system:
            rows.addLayout(check_row("ok", _("Разделы диска отключены")))
        self.changed.emit()

    def _unmount_all(self) -> None:
        for m in self._mounts:
            self._p["unmount"](m["device"])
        self.refresh()

    def can_continue(self) -> bool:
        if not (self._ok and self.consent.isChecked()):
            return False
        text = self.edit.text().strip()
        if len(self._serial) >= _TAIL:
            return text.upper() == self._serial[-_TAIL:].upper()
        return text.lower() == Path(self._device).name.lower()


class _RunStep(WizardStep):
    title = _("Стирание")

    def __init__(self, size: int, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._size = max(1, size)
        self._t0 = 0.0
        lay = QVBoxLayout(self)
        self.label = QLabel(_("Введите пароль администратора в появившемся окне."))
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        lay.addWidget(self.bar)
        note = QLabel(_("Не отсоединяйте диск. Если закрыть программу, стирание "
                        "остановится."))
        note.setWordWrap(True)
        lay.addWidget(note)
        self.stop_button = QPushButton(_("Остановить"))
        lay.addWidget(self.stop_button)
        lay.addStretch(1)

    def can_continue(self) -> bool:
        return False

    def can_go_back(self) -> bool:
        return False

    def on_enter(self) -> None:
        self._wizard.begin()

    def on_progress(self, pos: int, failed: int) -> None:
        now = time.monotonic()
        self._t0 = self._t0 or now
        self.bar.setValue(int(pos * 1000 / self._size))
        text = _("Стёрто {a:.0f} из {b:.0f} ГБ").format(
            a=pos / 1e9, b=self._size / 1e9)
        spent = now - self._t0
        if pos and spent > 20:
            mins = int(spent * (self._size - pos) / pos / 60)
            text += " · " + _("осталось примерно {h} ч {m} мин").format(
                h=mins // 60, m=mins % 60)
        if failed:
            text += " · " + _("не удалось стереть: {n} КБ").format(n=failed // 1024)
        self.label.setText(text)


class _ResultStep(WizardStep):
    title = _("Итог")

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        lay = QVBoxLayout(self)
        self.status = StatusLine(_("Итог стирания"))
        lay.addWidget(self.status)
        lay.addStretch(1)

    def can_go_back(self) -> bool:
        return False


class EraseWizard(GuidedWizard):
    def __init__(self, device: str, serial: str, size: int, *, model: str = "",
                 identity: str = "", media_state: str = "",
                 media_mark: str = "",
                 op_mode_mgr=None, manual_required: bool = True,
                 helper_path: Optional[str] = None,
                 providers: Optional[dict] = None,
                 parent: Optional[QWidget] = None) -> None:
        name = model or Path(device).name
        self._device, self._size = device, size
        self._media_state, self._media_mark = media_state, media_mark
        self._worker: Optional[EraseWorker] = None
        self._inhibit = SleepInhibitor()
        # Номер носителя идёт в --serial: для карты это media-<diskseq>-<size>-<boot>,
        # а не серийный её ридера.
        op_serial = identity or serial
        self._p = {
            "manual_ok": lambda: not manual_required or bool(
                op_mode_mgr is not None and op_mode_mgr.is_manual()),
            "list_mounts": lambda: lsblk_mounts(device),
            "is_system_disk": lambda mounts: any(
                m["mountpoint"] in _SYSTEM_MPS for m in mounts),
            "unmount": lambda part: mount_guard.udisksctl("unmount", part),
            "start": lambda: privileged_helper.disk_erase_popen(
                device, op_serial, size, media_state=media_state or None,
                # Пустая метка — тоже значение: помощник сверяет её как есть.
                media_mark=media_mark, helper_path=helper_path),
            **(providers or {}),
        }
        self._run_step = _RunStep(size)
        self._result_step = _ResultStep()
        super().__init__(_("Стереть диск"), [
            _RiskStep(name),
            _ConfirmStep(device, serial, size, name, self._p, identity),
            self._run_step, self._result_step], parent)
        self._run_step.stop_button.clicked.connect(self._ask_stop)
        self.next_button.setDefault(False)      # Enter не должен запускать стирание
        self.next_button.setAutoDefault(False)

    def begin(self) -> None:
        if self._worker is not None:
            return
        self._inhibit.acquire(_("Стирание диска"))
        w = EraseWorker(self._p["start"])
        _workers._LIVE_PANEL_WORKERS.add(w)
        _workers._hook_about_to_quit()
        w.finished.connect(lambda: _workers._LIVE_PANEL_WORKERS.discard(w))
        w.progress.connect(self._run_step.on_progress)
        w.done.connect(self._on_done)
        self._worker = w
        w.start()

    def _ask_stop(self) -> None:
        if self._worker is None:
            return
        if _confirm_q(self, _("Остановить стирание?"), _(
                "Диск останется стёртым частично: открыть его будет нельзя, но "
                "часть старых данных на нём сохранится.")
                ) == QMessageBox.StandardButton.Yes and self._worker is not None:
            self._run_step.stop_button.setEnabled(False)
            self._run_step.label.setText(_("Останавливаю…"))
            self._worker.stop()

    def _on_done(self, res: dict) -> None:
        self._worker = None
        self._inhibit.release()
        status = self._result_step.status
        if not res.get("started"):
            status.set_status("error", _error_text(str(res.get("error") or "")))
        else:
            aborted = bool(res.get("error"))
            result = ("aborted" if aborted else
                      "passed" if res.get("ok") else "failed")
            metrics = {
                "percent": 100 * (res.get("erased") or 0) / max(1, self._size),
                "failed_bytes": res.get("failed_bytes") or 0,
                "verify_bad": res.get("verify_bad") or 0}
            record_check(self._device, "disk_erase", result, metrics,
                         media_mark=getattr(self, "_media_mark", "") or None,
                         media_state=getattr(self, "_media_state", "") or None)
            ex = explain({"kind": "disk_erase", "result": result,
                          "metrics": metrics})
            status.set_status(
                {"passed": "ok", "aborted": "warn"}.get(result, "error"),
                f"{ex.headline}. {ex.meaning} {ex.advice}")
        self.go_to(3)

    def reject(self) -> None:
        if self._worker is not None:
            self._ask_stop()
            return
        super().reject()

    def closeEvent(self, event) -> None:
        if self._worker is not None:
            event.ignore()
            self._ask_stop()
            return
        super().closeEvent(event)
