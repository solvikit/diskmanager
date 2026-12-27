"""Regression test: left nav row must map to matching section view index."""

from __future__ import annotations

import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


def test_nav_row_matches_section_index():
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, _get_sections

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(store)
    try:
        sections = _get_sections()
        assert win._nav_list.count() == len(sections)

        for row, (section_idx, _label) in enumerate(sections):
            win._nav_list.setCurrentRow(row)
            QApplication.processEvents()
            assert win._stack.currentIndex() == section_idx, (
                f"row={row} should map to section_idx={section_idx}, "
                f"got stack_index={win._stack.currentIndex()}"
            )
    finally:
        win.close()
        win.deleteLater()


def test_variant1_has_eight_sections_in_order():
    from ui.main_window import _get_sections, SEC_SUMMARY, SEC_HISTORY, \
        SEC_DIAGNOSTICS, SEC_MAINTENANCE, SEC_RECOVERY, SEC_BENCHMARK, \
        SEC_SETTINGS, SEC_HELP

    labels = [label for _idx, label in _get_sections()]
    assert labels == ["Сводка", "История проверок", "Диагностика",
                      "Обслуживание", "Восстановление данных",
                      "Тест скорости", "Настройки", "Справка"]
    assert [i for i, _ in _get_sections()] == [
        SEC_SUMMARY, SEC_HISTORY, SEC_DIAGNOSTICS, SEC_MAINTENANCE,
        SEC_RECOVERY, SEC_BENCHMARK, SEC_SETTINGS, SEC_HELP]


def test_tray_uses_section_constants_not_numbers():
    import re
    from pathlib import Path

    src = Path("main.py").read_text(encoding="utf-8")
    assert not re.search(r"_open_section\(\d+\)", src), "трей должен вызывать _open_section(SEC_...)"
    assert "SEC_REPAIR = 4" not in src


def _snap(path, model="", serial="", capacity=0, health="Good"):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path, model=model, serial=serial,
        capacity_bytes=capacity, health_status=health,
    )


def test_device_selection_reaches_recovery_child_view():
    """Sidebar выбор диска в разделе «Восстановление данных» доходит до
    вложенного SafeCopyView, а не «утекает» в host-оболочку без set_device."""
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_RECOVERY

    store = DeviceStateStore()
    store.publish_snapshot(_snap("/dev/sda", "A", "SNA", capacity=8 << 30))
    store.publish_snapshot(_snap("/dev/sdb", "B", "SNB", capacity=8 << 30))
    win = DiskDiagnosticsCenterWindow(store)
    try:
        win._ensure_view(SEC_RECOVERY)
        win._on_recovery_action("/dev/sda", "safe_copy")
        child = win._recovery_child_view
        assert child is not None and child is win._safe_copy_view
        assert child._current_source == "/dev/sda"

        win._notify_view_device(SEC_RECOVERY, "/dev/sdb")
        assert child._current_source == "/dev/sdb"

        # Активная сессия копирования — устройство операции подменять нельзя.
        win.recovery_active_changed.emit(True)
        win._notify_view_device(SEC_RECOVERY, "/dev/sda")
        assert child._current_source == "/dev/sdb"
    finally:
        win.close()
        win.deleteLater()


def test_hide_recovery_child_clears_child_view_ref():
    """«← назад» возвращает хаб и сбрасывает ссылку на дочерний экран —
    иначе устаревший view продолжил бы получать set_device."""
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow, SEC_RECOVERY

    store = DeviceStateStore()
    store.publish_snapshot(_snap("/dev/sda", "A", "SNA", capacity=8 << 30))
    win = DiskDiagnosticsCenterWindow(store)
    try:
        win._ensure_view(SEC_RECOVERY)
        win._on_recovery_action("/dev/sda", "safe_copy")
        assert win._recovery_child_view is not None
        win._hide_recovery_child()
        assert win._recovery_child is None
        assert win._recovery_child_view is None
    finally:
        win.close()
        win.deleteLater()


class _UpdateTestCfg:
    """Stub AppConfig для проверки updates.* — get/getbool."""

    def __init__(self, enabled: str, url: str):
        self._vals = {
            ("updates", "check_enabled"): enabled,
            ("updates", "manifest_url"): url,
        }

    def get(self, sec, key, default=""):
        return self._vals.get((sec, key), default)

    def getbool(self, sec, key, default=False):
        return default


def test_auto_check_updates_respects_setting(monkeypatch):
    """«Проверять обновления программы» теперь имеет runtime-эффект:
    выкл → воркер не запускается; вкл+manifest_url → разовая проверка."""
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow
    import ui.views.help_view as help_mod

    class _Sig:
        def __init__(self):
            self.slots = []
        def connect(self, fn):
            self.slots.append(fn)

    class _FakeWorker:
        def __init__(self, url, parent=None):
            self.url = url
            self.done = _Sig()
            self.finished = _Sig()
            self.deleteLater = lambda: None
        def start(self):
            pass

    launched = []
    monkeypatch.setattr(
        help_mod, "_UpdateCheckWorker",
        lambda url, parent=None: launched.append(url) or _FakeWorker(url))

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(
        store, app_cfg=_UpdateTestCfg("false", "https://x/m.json"))
    try:
        win._update_worker = None
        win._auto_check_updates()
        assert launched == []          # выключено — не проверяем
        win._update_worker = None
        win._app_cfg = _UpdateTestCfg("true", "https://x/m.json")
        win._auto_check_updates()
        assert launched == ["https://x/m.json"]  # включено — проверяем
        # без manifest_url — тихо пропускаем
        win._update_worker = None
        win._app_cfg = _UpdateTestCfg("true", "")
        win._auto_check_updates()
        assert launched == ["https://x/m.json"]
    finally:
        win.close()
        win.deleteLater()


def test_auto_update_result_shows_statusbar_message(monkeypatch):
    """newer-результат → сообщение в статус-баре; прочие — тихо."""
    from core.device_state_store import DeviceStateStore
    from ui.main_window import DiskDiagnosticsCenterWindow
    from core.update_checker import UpdateResult

    store = DeviceStateStore()
    win = DiskDiagnosticsCenterWindow(
        store, app_cfg=_UpdateTestCfg("true", "https://x/m.json"))
    try:
        win._update_worker = None
        win._on_auto_update_result(UpdateResult(status="current", latest="1.0"))
        assert "новая версия" not in win._status_bar.currentMessage()
        win._on_auto_update_result(
            UpdateResult(status="newer", latest="2.0", url="u"))
        assert "2.0" in win._status_bar.currentMessage()
    finally:
        win.close()
        win.deleteLater()


def test_spawn_update_worker_unparented_and_tracked(monkeypatch):
    """Воркер не привязан к виджету: удерживается реестром до finished —
    уничтожение вью во время fetch не роняет процесс."""
    import threading
    import ui.views.help_view as help_mod

    entered = threading.Event()
    release = threading.Event()

    def _blocked(*a, **k):
        entered.set()
        release.wait(5)
        return object()

    from PyQt6.QtCore import QCoreApplication
    app = QCoreApplication.instance()

    class _View:
        def __init__(self):
            self.results = []
        def on_done(self, r):
            self.results.append(r)

    monkeypatch.setitem(
        __import__("sys").modules,
        "core.update_checker",
        type("M", (), {
            "check_for_update": staticmethod(_blocked),
            "UpdateResult": object,
        }))
    # подменяем именно импорт внутри run(): ставим модуль в sys.modules
    v = _View()
    w = help_mod._spawn_update_worker("https://x/m.json", v.on_done)
    assert w.parent() is None
    assert w in help_mod._ACTIVE_UPDATE_WORKERS
    assert entered.wait(2), "worker не стартовал"
    release.set()
    assert w.wait(3000)
    # finished уже пришёл? — реестр чистится по сигналу через event loop;
    # гарантированно: поток завершён и объект не мёртв
    app.processEvents()
    assert w not in help_mod._ACTIVE_UPDATE_WORKERS
