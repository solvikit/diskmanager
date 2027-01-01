"""ui/views/fs_repair_view.py - FS Repair UI scaffold (TODO 10.11).

The view mirrors the design split:
A) FS detection
B) Safe check (read-only)
C) Repair (manual mode + risk confirmation)
D) Structure recovery (TestDisk / PhotoRec)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QGraphicsDropShadowEffect,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.device_state_store import DeviceStateStore
from core.fs_repair_manager import FSRepairManager
from core.benchmark_manager import base_block_devices
from core import device_capabilities
from core.device_capabilities import Capability
from core.i18n import _
from ui.theme_helpers import themed
from ui.widgets.folder_dialog import pick_folder
from ui.widgets.surface_scan_panel import SurfaceScanPanel

logger = logging.getLogger(__name__)


def _photorec_image_job(image: str, output_dir: str,
                        runner=None) -> dict:
    """PhotoRec по файлу-образу — без помощника и прав (план 2в)."""
    from core import image_files as imf
    try:
        st: dict = {}
        kw = {"status": st}
        if runner is not None:
            kw["runner"] = runner
        found = imf.run_method("photorec", Path(image), Path(output_dir),
                               **kw)
        if not st.get("ok", True):
            return {"ok": False, "tool": "photorec",
                    "files_found": len(found),
                    "error": st.get("error", "")}
        return {"ok": True, "tool": "photorec", "files_found": len(found)}
    except (OSError, ValueError) as exc:
        return {"ok": False, "tool": "photorec", "error": str(exc)}


class _FsOpWorker(QThread):
    """Run one FS operation off the GUI thread (helper calls may take minutes/hours)."""

    finished_op = pyqtSignal(object)

    def __init__(self, job, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._job = job

    def run(self) -> None:
        try:
            result = self._job()
        except Exception as exc:  # noqa: BLE001 - surface any failure to the UI
            logger.exception("fs repair operation raised")
            result = {"ok": False, "error": "exception", "details": str(exc)}
        self.finished_op.emit(result)


class _AnimatedActionButton(QPushButton):
    """Uniform action button with hover/press visual animation."""

    def __init__(self, text: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(text, parent)
        self.setMinimumHeight(36)
        self.setMaximumHeight(36)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(themed(
            "QPushButton {"
            "  background: #eaf2f8;"
            "  color: #1f3a56;"
            "  border: 1px solid #9fb3c8;"
            "  border-radius: 6px;"
            "  padding: 6px 12px;"
            "  font-weight: 600;"
            "}"
            "QPushButton:hover {"
            "  background: #d6e6f5;"
            "  border-color: #6f99c0;"
            "}"
            "QPushButton:pressed {"
            "  background: #c5dcf1;"
            "}"
            "QPushButton:disabled {"
            "  background: #ecf0f1;"
            "  color: #7f8c8d;"
            "  border-color: #cfd8dc;"
            "}"
        ))

        self._shadow = QGraphicsDropShadowEffect(self)
        self._shadow.setColor(Qt.GlobalColor.black)
        self._shadow.setBlurRadius(8.0)
        self._shadow.setOffset(0.0, 1.0)
        self.setGraphicsEffect(self._shadow)

        self._hover_anim = QPropertyAnimation(self._shadow, b"blurRadius", self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._press_anim = QPropertyAnimation(self._shadow, b"yOffset", self)
        self._press_anim.setDuration(90)
        self._press_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._shadow.blurRadius())
        self._hover_anim.setEndValue(16.0)
        self._hover_anim.start()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover_anim.stop()
        self._hover_anim.setStartValue(self._shadow.blurRadius())
        self._hover_anim.setEndValue(8.0)
        self._hover_anim.start()
        super().leaveEvent(event)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._press_anim.stop()
        self._press_anim.setStartValue(self._shadow.yOffset())
        self._press_anim.setEndValue(3.0)
        self._press_anim.start()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._press_anim.stop()
        self._press_anim.setStartValue(self._shadow.yOffset())
        self._press_anim.setEndValue(1.0)
        self._press_anim.start()
        super().mouseReleaseEvent(event)


class FSRepairView(QWidget):
    """UI scaffold for filesystem repair workflows."""

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        op_mode_mgr=None,
        helper_path: Optional[str] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._store = store
        self._op_mode_mgr = op_mode_mgr
        self._manager = FSRepairManager(
            op_mode_mgr=op_mode_mgr,
            helper_path=helper_path,
            logger_in=logger,
        )

        self._helper_path = helper_path
        self._current_path: Optional[str] = None
        self._expected_serial: str = ""
        self._current_device_type: str = ""
        self._worker: Optional[_FsOpWorker] = None
        self._pending_done = None

        self._build_ui()

    def set_device(self, path: str) -> None:
        self._current_path = path
        self._target_edit.setText(path)
        snap = self._store.device(path)
        self._expected_serial = (snap.serial or "").strip() if snap else ""
        self._current_device_type = (snap.device_type or "") if snap else ""
        self._serial_hint.setText(
            _("Ожидаемый серийный номер/путь: {value}").format(value=self._expected_serial or path)
        )
        self._sync_scan_target()
        self._run_detect()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        root.addWidget(self._scroll)

        content = QWidget()
        self._scroll.setWidget(content)
        cl = QVBoxLayout(content)
        cl.setContentsMargins(12, 12, 12, 12)
        cl.setSpacing(10)

        # A. FS detect
        detect_box = QGroupBox(_("FS Repair - Обнаружение"))
        detect_layout = QFormLayout(detect_box)

        self._target_edit = QLineEdit()
        self._target_edit.setPlaceholderText("/dev/sda1")
        self._target_edit.editingFinished.connect(self._sync_scan_target)
        detect_layout.addRow(_("Устройство/раздел:"), self._target_edit)

        self._btn_detect = _AnimatedActionButton(_("Определение файловой системы"))
        self._btn_detect.clicked.connect(self._run_detect)
        detect_layout.addRow(self._btn_detect)

        self._fs_label = QLabel("-")
        self._mount_label = QLabel("-")
        detect_layout.addRow(_("Обнаруженная ФС:"), self._fs_label)
        detect_layout.addRow(_("Статус монтирования:"), self._mount_label)
        cl.addWidget(detect_box)

        # B. Safe check
        safe_box = QGroupBox(_("Безопасная проверка (только чтение)"))
        safe_layout = QVBoxLayout(safe_box)
        self._btn_check = _AnimatedActionButton(_("Проверить файловую систему (без записи)"))
        self._btn_check.clicked.connect(self._run_safe_check)
        safe_layout.addWidget(self._btn_check)
        cl.addWidget(safe_box)

        # C. Repair
        repair_box = QGroupBox(_("Исправление (только в ручном режиме)"))
        repair_layout = QVBoxLayout(repair_box)

        warning = QLabel(
            _(
                "Операция может изменить метаданные файловой системы и привести к потере данных. "
                "Перед запуском рекомендуется создать Safe Copy."
            )
        )
        warning.setWordWrap(True)
        warning.setTextFormat(Qt.TextFormat.PlainText)
        warning.setStyleSheet(themed("color:#b03a2e;"))
        repair_layout.addWidget(warning)

        self._risk_checkbox = QCheckBox(_("Я понимаю риск"))
        repair_layout.addWidget(self._risk_checkbox)

        self._risk_phrase = QLineEdit()
        self._risk_phrase.setPlaceholderText("FS-REPAIR")
        repair_layout.addWidget(self._risk_phrase)

        self._serial_edit = QLineEdit()
        self._serial_edit.setPlaceholderText(_("Введите серийный номер устройства для подтверждения"))
        repair_layout.addWidget(self._serial_edit)

        self._serial_hint = QLabel(_("Ожидаемый серийный номер/путь: -"))
        self._serial_hint.setStyleSheet(themed("color:#7f8c8d;font-size:11px;"))
        repair_layout.addWidget(self._serial_hint)

        self._btn_repair = _AnimatedActionButton(_("Исправить файловую систему"))
        self._btn_repair.clicked.connect(self._run_repair)
        repair_layout.addWidget(self._btn_repair)

        cl.addWidget(repair_box)

        # D. Structure recovery
        recovery_box = QGroupBox(_("Восстановление структуры"))
        recovery_layout = QFormLayout(recovery_box)

        self._btn_testdisk = _AnimatedActionButton(_("Запустить TestDisk"))
        self._btn_testdisk.clicked.connect(self._run_testdisk)
        recovery_layout.addRow(self._btn_testdisk)

        # Папку выбирает человек: /tmp очищается перезагрузкой (план 2в).
        self._photorec_output = QLineEdit()
        self._photorec_output.setPlaceholderText(
            _("Выберите папку для найденных файлов…"))
        photorec_row = QHBoxLayout()
        photorec_row.addWidget(self._photorec_output, 1)
        self._btn_photorec_dir = QPushButton(_("Выбрать…"))
        self._btn_photorec_dir.clicked.connect(self._pick_photorec_dir)
        photorec_row.addWidget(self._btn_photorec_dir)
        photorec_holder = QWidget()
        photorec_holder.setLayout(photorec_row)
        recovery_layout.addRow(_("Каталог вывода PhotoRec:"), photorec_holder)

        self._btn_photorec = _AnimatedActionButton(_("Запустить PhotoRec"))
        self._btn_photorec.clicked.connect(self._run_photorec)
        recovery_layout.addRow(self._btn_photorec)

        self._btn_image_files = _AnimatedActionButton(
            _("Достать файлы из образа"))
        self._btn_image_files.clicked.connect(self._open_image_rescue)
        recovery_layout.addRow(self._btn_image_files)

        cl.addWidget(recovery_box)

        # E. Surface validation
        surface_box = QGroupBox(_("Проверка поверхности"))
        surface_layout = QVBoxLayout(surface_box)
        # Живой скан поверхности целого диска (как в Диагностике):
        # карта блоков в реальном времени, Старт→Стоп, read-only.
        self._scan_panel = SurfaceScanPanel(
            self._store,
            helper_path=self._helper_path,
            busy_checker=lambda: (
                self._worker is not None and self._worker.isRunning()),
            show_repair_link=False,
            parent=surface_box,
        )
        surface_layout.addWidget(self._scan_panel)
        cl.addWidget(surface_box)

        self._status = QLabel("")
        self._status.setWordWrap(True)
        cl.addWidget(self._status)

        log_box = QGroupBox(_("Журнал"))
        log_layout = QVBoxLayout(log_box)
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        self._log.setMinimumHeight(120)
        log_layout.addWidget(self._log)
        cl.addWidget(log_box)
        cl.addStretch()

    def _selected_target(self) -> str:
        return self._target_edit.text().strip()

    def _op_buttons(self) -> list:
        return [
            self._btn_detect,
            self._btn_check,
            self._btn_repair,
            self._btn_testdisk,
            self._btn_photorec,
        ]

    def _start_op(self, job, on_done) -> None:
        if self._worker is not None and self._worker.isRunning():
            self._status.setText(_("Подождите завершения текущей операции."))
            return
        if self._scan_panel.is_running():
            self._status.setText(
                _("Подождите завершения проверки поверхности."))
            return
        for btn in self._op_buttons():
            btn.setEnabled(False)
        self._status.setText(_("Операция выполняется…"))
        self._pending_done = on_done
        from ui.widgets.surface_scan_panel import keep_alive
        # Без родителя: экран могут закрыть, пока операция ещё идёт, а
        # удаление работающего потока аварийно завершает программу.
        self._worker = _FsOpWorker(job)
        keep_alive(self._worker)
        self._worker.finished_op.connect(self._on_op_done)
        self._worker.start()
        self._scan_panel.refresh_controls()

    def _on_op_done(self, result) -> None:
        self._worker = None        # поток отпустит keep_alive по finished
        for btn in self._op_buttons():
            btn.setEnabled(True)
        self._scan_panel.refresh_controls()
        done_cb = getattr(self, "_pending_done", None)
        self._pending_done = None
        if done_cb is not None:
            done_cb(result)

    def _finish_simple(self, op: str, ok_text: str, *, record_kind: str = "",
                       record_target: str = ""):
        def _done(payload) -> None:
            self._log_payload(op, payload)
            self._status.setText(self._format_status(payload, ok_text=ok_text))
            if record_kind:
                self._record_fs_result(record_kind, payload, record_target)
        return _done

    def _record_fs_result(self, kind: str, payload, target: str = "") -> None:
        """Итог fsck — в историю проверок (раздел «История проверок», R0b).

        `returncode` появляется в payload, только когда helper реально
        запустил e2fsck/xfs_repair/ntfsfix. Отказ в правах, смонтированный
        раздел, таймаут или молчащий helper — ошибка выполнения, а не
        результат проверки: не записываем.
        """
        if not isinstance(payload, dict):
            return
        try:
            rc = int(payload["returncode"])
        except (KeyError, TypeError, ValueError):
            return
        ok = bool(payload.get("ok"))
        if ok:
            # e2fsck -n с rc=1/2: ошибки найдены и были бы исправлены в
            # repair-режиме — для проверки только чтением это «замечания».
            result = "warning" if (kind == "fs_check" and rc != 0) else "passed"
        else:
            result = "failed"
        metrics = {
            "tool": str(payload.get("tool") or ""),
            "returncode": rc,
            "uncorrected_errors": int(bool(payload.get("uncorrected_errors"))),
            "error": str(payload.get("error") or ""),
        }
        # Проверки пишутся на диск: serial снимков keyed по whole-device,
        # а цель здесь — раздел. Раздел/LVM → базовый диск, как у панели скана.
        # target — захваченный при запуске: выбор на экране мог смениться.
        target = target or self._selected_target()
        disks = base_block_devices(target)
        device = disks[0] if len(disks) == 1 else target
        from core.check_recorder import record_check
        record_check(device, kind, result, metrics)

    def _run_detect(self) -> None:
        target = self._selected_target()
        if not target:
            self._status.setText(_("Выберите устройство или раздел."))
            return
        self._start_op(lambda: self._detect_job(target), self._apply_detect_result)

    def _detect_job(self, target: str):
        payload = self._manager.detect_fs(target)
        resolved = target
        # If user selected whole-disk node, auto-select first partition with FS.
        if payload.get("ok") and not payload.get("fs_type"):
            partitions = payload.get("partitions") or []
            if isinstance(partitions, list) and partitions:
                preferred = None
                for part in partitions:
                    if part.get("fs_type"):
                        preferred = part
                        break
                if preferred is None:
                    preferred = partitions[0]
                part_dev = str(preferred.get("device") or "").strip()
                if part_dev and part_dev != target:
                    resolved = part_dev
                    payload = self._manager.detect_fs(part_dev)
        return payload, resolved

    def _apply_detect_result(self, result) -> None:
        payload, resolved = result
        if resolved != self._target_edit.text().strip():
            self._target_edit.setText(resolved)
            self._sync_scan_target()
        self._log_payload("fs-detect", payload)

        if payload.get("ok"):
            fs_type = payload.get("fs_type") or _("неизвестно")
            mounted = bool(payload.get("mounted"))
            self._fs_label.setText(str(fs_type))
            self._mount_label.setText(_("смонтирован") if mounted else _("не смонтирован"))
            self._status.setText(_("Определение файловой системы завершено."))
            return

        self._fs_label.setText("-")
        self._mount_label.setText("-")
        self._status.setText(_("Ошибка определения: {err}").format(err=payload.get("error", "unknown_error")))

    def _run_safe_check(self) -> None:
        target = self._selected_target()
        if not target:
            self._status.setText(_("Выберите раздел для проверки."))
            return

        self._start_op(
            lambda: self._manager.run_check(target, readonly=True),
            self._finish_simple("fs-check-readonly", _("Проверка в режиме только чтения завершена."),
                                record_kind="fs_check", record_target=target),
        )

    def _run_repair(self) -> None:
        target = self._selected_target()
        if not target:
            self._status.setText(_("Выберите раздел для исправления."))
            return

        confirm_err = self._validate_risk_confirmation(target)
        if confirm_err:
            self._status.setText(confirm_err)
            self._scroll.ensureWidgetVisible(self._risk_checkbox)
            return

        self._start_op(
            lambda: self._manager.run_repair(target),
            self._finish_simple("fs-repair", _("Команда исправления завершена."),
                                record_kind="fs_repair", record_target=target),
        )

    def _run_testdisk(self) -> None:
        target = self._selected_target()
        if not target:
            self._status.setText(_("Выберите устройство для TestDisk."))
            return

        # testdisk /list — read-only проход; mount-guard выполняет helper.
        self._start_op(
            lambda: self._manager.run_testdisk(target),
            self._finish_simple("testdisk-run", _("Команда TestDisk завершена.")),
        )

    def _open_image_rescue(self) -> None:
        from ui.wizards.image_rescue_wizard import ImageRescueWizard
        ImageRescueWizard(parent=self).open()

    def _pick_photorec_dir(self) -> None:
        path = pick_folder(self, _("Папка для найденных файлов"))
        if path:
            self._photorec_output.setText(path)

    def _is_removable_target(self, target: str) -> bool:
        """Цель — съёмный носитель (карта/флешка), а не файл-образ."""
        if target.startswith("/dev/") is False:
            return False
        try:
            name = Path(target).name
            base = name
            p = Path("/sys/block")
            while not (p / base).exists() and base:
                base = base[:-1]
            rem = p / base / "removable"
            if rem.is_file():
                return rem.read_text().strip() == "1"
        except OSError:
            pass
        dtype = (self._current_device_type or "").lower()
        return dtype in ("flash", "removable", "sd", "mmc")

    def _run_photorec(self) -> None:
        target = self._selected_target()
        if not target:
            self._status.setText(_("Выберите устройство для PhotoRec."))
            return

        # PhotoRec на больной карте читает её всю заново — на съёмном
        # носителе предлагаем сначала снять образ (план 2в).
        if self._is_removable_target(target):
            self._status.setText(_(
                "PhotoRec читает носитель целиком — на больной карте это "
                "рискованно. Сначала снимите её образ («Безопасное "
                "копирование») и укажите здесь файл образа."))
            return

        # PhotoRec читает источник read-only и пишет только в output_dir.
        output_dir = self._photorec_output.text().strip()
        if not output_dir:
            self._status.setText(
                _("Выберите папку для найденных файлов."))
            return
        # Файл-образ — без помощника и прав: PhotoRec его просто читает.
        if Path(target).is_file() and not target.startswith("/dev/"):
            self._start_op(
                lambda: _photorec_image_job(target, output_dir),
                self._finish_simple(
                    "photorec-run", _("Команда PhotoRec завершена.")),
            )
            return
        self._start_op(
            lambda: self._manager.run_photorec(target, output_dir),
            self._finish_simple("photorec-run", _("Команда PhotoRec завершена.")),
        )

    def _sync_scan_target(self) -> None:
        """Панель сканирует физический диск: раздел/LVM → базовый диск."""
        target = self._selected_target()
        if not target:
            self._scan_panel.set_device(None)
            self._scan_panel.set_capability(None)
            return
        disks = base_block_devices(target)
        if len(disks) > 1:
            self._scan_panel.set_device(None)
            self._scan_panel.set_capability(
                Capability(available=False, reason="multi_disk"))
            return
        disk = disks[0] if disks else target
        if disk == self._scan_panel._device:
            return
        self._scan_panel.set_device(disk)
        snap = self._store.device(disk) if self._store is not None else None
        dtype = ((snap.device_type if snap else "")
                 or self._current_device_type)
        try:
            caps = device_capabilities.detect(disk, dtype)
        except Exception:  # noqa: BLE001 — sysfs может быть недоступен
            logger.exception("device_capabilities.detect failed for %s", disk)
            caps = None
        self._scan_panel.set_capability(
            caps.surface_scan if caps is not None else None)
        # Подхватить уже идущую проверку этого диска, как при открытии.
        self._scan_panel.check_status()

    def _validate_risk_confirmation(self, target: str) -> str:
        if not self._risk_checkbox.isChecked():
            return _("Сначала установите чекбокс подтверждения риска.")
        if self._risk_phrase.text().strip() != "FS-REPAIR":
            return _("Введите FS-REPAIR в поле подтверждения.")

        typed = self._serial_edit.text().strip()
        if target == (self._current_path or ""):
            expected = (self._expected_serial or self._current_path or "").strip()
            if expected and typed != expected:
                return _("Подтверждение серийного номера/пути не совпадает с выбранным устройством.")
        elif not typed or typed != target:
            return _(
                "Цель изменена — введите точный путь устройства ({t}) для подтверждения."
            ).format(t=target)
        return ""

    def _format_status(self, payload: dict, *, ok_text: str) -> str:
        if payload.get("ok"):
            return ok_text
        err = payload.get("error", "unknown_error")
        if err in ("device_mounted", "system_mount_blocked"):
            mps = ", ".join(
                str(m.get("mountpoint") or "?")
                for m in (payload.get("mount_points") or [])
            ) or "?"
            return _(
                "Устройство примонтировано ({mp}). Отмонтируйте раздел и повторите."
            ).format(mp=mps)
        return _("Операция завершилась с ошибкой: {err}").format(err=err)

    def _log_payload(self, op: str, payload: dict) -> None:
        try:
            text = json.dumps(payload, ensure_ascii=False, indent=2)
        except Exception:
            text = str(payload)
        self._log.append(f"[{op}]\n{text}\n")
