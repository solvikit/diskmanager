"""ui/views/repair_view.py — Repair & Recovery view (Manual-mode only).

All privileged operations go through pkexec helper via privileged_helper.
GUI never runs as root. No direct subprocess/smartctl calls in this module.
"""

from __future__ import annotations

from dataclasses import replace
import logging
import re
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import (
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from ui.theme_helpers import themed, semantic, primary_button_qss

from core.device_state_store import DeviceStateStore, DeviceSnapshot
from core.disk_device import DiskDevice
from core.i18n import _
from core.mount_guard import is_device_mounted
from core.controller_identity import identify_controller_fallback
from core.privileged_helper import (
    selftest_abort_via_helper,
    selftest_status_via_helper,
    selftest_via_helper,
    sg_logs_via_helper,
    nvme_error_log_via_helper,
)
from ui.widgets.message_box import question as _confirm_q
from ui.widgets.message_box import critical as _crit_q, warning as _warn_q

logger = logging.getLogger(__name__)

_POLL_INTERVAL_MS = 5000


class _SelftestWorker(QThread):
    """Run a blocking helper call off the GUI thread."""

    finished = pyqtSignal(dict)

    def __init__(self, fn, *args, **kwargs):
        super().__init__()
        self._fn = fn
        self._args = args
        self._kwargs = kwargs

    def run(self):
        try:
            result = self._fn(*self._args, **self._kwargs)
        except Exception as exc:
            result = {"error": str(exc)}
        self.finished.emit(result)


class RepairView(QWidget):
    op_mode_changed = pyqtSignal()   # emitted after mode switch via banner

    """SMART self-test orchestration — Manual-mode only.

    All privileged operations are routed through pkexec helper:
      selftest_via_helper / selftest_abort_via_helper / selftest_status_via_helper
    No direct subprocess or smartctl calls in this class.
    """

    def __init__(
        self,
        store: DeviceStateStore,
        *,
        op_mode_mgr=None,
        helper_path: Optional[str] = None,
        history_store=None,
        expert_gate=None,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._store = store
        self._op_mode_mgr = op_mode_mgr
        self._helper_path = helper_path
        self._history_store = history_store
        self._expert_gate = expert_gate
        self._current_path: Optional[str] = None
        self._test_running = False
        self._worker: Optional[_SelftestWorker] = None
        self._hw_reset_type: Optional[str] = None
        self._hw_reset_device: Optional[str] = None
        self._errlog_device: Optional[str] = None

        self._build_ui()

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(_POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_test_progress)

        store.device_updated.connect(self._on_device_updated)

        if self._expert_gate is not None:
            self._expert_gate.changed.connect(lambda _on: self._apply_expert_visibility())
        self._apply_expert_visibility()

    # ------------------------------------------------------------------
    # Simple / Expert mode
    # ------------------------------------------------------------------
    def _is_expert(self) -> bool:
        return self._expert_gate.enabled if self._expert_gate is not None else True

    def _scope_text(self) -> str:
        if self._is_expert():
            return (
                f"&#8505;  <b>{_('Только диагностические операции')}</b><br>"
                f"{_('Запускает SMART self-test через')} <code>pkexec helper &rarr; smartctl</code>. "
                f"{_('Никакой записи, форматирования или изменения данных.')}<br>"
                f"{_('Доступно только в')} <b>{_('Ручном режиме')}</b>."
            )
        return (
            f"&#8505;  <b>{_('Только проверки диска')}</b><br>"
            + _("Здесь запускаются встроенные проверки состояния диска — "
                "они ничего не записывают и не изменяют данные.")
            + f"<br>{_('Доступно только в')} <b>{_('Ручном режиме')}</b>."
        )

    def _apply_expert_visibility(self) -> None:
        expert = self._is_expert()
        # Controller reset stays reachable in Simple mode for
        # controller:* devices — that reset is the only in-app fix for
        # a ControllerFault, hiding it would leave the user stuck.
        is_controller = (self._current_path or "").startswith("controller:")
        self._hw_reset_box.setVisible(expert or is_controller)
        self._reset_modes_label.setVisible(expert or is_controller)
        self._scope_label.setText(self._scope_text())
        # FS repair is a destructive action — hidden entirely in Simple mode
        self._tabs.setTabVisible(1, expert)
        self._update_buttons()

    # ------------------------------------------------------------------
    # UI construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        from ui.views.op_mode_banner import OpModeBanner
        self._mode_banner = OpModeBanner(self._op_mode_mgr)
        self._mode_banner.changed.connect(self._on_op_mode_changed)
        root.addWidget(self._mode_banner)

        # Tab: Диагностика | История
        self._tabs = QTabWidget()
        root.addWidget(self._tabs)

        # --- Tab 0: Repair controls (original content) ---
        repair_widget = QWidget()
        repair_layout = QVBoxLayout(repair_widget)
        repair_layout.setContentsMargins(0, 4, 0, 0)
        repair_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        cl = QVBoxLayout(content)
        cl.setSpacing(10)
        scroll.setWidget(content)
        repair_layout.addWidget(scroll)

        cl.addWidget(self._build_scope_warning())
        cl.addWidget(self._build_modes_guide())
        cl.addWidget(self._build_device_info_box())

        self._controller_fault_banner = self._build_controller_fault_banner()
        cl.addWidget(self._controller_fault_banner)

        self._stabilization_box = self._build_stabilization_box()
        cl.addWidget(self._stabilization_box)
        self._selftest_box = self._build_selftest_controls()
        cl.addWidget(self._selftest_box)
        self._hw_reset_box = self._build_advanced_reset_controls()
        cl.addWidget(self._hw_reset_box)
        self._error_log_box = self._build_error_log_controls()
        cl.addWidget(self._error_log_box)

        self._progress_box = self._build_progress_box()
        cl.addWidget(self._progress_box)
        cl.addWidget(self._build_log_box())
        cl.addStretch()

        self._tabs.addTab(repair_widget, _("Диагностика"))

        # --- Tab 1: FS Repair (TODO 10.11) ---
        from ui.views.fs_repair_view import FSRepairView
        self._fs_repair_view = FSRepairView(
            self._store,
            op_mode_mgr=self._op_mode_mgr,
            helper_path=self._helper_path,
        )
        fs_wrapper = QWidget()
        fs_layout = QVBoxLayout(fs_wrapper)
        fs_layout.setContentsMargins(0, 4, 0, 0)
        fs_layout.addWidget(self._fs_repair_view)
        self._tabs.addTab(fs_wrapper, _("Восстановление"))

        # --- Tab 2: Recovery Session Dashboard (TODO 10.7) ---
        from ui.views.recovery_session_dashboard import RecoverySessionDashboard
        self._session_dashboard = RecoverySessionDashboard()
        if self._history_store is not None:
            self._session_dashboard.set_history_store(self._history_store)
        dashboard_wrapper = QWidget()
        dw_layout = QVBoxLayout(dashboard_wrapper)
        dw_layout.setContentsMargins(0, 4, 0, 0)
        dw_layout.addWidget(self._session_dashboard)
        self._tabs.addTab(dashboard_wrapper, _("История"))
        self._tabs.currentChanged.connect(self._on_tab_changed)

        self._refresh_mode_banner()

    def _build_scope_warning(self) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.NoFrame)
        frame.setObjectName("scopeWarning")
        frame.setStyleSheet(themed(
            "QFrame#scopeWarning { background: #eaf4fb; border: 2px solid #2980b9; border-radius: 6px; }"
            "QFrame#scopeWarning QLabel { border: none; background: transparent; }"
        ))
        layout = QVBoxLayout(frame)
        self._scope_label = QLabel()
        self._scope_label.setWordWrap(True)
        self._scope_label.setStyleSheet(themed("color: #1a5276; font-size: 12px; border: none; background: transparent;"))
        layout.addWidget(self._scope_label)
        return frame

    def _build_modes_guide(self) -> QGroupBox:
        box = QGroupBox(_("Описание режимов"))
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        op_modes = QLabel(
            f"<b>{_('Режимы работы приложения')}</b><br>"
            f"• <b>{_('Авто-режим')}</b>: {_('только мониторинг и просмотр данных; запуск тестов и аппаратных сбросов заблокирован.')}<br>"
            f"• <b>{_('Ручной режим')}</b>: {_('разрешает запуск диагностических тестов и аппаратных сбросов после подтверждения пользователя.')}"
        )
        op_modes.setWordWrap(True)
        op_modes.setStyleSheet(themed(
            "font-size: 11px; color: #2c3e50; background: #f4f6f7;"
            " border: 1px solid #d5dbdb; border-radius: 4px; padding: 6px;"
        ))
        layout.addWidget(op_modes)

        smart_modes = QLabel(
            f"<b>{_('Режимы SMART Self-Test')}</b><br>"
            f"• <b>Short</b>: {_('быстрая базовая проверка электроники и ключевых узлов (обычно 2–5 минут).')}<br>"
            f"• <b>Long</b>: {_('полная проверка поверхности/блоков диска (обычно 30–120 минут).')}<br>"
            f"• <b>Conveyance</b>: {_('проверка повреждений после транспортировки, доступна в основном для ATA/SATA устройств.')}"
        )
        smart_modes.setWordWrap(True)
        smart_modes.setStyleSheet(themed(
            "font-size: 11px; color: #2c3e50; background: #f4f6f7;"
            " border: 1px solid #d5dbdb; border-radius: 4px; padding: 6px;"
        ))
        layout.addWidget(smart_modes)

        reset_modes = QLabel(
            f"<b>{_('Режимы аппаратного сброса (Advanced Hardware Reset)')}</b><br>"
            f"• <b>sg_reset</b>: {_('мягкий/целевой сброс SCSI/SATA-устройства через слой SCSI.')}<br>"
            f"• <b>NVMe Reset</b>: {_('сброс NVMe-контроллера без переподключения устройства на уровне кабеля.')}<br>"
            f"• <b>PCIe FLR</b>: {_('Function Level Reset для PCIe-устройства; более глубокий сброс контроллера.')}<br>"
            f"• <b>SATA Soft-plug</b>: {_('логическое переинициализирование SATA-линии (эмуляция переподключения).')}<br>"
            f"<br><i>{_('Важно: аппаратные сбросы используйте только при зависании/нестабильности контроллера и только на размонтированном диске.')}</i>"
        )
        reset_modes.setWordWrap(True)
        reset_modes.setStyleSheet(themed(
            "font-size: 11px; color: #7b241c; background: #fdedec;"
            " border: 1px solid #e6b0aa; border-radius: 4px; padding: 6px;"
        ))
        layout.addWidget(reset_modes)
        self._reset_modes_label = reset_modes

        return box

    def _build_device_info_box(self) -> QGroupBox:
        box = QGroupBox(_("Устройство"))
        layout = QVBoxLayout(box)
        self._device_info_label = QLabel(_("Выберите устройство для загрузки данных."))
        self._device_info_label.setStyleSheet(themed("font-size: 12px; color: #555;"))
        layout.addWidget(self._device_info_label)
        return box

    def _build_controller_fault_banner(self) -> QFrame:
        frame = QFrame()
        frame.setFrameShape(QFrame.Shape.NoFrame)
        frame.setObjectName("controllerFaultBanner")
        frame.setStyleSheet(themed(
            "QFrame#controllerFaultBanner { background: #fef9e7; border: 2px solid #f39c12; border-radius: 6px; }"
            "QFrame#controllerFaultBanner QLabel { border: none; background: transparent; }"
        ))
        layout = QVBoxLayout(frame)
        self._controller_fault_label = QLabel()
        self._controller_fault_label.setWordWrap(True)
        self._controller_fault_label.setStyleSheet(themed("color: #7d6608; font-size: 12px; border: none; background: transparent;"))
        layout.addWidget(self._controller_fault_label)
        frame.setVisible(False)
        return frame

    def _update_controller_fault_banner(self, path: str) -> None:
        """Refresh banner text with known device info for the given controller path."""
        snap = self._store.device(path)
        # Extract ata port number from path, e.g. "controller:ata8" -> "ata8"
        port = path.split(":", 1)[1] if ":" in path else path
        transport = _('SATA')
        channel_info = f"<b>{_('Канал')}: {port}</b>  |  {_('Интерфейс')}: {transport}"
        if snap:
            if snap.transport and snap.transport != 'Unknown':
                transport = snap.transport
                channel_info = f"<b>{_('Канал')}: {port}</b>  |  {_('Интерфейс')}: {transport}"
        self._controller_fault_label.setText(
            f"⚠  <b>{_('Ошибка контроллера — диагностика недоступна')}</b><br>"
            f"{channel_info}<br>"
            f"{_('Это синтетическая запись об ошибке ATA-канала. Реального блочного устройства нет.')}<br>"
            f"{_('Операции SMART, журнал ошибок и стабилизация недоступны.')}<br><br>"
            f"{_('Рекомендации:')}<br>"
            f"• {_('Проверьте кабели и питание подключённых устройств.')}<br>"
            f"• {_('Убедитесь, что устройство физически подключено и распознаётся системой.')}<br>"
            f"• {_('Перезагрузите систему или переподключите устройство.')}<br>"
            f"• {_('Для попытки восстановить доступность используйте кнопки Аппаратного сброса ниже.')}"
        )

    def _build_stabilization_box(self) -> QGroupBox:
        box = QGroupBox(_("Стабилизация перед восстановлением (non-destructive)"))
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        # Scope note: no remap/erase in this section
        scope_note = QLabel(
            f"&#8505;  <b>{_('Только нагрузочно-безопасные операции')}</b> — "
            f"{_('никакой записи, remap или erase.')}<br>"
            f"{_('Рекомендации по снижению нагрузки на деградировавший диск перед Safe Copy.')}"
        )
        scope_note.setWordWrap(True)
        scope_note.setStyleSheet(themed(
            "font-size: 11px; color: #1a5276; background: #eaf4fb;"
            " border: 1px solid #aed6f1; border-radius: 4px; padding: 6px;"
        ))
        layout.addWidget(scope_note)

        # Pre-recovery checklist
        _cooling_msg = _('Обеспечьте охлаждение — температура должна '
                         'быть ниже 45\u00b0C.')
        checklist = QLabel(
            f"<b>{_('Рекомендуемые шаги перед Safe Copy:')}</b><br>"
            f"1. {_('Запустите SMART Short self-test (см. ниже) — убедитесь, что диск отвечает.')}<br>"
            f"2. {_('Снизьте APM-агрессивность через Power Management (вкладка Power).')}<br>"
            f"3. {_('Отключите агрессивный spindown на время сессии восстановления.')}<br>"
            f"4. {_cooling_msg}<br>"
            f"5. {_('Выберите профиль Safe First в Safe Copy, если диск нестабилен.')}"
        )
        checklist.setWordWrap(True)
        checklist.setStyleSheet(themed("font-size: 11px; color: #2c3e50; padding: 4px;"))
        layout.addWidget(checklist)

        # Health status indicator
        self._stab_health_label = QLabel(f"{_('Статус диска')}: —")
        self._stab_health_label.setStyleSheet(themed("font-size: 12px; font-weight: bold; color: #7f8c8d;"))
        layout.addWidget(self._stab_health_label)

        # Safe Copy recommendation banner (shown when health is red/black)
        _safecopy_msg = _('Обнаружены критические ошибки контроллера или диска. '
                          'Перейдите в Safe Copy для извлечения данных '
                          'перед любыми другими операциями.')
        self._stab_safecopy_banner = QLabel(
            f"⚠  <b>{_('Рекомендуется Safe Copy')}</b>: {_safecopy_msg}"
        )
        self._stab_safecopy_banner.setWordWrap(True)
        self._stab_safecopy_banner.setStyleSheet(themed(
            "font-size: 12px; color: #7d6608; background: #fef9e7;"
            " border: 2px solid #f39c12; border-radius: 4px; padding: 6px;"
        ))
        self._stab_safecopy_banner.setVisible(False)
        layout.addWidget(self._stab_safecopy_banner)

        return box

    def _build_selftest_controls(self) -> QGroupBox:
        box = QGroupBox(_("SMART Self-Test"))
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        desc = QLabel(
            f"{_('Выберите тип теста и нажмите')} <b>{_('Запустить')}</b>. "
            f"{_('Тест выполняется на устройстве в фоне — диск остаётся доступным.')}<br>"
            f"<b>Short</b>: ~2 {_('мин')} &nbsp;|&nbsp; <b>Long</b>: 30-120 {_('мин')} &nbsp;|&nbsp; "
            f"<b>Conveyance</b>: ~5 {_('мин')} ({_('только ATA')})"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(themed("font-size: 11px; color: #555;"))
        layout.addWidget(desc)

        btn_row = QHBoxLayout()
        self._btn_short = QPushButton(f"▶  {_('Short (~2 мин)')}")
        self._btn_long = QPushButton(f"▶  {_('Long (30–120 мин)')}")
        self._btn_conveyance = QPushButton(f"▶  {_('Conveyance (~5 мин)')}")
        self._btn_abort = QPushButton(f"⏹  {_('Прервать тест')}")

        self._btn_short.setToolTip(
            _("Short Self-Test — быстрая базовая проверка\n"
              "Команда: smartctl -t short /dev/sdX\n"
              "Проверяет электронику, механику и ключевые узлы диска.\n"
              "Время: ~2–5 минут. Диск остаётся доступным во время теста.")
        )
        self._btn_long.setToolTip(
            _("Long (Extended) Self-Test — полная проверка поверхности\n"
              "Команда: smartctl -t long /dev/sdX\n"
              "Выполняет полное сканирование всей поверхности/блоков диска.\n"
              "Время: 30–120 минут (зависит от объёма). Диск остаётся доступным.")
        )
        self._btn_conveyance.setToolTip(
            _("Conveyance Self-Test — проверка после транспортировки\n"
              "Команда: smartctl -t conveyance /dev/sdX\n"
              "Проверяет повреждения, возникшие при перевозке устройства.\n"
              "Время: ~5 минут. Доступна только на ATA/SATA устройствах.")
        )
        self._btn_abort.setToolTip(
            _("Прервать текущий SMART self-test\n"
              "Команда: smartctl -X /dev/sdX\n"
              "Немедленно останавливает выполняющийся тест.")
        )

        for btn, color in [
            (self._btn_short,      semantic("ok")),
            (self._btn_long,       semantic("info")),
            (self._btn_conveyance, semantic("accent")),
            (self._btn_abort,      semantic("error")),
        ]:
            btn.setStyleSheet(primary_button_qss(color))
            btn_row.addWidget(btn)

        self._btn_short.clicked.connect(lambda: self._run_selftest("short"))
        self._btn_long.clicked.connect(lambda: self._run_selftest("long"))
        self._btn_conveyance.clicked.connect(lambda: self._run_selftest("conveyance"))
        self._btn_abort.clicked.connect(self._abort_selftest)

        layout.addLayout(btn_row)
        return box

    def _build_advanced_reset_controls(self) -> QGroupBox:
        box = QGroupBox(_("Аппаратный сброс (Advanced Hardware Reset)"))
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        desc = QLabel(
            f"&#8505;  <b>{_('Только для зависших или нестабильных контроллеров')}</b><br>"
            f"{_('Выполняет низкоуровневый аппаратный сброс.')} "
            f"{_('Внимание: это может нарушить текущие операции ввода-вывода и привести к потере данных!')}"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(themed("font-size: 11px; color: #c0392b; background: #fdedec; border: 1px solid #e6b0aa; border-radius: 4px; padding: 6px;"))
        layout.addWidget(desc)

        btn_row = QHBoxLayout()
        self._btn_sg_reset = QPushButton(f"⚡  {_('sg_reset')}")
        self._btn_nvme_reset = QPushButton(f"⚡  {_('NVMe Reset')}")
        self._btn_pcie_flr = QPushButton(f"⚡  {_('PCIe FLR')}")
        self._btn_sata_soft = QPushButton(f"⚡  {_('SATA Soft-plug')}")
        self._btn_ata_host_reset = QPushButton(f"⚡  {_('ATA Host Reset')}")

        self._btn_sg_reset.setToolTip(
            _("sg_reset — мягкий/целевой сброс SCSI/SATA-устройства\n"
              "Команда: sg_reset --device /dev/sdX\n"
              "Сбрасывает устройство через слой SCSI без физического переподключения.\n"
              "Применимо к: HDD/SSD с интерфейсом SATA/SCSI.")
        )
        self._btn_nvme_reset.setToolTip(
            _("NVMe Reset — программный сброс NVMe-контроллера\n"
              "Команда: nvme reset /dev/nvmeX\n"
              "Выполняет Controller Level Reset (CLR) согласно спецификации NVMe.\n"
              "Применимо к: только NVMe-устройствам (/dev/nvme*).")
        )
        self._btn_pcie_flr.setToolTip(
            _("PCIe FLR — Function Level Reset для PCIe-устройства\n"
              "Команда: запись в /sys/bus/pci/devices/<BDF>/reset\n"
              "Выполняет глубокий аппаратный сброс PCIe-функции контроллера.\n"
              "Применимо к: NVMe и другим PCIe-устройствам. Требует PCI BDF-адрес.")
        )
        self._btn_sata_soft.setToolTip(
            _("SATA Soft-plug — логическое переинициализирование SATA-линии\n"
              "Команда: echo 1 > /sys/class/scsi_host/hostX/scan (эмуляция переподключения)\n"
              "Выполняет delete + rescan SCSI-хоста без физического отключения кабеля.\n"
              "Применимо к: SATA HDD/SSD. Не работает для NVMe.")
        )
        self._btn_ata_host_reset.setToolTip(
            _("ATA Host Reset — жёсткий сброс ATA-хоста через sysfs\n"
              "Команда: echo 1 > /sys/class/scsi_host/hostX/host_reset + scan\n"
              "Выполняет полный сброс SCSI-хоста (контроллера) и пересканирование шины.\n"
              "Применимо к: controller:ataX синтетическим записям и SATA-устройствам.")
        )

        for btn in [self._btn_sg_reset, self._btn_nvme_reset, self._btn_pcie_flr, self._btn_sata_soft, self._btn_ata_host_reset]:
            btn.setStyleSheet(primary_button_qss("#c0392b"))
            btn_row.addWidget(btn)

        self._btn_sg_reset.clicked.connect(lambda: self._run_hw_reset("sg-reset"))
        self._btn_nvme_reset.clicked.connect(lambda: self._run_hw_reset("nvme-reset"))
        self._btn_pcie_flr.clicked.connect(lambda: self._run_hw_reset("pcie-flr"))
        self._btn_sata_soft.clicked.connect(lambda: self._run_hw_reset("sata-soft-plug"))
        self._btn_ata_host_reset.clicked.connect(lambda: self._run_hw_reset("ata-host-reset"))

        layout.addLayout(btn_row)
        return box

    def _build_error_log_controls(self) -> QGroupBox:
        box = QGroupBox(_("Журнал ошибок устройства (Error Log)"))
        layout = QVBoxLayout(box)
        layout.setSpacing(8)

        desc = QLabel(
            f"&#8505;  <b>{_('Чтение аппаратного журнала ошибок')}</b><br>"
            f"{_('Запрашивает журнал ошибок непосредственно с контроллера устройства.')}<br>"
            f"<b>sg_logs</b>: {_('SCSI/SATA Error Log — ошибки интерфейса, ECC, сбои команд.')}<br>"
            f"<b>NVMe Error Log</b>: {_('журнал ошибок NVMe-контроллера — статус команд, LBA сбоев.')}"
        )
        desc.setWordWrap(True)
        desc.setStyleSheet(themed(
            "font-size: 11px; color: #1a5276; background: #eaf4fb;"
            " border: 1px solid #aed6f1; border-radius: 4px; padding: 6px;"
        ))
        layout.addWidget(desc)

        btn_row = QHBoxLayout()
        self._btn_sg_logs = QPushButton(f"📋  {_('sg_logs (SATA/SCSI)')}")
        self._btn_nvme_errlog = QPushButton(f"📋  {_('NVMe Error Log')}")

        self._btn_sg_logs.setToolTip(
            _("sg_logs — чтение SCSI/SATA Error Log\n"
              "Команда: pkexec helper sg-logs --device /dev/sdX\n"
              "Возвращает журнал ошибок интерфейса: ECC-ошибки,\n"
              "сбои команд, счётчики переповторов.\n"
              "Применимо к: HDD/SSD с интерфейсом SATA/SCSI/USB.")
        )
        self._btn_nvme_errlog.setToolTip(
            _("nvme error-log — чтение журнала ошибок NVMe-контроллера\n"
              "Команда: pkexec helper nvme-error-log --device /dev/nvmeX\n"
              "Возвращает последние записи Error Log Page:\n"
              "статус команды, LBA сбоя, тип ошибки.\n"
              "Применимо к: только NVMe-устройствам (/dev/nvme*).")
        )

        for btn, color in [
            (self._btn_sg_logs,    semantic("info")),
            (self._btn_nvme_errlog, semantic("accent")),
        ]:
            btn.setStyleSheet(primary_button_qss(color))
            btn_row.addWidget(btn)

        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._btn_sg_logs.clicked.connect(self._run_sg_logs)
        self._btn_nvme_errlog.clicked.connect(self._run_nvme_error_log)

        return box

    def _build_progress_box(self) -> QGroupBox:
        box = QGroupBox(_("Статус теста"))
        layout = QVBoxLayout(box)
        self._status_label = QLabel("—")
        self._status_label.setStyleSheet(themed("font-size: 13px; font-weight: bold; color: #2c3e50;"))
        layout.addWidget(self._status_label)
        self._progress_label = QLabel("")
        self._progress_label.setStyleSheet(themed("font-size: 11px; color: #555;"))
        layout.addWidget(self._progress_label)
        return box

    def _build_log_box(self) -> QGroupBox:
        box = QGroupBox(_("Журнал операций"))
        layout = QVBoxLayout(box)
        self._log_text = QTextEdit()
        self._log_text.setReadOnly(True)
        self._log_text.setMaximumHeight(220)
        self._log_text.setPlaceholderText(_("Здесь появятся результаты тестов."))
        layout.addWidget(self._log_text)
        return box

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_history_store(self, store) -> None:
        """Inject HistoryStore after construction."""
        self._history_store = store
        self._session_dashboard.set_history_store(store)

    def set_device(self, path: str) -> None:
        self._current_path = path
        is_controller = path.startswith("controller:")
        self._controller_fault_banner.setVisible(is_controller)
        if is_controller:
            self._update_controller_fault_banner(path)
        self._stabilization_box.setVisible(not is_controller)
        self._selftest_box.setVisible(not is_controller)
        self._apply_expert_visibility()  # re-apply Simple/Expert gating
        self._error_log_box.setVisible(not is_controller)
        self._progress_box.setVisible(not is_controller)
        snap = self._store.device(path)
        if snap:
            self._refresh_device_info(snap)
        self._refresh_mode_banner()
        self._update_buttons()
        self._fs_repair_view.set_device(path)
        self._session_dashboard.set_device(path)

    def _on_tab_changed(self, index: int) -> None:
        if index == 2 and self._current_path:
            self._session_dashboard.refresh()

    # ------------------------------------------------------------------
    # Store signal handlers
    # ------------------------------------------------------------------

    @pyqtSlot(object)
    def _on_device_updated(self, snap: DeviceSnapshot) -> None:
        if snap.path == self._current_path:
            self._refresh_device_info(snap)

    # ------------------------------------------------------------------
    # Mode / UI state
    # ------------------------------------------------------------------

    def _on_op_mode_changed(self) -> None:
        self._refresh_mode_banner()
        self.op_mode_changed.emit()

    def _refresh_mode_banner(self) -> None:
        self._mode_banner.set_state(
            self._is_manual_mode(),
            _("⚠  Ручной режим — диагностические операции разрешены"),
            _("🔒  Авто-режим — операции заблокированы."),
        )
        self._update_buttons()

    def _is_manual_mode(self) -> bool:
        if self._op_mode_mgr is None:
            return False
        try:
            from core.op_mode import OpMode
            return self._op_mode_mgr.mode is OpMode.MANUAL
        except Exception:
            return False

    def _update_buttons(self) -> None:
        is_manual = self._is_manual_mode()
        has_device = bool(self._current_path)
        busy = self._test_running or (self._worker is not None and self._worker.isRunning())
        can_start = is_manual and has_device and not busy
        self._btn_short.setEnabled(can_start)
        self._btn_long.setEnabled(can_start)
        self._btn_conveyance.setEnabled(can_start)
        self._btn_abort.setEnabled(is_manual and has_device and self._test_running)
        
        # Advanced Reset tools — expert-only (U7), except for
        # controller:* devices where reset is the only offered fix
        # and stays reachable in Simple mode.
        is_nvme = "nvme" in (self._current_path or "").lower()
        is_controller = (self._current_path or "").startswith("controller:")
        can_reset = is_manual and has_device and not busy and (self._is_expert() or is_controller)
        # For controller:ataX only SATA Soft-plug and ATA Host Reset make sense (sysfs-based)
        self._btn_sg_reset.setEnabled(can_reset and not is_controller)
        self._btn_nvme_reset.setEnabled(can_reset and is_nvme and not is_controller)
        self._btn_pcie_flr.setEnabled(can_reset and is_nvme and not is_controller)
        self._btn_sata_soft.setEnabled(can_reset and not is_nvme)  # SATA Soft-plug works for controller:ataX too
        self._btn_ata_host_reset.setEnabled(can_reset and is_controller)  # ATA Host Reset only for controller:ataX

        # Error Log tools — readable in any mode (no destructive action)
        # Blocked for controller:ataX synthetic entries — no real device path
        is_real_device = has_device and not (self._current_path or "").startswith("controller:")
        can_read_log = is_real_device and not busy
        self._btn_sg_logs.setEnabled(can_read_log and not is_nvme)
        self._btn_nvme_errlog.setEnabled(can_read_log and is_nvme)

    def _refresh_device_info(self, snap: DeviceSnapshot) -> None:
        parts = []
        if snap.model:
            parts.append(f"<b>{snap.model}</b>")
        if snap.serial:
            parts.append(f"S/N: {snap.serial}")
        if snap.device_type:
            parts.append(snap.device_type)
        if snap.transport:
            parts.append(snap.transport)
        self._device_info_label.setText("  ·  ".join(parts) if parts else snap.path)
        self._refresh_stabilization_status(snap)

    def _refresh_stabilization_status(self, snap: DeviceSnapshot) -> None:
        """Update health label and Safe Copy banner based on device status."""
        status = getattr(snap, "overall_status", None) or getattr(snap, "status", None)
        has_fault = getattr(snap, "has_controller_fault", False)
        _STATUS_LABELS = {
            "green":  (_("Хорошо"),    semantic("ok")),
            "yellow": (_("Внимание"),  semantic("warn")),
            "red":    (_("Плохо"),     semantic("error")),
            "black":  (_("Критично"),  semantic("accent")),
        }
        label_text, color = _STATUS_LABELS.get(status, (_("Нет данных"), semantic("muted")))
        self._stab_health_label.setText(
            f"{_('Статус диска')}: <span style='color:{color};font-weight:bold;'>{label_text}</span>"
        )
        show_banner = status in ("red", "black") or has_fault
        self._stab_safecopy_banner.setVisible(show_banner)

    # ------------------------------------------------------------------
    # Self-test operations — all via pkexec helper, no direct subprocess
    # ------------------------------------------------------------------

    def _run_selftest(self, test_type: str) -> None:
        if not self._is_manual_mode():
            _warn_q(self, _("Ручной режим не активен"), _("Включите ручной режим для запуска тестов"))
            return
        if not self._current_path:
            _warn_q(self, _("Устройство"), _("Выберите устройство для загрузки данных."))
            return

        reply = _confirm_q(
            self,
            f"SMART {test_type} self-test",
            _('Запустить <b>{test_type}</b> SMART self-test на <b>{dev}</b>?<br><br>'
              'Тест не изменяет данные. Диск остаётся доступным.<br>'
              'Потребуется подтверждение pkexec (пароль администратора).').format(
                test_type=test_type, dev=self._current_path),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._log(_("Запуск {test_type} self-test на {dev} через pkexec helper…").format(
            test_type=test_type, dev=self._current_path))
        self._status_label.setText(_("Загрузка..."))
        self._update_buttons()

        self._worker = _SelftestWorker(
            selftest_via_helper,
            self._current_path,
            test_type,
            helper_path=self._helper_path,
            logger_in=logger,
        )
        self._worker.finished.connect(self._on_selftest_started)
        self._worker.start()

    @pyqtSlot(dict)
    def _on_selftest_started(self, result: dict) -> None:
        if result.get("error"):
            err = result["error"]
            self._log(_("❌ Ошибка запуска: {err}").format(err=err))
            if "auth" in err:
                self._log(_("ℹ pkexec отказал в авторизации или операция отменена."))
            self._status_label.setText(f"{_('Ошибка запуска теста')}: {err}")
            self._test_running = False
        elif result.get("ok"):
            stdout = result.get("stdout", "")
            self._log(_("✅ Self-test запущен."))
            if stdout:
                self._log(stdout[:400])
            self._test_running = True
            self._status_label.setText(_("Тест запущен"))
            self._poll_timer.start()
        else:
            stdout = result.get("stdout", "")
            stderr = result.get("stderr", "")
            self._log(_("⚠ Self-test не запущен (rc={rc}).").format(rc=result.get("returncode", "?")))
            if stdout:
                self._log(stdout[:400])
            if stderr:
                self._log(f"stderr: {stderr[:200]}")
            self._status_label.setText(_("Ошибка запуска теста"))
            self._test_running = False
        self._update_buttons()

    def _abort_selftest(self) -> None:
        if not self._current_path:
            return
        self._log(_("Прерывание теста на {dev}…").format(dev=self._current_path))
        self._poll_timer.stop()

        self._worker = _SelftestWorker(
            selftest_abort_via_helper,
            self._current_path,
            helper_path=self._helper_path,
            logger_in=logger,
        )
        self._worker.finished.connect(self._on_selftest_aborted)
        self._worker.start()

    @pyqtSlot(dict)
    def _on_selftest_aborted(self, result: dict) -> None:
        if result.get("ok"):
            self._log(_("✅ Тест прерван."))
            self._status_label.setText(_("Тест прерван"))
        else:
            err = result.get("error", "unknown")
            stdout = result.get("stdout", "")
            self._log(_("⚠ Прерывание: {err}").format(err=err))
            if stdout:
                self._log(stdout[:300])
        self._test_running = False
        self._update_buttons()

    # For controller:ataN synthetic entries only these resets make sense;
    # anything else would act on a path that is not a real device.
    _CONTROLLER_RESET_TYPES = frozenset({"sata-soft-plug", "ata-host-reset"})

    def _controller_block_devices(self, sys_block: Optional[Path] = None) -> Optional[list[str]]:
        """Resolve the real /dev/* behind a controller:ataN entry via sysfs.

        The link layer ataN corresponds to a /sys/.../ataN/... path on
        each attached block device.  Returns ``None`` when sysfs could
        not be resolved fully (state unknown — refuse), and a possibly
        empty list otherwise: a failed/dead port legitimately has no
        disks behind it, and an empty list means nothing is mounted.
        """
        port = (self._current_path or "").split(":", 1)[1]
        if not re.fullmatch(r"ata\d+", port):
            return None  # malformed controller path — state unknown
        root = sys_block if sys_block is not None else Path("/sys/block")
        devs: list[str] = []
        errors = 0
        try:
            for blk in root.iterdir():
                try:
                    if port in blk.resolve().parts:
                        devs.append(f"/dev/{blk.name}")
                except (OSError, RuntimeError):
                    # RuntimeError: symlink loop on Python < 3.13
                    errors += 1
        except OSError:
            errors += 1
        return None if errors else devs

    def _run_hw_reset(self, reset_type: str) -> None:
        # Expert-only, except controller:* — that reset is the offered
        # ControllerFault fix and stays reachable in Simple mode.
        is_controller = (self._current_path or "").startswith("controller:")
        if is_controller and reset_type not in self._CONTROLLER_RESET_TYPES:
            logger.warning("hw reset %r rejected for controller path %s",
                           reset_type, self._current_path)
            return
        if not (self._is_expert() or is_controller):
            return
        if not self._is_manual_mode():
            _warn_q(self, _("Ручной режим не активен"), _("Включите ручной режим для сброса аппаратной части."))
            return
        if not self._current_path:
            _warn_q(self, _("Устройство"), _("Выберите устройство."))
            return

        if is_controller:
            # Mount guard must check the real disks on this ATA host —
            # the synthetic "controller:ataN" name never appears in mounts.
            # None = sysfs resolution failed → state unknown → refuse.
            # [] = port has no disks (typical for ControllerFault) →
            # nothing can be mounted, proceed.
            devs = self._controller_block_devices()
            if devs is None:
                _crit_q(
                    self,
                    _("Сброс отменён"),
                    _("Не удалось определить диски за контроллером {dev} — сброс отменён.").format(
                        dev=self._current_path),
                )
                return
            mounted = [d for d in devs if is_device_mounted(d)]
        else:
            mounted = [self._current_path] if is_device_mounted(self._current_path) else []
        if mounted:
            _crit_q(
                self,
                _("Диск смонтирован"),
                _("Аппаратный сброс запрещён: на диске <b>{dev}</b> есть смонтированные разделы.<br>"
                  "Отмонтируйте их перед выполнением сброса.").format(dev=", ".join(mounted)),
            )
            return

        no_disks_note = is_controller and not devs
        reply = _crit_q(
            self,
            f"Hardware Reset: {reset_type}",
            f"{_('Внимание! Вы собираетесь выполнить жесткий сброс для')} <b>{self._current_path}</b>.<br><br>"
            f"{_('Это может привести к потере данных или повреждению файловой системы, если диск смонтирован.')}"
            + (f"<br>{_('Дисков за этим портом не обнаружено — проверка монтирования не выполнялась.')}"
               if no_disks_note else "")
            + f"<br><br>{_('Продолжить?')}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._log(_("Запуск аппаратного сброса {t} на {dev}...").format(
            t=reset_type, dev=self._current_path))
        self._log_dmesg_before_reset()
        self._status_label.setText(_("Выполнение сброса..."))
        self._update_buttons()
        from core.privileged_helper import sg_reset_via_helper, nvme_reset_via_helper, pcie_flr_via_helper, sata_soft_plug_via_helper
        
        if reset_type == "sg-reset":
            self._worker = _SelftestWorker(sg_reset_via_helper, self._current_path, helper_path=self._helper_path, logger_in=logger)
        elif reset_type == "nvme-reset":
            self._worker = _SelftestWorker(nvme_reset_via_helper, self._current_path, helper_path=self._helper_path, logger_in=logger)
        elif reset_type == "pcie-flr":
            bdf = DiskDevice(None).resolve_pci_bdf(self._current_path)
            if not bdf:
                self._log(_("⚠ Ошибка: Не удалось найти {what} для {dev}").format(
                    what="BDF", dev=self._current_path))
                self._update_buttons()
                self._status_label.setText("")
                return
            self._log(_("Найдено: {t}").format(t=f"PCI BDF {bdf}"))
            self._worker = _SelftestWorker(pcie_flr_via_helper, bdf, helper_path=self._helper_path, logger_in=logger)
        elif reset_type == "sata-soft-plug":
            host, target = DiskDevice(None).resolve_scsi_host_target(self._current_path)
            if not host:
                self._log(_("⚠ Ошибка: Не удалось найти {what} для {dev}").format(
                    what="host", dev=self._current_path))
                self._update_buttons()
                self._status_label.setText("")
                return
            # For controller:ataX, target may be None — that's ok for soft-plug
            if target:
                self._log(_("Найдено: {t}").format(t=f"Host {host}, Target {target}"))
            else:
                self._log(_("Найдено: {t}").format(t=f"Host {host} (controller:ataX)"))
            self._worker = _SelftestWorker(sata_soft_plug_via_helper, host, target, helper_path=self._helper_path, logger_in=logger)
        elif reset_type == "ata-host-reset":
            host, target = DiskDevice(None).resolve_scsi_host_target(self._current_path)
            if not host:
                self._log(_("⚠ Ошибка: Не удалось найти {what} для {dev}").format(
                    what="host", dev=self._current_path))
                self._update_buttons()
                self._status_label.setText("")
                return
            self._log(_("Найдено: {t}").format(t=f"Host {host}"))
            from core.privileged_helper import ata_host_reset_via_helper
            self._worker = _SelftestWorker(ata_host_reset_via_helper, host, helper_path=self._helper_path, logger_in=logger)

        if self._worker is None:
            self._log(_("⚠ Неизвестный тип сброса: {t}").format(t=reset_type))
            self._status_label.setText("")
            self._update_buttons()
            return

        self._hw_reset_type = reset_type
        self._hw_reset_device = self._current_path
        self._worker.finished.connect(self._on_hw_reset_finished)
        self._worker.start()

    @pyqtSlot(dict)
    def _on_hw_reset_finished(self, result: dict) -> None:
        if result.get("ok"):
            self._log(_("✅ Аппаратный сброс успешно выполнен."))
            self._status_label.setText(_("Сброс завершен"))
            if (self._current_path or "").startswith("controller:"):
                self._log(_("Пробую fallback-идентификацию model/serial через smartctl -d sat / sg_inq…"))
                self._worker = _SelftestWorker(
                    identify_controller_fallback,
                    self._current_path,
                    helper_path=self._helper_path,
                    logger_in=logger,
                )
                self._worker.finished.connect(self._on_controller_identified)
                self._worker.start()
        else:
            err = result.get("error", "unknown")
            details = result.get("details", "")
            stdout = result.get("stdout", "")
            stderr = result.get("stderr", "")
            self._log(f"❌ {_('Ошибка сброса')}: {err} {details}")
            if stdout: self._log(f"stdout: {stdout[:300]}")
            if stderr: self._log(f"stderr: {stderr[:300]}")
            self._status_label.setText(_("Ошибка сброса"))

        # Итог действия — в историю. res.error = сброс не выполнялся
        # (pkexec/helper/монтирование/лок) — это не результат действия.
        # Диск — захваченный при запуске: сброс шёл по нему, запись
        # не должна уйти на другой диск при смене выбора.
        _reset_device = self._hw_reset_device or self._current_path
        if _reset_device and not result.get("error"):
            from core.check_recorder import record_check
            record_check(
                _reset_device, "hw_reset",
                "passed" if result.get("ok") else "failed",
                {"reset_type": self._hw_reset_type or "",
                 "returncode": int(result.get("returncode") or 0)})
        self._hw_reset_type = None
        self._hw_reset_device = None
        self._log_dmesg_after_reset()
        self._test_running = False
        self._update_buttons()

    @pyqtSlot(dict)
    def _on_controller_identified(self, result: dict) -> None:
        if not (self._current_path or "").startswith("controller:"):
            return
        if not result.get("ok"):
            self._log(_("Fallback-идентификация не дала model/serial."))
            return
        model = str(result.get("model") or "").strip()
        serial = str(result.get("serial") or "").strip()
        if not model and not serial:
            self._log(_("Fallback-идентификация вернула пустые поля."))
            return
        snap = self._store.device(self._current_path or "")
        if snap is None:
            return
        new_snap = replace(
            snap,
            model=model or snap.model,
            serial=serial or snap.serial,
        )
        self._store.publish_snapshot(new_snap)
        self._log(
            _("Обновлена идентификация контроллера: model={model}; serial={serial}").format(
                model=new_snap.model or "—",
                serial=new_snap.serial or "—",
            )
        )

    def _log_dmesg_after_reset(self) -> None:
        """Read recent dmesg lines related to the current ATA/SCSI channel and append to log."""
        import subprocess as _sp
        path = self._current_path or ""
        # derive ata port filter: "controller:ata8" -> "ata8", "/dev/sda" -> ""
        if path.startswith("controller:"):
            port_filter = path.split(":", 1)[1]  # e.g. "ata8"
        else:
            import re as _re
            m = _re.search(r'sd[a-z]+|nvme\d+', path)
            port_filter = m.group(0) if m else ""
        try:
            out = _sp.run(
                ["journalctl", "-k", "-n", "60", "--no-pager", "-o", "short"],
                stdout=_sp.PIPE, stderr=_sp.PIPE, text=True, timeout=4,
            ).stdout
        except Exception:
            try:
                out = _sp.run(
                    ["dmesg", "--notime"],
                    stdout=_sp.PIPE, stderr=_sp.PIPE, text=True, timeout=4,
                ).stdout
                out = "\n".join(out.splitlines()[-60:])
            except Exception:
                return
        if not out:
            return
        lines = [
            l for l in out.splitlines()
            if port_filter and port_filter in l
            or any(kw in l for kw in ("ata", "scsi", "sd ", "reset", "link", "IDENTIFY", "error", "timeout"))
        ]
        if not lines:
            self._log(_("ℹ dmesg: новых записей по устройству не найдено."))
            return
        self._log("─" * 40)
        self._log(_("📋 Журнал ядра (dmesg) после сброса:"))
        for l in lines[-20:]:
            self._log(l)
        self._log("─" * 40)
        self._analyze_dmesg_lines(lines)

    def _analyze_dmesg_lines(self, lines: list) -> None:
        """Analyze dmesg lines after reset and print diagnostic conclusion to log."""
        text = "\n".join(lines)

        link_up       = "SATA link up" in text
        identify_fail = "failed to IDENTIFY" in text
        qc_timeout    = "qc timeout" in text
        link_speed_lim = "limiting SATA link speed" in text
        hard_reset    = "hard resetting link" in text or "resetting port" in text
        link_down     = "SATA link down" in text

        self._log("─" * 40)
        self._log(_("🔎 Диагностический анализ:"))

        # Case 1: Full success — link up, no errors after reset
        if link_up and not identify_fail and not qc_timeout:
            self._log(_("✅ Результат: Канал восстановлен. Устройство отвечает."))
            self._log(_("   Диск должен появиться в системе. Обновите список устройств."))

        # Case 2: Link up but still failing IDENTIFY
        elif link_up and identify_fail and qc_timeout:
            self._log(_("⚠ Результат: Физическое соединение есть, но диск не отвечает на команды."))
            if link_speed_lim:
                self._log(_("   Ядро снизило скорость до 1.5 Gbps — нестабильный сигнал или питание."))
            self._log("")
            self._log(_("   Вероятные причины:"))
            self._log(_("   • Плохой контакт разъёма питания SATA (~60%) — переподключите питание"))
            self._log(_("   • Повреждён или плохо сидит SATA-кабель (~20%) — замените кабель"))
            self._log(_("   • Отказ электроники диска (~15%) — диск умирает"))
            self._log(_("   • Проблема порта контроллера (~5%) — попробуйте другой порт SATA"))
            self._log("")
            self._log(_("   Рекомендации:"))
            self._log(_("   1. Выключите ПК, переподключите разъём питания диска"))
            self._log(_("   2. Замените SATA-кабель или подключите к другому порту"))
            self._log(_("   3. Проверьте диск на другом ПК или через USB-адаптер"))
            self._log(_("   4. Если ничего не помогло — возможен отказ диска"))

        # Case 3: Link goes down after reset
        elif link_down and not link_up:
            self._log(_("❌ Результат: Устройство не обнаружено после сброса — линк не поднялся."))
            self._log(_("   Рекомендации: проверьте физическое подключение кабелей."))

        # Case 4: Kernel is doing its own hard reset loop
        elif hard_reset and identify_fail:
            self._log(_("⚠ Результат: Ядро выполняет собственные попытки сброса — устройство нестабильно."))
            self._log(_("   Программный сброс не помогает. Требуется физическая проверка."))

        # Case 5: No link activity at all
        elif not link_up and not link_down:
            self._log(_("ℹ Результат: Ядро не зафиксировало новых событий по каналу после сброса."))
            self._log(_("   Возможно, команда сброса не достигла устройства."))
            self._log(_("   Попробуйте ATA Host Reset для более глубокого сброса контроллера."))

        self._log("─" * 40)

    def _log_dmesg_before_reset(self) -> None:
        """Read recent dmesg lines before reset to show current kernel state."""
        import subprocess as _sp
        path = self._current_path or ""
        # derive ata port filter: "controller:ata8" -> "ata8", "/dev/sda" -> ""
        if path.startswith("controller:"):
            port_filter = path.split(":", 1)[1]  # e.g. "ata8"
        else:
            import re as _re
            m = _re.search(r'sd[a-z]+|nvme\d+', path)
            port_filter = m.group(0) if m else ""
        try:
            out = _sp.run(
                ["journalctl", "-k", "-n", "60", "--no-pager", "-o", "short"],
                stdout=_sp.PIPE, stderr=_sp.PIPE, text=True, timeout=4,
            ).stdout
        except Exception:
            try:
                out = _sp.run(
                    ["dmesg", "--notime"],
                    stdout=_sp.PIPE, stderr=_sp.PIPE, text=True, timeout=4,
                ).stdout
                out = "\n".join(out.splitlines()[-60:])
            except Exception:
                return
        if not out:
            return
        lines = [
            l for l in out.splitlines()
            if port_filter and port_filter in l
            or any(kw in l for kw in ("ata", "scsi", "sd ", "reset", "link", "IDENTIFY", "error", "timeout"))
        ]
        if not lines:
            self._log(_("ℹ dmesg: предыдущих записей по устройству не найдено."))
            return
        self._log("─" * 40)
        self._log(_("📋 Журнал ядра (dmesg) перед сбросом:"))
        for l in lines[-20:]:
            self._log(l)
        self._log("─" * 40)

    def _run_sg_logs(self) -> None:
        if not self._current_path:
            _warn_q(self, _("Устройство"), _("Выберите устройство для загрузки данных."))
            return
        self._log(_("📋 Чтение {what} для {dev}…").format(
            what="SCSI/SATA Error Log", dev=self._current_path))
        self._status_label.setText(_("Чтение журнала ошибок…"))
        self._update_buttons()
        self._errlog_device = self._current_path
        self._worker = _SelftestWorker(
            sg_logs_via_helper,
            self._current_path,
            helper_path=self._helper_path,
            logger_in=logger,
        )
        self._worker.finished.connect(self._on_error_log_finished)
        self._worker.start()

    def _run_nvme_error_log(self) -> None:
        if not self._current_path:
            _warn_q(self, _("Устройство"), _("Выберите устройство для загрузки данных."))
            return
        self._log(_("📋 Чтение {what} для {dev}…").format(
            what="NVMe Error Log", dev=self._current_path))
        self._status_label.setText(_("Чтение журнала ошибок…"))
        self._update_buttons()
        self._errlog_device = self._current_path
        self._worker = _SelftestWorker(
            nvme_error_log_via_helper,
            self._current_path,
            helper_path=self._helper_path,
            logger_in=logger,
        )
        self._worker.finished.connect(self._on_error_log_finished)
        self._worker.start()

    @pyqtSlot(dict)
    def _on_error_log_finished(self, result: dict) -> None:
        if result.get("error"):
            err = result["error"]
            self._log(_("❌ Ошибка чтения журнала: {err}").format(err=err))
            self._status_label.setText(_("Ошибка чтения журнала"))
        else:
            stdout = result.get("stdout", "").strip()
            stderr = result.get("stderr", "").strip()
            if stdout:
                self._log("─" * 40)
                self._log(stdout[:2000])
                self._log("─" * 40)
                self._status_label.setText(_("Журнал ошибок получен"))
            elif stderr:
                self._log(f"⚠ stderr: {stderr[:500]}")
                self._status_label.setText(_("Ошибка чтения журнала"))
            else:
                self._log(_("✅ Журнал пуст — ошибок не обнаружено."))
                self._status_label.setText(_("Журнал пуст"))
            self._record_error_log(result, stdout, stderr)
        self._worker = None
        self._update_buttons()

    def _record_error_log(self, result: dict, stdout: str, stderr: str) -> None:
        """Итог чтения журнала ошибок диска — в историю проверок."""
        device = self._errlog_device or self._current_path
        self._errlog_device = None
        if not device:
            return
        # nvme-error-log отдаёт разобранный JSON в `data` — из него
        # известно число записей; сырые страницы sg_logs здесь не
        # интерпретируем — для них итог «журнал получен» (info).
        data = result.get("data")
        errs = data.get("errors") if isinstance(data, dict) else None
        entries = len(errs) if isinstance(errs, list) else 0
        if result.get("ok") is False and not stdout:
            outcome = "failed"       # команда выполнилась, журнал не прочитан
        elif not stdout:
            outcome = "passed"       # журнал пуст — ошибок нет
        elif entries:
            outcome = "warning"      # в журнале есть записи об ошибках
        elif isinstance(data, dict):
            outcome = "passed"       # nvme: журнал прочитан, записей нет
        else:
            outcome = "info"         # sg_logs: журнал получен, не разобран
        from core.check_recorder import record_check
        record_check(
            device, "error_log", outcome,
            {"entries": entries, "log_chars": len(stdout)})

    def _poll_test_progress(self) -> None:
        if not self._current_path:
            self._poll_timer.stop()
            return
        if self._worker and self._worker.isRunning():
            return  # avoid stacking polls

        self._worker = _SelftestWorker(
            selftest_status_via_helper,
            self._current_path,
            helper_path=self._helper_path,
            logger_in=logger,
        )
        self._worker.finished.connect(self._on_poll_result)
        self._worker.start()

    @pyqtSlot(dict)
    def _on_poll_result(self, result: dict) -> None:
        if result.get("error"):
            logger.debug("RepairView poll error: %s", result["error"])
            return

        running = result.get("running", False)
        pct = result.get("percent_remaining")
        last_result = result.get("last_result", "")

        if running:
            pct_str = _(" ({pct}% осталось)").format(pct=pct) if pct is not None else ""
            self._progress_label.setText(_("В процессе") + pct_str)
        else:
            if last_result:
                self._progress_label.setText(last_result)
            if self._test_running:
                self._log(_("✅ Тест завершён: {t}").format(t=last_result or "ok"))
                self._status_label.setText(_("Тест завершён"))
                self._test_running = False
                self._poll_timer.stop()
                self._update_buttons()

    def _log(self, message: str) -> None:
        self._log_text.append(message)
        self._log_text.ensureCursorVisible()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._poll_timer.stop()
