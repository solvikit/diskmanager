"""Tests for modules.notifications — Notifier cooldown, delivery chain.

Run: venv/bin/python3 -m pytest tests/test_notifications.py -v
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from unittest.mock import MagicMock, patch, call

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from modules.notifications import (
    Notifier,
    URGENCY_LOW,
    URGENCY_NORMAL,
    URGENCY_CRITICAL,
    _APP_NAME,
)


_app = QApplication.instance() or QApplication(sys.argv)


# ---------------------------------------------------------------------------
# Cooldown logic
# ---------------------------------------------------------------------------

class TestCooldown:
    def test_first_send_always_delivered(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send("Title", "Body")
        assert result is True
        mock_deliver.assert_called_once()

    def test_first_send_delivered_right_after_boot(self):
        """monotonic() начинается с нуля при загрузке — это не «недавно слали»."""
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver") as mock_deliver, \
             patch("modules.notifications.time.monotonic", return_value=10.0):
            assert n.send("Title", "Body") is True
            assert n.send("Title", "Body") is False
        mock_deliver.assert_called_once()

    def test_second_send_within_cooldown_suppressed(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver"):
            n.send("Title", "Body", key="k1")
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send("Title", "Body", key="k1")
        assert result is False
        mock_deliver.assert_not_called()

    def test_different_keys_not_suppressed(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver") as mock_deliver:
            n.send("T", "B", key="k1")
            n.send("T", "B", key="k2")
        assert mock_deliver.call_count == 2

    def test_send_after_cooldown_elapsed_delivered(self):
        n = Notifier(cooldown_seconds=1)
        with patch.object(n, "_deliver"):
            n.send("T", "B", key="k1")
        # Manually backdate the timestamp
        n._last_sent["k1"] -= 2
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send("T", "B", key="k1")
        assert result is True
        mock_deliver.assert_called_once()

    def test_cooldown_override_per_call(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver"):
            n.send("T", "B", key="k1")
        # Override to 0 — should pass immediately
        n._last_sent["k1"] -= 1
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send("T", "B", key="k1", cooldown_override=0)
        assert result is True
        mock_deliver.assert_called_once()

    def test_default_key_is_title(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver"):
            n.send("MyTitle", "Body1")
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send("MyTitle", "Body2")  # same title = same key
        assert result is False
        mock_deliver.assert_not_called()

    def test_reset_cooldown_allows_resend(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver"):
            n.send("T", "B", key="k1")
        n.reset_cooldown("k1")
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send("T", "B", key="k1")
        assert result is True
        mock_deliver.assert_called_once()

    def test_reset_all_cooldowns(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver"):
            n.send("T", "B", key="k1")
            n.send("T", "B", key="k2")
        n.reset_all_cooldowns()
        with patch.object(n, "_deliver") as mock_deliver:
            n.send("T", "B", key="k1")
            n.send("T", "B", key="k2")
        assert mock_deliver.call_count == 2


# ---------------------------------------------------------------------------
# Delivery chain: notify-send
# ---------------------------------------------------------------------------

class TestNotifySend:
    def test_notify_send_called_with_correct_args(self):
        n = Notifier()
        with patch("shutil.which", return_value="/usr/bin/notify-send"), \
             patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            result = n._try_notify_send("Title", "Body", urgency=URGENCY_NORMAL, timeout_ms=5000)
        assert result is True
        cmd = mock_run.call_args[0][0]
        assert "notify-send" in cmd
        assert "Title" in cmd
        assert "Body" in cmd
        assert URGENCY_NORMAL in cmd
        assert "5000" in cmd
        assert _APP_NAME in cmd

    def test_notify_send_not_found_returns_false(self):
        n = Notifier()
        n._has_notify_send = None
        with patch("shutil.which", return_value=None):
            result = n._try_notify_send("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        assert result is False
        assert n._has_notify_send is False

    def test_notify_send_timeout_returns_false(self):
        import subprocess
        n = Notifier()
        n._has_notify_send = True
        with patch("subprocess.run", side_effect=subprocess.TimeoutExpired("notify-send", 5)):
            result = n._try_notify_send("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        assert result is False

    def test_notify_send_includes_icon(self):
        n = Notifier(app_icon="drive-harddisk")
        n._has_notify_send = True
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            n._try_notify_send("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        cmd = mock_run.call_args[0][0]
        assert "--icon" in cmd
        assert "drive-harddisk" in cmd

    def test_notify_send_urgency_critical(self):
        n = Notifier()
        n._has_notify_send = True
        with patch("subprocess.run") as mock_run:
            mock_run.return_value = MagicMock(returncode=0)
            n._try_notify_send("T", "B", urgency=URGENCY_CRITICAL, timeout_ms=5000)
        cmd = mock_run.call_args[0][0]
        assert URGENCY_CRITICAL in cmd


# ---------------------------------------------------------------------------
# Delivery chain: tray fallback
# ---------------------------------------------------------------------------

class TestTrayFallback:
    def test_tray_showmessage_called(self):
        from PyQt6.QtCore import QThread
        from PyQt6.QtWidgets import QSystemTrayIcon, QApplication
        _app = QApplication.instance() or QApplication(sys.argv)

        mock_tray = MagicMock(spec=QSystemTrayIcon)
        # Tray owned by current (GUI) thread -> direct showMessage
        mock_tray.thread.return_value = QThread.currentThread()
        n = Notifier(tray_icon=mock_tray)
        result = n._try_tray_message("Title", "Body", urgency=URGENCY_NORMAL, timeout_ms=5000)
        assert result is True
        mock_tray.showMessage.assert_called_once()
        args = mock_tray.showMessage.call_args[0]
        assert args[0] == "Title"
        assert args[1] == "Body"

    def test_tray_none_returns_false(self):
        n = Notifier(tray_icon=None)
        result = n._try_tray_message("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        assert result is False

    def test_tray_exception_returns_false(self):
        mock_tray = MagicMock()
        mock_tray.showMessage.side_effect = RuntimeError("boom")
        n = Notifier(tray_icon=mock_tray)
        result = n._try_tray_message("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        assert result is False

    def test_thread_check_uses_current_thread_not_self(self):
        """Regression: tray.thread() is not tray.thread() was always False.
        Now uses QThread.currentThread() is not tray.thread().
        When called from the same thread as tray, showMessage is called directly."""
        from PyQt6.QtCore import QThread
        from PyQt6.QtWidgets import QSystemTrayIcon, QApplication
        _app = QApplication.instance() or QApplication(sys.argv)

        mock_tray = MagicMock(spec=QSystemTrayIcon)
        # Simulate tray owned by GUI thread (main thread)
        gui_thread = QThread.currentThread()
        mock_tray.thread.return_value = gui_thread

        n = Notifier(tray_icon=mock_tray)
        # Called from main thread -> same thread -> showMessage directly, no QTimer
        with patch("PyQt6.QtCore.QTimer") as mock_qtimer:
            n._try_tray_message("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        mock_tray.showMessage.assert_called_once()
        mock_qtimer.singleShot.assert_not_called()

    def test_worker_thread_uses_qtimer_singleshot(self):
        """When called from a different thread, QTimer.singleShot is used instead of direct showMessage."""
        from PyQt6.QtCore import QThread
        from PyQt6.QtWidgets import QSystemTrayIcon, QApplication
        _app = QApplication.instance() or QApplication(sys.argv)

        mock_tray = MagicMock(spec=QSystemTrayIcon)
        # Simulate tray owned by a *different* thread object
        fake_gui_thread = MagicMock()
        mock_tray.thread.return_value = fake_gui_thread
        # QThread.currentThread() returns real thread != fake_gui_thread

        n = Notifier(tray_icon=mock_tray)
        with patch("PyQt6.QtCore.QTimer") as mock_qtimer:
            result = n._try_tray_message("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        assert result is True
        mock_qtimer.singleShot.assert_called_once()
        # Direct showMessage must NOT be called from worker thread
        mock_tray.showMessage.assert_not_called()


# ---------------------------------------------------------------------------
# Delivery chain priority: notify-send first, tray second, log last
# ---------------------------------------------------------------------------

class TestDeliveryChain:
    def test_notify_send_used_first(self):
        n = Notifier()
        with patch.object(n, "_try_notify_send", return_value=True) as mock_ns, \
             patch.object(n, "_try_tray_message") as mock_tray:
            n._deliver("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        mock_ns.assert_called_once()
        mock_tray.assert_not_called()

    def test_tray_used_when_notify_send_fails(self):
        n = Notifier()
        with patch.object(n, "_try_notify_send", return_value=False), \
             patch.object(n, "_try_tray_message", return_value=True) as mock_tray:
            n._deliver("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        mock_tray.assert_called_once()

    def test_logger_fallback_when_both_fail(self):
        n = Notifier()
        with patch.object(n, "_try_notify_send", return_value=False), \
             patch.object(n, "_try_tray_message", return_value=False), \
             patch("modules.notifications.logger") as mock_log:
            n._deliver("T", "B", urgency=URGENCY_NORMAL, timeout_ms=5000)
        mock_log.warning.assert_called_once()


# ---------------------------------------------------------------------------
# Convenience methods
# ---------------------------------------------------------------------------

class TestConvenienceMethods:
    def test_send_disk_warning_uses_correct_key(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver"):
            r1 = n.send_disk_warning("/dev/sda", "yellow", "WD Blue")
            r2 = n.send_disk_warning("/dev/sda", "yellow", "WD Blue")
        assert r1 is True
        assert r2 is False  # suppressed by cooldown

    def test_send_disk_critical_short_cooldown(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver"):
            r1 = n.send_disk_critical("/dev/sda", "I/O error")
        assert r1 is True
        # critical has cooldown_override=60, so 300s global cooldown doesn't apply
        n._last_sent[f"disk_critical:/dev/sda"] -= 61
        with patch.object(n, "_deliver") as mock_deliver:
            r2 = n.send_disk_critical("/dev/sda", "I/O error")
        assert r2 is True
        mock_deliver.assert_called_once()

    def test_send_hardware_fault_uses_report(self):
        n = Notifier(cooldown_seconds=0)
        report = {
            "device": "/dev/sda",
            "summary": "Обнаружены аппаратные ошибки",
            "kernel_errors": ["I/O error, dev sda"],
        }
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send_hardware_fault(report)
        assert result is True
        mock_deliver.assert_called_once()
        # urgency should be critical
        _, kwargs = mock_deliver.call_args
        assert kwargs.get("urgency") == URGENCY_CRITICAL

    def test_send_hardware_fault_no_errors_in_report(self):
        n = Notifier(cooldown_seconds=0)
        report = {"device": "/dev/nvme0", "summary": "", "kernel_errors": []}
        with patch.object(n, "_deliver") as mock_deliver:
            result = n.send_hardware_fault(report)
        assert result is True
        mock_deliver.assert_called_once()

    def test_different_devices_independent_cooldowns(self):
        n = Notifier(cooldown_seconds=300)
        with patch.object(n, "_deliver") as mock_deliver:
            n.send_disk_warning("/dev/sda", "yellow")
            n.send_disk_warning("/dev/sdb", "yellow")
        assert mock_deliver.call_count == 2

    def test_set_tray_icon(self):
        n = Notifier()
        mock_tray = MagicMock()
        n.set_tray_icon(mock_tray)
        assert n._tray_icon is mock_tray


def _wait(cond):
    from PyQt6.QtCore import QCoreApplication
    app = QCoreApplication.instance() or QCoreApplication([])
    end = time.monotonic() + 5
    while not cond() and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    return cond()


def _fake_notify_send(tmp_path, monkeypatch, script):
    exe = tmp_path / "notify-send"
    exe.write_text("#!/bin/sh\n" + script)
    exe.chmod(0o755)
    # Заглушки conftest остаются: фоновый поток соседнего теста звал настоящий pkexec.
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


def test_click_opens_only_its_own_notification(tmp_path, monkeypatch):
    _fake_notify_send(tmp_path, monkeypatch,
                      f'echo "$@" > {tmp_path}/args\necho default\n')
    opened, n = [], Notifier(delivery_channel="tray")
    assert n.send("карта", "x", on_click=lambda: opened.append("sdg"))
    assert _wait(lambda: opened and not n._clickable) and opened == ["sdg"]
    assert "--action default=" in (tmp_path / "args").read_text()


def test_closed_notification_opens_nothing(tmp_path, monkeypatch):
    _fake_notify_send(tmp_path, monkeypatch, "exit 0\n")
    opened, n = [], Notifier(delivery_channel="tray")
    n.send("карта", "x", on_click=lambda: opened.append(1))
    assert _wait(lambda: not n._clickable) and opened == []


def test_old_notify_send_falls_back_to_tray(tmp_path, monkeypatch):
    """notify-send не знает --action — то же уведомление покажет трей."""
    _fake_notify_send(tmp_path, monkeypatch, "exit 1\n")
    n = Notifier(delivery_channel="tray")
    with patch.object(n, "_try_tray_message", return_value=True) as tray:
        n.send("карта", "x", on_click=lambda: None)
        assert _wait(lambda: tray.called)
    assert tray.call_args.args == ("карта", "x")


def test_send_reports_failed_delivery():
    n = Notifier(delivery_channel="tray", cooldown_seconds=0)     # трея нет
    assert n.send("t", "b") is False
