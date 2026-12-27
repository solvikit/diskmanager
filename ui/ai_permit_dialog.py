"""Запрос ИИ на тесты и ремонт: окно решения и слежение за заявками.

Дизайн — docs/MCP_AGENT_ACCESS_PLAN.md §3. Решает только человек: кнопка
«Разрешить» запускает системный запрос пароля. Причину пишет ИИ, поэтому
она показывается простым текстом; диск окно определяет само.
"""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import QObject, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QMessageBox,
    QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from core import mcp_access
from core.i18n import _
from ui.widgets.message_box import information as _info_q, warning as _warn_q

logger = logging.getLogger(__name__)

_POLL_MS = 3000


def op_title(op: str) -> str:
    return {
        "selftest": _("Самотест диска (SMART)"),
        "surface-scan": _("Проверка поверхности чтением"),
        "badblocks": _("Тест badblocks: перезаписывает каждый блок его же данными"),
        "fsck-ext": _("Проверка и ремонт файловой системы ext2/3/4"),
        "fsck-xfs": _("Проверка и ремонт файловой системы XFS"),
        "fsck-btrfs": _("Проверка файловой системы Btrfs (без ремонта)"),
        "fsck-ntfs": _("Проверка и ремонт файловой системы NTFS"),
        "sector-remap": _("Перезапись нечитаемых секторов (не больше 5 физических)"),
        "sg-reset": _("Мягкий сброс диска (сбросов не больше 3)"),
        "nvme-reset": _("Сброс контроллера NVMe (сбросов не больше 3)"),
        "ata-host-reset": _("Сброс порта SATA (сбросов не больше 3)"),
    }[op]


def error_text(out: dict) -> str:
    code = str(out.get("error") or "")
    return {
        "helper_auth_cancelled": _("Пароль не введён. Разрешение не выдано."),
        "helper_auth_denied": _("Система отказала в доступе. Разрешение не выдано."),
        "helper_not_found": _("Помощник программы не установлен. Разрешение не выдано."),
        "helper_outdated": _("Установлен старый помощник программы. Обновите его: "
                             "scripts/setup_pkexec_helper_policy.sh"),
        "serial_mismatch": _("Под этим именем уже другой диск. Разрешение не выдано."),
        "system_disk": _("Это системный диск: на нём разрешён только самотест."),
    }.get(code, _("Не удалось выдать разрешение: {error}").format(error=code))


class _Worker(QThread):
    done = pyqtSignal(object)

    def __init__(self, job, parent=None) -> None:
        super().__init__(parent)
        self._job = job

    def run(self) -> None:
        try:
            self.done.emit(self._job())
        except Exception as exc:  # noqa: BLE001 — показать человеку, не ронять окно
            logger.exception("ai access operation failed")
            self.done.emit({"ok": False, "error": str(exc)})


def _plain(text: str) -> QLabel:
    lbl = QLabel(text)
    lbl.setTextFormat(Qt.TextFormat.PlainText)
    lbl.setWordWrap(True)
    return lbl


class AiPermitDialog(QDialog):
    """Одна заявка. Закрыть окно = отклонить."""

    def __init__(self, request: dict, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._req = request
        self._disk = mcp_access.disk_identity(request["device"])
        self._worker: Optional[_Worker] = None
        self.setWindowTitle(_("ИИ просит разрешение"))
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        lay.setSpacing(10)

        lay.addWidget(_plain(
            _("Диск: {device}, {model}, {size}, серийный номер {serial}").format(
                device=request["device"], model=self._disk["model"] or "—",
                size=self._disk["size"] or "—", serial=self._disk["serial"] or "—")))
        # Переводы строк ИИ мог бы использовать, чтобы нарисовать «свои» надписи
        lay.addWidget(_plain(_("Причина со слов ИИ: «{reason}»").format(
            reason=" ".join(request["reason"].split())[:500])))
        lay.addWidget(QLabel(_("ИИ сможет без новых вопросов:")))

        self._ops: dict = {}
        for op in request["ops"]:
            box = QCheckBox(op_title(op))
            box.setChecked(mcp_access.OPS[op] != "R3")
            box.toggled.connect(self._sync)
            self._ops[op] = box
            lay.addWidget(box)

        row = QHBoxLayout()
        row.addWidget(QLabel(_("Срок, минут:")))
        self._minutes = QSpinBox()
        self._minutes.setRange(1, mcp_access.MAX_MINUTES)
        self._minutes.setValue(request["minutes"])
        self._minutes.setEnabled(False)
        self._minutes.setAccessibleName(_("Срок, минут:"))
        row.addWidget(self._minutes)
        row.addStretch()
        lay.addLayout(row)

        risks = {mcp_access.OPS[op] for op in request["ops"]}
        if "R2" in risks:
            lay.addWidget(_plain(_("Ремонт меняет данные на диске. Он возможен только на "
                                   "отключённом (не смонтированном) разделе.")))
        self._r3 = QCheckBox(_("Разрешить опасные действия: возможна потеря данных"))
        self._r3.toggled.connect(self._on_r3)
        self._backup = QComboBox()
        self._backup.addItem(_("Есть ли копия данных? Выберите ответ"), "none")
        self._backup.addItem(_("Копия данных есть, я её проверил"), "confirmed")
        self._backup.addItem(_("Копии нет, согласен потерять данные"), "waived")
        self._backup.setAccessibleName(_("Копия данных"))
        self._backup.currentIndexChanged.connect(self._sync)
        for w in (self._r3, self._backup):
            w.setVisible("R3" in risks)
            lay.addWidget(w)

        self._status = _plain("")
        self._status.hide()
        lay.addWidget(self._status)

        buttons = QHBoxLayout()
        self._edit = QPushButton(_("Изменить рамки"))
        self._edit.clicked.connect(self._unlock)
        self._deny = QPushButton(_("Отклонить"))
        self._deny.clicked.connect(self.reject)
        self._allow = QPushButton(_("Разрешить…"))
        self._allow.clicked.connect(self._grant)
        buttons.addWidget(self._edit)
        buttons.addStretch()
        buttons.addWidget(self._deny)
        buttons.addWidget(self._allow)
        lay.addLayout(buttons)
        for b in (self._edit, self._allow):
            b.setAutoDefault(False)
        self._deny.setDefault(True)  # Enter не должен выдавать разрешение
        self._unlocked = False
        self._lock_boxes()
        self._sync()
        # Переносимый текст Qt сжимает, а не растит окно: причина от ИИ и
        # предупреждения обрезались. Человек должен видеть их целиком.
        self.setMinimumHeight(lay.totalHeightForWidth(self.minimumWidth()))

    def _lock_boxes(self) -> None:
        """До «Изменить рамки» список только читают; серым его не делаем."""
        for op, box in self._ops.items():
            active = self._unlocked and (mcp_access.OPS[op] != "R3" or self._r3.isChecked())
            box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, not active)
            box.setFocusPolicy(Qt.FocusPolicy.StrongFocus if active else Qt.FocusPolicy.NoFocus)

    def _on_r3(self, on: bool) -> None:
        for op, box in self._ops.items():
            if mcp_access.OPS[op] == "R3":
                box.setChecked(on)
        self._lock_boxes()
        self._sync()

    def selected_ops(self) -> list:
        return [op for op, box in self._ops.items() if box.isChecked()
                and (mcp_access.OPS[op] != "R3" or self._r3.isChecked())]

    def _backup_choice(self) -> str:
        has_r3 = any(mcp_access.OPS[op] == "R3" for op in self.selected_ops())
        return self._backup.currentData() if has_r3 else "none"

    def _sync(self, *_args) -> None:
        ops = self.selected_ops()
        has_r3 = any(mcp_access.OPS[op] == "R3" for op in ops)
        self._backup.setEnabled(has_r3)
        self._allow.setEnabled(
            bool(ops) and bool(self._disk["serial"]) and self._worker is None
            and (not has_r3 or self._backup.currentData() != "none"))

    def _unlock(self) -> None:
        self._unlocked = True
        self._lock_boxes()
        self._minutes.setEnabled(True)
        self._edit.setEnabled(False)

    def _show(self, text: str) -> None:
        self._status.setText(text)
        self._status.show()

    def _grant(self) -> None:
        ops, minutes, backup = self.selected_ops(), self._minutes.value(), self._backup_choice()
        serial = self._disk["serial"]
        self._worker = _Worker(lambda: mcp_access.grant(
            self._req, serial=serial, ops=ops, minutes=minutes, backup=backup), self)
        self._worker.done.connect(self._on_granted)
        self._deny.setEnabled(False)
        self._sync()
        self._show(_("Введите пароль в системном окне…"))
        self._worker.start()

    def _on_granted(self, out: dict) -> None:
        self._worker.wait()
        self._worker = None
        self._deny.setEnabled(True)
        if out.get("ok"):
            self.accept()
            return
        self._show(error_text(out))
        self._sync()

    def reject(self) -> None:
        if self._worker is not None:  # пока открыт запрос пароля, исход неизвестен
            return
        mcp_access.set_state(self._req["id"], "denied")
        super().reject()


class AiAccessWatcher(QObject):
    """Показывает новые заявки ИИ и отзывает разрешения по кнопке."""

    def __init__(self, notify, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._notify = notify
        self._dialog: Optional[AiPermitDialog] = None
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.poll)
        self._timer.start(_POLL_MS)

    def poll(self) -> None:
        if self._dialog is not None:
            return
        pending = mcp_access.pending_requests()
        if not pending:
            return
        req = pending[0]
        if not {mcp_access.OPS[op] for op in req["ops"]} <= mcp_access.allowed_risks():
            return  # доступ выключили после заявки
        self._dialog = AiPermitDialog(req)
        self._dialog.finished.connect(self._closed)
        self._dialog.show()
        self._notify(_("ИИ просит разрешение"),
                     _("Диск {device}. Решение за вами — в окне программы.").format(
                         device=req["device"]))

    def _closed(self, _code: int) -> None:
        self._dialog.deleteLater()
        self._dialog = None


def revoke_all_with_message(parent: Optional[QWidget] = None) -> None:
    done, failed = mcp_access.revoke_all()
    if failed:
        _warn_q(parent, _("Доступ ИИ"), _(
            "Не удалось отозвать разрешений: {n}. Перезагрузка компьютера "
            "отменит их наверняка.").format(n=failed))
    else:
        _info_q(parent, _("Доступ ИИ"), _(
            "Отозвано разрешений: {n}. Начатые ИИ задачи останавливаются.").format(n=done)
            if done else _("Действующих разрешений нет."))
