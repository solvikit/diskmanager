"""tests/test_diagnostics_by_type_view.py — экран «Диагностика» по типу диска (W2.3)."""

from __future__ import annotations

import json
import os
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QPushButton

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


# ---------------------------------------------------------------------------
# Fakes / fixtures
# ---------------------------------------------------------------------------

def _caps(kind: str, *, surface_ok: bool = True, via_usb: bool = False):
    from core.device_capabilities import Capability, DeviceCapabilities

    return DeviceCapabilities(
        kind=kind,
        via_usb=via_usb,
        trim=Capability(True),
        power_management=Capability(True),
        surface_scan=Capability(surface_ok, "" if surface_ok else "usb_bridge"),
        remap=Capability(True),
        controller_reset=Capability(True),
    )


class _SyncSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for s in self._slots:
            s(*args)


class _SyncWorker:
    """Замена CallWorker: выполняет fn() синхронно при start()."""

    def __init__(self, fn, parent=None):
        self._fn = fn
        self.done = _SyncSignal()
        self.finished = _SyncSignal()

    def start(self):
        self.done.emit(self._fn())
        self.finished.emit()


class _DeferredWorker:
    """Замена CallWorker: fn() исполняется только при явном run() —

    позволяет моделировать ответы, пришедшие ПОСЛЕ смены устройства."""

    instances: list = []

    def __init__(self, fn, parent=None):
        self._fn = fn
        self.done = _SyncSignal()
        self.finished = _SyncSignal()
        _DeferredWorker.instances.append(self)

    def start(self):
        pass  # ответ «придёт» позже, когда вызовем run()

    def run(self):
        self.done.emit(self._fn())
        self.finished.emit()


def _make_view_deferred(monkeypatch, kind: str, snaps: dict):
    """View с _DeferredWorker и несколькими устройствами в store."""
    import core.device_capabilities as dc
    import ui.views.diagnostics_by_type_view as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    _DeferredWorker.instances = []
    monkeypatch.setattr(dc, "detect", lambda *a, **kw: _caps(kind))
    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    monkeypatch.setattr(mod.QMessageBox, "question",
                        staticmethod(lambda *a, **kw: mod.QMessageBox.StandardButton.Yes))
    store = DeviceStateStore()
    for path, fields in snaps.items():
        store._devices[path] = DeviceSnapshot(path=path, **fields)
    return mod.DiagnosticsByTypeView(store), store


class _ManualModeMgr:
    def is_manual(self):
        return True


class _AutoModeMgr:
    def is_manual(self):
        return False


def _make_view(monkeypatch, kind: str, *, device_type: str = "HDD",
               snap_fields: dict | None = None, patch_msgbox: bool = True,
               op_mode_mgr=None, history_store=None):
    """View с подменёнными device_capabilities.detect и CallWorker."""
    import core.device_capabilities as dc
    import ui.views.diagnostics_by_type_view as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(dc, "detect", lambda *a, **kw: _caps(kind))
    monkeypatch.setattr(mod, "CallWorker", _SyncWorker)
    if patch_msgbox:
        monkeypatch.setattr(
            mod.QMessageBox, "question",
            staticmethod(lambda *a, **kw: mod.QMessageBox.StandardButton.Yes))

    store = DeviceStateStore()
    fields = dict(path="/dev/sda", model="M", serial="S1",
                  capacity_bytes=500_000_000_000, device_type=device_type)
    fields.update(snap_fields or {})
    store._devices["/dev/sda"] = DeviceSnapshot(**fields)

    view = mod.DiagnosticsByTypeView(
        store, helper_path="/tmp/fake-helper",
        op_mode_mgr=_ManualModeMgr() if op_mode_mgr is None else op_mode_mgr,
        history_store=history_store)
    return view, store


# ---------------------------------------------------------------------------
# Раскладка блоков по caps.kind
# ---------------------------------------------------------------------------

def test_hdd_shows_selftest_and_surface(monkeypatch):
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert not view._selftest_group.isHidden()
    assert not view._surface_group.isHidden()
    assert view._wear_group.isHidden()
    assert view._errlog_group.isHidden()
    assert view._fake_group.isHidden()
    view.deleteLater()


@pytest.mark.parametrize("kind", ["ssd", "nvme"])
def test_flash_shows_selftest_wear_errlog(monkeypatch, kind):
    view, _store = _make_view(
        monkeypatch, kind, device_type="NVMe" if kind == "nvme" else "SSD")
    view.set_device("/dev/sda")
    assert not view._selftest_group.isHidden()
    assert not view._wear_group.isHidden()
    assert not view._errlog_group.isHidden()
    assert view._surface_group.isHidden()
    assert view._fake_group.isHidden()
    view.deleteLater()


def test_usb_flash_shows_only_fake_volume_check(monkeypatch):
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    assert not view._fake_group.isHidden()
    assert view._surface_group.isHidden()
    assert view._wear_group.isHidden()
    assert view._selftest_group.isHidden()
    assert view._btn_fake_check.isEnabled()
    texts = [w.text() for w in view._fake_group.findChildren(type(view._unknown_note))]
    assert not any("коро" in t.lower() for t in texts), texts
    view.deleteLater()


# ---------------------------------------------------------------------------
# usb_flash: проверка на поддельный объём (f3write/f3read, W5.3)
# ---------------------------------------------------------------------------

def _patch_fake_run(monkeypatch, result):
    """Подменить вызов core.flash_check в экране."""
    import ui.views.diagnostics_by_type_view as mod
    calls = []

    def _run(device, **kw):
        calls.append(device)
        progress = kw.get("progress")
        if progress:
            progress({"phase": "write", "done": 1, "total": 4})
            progress({"phase": "read", "done": 4, "total": 4})
        return result

    monkeypatch.setattr(mod.flash_check, "run_check_for_device", _run)
    return calls


def test_fake_check_ok_result(monkeypatch):
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    calls = _patch_fake_run(monkeypatch, {
        "ok": True, "fake": False, "ok_h": "948.71 MB",
        "read_speed": "835.91 MB/s"})
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert calls == ["/dev/sda"]
    assert view._fake_status.level() == "ok"
    assert "честн" in view._fake_status_text().lower()
    assert view._btn_fake_check.isEnabled()
    view.deleteLater()


def test_fake_check_fake_detected(monkeypatch):
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    _patch_fake_run(monkeypatch, {
        "ok": True, "fake": True, "lost_sectors": 244832,
        "lost_h": "119.55 MB"})
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert view._fake_status.level() == "error"
    text = view._fake_status_text()
    assert "119.55 MB" in text and "теряет данные" in text
    assert "износ" in text and "ридер" in text
    view.deleteLater()


def test_fake_check_not_mounted(monkeypatch):
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    _patch_fake_run(monkeypatch, {"ok": False, "error": "not_mounted"})
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert view._fake_status.level() == "warn"
    assert "файловом менеджере" in view._fake_status_text()
    view.deleteLater()


def test_fake_check_progress_updates_bar(monkeypatch):
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    gen = view._dev_gen
    view._on_fake_progress((gen, {"phase": "read", "done": 2, "total": 4}))
    assert view._fake_progress.value() == 50
    assert "2 из 4" in view._fake_progress_text.text()
    # Прогресс прошлого диска отбрасывается.
    view._on_fake_progress((gen + 1, {"phase": "read", "done": 4, "total": 4}))
    assert view._fake_progress.value() == 50
    view.deleteLater()


def test_fake_check_running_blocks_second_start(monkeypatch):
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": True, "fake": False})
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    token = object()
    view._active_flash_checks["/dev/sda"] = token
    view._reset_fake_state()
    assert not view._btn_fake_check.isEnabled()
    view._on_fake_done("/dev/sda", token, {"ok": True, "fake": False})
    assert view._btn_fake_check.isEnabled()
    view.deleteLater()


def test_fake_check_lock_survives_device_switch(monkeypatch):
    """Ушли с диска во время проверки → вернулись → вторая проверка не
    стартует: блокировка живёт в _active_flash_checks, а не во вью-состоянии."""
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": True, "fake": False})
    view, _store = _make_view_deferred(monkeypatch, "usb_flash", {
        "/dev/sda": dict(serial="S1", device_type="SSD"),
        "/dev/sdb": dict(serial="S2", device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert len(_DeferredWorker.instances) == 1  # запущен один воркер
    assert "/dev/sda" in view._active_flash_checks

    # Переключение дисков не останавливает воркер и не снимает блокировку.
    view.set_device("/dev/sdb")
    assert "/dev/sda" in view._active_flash_checks
    view.set_device("/dev/sda")
    assert not view._btn_fake_check.isEnabled()
    view._btn_fake_check.click()
    assert len(_DeferredWorker.instances) == 1  # второго запуска нет

    # Ответ воркера (устаревшего поколения) снимает блокировку в любом случае.
    for w in _DeferredWorker.instances:
        w.run()
    assert "/dev/sda" not in view._active_flash_checks
    # Reconcile: устройство done-колбэка == показанному → контролы разблокированы,
    # running-статус снят, результат показан.
    assert view._btn_fake_check.isEnabled()
    assert not view._fake_running
    assert view._fake_status.level() == "ok"
    view.deleteLater()


def test_fake_check_done_ignored_after_device_replaced(monkeypatch):
    """Флешку вынули (событие device_removed), по тому же пути — другой
    накопитель без serial и с той же моделью: результат чужой проверки
    не показываем — токен инвалидирован событием удаления."""
    import ui.views.diagnostics_by_type_view as mod
    from core.device_state_store import DeviceSnapshot

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": True, "fake": False,
                              "ok_h": "948.71 MB"})
    # Оба устройства БЕЗ serial, одна модель — токен (serial, model)
    # их бы не различил; генерация подключения различает.
    view, store = _make_view_deferred(monkeypatch, "usb_flash", {
        "/dev/sda": dict(serial="", model="USB Flash", device_type="SSD"),
        "/dev/sdb": dict(serial="", model="USB Flash", device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert len(_DeferredWorker.instances) == 1
    token = view._active_flash_checks["/dev/sda"]

    # Физическое отключение → токен протух; заместитель на том же пути.
    store.remove_device("/dev/sda")
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", serial="", model="USB Flash", device_type="SSD")
    view.set_device("/dev/sdb")
    view.set_device("/dev/sda")

    for w in _DeferredWorker.instances:
        w.run()
    assert view._active_flash_checks.get("/dev/sda") is not token
    assert view._btn_fake_check.isEnabled()
    assert not view._fake_running
    # Ложный вердикт не показан заменившему устройству.
    assert view._fake_status.level() == "info"
    assert "не запускалась" in view._fake_status_text()
    view.deleteLater()


def test_fake_check_devices_cleared_resets_running_ui(monkeypatch):
    """clear_all() во время проверки: токены протухли → «выполняется»
    и блокировка кнопки сбрасываются; протухший done ничего не меняет."""
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": True, "fake": False,
                              "ok_h": "948.71 MB"})
    view, store = _make_view_deferred(monkeypatch, "usb_flash", {
        "/dev/sda": dict(serial="S1", device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert "/dev/sda" in view._active_flash_checks
    assert view._fake_running

    store.clear_all()  # полное пересканирование — все устройства сняты

    assert "/dev/sda" not in view._active_flash_checks
    assert not view._fake_running
    assert view._btn_fake_check.isEnabled()
    assert "не запускалась" in view._fake_status_text()

    # Протухший done приходит — ничего не меняет.
    for w in _DeferredWorker.instances:
        w.run()
    assert "не запускалась" in view._fake_status_text()
    assert view._btn_fake_check.isEnabled()
    view.deleteLater()


def test_fake_check_done_kept_when_serial_appears(monkeypatch):
    """Serial недоступен при старте, появился во время проверки (без
    события удаления) — токен валиден, результат принят."""
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": True, "fake": False,
                              "ok_h": "948.71 MB"})
    view, store = _make_view_deferred(monkeypatch, "usb_flash", {
        "/dev/sda": dict(serial="", model="M", device_type="SSD"),
        "/dev/sdb": dict(serial="S2", device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view._btn_fake_check.click()

    # Метаданные дополнились — это НЕ замена устройства.
    store._devices["/dev/sda"].serial = "S1"
    view.set_device("/dev/sdb")
    view.set_device("/dev/sda")

    for w in _DeferredWorker.instances:
        w.run()
    assert "/dev/sda" not in view._active_flash_checks
    assert view._fake_status.level() == "ok"
    assert "честн" in view._fake_status_text().lower()
    view.deleteLater()


def test_fake_check_done_for_other_device_keeps_ui(monkeypatch):
    """Done-колбэк чужого устройства снимает только блокировку, экран не трогает."""
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": True, "fake": False})
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    token = object()
    view._active_flash_checks["/dev/sdb"] = token
    view._on_fake_done("/dev/sdb", token, {"ok": True, "fake": True})
    assert "/dev/sdb" not in view._active_flash_checks
    assert view._btn_fake_check.isEnabled()
    assert "не запускалась" in view._fake_status_text()
    view.deleteLater()


def test_unknown_kind_shows_selftest_and_note(monkeypatch):
    view, _store = _make_view(monkeypatch, "unknown", device_type="Unknown")
    view.set_device("/dev/sda")
    assert not view._selftest_group.isHidden()
    assert not view._unknown_note.isHidden()
    assert view._surface_group.isHidden()
    view.deleteLater()


@pytest.mark.parametrize("kind", ["hdd", "ssd", "usb_flash"])
def test_at_most_one_default_button(monkeypatch, kind):
    view, _store = _make_view(monkeypatch, kind, device_type="HDD")
    view.set_device("/dev/sda")
    defaults = [b for b in view.findChildren(QPushButton)
                if b.isDefault() and not b.isHidden()]
    assert len(defaults) <= 1, (kind, [b.text() for b in defaults])
    view.deleteLater()


# ---------------------------------------------------------------------------
# Самопроверка
# ---------------------------------------------------------------------------

def test_selftest_short_calls_helper_and_polls(monkeypatch):
    calls = {}
    import core.privileged_helper as ph

    def _start(device, ttype, **kw):
        calls["start"] = (device, ttype)
        return {"ok": True}

    monkeypatch.setattr(ph, "selftest_via_helper", _start)
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": False, "last_result": ""})

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_st_short.click()

    # Теперь статус «выполняется» — как после реального запуска.
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": True, "percent_remaining": 42})
    assert calls["start"] == ("/dev/sda", "short")
    assert view._selftest_timer.isActive()
    view._poll_selftest()
    assert "42" in view._st_status_text()
    view.deleteLater()


def test_selftest_finished_shows_done(monkeypatch):
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": False,
                              "last_result": "completed without error"})
    view, _store = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    view._selftest_timer.start()
    view._poll_selftest()
    assert not view._selftest_timer.isActive()
    assert "заверш" in view._st_status_text().lower()
    view.deleteLater()


def test_selftest_running_shows_abort_and_animates(monkeypatch):
    """Во время проверки: «Остановить» активна, запуск заблокирован,
    статус анимируется бегущими точками."""
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "selftest_via_helper", lambda device, ttype, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": True,
                             "percent_remaining": 60})

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")

    assert view._btn_st_abort.isEnabled()
    assert not view._btn_st_short.isEnabled()
    assert not view._btn_st_long.isEnabled()
    assert view._st_anim_timer.isActive()
    base = view._st_status_text()
    view._tick_selftest_anim()
    assert view._st_status_text().startswith(base.rstrip(" ·"))
    view.deleteLater()


def test_selftest_abort_calls_helper(monkeypatch):
    calls = {}
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "selftest_via_helper", lambda device, ttype, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": True})

    def _abort(device, **kw):
        calls["abort"] = device
        return {"ok": True}

    monkeypatch.setattr(ph, "selftest_abort_via_helper", _abort)

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_st_short.click()
    view._btn_st_abort.click()
    assert calls["abort"] == "/dev/sda"
    assert "Прерываю" in view._st_status_text()
    view.deleteLater()


def test_selftest_done_hides_abort(monkeypatch):
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": False,
                              "last_result": "completed without error"})
    view, _store = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    view._btn_st_abort.setEnabled(True)
    view._selftest_timer.start()
    view._poll_selftest()
    assert not view._btn_st_abort.isEnabled()
    assert view._btn_st_short.isEnabled()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Проверка поверхности: чтение файла «на ходу»
# ---------------------------------------------------------------------------

def _ndjson(*records) -> str:
    return "".join(json.dumps(r) + "\n" for r in records)


def _meta(device: str = "/dev/sda", serial: str = "S1",
          total_blocks: int = 10) -> dict:
    return {"kind": "meta", "device": device, "serial": serial,
            "total_blocks": total_blocks, "block_sectors": 2048, "logical": 512}


def test_scan_progress_reads_file_incrementally(tmp_path, monkeypatch):
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")

    f = tmp_path / "scan.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 3.0},
        {"kind": "block", "lba": 2048, "ms": 700.0},
    ), encoding="utf-8")

    view._on_scan_status({"ok": True, "running": True, "file": str(f)})
    assert view._scan_map.legend_counts()[0] == 1
    assert view._scan_map.legend_counts()[5] == 1
    assert "20 %" in view._scan_progress_text.text()

    # Дозапись в файл → инкрементальное обновление с последней позиции.
    with f.open("a", encoding="utf-8") as fh:
        fh.write(_ndjson({"kind": "block", "lba": 4096, "error": "read"}))
    view._on_scan_status({"ok": True, "running": True, "file": str(f)})
    assert view._scan_map.legend_counts()[6] == 1
    assert "30 %" in view._scan_progress_text.text()
    view.deleteLater()


def test_scan_bad_sectors_show_repair_link(tmp_path, monkeypatch):
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    f = tmp_path / "scan.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=4),
        {"kind": "block", "lba": 0, "error": "read"},
        {"kind": "sector", "lba": 5, "error": "read"},
        {"kind": "sector", "lba": 7, "error": "read"},
    ), encoding="utf-8")

    emitted = []
    view.repair_surface_requested.connect(emitted.append)
    view._on_scan_status({"ok": True, "running": False, "file": str(f)})

    assert not view._bad_link.isHidden()
    assert "2" in view._bad_link.text()
    view._bad_link.linkActivated.emit("repair")
    assert emitted == ["/dev/sda"]
    view.deleteLater()


def test_scan_finished_stops_timer_and_reports(tmp_path, monkeypatch):
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    f = tmp_path / "scan.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=2),
        {"kind": "block", "lba": 0, "ms": 1.0},
        {"kind": "block", "lba": 2048, "ms": 1.0},
        {"kind": "done", "elapsed_s": 1.0},
    ), encoding="utf-8")

    view._scan_timer.start()
    view._on_scan_status({"ok": True, "running": False, "file": str(f)})
    assert not view._scan_timer.isActive()
    assert "заверш" in view._scan_status_text().lower()
    assert "100 %" in view._scan_progress_text.text()
    view.deleteLater()


def test_surface_scan_start_uses_serial(monkeypatch):
    calls = {}
    import core.privileged_helper as ph

    def _scan(device, serial, **kw):
        calls["scan"] = (device, serial)
        return {"ok": True, "pid": 1}

    monkeypatch.setattr(ph, "surface_scan_start_via_helper", _scan)
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_scan_start.click()
    assert calls["scan"] == ("/dev/sda", "S1")
    assert view._scan_timer.isActive()
    view.deleteLater()


def test_surface_scan_disabled_when_capability_unavailable(monkeypatch):
    import core.device_capabilities as dc
    import ui.views.diagnostics_by_type_view as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(
        dc, "detect",
        lambda *a, **kw: _caps("hdd", surface_ok=False, via_usb=True))
    monkeypatch.setattr(mod, "CallWorker", _SyncWorker)
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", device_type="HDD", transport="USB")
    view = mod.DiagnosticsByTypeView(store)
    view.set_device("/dev/sda")
    assert not view._btn_scan_start.isEnabled()
    assert "USB" in view._scan_reason.text()
    view.deleteLater()


# ---------------------------------------------------------------------------
# SSD/NVMe: износ и журнал ошибок
# ---------------------------------------------------------------------------

def test_wear_block_reads_snapshot_attributes(monkeypatch):
    from core.device_state_store import SmartAttributeSnapshot

    view, store = _make_view(monkeypatch, "ssd", device_type="SSD")
    snap = store.device("/dev/sda")
    snap.smart_attributes.append(SmartAttributeSnapshot(
        attr_id=177, name="Wear_Leveling_Count", value=90, worst=90,
        threshold=0, raw=0))
    view.set_device("/dev/sda")
    assert "10" in view._wear_status_text()
    view.deleteLater()


def test_error_log_button_calls_nvme_log(monkeypatch):
    calls = {}
    import core.privileged_helper as ph

    def _log(device, **kw):
        calls["log"] = device
        return {"ok": True, "stdout": "EMPTY"}

    monkeypatch.setattr(ph, "nvme_error_log_via_helper", _log)
    view, _store = _make_view(monkeypatch, "nvme", device_type="NVMe")
    view.set_device("/dev/sda")
    view._btn_errlog.click()
    assert calls["log"] == "/dev/sda"
    assert "EMPTY" in view._errlog_details.toPlainText()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3: дефект 1 — результаты чужого диска не должны применяться
# ---------------------------------------------------------------------------

def test_scan_status_for_other_device_is_ignored(tmp_path, monkeypatch):
    """Файл сканирования /dev/sdb при выбранном /dev/sda → ничего не показываем,
    кнопка «Остановить» не управляет чужой проверкой."""
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")

    f = tmp_path / "sdb.S2.ndjson"
    f.write_text(_ndjson(
        _meta(device="/dev/sdb", serial="S2", total_blocks=4),
        {"kind": "block", "lba": 0, "error": "read"},
        {"kind": "sector", "lba": 9, "error": "read"},
    ), encoding="utf-8")

    view._on_scan_status({"ok": True, "running": True, "file": str(f)})

    assert view._scan_map.legend_counts() == [0] * 7
    assert view._bad_link.isHidden()
    assert not view._scan_running  # это НЕ наша проверка
    assert not view._btn_scan_stop.isEnabled()
    assert not view._btn_scan_start.isEnabled()  # идёт чужая — запустить нельзя
    assert "другой" in view._scan_status_text().lower()
    view.deleteLater()


def test_scan_meta_serial_mismatch_is_foreign(tmp_path, monkeypatch):
    """То же устройство, но серийник другой (диск подменили) — не доверяем."""
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    f = tmp_path / "sda.WRONG.ndjson"
    f.write_text(_ndjson(
        _meta(device="/dev/sda", serial="WRONG", total_blocks=4),
        {"kind": "block", "lba": 0, "ms": 1.0},
    ), encoding="utf-8")
    view._on_scan_status({"ok": True, "running": True, "file": str(f)})
    assert view._scan_map.legend_counts() == [0] * 7
    assert not view._scan_running
    view.deleteLater()


def test_stale_scan_response_dropped_after_device_switch(tmp_path, monkeypatch):
    """Ответ helper'а, пришедший после смены диска, отбрасывается по поколению."""
    import core.privileged_helper as ph

    f = tmp_path / "sdb.S2.ndjson"
    f.write_text(_ndjson(
        _meta(device="/dev/sdb", serial="S2", total_blocks=4),
        {"kind": "block", "lba": 0, "ms": 1.0},
    ), encoding="utf-8")
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": True, "file": str(f)})
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"error": "stub"})

    view, _store = _make_view_deferred(monkeypatch, "hdd", {
        "/dev/sda": dict(serial="S1", device_type="HDD"),
        "/dev/sdb": dict(serial="S2", device_type="HDD"),
    })
    view.set_device("/dev/sda")
    view.set_device("/dev/sdb")
    workers = _DeferredWorker.instances
    assert len(workers) >= 2

    n_half = len(workers) // 2
    for w in workers[:n_half]:
        w.run()  # ответы запросов, сделанных для sda
    assert sum(view._scan_map.legend_counts()) == 0  # отброшены по поколению

    for w in workers[n_half:]:
        w.run()  # актуальные ответы для sdb
    assert sum(view._scan_map.legend_counts()) == 1
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3: дефект 2 — «completed without error» не ошибка
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("last_result,expected_level", [
    ("The previous self-test completed without error", "ok"),
    # Неизвестный результат — не «ok»: причина могла быть на след. строке.
    ("Completed reading self-test", "info"),
    ("The previous self-test completed having the read element that failed", "error"),
    ("Self-test routine aborted by host", "warn"),
    ("", "info"),
])
def test_selftest_result_classification(monkeypatch, last_result, expected_level):
    view, _store = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    view._selftest_timer.start()
    view._on_selftest_status({
        "ok": True, "running": False, "last_result": last_result})
    assert view._st_status.level() == expected_level, last_result
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3: дефект 3 — опрос возобновляется после hide/show
# ---------------------------------------------------------------------------

def test_hide_show_resumes_scan_polling(tmp_path, monkeypatch):
    import core.privileged_helper as ph

    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 1.0},
    ), encoding="utf-8")
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": True, "file": str(f)})
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": False})

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert view._scan_running
    assert view._scan_timer.isActive()

    view.show()
    view.hide()
    assert not view._scan_timer.isActive()
    assert view._scan_running  # состояние проверки сохранилось

    view.show()
    assert view._scan_timer.isActive()  # опрос возобновлён
    assert view._scan_running
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3: дефект 4 — повторное сканирование не смешивается со старым
# ---------------------------------------------------------------------------

def test_rescan_replaces_previous_results(tmp_path, monkeypatch):
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")

    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 1.0},
        {"kind": "block", "lba": 2048, "error": "read"},
        {"kind": "sector", "lba": 5, "error": "read"},
    ), encoding="utf-8")
    view._on_scan_status({"ok": True, "running": True, "file": str(f)})
    assert sum(view._scan_map.legend_counts()) == 2
    assert len(view._scan_bad) == 1

    # Helper перезаписал файл новой проверкой (размер уменьшился).
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 2.0},
    ), encoding="utf-8")
    view._on_scan_status({"ok": True, "running": True, "file": str(f)})

    counts = view._scan_map.legend_counts()
    assert sum(counts) == 1, counts
    assert counts[0] == 1
    assert view._scan_bad == []
    assert view._bad_link.isHidden()
    assert not view._scan_finished
    view.deleteLater()


def test_scan_started_resets_previous_display(tmp_path, monkeypatch):
    """Успешный старт новой проверки очищает карту от прошлого прогона."""
    import core.privileged_helper as ph

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 1.0},
        {"kind": "block", "lba": 2048, "ms": 1.0},
        {"kind": "done", "elapsed_s": 5},
    ), encoding="utf-8")
    view._on_scan_status({"ok": True, "running": False, "file": str(f)})
    assert sum(view._scan_map.legend_counts()) == 2

    view._on_scan_started({"ok": True, "pid": 7, "file": str(f)})
    assert sum(view._scan_map.legend_counts()) == 0
    assert view._scan_running
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3: дефект 5 — неудачная остановка не выдаётся за успешную
# ---------------------------------------------------------------------------

def test_failed_stop_keeps_running_state(tmp_path, monkeypatch):
    import core.privileged_helper as ph

    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 1.0},
    ), encoding="utf-8")
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": True, "file": str(f)})
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert view._scan_running

    view._on_scan_stopped({"ok": False, "error": "stop_failed"})
    assert view._scan_running  # состояние «идёт проверка» сохранено
    assert view._btn_scan_stop.isEnabled()
    assert "не удалось" in view._scan_status_text().lower()

    view._on_scan_stopped({"ok": True, "pid": 1})
    assert not view._scan_running
    assert "остановл" in view._scan_status_text().lower()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3 r2: дефект 1 — остановка запрещена, пока владелец не подтверждён
# ---------------------------------------------------------------------------

def test_stop_blocked_until_scan_owner_confirmed(tmp_path, monkeypatch):
    """running=True, но файл результата ещё не создан → владелец неизвестен,
    глобальная остановка заблокирована."""
    import core.privileged_helper as ph

    missing = tmp_path / "not_created_yet.ndjson"
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": True, "file": str(missing)})
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")

    assert view._scan_running  # какая-то проверка идёт — это видно
    assert not view._btn_scan_stop.isEnabled()  # но останавливать нельзя
    assert not view._btn_scan_start.isEnabled()
    view.deleteLater()


def test_stop_blocked_on_incomplete_meta(tmp_path, monkeypatch):
    """meta-запись недописана (нет \\n) → владелец не подтверждён → стоп запрещён."""
    import core.privileged_helper as ph

    f = tmp_path / "sda.S1.ndjson"
    f.write_text('{"kind": "meta", "device": "/dev/sda"', encoding="utf-8")  # обрыв
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": True, "file": str(f)})
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")

    assert not view._btn_scan_stop.isEnabled()
    view.deleteLater()


def test_stop_enabled_after_owner_confirmed(tmp_path, monkeypatch):
    """Контроль: meta с нашим device/serial → остановка разрешена."""
    import core.privileged_helper as ph

    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 1.0},
    ), encoding="utf-8")
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": True, "file": str(f)})
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert view._btn_scan_stop.isEnabled()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3 r2: дефект 2 — device_updated принимает DeviceSnapshot
# ---------------------------------------------------------------------------

def test_device_updated_snapshot_refreshes_wear(monkeypatch):
    """publish_snapshot(DeviceSnapshot) должен обновлять износ — обработчик
    сравнивает snap.path с текущим устройством."""
    from core.device_state_store import DeviceSnapshot, SmartAttributeSnapshot

    view, store = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    assert "нет" in view._wear_status_text().lower()  # данных об износе пока нет

    snap = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="SSD",
        smart_attributes=[SmartAttributeSnapshot(
            attr_id=177, name="Wear_Leveling_Count", value=80, worst=80,
            threshold=0, raw=0)])
    store.publish_snapshot(snap)
    QApplication.processEvents()

    assert "20" in view._wear_status_text(), view._wear_status_text()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3 r2: дефект 3 — selftest/errlog не переходят между дисками
# ---------------------------------------------------------------------------

def test_stale_selftest_status_dropped_after_device_switch(monkeypatch):
    """Ответ самопроверки для sda после выбора sdb не должен менять статус."""
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"ok": True, "running": True, "percent_remaining": 10})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    view, _store = _make_view_deferred(monkeypatch, "ssd", {
        "/dev/sda": dict(device_type="SSD"),
        "/dev/sdb": dict(device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view.set_device("/dev/sdb")
    workers = _DeferredWorker.instances
    assert len(workers) >= 2

    # После переключения статус сброшен.
    assert "не запускалась" in view._st_status_text()

    for w in workers[:-1]:
        w.run()  # все устаревшие ответы sda — отброшены
    assert "10" not in view._st_status_text()

    workers[-1].run()  # актуальный опрос sdb — применён
    assert "10" in view._st_status_text()
    view.deleteLater()


def test_set_device_clears_selftest_and_errlog_results(monkeypatch):
    """При смене диска результаты самопроверки и журнала прошлого диска чистятся."""
    import core.privileged_helper as ph
    from core.device_state_store import DeviceSnapshot

    def _status(device, **kw):
        # У нового диска проверка не запускалась.
        last = "" if device == "/dev/sdb" else "completed without error"
        return {"ok": True, "running": False, "last_result": last}

    monkeypatch.setattr(ph, "selftest_status_via_helper", _status)
    monkeypatch.setattr(
        ph, "nvme_error_log_via_helper",
        lambda device, **kw: {"ok": True, "stdout": "OLD-LOG"})
    view, store = _make_view(monkeypatch, "nvme", device_type="NVMe")
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", device_type="NVMe")
    view.set_device("/dev/sda")
    view._poll_selftest()
    assert "заверш" in view._st_status_text().lower()
    view._btn_errlog.click()
    assert "OLD-LOG" in view._errlog_details.toPlainText()

    view.set_device("/dev/sdb")
    assert "не запускалась" in view._st_status_text()
    assert "OLD-LOG" not in view._errlog_details.toPlainText()
    view.deleteLater()


def test_stale_errlog_response_dropped_after_device_switch(monkeypatch):
    """Ответ журнала ошибок для sda не должен появиться при выбранном sdb."""
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "nvme_error_log_via_helper",
        lambda device, **kw: {"ok": True, "stdout": f"LOG-{device}"})
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"error": "stub"})
    view, _store = _make_view_deferred(monkeypatch, "nvme", {
        "/dev/sda": dict(device_type="NVMe"),
        "/dev/sdb": dict(device_type="NVMe"),
    })
    view.set_device("/dev/sda")
    view._btn_errlog.click()        # отложенный запрос журнала для sda
    view.set_device("/dev/sdb")     # журнал sdb очищен
    assert view._errlog_details.toPlainText() == ""

    for w in _DeferredWorker.instances:
        w.run()                   # в т.ч. устаревший запрос журнала sda
    assert "LOG-/dev/sda" not in view._errlog_details.toPlainText()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W2.3 r2: дефект 4 — чужая проверка завершилась → запуск разблокирован
# ---------------------------------------------------------------------------

def test_foreign_scan_completion_unlocks_start(tmp_path, monkeypatch):
    """Чужая проверка running=True → False: опрос продолжается (медленнее),
    и после освобождения helper кнопка запуска снова активна."""
    import core.privileged_helper as ph

    f = tmp_path / "sdb.S2.ndjson"
    f.write_text(_ndjson(
        _meta(device="/dev/sdb", serial="S2", total_blocks=4),
        {"kind": "block", "lba": 0, "ms": 1.0},
    ), encoding="utf-8")
    statuses = iter([
        {"ok": True, "running": True, "file": str(f)},
        {"ok": True, "running": False, "file": str(f)},
    ])
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: next(statuses))

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    # Чужая проверка идёт: запуск недоступен, опрос продолжается (таймер жив).
    assert not view._btn_scan_start.isEnabled()
    assert view._scan_timer.isActive()

    view._poll_scan()  # helper освободился
    assert not view._scan_busy_other
    assert view._btn_scan_start.isEnabled()
    assert not view._scan_timer.isActive()
    view.deleteLater()


# ---------------------------------------------------------------------------
# Deep-review W2: запоздалый статус не отменяет новую операцию (op-gen)
# ---------------------------------------------------------------------------

def test_stale_status_dropped_after_scan_started(monkeypatch):
    """Ответ старого запроса статуса после старта новой проверки игнорируется."""
    import core.privileged_helper as ph

    view, _store = _make_view_deferred(
        monkeypatch, "hdd",
        {"/dev/sda": dict(model="M", serial="S1", device_type="HDD",
                          capacity_bytes=500_000_000_000)})
    view.set_device("/dev/sda")
    # set_device подхватил статус — запрос #0 в подвешенном состоянии.
    assert len(_DeferredWorker.instances) >= 1
    status_worker = _DeferredWorker.instances[0]

    # Пользователь запускает проверку до ответа старого запроса.
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": True})
    view._on_scan_start()
    _DeferredWorker.instances[-1].run()  # ответ команды старта
    assert view._scan_running

    # Запоздалый running=False от старого запроса — должен быть отброшен.
    status_worker._fn = lambda: {"ok": True, "running": False}
    status_worker.run()
    assert view._scan_running, "запоздалый ответ отменил новую проверку"
    view.deleteLater()


def test_hide_invalidates_pending_status_response(monkeypatch, tmp_path):
    """Ответ, пришедший на скрытый экран, не перезапускает опрос."""
    import core.privileged_helper as ph

    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=10),
        {"kind": "block", "lba": 0, "ms": 1.0},
    ), encoding="utf-8")

    view, _store = _make_view_deferred(
        monkeypatch, "hdd",
        {"/dev/sda": dict(model="M", serial="S1", device_type="HDD",
                          capacity_bytes=500_000_000_000)})
    view.set_device("/dev/sda")
    status_worker = _DeferredWorker.instances[0]

    view.show()
    view.hide()
    # Ответ «проверка идёт» приходит, когда экран уже скрыт.
    status_worker._fn = lambda: {
        "ok": True, "running": True, "file": str(f)}
    status_worker.run()
    assert not view._scan_timer.isActive()
    assert not view._scan_running
    view.deleteLater()


def test_status_poll_single_flight(monkeypatch):
    """Повторный запрос статуса не ставится, пока первый не ответил."""
    view, _store = _make_view_deferred(
        monkeypatch, "hdd",
        {"/dev/sda": dict(model="M", serial="S1", device_type="HDD",
                          capacity_bytes=500_000_000_000)})
    view.set_device("/dev/sda")
    n = len(_DeferredWorker.instances)

    view._poll_scan()  # запрос #0 ещё в полёте → пропускается
    assert len(_DeferredWorker.instances) == n

    _DeferredWorker.instances[0].run()  # ответ пришёл — флаг снят
    view._poll_scan()
    assert len(_DeferredWorker.instances) == n + 1
    view.deleteLater()


# ---------------------------------------------------------------------------
# Deep-review W2: уточнение типа устройства пересчитывает возможности
# ---------------------------------------------------------------------------

def test_device_type_refinement_recomputes_caps(monkeypatch):
    import core.device_capabilities as dc
    import ui.views.diagnostics_by_type_view as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    def _detect(_path, dtype=""):
        return _caps("nvme" if "nvme" in dtype.lower() else "unknown")

    monkeypatch.setattr(dc, "detect", _detect)
    monkeypatch.setattr(mod, "CallWorker", _SyncWorker)
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1",
        capacity_bytes=500_000_000_000, device_type="")
    view = mod.DiagnosticsByTypeView(store, helper_path="/tmp/fake")
    try:
        view.set_device("/dev/sda")
        assert view._errlog_group.isHidden()  # unknown → только самопроверка

        # SMART пришёл — тип уточнился до NVMe.
        snap = DeviceSnapshot(
            path="/dev/sda", model="M", serial="S1",
            capacity_bytes=500_000_000_000, device_type="NVMe")
        view._on_device_updated(snap)

        assert view._caps.kind == "nvme"
        assert not view._errlog_group.isHidden()  # журнал ошибок появился
        assert not view._wear_group.isHidden()
    finally:
        view.deleteLater()


# ---------------------------------------------------------------------------
# Re-review W2: single-flight с владельцем; подхват скана при уточнении типа
# ---------------------------------------------------------------------------

def test_stale_response_does_not_free_pending_slot(monkeypatch):
    """Ответ прошлого диска не снимает pending актуального запроса:
    иначе опрос удваивается и ответы обрабатываются вразнобой."""
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"error": "stub"})

    view, _store = _make_view_deferred(monkeypatch, "hdd", {
        "/dev/sda": dict(serial="S1", device_type="HDD"),
        "/dev/sdb": dict(serial="S2", device_type="HDD"),
    })
    view.set_device("/dev/sda")
    n_a = len(_DeferredWorker.instances)
    view.set_device("/dev/sdb")
    n_b = len(_DeferredWorker.instances)
    assert n_b > n_a

    # Протухшие ответы диска A — слот B1 освобождать не должны.
    for w in _DeferredWorker.instances[:n_a]:
        w.run()
    view._poll_scan()
    assert len(_DeferredWorker.instances) == n_b, \
        "устаревший ответ освободил слот — опрос удвоился"

    # Ответы диска B: владелец снимает флаг — следующий опрос разрешён.
    for w in _DeferredWorker.instances[n_a:]:
        w.run()
    view._poll_scan()
    assert len(_DeferredWorker.instances) == n_b + 1
    view.deleteLater()


# ---------------------------------------------------------------------------
# Ревью W3.1 r4: last_status refused/fatal — попытка отказана, а не «завершено»
# ---------------------------------------------------------------------------

def test_scan_refused_status_shows_error_not_done(tmp_path, monkeypatch):
    """Отказавшая попытка (refused) не должна выглядеть «завершённой»."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    # Старый NDJSON с «done» — имитация прежнего удавшегося прогона.
    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=1),
        {"kind": "block", "lba": 0, "ms": 1.0},
        {"kind": "done", "elapsed_s": 1.0},
    ), encoding="utf-8")
    view._on_scan_status({
        "ok": True, "running": False, "file": str(f),
        "last_status": {"state": "refused", "error": "device_busy",
                        "ts": _t.time()},
    })
    text = view._scan_status_text().lower()
    assert "не запустилась" in text or "ошибк" in text
    assert "заверш" not in text
    view.deleteLater()


def test_scan_fatal_status_shows_error(tmp_path, monkeypatch):
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "fatal", "error": "io_error", "ts": _t.time()},
    })
    assert "ошибк" in view._scan_status_text().lower()
    view.deleteLater()


def test_scan_status_call_passes_device_and_serial(monkeypatch):
    """Опрос статуса фильтруется по текущему диску: device+serial идут в helper."""
    import core.privileged_helper as ph

    calls = []
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: calls.append(kw) or {"ok": True, "running": False})
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._poll_scan()
    assert calls
    assert calls[-1].get("device") == "/dev/sda"
    assert calls[-1].get("serial") == "S1"
    view.deleteLater()


def test_stale_refused_status_ignored(tmp_path, monkeypatch):
    """Refused старше TTL — не красная плашка на незапущенной проверке."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "refused", "error": "device_busy",
                        "ts": _t.time() - 86400},
    })
    assert "не запустилась" not in view._scan_status_text().lower()
    assert "ошибк" not in view._scan_status_text().lower()
    view.deleteLater()


def test_poll_before_session_no_false_refused(tmp_path, monkeypatch):
    """Гонка старта: poll до записи сессии + старый refused — не ложная ошибка."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    # Имитируем удачный запуск: ok + pid (как ответ surface-scan-start).
    view._on_scan_started({"ok": True, "pid": 123})
    assert view._scan_timer.isActive()
    # Poll приходит раньше, чем воркер записал сессию: running=False,
    # а в last_status ещё висит refused прошлой попытки (ts < момента запуска).
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "refused", "error": "device_busy",
                        "ts": _t.time() - 60},
    })
    assert view._scan_timer.isActive()  # таймер жив — ждём сессию
    assert "не запустилась" not in view._scan_status_text().lower()
    view._scan_timer.stop()
    view.deleteLater()


def test_fresh_refused_after_start_shows_error(tmp_path, monkeypatch):
    """Refused ПОЗЖЕ нашего запроса — это отказ нашей попытки: ошибка + стоп."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_scan_started({"ok": True, "pid": 123})
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "refused", "error": "device_busy",
                        "ts": _t.time()},
    })
    assert not view._scan_timer.isActive()
    assert "не запустилась" in view._scan_status_text().lower()
    view.deleteLater()


def test_killed_status_shows_stopped(tmp_path, monkeypatch):
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "killed", "ts": _t.time()},
    })
    assert "остановлена" in view._scan_status_text().lower()
    view.deleteLater()


def test_running_state_with_dead_pid_shows_error(tmp_path, monkeypatch):
    """last_status=running + running=False + мёртвый pid — воркер умер без статуса."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "running", "ts": _t.time(), "pid": 2 ** 22},
    })
    assert "ошибк" in view._scan_status_text().lower()
    view.deleteLater()


def test_running_state_live_pid_keeps_polling(tmp_path, monkeypatch):
    """last_status=running + живой pid → «выполняется», таймер не гаснет,
    «Старт» недоступен (скан считается идущим)."""
    import os as _os
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._scan_timer.start()
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "running", "ts": _t.time(),
                        "pid": _os.getpid()},
    })
    assert "ошибк" not in view._scan_status_text().lower()
    assert view._scan_timer.isActive()
    assert not view._btn_scan_start.isEnabled()
    view._scan_timer.stop()
    view.deleteLater()


def test_running_state_zero_pid_is_dead(tmp_path, monkeypatch):
    """pid=0/отсутствует — НЕ живой (kill(0,0) сигналил бы свою группу)."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "running", "ts": _t.time(), "pid": 0},
    })
    assert "ошибк" in view._scan_status_text().lower()
    view.deleteLater()


def test_status_older_than_running_observation_ignored(tmp_path, monkeypatch):
    """last_status старше последнего running=True — устаревший, не показываем."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._poll_scan = lambda: None  # не пускать таймер дальше
    view._scan_status_sent_ts = _t.time() - 1
    view._on_scan_status({"ok": True, "running": True})  # last_running = send(-1)
    # refused датирован до того running-наблюдения — старая эпоха
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "refused", "error": "device_busy",
                        "ts": _t.time() - 120},
    })
    assert "не запустилась" not in view._scan_status_text().lower()
    view.deleteLater()


def test_fatal_written_between_send_and_callback_shown(tmp_path, monkeypatch):
    """fatal, записанный между отправкой запроса и колбэком, — новый, показываем."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._scan_status_sent_ts = _t.time() - 1
    view._on_scan_status({"ok": True, "running": True})
    # fatal записан ПОСЛЕ отправки следующего запроса, до колбэка
    view._scan_status_sent_ts = _t.time()
    view._on_scan_status({
        "ok": True, "running": False,
        "last_status": {"state": "fatal", "error": "io_error",
                        "ts": _t.time() - 0.4},
    })
    assert "ошибк" in view._scan_status_text().lower()
    view.deleteLater()


def test_grace_poll_updates_controls(tmp_path, monkeypatch):
    """В grace-окне controls обновляются: «Стоп» и повторный «Старт» неактивны."""
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_scan_started({"ok": True, "pid": 123})
    view._on_scan_status({"ok": True, "running": False})  # grace: сессии нет
    assert not view._btn_scan_stop.isEnabled()
    assert not view._btn_scan_start.isEnabled()  # скан считается идущим
    assert view._scan_timer.isActive()
    view._scan_timer.stop()
    view.deleteLater()


def test_grace_counts_from_start_reply(tmp_path, monkeypatch):
    """Долгий ввод пароля (30 c) не съедает grace: poll без сессии — ещё ждём."""
    import time as _t

    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    # auth pkexec занял 30 c: метка запроса старая, ответ — только что.
    view._scan_started_wall_ts = _t.time() - 30
    view._on_scan_started({"ok": True, "pid": 123})
    view._on_scan_status({"ok": True, "running": False})
    assert view._scan_timer.isActive()          # ещё ждём сессию воркера
    assert not view._btn_scan_start.isEnabled()
    view._scan_timer.stop()
    view.deleteLater()


def test_status_call_returns_sent_ts(monkeypatch):
    """sent_ts привязан к конкретному запросу: едет tuple (sent_ts, res)."""
    import core.privileged_helper as ph

    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    sent, res = view._scan_status_call()()
    assert isinstance(sent, float) and sent > 0
    assert res["ok"] is True
    view._on_scan_status_response((sent, res))
    assert view._scan_status_sent_ts == sent
    view.deleteLater()


def test_refinement_to_hdd_discovers_running_scan(monkeypatch):
    """Unknown→HDD при уже идущей проверке: экран запрашивает статус
    и подхватывает прогресс без переоткрытия."""
    import core.device_capabilities as dc
    import core.privileged_helper as ph
    from core.device_state_store import DeviceSnapshot

    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": True})
    monkeypatch.setattr(
        ph, "selftest_status_via_helper",
        lambda device, **kw: {"error": "stub"})

    view, _store = _make_view_deferred(
        monkeypatch, "unknown",
        {"/dev/sda": dict(serial="S1", device_type="Unknown")})
    monkeypatch.setattr(
        dc, "detect",
        lambda path, dtype: _caps("hdd" if dtype == "HDD" else "unknown"))
    view.set_device("/dev/sda")
    assert view._surface_group.isHidden()
    n0 = len(_DeferredWorker.instances)

    view._on_device_updated(DeviceSnapshot(path="/dev/sda", device_type="HDD"))
    assert not view._surface_group.isHidden()
    assert len(_DeferredWorker.instances) > n0, \
        "статус проверки не запрошен после уточнения типа"

    for w in _DeferredWorker.instances[n0:]:
        w.run()
    assert view._scan_running
    assert view._scan_timer.isActive()
    view.deleteLater()


def test_on_scan_started_not_ok_clears_marker(monkeypatch):
    """ok=False — метка попытки сброшена: poll'ы не ждут grace бесконечно."""
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._scan_started_wall_ts = 12345.0
    view._on_scan_started({"ok": False, "error": "device_busy"})
    assert view._scan_started_wall_ts is None
    view.deleteLater()


# ---------------------------------------------------------------------------
# Отмена проверки флешки: cancel_event доходит до f3 и взводится при
# удалении устройства / закрытии вида / очистке списка (P1)
# ---------------------------------------------------------------------------

def _capture_cancel_run(monkeypatch, result=None):
    """run_check_for_device-заглушка: возвращает (calls, captured_events)."""
    import ui.views.diagnostics_by_type_view as mod

    calls = []
    events = []

    def _run(device, **kw):
        calls.append(device)
        events.append(kw.get("cancel_event"))
        return result or {"ok": True, "fake": False}

    monkeypatch.setattr(mod.flash_check, "run_check_for_device", _run)
    return calls, events


def test_fake_check_passes_cancel_event_to_f3(monkeypatch):
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    calls, events = _capture_cancel_run(monkeypatch)
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert calls == ["/dev/sda"]
    assert len(events) == 1 and events[0] is not None
    # Успешное завершение само снимает событие — не остаётся взведённым.
    assert "/dev/sda" not in view._flash_cancel_events
    view.deleteLater()


def test_fake_check_close_cancels_running_check(monkeypatch):
    """Закрытие экрана во время проверки → cancel_event выставлен, f3
    получает terminate, а *.h2w убирает finally в run_check."""
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": False, "error": "cancelled"})
    view, _store = _make_view_deferred(monkeypatch, "usb_flash", {
        "/dev/sda": dict(serial="S1", device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert "/dev/sda" in view._active_flash_checks
    cancel = view._flash_cancel_events["/dev/sda"]
    assert not cancel.is_set()

    view.close()
    assert cancel.is_set()
    assert "/dev/sda" not in view._flash_cancel_events
    view.deleteLater()


def test_fake_check_device_removed_cancels_worker(monkeypatch):
    """Физическое отключение → отмена воркера: f3 не пишет в пустоту."""
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": False, "error": "cancelled"})
    view, store = _make_view_deferred(monkeypatch, "usb_flash", {
        "/dev/sda": dict(serial="S1", device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    cancel = view._flash_cancel_events["/dev/sda"]

    store.remove_device("/dev/sda")
    assert cancel.is_set()
    view.deleteLater()


def test_fake_check_devices_cleared_cancels_worker(monkeypatch):
    import ui.views.diagnostics_by_type_view as mod

    monkeypatch.setattr(
        mod.flash_check, "run_check_for_device",
        lambda device, **kw: {"ok": False, "error": "cancelled"})
    view, store = _make_view_deferred(monkeypatch, "usb_flash", {
        "/dev/sda": dict(serial="S1", device_type="SSD"),
    })
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    cancel = view._flash_cancel_events["/dev/sda"]

    store.clear_all()
    assert cancel.is_set()
    view.deleteLater()


def test_fake_check_cancelled_result_shows_stopped(monkeypatch):
    view, _store = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    _capture_cancel_run(monkeypatch, {"ok": False, "error": "cancelled"})
    view.set_device("/dev/sda")
    view._btn_fake_check.click()
    assert view._fake_status.level() == "info"
    assert "остановлена" in view._fake_status_text().lower()
    assert view._btn_fake_check.isEnabled()
    view.deleteLater()


def test_close_detaches_and_unregisters_workers(monkeypatch):
    """close(): живой воркер отцепляется от вида (не удаляется на лету) —
    реальный CallWorker не должен быть убит mid-run родителем."""
    import threading as _th
    import ui.views.diagnostics_by_type_view as mod

    from core.maintenance_manager import CallWorker as RealCallWorker

    release = _th.Event()

    def slow_fn():
        release.wait(10)
        return {"ok": True}

    # _make_view подменяет CallWorker на _SyncWorker — нужен реальный поток.
    store_view, _store = _make_view(
        monkeypatch, "usb_flash", device_type="SSD", patch_msgbox=True)
    monkeypatch.setattr(mod, "CallWorker", RealCallWorker)
    store_view.set_device("/dev/sda")
    store_view._call_async(slow_fn, lambda r: None)
    w = store_view._workers[0]
    assert w.isRunning()

    store_view.close()
    assert w.parent() is None  # отцеплен — переживёт разбор вида
    assert w.isRunning()
    release.set()
    w.wait(5000)
    store_view.deleteLater()


# ---------------------------------------------------------------------------
# Drain при выходе: кооперативная отмена f3 до конца watcher-окна,
# terminate() — только эскалация для процесса, проигнорировавшего SIGTERM
# ---------------------------------------------------------------------------

def test_drain_waits_cooperative_cancel_without_terminate():
    """f3 вышел по cancel до конца watcher-окна (SIGTERM→exit, finally
    убрал *.h2w) — terminate() НЕ вызывается: он обошёл бы cleanup."""
    import threading as _th
    import ui.views.diagnostics_by_type_view as mod

    class _CoopWorker:
        def __init__(self):
            self._cancel_event = _th.Event()
            self.terminated = False
            self.waits = []
            self._done = False

        def isRunning(self):
            return not self._done

        def wait(self, ms):
            self.waits.append(ms)
            self._done = True   # f3 подтвердил выход, cleanup завершён
            return True

        def terminate(self):
            self.terminated = True

    w = _CoopWorker()
    mod._LIVE_CALL_WORKERS.add(w)
    try:
        mod._drain_live_call_workers()
        assert w._cancel_event.is_set()
        assert w.waits                  # дождались кооперативного выхода
        assert not w.terminated
    finally:
        mod._LIVE_CALL_WORKERS.discard(w)


def test_drain_escalates_worker_ignoring_sigterm(monkeypatch):
    """Процесс, игнорирующий SIGTERM и доживший до конца watcher-окна:
    после кооперативной фазы — terminate() и чистый выход (эскалация)."""
    import threading as _th
    import ui.views.diagnostics_by_type_view as mod

    class _StubbornWorker:
        def __init__(self):
            self._cancel_event = _th.Event()
            self.terminated = False
            self.grace_waits = 0

        def isRunning(self):
            return not self.terminated

        def wait(self, ms):
            if not self.terminated:
                self.grace_waits += 1
            return False                # процесс не умер за окно

        def terminate(self):
            self.terminated = True

    w = _StubbornWorker()
    mod._LIVE_CALL_WORKERS.add(w)
    try:
        # Укороченные окна — тест не ждёт реальные 5 с.
        monkeypatch.setattr(mod, "_CANCEL_GRACE_MS", 30)
        monkeypatch.setattr(mod, "_DRAIN_BUDGET_MS", 30)
        monkeypatch.setattr(mod, "_DRAIN_PER_THREAD_MS", 10)
        mod._drain_live_call_workers()
        assert w._cancel_event.is_set()
        assert w.terminated             # эскалация после grace-окна
        assert not w.isRunning()        # чистый выход
    finally:
        mod._LIVE_CALL_WORKERS.discard(w)


def test_close_detaches_worker_between_done_and_finished(monkeypatch):
    """done доставлен, run() ещё не вернулся: воркер остаётся в ведении
    вида до 'finished', close() отцепляет его — поток доживает без parent."""
    import threading as _th
    import time as _t
    import ui.views.diagnostics_by_type_view as mod

    from core.maintenance_manager import CallWorker as RealCallWorker

    release = _th.Event()
    results = []

    class _GapWorker(RealCallWorker):
        def run(self):
            # done уходит изнутри run(), поток жив до 'finished'
            self.done.emit({"ok": True})
            release.wait(10)

    store_view, _store = _make_view(
        monkeypatch, "usb_flash", device_type="SSD", patch_msgbox=True)
    monkeypatch.setattr(mod, "CallWorker", _GapWorker)
    store_view.set_device("/dev/sda")
    store_view._call_async(lambda: {"ok": True}, results.append)
    w = store_view._workers[0]

    deadline = _t.monotonic() + 5
    while not results and _t.monotonic() < deadline:
        QApplication.processEvents()
        _t.sleep(0.02)
    assert results == [{"ok": True}]    # done уже доставлен
    assert w.isRunning()                # а поток ещё работает
    assert w in store_view._workers     # владение — по finished, не по done

    store_view.close()
    assert w.parent() is None           # отцеплен — доживёт без parent
    assert w.isRunning()
    release.set()
    assert w.wait(5000)
    store_view.deleteLater()


# ---------------------------------------------------------------------------
# Блок «Канал передачи данных (SATA)»
# ---------------------------------------------------------------------------

def test_iface_group_visibility_by_kind(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert not view._iface_group.isHidden()
    view.deleteLater()

    view, _ = _make_view(monkeypatch, "ssd", device_type="SSD")
    view.set_device("/dev/sda")
    assert not view._iface_group.isHidden()
    view.deleteLater()

    view, _ = _make_view(monkeypatch, "nvme", device_type="NVMe")
    view.set_device("/dev/sda")
    assert view._iface_group.isHidden()
    view.deleteLater()


def test_iface_hint_shown_for_e2e_crc(monkeypatch):
    from core.device_state_store import SmartAttributeSnapshot
    attrs = [
        SmartAttributeSnapshot(attr_id=184, name="End-to-End_Error",
                               value=99, worst=99, threshold=0, raw=7),
        SmartAttributeSnapshot(attr_id=199, name="UDMA_CRC_Error_Count",
                               value=200, worst=200, threshold=0, raw=3),
    ]
    view, _ = _make_view(monkeypatch, "hdd", snap_fields={"smart_attributes": attrs})
    view.set_device("/dev/sda")
    assert not view._iface_hint.isHidden()
    assert "E2E" in view._iface_hint.text()
    view.deleteLater()


def test_iface_hint_hidden_when_counters_zero(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert view._iface_hint.isHidden()
    view.deleteLater()


def test_iface_controls_disabled_without_link(monkeypatch):
    import ui.views.diagnostics_by_type_view as mod
    monkeypatch.setattr(
        mod.ata_link, "link_info",
        lambda d: {"ata": None, "link": None, "speed": None,
                   "speed_limit": None, "hw_speed_limit": None,
                   "queue_depth": None})
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert not view._btn_iface_qd1.isEnabled()
    assert not view._btn_iface_qd_restore.isEnabled()
    assert "не найден" in view._iface_info.text()
    view.deleteLater()


def test_iface_check_done_populates_details(monkeypatch):
    """Строки журнала со сбоями канала → свёрнутые подробности карточки,
    вердикт — attention (правило 5 judge_link)."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_iface_check_done({
        "ok": True,
        "info": {"ata": "7", "link": "link7", "speed": "6.0 Gbps",
                 "speed_limit": "6.0 Gbps", "queue_depth": 31},
        "kernel_lines": ["ata7.00: hard resetting link"],
    })
    assert "hard resetting link" in view._iface_card.details_text()
    assert view._iface_card.result_level() == "attention"
    view.deleteLater()


def test_iface_check_done_no_errors_ok(monkeypatch):
    """Чистый журнал и линк на лимите → вердикт ok, подробностей нет."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_iface_check_done({
        "ok": True,
        "info": {"ata": "7", "link": "link7", "speed": "6.0 Gbps",
                 "speed_limit": "6.0 Gbps", "queue_depth": 31},
        "kernel_lines": [],
    })
    assert view._iface_card.result_level() == "ok"
    assert view._iface_card.details_text() == ""
    view.deleteLater()


def test_iface_e2e_only_hint_mentions_backup(monkeypatch):
    """184 > 0 без CRC: подсказка не винит только кабель — есть бэкап."""
    from core.device_state_store import SmartAttributeSnapshot
    attrs = [
        SmartAttributeSnapshot(attr_id=184, name="End-to-End_Error",
                               value=99, worst=99, threshold=0, raw=2),
    ]
    view, _ = _make_view(monkeypatch, "hdd", snap_fields={"smart_attributes": attrs})
    view.set_device("/dev/sda")
    assert not view._iface_hint.isHidden()
    assert "резервн" in view._iface_hint.text()
    view.deleteLater()


def _qd_done(view, res, device, restore=False):
    """Вызов обработчика как от ЖИВОГО запроса: токен выдаётся из pending,
    ident — как у реального запроса (diskseq/serial на момент запуска)."""
    token = view._iface_qd_pending.get(device)
    if token is None:
        token = object()
        view._iface_qd_pending[device] = token
    ident = view._iface_conn_ids(device)
    view._on_iface_qd_done(res, device, token, ident, restore=restore)


def test_iface_qd_cap_stores_original_once(monkeypatch):
    """Повторное ограничение не затирает исходную глубину (P2-фикс)."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    _qd_done(view, {"ok": True, "depth": 1, "prev_depth": 31}, "/dev/sda")
    assert view._iface_saved_qd_for("/dev/sda") == 31
    # Второй cap: prev_depth уже 1 — исходное 31 должно сохраниться
    _qd_done(view, {"ok": True, "depth": 1, "prev_depth": 1}, "/dev/sda")
    assert view._iface_saved_qd_for("/dev/sda") == 31
    view.deleteLater()


def test_iface_qd_cap_replaces_foreign_record(monkeypatch):
    """Cap нового диска перезаписывает запись с доказуемо чужой
    идентичностью (другой diskseq) — иначе его исходник потерян (P2)."""
    view, _ = _make_view(monkeypatch, "hdd")
    ident = ("42", "S1")   # не из /sys: на машине без sda diskseq пуст
    monkeypatch.setattr(view, "_iface_conn_ids", lambda device: ident)
    view.set_device("/dev/sda")
    view._iface_saved_qd["/dev/sda"] = (("other-seq", ""), 8)
    _qd_done(view, {"ok": True, "depth": 1, "prev_depth": 31}, "/dev/sda")
    assert view._iface_saved_qd["/dev/sda"] == (ident, 31)
    view.deleteLater()


def test_iface_saved_qd_for_rejects_changed_conn_id(monkeypatch):
    """Замена диска без события removal: другой diskseq → запись чужая."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._iface_saved_qd["/dev/sda"] = (("old-diskseq", ""), 8)
    # _iface_conn_ids читает реальный diskseq — он отличается от метки
    assert view._iface_saved_qd_for("/dev/sda") is None
    view.deleteLater()


def test_iface_qd_restore_clears_saved(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._iface_saved_qd["/dev/sda"] = (view._iface_conn_ids("/dev/sda"), 31)
    _qd_done(view, {"ok": True, "depth": 31}, "/dev/sda", restore=True)
    assert "/dev/sda" not in view._iface_saved_qd
    view.deleteLater()


def test_iface_qd_saved_survives_device_switch(monkeypatch):
    """Запись в sysfs переживает смену диска — восстановление должно
    помнить исходное значение (P2-фикс)."""
    import core.device_capabilities as dc
    import ui.views.diagnostics_by_type_view as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(dc, "detect", lambda *a, **kw: _caps("hdd"))
    monkeypatch.setattr(mod, "CallWorker", _SyncWorker)
    monkeypatch.setattr(mod.ata_link, "link_info", lambda device: {"ata": "1"})
    store = DeviceStateStore()
    for p, s in (("/dev/sda", "SA"), ("/dev/sdb", "SB")):
        store._devices[p] = DeviceSnapshot(
            path=p, model="M", serial=s, capacity_bytes=1,
            device_type="HDD")
    view = mod.DiagnosticsByTypeView(store, helper_path="/tmp/fake-helper")
    view.set_device("/dev/sda")
    _qd_done(view, {"ok": True, "depth": 1, "prev_depth": 8}, "/dev/sda")
    view.set_device("/dev/sdb")   # ушли
    view.set_device("/dev/sda")   # вернулись — исходник не потерян
    assert view._iface_saved_qd_for("/dev/sda") == 8
    assert view._btn_iface_qd_restore.isEnabled()
    view.deleteLater()


def test_iface_qd_stale_reply_still_saves_depth(monkeypatch):
    """Ответ helper'а после смены диска всё равно сохраняет prev_depth —
    запись в sysfs уже случилась (P2-фикс)."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    token = object()
    view._iface_qd_pending["/dev/sda"] = token
    view.set_device("/dev/sdb")   # ушли до ответа helper'а
    view._on_iface_qd_done(
        {"ok": True, "depth": 1, "prev_depth": 8}, "/dev/sda", token,
        ("9", "S1"), restore=False)
    assert view._iface_saved_qd["/dev/sda"] == (("9", "S1"), 8)
    view.deleteLater()


def test_iface_qd_replaced_disk_does_not_inherit(monkeypatch):
    """Диск-заместитель на том же /dev не наследует чужую очередь."""
    view, store = _make_view(monkeypatch, "hdd")  # serial S1
    view.set_device("/dev/sda")
    view._iface_saved_qd["/dev/sda"] = (("9", "S1"), 8)
    # Диск заменён на том же пути: removal инвалидирует запись
    view._on_device_removed("/dev/sda")
    from core.device_state_store import DeviceSnapshot
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M2", serial="S2", capacity_bytes=1,
        device_type="HDD")
    view.set_device("/dev/sda")
    assert "/dev/sda" not in view._iface_saved_qd
    assert not view._btn_iface_qd_restore.isEnabled()
    view.deleteLater()


def test_iface_qd_invalidated_reply_ignored(monkeypatch):
    """Поздний ответ запроса, инвалидированного removal, не мутирует
    состояние и не снимает pending нового запроса (P2-фикс)."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    old_token = object()
    view._iface_qd_pending["/dev/sda"] = old_token
    view._on_device_removed("/dev/sda")   # pending снят
    new_token = object()
    view._iface_qd_pending["/dev/sda"] = new_token  # новый запрос
    # Поздний ответ старого запроса — должен быть проигнорирован
    view._on_iface_qd_done(
        {"ok": True, "depth": 1, "prev_depth": 8}, "/dev/sda", old_token,
        ("", "S1"), restore=False)
    assert view._iface_qd_pending["/dev/sda"] is new_token
    assert "/dev/sda" not in view._iface_saved_qd
    view.deleteLater()


def test_iface_qd_empty_id_record_not_served(monkeypatch):
    """Запись без единого идентификатора (cap до опроса SMART и без
    diskseq) неотличима от записи заместителя — не отдаётся (P2-фикс)."""
    view, store = _make_view(
        monkeypatch, "hdd", snap_fields={"serial": ""})
    view.set_device("/dev/sda")
    # Запрос пошёл с пустым ident (ни diskseq, ни serial ещё не известны)
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("", ""))
    token = object()
    view._iface_qd_pending["/dev/sda"] = token
    view._on_iface_qd_done(
        {"ok": True, "depth": 1, "prev_depth": 31}, "/dev/sda", token,
        ("", ""), restore=False)
    assert view._iface_saved_qd["/dev/sda"] == (("", ""), 31)
    # Запись без единого идентификатора неотличима от записи заместителя —
    # глубину не отдаём ни при каком последующем ident.
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("", "S1"))
    assert view._iface_saved_qd_for("/dev/sda") is None


def test_iface_qd_serial_then_diskseq_merges_record(monkeypatch):
    """serial → diskseq переход: принадлежность по serial сохраняется,
    запись дополняется seq; чужой seq её отторгает."""
    view, _store = _make_view(monkeypatch, "hdd", snap_fields={"serial": "S1"})
    view._iface_saved_qd["/dev/sda"] = (("", "S1"), 31)
    # Появился diskseq при том же serial — принадлежность доказана, seq
    # дописывается в запись.
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("9", "S1"))
    assert view._iface_saved_qd_for("/dev/sda") == 31
    assert view._iface_saved_qd["/dev/sda"] == (("9", "S1"), 31)
    # Тот же serial, но другой diskseq — подключение другое, запись чужая.
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("8", "S1"))
    assert view._iface_saved_qd_for("/dev/sda") is None


def test_iface_qd_serial_refreshed_on_device_updated(monkeypatch):
    """device_updated освежает serial записи, пока seq доказывает
    принадлежность — иначе при пропадании seq запись станет unknown."""
    view, store = _make_view(monkeypatch, "hdd", snap_fields={"serial": "LIVE"})
    view.set_device("/dev/sda")
    view._iface_saved_qd["/dev/sda"] = (("9", "CACHED"), 31)
    ids = ["9"]
    monkeypatch.setattr(
        view, "_iface_conn_ids",
        lambda d: (ids[0], "LIVE"))
    view._on_device_updated(store.device("/dev/sda"))
    assert view._iface_saved_qd["/dev/sda"] == (("9", "LIVE"), 31)
    # seq пропал — свежий serial продолжает доказывать принадлежность.
    ids[0] = ""
    assert view._iface_saved_qd_for("/dev/sda") == 31
    view.deleteLater()


def test_iface_qd_refresh_for_unselected_device(monkeypatch):
    """device_updated освежает запись и для невыбранного диска (P2-фикс)."""
    view, store = _make_view(monkeypatch, "hdd", snap_fields={"serial": "LIVE"})
    from core.device_state_store import DeviceSnapshot
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", model="B", serial="B1", device_type="HDD",
        capacity_bytes=1)
    view.set_device("/dev/sdb")
    view._iface_saved_qd["/dev/sda"] = (("9", "CACHED"), 31)
    monkeypatch.setattr(
        view, "_iface_conn_ids",
        lambda d: ("9", "LIVE") if d == "/dev/sda" else ("", "B1"))
    view._on_device_updated(store.device("/dev/sda"))
    assert view._iface_saved_qd["/dev/sda"] == (("9", "LIVE"), 31)
    view.deleteLater()


def test_iface_qd_refined_serial_keeps_record(monkeypatch):
    """Устаревший serial из кэша + совпадающий diskseq: seq доказывает
    принадлежность — serial-расхождение запись не ломает."""
    view, _store = _make_view(monkeypatch, "hdd", snap_fields={"serial": "LIVE"})
    view._iface_saved_qd["/dev/sda"] = (("9", "CACHED"), 31)
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("9", "LIVE"))
    assert view._iface_saved_qd_for("/dev/sda") == 31
    # serial в записи освежается актуальным — остаётся резервной
    # идентичностью на случай недоступности diskseq.
    assert view._iface_saved_qd["/dev/sda"] == (("9", "LIVE"), 31)
    # diskseq пропал: свежий serial продолжает доказывать принадлежность.
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("", "LIVE"))
    assert view._iface_saved_qd_for("/dev/sda") == 31


def test_iface_qd_no_common_id_not_served(monkeypatch):
    """Сохранён seq без serial, текущее — только serial: общих полей нет,
    глубина заменителю не отдаётся."""
    view, _store = _make_view(monkeypatch, "hdd", snap_fields={"serial": "REPL"})
    view._iface_saved_qd["/dev/sda"] = (("9", ""), 31)
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("", "REPL"))
    assert view._iface_saved_qd_for("/dev/sda") is None
    view.deleteLater()


def test_iface_qd_cap_blocked_when_relation_unknown(monkeypatch):
    """Неопределённая принадлежность записи: повторное ограничение
    блокируется до вызова helper, исходная глубина сохраняется."""
    view, _store = _make_view(monkeypatch, "hdd", snap_fields={"serial": "S1"})
    view.set_device("/dev/sda")
    view._iface_saved_qd["/dev/sda"] = (("9", "CACHED"), 31)
    # seq устройства перестал читаться, serial уточнился: общих полей нет
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("", "S1"))
    calls = []
    monkeypatch.setattr(
        view, "_call_async", lambda fn, on_done, cancel_event=None:
            calls.append(fn))
    view._on_iface_qd1()
    assert calls == []
    assert view._iface_saved_qd["/dev/sda"] == (("9", "CACHED"), 31)
    assert "/dev/sda" not in view._iface_qd_pending
    view.deleteLater()


def test_iface_qd_cap_blocked_without_any_id(monkeypatch):
    """Ни diskseq, ни serial: ограничение невозможно привязать к
    подключению — helper не вызывается (P2-фикс)."""
    view, _store = _make_view(monkeypatch, "hdd", snap_fields={"serial": ""})
    view.set_device("/dev/sda")
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("", ""))
    calls = []
    monkeypatch.setattr(
        view, "_call_async", lambda fn, on_done, cancel_event=None:
            calls.append(fn))
    view._on_iface_qd1()
    assert calls == []
    assert "/dev/sda" not in view._iface_qd_pending
    assert "/dev/sda" not in view._iface_saved_qd
    view.deleteLater()


def test_iface_check_done_kernel_lines_kept_in_details(monkeypatch):
    """Все строки журнала ядра попадают в подробности карточки —
    сырой вывод не теряется (D3)."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    lines = ["ata7.00: hard resetting link",
             "ata7.00: failed command: READ FPDMA QUEUED"]
    view._on_iface_check_done({
        "ok": True,
        "info": {"ata": "7", "link": "link7", "speed": "6.0 Gbps",
                 "speed_limit": "6.0 Gbps", "queue_depth": 31},
        "kernel_lines": lines,
    })
    text = view._iface_card.details_text()
    for ln in lines:
        assert ln in text
    assert view._iface_card.result_level() == "attention"
    view.deleteLater()


# ---------------------------------------------------------------------------
# Seek-тест, AAM, области/безопасность, refresh — уровень Victoria
# ---------------------------------------------------------------------------

def test_seek_group_visible_hdd_hidden_nvme(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert not view._seek_group.isHidden()
    assert not view._areas_group.isHidden()
    view.deleteLater()
    view2, _ = _make_view(monkeypatch, "nvme")
    view2.set_device("/dev/sda")
    assert view2._seek_group.isHidden()
    assert view2._areas_group.isHidden()
    view2.deleteLater()


def test_seek_done_shows_stats(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_seek_done({
        "ok": True, "count": 200, "errors": 0,
        "min_ms": 0.4, "avg_ms": 8.2, "p50_ms": 7.9,
        "p95_ms": 12.0, "max_ms": 21.0})
    assert "медиана" in view._seek_result.text()
    assert "в норме" in view._seek_result.text()
    view._on_seek_done({"ok": True, "count": 200, "errors": 0,
                        "min_ms": 0.4, "avg_ms": 40.0, "p50_ms": 7.0,
                        "p95_ms": 90.0, "max_ms": 120.0})
    assert "разброс" in view._seek_result.text()
    view.deleteLater()


def test_seek_done_error(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_seek_done({"ok": False, "error": "open_failed"})
    assert "open_failed" in view._seek_status.text()
    view.deleteLater()


def test_aam_get_done_states(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_iface_aam_get_done({"ok": True, "supported": True, "level": 128})
    assert "128" in view._iface_aam.text()
    view._on_iface_aam_get_done({"ok": True, "supported": False})
    assert "не поддерживается" in view._iface_aam.text()
    view._on_iface_aam_get_done({"ok": False})
    assert "не удалось" in view._iface_aam.text()
    view.deleteLater()


def test_aam_set_done(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_iface_aam_set_done({"ok": True}, 254)
    assert "254" in view._iface_aam.text()
    view._on_iface_aam_set_done({"ok": False}, 254)
    assert "не удалось" in view._aam_status.text().lower()
    view.deleteLater()


def test_areas_done_formats(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._on_areas_done({
        "ok": True,
        "hpa": {"available": True, "enabled": False},
        "dco": {"available": True},
        "security": {"available": True, "supported": True,
                     "enabled": False, "locked": False,
                     "frozen": True, "expired": False}})
    t = view._areas_text.text()
    assert "HPA: выключен" in t
    assert "заморожен" in t
    view._on_areas_done({
        "ok": True,
        "hpa": {"available": True, "enabled": True,
                "max_current": 100, "max_native": 200},
        "dco": {"available": False},
        "security": {"available": True, "supported": True,
                     "enabled": True, "locked": True,
                     "frozen": False, "expired": False}})
    t = view._areas_text.text()
    assert "ВКЛЮЧЁН" in t and "ЗАБЛОКИРОВАН" in t and "PC-3000" in t
    view.deleteLater()


def test_refresh_button_after_done_scan(monkeypatch, tmp_path):
    """Кнопка refresh видна после завершённого скана с медленными
    блоками; клик → подтверждение → helper refresh-run с serial."""
    # Не смотреть на настоящий /dev/sda: он может быть системным.
    from core import mount_guard
    monkeypatch.setattr(mount_guard, "get_mount_points", lambda _d: [])
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert view._refresh_box.button.isHidden()
    view._scan_buckets = [0, 0, 0, 5, 3, 1, 0]
    view._scan_finished = True
    view._update_scan_controls()
    assert not view._refresh_box.button.isHidden()
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append(fn))
    view._refresh_box.start()
    assert len(calls) == 1
    view._refresh_box.on_done(
        {"ok": True, "refreshed": 9, "failed": 0, "truncated": False},
        "/dev/sda")
    assert "9" in view._refresh_box.status.text()
    view.deleteLater()


def test_refresh_refused_without_serial(monkeypatch):
    view, store = _make_view(monkeypatch, "hdd", snap_fields={"serial": ""})
    view.set_device("/dev/sda")
    view._scan_buckets = [0, 0, 0, 1, 0, 0, 0]
    view._scan_finished = True
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append(fn))
    view._refresh_box.start()
    assert calls == []
    assert "Серийник" in view._refresh_box.status.text()
    view.deleteLater()


def test_refresh_reply_for_other_device_ignored(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._refresh_box.on_done({"ok": True, "refreshed": 5}, "/dev/sdb")
    assert view._refresh_box.status.isHidden() or \
        "5" not in view._refresh_box.status.text()
    view.deleteLater()


def test_device_switch_resets_victoria_controls(monkeypatch):
    """A→B: чужие результаты AAM/seek/areas/refresh не должны
    показываться под именем нового диска; кнопки разблокированы."""
    from core.device_state_store import DeviceSnapshot
    view, store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._btn_seek.setEnabled(False)
    view._seek_status.set_status("info", "Измеряю задержки seek…")
    view._seek_result.setText("Обращений: 200")
    view._iface_aam.setText("AAM: 128 — самый тихий")
    view._areas_text.setText("ATA Security: включён")
    view._refresh_box.button.setEnabled(False)
    view._refresh_box.status.setVisible(True)
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", serial="S2", device_type="HDD")
    view.set_device("/dev/sdb")
    assert view._btn_seek.isEnabled()
    assert view._seek_result.text() == ""
    assert "не опрашивался" in view._iface_aam.text()
    assert view._areas_text.text() == "Сведения не запрашивались"
    assert view._refresh_box.button.isEnabled()
    assert view._refresh_box.status.isHidden()
    view.deleteLater()


def test_refresh_aborted_shown_as_warning(monkeypatch):
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._refresh_box.on_done(
        {"ok": True, "refreshed": 0, "failed": 0, "aborted": True,
         "blocks": 10}, "/dev/sda")
    assert view._refresh_box.status.level() == "warn"
    assert "остановлено" in view._refresh_box.status.text().lower()
    view._refresh_box.on_done(
        {"ok": True, "refreshed": 3, "failed": 7, "blocks": 10}, "/dev/sda")
    assert view._refresh_box.status.level() == "warn"
    assert "3 из 10" in view._refresh_box.status.text()
    view._refresh_box.on_done(
        {"ok": True, "refreshed": 0, "failed": 10, "blocks": 10}, "/dev/sda")
    assert view._refresh_box.status.level() == "error"
    view.deleteLater()


def test_seek_running_survives_device_roundtrip(monkeypatch):
    """A→B→A с незавершённым seek: кнопка остаётся выключенной,
    второй конкурирующий тест не запускается."""
    from core.device_state_store import DeviceSnapshot
    view, store = _make_view(monkeypatch, "hdd")
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append((fn, on_done)))
    view.set_device("/dev/sda")
    n0 = len(calls)  # set_device запускает свои асинхронные опросы
    view._on_seek()
    assert len(calls) == n0 + 1
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", serial="S2", device_type="HDD")
    view.set_device("/dev/sdb")
    assert view._btn_seek.isEnabled()  # на B теста нет
    # вариант 1: ответ приходит, пока выбран другой диск —
    # реестр освобождается, но результат не рисуется под чужим именем
    seek_cb = calls[n0][1]
    seek_cb({"ok": True, "count": 10, "errors": 0,
             "min_ms": 1, "avg_ms": 5, "p50_ms": 5,
             "p95_ms": 6, "max_ms": 7})
    assert "/dev/sda" not in view._seek_running
    assert view._seek_result.text() == ""
    view.set_device("/dev/sda")
    assert view._btn_seek.isEnabled()  # реестр освобождён — можно снова
    # вариант 2: ответ приходит после возврата на A — отображается
    n1 = len(calls)
    view._on_seek()
    assert len(calls) == n1 + 1
    assert not view._btn_seek.isEnabled()
    calls[n1][1]({"ok": True, "count": 10, "errors": 0,
                  "min_ms": 1, "avg_ms": 5, "p50_ms": 5,
                  "p95_ms": 6, "max_ms": 7})
    assert view._btn_seek.isEnabled()
    assert "медиана" in view._seek_result.text()
    n2 = len(calls)
    view._on_seek()
    assert len(calls) == n2 + 1  # теперь можно
    view.deleteLater()


def test_seek_result_dropped_for_replacement_disk(monkeypatch):
    """Замена диска на том же пути БЕЗ события удаления: токен снимается,
    кнопка возвращается, но чужой результат не отображается."""
    from core.device_state_store import DeviceSnapshot
    view, store = _make_view(monkeypatch, "hdd")
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append((fn, on_done)))
    # diskseq подменяем — на тестовой машине /dev/sda реальный
    ids = {"seq": "7"}
    monkeypatch.setattr(
        view, "_iface_conn_ids",
        lambda d: (ids["seq"], (store.device(d).serial
                                if store.device(d) else "")))
    view.set_device("/dev/sda")
    n0 = len(calls)
    view._on_seek()
    assert len(calls) == n0 + 1
    seek_cb = calls[n0][1]
    # заместитель: тот же /dev/sda, другой diskseq — без device_removed
    ids["seq"] = "9"
    store.publish_snapshot(DeviceSnapshot(
        path="/dev/sda", serial="REPLACEMENT", device_type="HDD"))
    view.set_device("/dev/sda")
    seek_cb({"ok": True, "count": 10, "errors": 0,
             "min_ms": 1, "avg_ms": 5, "p50_ms": 5,
             "p95_ms": 6, "max_ms": 7})
    assert "/dev/sda" not in view._seek_running  # токен снят
    assert view._btn_seek.isEnabled()            # retry возможен
    assert view._seek_result.text() == ""        # чужой результат не показан
    view.deleteLater()


def test_seek_controls_reset_on_devices_cleared(monkeypatch):
    """clear_all с незавершённым seek: кнопка и статус сброшены,
    поздний done отброшен по токену."""
    view, store = _make_view(monkeypatch, "hdd")
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append((fn, on_done)))
    view.set_device("/dev/sda")
    n0 = len(calls)
    view._on_seek()
    seek_cb = calls[n0][1]
    store.clear_all()
    assert view._btn_seek.isEnabled()
    assert view._seek_result.text() == ""
    seek_cb({"ok": True, "count": 10, "errors": 0,
             "min_ms": 1, "avg_ms": 5, "p50_ms": 5,
             "p95_ms": 6, "max_ms": 7})
    assert view._seek_result.text() == ""
    view.deleteLater()


def test_seek_rejected_result_finishes_displayed_state(monkeypatch):
    """Отброшенный ответ: статус завершён с причиной, а не «Измеряю…»."""
    view, store = _make_view(monkeypatch, "hdd")
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append(on_done))
    ids = {"v": ("7", "S1")}
    monkeypatch.setattr(
        view, "_iface_conn_ids", lambda d: ids["v"])
    view.set_device("/dev/sda")
    view._on_seek()
    cb = calls[-1]
    ids["v"] = ("9", "S2")  # замена без set_device
    cb({"ok": True, "count": 5, "errors": 0, "p50_ms": 5, "p95_ms": 6})
    assert view._btn_seek.isEnabled()
    assert view._seek_status.level() == "warn"
    assert "отброшен" in view._seek_status.text()
    assert view._seek_result.text() == ""
    view.deleteLater()


def test_seek_empty_ids_result_accepted(monkeypatch):
    """Без diskseq и serial проверка идентичности пропускается —
    ошибки open_failed доходят до пользователя."""
    view, _ = _make_view(monkeypatch, "hdd")
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append(on_done))
    monkeypatch.setattr(view, "_iface_conn_ids", lambda d: ("", ""))
    view.set_device("/dev/sda")
    view._on_seek()
    calls[-1]({"ok": False, "error": "open_failed"})
    assert "open_failed" in view._seek_status.text()
    # успех без доказанной принадлежности — не показывается
    n = len(calls)
    view._on_seek()
    calls[-1]({"ok": True, "count": 5, "errors": 0, "p50_ms": 5,
               "p95_ms": 6})
    assert view._seek_status.level() == "warn"
    assert view._seek_result.text() == ""
    view.deleteLater()


def test_new_scan_hides_previous_refresh_status(monkeypatch):
    """Ревью 4aa12e8: запуск нового скана прячет старый результат refresh."""
    view, _store = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    view._refresh_box.status.setVisible(True)
    view._refresh_box.status.set_status("ok", "Перезаписано 3 блоков")
    view._on_scan_started({"ok": True})
    assert view._refresh_box.status.isHidden()
    view.deleteLater()


def test_refresh_blocked_in_auto_mode(monkeypatch):
    """Refresh — деструктивная перезапись блоков: в автоматическом режиме
    отказывает до подтверждающего диалога и вызова helper'а."""
    view, _store = _make_view(monkeypatch, "hdd", op_mode_mgr=_AutoModeMgr())
    view.set_device("/dev/sda")
    view._scan_buckets = [0, 0, 0, 5, 3, 1, 0]
    view._scan_finished = True
    view._update_scan_controls()
    calls = []
    monkeypatch.setattr(
        view, "_call_async",
        lambda fn, on_done, cancel_event=None: calls.append(fn))
    view._refresh_box.start()
    assert calls == []
    assert "ручном режиме" in view._refresh_box.status.text()
    view.deleteLater()


def test_iface_journal_scan_single_flight(monkeypatch):
    """_iface_journal_pending живёт на view (не делегируется панели):
    повторный запрос до ответа предыдущего не ставится."""
    _DeferredWorker.instances = []
    view, _store = _make_view_deferred(
        monkeypatch, "hdd", {"/dev/sda": dict(model="M", serial="S1")})
    view.set_device("/dev/sda")
    baseline = len(_DeferredWorker.instances)
    view._on_iface_scan()   # запрос 1 — ставится
    view._on_iface_scan()   # отбрасывается single-flight
    assert len(_DeferredWorker.instances) == baseline + 1
    # Ответ владельца освобождает слот — следующий запрос ставится.
    _DeferredWorker.instances[-1].done.emit({"ok": False})
    _DeferredWorker.instances[-1].finished.emit()
    view._on_iface_scan()
    assert len(_DeferredWorker.instances) == baseline + 2
    view.deleteLater()


# ---------------------------------------------------------------------------
# D4: структура вкладки — «Что с диском сейчас» и «Дополнительно»
# ---------------------------------------------------------------------------

class _FakeHistory:
    """Минимальная подмена HistoryStore для блока «Что с диском сейчас»."""

    def __init__(self, rows):
        self._rows = rows

    def checks(self, device, kind=None, limit=100, media_mark=None):
        return list(self._rows)


def test_now_block_verdict_and_last_check(monkeypatch):
    """Вердикт health_status → уровень карточки + дата последней
    проверки из истории."""
    hist = _FakeHistory([{"started_at": "2026-12-20T14:35:00+00:00",
                          "kind": "interface_test", "result": "passed"}])
    view, _ = _make_view(monkeypatch, "hdd",
                         snap_fields={"health_status": "Good"},
                         history_store=hist)
    view.set_device("/dev/sda")
    assert not view._now_group.isHidden()
    assert view._now_card.result_level() == "ok"
    assert "Всё хорошо" in view._now_card.result_text()
    from core.freshness import local_time
    shown = local_time("2026-12-20T14:35:00+00:00")  # в базе UTC, на экране местное
    assert shown in view._now_card.result_text()
    view.deleteLater()


def test_now_block_bad_health_and_no_history(monkeypatch):
    """Bad → problem; без записей в истории — «ещё не проверялся»."""
    view, _ = _make_view(monkeypatch, "hdd",
                         snap_fields={"health_status": "Bad"},
                         history_store=_FakeHistory([]))
    view.set_device("/dev/sda")
    assert view._now_card.result_level() == "problem"
    assert "не проверялся" in view._now_card.result_text()
    view.deleteLater()


def test_now_block_updates_on_device_updated(monkeypatch):
    """Уточнение снимка меняет вердикт сводки."""
    from core.device_state_store import DeviceSnapshot

    view, store = _make_view(monkeypatch, "hdd",
                             snap_fields={"health_status": "Good"},
                             history_store=_FakeHistory([]))
    view.set_device("/dev/sda")
    assert view._now_card.result_level() == "ok"
    store.publish_snapshot(DeviceSnapshot(
        path="/dev/sda", serial="S1", device_type="HDD",
        health_status="Caution"))
    QApplication.processEvents()
    assert view._now_card.result_level() == "attention"
    assert "Нужно внимание" in view._now_card.result_text()
    view.deleteLater()


def test_extra_collapsed_by_default_hdd(monkeypatch):
    """«Дополнительно» (HPA/DCO + AAM) видно для HDD, но свёрнуто."""
    view, _ = _make_view(monkeypatch, "hdd")
    view.set_device("/dev/sda")
    assert not view._extra_group.isHidden()
    assert not view._extra_group.is_expanded()
    view.deleteLater()


@pytest.mark.parametrize("kind,dtype", [
    ("nvme", "NVMe"), ("usb_flash", "SSD"), ("unknown", "Unknown")])
def test_extra_hidden_for_kinds_without_areas(monkeypatch, kind, dtype):
    """Там, где раньше не было блока областей, «Дополнительно» скрыто."""
    view, _ = _make_view(monkeypatch, kind, device_type=dtype)
    view.set_device("/dev/sda")
    assert view._extra_group.isHidden()
    view.deleteLater()


def test_fake_block_visible_without_expanding_extra(monkeypatch):
    """Флешка: «Проверка на подделку» на виду без раскрытия
    «Дополнительно» (сам блок «Дополнительно» скрыт — внутри пусто)."""
    view, _ = _make_view(monkeypatch, "usb_flash", device_type="SSD")
    view.set_device("/dev/sda")
    assert not view._fake_group.isHidden()
    assert view._extra_group.isHidden()
    view.deleteLater()


@pytest.mark.parametrize("where", ["view", "panel"])
def test_late_reply_from_deleted_worker_does_not_raise(where, monkeypatch):
    """Объект потока удалён раньше, чем дошёл done: исключение в слоте
    аварийно закрыло бы программу."""
    from types import SimpleNamespace
    import ui.views.diagnostics_by_type_view as mod
    from ui.widgets import surface_scan_panel as panel_mod

    class Sig:
        def __init__(self):
            self.slots = []

        def connect(self, fn):
            self.slots.append(fn)

    class Worker:
        deleted = False

        def __init__(self, fn, parent=None):
            self.done, self._finished = Sig(), Sig()

        @property
        def finished(self):
            if self.deleted:
                raise RuntimeError("wrapped C/C++ object has been deleted")
            return self._finished

        def start(self):
            pass

    owner_mod, call, live = (
        (mod, mod.DiagnosticsByTypeView._call_async, mod._LIVE_CALL_WORKERS)
        if where == "view" else
        (panel_mod, panel_mod.SurfaceScanPanel._own_call_async,
         panel_mod._LIVE_PANEL_WORKERS))
    monkeypatch.setattr(owner_mod, "CallWorker", Worker)
    owner, got = SimpleNamespace(_workers=[]), []
    call(owner, lambda: None, got.append)
    w = owner._workers[0]
    try:
        w.deleted = True
        w.done.slots[0]("ответ")
        assert got == ["ответ"]
    finally:
        live.discard(w)
