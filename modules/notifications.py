"""KDE/Desktop notifications for DiskManager.

Delivery chain (first available wins):
  1. notify-send (libnotify) — native KDE/GNOME desktop notifications
  2. QSystemTrayIcon.showMessage — Qt tray balloon (fallback)
  3. logger.warning — silent fallback if no tray available

Features:
  - Per-key cooldown (anti-spam): same notification key won't fire again
    until cooldown_seconds has elapsed.
  - Urgency levels: low / normal / critical  (mapped to notify-send --urgency)
  - Optional app-icon passed to notify-send -i
  - Thread-safe: send() may be called from any thread; Qt tray call is
    marshalled via QMetaObject.invokeMethod if needed.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from typing import Callable, Dict, Optional

from core.i18n import _

logger = logging.getLogger(__name__)

# Urgency constants (notify-send compatible)
URGENCY_LOW = "low"
URGENCY_NORMAL = "normal"
URGENCY_CRITICAL = "critical"

_DEFAULT_COOLDOWN = 300  # seconds
_DEFAULT_TIMEOUT_MS = 8000  # notify-send --expire-time (ms)
_APP_NAME = "DiskManager"
# Freedesktop desktop-entry id (diskmanager.desktop). KDE/Plasma показывает
# его в заголовке уведомления вместо имени процесса («main.py»).
_DESKTOP_ENTRY = "diskmanager"


class Notifier:
    """Sends desktop notifications with per-key cooldown.

    Args:
        cooldown_seconds: minimum interval between two notifications
            with the same key. Default 300 s.
        tray_icon: optional QSystemTrayIcon instance used as fallback.
        app_icon: path or icon name passed to notify-send -i.
        status_change_alerts: enable status-change notifications (default True).
        controller_error_alerts: enable controller fault notifications (default True).
        delivery_channel: "tray" | "notification" | "tray+notification" (default "tray+notification").
    """

    def __init__(
        self,
        cooldown_seconds: int = _DEFAULT_COOLDOWN,
        tray_icon=None,
        app_icon: str = "drive-harddisk",
        status_change_alerts: bool = True,
        controller_error_alerts: bool = True,
        delivery_channel: str = "tray+notification",
    ):
        self._cooldown = cooldown_seconds
        self._tray_icon = tray_icon
        self._app_icon = app_icon
        self._last_sent: Dict[str, float] = {}
        self._has_notify_send: Optional[bool] = None  # lazy check
        self.status_change_alerts = status_change_alerts
        self.controller_error_alerts = controller_error_alerts
        self.delivery_channel = delivery_channel  # "tray" | "notification" | "tray+notification"
        self._clickable: set = set()  # QProcess'ы уведомлений с действием
        self.mail = None  # core.mail_alerts.MailAlerts; письма — только о бедах с диском

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_tray_icon(self, tray_icon) -> None:
        """Attach or replace the QSystemTrayIcon fallback."""
        self._tray_icon = tray_icon

    def send(
        self,
        title: str,
        body: str,
        *,
        key: Optional[str] = None,
        urgency: str = URGENCY_NORMAL,
        cooldown_override: Optional[int] = None,
        timeout_ms: int = _DEFAULT_TIMEOUT_MS,
        on_click: Optional[Callable[[], None]] = None,
    ) -> bool:
        """Send a notification, respecting cooldown.

        Args:
            title: notification title.
            body: notification body text.
            key: deduplication key for cooldown. Defaults to title.
            urgency: "low" | "normal" | "critical".
            cooldown_override: per-call cooldown override in seconds.
            timeout_ms: display duration in ms (notify-send only).
            on_click: действие по нажатию; вызывать из потока окна.

        Returns:
            True if notification was sent, False if suppressed by cooldown
            or no channel delivered it.
        """
        dedup_key = key or title
        cooldown = cooldown_override if cooldown_override is not None else self._cooldown
        now = time.monotonic()

        # -inf, а не 0: monotonic() отсчитывается от загрузки, и с нулём первое
        # уведомление терялось, пока компьютер работает меньше паузы.
        last = self._last_sent.get(dedup_key, float("-inf"))
        if now - last < cooldown:
            logger.debug(
                "Notification suppressed by cooldown (key=%r, remaining=%.0fs)",
                dedup_key,
                cooldown - (now - last),
            )
            return False

        self._last_sent[dedup_key] = now
        return bool(self._deliver(
            title, body, urgency=urgency, timeout_ms=timeout_ms,
            on_click=on_click))

    def send_disk_warning(self, device: str, status: str, detail: str = "") -> bool:
        """Convenience: send a disk health warning notification."""
        title = _("DiskManager: проблема с диском {dev}").format(dev=device)
        body = _("Статус: {status}").format(status=status)
        if detail:
            body += f"\n{detail}"
        if self.mail is not None:
            self.mail.send(f"disk_warning:{device}", title, body)
        return self.send(
            title, body,
            key=f"disk_warning:{device}",
            urgency=URGENCY_NORMAL,
        )

    def send_disk_critical(self, device: str, detail: str = "") -> bool:
        """Convenience: send a critical disk fault notification."""
        title = _("DiskManager: КРИТИЧНО — {dev}").format(dev=device)
        body = detail or _("Обнаружены аппаратные ошибки")
        if self.mail is not None:
            self.mail.send(f"disk_critical:{device}", title, body)
        return self.send(
            title, body,
            key=f"disk_critical:{device}",
            urgency=URGENCY_CRITICAL,
            cooldown_override=60,
        )

    def send_hardware_fault(self, report: dict) -> bool:
        """Send Hardware Fallback Mode fault notification from a report dict."""
        device = report.get("device", "?")
        summary = report.get("summary", _("Аппаратный сбой"))
        kernel_errors = report.get("kernel_errors", [])
        detail = summary
        if kernel_errors:
            detail += "\n" + _("Ошибки ядра: {n}").format(n=len(kernel_errors))
        return self.send_disk_critical(device, detail)

    def reset_cooldown(self, key: str) -> None:
        """Manually reset cooldown for a given key (e.g. after device reconnect)."""
        self._last_sent.pop(key, None)

    def reset_all_cooldowns(self) -> None:
        """Reset all cooldowns."""
        self._last_sent.clear()

    # ------------------------------------------------------------------
    # Internal delivery
    # ------------------------------------------------------------------

    def _deliver(self, title: str, body: str, *, urgency: str, timeout_ms: int,
                 on_click: Optional[Callable[[], None]] = None) -> bool:
        if on_click is not None and self._try_clickable(
                title, body, on_click, urgency=urgency, timeout_ms=timeout_ms):
            return True
        return self._deliver_plain(
            title, body, urgency=urgency, timeout_ms=timeout_ms)

    def _try_clickable(self, title: str, body: str,
                       on_click: Callable[[], None], *, urgency: str,
                       timeout_ms: int) -> bool:
        """notify-send с действием. Трей не годится: Qt не объявляет своё
        уведомление нажимаемым, а messageClicked шлёт и на чужие."""
        if not self._check_notify_send():
            return False
        from PyQt6.QtCore import QProcess

        proc = QProcess()

        def finished(code, status):
            self._clickable.discard(proc)
            # старый notify-send без --action — показать обычным путём
            if code and status == QProcess.ExitStatus.NormalExit:
                self._deliver_plain(
                    title, body, urgency=urgency, timeout_ms=timeout_ms)

        def answered():
            if bytes(proc.readAllStandardOutput()).strip() == b"default":
                on_click()

        proc.readyReadStandardOutput.connect(answered)
        proc.finished.connect(finished)
        cmd = self._notify_send_cmd(
            title, body, urgency=urgency, timeout_ms=timeout_ms)
        proc.start(cmd[0], ["--action", "default=" + _("Подробности"), *cmd[1:]])
        if not proc.waitForStarted(1000):
            return False
        self._clickable.add(proc)       # живёт, пока уведомление на экране
        return True

    def _deliver_plain(self, title: str, body: str, *, urgency: str,
                       timeout_ms: int) -> bool:
        ch = self.delivery_channel
        sent = False
        if ch in ("notification", "tray+notification"):
            sent = self._try_notify_send(title, body, urgency=urgency, timeout_ms=timeout_ms)
        if ch in ("tray", "tray+notification") and not sent:
            sent = self._try_tray_message(title, body, urgency=urgency, timeout_ms=timeout_ms) or sent
        if not sent:
            logger.warning("[notification] %s — %s", title, body)
        return sent

    def _check_notify_send(self) -> bool:
        if self._has_notify_send is None:
            self._has_notify_send = bool(shutil.which("notify-send"))
            if not self._has_notify_send:
                logger.info("notify-send not found, using tray fallback")
        return self._has_notify_send

    @staticmethod
    def _desktop_entry() -> str:
        """desktop-entry id для hint'а: из QApplication, иначе константа."""
        try:
            from PyQt6.QtWidgets import QApplication

            app = QApplication.instance()
            if app is not None and app.desktopFileName():
                return app.desktopFileName()
        except Exception:
            pass
        return _DESKTOP_ENTRY

    def _notify_send_cmd(
        self, title: str, body: str, *, urgency: str, timeout_ms: int
    ) -> list[str]:
        cmd = [
            "notify-send",
            "--app-name", _APP_NAME,
            "--hint", f"string:desktop-entry:{self._desktop_entry()}",
            "--urgency", urgency,
            "--expire-time", str(timeout_ms),
        ]
        if self._app_icon:
            cmd += ["--icon", self._app_icon]
        return [*cmd, title, body]

    def _try_notify_send(
        self, title: str, body: str, *, urgency: str, timeout_ms: int
    ) -> bool:
        if not self._check_notify_send():
            return False
        cmd = self._notify_send_cmd(
            title, body, urgency=urgency, timeout_ms=timeout_ms)
        try:
            subprocess.run(cmd, timeout=5, check=False)
            logger.debug("notify-send: %r / %r", title, body)
            return True
        except FileNotFoundError:
            self._has_notify_send = False
            return False
        except subprocess.TimeoutExpired:
            logger.warning("notify-send timed out")
            return False
        except Exception as exc:
            logger.warning("notify-send error: %s", exc)
            return False

    def _try_tray_message(
        self, title: str, body: str, *, urgency: str, timeout_ms: int
    ) -> bool:
        tray = self._tray_icon
        if tray is None:
            return False
        try:
            from PyQt6.QtWidgets import QSystemTrayIcon
            icon_map = {
                URGENCY_LOW: QSystemTrayIcon.MessageIcon.Information,
                URGENCY_NORMAL: QSystemTrayIcon.MessageIcon.Warning,
                URGENCY_CRITICAL: QSystemTrayIcon.MessageIcon.Critical,
            }
            icon = icon_map.get(urgency, QSystemTrayIcon.MessageIcon.Warning)
            # showMessage must be called from the GUI thread.
            # Compare tray's owning thread with the current thread.
            from PyQt6.QtCore import QThread, QTimer
            if QThread.currentThread() is not tray.thread():
                # Called from a worker thread — marshal to GUI thread via
                # QTimer.singleShot(0) which posts to the event loop of the
                # tray's thread (the GUI thread).
                QTimer.singleShot(
                    0,
                    tray,
                    lambda: tray.showMessage(title, body, icon, timeout_ms),
                )
            else:
                tray.showMessage(title, body, icon, timeout_ms)
            logger.debug("tray.showMessage: %r / %r", title, body)
            return True
        except Exception as exc:
            logger.warning("tray showMessage error: %s", exc)
            return False
