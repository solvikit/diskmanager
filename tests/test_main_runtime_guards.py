"""Guards for runtime-only regressions in main.py.

Pre-merge checklist rule: every new block added to main.py must have its
imports verified here, especially: time, threading, json, Path, etc.
Add a guard below whenever a new stdlib/core import is used in main.py.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).parent.parent


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _main_src() -> str:
    return (ROOT / "main.py").read_text(encoding="utf-8")


def _uses(src: str, *tokens: str) -> bool:
    return any(t in src for t in tokens)


# ---------------------------------------------------------------------------
# main.py import guards
# ---------------------------------------------------------------------------

def test_main_imports_time_when_time_api_used() -> None:
    """Prevent NameError in runtime callbacks using time.time/strftime.

    Regression context: cycle-wear feedback loop used `time.*` without import,
    causing startup crash after first SMART update.
    """
    src = _main_src()
    if _uses(src, "time.time(", "time.strftime("):
        assert "import time" in src


def test_main_imports_threading_when_used() -> None:
    """Prevent NameError when threading.* is used in main.py callbacks."""
    src = _main_src()
    if _uses(src, "threading."):
        assert "import threading" in src


def test_main_imports_json_when_used() -> None:
    """Prevent NameError when json.* is used in main.py."""
    src = _main_src()
    if _uses(src, "json."):
        assert "import json" in src


def test_main_imports_path_when_used() -> None:
    """Prevent NameError when Path(...) is used in main.py."""
    src = _main_src()
    if _uses(src, "Path("):
        assert ("from pathlib import Path" in src) or ("import pathlib" in src)


# ---------------------------------------------------------------------------
# TODO 9.5 — enrichment module smoke imports
# ---------------------------------------------------------------------------

def test_db_updater_importable() -> None:
    """core.db_updater must be importable (Qt not required at import time)."""
    # We only check the source is syntactically valid and key names exist;
    # Qt widget instantiation requires a QApplication which we skip here.
    src = (ROOT / "core" / "db_updater.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    class_names = {n.name for n in ast.walk(tree) if isinstance(n, ast.ClassDef)}
    assert "DatabaseUpdater" in class_names


# ---------------------------------------------------------------------------
# Static analysis guard — undefined names (ruff F821 equivalent)
# ---------------------------------------------------------------------------

def test_core_enrichment_files_parse_cleanly() -> None:
    """All new TODO 9.5 files must parse without SyntaxError."""
    targets = [
        ROOT / "core" / "db_updater.py",
    ]
    import json as _json
    for path in targets:
        assert path.exists(), f"Missing: {path}"
        if path.suffix == ".py":
            ast.parse(path.read_text(encoding="utf-8"))
        elif path.suffix == ".json":
            _json.loads(path.read_text(encoding="utf-8"))


def test_recovery_active_false_never_opens_window():
    """recovery_active_changed(False) — закрытие сессии — не должно
    открывать окно (open_window_on_recovery реагирует только на True)."""
    from types import SimpleNamespace
    from main import _should_open_window_on_recovery

    cfg_on = SimpleNamespace(open_window_on_recovery=True)
    assert _should_open_window_on_recovery(False, cfg_on) is False
    assert _should_open_window_on_recovery(True, cfg_on) is True
    cfg_off = SimpleNamespace(open_window_on_recovery=False)
    assert _should_open_window_on_recovery(True, cfg_off) is False


def test_hotplug_remove_propagates_to_store():
    """W5.3: прод-обработчик listener.device_removed обязан вызывать
    store.remove_device() — иначе токены активных проверок флешек не
    инвалидируются при физической замене накопителя на том же /dev-пути."""
    src = _main_src()
    start = src.find("def on_device_removed")
    end = src.find("def on_hardware_fault")
    assert start != -1 and end != -1 and end > start, \
        "on_device_removed не найден перед on_hardware_fault"
    body = src[start:end]
    assert "store.remove_device" in body, \
        "hotplug-remove не проксирует удаление в DeviceStateStore"


def test_wait_for_system_tray_immediate(monkeypatch):
    """Трей уже есть — возврат немедленно, без ожидания."""
    import main as m
    monkeypatch.setattr(m.QSystemTrayIcon, "isSystemTrayAvailable",
                        staticmethod(lambda: True))
    assert m._wait_for_system_tray(timeout_s=20.0) is True


def test_wait_for_system_tray_appears_later(monkeypatch):
    """Трей поднимается на третьей проверке — ждём и принимаем."""
    import main as m
    calls = {"n": 0}

    def fake_available():
        calls["n"] += 1
        return calls["n"] >= 3

    monkeypatch.setattr(m.QSystemTrayIcon, "isSystemTrayAvailable",
                        staticmethod(fake_available))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    monkeypatch.setattr(m.QCoreApplication, "processEvents", lambda: None)
    assert m._wait_for_system_tray(timeout_s=20.0) is True
    assert calls["n"] == 3


def test_wait_for_system_tray_timeout(monkeypatch):
    """Трей так и не появился — по deadline возвращаем False, а не висим."""
    import main as m
    monkeypatch.setattr(m.QSystemTrayIcon, "isSystemTrayAvailable",
                        staticmethod(lambda: False))
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    monkeypatch.setattr(m.QCoreApplication, "processEvents", lambda: None)
    # monotonic: прыжки через deadline
    seq = iter([0.0, 0.5, 1.0, 25.0])
    monkeypatch.setattr(m.time, "monotonic", lambda: next(seq))
    assert m._wait_for_system_tray(timeout_s=20.0) is False


def test_autostart_phase_2_not_0():
    """X-KDE-autostart-phase=0 — старт ДО панели (base components only):
    isSystemTrayAvailable() всегда False на ребуте. Трей-приложению
    нужна фаза 2 (после поднятия рабочего стола)."""
    from core.autostart_manager import AutostartManager
    mgr = AutostartManager("/usr/bin/true")
    content = mgr._desktop_content
    assert "X-KDE-autostart-phase=2" in content
    assert "X-KDE-autostart-phase=0" not in content
    # --autostart в Exec: main() различает автозапуск и ручной запуск —
    # ожидание трея и тихий режим включаются только по факту автостарта.
    assert " --autostart" in content


def test_setup_ui_quiet_suppresses_dialog(monkeypatch):
    """Тихий автостарт: модальный диалог о недоступном трее не показываем."""
    import sys
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    import main as m
    monkeypatch.setattr(m.QSystemTrayIcon, "isSystemTrayAvailable",
                        staticmethod(lambda: False))
    shown = []
    tray = m.DiskManagerTray(m.logging.getLogger("t"))
    monkeypatch.setattr(tray, "show_tray_unavailable_message",
                        lambda: shown.append(1))
    assert tray.setup_ui(quiet=True) is False
    assert shown == []
    assert tray.setup_ui(quiet=False) is False
    assert shown == [1]
