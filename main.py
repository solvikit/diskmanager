#!/usr/bin/env python3
"""
DiskManager — утилита для мониторинга и обслуживания дисков под KDE Plasma
"""

import sys
import os
import shutil
import logging
import logging.handlers

logger = logging.getLogger("diskmanager")
import atexit
import re
import subprocess
import configparser
import threading
import time
import json
from pathlib import Path
from typing import Optional
from fcntl import flock, LOCK_EX, LOCK_NB
from PyQt6.QtWidgets import (
    QApplication,
    QMessageBox,
    QSystemTrayIcon,
    QMenu,
    QWidget,
    QLabel,
    QVBoxLayout,
    QPushButton,
)
from PyQt6.QtGui import QIcon, QAction, QCursor, QPixmap, QPainter, QColor
from PyQt6.QtCore import (
    QCoreApplication, QEvent, QLibraryInfo, QPointF, QTimer, QTranslator, Qt,
)

from core.app_config import _CONFIG_PATH, AppConfig
from core.i18n import _, get_language, is_rtl, set_language
if __name__ == "__main__":
    # До остальных импортов: часть текстов переводится при загрузке модулей.
    set_language(AppConfig().language)

from core.health_gatekeeper import health_label
from core.dependency_checker import check_dependencies
from core.freshness import fmt_age
from core.theme import apply_theme, install_dialog_icon_filter
from core.smart_thresholds import SmartThresholds
from modules.smart_monitor import SmartMonitor
from core.device_listener import DeviceListener
from core.mail_alerts import MailAlerts, MailSettings
from modules.notifications import Notifier, URGENCY_CRITICAL, URGENCY_NORMAL
from core.mount_guard import get_mount_points, MountedDeviceError
from core.op_mode import OpMode, OpModeManager
from core.device_state_store import DeviceStateStore, DeviceSnapshot
from core.device_state_store import FaultEvent
from core.telemetry_buffer import TelemetryStore
from core.history_store import HistoryStore
from core.telemetry_monitor import start_global_monitor, stop_global_monitor
from core.power_manager import (
    apply_power_settings_via_helper,
    get_power_profile,
    is_system_mount_gate_blocked,
    should_apply_power_profiles_on_startup,
)
from core.controller_identity import identify_controller_fallback
# TODO 13.10 integration
from core.feature_store import initialize_global_feature_store, get_global_feature_store
from core.smart_prober import initialize_global_prober, get_global_prober
from core.scalability_pipeline import initialize_global_pipeline, get_global_pipeline
from core.advisory_engine import initialize_global_advisory_engine, get_global_advisory_engine
from ui.widgets.message_box import critical as _crit_q, information as _info_q, warning as _warn_q


def setup_logging():
    """Настройка логирования с ротацией и structured audit-записями (TODO 11)."""
    log_dir = Path.home() / ".local" / "share" / "diskmanager"
    log_dir.mkdir(parents=True, exist_ok=True)

    log_file = log_dir / "diskmanager.log"

    # --- Root logger: RotatingFileHandler + console ---
    root = logging.getLogger()
    if not root.handlers:
        rot_handler = logging.handlers.RotatingFileHandler(
            log_file,
            maxBytes=5 * 1024 * 1024,   # 5 MB
            backupCount=3,
            encoding="utf-8",
        )
        rot_handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
        ))
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(logging.Formatter(
            "%(asctime)s %(levelname)-8s %(name)s: %(message)s"
        ))
        root.addHandler(rot_handler)
        root.addHandler(console_handler)
    root.setLevel(logging.INFO)

    # --- Structured audit logger (JSON records to same file) ---
    from core.audit_logger import audit
    audit._setup(log_file=log_file)

    logger = logging.getLogger("diskmanager")
    logger.info("DiskManager запущен")
    audit.event("startup", result="ok",
                data={"pid": os.getpid(), "log_file": str(log_file)})
    return logger



def acquire_single_instance_lock():
    """Предотвращает запуск второго экземпляра через PID-lock."""
    lock_dir = Path.home() / ".local" / "share" / "diskmanager"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_file = lock_dir / "diskmanager.pid"
    fd = None
    try:
        # "a+": файл не усекается до захвата блокировки — иначе второй
        # экземпляр стирает PID работающего первого до BlockingIOError.
        fd = open(lock_file, "a+", encoding="utf-8")
        flock(fd, LOCK_EX | LOCK_NB)
        fd.seek(0)
        fd.truncate()
        fd.write(str(os.getpid()))
        fd.flush()
        atexit.register(fd.close)
        return fd
    except BlockingIOError:
        if fd is not None:
            fd.close()
        return None
    except Exception as exc:
        logging.getLogger(__name__).error("Не удалось создать PID-lock", exc_info=exc)
        if fd is not None:
            try:
                fd.close()
            except Exception:
                pass
        return None


def _hide_top_level_windows() -> None:
    """Прячет видимые окна перед QCoreApplication.quit().

    quitOnLastWindowClosed выключен — при завершении Qt разошлёт
    closeEvent всем видимым top-level окнам, и closeEvent главного
    окна покажет диалог выхода повторно."""
    app = QApplication.instance()
    if app is not None:
        for w in app.topLevelWidgets():
            w.hide()


def _confirm_quit(before_stop=None) -> bool:
    """Диалог «Выход» из трея; при согласии останавливает полную проверку.

    Окна прячутся до quit(), поэтому closeEvent главного окна не придёт —
    без остановки здесь самотест остался бы крутиться на диске.

    before_stop — вызывается сразу после подтверждения, до stop_full_check:
    остановка ждёт воркеров (~секунды), иконку трея и окна надо убрать
    раньше, чтобы программа не «висела» в трее видимой."""
    from ui.widgets.message_box import confirm_exit
    app = QApplication.instance()
    windows = [w for w in (app.topLevelWidgets() if app is not None else ())
               if hasattr(w, "stop_full_check")]
    warning = " ".join(filter(None, (w.exit_warning() for w in windows)))
    if confirm_exit(None, warning=warning) != "quit":
        return False
    if before_stop is not None:
        try:
            before_stop()
        except Exception:
            logger.exception("quit before_stop hook failed")
    for w in windows:
        w.stop_full_check()
    return True


def _kill_own_children() -> None:
    """SIGTERM прямым детям процесса — subprocess-помощники (smartctl и пр.)
    не должны пережить программу. Root-дети pkexec пропускаются (EPERM)."""
    me = os.getpid()
    try:
        entries = os.listdir("/proc")
    except OSError:
        return
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(os.path.join("/proc", entry, "stat"), "rb") as fh:
                stat = fh.read()
            # comm может содержать пробелы — ppid идёт после последней ')'
            ppid = int(stat.rsplit(b")", 1)[1].split()[1])
            if ppid == me:
                os.kill(int(entry), 15)  # SIGTERM
        except (OSError, ValueError, IndexError):
            continue


_HARD_EXIT_BUDGET_S = 12.0
_exit_watchdog: Optional[threading.Timer] = None


def _hard_exit(_code: int = 0) -> None:
    """Страховка: graceful-остановка зависла — доубиваем детей и умираем."""
    try:
        # Освежение блоков пишет на диск и потом подключает разделы обратно —
        # обрывать нельзя (slow_blocks_box._run_to_the_end)
        for thread in threading.enumerate():
            if thread.name == "refresh-blocks":
                thread.join()
        _kill_own_children()
    finally:
        os._exit(0)


def _arm_exit_watchdog() -> None:
    """Сторож до конца жизни процесса: при нормальном выходе daemon-таймер
    умрёт с процессом, при зависании interpreter shutdown — добьёт os._exit."""
    global _exit_watchdog
    _exit_watchdog = threading.Timer(_HARD_EXIT_BUDGET_S, _hard_exit)
    _exit_watchdog.daemon = True
    _exit_watchdog.start()


class DiskManagerTray(QSystemTrayIcon):
    """Основной класс системного трея"""

    def __init__(self, logger):
        super().__init__()
        self.logger = logger
        self.idle_icon = QIcon()
        self.active_icon = QIcon()
        self._status_icons = {}
        self._status_callback = None
        self._status_menu = None
        self._switch_mode_callback = None
        self._mount_guard_callback = None  # (device: str) -> bool
        self._op_mode_toggle_callback = None
        self._op_mode_action = None  # QAction updated by update_op_mode_indicator
        self._is_active_now = False
        self._resources_dir = Path(__file__).resolve().parent / "resources"
        self._hover_restore_timer = QTimer(self)
        self._hover_restore_timer.setSingleShot(True)
        self._hover_restore_timer.timeout.connect(self._restore_idle_icon)
        self._hover_poll_timer = QTimer(self)
        self._hover_poll_timer.setInterval(120)
        self._hover_poll_timer.timeout.connect(self._poll_hover_state)
        self._build_context_menu()
        self._build_status_icons()

    def _load_icon(self, filename: str) -> QIcon:
        """Load icon from resources dir with safe fallback to empty QIcon."""
        icon = QIcon(str(self._resources_dir / filename))
        return icon if not icon.isNull() else QIcon()

    def _build_context_menu(self):
        from ui.main_window import (
            SEC_SUMMARY, SEC_HISTORY, SEC_DIAGNOSTICS, SEC_MAINTENANCE,
            SEC_RECOVERY, SEC_BENCHMARK, SEC_SETTINGS, SEC_HELP,
        )
        menu = QMenu()
        self._status_menu = QMenu(_("Состояние"), menu)
        summary_action = QAction(_("Сводка"), menu)
        history_action = QAction(_("История проверок"), menu)
        open_action = QAction(_("Диагностика"), menu)
        maintenance_action = QAction(_("Обслуживание"), menu)
        safe_copy_action = QAction(_("Восстановление данных"), menu)
        benchmark_action = QAction(_("Тест скорости"), menu)
        switch_action = QAction(_("Перейти в приложение"), menu)
        settings_action = QAction(_("Настройки"), menu)
        help_action = QAction(_("Справка"), menu)
        revoke_ai_action = QAction(_("Отозвать все разрешения ИИ"), menu)
        exit_action = QAction(_("Выход"), menu)
        self._op_mode_action = QAction(_("Режим: Авто"), menu)
        menu.addMenu(self._status_menu)
        menu.addSeparator()

        # Иконки соответствуют иконкам разделов приложения, в трей-палитре.
        summary_action.setIcon(self._load_icon("tray-summary.svg"))
        history_action.setIcon(self._load_icon("tray-history.svg"))
        open_action.setIcon(self._load_icon("tray-diagnostics.svg"))
        maintenance_action.setIcon(self._load_icon("tray-maintenance.svg"))
        safe_copy_action.setIcon(self._load_icon("tray-floppy.svg"))
        benchmark_action.setIcon(self._load_icon("benchmark-menu.svg"))
        switch_action.setIcon(self._load_icon("app-menu.svg"))
        settings_action.setIcon(self._load_icon("settings-menu.svg"))
        help_action.setIcon(self._load_icon("help-menu.svg"))
        exit_action.setIcon(self._load_icon("exit-menu.svg"))

        # Section navigation callbacks
        def _open_section(section_idx: int):
            cb = getattr(self, "_open_window_callback", None)
            if cb:
                cb(section=section_idx)  # type: ignore[call-arg]

        summary_action.triggered.connect(lambda checked=False: _open_section(SEC_SUMMARY))
        history_action.triggered.connect(lambda checked=False: _open_section(SEC_HISTORY))
        open_action.triggered.connect(lambda checked=False: _open_section(SEC_DIAGNOSTICS))
        maintenance_action.triggered.connect(lambda checked=False: _open_section(SEC_MAINTENANCE))
        benchmark_action.triggered.connect(lambda checked=False: _open_section(SEC_BENCHMARK))
        safe_copy_action.triggered.connect(lambda checked=False: _open_section(SEC_RECOVERY))
        switch_action.triggered.connect(self._on_switch_mode)
        help_action.triggered.connect(self.on_help)
        revoke_ai_action.triggered.connect(self._on_revoke_ai)
        settings_action.triggered.connect(self.on_settings)
        self._op_mode_action.triggered.connect(self._on_toggle_op_mode)
        exit_action.triggered.connect(self.exit_app)
        self._revoke_ai_action = revoke_ai_action
        self._ai_permit_worker = None
        menu.aboutToShow.connect(self._refresh_ai_permit_state)

        # Порядок — как разделы приложения: Сводка … Справка.
        menu.addAction(summary_action)
        menu.addAction(history_action)
        menu.addAction(open_action)
        menu.addAction(maintenance_action)
        menu.addAction(safe_copy_action)
        menu.addAction(benchmark_action)
        menu.addAction(settings_action)
        menu.addAction(help_action)
        menu.addSeparator()
        menu.addAction(self._op_mode_action)
        menu.addAction(revoke_ai_action)
        menu.addAction(switch_action)
        menu.addSeparator()
        menu.addAction(exit_action)

        self.setContextMenu(menu)
        self._safe_copy_action = safe_copy_action
        self._open_action = open_action

    def _on_revoke_ai(self, _checked=False):
        from ui.ai_permit_dialog import revoke_all_with_message
        revoke_all_with_message()
        self._refresh_ai_permit_state()

    def _refresh_ai_permit_state(self) -> None:
        """Показать в пункте меню число активных разрешений ИИ.

        live_permits() ходит по сокетам — в фоне, чтобы мёртвый permit
        не вешал открытие меню на свой timeout."""
        action = self._revoke_ai_action
        if action is None:
            return
        if self._ai_permit_worker is not None \
                and self._ai_permit_worker.isRunning():
            return
        from core.maintenance_manager import CallWorker
        from core import mcp_access
        w = CallWorker(lambda: mcp_access.live_permits(), parent=self)
        w.done.connect(self._on_ai_permit_state)
        self._ai_permit_worker = w
        w.start()

    def _on_ai_permit_state(self, payload) -> None:
        action = self._revoke_ai_action
        if action is None:
            return
        if isinstance(payload, Exception):
            action.setText(_("Отозвать все разрешения ИИ"))
            action.setEnabled(True)
            return
        n = len(payload or [])
        if n:
            action.setText(
                _("Отозвать разрешения ИИ — активных: {n}").format(n=n))
            action.setEnabled(True)
        else:
            action.setText(_("Нет активных разрешений ИИ"))
            action.setEnabled(False)

    def _set_active_icon(self):
        if not self.active_icon.isNull():
            self._is_active_now = True
            self.setIcon(self.active_icon)

    def _restore_idle_icon(self):
        if not self.idle_icon.isNull():
            self._is_active_now = False
            self.setIcon(self.idle_icon)

    def set_status(self, color: str, tooltip: str):
        # Keep base icons; colored icons only in status submenu
        self.setToolTip(tooltip)
        self.logger.info("Tray status: %s | %s", color, tooltip)

    def _build_status_icons(self):
        colors = {
            "green": QColor(0, 180, 0),
            "yellow": QColor(255, 180, 0),
            "red": QColor(200, 0, 0),
            "black": QColor(0, 0, 0),
            "unknown": QColor(128, 128, 128),
            "nosmart": QColor(128, 128, 128),
        }
        for name, col in colors.items():
            pix = QPixmap(32, 32)
            pix.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setBrush(col)
            painter.setPen(Qt.GlobalColor.transparent)
            painter.drawEllipse(pix.rect().adjusted(4, 4, -4, -4))
            painter.end()
            self._status_icons[name] = QIcon(pix)

    def _poll_hover_state(self):
        tray_rect = self.geometry()
        if not tray_rect.isValid() or tray_rect.isEmpty():
            return

        is_hover = tray_rect.contains(QCursor.pos())
        if is_hover and not self._is_active_now:
            self._set_active_icon()
        elif not is_hover and self._is_active_now:
            self._restore_idle_icon()

    def update_status(self, color: str, tooltip: str):
        """Public wrapper for external updates."""
        self.set_status(color, tooltip)

    def set_status_callback(self, callback):
        self._status_callback = callback

    def set_switch_mode_callback(self, callback):
        self._switch_mode_callback = callback

    def set_mount_guard_callback(self, callback):
        """Register warn_if_mounted(device, operation) -> bool callback."""
        self._mount_guard_callback = callback

    def set_open_window_callback(self, callback):
        """Register callback() -> None that opens/focuses the main diagnostics window."""
        self._open_window_callback = callback

    def set_safe_copy_callback(self, callback):
        """Register callback(device_path=None) that opens Safe Copy view."""
        self._safe_copy_callback = callback

    def set_help_callback(self, callback):
        """Register callback() that opens Help view."""
        self._help_callback = callback

    def set_op_mode_toggle_callback(self, callback):
        """Register callback invoked when user toggles Auto/Manual mode."""
        self._op_mode_toggle_callback = callback

    def update_op_mode_indicator(self, mode) -> None:
        """Update the tray menu label and tooltip suffix to reflect *mode*."""
        from core.op_mode import OpMode
        if self._op_mode_action is None:
            return

        self._op_mode_action.blockSignals(True)
        if mode is OpMode.MANUAL:
            self._op_mode_action.setText(_("Режим: Ручной"))
            self._op_mode_action.setIcon(self._load_icon("toggle-manual.svg"))
        else:
            self._op_mode_action.setText(_("Режим: Авто"))
            self._op_mode_action.setIcon(self._load_icon("toggle-auto.svg"))
        self._op_mode_action.blockSignals(False)
        # Append mode badge to current tooltip
        tip = self.toolTip()
        # Strip old badge if present
        for badge in (f" [{_('Авто')}]", f" [{_('Ручной')}]"):
            tip = tip.replace(badge, "")
        badge = f" [{_('Ручной')}]" if mode is OpMode.MANUAL else f" [{_('Авто')}]"
        self.setToolTip(tip.rstrip() + badge)

    def _on_switch_mode(self):
        if callable(self._switch_mode_callback):
            self._switch_mode_callback()

    def _on_toggle_op_mode(self):
        if callable(self._op_mode_toggle_callback):
            self._op_mode_toggle_callback()

    def _on_status(self):
        if callable(self._status_callback):
            self._status_callback()
        else:
            _info_q(None, _("Состояние дисков"), _("Данные недоступны"))

    def update_status_menu(self, devices, device_statuses, helper_hint: str, device_meta=None):
        if not self._status_menu:
            return
        try:
            from ui.main_window import SEC_DIAGNOSTICS
        except Exception:
            SEC_DIAGNOSTICS = 1
        self._status_menu.clear()
        device_meta = device_meta or {}
        if not devices:
            self._status_menu.addAction(_("Нет обнаруженных дисков"))
            return
        for dev in devices:
            color = device_statuses.get(dev, "unknown")
            icon = self._status_icons.get(color, QIcon())
            hint = _("(нет данных)") if color == "unknown" else ""
            meta = device_meta.get(dev, {}) if isinstance(device_meta, dict) else {}
            model = (meta.get("model") or "").strip()
            serial = (meta.get("serial") or "").strip()
            if model and serial:
                title = f"{dev} [{model} | SN:{serial}]"
            elif model:
                title = f"{dev} [{model}]"
            elif serial:
                title = f"{dev} [SN:{serial}]"
            else:
                title = dev
            if is_rtl():  # иначе «/» из «/dev/sda» уезжает в конец строки
                title = f"\u2066{title}\u2069"
            # Per-device submenu
            dev_menu = QMenu(f"{title} {hint}".strip(), self._status_menu)
            dev_menu.setIcon(icon)
            if not dev.startswith("/dev/"):
                dev_menu.addAction(_("Аппаратная ошибка контроллера (устройство не инициализировалось)"))
                self._status_menu.addMenu(dev_menu)
                continue
            # Mount-check action — always available, safe read-only operation
            check_mount_action = QAction(_("Проверить монтирование"), dev_menu)
            _dev = dev  # capture for lambda
            _guard = self._mount_guard_callback
            check_mount_action.triggered.connect(
                lambda checked=False, d=_dev, g=_guard: (
                    g(d, _("проверка монтирования")) if callable(g) else None
                )
            )
            dev_menu.addAction(check_mount_action)
            # Open diagnostics for this device
            open_diag_action = QAction(_("Диагностика / Ремонт"), dev_menu)
            if hasattr(self, "_open_action") and isinstance(self._open_action, QAction):
                open_diag_action.setIcon(self._open_action.icon())
            open_diag_action.triggered.connect(
                lambda checked=False, d=_dev: (
                    getattr(self, "_open_window_callback", None) and
                    self._open_window_callback(section=SEC_DIAGNOSTICS, device_path=d)  # type: ignore[call-arg]
                )
            )
            dev_menu.addAction(open_diag_action)
            # Open Safe Copy for this device
            safe_copy_action_dev = QAction(_("Открыть копирование данных для этого диска"), dev_menu)
            safe_copy_action_dev.triggered.connect(
                lambda checked=False, d=_dev: (
                    getattr(self, "_safe_copy_callback", None) and
                    self._safe_copy_callback(d)
                )
            )
            dev_menu.addAction(safe_copy_action_dev)
            self._status_menu.addMenu(dev_menu)
        # helper hint entry when unknown statuses present
        if any(status == "unknown" for status in device_statuses.values()):
            self._status_menu.addSeparator()
            self._status_menu.addAction(helper_hint or _("Проверьте доступ к SMART"))

    def on_open(self):
        self.logger.info("Нажато меню 'Открыть'")
        cb = getattr(self, "_open_window_callback", None)
        if cb:
            try:
                from ui.main_window import SEC_DIAGNOSTICS
                cb(section=SEC_DIAGNOSTICS)  # type: ignore[call-arg]
            except Exception:
                cb()

    def on_settings(self):
        self.logger.info("Нажато меню 'Настройки'")
        cb = getattr(self, "_open_window_callback", None)
        if cb:
            try:
                from ui.main_window import SEC_SETTINGS
                cb(section=SEC_SETTINGS)  # type: ignore[call-arg]
            except Exception:
                cb()

    def on_safe_copy(self):
        self.logger.info("Нажато меню 'Safe Copy / Recovery'")
        cb = getattr(self, "_safe_copy_callback", None)
        if cb:
            cb()

    def on_help(self):
        self.logger.info("Нажато меню 'Помощь'")
        cb = getattr(self, "_help_callback", None)
        if cb:
            cb()

    def _vanish(self) -> None:
        """Иконка прячется сразу — фоновая остановка потоков может занять
        секунды, а «висящая» в трее иконка выглядит как зависание."""
        self.hide()
        _hide_top_level_windows()
        app = QApplication.instance()
        if app is not None:
            app.processEvents()     # сразу отправить hide по D-Bus

    def exit_app(self):
        if not _confirm_quit(before_stop=self._vanish):
            return
        self.logger.info("Выход из DiskManager")
        print(_("Выход из DiskManager"))
        QCoreApplication.quit()

    def _on_activated(self, reason):
        # Подсветка также при кликах по иконке.
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
            QSystemTrayIcon.ActivationReason.MiddleClick,
            QSystemTrayIcon.ActivationReason.Context,
        ):
            self._set_active_icon()
            self._hover_restore_timer.start(900)

    def setup_ui(self, quiet: bool = False):
        """Настройка интерфейса

        quiet — запуск из автозагрузки (флаг --autostart в Exec):
        fallback-окно всё равно откроется, но модальный диалог не
        должен ждать клика по каждой загрузке системы."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.logger.warning("Системный трей недоступен")
            if not quiet:
                self.show_tray_unavailable_message()
            return False

        resources_dir = Path(__file__).resolve().parent / "resources"
        idle_icon_path = resources_dir / "tray-idle.svg"
        active_icon_path = resources_dir / "tray-active.svg"

        tray_icon = QIcon()
        if idle_icon_path.exists():
            tray_icon.addFile(str(idle_icon_path), mode=QIcon.Mode.Normal)
            tray_icon.addFile(str(idle_icon_path), mode=QIcon.Mode.Disabled)
            self.idle_icon = QIcon(str(idle_icon_path))
        if active_icon_path.exists():
            tray_icon.addFile(str(active_icon_path), mode=QIcon.Mode.Active)
            tray_icon.addFile(str(active_icon_path), mode=QIcon.Mode.Selected)
            self.active_icon = QIcon(str(active_icon_path))

        if tray_icon.isNull():
            self.logger.warning("Кастомные tray-иконки не найдены, используем системную тему")
            tray_icon = QIcon.fromTheme("drive-harddisk")
            if tray_icon.isNull():
                tray_icon = QIcon.fromTheme("computer")

        if tray_icon.isNull():
            self.logger.error("Не удалось загрузить tray-иконку")
            return False

        if self.idle_icon.isNull():
            self.idle_icon = tray_icon
        if self.active_icon.isNull():
            self.active_icon = tray_icon

        self.setIcon(self.idle_icon)
        self.update_status("unknown", _("DiskManager: нет данных"))
        self.logger.info(
            "Иконка трея установлена: normal=%s active=%s",
            idle_icon_path,
            active_icon_path,
        )

        self.show()
        self.activated.connect(self._on_activated)
        self._hover_poll_timer.start()
        self.logger.info("Системный трей инициализирован")
        return True

    def show_tray_unavailable_message(self):
        msg = QMessageBox()
        msg.setIcon(QMessageBox.Icon.Warning)
        msg.setWindowTitle(_("Системный трей недоступен"))
        msg.setText(_("Системный трей не найден"))
        msg.setInformativeText(
            _("Будет открыт fallback-режим окна.")
        )
        msg.exec()


class DiskStatusWindow(QWidget):
    """Простой fallback-виджет для оконного режима."""

    def __init__(self, logger, tray_unavailable=True):
        super().__init__()
        self.logger = logger
        if tray_unavailable:
            self.setWindowTitle(_("DiskManager (tray недоступен)"))
        else:
            self.setWindowTitle(_("DiskManager (оконный режим)"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.Tool)
        layout = QVBoxLayout()
        if tray_unavailable:
            layout.addWidget(QLabel(_("Системный трей недоступен.")))
            layout.addWidget(QLabel(_("Приложение работает в оконном режиме.")))
        else:
            layout.addWidget(QLabel(_("Включён оконный режим (без трея).")))
            layout.addWidget(QLabel(_("Измените ui.mode на auto/tray для запуска в трее.")))
        quit_btn = QPushButton(_("Выход"))
        quit_btn.clicked.connect(self._quit)
        layout.addWidget(quit_btn)
        self.setLayout(layout)
        self.resize(260, 120)

    def _quit(self):
        if not _confirm_quit(before_stop=_hide_top_level_windows):
            return
        self.logger.info("Выход из DiskManager (window fallback)")
        self.close()
        QCoreApplication.quit()

    def _build_context_menu(self):
        menu = QMenu()
        open_action = QAction(_("Открыть"), menu)
        settings_action = QAction(_("Настройки"), menu)
        exit_action = QAction(_("Выход"), menu)

        open_action.triggered.connect(self.on_open)
        settings_action.triggered.connect(self.on_settings)
        exit_action.triggered.connect(self.exit_app)

        menu.addAction(open_action)
        menu.addAction(settings_action)
        menu.addSeparator()
        menu.addAction(exit_action)

        self.setContextMenu(menu)

    def on_open(self):
        self.logger.info("Нажато меню 'Открыть'")
        cb = getattr(self, "_open_window_callback", None)
        if cb:
            cb()

    def on_safe_copy(self):
        self.logger.info("Нажато меню 'Safe Copy / Recovery'")
        cb = getattr(self, "_safe_copy_callback", None)
        if cb:
            cb()

    def on_help(self):
        self.logger.info("Нажато меню 'Помощь'")
        cb = getattr(self, "_help_callback", None)
        if cb:
            cb()

    def on_settings(self):
        self.logger.info("Нажато меню 'Настройки'")
        cb = getattr(self, "_open_window_callback", None)
        if cb:
            try:
                from ui.main_window import SEC_SETTINGS
                cb(section=SEC_SETTINGS)  # type: ignore[call-arg]
            except Exception:
                cb()

    def exit_app(self):
        if not _confirm_quit(before_stop=_hide_top_level_windows):
            return
        self.logger.info("Выход из DiskManager")
        print(_("Выход из DiskManager"))
        self.hide()
        QCoreApplication.quit()

    def event(self, event):
        return super().event(event)


def _should_open_window_on_recovery(active: bool, app_cfg) -> bool:
    """Auto-open the diagnostics window only when a recovery session
    OPENS (active=True) — session close must never pop the window up."""
    return bool(active) and bool(
        getattr(app_cfg, "open_window_on_recovery", False))


def _wait_for_system_tray(timeout_s: float = 20.0,
                          interval_s: float = 0.25) -> bool:
    """Bounded wait for the tray host to appear.

    On session autostart the app can launch before the StatusNotifierHost /
    panel registers — a one-shot isSystemTrayAvailable() check then forces
    a permanent window fallback (and a modal dialog on every boot). Poll
    briefly instead: on a healthy session the tray registers within
    seconds; on a truly tray-less session we still fall back after the
    deadline."""
    deadline = time.monotonic() + timeout_s
    while True:
        if QSystemTrayIcon.isSystemTrayAvailable():
            return True
        if time.monotonic() >= deadline:
            return False
        # Без processEvents: монитор уже запущен, и ранняя доставка его
        # сигналов до setup_ui() сбрасывала бы статус в "unknown".
        time.sleep(interval_s)


def _device_to_restore(app_cfg, *, created: bool, requested: str | None) -> str | None:
    """Which device to select when (re)opening the main window.

    The saved last_device is restored only at window creation — re-opening a
    section from the tray must not silently switch the user's current disk.
    """
    if requested:
        return requested
    if created and getattr(app_cfg, "remember_last_device", False):
        return app_cfg.last_device
    return None


def _setup_qt_language(app: QApplication) -> None:
    """Стандартные кнопки Qt на языке программы, для арабского — справа налево."""
    translator = QTranslator(app)
    if translator.load(f"qtbase_{get_language()}",
                       QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)):
        app.installTranslator(translator)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl()
                           else Qt.LayoutDirection.LeftToRight)


def main():
    # NOTE: --mcp mode is handled by the standalone 'diskmanager-mcp' script
    # which imports NO Qt code.  Running main.py with --mcp is a user error
    # because PyQt6 is already imported at module level here (GUI-only module).
    if "--mcp" in sys.argv:
        print(
            "ERROR: main.py is a GUI-only entrypoint and imports PyQt6 at module level.\n"
            "Use the standalone 'diskmanager-mcp' script for headless MCP mode:\n"
            "  python3 diskmanager-mcp [--helper-path PATH] [--log-level LEVEL]",
            file=sys.stderr,
        )
        sys.exit(2)

    # --autostart ставится только desktop-файлом автозагрузки — это
    # факт запуска, а не настройка: ручной запуск с включённым
    # start_with_system не должен глушить диалоги и ждать трей 20с.
    autostart_launch = "--autostart" in sys.argv
    if autostart_launch:
        sys.argv.remove("--autostart")

    # --open-window ставит перезапуск из UI (смена языка в настройках
    # и мастере): это действие пользователя, окно открываем всегда —
    # даже при window_mode=tray-first / start_minimized.
    open_window_requested = "--open-window" in sys.argv
    if open_window_requested:
        sys.argv.remove("--open-window")

    logger = setup_logging()

    app_cfg = AppConfig()

    # Миграция autostart.desktop: файлы, созданные старыми версиями,
    # содержат устаревшие ключи (X-KDE-autostart-phase=0 → старт ДО
    # панели/трея) и не содержат --autostart — перезаписываем при старте.
    if app_cfg.start_with_system:
        try:
            from core.autostart_manager import AutostartManager
            AutostartManager(
                AutostartManager.get_current_executable()
            ).sync_with_config(True)
        except Exception:
            logger.debug("autostart desktop resync failed", exc_info=True)

    # Load language BEFORE any UI strings are evaluated
    set_language(app_cfg.language)
    cur_lang = app_cfg.language

    # Apply debug logging if configured
    if app_cfg.debug_logging:
        logging.getLogger().setLevel(logging.DEBUG)
        logger.debug("Debug logging enabled via config")

    helper_enabled = app_cfg.getbool("permissions", "helper_fallback_enabled")
    helper_mode = app_cfg.get("permissions", "helper_mode").strip().lower().replace("-", "_")
    helper_only_mode = helper_mode in {"helper_only", "only"}
    helper_path = app_cfg.get("permissions", "helper_path").strip() or None
    helper_hint_enabled = helper_enabled or helper_only_mode
    ui_mode = app_cfg.ui_mode.lower()  # auto | tray | window
    op_mode_mgr = OpModeManager(_CONFIG_PATH)
    # Последний рубеж: деструктивные helper-команды режутся на уровне
    # pkexec-вызова, если что-то в UI проскочило мимо своего manual-гейта.
    # manual_mode_only=False отключает операционный гейт целиком — зеркалим.
    from core import privileged_helper
    privileged_helper.set_manual_gate(
        lambda: op_mode_mgr.is_manual()
        or not getattr(app_cfg, "manual_mode_only", True))

    # Single-instance guard
    lock_fd = acquire_single_instance_lock()
    if lock_fd is None:
        logger.warning("DiskManager уже запущен (PID-lock)")
        print(_("DiskManager уже запущен (PID-lock)"))
        sys.exit(0)

    app = QApplication(sys.argv)
    install_dialog_icon_filter(app)
    # Wayland app_id → diskmanager.desktop: KDE берёт иконку и имя панели из ярлыка
    app.setDesktopFileName("diskmanager")
    # Без имени трей подписывает уведомления именем файла — «main.py».
    app.setApplicationName("DiskManager")
    app.setWindowIcon(QIcon(str(Path(__file__).parent / "resources" / "diskmanager.svg")))
    app.setQuitOnLastWindowClosed(False)
    _setup_qt_language(app)
    apply_theme(app, app_cfg.theme, app_cfg.font_scale)

    # First-run wizard: language/theme + component check (10.7).
    # Skipped on silent autostart — a modal dialog must not appear when
    # the user asked for a minimized start with the system.
    if not app_cfg.first_run_done and not (
        app_cfg.start_with_system and app_cfg.start_minimized
    ):
        from ui.first_run_wizard import FirstRunWizard
        wizard = FirstRunWizard(app_cfg, helper_path=helper_path)
        wizard.exec()
        if app_cfg.get("ui", "language") != cur_lang:
            # Тексты уже загруженных модулей остались на прежнем языке
            logger.info("язык изменён в мастере — перезапуск")
            os.execv(sys.executable, [sys.executable, *sys.argv, "--open-window"])
        apply_theme(app, app_cfg.theme, app_cfg.font_scale)

    logger.info("DiskManager запускается...")

    # Load custom thresholds if available
    config_dir = Path(__file__).parent / "config"
    thresholds = SmartThresholds()
    for ext in ("json", "yaml", "yml"):
        cfg_path = config_dir / f"smart_thresholds.{ext}"
        if cfg_path.exists():
            thresholds = SmartThresholds(config_path=cfg_path)
            break

    if not check_dependencies(logger, helper_only_mode=helper_only_mode, helper_path=helper_path):
        sys.exit(1)

    # Smart monitor setup (после проверки зависимостей)
    monitor = SmartMonitor()

    def on_devices(devs):
        logger.info("Обнаружены устройства: %s", devs)

    def on_update(dev_path, disk_device):
        logger.debug("SMART обновлен: %s -> %s", dev_path, disk_device.get_health_status())

    def on_error(msg):
        logger.warning("SMART ошибка: %s", msg)
        if helper_only_mode:
            tray.update_status("unknown", _("Нет данных SMART: нужны права администратора"))
        else:
            tray.update_status("unknown", _("Нет данных SMART: нет прав на чтение"))

    monitor.devices_discovered.connect(on_devices)
    monitor.device_updated.connect(on_update)
    monitor.error_occurred.connect(on_error)

    notifier = Notifier(
        cooldown_seconds=300,
        status_change_alerts=app_cfg.status_change_alerts,
        controller_error_alerts=app_cfg.controller_error_alerts,
        delivery_channel=app_cfg.delivery_channel,
    )
    notifier.mail = MailAlerts(MailSettings.from_config(app_cfg))

    def _apply_runtime_settings_from_config() -> None:
        """Apply settings that are safe to refresh without restarting app."""
        notifier.status_change_alerts = app_cfg.status_change_alerts
        notifier.controller_error_alerts = app_cfg.controller_error_alerts
        notifier.delivery_channel = app_cfg.delivery_channel
        notifier.mail.settings = MailSettings.from_config(app_cfg)
        apply_theme(app, app_cfg.theme, app_cfg.font_scale)
        # Горячая смена: размеры, привязанные к метрикам шрифта, не
        # пересчитываются сами — дёргаем рефит после apply_theme.
        try:
            if _diag_window[0] is not None:
                _diag_window[0]._refit_font_layout()
        except Exception as _exc:
            logger.debug("font refit failed: %s", _exc)
        root_level = logging.DEBUG if app_cfg.debug_logging else logging.INFO
        logging.getLogger().setLevel(root_level)
        try:
            _sync_telemetry_monitor()
        except Exception as _exc:
            logger.debug("Telemetry monitor sync failed: %s", _exc)
        logger.info(
            "Runtime settings applied: theme=%s, debug_logging=%s, delivery_channel=%s",
            app_cfg.theme,
            app_cfg.debug_logging,
            app_cfg.delivery_channel,
        )

    def warn_if_mounted(device: str, operation: str = _("операция")) -> bool:
        """Show a hard warning if *device* or its partitions are mounted.

        Returns True if the operation should be blocked (device is mounted),
        False if it is safe to proceed.
        """
        try:
            entries = get_mount_points(device)
        except Exception as exc:
            logger.warning("mount_guard error for %s: %s", device, exc)
            return False
        if not entries:
            return False

        pts_lines = "\n".join(
            f"  {e.device}  →  {e.mountpoint}" + (" [SYSTEM]" if e.is_system else "")
            for e in entries
        )
        has_system = any(e.is_system for e in entries)
        icon = QMessageBox.Icon.Critical if has_system else QMessageBox.Icon.Warning
        msg = QMessageBox()
        msg.setIcon(icon)
        msg.setWindowTitle(_("Диск примонтирован — {device}").format(device=device))
        msg.setText(
            f"{_('Устройство')} <b>{device}</b> {_('или его разделы примонтированы.')}\n"
            f"{_('Операция')} <b>«{operation}»</b> {_('заблокирована.')}")
        msg.setInformativeText(
            _("Отмонтируйте диск перед выполнением операции.") + "\n"
            + (_("⚠ Содержит системные точки монтирования!") if has_system else "")
        )
        msg.setDetailedText(f"{_('Примонтированные разделы:')}\n{pts_lines}")
        msg.setStandardButtons(QMessageBox.StandardButton.Ok)
        msg.exec()
        logger.warning(
            "Операция '%s' заблокирована: %s примонтирован (%s)",
            operation, device, ", ".join(e.mountpoint for e in entries),
        )
        return True

    # --- DeviceStateStore (single source of truth for tray + window) ---
    store = DeviceStateStore()
    _diag_cache_path = Path.home() / ".local" / "share" / "diskmanager" / "diagnostics_last.json"

    def _persist_diag_snapshot(snap: DeviceSnapshot) -> None:
        # controller:* entries are derived from kernel-log scans each run —
        # persisting them would resurrect stale "dead port" placeholders.
        if snap.path.startswith("controller:"):
            return
        try:
            cache: dict = {}
            if _diag_cache_path.exists():
                try:
                    cache = json.loads(_diag_cache_path.read_text(encoding="utf-8"))
                    if not isinstance(cache, dict):
                        cache = {}
                except Exception:
                    cache = {}
            cache = {k: v for k, v in cache.items()
                     if not str(k).startswith("controller:")}
            attrs = []
            for a in (snap.smart_attributes or [])[:128]:
                attrs.append({
                    "attr_id": int(a.attr_id),
                    "name": str(a.name),
                    "value": int(a.value),
                    "worst": int(a.worst),
                    "threshold": int(a.threshold),
                    "raw": int(a.raw),
                    "failed": bool(a.failed),
                })
            cache[snap.path] = {
                "path": snap.path,
                "model": snap.model,
                "serial": snap.serial,
                "firmware": snap.firmware,
                "capacity_bytes": int(snap.capacity_bytes or 0),
                "device_type": snap.device_type,
                "transport": snap.transport,
                "health_status": snap.health_status,
                "temperature_c": snap.temperature_c,
                "power_on_hours": snap.power_on_hours,
                "smart_enabled": bool(snap.smart_enabled),
                "error_message": snap.error_message,
                "in_hardware_fallback": bool(snap.in_hardware_fallback),
                "health_reason": snap.health_reason,
                "smart_attributes": attrs,
            }
            _diag_cache_path.parent.mkdir(parents=True, exist_ok=True)
            _tmp_cache = _diag_cache_path.with_suffix(".tmp")
            _tmp_cache.write_text(
                json.dumps(cache, ensure_ascii=False),
                encoding="utf-8",
            )
            _tmp_cache.replace(_diag_cache_path)
        except Exception as exc:
            logger.debug("Diagnostics cache persist error: %s", exc)

    telemetry_store = TelemetryStore(max_minutes=30)

    # --- HistoryStore (TODO 13.1) — persistent SMART + prognosis history ---
    history_store = HistoryStore()
    history_store.open()
    
    # Configure rotation limits from app config (TODO 13.1)
    try:
        history_length = app_cfg.history_length
        history_store.max_snapshots = history_length
        history_store.max_prognosis_records = min(history_length, 100)
        history_store.max_recovery_sessions = min(history_length, 50)
        history_store.max_telemetry_samples = min(history_length * 1000, 100000)  # Cap at 100k
    except Exception:
        logger.exception("Failed to configure HistoryStore rotation limits")
    
    # Start global telemetry monitor for background collection.
    # monitoring.telemetry_enabled gates collection; applied live on settings save.
    _telemetry_monitor_holder: dict = {"instance": None}

    def _sync_telemetry_monitor() -> None:
        try:
            enabled = app_cfg.telemetry_enabled
        except Exception:
            enabled = True
        inst = _telemetry_monitor_holder["instance"]
        if enabled:
            interval = app_cfg.telemetry_interval_s
            current_interval = getattr(inst, "_poll_interval_s", None) if inst else None
            if inst is None or not inst.isRunning() or current_interval != interval:
                _telemetry_monitor_holder["instance"] = start_global_monitor(
                    telemetry_store, interval, device_state_store=store
                )
                logger.info("Started global telemetry monitor (interval: %.1fs)", interval)
        elif inst is not None:
            stop_global_monitor()
            _telemetry_monitor_holder["instance"] = None
            logger.info("Stopped global telemetry monitor (telemetry_enabled=false)")

    try:
        _sync_telemetry_monitor()
    except Exception as e:
        logger.exception("Failed to start telemetry monitor: %s", e)

    # --- TODO 13.10 integration: Initialize new subsystems ---
    try:
        # Initialize FeatureStore for predictive signals
        feature_store = initialize_global_feature_store(max_samples=1000)
        logger.info("Initialized FeatureStore for predictive signals")
        
        # Initialize SmartProber for enhanced SAT/SCSI fallback
        smart_prober = initialize_global_prober(timeout_s=30)
        logger.info("Initialized SmartProber for SAT/SCSI fallback")
        
        # Initialize ScalabilityPipeline for high-scale processing
        max_devices = max(16, min(1000, len(store.device_paths()) * 2))  # Dynamic based on actual devices
        scalability_pipeline = initialize_global_pipeline(max_devices=max_devices)
        scalability_pipeline.start()
        logger.info("Initialized ScalabilityPipeline for %d devices", max_devices)
        
        # Initialize AdvisoryEngine for internal/external advisory
        advisory_engine = initialize_global_advisory_engine()
        logger.info("Initialized AdvisoryEngine with internal/external models")
        
    except Exception as e:
        logger.exception("Failed to initialize TODO 13.10 subsystems: %s", e)

    def _on_snap_for_history(snap: DeviceSnapshot) -> None:
        history_store.append_snapshot(snap)
        from core.prognosis_recorder import record_prognosis_if_due
        record_prognosis_if_due(history_store, snap, app_cfg)
        _persist_diag_snapshot(snap)

    store.device_updated.connect(_on_snap_for_history)

    # Pre-populate store from diagnostics cache so UI shows last-known data
    # immediately on startup, before the first SMART scan completes.
    try:
        if _diag_cache_path.exists():
            _cache_data = json.loads(_diag_cache_path.read_text(encoding="utf-8"))
            if isinstance(_cache_data, dict):
                from core.device_state_store import SmartAttributeSnapshot
                from ui.main_window import _is_present_block_device
                for _dev_path, _rec in _cache_data.items():
                    if not isinstance(_rec, dict):
                        continue
                    if str(_dev_path).startswith("controller:"):
                        continue
                    if not _is_present_block_device(str(_dev_path)):
                        continue
                    try:
                        _attrs = [
                            SmartAttributeSnapshot(
                                attr_id=int(a.get("attr_id", 0)),
                                name=str(a.get("name", "")),
                                value=int(a.get("value", 0)),
                                worst=int(a.get("worst", 0)),
                                threshold=int(a.get("threshold", 0)),
                                raw=int(a.get("raw", 0)),
                                failed=bool(a.get("failed", False)),
                            )
                            for a in _rec.get("smart_attributes", [])
                            if isinstance(a, dict)
                        ]
                        _snap = DeviceSnapshot(
                            path=_dev_path,
                            model=str(_rec.get("model", "")),
                            serial=str(_rec.get("serial", "")),
                            firmware=str(_rec.get("firmware", "")),
                            capacity_bytes=int(_rec.get("capacity_bytes", 0) or 0),
                            device_type=str(_rec.get("device_type", "")),
                            transport=str(_rec.get("transport", "")),
                            health_status=str(_rec.get("health_status", "Unknown")),
                            temperature_c=_rec.get("temperature_c"),
                            power_on_hours=_rec.get("power_on_hours"),
                            smart_enabled=bool(_rec.get("smart_enabled", True)),
                            error_message=str(_rec.get("error_message", "")),
                            in_hardware_fallback=bool(_rec.get("in_hardware_fallback", False)),
                            health_reason=str(_rec.get("health_reason", "")),
                            from_cache=True,
                            smart_attributes=_attrs,
                        )
                        store.publish_snapshot(_snap)
                    except Exception as _exc:
                        logger.debug("Cache pre-populate failed for %s: %s", _dev_path, _exc)
    except Exception as _exc:
        logger.debug("Diagnostics cache pre-populate error: %s", _exc)

    tray = DiskManagerTray(logger)
    notifier.set_tray_icon(tray)

    # --- DiskDiagnosticsCenterWindow (lazy: created on first open) ---
    _diag_window = [None]

    def _get_or_create_diag_window():
        if _diag_window[0] is None:
            from ui.main_window import DiskDiagnosticsCenterWindow
            win = DiskDiagnosticsCenterWindow(
                store,
                op_mode_mgr=op_mode_mgr,
                helper_path=helper_path,
                app_cfg=app_cfg,
                history_store=history_store,
                monitor=monitor,
            )
            # Живая иконка трея — окну, чтобы minimize→tray и «Свернуть
            # в трей» предлагались только когда иконка реально видна.
            win._tray_icon = tray
            # Propagate in-window mode switch (banner button) to tray + notifier
            def _on_window_op_mode_changed():
                mode = op_mode_mgr.mode
                tray.update_op_mode_indicator(mode)
                label = _("Ручной") if mode is OpMode.MANUAL else _("Авто")
                notifier.send(
                    _("Режим операций: {label}").format(label=label),
                    _("ДискМенеджер переключён в {label}-режим").format(label=label),
                )
            win.op_mode_changed.connect(_on_window_op_mode_changed)

            # open_window_on_recovery: check live config at event time,
            # and only react to session OPEN (False = closing emit).
            def _on_recovery_active(active: bool):
                if not _should_open_window_on_recovery(active, app_cfg):
                    return
                try:
                    open_diag_window()
                except Exception as _exc:
                    logger.debug("Auto-open window on recovery failed: %s", _exc)

            win.recovery_active_changed.connect(_on_recovery_active)
            win.settings_saved.connect(_apply_runtime_settings_from_config)
            # Горячая смена языка: тексты всех виджетов запекаются при
            # построении — настоящей ретрансляции в gettext-архитектуре
            # нет, поэтому перезапускаем процесс (как в first-run wizard).
            def _restart_for_language() -> None:
                busy = win._full_check_busy_device()
                if busy:
                    _warn_q(
                        win, _("Проверка уже идёт"),
                        _("Сейчас проверяется {dev}. Дождитесь окончания "
                          "или остановите проверку.").format(dev=busy))
                    return
                os.execv(sys.executable, [sys.executable, *sys.argv, "--open-window"])
            win.language_restart_requested.connect(_restart_for_language)
            # window_mode=window-first: show window immediately when created
            if app_cfg.window_mode == "window-first":
                win.show()
            _diag_window[0] = win
        return _diag_window[0]

    def open_diag_window(section=None, device_path=None):
        created = _diag_window[0] is None
        win = _get_or_create_diag_window()
        _dev = _device_to_restore(app_cfg, created=created, requested=device_path)
        if _dev:
            win._select_device_in_sidebar(_dev)
        if section is not None:
            win.navigate_to_section(section)
        else:
            win.show()
            win.raise_()
            win.activateWindow()

    def open_media_details(device_path):
        """Нажатие на уведомление о карте — её «Подробности»."""
        from ui.main_window import SEC_SUMMARY
        open_diag_window(section=SEC_SUMMARY)
        if store.device(device_path) is not None:    # карту могли уже вынуть
            _diag_window[0]._show_disk_details(device_path)

    def open_safe_copy(device_path=None):
        win = _get_or_create_diag_window()
        win.navigate_to_safe_copy(device_path)

    def open_help():
        from ui.main_window import SEC_HELP
        win = _get_or_create_diag_window()
        win.navigate_to_section(SEC_HELP)

    tray.set_open_window_callback(open_diag_window)
    tray.set_safe_copy_callback(open_safe_copy)
    tray.set_help_callback(open_help)

    def show_status_dialog():
        if not device_statuses:
            text = _("Нет данных SMART")
            if helper_only_mode:
                text += "\n" + _("Подсказка: программе нужны права администратора для чтения SMART")
            elif helper_hint_enabled:
                text += "\n" + _("Подсказка: программе нужны права администратора для чтения SMART")
            else:
                text += "\n" + _("Подсказка: нет прав на чтение SMART — проверьте настройку прав")
        else:
            lines = []
            for dev, color in device_statuses.items():
                lines.append(f"{dev}: {color}")
            text = "\n".join(lines)
        _info_q(None, _("Состояние дисков"), text)

    tray.set_status_callback(show_status_dialog)

    device_statuses = {}
    device_reasons = {}
    device_meta = {}
    device_update_times = {}  # dev -> monotonic ts of last successful SMART update
    devices_list = []
    _prev_overall_color = [None]  # track color changes for notifications
    _cycle_alert_silence_until: dict[str, float] = {}
    _power_profile_apply_once: set[str] = set()

    def _extract_smart_attr_raw(raw: dict, attr_id: int) -> int | None:
        try:
            table = raw.get("ata_smart_attributes", {}).get("table", [])
            for item in table:
                if int(item.get("id", -1)) != attr_id:
                    continue
                rv = item.get("raw", {}).get("value")
                if rv is None:
                    rv = item.get("raw", 0)
                return int(rv)
        except Exception:
            return None
        return None

    def _check_cycle_wear_alert(dev_path: str, raw: dict) -> None:
        """Telemetry feedback loop: alert on excessive load/start-stop cycles."""
        now = time.time()
        buf = telemetry_store.get_or_create(dev_path, history_store)
        attr193 = _extract_smart_attr_raw(raw, 193)
        attr4 = _extract_smart_attr_raw(raw, 4)
        if attr193 is None and attr4 is None:
            return

        if attr193 is not None:
            buf.append_cycle_counter(now, 193, attr193)
        elif attr4 is not None:
            buf.append_cycle_counter(now, 4, attr4)

        delta = buf.cycle_delta(hours=24.0, preferred_attr=(193, 4))
        threshold = app_cfg.power_cycle_alert_threshold_24h
        if delta.get("delta", 0) <= threshold:
            return
        if _cycle_alert_silence_until.get(dev_path, 0.0) > now:
            return

        attr_id = delta.get("attr_id")
        delta_val = delta.get("delta")
        threshold_val = threshold
        msg = _(
            "Рост циклов парковки/старт-стоп: +{delta} за 24ч (SMART {attr}). "
            "Это ускоряет износ механики."
        ).format(delta=delta_val, attr=attr_id)
        notifier.send(
            _("DiskManager: износ механики {dev}").format(dev=dev_path),
            msg,
            key=f"cycle_wear:{dev_path}",
            urgency=URGENCY_NORMAL,
            cooldown_override=3600,
        )
        try:
            store.record_fault(
                FaultEvent(
                    device_path=dev_path,
                    timestamp=time.strftime("%Y-%m-%dT%H:%M:%S"),
                    severity="warning",
                    category="smart",
                    message=_("Высокий рост циклов парковки/старт-стоп (> {n}/24ч)").format(n=threshold_val),
                    raw_detail=msg,
                )
            )
        except Exception as _exc:
            logger.debug("_check_cycle_wear_alert: %s", _exc)
        _cycle_alert_silence_until[dev_path] = now + 6 * 3600

    def _apply_persisted_power_profile_async(dev_path: str, snap: DeviceSnapshot) -> None:
        """Apply persisted power profile once per device (non-blocking)."""
        if dev_path in _power_profile_apply_once:
            return
        if not should_apply_power_profiles_on_startup(app_cfg):
            return
        if (snap.device_type or "").upper() != "HDD":
            return

        profile = get_power_profile(app_cfg, dev_path)
        if not profile:
            return

        blocked, blocking_mps, _all_mps = is_system_mount_gate_blocked(dev_path)
        if blocked:
            logger.info("Skip power profile for %s: blocked by system mounts %s", dev_path, blocking_mps)
            return

        apm_level = int(profile.get("apm_level", 128))
        spindown_raw = int(profile.get("spindown_raw", 0))
        _power_profile_apply_once.add(dev_path)

        def _runner():
            logger.info(
                "Applying persisted power profile for %s: APM=%s S=%s",
                dev_path, apm_level, spindown_raw,
            )
            result = apply_power_settings_via_helper(
                device=dev_path,
                apm_level=apm_level,
                spindown_raw=spindown_raw,
                helper_path=helper_path,
                logger_in=logger,
            )
            if result.get("ok"):
                logger.info("Persisted power profile applied for %s", dev_path)
            else:
                logger.warning("Persisted power profile failed for %s: %s", dev_path, result)

        threading.Thread(target=_runner, daemon=True).start()

    def _device_label_short(dev: str) -> str:
        if dev.startswith("controller:"):
            return dev
        meta = device_meta.get(dev, {}) if isinstance(device_meta, dict) else {}
        model = (meta.get("model") or "").strip()
        return model or dev

    def _format_device_list(devs: list[str], limit: int = 2) -> str:
        labels = [_device_label_short(d) for d in devs]
        if len(labels) <= limit:
            return ", ".join(labels)
        return (
            ", ".join(labels[:limit])
            + _(" + ещё {n}").format(n=len(labels) - limit)
        )

    def recompute_status():
        if not device_statuses:
            hint = _("Нет данных SMART")
            if helper_only_mode:
                hint += _(", нужны права администратора")
            elif helper_hint_enabled:
                hint += _(", нужны права администратора")
            else:
                hint += _(", нет прав на чтение SMART")
            tray.update_status("unknown", f"DiskManager: {hint}")
            tray.update_status_menu(devices_list, device_statuses, hint, device_meta)
            return
        priority = ["black", "red", "yellow", "unknown", "green", "nosmart"]
        counts = {k: 0 for k in priority}
        by_color = {k: [] for k in priority}
        for color in device_statuses.values():
            if color not in counts:
                counts[color] = 0
                by_color[color] = []
            counts[color] += 1
        for dev, color in device_statuses.items():
            by_color.setdefault(color, []).append(dev)
        for color in priority:
            if counts.get(color):
                unknown_devs = by_color.get("unknown", [])
                unknown_reasons = [device_reasons.get(d, "") for d in unknown_devs]
                no_support_count = sum(1 for r in unknown_reasons if r == "unsupported")

                helper_hint = _("Проверьте доступ к SMART")
                if unknown_devs:
                    if no_support_count:
                        helper_hint = _("без SMART от контроллера:{n}").format(n=no_support_count)
                    elif helper_only_mode:
                        helper_hint = _("SMART: нужны права администратора")
                    elif helper_hint_enabled:
                        helper_hint = _("SMART: нужны права администратора")
                    else:
                        helper_hint = _("SMART: нет прав на чтение")

                lines = [
                    "DiskManager",
                    _("Всего дисков: {n}").format(n=len(device_statuses)),
                ]
                if by_color.get("black"):
                    lines.append(
                        _("Контроллер: {n} ({devs})").format(
                            n=len(by_color["black"]),
                            devs=_format_device_list(by_color["black"]),
                        )
                    )
                if by_color.get("red"):
                    lines.append(
                        _("Критично: {n} ({devs})").format(
                            n=len(by_color["red"]),
                            devs=_format_device_list(by_color["red"]),
                        )
                    )
                if by_color.get("yellow"):
                    lines.append(
                        _("Предупреждение: {n} ({devs})").format(
                            n=len(by_color["yellow"]),
                            devs=_format_device_list(by_color["yellow"]),
                        )
                    )
                if by_color.get("unknown"):
                    lines.append(
                        _("Нет данных SMART: {n} ({hint})").format(
                            n=len(by_color["unknown"]),
                            hint=helper_hint,
                        )
                    )
                if by_color.get("green"):
                    lines.append(_("Норма: {n}").format(n=len(by_color["green"])))
                if by_color.get("nosmart"):
                    lines.append(f"{health_label('NoSmart')}: {len(by_color['nosmart'])}")

                if device_update_times:
                    now_mono = time.monotonic()
                    newest = now_mono - max(device_update_times.values())
                    lines.append(_("Обновлено: {t}").format(t=fmt_age(newest)))
                    stale_devs = [
                        d for d, t in device_update_times.items()
                        if now_mono - t > 3 * app_cfg.interval_seconds
                    ]
                    if stale_devs:
                        lines.append(
                            _("⚠ Устарели данные: {devs}").format(
                                devs=_format_device_list(stale_devs)
                            )
                        )
                if not monitor.isRunning():
                    lines.append(_("⚠ Мониторинг не запущен"))

                tooltip = "\n".join(lines)
                tray.update_status(color, tooltip)
                tray.update_status_menu(devices_list, device_statuses, helper_hint, device_meta)
                # Notify on first transition to red/yellow
                if notifier.status_change_alerts and color in ("red", "yellow") and color != _prev_overall_color[0]:
                    bad_devs = [d for d, c in device_statuses.items() if c == color]
                    for dev in bad_devs:
                        meta = device_meta.get(dev, {})
                        label = meta.get("model") or dev
                        if color == "red":
                            notifier.send_disk_critical(dev, _("{label}: критическое состояние").format(label=label))
                        else:
                            notifier.send_disk_warning(dev, _("требует внимания"), label)
                _prev_overall_color[0] = color
                return

    def on_device_status(dev_path, disk_device):
        if not monitor._is_present(dev_path):  # отключён, пока сигнал шёл из потока
            return
        color = getattr(disk_device, "get_overall_status_color", lambda: "unknown")()
        raw = getattr(disk_device, "get_raw", lambda: None)() or {}
        snap = None
        try:
            snap = DeviceStateStore.snapshot_from_smart_dict(
                dev_path, raw if isinstance(raw, dict) else {}, ts=time.monotonic()
            )
            if snap.health_status == "NoSmart":     # флешка: это не неполадка
                color = "nosmart"
        except Exception as _exc:
            logger.debug("snapshot_from_smart_dict error: %s", _exc)
        device_statuses[dev_path] = color
        if dev_path not in devices_list:  # подключён после запуска
            devices_list.append(dev_path)
        reason = "ok"
        if color == "unknown":
            if isinstance(raw, dict) and raw.get("smart_support_unavailable"):
                reason = "unsupported"
            else:
                reason = "permissions_or_no_data"
        if isinstance(raw, dict):
            model = raw.get("model_name") or raw.get("product") or (snap and snap.model)
            serial = raw.get("serial_number") or (snap and snap.serial)
            if model or serial:
                device_meta[dev_path] = {"model": model or "", "serial": serial or ""}
            _check_cycle_wear_alert(dev_path, raw)
        device_reasons[dev_path] = reason
        device_update_times[dev_path] = time.monotonic()
        recompute_status()
        # Publish into DeviceStateStore for window UI
        if snap is None:
            return
        try:
            store.publish_snapshot(snap)
            if isinstance(raw, dict):
                _apply_persisted_power_profile_async(dev_path, snap)
        except Exception as _exc:
            logger.debug("store.publish_snapshot error: %s", _exc)

    def on_device_unreadable(dev_path):
        """Подключённый диск виден и тогда, когда опрос завершился ошибкой."""
        if not monitor._is_present(dev_path):
            return
        snap = known = store.device(dev_path)
        # прежние показания не затираем
        if not known or known.error_message or known.health_reason == "reading":
            snap = DeviceStateStore.unreadable_snapshot(
                dev_path, ts=time.monotonic())
        device_statuses.setdefault(dev_path, "unknown")
        device_reasons.setdefault(dev_path, "permissions_or_no_data")
        device_meta.setdefault(
            dev_path, {"model": snap.model, "serial": snap.serial})
        if dev_path not in devices_list:
            devices_list.append(dev_path)
        recompute_status()
        if snap is not known:
            store.publish_snapshot(snap)

    def on_devices_list(devs):
        nonlocal devices_list
        devices_list = devs or []
        # Include controller-level fault placeholders for disks that fail before
        # /dev node creation (e.g. repeated IDENTIFY timeout on ATA port).
        try:
            klog = subprocess.run(
                ["journalctl", "-k", "-b", "-n", "400", "--no-pager"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=2,
            ).stdout
            ports = sorted(set(re.findall(r"\b(ata\d+)\.\d+:\s+failed to IDENTIFY\b", klog)))
            for port in ports:
                pseudo_dev = f"controller:{port}"
                if pseudo_dev not in devices_list:
                    devices_list.append(pseudo_dev)
                device_statuses[pseudo_dev] = "black"
                device_reasons[pseudo_dev] = "hardware_fault"
                device_meta.setdefault(pseudo_dev, {})
                resolved = identify_controller_fallback(
                    pseudo_dev,
                    helper_path=helper_path,
                    logger_in=logger,
                )
                model = str(resolved.get("model") or "").strip() or _("Ошибка контроллера")
                serial = str(resolved.get("serial") or "").strip() or port
                device_meta[pseudo_dev]["model"] = model
                device_meta[pseudo_dev]["serial"] = serial
                try:
                    import time as _time
                    store.publish_snapshot(
                        DeviceSnapshot(
                            path=pseudo_dev,
                            model=model,
                            serial=serial,
                            firmware="",
                            capacity_bytes=0,
                            device_type="Unknown",
                            transport="SATA",
                            health_status="ControllerFault",
                            temperature_c=None,
                            power_on_hours=None,
                            smart_attributes=[],
                            smart_enabled=False,
                            last_updated_ts=_time.monotonic(),
                            error_message="failed_to_identify",
                            in_hardware_fallback=True,
                        )
                    )
                except Exception as _exc:
                    logger.debug("store.publish_snapshot controller placeholder error: %s", _exc)
        except Exception as _exc:
            logger.debug("controller placeholder scan failed: %s", _exc)
        tray.update_status_menu(devices_list, device_statuses, _("Проверьте доступ к SMART"), device_meta)
        on_devices(devs)

    monitor.device_updated.connect(on_device_status)
    monitor.device_unreadable.connect(on_device_unreadable)
    monitor.devices_discovered.connect(on_devices_list)

    def _show_new_media(path: str) -> None:
        """Карточка карты — сразу: сбоящий ридер держит опрос до минуты."""
        if _is_media_card(path) and store.device(path) is None:
            snap = DeviceStateStore.unreadable_snapshot(
                path, ts=time.monotonic())
            snap.error_message, snap.health_reason = "", "reading"
            store.publish_snapshot(snap)

    def _probe_discovered_media(devs):
        for dev in devs or []:
            if dev.startswith("/dev/"):
                _show_new_media(dev)
                _media_probe(dev, check_journal=False)

    monitor.devices_discovered.connect(_probe_discovered_media)

    # --- DeviceListener (hotplug + Hardware Fallback Mode) ---
    listener = DeviceListener(poll_interval=2.0)

    # Итерация 2г «Предупреждение о больной карте»: по подключении
    # съёмного носителя узнаём его по метке (media_mark), смотрим историю
    # проверок и журнал ядра → пометка на карточке + уведомление.
    # Чтение меток и журнала — только в CallWorker: они ждут подпроцессы
    # и не должны вешать поток окна.
    _media_workers: list = []           # keep-alive для CallWorker'ов
    _media_probing: set = set()         # устройства с идущей оценкой
    _media_pending: dict = {}           # path -> check_journal: переоценка,
                                        # запрошенная во время идущей —
                                        # запустится по её концу, не роняем
    _media_connect_ts: dict = {}        # path -> когда увидели (начало журнала)
    _media_removed_ts: dict = {}        # path -> когда исчез носитель —
                                        # прошлому поколению срез не отдаём
    _media_alerted: dict = {}           # (path, source) -> mark: уже уведомили.
                                        # Сбрасывают чистая проверка, извле-
                                        # чение и карта с другой меткой
    _media_fault_fp: dict = {}          # path -> {fp, mark, state}: липкое
                                        # «сбояли» ЭТОГО носителя (по поколе-
                                        # нию media_state), пока не сбросит
                                        # чистая проверка или смена носителя
                                        # (строки уходят из хвоста журнала)
    _media_eval_gen: dict = {}          # path -> int: поколение оценки —
                                        # чистая проверка инвалидирует
                                        # оценки, улетевшие до неё

    def _is_media_card(path: str) -> bool:
        """Съёмное устройство с носителем (карта вставлена)."""
        try:
            base = Path("/sys/block") / Path(path).name
            return ((base / "removable").read_text().strip() == "1"
                    and int((base / "size").read_text().strip() or "0") > 0)
        except (OSError, ValueError):
            return False

    def _media_worker_done(res):
        _media_workers[:] = [w for w in _media_workers if w.isRunning()]
        try:
            _media_apply_result(res)
        finally:
            # Запрошенная во время оценки переоценка не теряется:
            # запускаем её на свежей базе (после применённого итога).
            if isinstance(res, dict):
                pend = _media_pending.pop(res.get("path"), None)
                if pend is not None:
                    _media_probe(res["path"], check_journal=pend)

    def _media_apply_result(res):
        if not isinstance(res, dict) or "path" not in res:
            return
        path, note = res["path"], res.get("note")
        # Протухший ответ: оценка стартовала до чистой проверки или на
        # этом месте уже другой носитель — её итог не применяем.
        if res.get("gen") != _media_eval_gen.get(path, 0):
            return
        # Сбоящий ридер меняет diskseq каждые секунды: его предупреждение
        # из журнала годится, пока объём карты прежний.
        live, state = _media_live_state(path), res.get("state")
        if state and state != live and not (
                (note or {}).get("source") == "journal"
                and _same_size(state, live)):
            return
        # Липкая пометка — к тому поколению носителя, что сбояло:
        # замене карты на этом же пути чужое «сбояло» не достаётся.
        if note and note.get("kind") == "warn" \
                and note.get("source") == "journal":
            _media_fault_fp[path] = {
                "fp": note.get("fp") or "x",
                "mark": note.get("mark") or "",
                "state": state or "",
            }
        try:
            store.set_media_note(path, note)
        except Exception as _exc:
            logger.debug("set_media_note error: %s", _exc)
        # На этом месте уже другая карта — о прежней забываем. Пустая метка —
        # не прочиталась, а не другая карта.
        mark = (note or {}).get("mark") or ""
        for k in [k for k, known in _media_alerted.items()
                  if k[0] == path and mark and known and known != mark]:
            del _media_alerted[k]
        if note and note.get("notify"):
            key = (path, note.get("source"))
            # Отпечаток журнала тут не годится: пока ридер сбоит, он новый
            # каждую минуту.
            if key in _media_alerted:
                _media_alerted[key] = _media_alerted[key] or mark
                return
            if not notifier.status_change_alerts:
                return
            # Письма по картам не отправляем — только трей/notify-send.
            # Повторы гасит _media_alerted, поэтому пауза notifier'а не нужна.
            where = " → ".join((_("Сводка"), _("Подробности"),
                                _("Проверить ридер и карту")))
            sent = notifier.send(
                _("DiskManager: {dev} — карта").format(dev=path),
                f"{note['text']}\n{where}",
                key="media_note:{}:{}".format(*key),
                urgency=URGENCY_NORMAL, cooldown_override=0,
                on_click=lambda: open_media_details(path))
            # Помечаем только реально отправленное — отказ
            # не блокирует повторные попытки.
            if sent:
                _media_alerted[key] = mark

    def _same_size(a: str, b: str) -> bool:
        """Два ``<diskseq>-<объём>`` с одним объёмом."""
        return bool(a and b) and a.partition("-")[2] == b.partition("-")[2]

    def _media_live_state(path: str) -> str:
        """<diskseq>-<size> из sysfs — два чтения файла, можно в UI."""
        try:
            from core.media_identity import media_state
            return media_state(path)
        except Exception:
            return ""

    def _media_probe(path: str, *, check_journal: bool = True) -> None:
        """Оценить носитель по метке/журналу в фоне (не в UI-потоке)."""
        if not _is_media_card(path):
            return
        if path in _media_probing:
            # Оценка уже идёт — запрос переоценки не роняем: по её концу
            # _media_worker_done запустит отложенную на свежих данных.
            _media_pending[path] = bool(
                _media_pending.get(path) or check_journal)
            return
        _media_probing.add(path)
        state = _media_live_state(path)
        # Носитель на месте сменился без события удаления — журнал
        # начинаем отсчитывать заново, иначе припишем чужие строки. Липкая
        # пометка и «уже уведомляли» остаются: state меняется и от сбоя
        # ридера, а другую карту выдаст объём или метка (см. work).
        if path not in _media_connect_ts \
                or _media_connect_ts[path][1] != state:
            # Poll-детекция отстаёт от вставки на секунды — ошибки на
            # самом подключении попадают в срез с запасом назад, но не
            # раньше последнего извлечения (это уже было чужое поколение).
            cutoff = max(time.time() - 3.0,
                         _media_removed_ts.get(path, 0.0))
            _media_connect_ts[path] = (cutoff, state)
            _media_eval_gen[path] = _media_eval_gen.get(path, 0) + 1
        since = _media_connect_ts[path][0]
        gen = _media_eval_gen.get(path, 0)

        def work():
            try:
                from core import media_watch
                note = media_watch.evaluate_card(
                    path, history=history_store, since_ts=since,
                    check_journal=check_journal)
                # Старые строки сбоя уходят из хвоста journalctl -n 400 —
                # липкая пометка держится до чистой проверки/смены носителя.
                # Это НАШ кэш, не чтение журнала — применяем и при
                # check_journal=False (переоценка после записи итога).
                ent = _media_fault_fp.get(path)
                if ent and ent.get("state") != state:
                    now = media_watch._mark_reader(path)
                    if not _same_size(ent.get("state"), state) or (
                            now and ent.get("mark") and now != ent["mark"]):
                        ent = None
                if ent and (note is None or note.get("kind") == "unchecked"):
                    note = media_watch.journal_warn_note(
                        mark=ent.get("mark") or "",
                        fp=ent.get("fp") or "x")
            except Exception as _exc:
                logger.debug("media evaluate failed for %s: %s", path, _exc)
                note = None
            _media_probing.discard(path)
            return {"path": path, "state": state, "gen": gen,
                    "note": note}

        from core.maintenance_manager import CallWorker
        w = CallWorker(work, parent=None)
        w.done.connect(_media_worker_done)
        _media_workers.append(w)
        w.start()

    def _media_journal_tick():
        """Периодический просмотр журнала по картам (сбросы USB и т.п.)."""
        for path in list(store.device_paths()):
            if _is_media_card(path):
                _media_probe(path)

    _media_timer = QTimer()
    _media_timer.timeout.connect(_media_journal_tick)
    _media_timer.start(60_000)

    # Чистая проверка той же карты снимает пометку — переоцениваем
    # носитель, когда завершилась любая проверка.
    try:
        from core import check_recorder as _check_rec
        def _after_check(path, kind, result, mark, metrics):
            # Только квалифицированная чистая проверка ЭТОЙ карты снимает
            # липкое «сбояли» и сдвигает журнальный срез вперёд — иначе
            # те же старые строки вернут предупреждение на след. тике.
            try:
                from core import media_watch
                if media_watch.health_outcome(kind, result, metrics) \
                        == "passed":
                    ent = _media_fault_fp.get(path)
                    # Чистая проверка снимает сбои только СВОЕЙ карты:
                    # метки не сравнимы (не сняты) — доверяем media_state,
                    # который record_check уже сверил с живым sysfs.
                    same_media = ent is None or not ent.get("mark") \
                        or not mark or mark == ent["mark"]
                    if same_media:
                        _media_fault_fp.pop(path, None)
                        _media_connect_ts[path] = (
                            time.time(), _media_live_state(path))
                        _media_eval_gen[path] = \
                            _media_eval_gen.get(path, 0) + 1
                        # Сбой после чистой проверки — новое уведомление.
                        for k in [k for k in _media_alerted if k[0] == path]:
                            del _media_alerted[k]
            except Exception:
                pass
            _media_probe(path, check_journal=False)
        _check_rec.add_recorded_listener(_after_check)
    except Exception as _exc:
        logger.debug("check_recorder listener error: %s", _exc)

    def on_device_added(dev_path: str):
        logger.info("Hotplug: устройство подключено: %s", dev_path)
        # Re-discover so SmartMonitor picks up the new device on next cycle
        monitor.set_devices(monitor._discover_devices())
        monitor.request_refresh()  # иначе диск появится лишь через interval_seconds
        _show_new_media(dev_path)
        _media_probe(dev_path)

    def on_device_removed(dev_path: str):
        logger.info("Hotplug: устройство отключено: %s", dev_path)
        device_statuses.pop(dev_path, None)
        device_reasons.pop(dev_path, None)
        device_meta.pop(dev_path, None)
        device_update_times.pop(dev_path, None)
        # Пометка и «уже уведомляли» живут ровно одно подключение; время
        # извлечения — нижняя граница среза следующего носителя.
        _media_removed_ts[dev_path] = time.time()
        _media_connect_ts.pop(dev_path, None)
        _media_fault_fp.pop(dev_path, None)
        _media_eval_gen[dev_path] = _media_eval_gen.get(dev_path, 0) + 1
        for k in [k for k in _media_alerted if k[0] == dev_path]:
            del _media_alerted[k]
        if dev_path in devices_list:
            devices_list.remove(dev_path)
        # Publish removal into DeviceStateStore: сигнал device_removed
        # инвалидирует токены активных проверок (W5.3) — заместитель на
        # том же /dev-пути не унаследует блокировку и результат.
        try:
            store.remove_device(dev_path)
        except Exception as _exc:
            logger.debug("store.remove_device error: %s", _exc)
        recompute_status()

    def on_hardware_fault(report: dict):
        dev = report.get("device", "?")
        summary = report.get("summary", "")
        logger.warning("Аппаратный сбой %s: %s", dev, summary)
        # Controller/channel faults are shown as black status in tray menu.
        # Grey (unknown) is reserved for permissions/no SMART-data scenarios.
        device_statuses[dev] = "black"
        device_reasons[dev] = "hardware_fault"
        # Ensure a faulting device is visible in tray "Состояние" submenu
        # even if it was not present in the latest SmartMonitor discovery list.
        if dev and dev != "?" and dev not in devices_list:
            devices_list.append(dev)
        recompute_status()
        if notifier.controller_error_alerts:
            notifier.send_hardware_fault(report)
        # Auto-open diagnostics window on critical hardware fault (if enabled)
        if app_cfg.open_window_on_critical:
            try:
                open_diag_window(device_path=dev if dev != "?" else None)
            except Exception as _exc:
                logger.debug("Auto-open window on fault failed: %s", _exc)

    def on_listener_error(msg: str):
        logger.warning("DeviceListener: %s", msg)

    listener.device_added.connect(on_device_added)
    listener.device_removed.connect(on_device_removed)
    listener.hardware_fault_detected.connect(on_hardware_fault)
    listener.listener_error.connect(on_listener_error)

    # Wire SmartMonitor error -> Hardware Fallback Mode
    def on_smart_error_with_fallback(msg: str):
        on_error(msg)
        # If error looks like a timeout or D-state, trigger hardware diagnostics
        if any(k in msg.lower() for k in ("timeout", "d-state", "cooldown", "blocked")):
            dev = None
            for part in msg.split():
                if part.startswith("/dev/"):
                    dev = part
                    break
            if dev:
                logger.info("Триггер Hardware Fallback Mode для %s", dev)
                listener.trigger_hardware_fallback(dev)

    monitor.error_occurred.disconnect(on_error)
    monitor.error_occurred.connect(on_smart_error_with_fallback)

    fallback_window = [None]  # mutable ref for startup fallback mode

    def open_app_window():
        """Open/focus app window on Diagnostics tab while keeping tray active."""
        logger.info("Открытие окна приложения из трея")
        try:
            from ui.main_window import SEC_SUMMARY
            open_diag_window(section=SEC_SUMMARY)
        except Exception:
            open_diag_window()

    tray.set_switch_mode_callback(open_app_window)
    tray.set_mount_guard_callback(warn_if_mounted)

    def toggle_op_mode():
        new_mode = op_mode_mgr.toggle()
        label = _("Ручной") if new_mode is OpMode.MANUAL else _("Авто")
        logger.info("Режим операций переключён: %s", new_mode.value)
        tray.update_op_mode_indicator(new_mode)
        notifier.send(
            _("Режим операций: {label}").format(label=label),
            _("ДискМенеджер переключён в {label}-режим").format(label=label),
        )

    tray.set_op_mode_toggle_callback(toggle_op_mode)
    tray.update_op_mode_indicator(op_mode_mgr.mode)

    from ui.ai_permit_dialog import AiAccessWatcher
    _ai_watcher = AiAccessWatcher(notifier.send)  # живёт до конца main()

    monitor.start_monitoring()
    listener.start_listening()

    def _shutdown():
        # иконка уходит сразу — дальше потоки могут останавливаться секунды
        tray.hide()
        _arm_exit_watchdog()   # если остановка зависнет — os._exit + kill детей
        monitor.stop_monitoring()
        listener.stop_listening()
        # Stop telemetry monitor
        stop_global_monitor()
        # Close history store
        history_store.close()
        
        # --- TODO 13.10 integration: Shutdown new subsystems ---
        try:
            # Stop scalability pipeline
            pipeline = get_global_pipeline()
            if pipeline:
                pipeline.stop()
                logger.info("Stopped ScalabilityPipeline")
            
            # Clear prober cache
            prober = get_global_prober()
            if prober:
                prober.clear_cache()
                logger.info("Cleared SmartProber cache")
            
            logger.info("Shutdown TODO 13.10 subsystems completed")
        except Exception as e:
            logger.exception("Failed to shutdown TODO 13.10 subsystems: %s", e)
        
        # Persist last selected device
        if app_cfg.remember_last_device and _diag_window[0] is not None:
            last = getattr(_diag_window[0], "_current_device", None) or ""
            if last != app_cfg.last_device:
                app_cfg.set("ui", "last_device", last)
                try:
                    app_cfg.save()
                except Exception as _exc:
                    logger.debug("Failed to persist last_device: %s", _exc)
        # watchdog НЕ снимаем: interpreter shutdown может ждать зависших
        # QThread-воркеров (stop_monitoring игнорирует свой таймаут) — пусть
        # сторож дожмёт os._exit. При нормальном выходе daemon-таймер просто
        # умрёт вместе с процессом, не успев сработать.

    # Periodic status recompute: keeps the tray tooltip honest about data
    # freshness and surfaces "monitor not running" even when no SMART
    # update signals arrive.
    _freshness_timer = QTimer()
    _freshness_timer.timeout.connect(recompute_status)
    _freshness_timer.start(60_000)

    # Determine startup mode
    if ui_mode == "window":
        logger.info("Запуск в оконном режиме (ui.mode=window)")
        fallback_window[0] = DiskStatusWindow(logger, tray_unavailable=False)
        if not app_cfg.start_minimized:
            fallback_window[0].show()
        exit_code = app.exec()
        _shutdown()
        sys.exit(exit_code)

    if autostart_launch:
        tray_available = _wait_for_system_tray()
        if not tray_available:
            logger.warning("Системный трей не появился за отведённое время")
    else:
        tray_available = QSystemTrayIcon.isSystemTrayAvailable()
    if ui_mode == "tray" and not tray_available:
        logger.error("Системный трей недоступен, ui.mode=tray — выход")
        _crit_q(
            None,
            _("DiskManager"),
            _("Системный трей недоступен.\nИзмените ui.mode на auto или window в config.ini"),
        )
        _shutdown()
        sys.exit(1)

    if tray.setup_ui(quiet=autostart_launch):
        logger.info("DiskManager запущен в системном трее (ui.mode=%s)", ui_mode)
        print(_("DiskManager запущен в системном трее"))
        print(_("Правый клик по иконке для меню"))
        # window_mode=window-first: open diagnostics window immediately at startup
        # window_mode=hybrid: same as window-first (tray + window visible together)
        _wmode = app_cfg.window_mode
        if ((_wmode in ("window-first", "hybrid")
                and not app_cfg.start_minimized)
                or open_window_requested):
            logger.info("window_mode=%s open_window=%s: открываем окно при старте",
                        _wmode, open_window_requested)
            open_diag_window()
        exit_code = app.exec()
        _shutdown()
        sys.exit(exit_code)

    # Fallback: системный трей недоступен — показываем окно
    logger.warning("Переход в оконный fallback режим (трей недоступен)")
    # hybrid: if tray unavailable, show standalone window (same as window mode)
    if app_cfg.window_mode == "hybrid":
        logger.info("window_mode=hybrid: трей недоступен, показываем окно")
    fallback_window[0] = DiskStatusWindow(logger, tray_unavailable=True)
    fallback_window[0].show()
    exit_code = app.exec()
    _shutdown()
    sys.exit(exit_code)


if __name__ == "__main__":
    # GUI entrypoint — imports PyQt6 at module level.
    # For headless MCP mode use: python3 diskmanager-mcp
    main()
