"""F10: маршрут карточки «Сводки» → экран полной проверки.

- CTA monitor/monitor_closely открывает FullCheckView в слоте «Сводки»;
- runner/timer принадлежат MainWindow (runner_host);
- при идущей проверке другого диска — сообщение и экран текущей;
- closeEvent при RUNNING — вопрос «в трей / остановить / отмена».
"""

from __future__ import annotations

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:  # pragma: no cover - PyQt6 not installed
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    from ui import main_window as mw

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _snap(path: str = "/dev/sda", status: str = "Good", **kw):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path,
        model="TEST_DISK_" + path.rsplit("/", 1)[-1].upper(),
        health_status=status,
        capacity_bytes=256_000_000_000,
        device_type="SSD",
        transport="SATA",
        temperature_c=33.0,
        last_updated_ts=time.monotonic() - 60.0,
        **kw,
    )


def _make_window(*paths: str):
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow

    store = DeviceStateStore()
    for p in paths:
        store._devices[p] = _snap(p)
    win = DiskDiagnosticsCenterWindow(store)
    return win


class _RunnerStub:
    """Минимальный runner: state + ctx.device + states + stop()."""

    def __init__(self, device="/dev/sdb", state=None):
        from core.full_check import RunState

        self.state = state or RunState.RUNNING
        self.ctx = type("Ctx", (), {"device": device, "snap": None})()
        self.states: dict = {}
        self.on_changed = None
        self.stopped = False

    def stop(self):
        self.stopped = True
        from core.full_check import RunState

        self.state = RunState.STOPPED


def test_monitor_action_opens_full_check_view():
    """CTA monitor → FullCheckView в слоте сводки с нужным диском."""
    from ui.main_window import SEC_SUMMARY
    from ui.views.full_check_view import FullCheckView

    win = _make_window("/dev/sda")
    try:
        view = win._views[SEC_SUMMARY]
        view.action_requested.emit("/dev/sda", "monitor")
        QApplication.processEvents()
        # Навигация остаётся на «Сводке», в слоте — FullCheckView
        assert win._nav_list.currentRow() == SEC_SUMMARY
        current = win._stack.widget(SEC_SUMMARY)
        assert isinstance(current, FullCheckView)
        assert current._device == "/dev/sda"
    finally:
        win.close()
        win.deleteLater()


def test_card_check_now_action_opens_full_check_view():
    """Вторичная кнопка карточки (check_now) → FullCheckView."""
    from ui.main_window import SEC_SUMMARY
    from ui.views.full_check_view import FullCheckView

    win = _make_window("/dev/sda")
    try:
        view = win._views[SEC_SUMMARY]
        view.action_requested.emit("/dev/sda", "check_now")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_SUMMARY
        current = win._stack.widget(SEC_SUMMARY)
        assert isinstance(current, FullCheckView)
        assert current._device == "/dev/sda"
    finally:
        win.close()
        win.deleteLater()


@pytest.mark.parametrize("action", ["full_check", "check"])
def test_diagnostics_action_full_check_opens_full_check_view(action):
    """full_check из блока вердикта details/diagnostics → FullCheckView."""
    from ui.main_window import SEC_SUMMARY
    from ui.views.full_check_view import FullCheckView

    win = _make_window("/dev/sda")
    try:
        win._on_diagnostics_action(action, "/dev/sda")
        QApplication.processEvents()
        assert win._nav_list.currentRow() == SEC_SUMMARY
        current = win._stack.widget(SEC_SUMMARY)
        assert isinstance(current, FullCheckView)
        assert current._device == "/dev/sda"
    finally:
        win.close()
        win.deleteLater()


def test_runner_owned_by_main_window():
    """runner_host = MainWindow: раннер переживает уход с экрана."""
    from ui.main_window import SEC_SUMMARY, SEC_BENCHMARK
    from ui.views.full_check_view import FullCheckView

    win = _make_window("/dev/sda")
    try:
        win.open_full_check("/dev/sda")
        QApplication.processEvents()
        view = win._stack.widget(SEC_SUMMARY)
        assert isinstance(view, FullCheckView)
        # View создаёт раннер лениво — через _ensure_runner
        runner = view._ensure_runner()
        assert win.full_check_runner is runner
        # Уход на другой раздел: view скрыт, раннер живёт в окне
        win._nav_list.setCurrentRow(SEC_BENCHMARK)
        QApplication.processEvents()
        assert win.full_check_runner is runner
    finally:
        win.close()
        win.deleteLater()


def test_open_full_check_other_device_while_running(monkeypatch):
    """Идёт проверка /dev/sdb, открывают /dev/sda → предупреждение,
    экран показывает /dev/sdb."""
    from ui.views.full_check_view import FullCheckView
    from ui import main_window as mw

    shown = {}
    monkeypatch.setattr(
        mw, "_warn_q",
        lambda *a, **k: shown.setdefault("called", True))

    win = _make_window("/dev/sda", "/dev/sdb")
    try:
        win.full_check_runner = _RunnerStub("/dev/sdb")
        win.open_full_check("/dev/sda")
        QApplication.processEvents()
        assert shown.get("called")
        view = win._full_check_view
        assert isinstance(view, FullCheckView)
        assert view._device == "/dev/sdb"
    finally:
        # close() вызвал бы closeEvent → диалог при живом раннере
        win.deleteLater()


def test_back_returns_to_summary():
    """«← Назад» возвращает SummaryView в слот."""
    from ui.main_window import SEC_SUMMARY
    from ui.views.full_check_view import FullCheckView
    from ui.views.summary_view import SummaryView

    win = _make_window("/dev/sda")
    try:
        win.open_full_check("/dev/sda")
        QApplication.processEvents()
        view = win._stack.widget(SEC_SUMMARY)
        view.back_requested.emit()
        QApplication.processEvents()
        assert isinstance(win._stack.widget(SEC_SUMMARY), SummaryView)
    finally:
        win.close()
        win.deleteLater()


def _close_event():
    from PyQt6.QtGui import QCloseEvent

    return QCloseEvent()


def _patch_msgbox(monkeypatch, choose_role=None):
    """Подменяет exec/clickedButton: choose_role — ButtonRole кнопки,
    которую «нажали» (None — как будто диалог закрыли крестиком)."""
    from ui import main_window as mw
    from PyQt6.QtWidgets import QMessageBox

    def _exec(self):
        self._chosen = None
        if choose_role is not None:
            for b in self.buttons():
                if self.buttonRole(b) == choose_role:
                    self._chosen = b
                    break
        return 0

    monkeypatch.setattr(mw.QMessageBox, "exec", _exec)
    monkeypatch.setattr(mw.QMessageBox, "clickedButton",
                        lambda self: getattr(self, "_chosen", None))


def test_close_event_running_cancel(monkeypatch):
    """Закрытие при RUNNING: «Отмена» → окно не закрывается."""
    from PyQt6.QtWidgets import QMessageBox

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.RejectRole)

    win = _make_window("/dev/sda")
    try:
        win.full_check_runner = _RunnerStub("/dev/sda")
        ev = _close_event()
        win.closeEvent(ev)
        assert not ev.isAccepted()
    finally:
        win.deleteLater()


def test_close_event_running_stop_and_quit(monkeypatch):
    """«Остановить и выйти» → runner.stop() + окно закрывается."""
    from PyQt6.QtWidgets import QMessageBox

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.DestructiveRole)

    win = _make_window("/dev/sda")
    try:
        runner = _RunnerStub("/dev/sda")
        win.full_check_runner = runner
        ev = _close_event()
        win.closeEvent(ev)
        assert runner.stopped
        assert ev.isAccepted()
    finally:
        win.deleteLater()


def test_close_event_running_minimize_to_tray(monkeypatch):
    """«Свернуть в трей» → окно прячется, раннер жив."""
    from PyQt6.QtWidgets import QMessageBox, QSystemTrayIcon
    from ui import main_window as mw

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.AcceptRole)
    monkeypatch.setattr(
        QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(mw.QMainWindow, "hide", lambda self: None)

    win = _make_window("/dev/sda")
    try:
        runner = _RunnerStub("/dev/sda")
        win.full_check_runner = runner
        ev = _close_event()
        win.closeEvent(ev)
        assert not ev.isAccepted()
        assert not runner.stopped
    finally:
        win.deleteLater()


def test_close_event_idle_cancel(monkeypatch):
    """Без активного раннера: крестик → диалог выхода, «Отмена» — живём."""
    from PyQt6.QtWidgets import QMessageBox

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.RejectRole)

    win = _make_window("/dev/sda")
    try:
        ev = _close_event()
        win.closeEvent(ev)
        assert not ev.isAccepted()
    finally:
        win.deleteLater()


def test_close_event_idle_quit(monkeypatch):
    """Крестик → «Выйти» (DestructiveRole): событие принято, окно закрыто."""
    from PyQt6.QtWidgets import QMessageBox

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.DestructiveRole)

    win = _make_window("/dev/sda")
    try:
        ev = _close_event()
        win.closeEvent(ev)
        assert ev.isAccepted()
    finally:
        win.deleteLater()


def test_close_event_idle_to_tray(monkeypatch):
    """Крестик → «Свернуть в трей» (AcceptRole): окно прячется."""
    from PyQt6.QtWidgets import QMessageBox, QSystemTrayIcon
    from ui import main_window as mw

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.AcceptRole)
    monkeypatch.setattr(
        QSystemTrayIcon, "isSystemTrayAvailable", staticmethod(lambda: True))
    monkeypatch.setattr(mw.QMainWindow, "hide", lambda self: None)

    win = _make_window("/dev/sda")
    try:
        # minimize_to_tray включён — иначе ветка «в трей» не предлагается.
        monkeypatch.setattr(win, "_minimize_to_tray_enabled", lambda: True)
        ev = _close_event()
        win.closeEvent(ev)
        assert not ev.isAccepted()
    finally:
        win.deleteLater()


def test_hide_to_tray_clears_minimized_state():
    """Сворачивание → трей: hide + сброс флага Minimized,
    иначе show() из трея вернёт окно на панель задач."""
    from PyQt6.QtCore import Qt

    win = _make_window("/dev/sda")
    try:
        win.showMinimized()
        assert win.isMinimized()
        win._hide_to_tray()
        assert win.isHidden()
        assert not (win.windowState() & Qt.WindowState.WindowMinimized)
    finally:
        win.deleteLater()

def test_full_check_slot_counts_as_disk_context():
    """Слот «Сводки» с FullCheckView — диск-контекст: селектор виден (ревью #6)."""
    win = _make_window("/dev/sda")
    try:
        win.open_full_check("/dev/sda")
        assert win._in_disk_context() is True
    finally:
        win.close()


def test_close_event_paused_keeps_unfinished_check(monkeypatch):
    """PAUSED: место сохранено — busy-диалог не нужен, но общий диалог
    выхода показывается; «Отмена» → окно живо, runner не тронут."""
    from core.full_check import RunState
    from PyQt6.QtWidgets import QMessageBox

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.RejectRole)
    win = _make_window("/dev/sda")
    try:
        runner = _RunnerStub("/dev/sda", state=RunState.PAUSED)
        runner.ctx.serial = "SN1"
        win.full_check_runner = runner
        ev = _close_event()
        win.closeEvent(ev)
        assert not runner.stopped
        assert not ev.isAccepted()
    finally:
        win.deleteLater()


def test_steps_use_configured_helper(monkeypatch):
    """Helper из config.ini доходит до поверхности и самотестов."""
    from types import SimpleNamespace

    from core import full_check_steps as steps

    seen = []
    for name in ("selftest_via_helper", "selftest_status_via_helper",
                 "selftest_abort_via_helper"):
        monkeypatch.setattr(
            steps, name,
            lambda *a, helper_path=None, **k: seen.append(helper_path) or {})
    win = _make_window("/dev/sda")
    try:
        win._helper_path = "/opt/custom/helper.py"
        win.open_full_check("/dev/sda")
        assert (win._full_check_view.surface_panel._helper_path
                == "/opt/custom/helper.py")
        win._full_check_view._ensure_runner()
        for key in ("selftest_short", "selftest_long"):
            step = win._full_check_view._step_objs[key]
            step._start_test("/dev/sda", step.kind)
            step._status("/dev/sda")
            step._abort("/dev/sda")
        assert seen == ["/opt/custom/helper.py"] * 6
    finally:
        win.close()
        win.deleteLater()


def test_tray_exit_stops_full_check(monkeypatch):
    """«Выход» в трее предупреждает о проверке и останавливает её на диске."""
    import main
    from ui.widgets import message_box

    win = _make_window("/dev/sda")
    try:
        runner = _RunnerStub("/dev/sda")
        win.full_check_runner = runner
        seen = []
        monkeypatch.setattr(main.QApplication, "topLevelWidgets",
                            staticmethod(lambda: [win]))
        answer = {"v": "cancel"}
        monkeypatch.setattr(
            message_box, "confirm_exit",
            lambda parent, warning="", **k: seen.append(warning) or answer["v"])
        assert main._confirm_quit() is False and not runner.stopped
        answer["v"] = "quit"
        assert main._confirm_quit() is True and runner.stopped
        assert "Комплексная проверка" in seen[0]
    finally:
        win.deleteLater()


def test_confirm_quit_runs_before_stop_hook(monkeypatch):
    """before_stop вызывается после подтверждения, но до stop_full_check —
    иконка трея уходит сразу, не дожидаясь остановки воркеров."""
    import main
    from ui.widgets import message_box

    win = _make_window("/dev/sda")
    try:
        runner = _RunnerStub("/dev/sda")
        win.full_check_runner = runner
        monkeypatch.setattr(main.QApplication, "topLevelWidgets",
                            staticmethod(lambda: [win]))
        monkeypatch.setattr(message_box, "confirm_exit",
                            lambda parent, warning="", **k: "quit")
        order = []
        monkeypatch.setattr(_RunnerStub, "stop",
                            lambda self: order.append("stop"))
        assert main._confirm_quit(
            before_stop=lambda: order.append("vanish")) is True
        assert order == ["vanish", "stop"]

        # отмена — хук не вызывается
        order.clear()
        monkeypatch.setattr(message_box, "confirm_exit",
                            lambda parent, warning="", **k: "cancel")
        assert main._confirm_quit(
            before_stop=lambda: order.append("vanish")) is False
        assert order == []
    finally:
        win.deleteLater()


def test_hard_exit_waits_for_block_refresh(monkeypatch):
    """Сторож выхода не обрывает запись на диск и возврат разделов."""
    import threading
    import time
    import main
    from ui.widgets import slow_blocks_box

    order = []
    started = threading.Event()
    monkeypatch.setattr(slow_blocks_box, "_run", lambda: (
        started.set(), time.sleep(0.3), order.append("mounted back")))
    monkeypatch.setattr(main, "_kill_own_children", lambda: order.append("kill"))
    monkeypatch.setattr(main.os, "_exit", lambda _code: order.append("exit"))
    refresh = threading.Thread(target=slow_blocks_box._run_to_the_end)
    refresh.start()
    assert started.wait(5)
    main._hard_exit()
    refresh.join()
    assert order == ["mounted back", "kill", "exit"]


def test_stop_and_quit_really_quits(monkeypatch):
    """Последнее окно закрыто, но трей держит программу — нужен quit()."""
    from PyQt6.QtWidgets import QMessageBox
    from ui import main_window as mw

    _patch_msgbox(monkeypatch, QMessageBox.ButtonRole.DestructiveRole)
    quits = []
    monkeypatch.setattr(mw.QCoreApplication, "quit",
                        staticmethod(lambda: quits.append(1)))
    win = _make_window("/dev/sda")
    try:
        win.full_check_runner = _RunnerStub("/dev/sda")
        win.closeEvent(_close_event())
        assert quits
    finally:
        win.deleteLater()
