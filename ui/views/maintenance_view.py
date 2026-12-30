"""ui/views/maintenance_view.py — Maintenance view, adapts to disk type.

HDD: «Энергосбережение и шум» (embedded PowerManagementView) + «Ремонт поверхности»
(status from the last surface ScanSummary, buttons for copy/remap/verify-write).
SSD/NVMe: TRIM optimization + firmware check.
All types: «Если диск завис…» group (controller reset wizard, W3.3).
USB-attached disks show an info banner and disable bridge-blocked capabilities.
All privileged operations go through pkexec helper via privileged_helper.
GUI never runs as root.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QComboBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from ui.theme_helpers import themed, primary_button_qss

import core.device_capabilities as device_capabilities
from core.device_capabilities import Capability
from core.device_state_store import DeviceStateStore, DeviceSnapshot
from core.i18n import _
from core.media_identity import (
    media_capture, media_identity, media_state)
from core.surface_scan import ScanSummary, summarize
from core.privileged_helper import (
    fstrim_timer_disable_via_helper,
    fstrim_timer_enable_via_helper,
    fstrim_timer_schedule_via_helper,
)
from core.trim_status import TrimStatus, get_trim_status
from core.firmware_check import FirmwareStatus, check_firmware
from core.firmware_vendors import vendor_firmware_hint
from core.maintenance_manager import (
    CallWorker,
    TrimReport,
    TrimWorker,
    get_trim_targets,
    is_trim_supported,
)

logger = logging.getLogger(__name__)

# Результаты проверки поверхности (NDJSON), пишет helper от root.
_SURFACE_DIR = Path("/var/lib/diskmanager/surface")

# Тексты причин недоступности по кодам из core.device_capabilities.
REASON_TEXT = {
    "usb_bridge": _("Недоступно: USB-адаптер не передаёт эти команды диску. "
                    "Подключите диск напрямую (SATA), чтобы настроить."),
    "no_discard": _("Недоступно: этот диск или адаптер не поддерживает очистку свободного места."),
    "not_hdd": _("Нужно только жёстким дискам."),
    "not_flash": _("Нужно только SSD и флешкам."),
}

def _reason_text(reason: str) -> str:
    """Локализованная причина по коду Capability.reason; fallback — общая фраза."""
    return REASON_TEXT.get(reason, _("Недоступно для этого диска."))


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", str(value)) or "unknown"


def _os_pretty_name() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "Linux"


class MaintenanceView(QWidget):
    """Maintenance panel — содержимое зависит от типа диска (hdd/ssd/nvme/usb)."""

    copy_data_requested = pyqtSignal(str)

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        helper_path: Optional[str] = None,
        app_cfg=None,
        op_mode_mgr=None,
        recovery_active=None,   # callable() -> bool, для busy-гейта W3.3
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._store = store
        self._helper_path = helper_path
        self._app_cfg = app_cfg
        self._op_mode_mgr = op_mode_mgr
        self._recovery_active = recovery_active
        self._current_path: Optional[str] = None
        self._current_device_type: Optional[str] = None
        self._caps: Optional[device_capabilities.DeviceCapabilities] = None
        self._scan_summary: Optional[ScanSummary] = None
        self._worker: Optional[TrimWorker] = None
        self._aux_workers: list = []
        self._remap_wizard = None
        self._verify_wizard = None
        self._erase_wizard = None
        self._media_pending = False
        self._build_ui()
        store.device_updated.connect(self._on_device_updated)

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setSpacing(12)

        # USB bridge banner (W2.4)
        self._usb_banner = QLabel(
            _("Диск подключён через USB-адаптер: часть функций недоступна, "
              "потому что адаптер не передаёт эти команды диску.")
        )
        self._usb_banner.setWordWrap(True)
        self._usb_banner.setStyleSheet(themed(
            "font-size: 12px; padding: 8px; border-radius: 6px; "
            "background: #eaf4fb; color: #1a5276; border: 1px solid #3498db;"
        ))
        self._usb_banner.setVisible(False)
        layout.addWidget(self._usb_banner)

        # Banner
        self._banner = QLabel()
        self._banner.setWordWrap(True)
        self._banner.setTextFormat(Qt.TextFormat.RichText)
        self._banner.setVisible(False)
        layout.addWidget(self._banner)

        # --- HDD: «Энергосбережение и шум» (встроенный PowerManagementView) ---
        self._power_box = QGroupBox(_("Энергосбережение и шум"))
        power_layout = QVBoxLayout(self._power_box)
        from ui.views.power_management_view import PowerManagementView
        self._pm_view = PowerManagementView(
            self._store, helper_path=self._helper_path,
            app_cfg=self._app_cfg)
        power_layout.addWidget(self._pm_view)
        self._power_reason = QLabel("")
        self._power_reason.setWordWrap(True)
        self._power_reason.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        self._power_reason.setVisible(False)
        power_layout.addWidget(self._power_reason)
        layout.addWidget(self._power_box)

        # --- HDD: «Ремонт поверхности» ---
        self._surface_box = QGroupBox(_("Ремонт поверхности"))
        surface_layout = QVBoxLayout(self._surface_box)
        self._surface_status = QLabel("")
        self._surface_status.setWordWrap(True)
        surface_layout.addWidget(self._surface_status)
        surf_row = QHBoxLayout()
        self._btn_copy = QPushButton(_("Скопировать данные"))
        self._btn_copy.setAccessibleName(_("Скопировать данные"))
        self._btn_copy.setDefault(True)
        self._btn_copy.setStyleSheet(primary_button_qss("#2980b9", "#3498db"))
        self._btn_copy.clicked.connect(self._on_copy_clicked)
        self._btn_remap = QPushButton(_("Отремонтировать секторы…"))
        self._btn_remap.setAccessibleName(_("Отремонтировать секторы"))
        self._btn_remap.setEnabled(False)
        self._btn_remap.clicked.connect(self._on_remap_clicked)
        self._btn_verify = QPushButton(_("Проверить записью…"))
        self._btn_verify.setAccessibleName(_("Проверить записью без потери данных"))
        self._btn_verify.setEnabled(False)
        self._btn_verify.clicked.connect(self._on_verify_clicked)
        surf_row.addWidget(self._btn_copy)
        surf_row.addWidget(self._btn_remap)
        surf_row.addWidget(self._btn_verify)
        surf_row.addStretch()
        surface_layout.addLayout(surf_row)
        self._surface_reason = QLabel("")
        self._surface_reason.setWordWrap(True)
        self._surface_reason.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        self._surface_reason.setVisible(False)
        surface_layout.addWidget(self._surface_reason)
        layout.addWidget(self._surface_box)

        # --- «Стереть диск» — для любого несистемного диска ---
        self._erase_box = QGroupBox(_("Стереть диск перед продажей или передачей"))
        erase_layout = QVBoxLayout(self._erase_box)
        erase_text = QLabel(_(
            "Удаляет с диска всё без возможности восстановления. "
            "Системный диск стереть нельзя."))
        erase_text.setWordWrap(True)
        erase_layout.addWidget(erase_text)
        self._btn_erase = QPushButton(_("Стереть диск…"))
        self._btn_erase.setEnabled(False)
        self._btn_erase.clicked.connect(self._on_erase_clicked)
        erase_layout.addWidget(self._btn_erase, 0, Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self._erase_box)

        # Description
        desc_box = QGroupBox(_("Оптимизация файловой системы (TRIM)"))
        desc_layout = QVBoxLayout(desc_box)
        desc_text = QLabel(
            _("Сообщает контроллеру SSD, какие блоки данных больше не используются. "
              "Продлевает срок службы и поддерживает скорость записи.")
        )
        desc_text.setWordWrap(True)
        desc_text.setStyleSheet(themed("font-size: 12px; color: #555;"))
        desc_layout.addWidget(desc_text)
        layout.addWidget(desc_box)
        self._desc_box = desc_box

        # Mount points list
        mp_box = QGroupBox(_("Обнаруженные точки монтирования"))
        mp_layout = QVBoxLayout(mp_box)
        self._mount_list = QListWidget()
        self._mount_list.setMaximumHeight(140)
        self._mount_list.setAlternatingRowColors(True)
        mp_layout.addWidget(self._mount_list)
        self._mount_status = QLabel("")
        self._mount_status.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        mp_layout.addWidget(self._mount_status)
        layout.addWidget(mp_box)

        # Controls
        ctrl_box = QGroupBox(_("Управление"))
        ctrl_layout = QVBoxLayout(ctrl_box)

        btn_row = QHBoxLayout()
        self._btn_trim = QPushButton(f"✂  {_('Оптимизировать (TRIM)')}")
        self._btn_trim.setStyleSheet(primary_button_qss("#2980b9", "#3498db"))
        self._btn_trim.clicked.connect(self._on_trim_clicked)
        btn_row.addWidget(self._btn_trim)
        btn_row.addStretch()
        ctrl_layout.addLayout(btn_row)

        self._progress = QProgressBar()
        self._progress.setRange(0, 0)  # indeterminate
        self._progress.setVisible(False)
        self._progress.setFixedHeight(18)
        ctrl_layout.addWidget(self._progress)

        self._status_label = QLabel("")
        self._status_label.setStyleSheet(themed("font-size: 11px;"))
        ctrl_layout.addWidget(self._status_label)
        layout.addWidget(ctrl_box)
        self._mp_box = mp_box
        self._ctrl_box = ctrl_box

        self._trim_reason = QLabel("")
        self._trim_reason.setWordWrap(True)
        self._trim_reason.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        self._trim_reason.setVisible(False)
        layout.addWidget(self._trim_reason)

        # Auto TRIM (fstrim.timer)
        auto_box = QGroupBox(_("Автоматический TRIM (раз в неделю)"))
        auto_layout = QVBoxLayout(auto_box)
        self._auto_trim_label = QLabel(_("Проверка…"))
        self._auto_trim_label.setWordWrap(True)
        self._auto_trim_label.setTextFormat(Qt.TextFormat.RichText)
        auto_layout.addWidget(self._auto_trim_label)
        self._btn_auto_trim = QPushButton(_("Включить еженедельный TRIM"))
        self._btn_auto_trim.clicked.connect(self._on_enable_auto_trim)
        self._btn_auto_trim.setVisible(False)
        self._auto_period = QComboBox()
        for label, key in ((_("Ежедневно"), "daily"), (_("Еженедельно"), "weekly"),
                           (_("Ежемесячно"), "monthly"), (_("По умолчанию системы"), "default")):
            self._auto_period.addItem(label, key)
        self._auto_period.setCurrentIndex(1)
        self._btn_auto_apply = QPushButton(_("Применить частоту"))
        self._btn_auto_apply.clicked.connect(self._on_apply_period)
        self._btn_auto_disable = QPushButton(_("Выключить автоматический TRIM"))
        self._btn_auto_disable.clicked.connect(self._on_disable_auto_trim)
        auto_row = QHBoxLayout()
        auto_row.addWidget(self._btn_auto_trim)
        auto_row.addWidget(self._auto_period)
        auto_row.addWidget(self._btn_auto_apply)
        auto_row.addWidget(self._btn_auto_disable)
        for w in (self._auto_period, self._btn_auto_apply, self._btn_auto_disable):
            w.setVisible(False)
        auto_row.addStretch()
        auto_layout.addLayout(auto_row)
        layout.addWidget(auto_box)
        self._auto_box = auto_box
        # Группы TRIM-оптимизации (SSD/NVMe/флешки)
        self._trim_boxes = [desc_box, mp_box, ctrl_box, auto_box]

        # Firmware (fwupd) — только проверка
        fw_box = QGroupBox(_("Прошивка накопителя (fwupd / LVFS)"))
        fw_layout = QVBoxLayout(fw_box)
        self._fw_label = QLabel(_("Нажмите «Проверить», чтобы узнать, есть ли обновление прошивки для этого диска. "
                                  "Установка прошивки программой не выполняется."))
        self._fw_label.setWordWrap(True)
        self._fw_label.setTextFormat(Qt.TextFormat.RichText)
        self._fw_label.setOpenExternalLinks(True)
        fw_layout.addWidget(self._fw_label)
        self._btn_fw = QPushButton(_("Проверить обновление прошивки"))
        self._btn_fw.clicked.connect(self._on_check_firmware)
        fw_row = QHBoxLayout()
        fw_row.addWidget(self._btn_fw)
        fw_row.addStretch()
        fw_layout.addLayout(fw_row)
        layout.addWidget(fw_box)
        self._fw_box = fw_box

        # --- Все типы: «Если диск завис, пропадает или не отвечает» ---
        self._hang_box = QGroupBox(_("Если диск завис, пропадает или не отвечает"))
        hang_layout = QVBoxLayout(self._hang_box)
        hang_hint = QLabel(
            _("Перезапуск подключения обновляет устройство без перезагрузки "
              "компьютера. Работы на диске при этом прерываются."))
        hang_hint.setWordWrap(True)
        hang_hint.setStyleSheet(themed("font-size: 12px; color: #555;"))
        hang_layout.addWidget(hang_hint)
        hang_row = QHBoxLayout()
        self._btn_reset = QPushButton(_("Перезапустить подключение диска…"))
        self._btn_reset.setAccessibleName(_("Перезапустить подключение диска"))
        self._btn_reset.setEnabled(False)
        self._btn_reset.clicked.connect(self._on_reset_clicked)
        hang_row.addWidget(self._btn_reset)
        hang_row.addStretch()
        hang_layout.addLayout(hang_row)
        self._hang_reason = QLabel("")
        self._hang_reason.setWordWrap(True)
        self._hang_reason.setStyleSheet(themed("font-size: 11px; color: #7f8c8d;"))
        self._hang_reason.setVisible(False)
        hang_layout.addWidget(self._hang_reason)
        layout.addWidget(self._hang_box)

        # Log
        log_box = QGroupBox(_("Журнал операций"))
        log_layout = QVBoxLayout(log_box)
        self._log_text = QTextEdit()
        self._log_text.setReadOnly(True)
        self._log_text.setMaximumHeight(200)
        self._log_text.setStyleSheet(themed("font-family: monospace; font-size: 11px;"))
        log_layout.addWidget(self._log_text)
        layout.addWidget(log_box)

        layout.addStretch()
        scroll.setWidget(inner)
        root.addWidget(scroll)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_device(self, path: str) -> None:
        self._current_path = path
        snap = self._store.device(path)
        if snap:
            self._current_device_type = snap.device_type
        else:
            self._current_device_type = None
        self._detect_caps()
        self._apply_caps()
        self._sync_pm_device()
        self._load_scan_summary(snap)
        self._refresh_surface_status()
        self._refresh_mount_list()
        self._update_state()
        self._refresh_auto_trim()
        self._fw_label.setText(_("Нажмите «Проверить», чтобы узнать, есть ли обновление прошивки для этого диска. "
                                 "Установка прошивки программой не выполняется."))

    # ------------------------------------------------------------------
    # Disk-type capabilities (W2.4)
    # ------------------------------------------------------------------

    def _detect_caps(self) -> None:
        """Определить тип диска и транспорт через sysfs (без root)."""
        if not self._current_path:
            self._caps = None
            return
        try:
            self._caps = device_capabilities.detect(
                self._current_path, self._current_device_type or "")
        except Exception as exc:  # sysfs недоступен и т.п.
            logger.warning("device_capabilities.detect failed: %s", exc)
            self._caps = None

    def _apply_caps(self) -> None:
        """Показать/выключить группы по типу диска и способу подключения."""
        caps = self._caps
        kind = caps.kind if caps else "unknown"
        is_hdd = kind == "hdd"
        is_flash = kind in ("ssd", "nvme", "usb_flash")

        self._usb_banner.setVisible(bool(caps and caps.via_usb))
        self._power_box.setVisible(is_hdd)
        self._surface_box.setVisible(is_hdd)
        for box in self._trim_boxes:
            box.setVisible(is_flash)
        self._trim_reason.setVisible(False)
        self._fw_box.setVisible(kind in ("ssd", "nvme"))

        # Кнопки ремонта поверхности — по capability + найденным
        # bad-секторам + свободен ли диск (см. _refresh_surface_buttons);
        # вызывается и на пути «caps нет», иначе остались бы включёнными
        # от прошлого диска.
        self._refresh_surface_buttons()

        if not caps:
            for label in (self._power_reason, self._surface_reason,
                          self._hang_reason):
                label.setVisible(False)
            self._btn_reset.setEnabled(False)
            return

        self._apply_capability(caps.power_management,
                               [self._pm_view], self._power_reason)
        # Причина недоступности ремапа/проверки записью — под группой.
        self._apply_capability(caps.remap, [], self._surface_reason)
        self._apply_capability(caps.controller_reset, [], self._hang_reason)
        # USB-диски capability недоступна, но мастер всё равно открывается —
        # он показывает совет переподключить кабель.
        self._btn_reset.setEnabled(
            caps.controller_reset.available or caps.via_usb)
        if is_flash:
            self._apply_capability(
                caps.trim,
                [self._mp_box, self._ctrl_box, self._auto_box],
                self._trim_reason)
        else:
            for w in (self._mp_box, self._ctrl_box, self._auto_box):
                w.setEnabled(True)

    @staticmethod
    def _apply_capability(cap: Capability, widgets: list,
                          reason_label: QLabel) -> None:
        """Выключить виджеты и показать строку причины, если capability недоступна."""
        for w in widgets:
            w.setEnabled(cap.available)
        if cap.available:
            reason_label.setText("")
            reason_label.setVisible(False)
        else:
            reason_label.setText(_reason_text(cap.reason))
            reason_label.setVisible(True)

    def _sync_pm_device(self) -> None:
        """Держать цель встроенной панели питания синхронной с выбранным диском.

        Панель получает set_device при каждой смене caps (в т.ч. из
        _on_device_updated — диск может быть переклассифицирован); когда
        capability недоступна, цель очищается. Воркер предыдущего диска
        продолжает работать — его колбэки отфильтруют чужие результаты
        по _worker_device.
        """
        pm = self._pm_view
        caps = self._caps
        pm_ok = bool(caps and caps.kind == "hdd"
                     and caps.power_management.available)
        target = self._current_path if pm_ok and self._current_path else ""
        if getattr(pm, "_current_path", None) == target:
            return
        # Воркер прошлого диска не отсоединяем: обработчики отбрасывают
        # чужие результаты по _worker_device, а _on_apply_finished должен
        # доехать до сохранения профиля исходного диска.
        pm.set_device(target)

    def _on_copy_clicked(self) -> None:
        if self._current_path:
            self.copy_data_requested.emit(self._current_path)

    def _on_reset_clicked(self) -> None:
        """Открыть мастер перезапуска подключения (W3.3)."""
        if not self._current_path:
            return
        from ui.wizards.reset_wizard import ResetWizard
        caps = self._caps
        kind = caps.kind if caps else "unknown"
        via_usb = bool(caps and caps.via_usb)
        snap = self._store.device(self._current_path)
        model = (snap.model or "") if snap else ""
        manual_required = bool(
            getattr(self._app_cfg, "manual_mode_only", True))
        wiz = ResetWizard(
            self._current_path, kind=kind, via_usb=via_usb, model=model,
            op_mode_mgr=self._op_mode_mgr, manual_required=manual_required,
            recovery_active=self._recovery_active, parent=self,
        )
        # open(), не exec(): не блокирует цикл событий (и тесты offscreen).
        self._reset_wizard = wiz
        wiz.open()

    # ------------------------------------------------------------------
    # «Ремонт поверхности» — статус последней проверки
    # ------------------------------------------------------------------

    def _load_scan_summary(self, snap: Optional[DeviceSnapshot]) -> None:
        """Прочитать сводку последнего скана поверхности для устройства.

        Имена /dev/sdX переиспользуются: файл принимается только при точном
        совпадении номера носителя — и в имени файла, и в meta-записи.
        У карты номер — media-<diskseq>-<size>-<boot> (серийник ридера не её),
        как и в SurfaceScanPanel._op_serial.
        """
        self._scan_summary = None
        if not self._current_path:
            return
        serial = (media_identity(self._current_path)
                  or ((snap.serial or "") if snap else "")).strip()
        if not serial:
            return
        name = _safe_name(Path(self._current_path).name)
        # Точное имя результата (как у _surface_result_path в helper'е).
        # Glob "{name}.*.ndjson" нельзя: он ловит и журналы refresh
        # ("*.refresh.ndjson") — тогда отчёт рефреша, не видящий битые
        # сектора, мог заместить отчёт скана и скрыть их.
        latest = _SURFACE_DIR / f"{name}.{_safe_name(serial)}.ndjson"
        if not latest.is_file():
            return
        try:
            with latest.open(encoding="utf-8") as fh:
                summary = summarize(fh)
        except OSError as exc:
            logger.warning("Cannot read surface scan file %s: %s", latest, exc)
            return
        if summary.serial != serial:
            logger.warning(
                "Scan file %s belongs to another disk (serial %r != %r)",
                latest, summary.serial, serial)
            return
        self._scan_summary = summary

    def _refresh_surface_status(self) -> None:
        s = self._scan_summary
        bad = len(s.bad_sectors) if s else 0
        if s is None:
            text = _("Проверка поверхности ещё не выполнялась — "
                     "её можно запустить в разделе «Диагностика».")
        elif s.error:
            text = _("Последняя проверка поверхности завершилась ошибкой.")
        elif not s.finished:
            text = _("Последняя проверка поверхности не была завершена "
                     "({done} из {total} блоков).").format(
                         done=s.done_blocks, total=s.total_blocks)
        elif bad:
            text = _("Проверка завершена: найдено нечитаемых секторов — {n}. "
                     "Сначала скопируйте данные.").format(n=bad)
        else:
            text = _("Проверка завершена: нечитаемых секторов не найдено.")
        self._surface_status.setText(text)
        self._btn_remap.setText(
            _("Отремонтировать {n} секторов…").format(n=bad) if bad
            else _("Отремонтировать секторы…"))
        self._refresh_surface_buttons()

    def _recovery_busy(self) -> bool:
        """True, пока открыта сессия копирования — ремонт поверхности
        на занятом диске начинать нельзя."""
        fn = self._recovery_active
        if fn is None:
            return False
        try:
            val = fn()
        except Exception:  # noqa: BLE001 — неизвестное не блокирует
            return False
        return bool(val[0] if isinstance(val, tuple) else val)

    def _refresh_surface_buttons(self) -> None:
        """Доступность мастеров ремапа и проверки записью.

        Условия: capability remap (hdd и не через USB-мост), свободный диск
        (нет активной сессии копирования); для ремапа дополнительно —
        найденные проверкой поверхности нечитаемые сектора.
        """
        caps = self._caps
        ok = bool(caps and caps.remap.available)
        busy = self._recovery_busy()
        bad = bool(self._scan_summary and self._scan_summary.bad_sectors)
        self._btn_remap.setEnabled(ok and bad and not busy)
        self._btn_verify.setEnabled(ok and not busy)
        self._btn_erase.setEnabled(bool(self._current_path) and not busy)
        if not ok:
            self._btn_remap.setToolTip("")
            self._btn_verify.setToolTip("")
        elif busy:
            tip = _("Недоступно, пока идёт копирование данных.")
            self._btn_remap.setToolTip(tip)
            self._btn_verify.setToolTip(tip)
        else:
            self._btn_remap.setToolTip(
                "" if bad else _(
                    "Сначала проверка поверхности должна найти "
                    "нечитаемые сектора — её можно запустить в разделе "
                    "«Диагностика»."))
            self._btn_verify.setToolTip("")

    def _open_after_media_capture(self, snap, what: str, open_fn) -> None:
        """Снять метки носителя в фоне и открыть мастер через
        ``open_fn(identity, state, mark)``.

        Сбор меток — несколько вызовов udev/blkid (блокирующие, секунды):
        идёт в CallWorker, чтобы не вешать UI. Внутри media_capture state
        сверяется до и после сбора; здесь — ещё и с ``snap.media_state``:
        снимок описывал бы другой носитель, если карту сменили, а стор
        ещё не обновился — тогда мастер со «старыми» данными не открываем.
        """
        if self._media_pending or not self._current_path:
            return
        path = self._current_path
        snap_state = (snap.media_state or "") if snap is not None else ""
        self._media_pending = True

        def done(marks):
            self._media_pending = False
            if self._current_path != path:
                # Пользователь уже выбрал другой диск — молча выходим.
                return
            if marks is None or isinstance(marks, Exception):
                logger.info("%s refused: media marks unavailable at %s",
                            what, path)
                QMessageBox.warning(
                    self, _("Внимание"),
                    _("Носитель на этом месте сменился. Ничего не стёрто. "
                      "Если вы меняли карту — откройте мастер заново."))
                return
            ident, state, mark = marks
            if snap_state and state != snap_state:
                logger.info("%s refused: media at %s changed since snapshot",
                            what, path)
                QMessageBox.warning(
                    self, _("Внимание"),
                    _("Носитель на этом месте сменился. Ничего не стёрто. "
                      "Если вы меняли карту — откройте мастер заново."))
                return
            open_fn(ident, state, mark)

        self._run_async(lambda: media_capture(path), done)

    def _on_remap_clicked(self) -> None:
        """Открыть мастер ремапа найденных сканом секторов (W3.x)."""
        sectors = list(self._scan_summary.bad_sectors) if self._scan_summary else []
        if not self._current_path or not sectors:
            return
        from ui.wizards.remap_wizard import RemapWizard
        snap = self._store.device(self._current_path)
        if snap is not None and snap.media_state \
                and media_state(self._current_path) != snap.media_state:
            # media_state — два чтения sysfs, без подпроцессов: можно
            # синхронно. Снимок описывает другой носитель — не открываем.
            logger.info("remap wizard refused: media at %s changed "
                        "since snapshot", self._current_path)
            QMessageBox.warning(
                self, _("Внимание"),
                _("Носитель на этом месте сменился. Ничего не стёрто. "
                  "Если вы меняли карту — откройте мастер заново."))
            return
        wiz = RemapWizard(
            self._current_path,
            # Файлы скана называются номером носителя: для съёмного это
            # media-…, не серийник ридера.
            media_identity(self._current_path)
            or ((snap.serial or "") if snap else ""),
            sectors,
            model=(snap.model or "") if snap else "",
            op_mode_mgr=self._op_mode_mgr,
            manual_required=bool(
                getattr(self._app_cfg, "manual_mode_only", True)),
            parent=self,
        )
        wiz.open_copy_wizard.connect(
            lambda: self.copy_data_requested.emit(self._current_path))
        # open(), не exec(): не блокирует цикл событий (и тесты offscreen).
        self._remap_wizard = wiz
        wiz.open()

    def _on_verify_clicked(self) -> None:
        """Открыть мастер проверки записью без потери данных (badblocks -n)."""
        if not self._current_path:
            return
        snap = self._store.device(self._current_path)

        def open_wizard(ident, state, mark):
            from ui.wizards.badblocks_wizard import BadblocksWizard
            wiz = BadblocksWizard(
                self._current_path,
                ident or ((snap.serial or "") if snap else ""),
                model=(snap.model or "") if snap else "",
                size_bytes=(snap.capacity_bytes or 0) if snap else 0,
                op_mode_mgr=self._op_mode_mgr,
                manual_required=bool(
                    getattr(self._app_cfg, "manual_mode_only", True)),
                media_state=state,
                media_mark=mark,
                parent=self,
            )
            wiz.open_copy_wizard.connect(
                lambda: self.copy_data_requested.emit(self._current_path))
            self._verify_wizard = wiz
            wiz.open()

        self._open_after_media_capture(snap, "verify wizard", open_wizard)

    def _on_erase_clicked(self) -> None:
        """Открыть мастер безвозвратного стирания диска."""
        snap = self._store.device(self._current_path) if self._current_path else None
        if snap is None:
            return

        def open_wizard(ident, state, mark):
            from ui.wizards.erase_wizard import EraseWizard
            self._erase_wizard = EraseWizard(
                snap.path, snap.serial or "", snap.capacity_bytes or 0,
                model=snap.model or "", op_mode_mgr=self._op_mode_mgr,
                identity=ident,
                media_state=state,
                media_mark=mark,
                manual_required=bool(
                    getattr(self._app_cfg, "manual_mode_only", True)),
                helper_path=self._helper_path, parent=self)
            self._erase_wizard.open()

        self._open_after_media_capture(snap, "erase wizard", open_wizard)

    # ------------------------------------------------------------------
    # State management
    # ------------------------------------------------------------------

    def _refresh_mount_list(self) -> None:
        self._mount_list.clear()
        if not self._current_path:
            self._mount_status.setText(_("Устройство не выбрано."))
            return
        entries = get_trim_targets(self._current_path)
        if entries:
            for e in entries:
                item = QListWidgetItem(f"{e.mountpoint}  ({e.device}, {e.fstype})")
                self._mount_list.addItem(item)
            self._mount_status.setText(
                _("Найдено точек монтирования: {n}").format(n=len(entries))
            )
        else:
            self._mount_status.setText(_("Нет примонтированных разделов."))

    def _update_state(self) -> None:
        busy = self._worker is not None and self._worker.isRunning()
        has_device = bool(self._current_path)
        has_mounts = self._mount_list.count() > 0
        trim_ok = is_trim_supported(self._current_device_type or "")
        trim_visible = not self._desc_box.isHidden()

        # Banner logic
        if has_device and trim_visible and not trim_ok:
            self._show_banner(
                "neutral",
                _("TRIM применим только к SSD/NVMe. Для HDD эта операция не поддерживается."),
            )
        elif has_device and trim_visible and not has_mounts:
            self._show_banner(
                "warning",
                _("Нет примонтированных разделов для выполнения TRIM."),
            )
        else:
            self._banner.setVisible(False)

        self._btn_trim.setEnabled(has_device and has_mounts and trim_ok and not busy)
        self._progress.setVisible(busy)

        if not has_device:
            self._btn_trim.setToolTip(_("Выберите устройство."))
        elif not trim_ok:
            self._btn_trim.setToolTip(_("TRIM применим только к SSD/NVMe."))
        elif not has_mounts:
            self._btn_trim.setToolTip(_("Нет примонтированных разделов."))
        elif busy:
            self._btn_trim.setToolTip(_("TRIM выполняется…"))
        else:
            self._btn_trim.setToolTip("")

    def _show_banner(self, level: str, text: str) -> None:
        colors = {
            "danger":  ("background: #f9ebea; border: 1px solid #e74c3c; color: #c0392b;", "⛔"),
            "warning": ("background: #fef9e7; border: 1px solid #f39c12; color: #7d6608;", "⚠"),
            "ok":      ("background: #eafaf1; border: 1px solid #27ae60; color: #1e8449;", "✅"),
            "neutral": ("background: #f2f3f4; border: 1px solid #95a5a6; color: #566573;", "ℹ"),
        }
        style, icon = colors.get(level, colors["neutral"])
        self._banner.setText(f"{icon} {text}")
        self._banner.setStyleSheet(themed(f"padding: 10px; border-radius: 4px; font-size: 12px; {style}"))
        self._banner.setVisible(True)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _on_trim_clicked(self) -> None:
        if not self._current_path:
            return
        entries = get_trim_targets(self._current_path)
        mount_points = [e.mountpoint for e in entries]
        if not mount_points:
            return

        self._log_text.clear()
        self._log(_("Запуск TRIM для {dev} (точек монтирования: {n})...").format(
            dev=self._current_path, n=len(mount_points)))
        self._status_label.setText(_("Выполняется TRIM…"))

        self._worker = TrimWorker(
            self._current_path,
            mount_points,
            helper_path=self._helper_path,
            parent=self,
        )
        self._worker.progress.connect(self._on_trim_progress)
        self._worker.trim_finished.connect(self._on_trim_finished)
        self._worker.start()
        self._update_state()

    @pyqtSlot(str)
    def _on_trim_progress(self, msg: str) -> None:
        self._log(msg)

    @pyqtSlot(object)
    def _on_trim_finished(self, report: TrimReport) -> None:
        self._worker = None
        self._update_state()

        for r in report.results:
            if r.ok:
                trimmed_mb = r.trimmed_bytes / (1024 * 1024)
                self._log(_("✅ {mp}: {mb:.1f} МБ освобождено ({s:.1f} с)").format(
                    mp=r.mountpoint, mb=trimmed_mb, s=r.duration_s))
                if r.stdout:
                    self._log(f"   {r.stdout}")
            else:
                self._log(_("❌ {mp}: ошибка — {err}").format(mp=r.mountpoint, err=r.error))

        total_mb = report.total_trimmed_bytes / (1024 * 1024)
        self._log("\n" + _("Итого: {mb:.1f} МБ освобождено за {s:.1f} с").format(
            mb=total_mb, s=report.total_duration_s))

        if report.all_ok:
            self._status_label.setText(
                _("TRIM завершён: {mb:.1f} МБ освобождено").format(mb=total_mb)
            )
            self._status_label.setStyleSheet(themed("font-size: 11px; color: #27ae60;"))
        elif report.partial_ok:
            self._status_label.setText(_("TRIM завершён с ошибками."))
            self._status_label.setStyleSheet(themed("font-size: 11px; color: #f39c12;"))
        else:
            self._status_label.setText(_("TRIM не удался."))
            self._status_label.setStyleSheet(themed("font-size: 11px; color: #e74c3c;"))

    # ------------------------------------------------------------------
    # Auto TRIM / firmware
    # ------------------------------------------------------------------

    def _run_async(self, fn, on_done) -> None:
        w = CallWorker(fn, parent=self)
        self._aux_workers.append(w)

        def _finish(result):
            if w in self._aux_workers:
                self._aux_workers.remove(w)
            on_done(result)

        w.done.connect(_finish)
        w.start()

    def _refresh_auto_trim(self) -> None:
        if not self._current_path:
            return
        path = self._current_path
        self._run_async(lambda: get_trim_status(path), self._render_auto_trim)

    def _render_auto_trim(self, st) -> None:
        if isinstance(st, Exception) or not isinstance(st, TrimStatus):
            self._auto_trim_label.setText(_("Не удалось определить статус автоматического TRIM."))
            return
        lines = []
        if st.timer == "enabled":
            lines.append("✅ " + _("Автоматический TRIM включён (fstrim.timer)."))
            names = {"daily": _("ежедневно"), "weekly": _("еженедельно"), "monthly": _("ежемесячно")}
            if st.schedule:
                lines.append(_("Расписание: {s}").format(s=names.get(st.schedule, st.schedule)))
                idx = self._auto_period.findData(st.schedule)
                if idx >= 0:
                    self._auto_period.setCurrentIndex(idx)
            if st.next_run:
                lines.append(_("Следующий запуск: {t}").format(t=st.next_run))
            if st.last_run and st.last_run != "n/a":
                lines.append(_("Последний запуск: {t}").format(t=st.last_run))
        elif st.timer == "disabled":
            lines.append("⚠ " + _("Автоматический TRIM выключен: диск не очищается от неиспользуемых блоков сам."))
        elif st.timer == "missing":
            lines.append("ℹ " + _("В системе нет fstrim.timer (пакет util-linux/systemd). Используйте ручной запуск ниже."))
        else:
            lines.append("ℹ " + _("Статус fstrim.timer определить не удалось."))
        if st.disk_discard is True:
            lines.append("✅ " + _("Диск поддерживает TRIM (discard)."))
        elif st.disk_discard is False:
            lines.append("⚠ " + _("Диск или его подключение не сообщают о поддержке TRIM."))
        bad = [f"{mp} ({fs or '?'})" for mp, fs, ok in st.mounts if ok is False]
        if bad:
            lines.append("⚠ " + _("Файловые системы без поддержки TRIM: {l}").format(l=", ".join(bad)))
        self._auto_trim_label.setText("<br>".join(lines))
        self._btn_auto_trim.setVisible(st.timer == "disabled")
        for w in (self._auto_period, self._btn_auto_apply, self._btn_auto_disable):
            w.setVisible(st.timer == "enabled")

    def _run_timer_action(self, fn, ok_msg: str, fail_msg: str) -> None:
        buttons = (self._btn_auto_trim, self._btn_auto_apply, self._btn_auto_disable)
        for b in buttons:
            b.setEnabled(False)

        def _done(res):
            for b in buttons:
                b.setEnabled(True)
            if isinstance(res, dict) and res.get("ok"):
                self._log("✅ " + ok_msg)
                self._refresh_auto_trim()
                return
            err = (res.get("error") or res.get("stderr") or "unknown") if isinstance(res, dict) else str(res)
            hint = _(" (возможно, нужно обновить helper)") if err == "unknown_command" else ""
            self._log(f"❌ {fail_msg}: {err}{hint}")
            self._auto_trim_label.setText(self._auto_trim_label.text() + "<br>❌ " + fail_msg + ": " + str(err) + hint)

        self._run_async(fn, _done)

    def _on_enable_auto_trim(self) -> None:
        self._run_timer_action(lambda: fstrim_timer_enable_via_helper(helper_path=self._helper_path),
                               _("fstrim.timer включён"), _("Не удалось включить fstrim.timer"))

    def _on_disable_auto_trim(self) -> None:
        self._run_timer_action(lambda: fstrim_timer_disable_via_helper(helper_path=self._helper_path),
                               _("fstrim.timer выключен"), _("Не удалось выключить fstrim.timer"))

    def _on_apply_period(self) -> None:
        period = self._auto_period.currentData()
        self._run_timer_action(lambda: fstrim_timer_schedule_via_helper(period, helper_path=self._helper_path),
                               _("Частота TRIM изменена: {p}").format(p=self._auto_period.currentText()),
                               _("Не удалось изменить частоту TRIM"))

    def _on_check_firmware(self) -> None:
        snap = self._store.device(self._current_path) if self._current_path else None
        if snap is None:
            return
        device = self._current_path
        self._btn_fw.setEnabled(False)
        self._fw_label.setText(_("Проверяю каталог прошивок…"))
        serial, model = snap.serial or "", snap.model or ""
        self._run_async(
            lambda: check_firmware(serial, model),
            lambda st: self._render_firmware(st, device))

    def _render_firmware(self, st, device: str = "") -> None:
        self._btn_fw.setEnabled(True)
        if isinstance(st, Exception) or not isinstance(st, FirmwareStatus):
            self._fw_label.setText("❌ " + _("Проверка прошивки не удалась: ") + str(st))
            return
        self._record_firmware(st, device or self._current_path)
        head = f"<b>{st.device_name}</b> ({st.vendor}), " + _("текущая прошивка") + f": <b>{st.current_version}</b>"
        msg = {
            "no_fwupd": "ℹ " + _("Пакет fwupd не установлен — проверить прошивку нельзя."),
            "no_device": "ℹ " + _("Производитель этого диска не публикует прошивки через LVFS/fwupd. "
                                   "Проверьте сайт производителя."),
            "not_updatable": "ℹ " + _("fwupd видит диск, но не умеет обновлять его прошивку."),
            "remote_disabled": "⚠ " + _("Источник прошивок LVFS отключён, поэтому «обновлений нет» утверждать нельзя. "
                                        "Включить: sudo fwupdmgr enable-remote lvfs (отправляет запрос в LVFS), затем проверьте снова."),
            "no_releases": "ℹ " + _("В каталоге LVFS нет прошивок для этой модели, поэтому проверить нечего. Это не значит, что "
                                    "новой прошивки не существует: многие производители выпускают её только через "
                                    "свои программы (часто для Windows) или образы на сайте поддержки. "
                                    "Проверьте сайт и утилиту производителя."),
            "up_to_date": "✅ " + _("Установлена актуальная прошивка (по каталогу LVFS)."),
            "update_available": "⬆ " + _("Доступно обновление прошивки."),
            "error": "❌ " + _("Ошибка fwupd: ") + st.detail,
        }.get(st.state, st.state)
        parts = [msg]
        if st.state in ("up_to_date", "no_releases", "update_available", "remote_disabled", "not_updatable"):
            parts.insert(0, head)
        for r in st.releases:
            crit = ("🔴 " + _("содержит важные исправления")) if r.critical else ""
            parts.append(f"<b>{r.version}</b> {crit}")
            if r.summary:
                parts.append(r.summary)
            if r.description:
                parts.append(r.description[:600])
            if r.issues:
                parts.append(_("Закрытые проблемы: ") + ", ".join(r.issues))
        if st.state == "update_available":
            os_name = _os_pretty_name()
            note = _("Установка (в вашей системе {os}): sudo fwupdmgr update. ").format(os=os_name)
            if st.requires_ac:
                note += _("Нужно питание от сети. ")
            if st.needs_reboot:
                note += _("Потребуется перезагрузка. ")
            parts.append(note + _("Перед обновлением сделайте резервную копию."))
        # Если LVFS не помог — куда идти за прошивкой (версии у производителей не получить)
        if st.state in ("no_device", "no_releases", "remote_disabled", "not_updatable", "up_to_date"):
            snap = self._store.device(self._current_path) if self._current_path else None
            hint = vendor_firmware_hint((snap.model if snap else "") or st.device_name, st.vendor)
            if hint:
                parts.append(_("Официальный источник прошивок: {v} — {t}: ").format(v=hint.vendor, t=_(hint.tool))
                             + f'<a href="{hint.url}">{hint.url}</a>')
        self._fw_label.setText("<br>".join(parts))

    def _record_firmware(self, st: FirmwareStatus,
                         device: Optional[str] = None) -> None:
        """Итог проверки прошивки — в историю проверок.

        Не пишем, когда проверка не состоялась: нет fwupd («no_fwupd»)
        или сама команда fwupd упала («error») — это не результат проверки.
        Диск — захваченный при запуске: проверка шла по его серийнику,
        писать надо на него, а не на текущий выбор на экране.
        """
        result = {"up_to_date": "passed", "update_available": "warning",
                  "no_releases": "info", "no_device": "info",
                  "not_updatable": "info", "remote_disabled": "info"}.get(st.state)
        device = device or self._current_path
        if result is None or not device:
            return
        from core.check_recorder import record_check
        record_check(
            device, "firmware_check", result,
            {"state": st.state,
             "current_version": st.current_version,
             "latest_version": st.releases[0].version if st.releases else "",
             "updates_available": len(st.releases),
             "critical_updates": sum(1 for r in st.releases if r.critical)})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _log(self, msg: str) -> None:
        self._log_text.append(msg)
        logger.info("MaintenanceView: %s", msg)

    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path != self._current_path:
            return
        self._current_device_type = snap.device_type
        self._detect_caps()
        self._apply_caps()
        self._sync_pm_device()
        self._refresh_mount_list()
        self._update_state()
