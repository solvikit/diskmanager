"""tests/test_components_panel.py — W4.1: simple settings page, components panel, expert dialog.

- Simple settings page must not expose technical widgets (smartctl/helper/MCP/LLM).
- «Применить» is the only default button on the page.
- Poll interval is a fixed-step combo (60/300/900/3600 s); a stored
  non-standard value maps to the nearest step and is preserved until the
  user actually changes the combo.
- ComponentsPanel renders one row per core.components.Component with a
  status icon, «нужно для: …» and «обновляет: …»; missing components get
  an «Установить» button only when an automated install source exists.
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QGroupBox, QLabel,
    QPushButton, QRadioButton,
)

_app = QApplication.instance() or QApplication(sys.argv)

FORBIDDEN = ("smartctl", "helper", "mcp", "llm")


def _make_cfg(**overrides):
    from core.app_config import AppConfig
    cfg = AppConfig(path=Path(tempfile.mkdtemp()) / "config.ini")
    for key, value in overrides.items():
        section, _, k = key.partition(".")
        cfg.set(section, k, value)
    return cfg


def _gate(cfg, enabled: bool):
    from core.expert_mode_gate import ExpertModeGate
    g = ExpertModeGate(cfg)
    if enabled:
        g.set_enabled(True)
    return g


def _view(expert: bool = False, **cfg_overrides):
    from ui.views.settings_view import SettingsView
    cfg = _make_cfg(**cfg_overrides)
    view = SettingsView(app_cfg=cfg, expert_gate=_gate(cfg, expert))
    return view, cfg


def _save(view) -> None:
    with patch("ui.views.settings_view.QMessageBox"), \
         patch.object(view._autostart_manager, "sync_with_config", return_value=True):
        view._save()


def _widget_texts(root, exclude=None):
    """All user-visible texts under *root* (labels, buttons, checkboxes,
    radios, group titles, combo items). *exclude* — subtree to skip
    (e.g. the expert dialog parented to the view)."""
    def skipped(w):
        return exclude is not None and (
            w is exclude or exclude.isAncestorOf(w))
    out = []
    for w in root.findChildren(
            (QLabel, QPushButton, QCheckBox, QRadioButton, QGroupBox)):
        if skipped(w):
            continue
        out.append(w.title() if isinstance(w, QGroupBox) else w.text())
    for c in root.findChildren(QComboBox):
        if skipped(c):
            continue
        out.extend(c.itemText(i) for i in range(c.count()))
    return out


def _comp(cid, title, sections=(), installed=True, required=False,
          updated_by="system", purpose=""):
    from core.components import Component
    return Component(cid, title, purpose, tuple(sections), required,
                     installed, updated_by)


# ---------------------------------------------------------------------------
# Simple page surface
# ---------------------------------------------------------------------------

def test_simple_page_no_jargon_widgets():
    """No widget on the simple page shows smartctl/helper/MCP/LLM."""
    v, _ = _view(expert=False)
    try:
        v.show()
        bad = [t for t in _widget_texts(v, exclude=v._expert_dialog)
               for w in FORBIDDEN if w in t.lower()]
        assert not bad, f"jargon widgets on simple page: {bad}"
    finally:
        v.deleteLater()


def test_apply_is_the_only_default_button():
    from core.i18n import _ as tr
    v, _cfg = _view(expert=False)
    try:
        defaults = [b for b in v.findChildren(QPushButton)
                    if b.isDefault() and not v._expert_dialog.isAncestorOf(b)]
        assert [b.text() for b in defaults] == [tr("Применить")]
    finally:
        v.deleteLater()


def test_simple_page_controls_from_mockup():
    from core.i18n import _ as tr
    v, _cfg = _view(expert=False)
    try:
        texts = _widget_texts(v)
        for want in (tr("Уведомлять, если с диском что-то не так"),
                     tr("Проверять обновления программы"),
                     tr("Для специалистов…"),
                     tr("По умолчанию"),
                     tr("Применить")):
            assert any(want in t for t in texts), f"missing control: {want}"
        radios = [b for b in v.findChildren(QRadioButton)]
        assert len(radios) == 3
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# Interval combo
# ---------------------------------------------------------------------------

def test_interval_combo_has_fixed_steps():
    v, _ = _view()
    try:
        data = [v._interval_combo.itemData(i)
                for i in range(v._interval_combo.count())]
        assert data == [60, 300, 900, 3600]
    finally:
        v.deleteLater()


def test_interval_default_is_five_minutes():
    v, _ = _view()
    try:
        assert v._interval_combo.currentData() == 300
    finally:
        v.deleteLater()


def test_nonstandard_interval_shows_nearest_and_kept_until_edit():
    """Stored 296 s → combo displays nearest (300); Save keeps 296
    until the user actually changes the combo."""
    v, cfg = _view(**{"monitoring.interval_seconds": 296})
    try:
        assert v._interval_combo.currentData() == 300
        _save(v)
        assert cfg.interval_seconds == 296
        v._interval_combo.setCurrentIndex(0)   # user picks «каждую минуту»
        _save(v)
        assert cfg.interval_seconds == 60
    finally:
        v.deleteLater()


def test_roundtrip_reselect_still_writes():
    """User changes combo and re-selects the displayed step — a real
    user edit must write that step, not the original seconds."""
    v, cfg = _view(**{"monitoring.interval_seconds": 296})
    try:
        v._interval_combo.setCurrentIndex(0)
        v._interval_combo.setCurrentIndex(1)   # back to 300 — but dirty now
        _save(v)
        assert cfg.interval_seconds == 300
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# Launch radios
# ---------------------------------------------------------------------------

def test_launch_radio_tray_selected_when_autostart_minimized():
    v, _ = _view(**{"ui.start_with_system": True,
                    "ui.start_minimized": True,
                    "ui.window_mode": "tray-first"})
    try:
        assert v._radio_auto_tray.isChecked()
    finally:
        v.deleteLater()


def test_launch_radio_disabled_when_no_autostart():
    v, _ = _view(**{"ui.start_with_system": False})
    try:
        assert v._radio_no_autostart.isChecked()
    finally:
        v.deleteLater()


def test_launch_radio_window_writes_window_mode():
    v, cfg = _view(**{"ui.start_with_system": True,
                      "ui.start_minimized": True,
                      "ui.window_mode": "tray-first"})
    try:
        v._radio_auto_window.setChecked(True)
        _save(v)
        assert cfg.start_with_system is True
        assert cfg.start_minimized is False
        assert cfg.window_mode == "window-first"
    finally:
        v.deleteLater()


def test_launch_radio_no_autostart_disables_only():
    v, cfg = _view(**{"ui.start_with_system": True,
                      "ui.start_minimized": True,
                      "ui.window_mode": "tray-first"})
    try:
        v._radio_no_autostart.setChecked(True)
        _save(v)
        assert cfg.start_with_system is False
        # other launch keys untouched by «не запускать»
        assert cfg.window_mode == "tray-first"
    finally:
        v.deleteLater()


def test_autostart_checkbox_stays_in_sync():
    """Hidden _start_with_system mirrors cfg (integration tests rely on it)."""
    v, _ = _view(**{"ui.start_with_system": True, "ui.start_minimized": False})
    try:
        assert v._start_with_system.isChecked()
        v._radio_no_autostart.setChecked(True)
        _save(v)
        assert v._start_with_system.isChecked() is False
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# Check for updates checkbox
# ---------------------------------------------------------------------------

def test_check_updates_checkbox_default_on_and_saved():
    v, cfg = _view()
    try:
        assert v._updates_check.isChecked()
        v._updates_check.setChecked(False)
        _save(v)
        assert cfg.getbool("updates", "check_enabled") is False
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# Components panel
# ---------------------------------------------------------------------------

def test_panel_renders_rows_for_each_component():
    from ui.views.components_panel import ComponentsPanel
    comps = [
        _comp("smartctl", "Чтение состояния дисков",
              ("Сводка", "Диагностика"), True, True, "system"),
        _comp("f3write", "Проверка флешек", ("Диагностика",),
              False, False, "system"),
    ]
    p = ComponentsPanel(components=comps, dep_sources={})
    try:
        assert len(p._rows) == 2
        texts = _widget_texts(p)
        assert any("Чтение состояния дисков" in t for t in texts)
        assert any("нужно для" in t and "Сводка" in t for t in texts)
        assert any("обновляет" in t and "система" in t for t in texts)
    finally:
        p.deleteLater()


def test_panel_missing_component_shows_install_button():
    from ui.views.components_panel import ComponentsPanel
    from core.dependency_checker import InstallSource
    comps = [
        _comp("f3write", "Проверка флешек", ("Диагностика",),
              False, False, "system"),
    ]
    src = InstallSource(label="APT", source_type="apt", package="f3")
    p = ComponentsPanel(components=comps, dep_sources={"f3write": src})
    try:
        assert p._rows[0].install_btn is not None
        assert p._rows[0].install_btn.isEnabled()
    finally:
        p.deleteLater()


def test_panel_installed_component_has_no_install_button():
    from ui.views.components_panel import ComponentsPanel
    from core.dependency_checker import InstallSource
    comps = [_comp("smartctl", "Чтение состояния дисков", ("Сводка",),
                   True, True, "system")]
    src = InstallSource(label="APT", source_type="apt", package="smartmontools")
    p = ComponentsPanel(components=comps, dep_sources={"smartctl": src})
    try:
        assert p._rows[0].install_btn is None
    finally:
        p.deleteLater()


def test_panel_missing_without_source_has_no_install_button():
    """setup_script-only sources (helper) are not auto-installable."""
    from ui.views.components_panel import ComponentsPanel
    from core.dependency_checker import InstallSource
    comps = [_comp("diskmanager-helper.py", "Фоновые проверки дисков",
                   ("Диагностика",), False, True, "system")]
    src = InstallSource(label="manual", source_type="setup_script",
                        package="scripts/setup.sh")
    p = ComponentsPanel(components=comps,
                        dep_sources={"diskmanager-helper.py": src})
    try:
        assert p._rows[0].install_btn is None
    finally:
        p.deleteLater()


def test_panel_refresh_rebuilds_rows(monkeypatch):
    from ui.views import components_panel as cp
    built = [
        [_comp("a", "A", (), True, False, "system")],
        [_comp("a", "A", (), True, False, "system"),
         _comp("b", "B", (), True, False, "system")],
    ]
    calls = {"n": 0}
    def fake_build():
        c = built[min(calls["n"], 1)]
        calls["n"] += 1
        return c
    monkeypatch.setattr(cp, "build_components", fake_build)
    p = cp.ComponentsPanel()
    try:
        # Сборка асинхронная (systemctl не должен морозить GUI): ждём
        # build-воркер и обрабатываем done.
        for expected in (1, 2):
            p._build_worker.wait(5000)
            app = QApplication.instance()
            app.processEvents()
            assert len(p._rows) == expected
            if expected == 1:
                p.refresh()
    finally:
        p.deleteLater()


def test_panel_drivedb_row_has_auto_checkbox():
    from ui.views.components_panel import ComponentsPanel
    comps = [_comp("drivedb", "База моделей дисков",
                   ("Сводка", "Диагностика"), True, False, "timer")]
    p = ComponentsPanel(components=comps, dep_sources={})
    try:
        assert p._rows[0].auto_checkbox is not None
    finally:
        p.deleteLater()


# ---------------------------------------------------------------------------
# Expert dialog
# ---------------------------------------------------------------------------

def test_expert_button_opens_dialog():
    v, _ = _view(expert=False)
    try:
        with patch.object(v._expert_dialog, "exec") as m:
            v._btn_expert.click()
        m.assert_called_once()
    finally:
        v.deleteLater()


def test_expert_dialog_holds_moved_groups():
    """Groups listed in W4.1 live in the expert dialog, not the page."""
    v, _ = _view(expert=False)
    try:
        texts = _widget_texts(v._expert_dialog)
        assert any("smartctl" in t.lower() for t in texts)
        tabs = v._expert_dialog._tabs
        tab_names = [tabs.tabText(i) for i in range(tabs.count())]
        assert any("MCP" in t for t in tab_names)
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# W4.1 review fixes
# ---------------------------------------------------------------------------

def test_apply_without_edits_preserves_unusual_config():
    """«Применить» без правок НЕ затирает language=auto, window_mode=hybrid,
    start_minimized — и не показывает ложное окно о перезапуске."""
    v, cfg = _view(**{"ui.language": "auto",
                      "ui.window_mode": "hybrid",
                      "ui.start_minimized": True,
                      "ui.start_with_system": True})
    try:
        with patch("ui.views.settings_view._info_q") as mbox, \
             patch("ui.views.settings_view._warn_q"), \
             patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True):
            v._save()
        assert cfg.language == "auto"
        assert cfg.window_mode == "hybrid"
        assert cfg.start_minimized is True
        assert cfg.start_with_system is True
        msgs = " ".join(str(c) for c in mbox.call_args_list)
        assert "перезапуск" not in msgs
    finally:
        v.deleteLater()


def test_language_change_writes_value_and_restart_note():
    """Смена языка → подтверждение перезапуска → сигнал language_restart_requested."""
    from PyQt6.QtWidgets import QMessageBox
    v, cfg = _view(**{"ui.language": "auto"})
    try:
        idx = next(i for i in range(v._lang_combo.count())
                   if v._lang_combo.itemData(i) == "en")
        v._lang_combo.setCurrentIndex(idx)
        asked = []
        fired = []
        v.language_restart_requested.connect(lambda: fired.append(1))
        with patch("ui.views.settings_view._confirm_q",
                   lambda *a, **kw: (asked.append(a),
                                     QMessageBox.StandardButton.Yes)[1]), \
             patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True):
            v._save()
        assert cfg.language == "en"
        assert asked, "диалог перезапуска не показан"
        assert "ерезапуск" in asked[0][2]
        assert fired == [1]
    finally:
        v.deleteLater()


def test_language_change_declined_keeps_running():
    """«Нет» в диалоге перезапуска — язык записан, перезапуск не просим."""
    from PyQt6.QtWidgets import QMessageBox
    v, cfg = _view(**{"ui.language": "auto"})
    try:
        idx = next(i for i in range(v._lang_combo.count())
                   if v._lang_combo.itemData(i) == "en")
        v._lang_combo.setCurrentIndex(idx)
        fired = []
        v.language_restart_requested.connect(lambda: fired.append(1))
        with patch("ui.views.settings_view._confirm_q",
                   return_value=QMessageBox.StandardButton.No), \
             patch("ui.views.settings_view._info_q") as mbox, \
             patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True):
            v._save()
        assert cfg.language == "en"
        assert fired == []
        msgs = " ".join(str(c) for c in mbox.call_args_list)
        assert "следующем запуске" in msgs
    finally:
        v.deleteLater()


def test_radio_change_still_writes_launch_keys():
    """Грязные радио — пишутся все три ключа (hybrid теряется осознанно)."""
    v, cfg = _view(**{"ui.window_mode": "hybrid",
                      "ui.start_minimized": False,
                      "ui.start_with_system": True})
    try:
        v._radio_no_autostart.setChecked(True)
        _save(v)
        assert cfg.start_with_system is False
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------

class _Emitter:
    """Минимальный pyqtSignal-заменитель для FakeWorker."""
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for s in self._slots:
            s(*args)


class _FakeWorker:
    """Синхронный CallWorker-заменитель: fn() выполняется в start()."""
    def __init__(self, fn, parent=None):
        self._fn = fn
        self.parent_arg = parent   # панель должна создавать воркеры без parent
        self.done = _Emitter()
        self.finished = _Emitter()

    def start(self):
        self.done.emit(self._fn())
        self.finished.emit()

    def isRunning(self):
        return False

    def requestInterruption(self):
        pass

    def disconnect(self):
        self.done._slots.clear()
        self.finished._slots.clear()

    def deleteLater(self):
        pass

    def setParent(self, _p):
        pass


class _PendingWorker(_FakeWorker):
    """CallWorker-заменитель: start() НЕ выполняет fn() — поток «висит»,
    завершение вручную через complete(). Для тестов гонок."""
    def __init__(self, fn, parent=None):
        super().__init__(fn, parent=parent)
        self._running = False
        self.interruption_requested = False
        self.terminated = False
        self.deleted = False
        self.reparented = "unset"

    def start(self):
        self._running = True

    def isRunning(self):
        return self._running

    def requestInterruption(self):
        self.interruption_requested = True

    def terminate(self):
        self.terminated = True  # панель НЕ должна вызывать terminate()

    def deleteLater(self):
        self.deleted = True

    def setParent(self, p):
        self.reparented = p

    def complete(self):
        """Завершить поток: fn() → done → finished (порядок как в QThread)."""
        self._running = False
        self.done.emit(self._fn())
        self.finished.emit()


def _panel_with_drivedb():
    from ui.views.components_panel import ComponentsPanel
    comps = [_comp("drivedb", "База моделей дисков",
                   ("Сводка", "Диагностика"), True, False, "timer")]
    return ComponentsPanel(components=comps, dep_sources={},
                           timer_active_fn=lambda: False)


def test_drivedb_toggle_runs_in_worker(monkeypatch):
    """Toggle таймера — через CallWorker: слот не вызывает pkexec синхронно."""
    p = _panel_with_drivedb()
    try:
        import core.maintenance_manager as mm
        import core.privileged_helper as ph
        monkeypatch.setattr(mm, "CallWorker", _FakeWorker)
        monkeypatch.setattr(ph, "_resolve_helper_path",
                            lambda hp: Path(__file__))
        calls = []
        monkeypatch.setattr(
            ph, "_run_helper_cmd",
            lambda cmd, **kw: calls.append(cmd) or {})
        cb = p._rows[0].auto_checkbox
        cb.setChecked(True)
        assert calls and calls[0][-1] == "drivedb-timer-enable"
        assert cb.isEnabled()          # разблокирован после done
        assert p._drivedb_auto is True
    finally:
        p.deleteLater()


def test_drivedb_toggle_failure_reverts_checkbox(monkeypatch):
    p = _panel_with_drivedb()
    try:
        import core.maintenance_manager as mm
        import core.privileged_helper as ph
        monkeypatch.setattr(mm, "CallWorker", _FakeWorker)
        monkeypatch.setattr(ph, "_resolve_helper_path",
                            lambda hp: Path(__file__))
        monkeypatch.setattr(ph, "_run_helper_cmd",
                            lambda cmd, **kw: {"error": "denied"})
        with patch("ui.views.components_panel.QMessageBox"):
            cb = p._rows[0].auto_checkbox
            cb.setChecked(True)
        assert cb.isChecked() is False  # откат после ошибки
    finally:
        p.deleteLater()


def test_timer_status_worker_updates_checkbox(monkeypatch):
    """_on_timer_status применяет результат без пересборки строк.
    Ответ — кортеж (active, gen): gen едет в payload, не через sender()."""
    p = _panel_with_drivedb()
    try:
        p._on_timer_status((True, p._timer_gen))
        assert p._rows[0].auto_checkbox.isChecked()
        assert p._drivedb_auto is True
    finally:
        p.deleteLater()


def test_timer_status_error_and_stale_result_ignored():
    """Исключение и «устаревшее» поколение ответа не трогают чекбокс."""
    p = _panel_with_drivedb()
    try:
        p._on_timer_status(OSError("boom"))
        assert p._rows[0].auto_checkbox.isChecked() is False
        # stale generation: пришёл ответ от старого запуска — отбрасываем
        p._on_timer_status((True, p._timer_gen - 1))
        assert p._drivedb_auto is False
        assert p._rows[0].auto_checkbox.isChecked() is False
    finally:
        p.deleteLater()


def test_export_profile_writes_json(tmp_path):
    """Regression: `path, _ = QFileDialog...` shadowed _() → UnboundLocalError."""
    import json
    v, cfg = _view()
    try:
        dlg = v._expert_dialog
        target = tmp_path / "profile.json"
        with patch("ui.views.expert_settings_dialog.QFileDialog") as mfd, \
             patch("ui.views.expert_settings_dialog.QMessageBox"):
            mfd.getSaveFileName.return_value = (str(target), "JSON (*.json)")
            dlg._export_profile()
        data = json.loads(target.read_text(encoding="utf-8"))
        assert "ui" in data and "monitoring" in data
    finally:
        v.deleteLater()


def test_import_profile_refreshes_simple_page(tmp_path):
    """Импорт в диалоге меняет ui.* → простая страница перечитывается."""
    import json
    v, cfg = _view(**{"ui.language": "ru", "ui.start_with_system": False})
    try:
        profile = {"ui": {"language": "en", "start_with_system": True}}
        src = tmp_path / "profile.json"
        src.write_text(json.dumps(profile), encoding="utf-8")
        with patch("ui.views.expert_settings_dialog.QFileDialog") as mfd, \
             patch("ui.views.expert_settings_dialog.QMessageBox"), \
             patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True) as m_sync:
            mfd.getOpenFileName.return_value = (str(src), "JSON (*.json)")
            v._expert_dialog._import_profile()
        assert cfg.language == "en"
        # простая страница перечитана + автозапуск синхронизирован
        assert v._lang_combo.currentData() == "en"
        assert v._start_with_system.isChecked()
        m_sync.assert_called_once_with(True)
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# Round-2 review fixes: worker lifecycle + dirty-field preservation
# ---------------------------------------------------------------------------

def _patch_helper_ok(monkeypatch):
    import core.maintenance_manager as mm
    import core.privileged_helper as ph
    monkeypatch.setattr(mm, "CallWorker", _PendingWorker)
    monkeypatch.setattr(ph, "_resolve_helper_path", lambda hp: Path(__file__))
    monkeypatch.setattr(ph, "_run_helper_cmd", lambda cmd, **kw: {})


def test_refresh_during_toggle_keeps_checkbox_busy(monkeypatch):
    """refresh() во время полёта toggle: новый чекбокс disabled, status-worker
    не запускается параллельно; завершение toggle применяет результат."""
    _patch_helper_ok(monkeypatch)
    p = _panel_with_drivedb()
    try:
        p._status_worker.complete()           # первичный статус → False
        p._rows[0].auto_checkbox.setChecked(True)   # запускает toggle
        tw = p._toggle_worker
        assert tw.isRunning()
        status_before = p._status_worker
        p.refresh()                            # пересборка строк в полёте
        # status-воркер НЕ перезапущен — toggle сам даст истину
        assert p._status_worker is status_before
        new_cb = p._rows[0].auto_checkbox
        assert not new_cb.isEnabled()          # создан заблокированным
        tw.complete()                          # helper вернул {}
        assert new_cb.isEnabled()
        assert new_cb.isChecked()
        assert p._drivedb_auto is True
    finally:
        p.deleteLater()


def test_second_click_does_not_spawn_parallel_pkexec(monkeypatch):
    _patch_helper_ok(monkeypatch)
    p = _panel_with_drivedb()
    try:
        p._status_worker.complete()
        p._rows[0].auto_checkbox.setChecked(True)
        first = p._toggle_worker
        # повторный «клик» программно — guard не должен плодить воркеры
        p._on_drivedb_timer(False)
        assert p._toggle_worker is first
        first.complete()
    finally:
        p.deleteLater()


def test_stop_workers_detaches_status_but_keeps_toggle(monkeypatch):
    """Закрытие при работающих потоках: НЕ terminate; status-воркер
    отвязывается (его done после закрытия не нужен), а toggle-воркер
    остаётся подключённым — его done сбрасывает _toggle_in_flight."""
    import ui.views.components_panel as cp
    _patch_helper_ok(monkeypatch)
    p = _panel_with_drivedb()
    try:
        sw = p._status_worker
        assert sw.isRunning()
        p._rows[0].auto_checkbox.setChecked(True)
        tw = p._toggle_worker
        assert tw.isRunning()
        p._stop_workers()
        # status-воркер: disconnect + interruption + keep-alive до finished
        assert p._status_worker is None
        assert sw.interruption_requested is True
        assert sw.terminated is False          # terminate() запрещён
        assert sw.parent_arg is None           # воркер создан БЕЗ parent
        assert sw in cp._KEEP_ALIVE_WORKERS
        # toggle-воркер: НЕ отвязан — done сбросит _toggle_in_flight
        assert p._toggle_worker is tw
        assert tw.interruption_requested is True
        assert tw.terminated is False
        tw.complete()                          # done доходит → флаг сброшен
        assert p._toggle_in_flight is False
        assert p._drivedb_auto is True         # результат применён
        assert tw not in cp._KEEP_ALIVE_WORKERS
        # завершившийся status-воркер слоты панели не дёргает
        sw.complete()
        assert sw.deleted is True              # finished → deleteLater
        assert sw not in cp._KEEP_ALIVE_WORKERS
    finally:
        p.deleteLater()


def test_close_while_status_pending_is_safe(monkeypatch):
    _patch_helper_ok(monkeypatch)
    p = _panel_with_drivedb()
    try:
        sw = p._status_worker                  # ещё не завершён
        assert sw.isRunning()
        p._stop_workers()
        sw.complete()
        assert p._status_worker is None
    finally:
        p.deleteLater()


# ---------------------------------------------------------------------------

def test_expert_save_does_not_clobber_dirty_simple_fields():
    """Save в expert-диалоге: dirty-поля простой страницы не перечитываются,
    не-dirty — подтягивают свежие значения из cfg."""
    v, cfg = _view(**{"ui.language": "ru", "monitoring.interval_seconds": 300})
    try:
        idx = next(i for i in range(v._lang_combo.count())
                   if v._lang_combo.itemData(i) == "en")
        v._lang_combo.setCurrentIndex(idx)          # dirty правка, не applied
        cfg.set("monitoring", "interval_seconds", 900)  # «сторонняя» правка
        with patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True):
            v._on_expert_saved()
        assert v._lang_combo.currentData() == "en"      # dirty — не тронуто
        assert v._interval_combo.currentData() == 900   # чистое — обновлено
    finally:
        v.deleteLater()


def test_profile_imported_forces_full_reload():
    """profile_imported перезаписывает cfg полностью — dirty-правки
    простой страницы заменяются значениями профиля."""
    v, cfg = _view(**{"ui.language": "en"})
    try:
        idx = next(i for i in range(v._lang_combo.count())
                   if v._lang_combo.itemData(i) == "ru")
        v._lang_combo.setCurrentIndex(idx)          # dirty, ещё не applied
        cfg.set("ui", "language", "en")             # «импорт» записал в cfg
        with patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True):
            v._on_profile_imported()
        assert v._lang_combo.currentData() == "en"  # профиль победил
        assert v._lang_dirty is False
    finally:
        v.deleteLater()


def test_theme_written_only_when_changed():
    """Оформление без правки не перезаписывается и не зовёт рестарт-окно."""
    v, cfg = _view(**{"ui.theme": "dark"})
    try:
        _save(v)
        assert cfg.theme == "dark"
        assert v._theme_dirty is False
    finally:
        v.deleteLater()


def test_dirty_flags_reset_after_save():
    """После Apply dirty-флаги сброшены: повторный save пишет то же, что
    виджет, а expert-save refresh считает поля «чистыми»."""
    v, cfg = _view(**{"ui.language": "ru",
                      "monitoring.interval_seconds": 300})
    try:
        idx = next(i for i in range(v._lang_combo.count())
                   if v._lang_combo.itemData(i) == "en")
        v._lang_combo.setCurrentIndex(idx)
        _save(v)
        assert v._lang_dirty is False
        assert v._interval_dirty is False
        assert v._launch_dirty is False
        assert v._interval_src_secs == 300
        # Поле теперь «чистое» — expert-save refresh подтянет cfg.
        cfg.set("ui", "language", "ru")
        with patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True):
            v._on_expert_saved()
        assert v._lang_combo.currentData() == "ru"
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# Round-3 review fixes: QTimer overload, parentless workers, toggle race,
# settings_saved on import
# ---------------------------------------------------------------------------

def test_install_finished_ok_schedules_refresh_no_typeerror():
    """Регрессия: QTimer.singleShot(600, self, self.refresh) — в PyQt6 такой
    перегрузки НЕТ → TypeError после КАЖДОЙ успешной установки (qFatal в
    слоте). Фикс — QTimer(parent=self) + timeout → self.refresh."""
    from PyQt6.QtCore import QTimer
    p = _panel_with_drivedb()
    try:
        p._on_install_finished(True, "")   # раньше: TypeError
        timers = [t for t in p.findChildren(QTimer)
                  if t.isSingleShot() and t.interval() == 600]
        assert timers, "refresh-таймер после установки не создан"
    finally:
        p.deleteLater()


def test_delete_later_keeps_running_callworker_alive():
    """Реальный CallWorker (не фейк): deleteLater() панели посреди run()
    НЕ убивает QThread ('Destroyed while still running' → abort). Воркер
    без parent и держится в _KEEP_ALIVE_WORKERS до finished."""
    import threading
    import time
    import ui.views.components_panel as cp
    from core.maintenance_manager import CallWorker
    from ui.views.components_panel import ComponentsPanel
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent

    gate = threading.Event()
    comps = [_comp("drivedb", "База моделей дисков",
                   ("Сводка",), True, False, "timer")]
    p = ComponentsPanel(components=comps, dep_sources={},
                        timer_active_fn=lambda: gate.wait(10))
    sw = p._status_worker
    assert isinstance(sw, CallWorker)
    for _ in range(100):                     # дождаться реального старта
        if sw.isRunning():
            break
        time.sleep(0.01)
    assert sw.isRunning()
    assert sw in cp._KEEP_ALIVE_WORKERS      # keep-alive с момента start()

    p.deleteLater()
    # processEvents() НЕ доставляет DeferredDelete — выгоняем явно,
    # иначе тест проверял бы живую панель, а не путь «панель удалена».
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()
    assert sip.isdeleted(p)                  # панель удалена по-настоящему

    # Панель мертва — поток ЖИВ (раньше parent удалял QThread mid-run).
    assert sw.isRunning()
    assert sw in cp._KEEP_ALIVE_WORKERS

    gate.set()                               # fn отпускаем → run() кончается
    deadline = time.time() + 5
    cleaned = False
    while time.time() < deadline:
        QApplication.processEvents()
        try:
            if not sw.isRunning() and sw not in cp._KEEP_ALIVE_WORKERS:
                cleaned = True
                break
        except RuntimeError:
            cleaned = True                   # deleteLater отработал
            break
        time.sleep(0.02)
    assert cleaned, "orphan worker did not finish/cleanup"
    assert sw not in cp._KEEP_ALIVE_WORKERS


def test_toggle_stale_done_warns_but_keeps_state(monkeypatch):
    """Stale-ответ toggle с ошибкой: warning ПОКАЗАН (пользователь видит
    отказ), но busy-флаг/чекбокс/_drivedb_auto не трогаем — иначе поздний
    done старого воркера разблокировал бы чекбокс во время живого нового
    toggle → параллельный pkexec (round-5/6)."""
    import core.maintenance_manager as mm
    import core.privileged_helper as ph
    monkeypatch.setattr(mm, "CallWorker", _PendingWorker)
    monkeypatch.setattr(ph, "_resolve_helper_path", lambda hp: Path(__file__))
    monkeypatch.setattr(ph, "_run_helper_cmd",
                        lambda cmd, **kw: {"error": "denied"})
    p = _panel_with_drivedb()
    try:
        p._status_worker.complete()
        p._rows[0].auto_checkbox.setChecked(True)
        tw = p._toggle_worker
        p._timer_gen += 1      # поколение bumped в окне полёта → done stale
        with patch("ui.views.components_panel._warn_q") as mbox:
            tw.complete()
        mbox.assert_called()             # ошибка видна пользователю
        assert p._toggle_in_flight is True       # busy-флаг не тронут
        assert p._toggle_worker is tw
        assert p._rows[0].auto_checkbox.isEnabled() is False
        assert p._drivedb_auto is False          # состояние не перезаписано
    finally:
        p.deleteLater()


def test_stale_error_done_after_abandon_warns(monkeypatch):
    """Failed toggle → поток завершён → refresh() до доставки done →
    поздний stale done с ошибкой: QMessageBox показан, новый toggle
    не заблокирован, busy-состояние не изменено."""
    import core.maintenance_manager as mm
    import core.privileged_helper as ph
    monkeypatch.setattr(mm, "CallWorker", _PendingWorker)
    monkeypatch.setattr(ph, "_resolve_helper_path", lambda hp: Path(__file__))
    monkeypatch.setattr(ph, "_run_helper_cmd",
                        lambda cmd, **kw: {"error": "denied"})
    p = _panel_with_drivedb()
    try:
        p._status_worker.complete()
        p._rows[0].auto_checkbox.setChecked(True)   # toggle1
        tw = p._toggle_worker
        gen1 = p._timer_gen
        tw.disconnect()                             # done1 «потерян»
        tw.complete()                               # поток завершён без done
        p.refresh()                                 # reconcile → abandoned
        assert p._toggle_in_flight is False
        assert p._toggle_abandoned_gen == gen1
        # Поздний stale done с ошибкой — warning есть, UI не тронут.
        with patch("ui.views.components_panel._warn_q") as mbox:
            p._on_timer_toggle_done(
                {"_checked": True, "_gen": gen1, "error": "denied"})
        mbox.assert_called()
        assert p._toggle_in_flight is False         # busy не изменён
        assert p._drivedb_auto is False
        assert p._rows[0].auto_checkbox.isEnabled()
        # Новый toggle не заблокирован — запускается штатно.
        p._rows[0].auto_checkbox.setChecked(True)
        assert p._toggle_in_flight is True
        assert p._toggle_worker is not None
        with patch("ui.views.components_panel.QMessageBox"):
            p._toggle_worker.complete()
        assert p._toggle_in_flight is False
        import ui.views.components_panel as cp
        cp._KEEP_ALIVE_WORKERS.discard(tw)   # disconnect снял cleanup-связки
    finally:
        p.deleteLater()


def test_toggle_done_exception_unlocks_checkbox(monkeypatch):
    """Вызов helper'а бросил → error в payload: чекбокс разблокируется,
    ошибка показывается, состояние откатывается к _drivedb_auto."""
    import core.maintenance_manager as mm
    import core.privileged_helper as ph
    monkeypatch.setattr(mm, "CallWorker", _PendingWorker)
    monkeypatch.setattr(ph, "_resolve_helper_path", lambda hp: Path(__file__))
    def boom(cmd, **kw):
        raise RuntimeError("pkexec died")
    monkeypatch.setattr(ph, "_run_helper_cmd", boom)
    p = _panel_with_drivedb()
    try:
        p._status_worker.complete()
        p._rows[0].auto_checkbox.setChecked(True)
        tw = p._toggle_worker
        with patch("ui.views.components_panel._warn_q") as mbox:
            tw.complete()
        mbox.assert_called()
        assert p._toggle_in_flight is False
        cb = p._rows[0].auto_checkbox
        assert cb.isEnabled()
        assert cb.isChecked() is False       # откат к _drivedb_auto
    finally:
        p.deleteLater()


def test_import_profile_emits_settings_saved(tmp_path):
    """Импорт профиля эмитит ОБА сигнала: profile_imported (полная
    перезагрузка) и settings_saved (остальные подписчики)."""
    import json
    v, _cfg = _view()
    try:
        dlg = v._expert_dialog
        src = tmp_path / "profile.json"
        src.write_text(json.dumps({"ui": {"language": "ru"}}),
                       encoding="utf-8")
        got = {"saved": 0, "imported": 0}
        dlg.settings_saved.connect(
            lambda: got.__setitem__("saved", got["saved"] + 1))
        dlg.profile_imported.connect(
            lambda: got.__setitem__("imported", got["imported"] + 1))
        with patch("ui.views.expert_settings_dialog.QFileDialog") as mfd, \
             patch("ui.views.expert_settings_dialog.QMessageBox"), \
             patch.object(v._autostart_manager, "sync_with_config",
                          return_value=True):
            mfd.getOpenFileName.return_value = (str(src), "JSON (*.json)")
            dlg._import_profile()
        assert got == {"saved": 1, "imported": 1}
    finally:
        v.deleteLater()


# ---------------------------------------------------------------------------
# Round-4: close() во время toggle не должен навсегда блокировать
# автообновление
# ---------------------------------------------------------------------------

def test_close_during_toggle_done_still_reaches_panel(monkeypatch):
    """close() скрывает, не удаляет: toggle-воркер в _stop_workers НЕ
    отвязывается — его done доходит и сбрасывает _toggle_in_flight.
    После show()+refresh() чекбокс разблокирован, status-воркер запущен."""
    _patch_helper_ok(monkeypatch)
    p = _panel_with_drivedb()
    try:
        p._status_worker.complete()
        p._rows[0].auto_checkbox.setChecked(True)   # toggle в полёте
        tw = p._toggle_worker
        p.close()                                    # hide — панель жива
        tw.complete()                                # helper вернул {}
        assert p._toggle_in_flight is False          # done доставлен
        p.show()
        p.refresh()
        cb = p._rows[0].auto_checkbox
        assert cb.isEnabled()
        assert cb.isChecked()                        # результат применён
        assert p._status_worker is not None
        assert p._status_worker.isRunning()
        p._status_worker.complete()
    finally:
        p.deleteLater()


def test_refresh_recovers_lost_toggle_done(monkeypatch):
    """Страховка: done потерян (воркер отвязан до доставки) — refresh()
    сверяет _toggle_in_flight с isRunning() и разблокирует чекбокс."""
    import ui.views.components_panel as cp
    _patch_helper_ok(monkeypatch)
    p = _panel_with_drivedb()
    try:
        p._status_worker.complete()
        p._rows[0].auto_checkbox.setChecked(True)
        tw = p._toggle_worker
        tw.disconnect()                  # имитация потерянного done
        tw.complete()
        assert p._toggle_in_flight is True   # слот не вызван — флаг висит
        abandoned_gen = p._timer_gen
        p.refresh()
        assert p._toggle_in_flight is False
        assert p._toggle_abandoned_gen == abandoned_gen
        assert p._toggle_worker is None
        assert p._rows[0].auto_checkbox.isEnabled()
        assert p._status_worker is not None
        assert p._status_worker.isRunning()
        p._status_worker.complete()
        cp._KEEP_ALIVE_WORKERS.discard(tw)   # disconnect снял cleanup-связки
    finally:
        p.deleteLater()


def test_stale_done_does_not_unlock_new_toggle_real_threads(monkeypatch):
    """Реальные CallWorker: воркер1 завершён, done1 в очереди → refresh()
    (reconcile срабатывает) → toggle2 жив → processEvents доставляет
    done1 → _toggle_in_flight остаётся True, чекбокс disabled → done2
    сбрасывает флаг. Третьего параллельного pkexec нет."""
    import threading
    import time
    import core.privileged_helper as ph
    from ui.views.components_panel import ComponentsPanel

    gate2 = threading.Event()
    calls = {"n": 0}
    monkeypatch.setattr(ph, "_resolve_helper_path", lambda hp: Path(__file__))

    def fake_helper(cmd, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            gate2.wait(10)               # второй toggle «висит» в helper'е
        return {}
    monkeypatch.setattr(ph, "_run_helper_cmd", fake_helper)

    comps = [_comp("drivedb", "База моделей дисков",
                   ("Сводка",), True, False, "timer")]
    p = ComponentsPanel(components=comps, dep_sources={},
                        timer_active_fn=lambda: False)
    try:
        # toggle1: воркер завершается быстро, done1 остаётся в очереди
        p._rows[0].auto_checkbox.setChecked(True)
        tw1 = p._toggle_worker
        gen1 = p._timer_gen
        for _ in range(500):                     # ждём конца потока,
            if not tw1.isRunning():              # НЕ крутя очередь —
                break                            # done1 ещё не доставлен
            time.sleep(0.01)
        assert not tw1.isRunning()

        # refresh в окне «thread завершён, done в пути» → reconcile
        p.refresh()
        assert p._toggle_in_flight is False      # операция брошена
        assert p._toggle_abandoned_gen == gen1

        # toggle2 — живой воркер, блокируется в helper'е на gate2
        p._rows[0].auto_checkbox.setChecked(True)
        tw2 = p._toggle_worker
        assert p._toggle_in_flight is True
        assert p._rows[0].auto_checkbox.isEnabled() is False

        # доставляем отложенный done1 — НЕ должен сбросить busy toggle2
        QApplication.processEvents()
        assert p._toggle_in_flight is True
        assert p._toggle_worker is tw2
        assert p._rows[0].auto_checkbox.isEnabled() is False

        # завершаем toggle2 → его done штатно разблокирует чекбокс
        gate2.set()
        for _ in range(500):
            if not tw2.isRunning():
                break
            time.sleep(0.01)
        QApplication.processEvents()
        assert p._toggle_in_flight is False
        assert p._rows[0].auto_checkbox.isEnabled()
        assert calls["n"] == 2                   # третьего pkexec нет
    finally:
        gate2.set()
        p.deleteLater()
        QApplication.processEvents()


def test_check_now_button_shows_busy_while_building(monkeypatch):
    """«Проверить сейчас» блокируется и показывает «Проверяю…», пока
    build_components() в полёте — иначе клик выглядел «мёртвым»."""
    import threading
    from ui.views import components_panel as cp
    gate = threading.Event()
    monkeypatch.setattr(
        cp, "build_components",
        lambda: (gate.wait(5),
                 [_comp("a", "A", (), True, False, "system")])[1])
    p = cp.ComponentsPanel()
    try:
        # build-воркер в полёте (init вызвал refresh)
        assert not p._btn_check_now.isEnabled()
        assert p._btn_check_now.text() != "Проверить сейчас"
        assert p._status_label.isVisible() or p._status_label.text()

        gate.set()
        p._build_worker.wait(5000)
        QApplication.processEvents()
        assert p._btn_check_now.isEnabled()
        assert p._btn_check_now.text() == "Проверить сейчас"
    finally:
        gate.set()
        p.deleteLater()
        QApplication.processEvents()


def test_source_map_prefers_verified_deb_over_apt():
    """opensuperclone: в apt нет пакета → «Установить» должен выбирать
    verified_deb (one-click .deb с GitHub + SHA-256), а не apt,
    который гарантированно падает с rc=100."""
    from core.dependency_checker import list_dependencies
    from ui.views.components_panel import _build_source_map
    src_map = _build_source_map()
    dep = next(d for d in list_dependencies() if d.binary == "opensuperclone")
    src = src_map.get(dep.binary)
    assert src is not None
    assert src.source_type == "verified_deb"


def test_source_map_still_prefers_apt_for_regular_packages():
    """Для обычных пакетов без verified_deb выбор остаётся apt."""
    from core.dependency_checker import list_dependencies
    from ui.views.components_panel import _build_source_map
    src_map = _build_source_map()
    dep = next(d for d in list_dependencies() if d.binary == "f3write")
    src = src_map.get(dep.binary)
    assert src is not None
    assert src.source_type == "apt"
    assert src.package == "f3"
