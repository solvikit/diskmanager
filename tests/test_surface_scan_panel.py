"""test_surface_scan_panel.py — SurfaceScanPanel как standalone-виджет.

Панель выделена из DiagnosticsByTypeView (стейт-машина там покрыта
test_diagnostics_by_type_view.py) — здесь только контракт, нужный
другим хостам (FSRepairView): устройство, caps, sync-воркер.
"""
from __future__ import annotations

import pytest


class _SyncSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *args):
        for s in self._slots:
            s(*args)


class _SyncWorker:
    def __init__(self, fn, parent=None):
        self._fn = fn
        self.done = _SyncSignal()
        self.finished = _SyncSignal()

    def start(self):
        self.done.emit(self._fn())
        self.finished.emit()


@pytest.fixture(autouse=True)
def _app():
    import sys
    from PyQt6.QtWidgets import QApplication

    return QApplication.instance() or QApplication(sys.argv)


@pytest.fixture
def panel(monkeypatch):
    """Панель с синхронным воркером (как _SyncWorker в diagnostics-тестах)."""
    import ui.widgets.surface_scan_panel as mod

    monkeypatch.setattr(mod, "CallWorker", _SyncWorker)
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from ui.widgets.surface_scan_panel import SurfaceScanPanel

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1",
        capacity_bytes=500_000_000_000, device_type="HDD")
    w = SurfaceScanPanel(store, helper_path="/tmp/fake-helper")
    yield w, store
    w.close()
    w.deleteLater()


def _caps(available=True, reason=""):
    from core.device_capabilities import Capability

    return Capability(available=available, reason=reason)


def test_set_device_resets_state_and_bumps_gen(panel):
    w, _store = panel
    w._scan_total = 10
    w.set_device("/dev/sda")
    assert w._device == "/dev/sda"
    assert w._scan_dev_gen >= 1
    assert w._scan_total == 0
    assert w._scan_status.text() == "Проверка не запускалась"


def test_capability_disables_start_with_reason(panel):
    w, _store = panel
    w.set_device("/dev/sda")
    w.set_capability(_caps(False, "usb_bridge"))
    assert not w._btn_scan_start.isEnabled()
    assert not w._scan_reason.isHidden()
    assert "USB" in w._scan_reason.text()


def test_capability_available_enables_start(panel):
    w, _store = panel
    w.set_device("/dev/sda")
    w.set_capability(_caps(True))
    assert w._btn_scan_start.isEnabled()
    assert w._scan_reason.isHidden()


def test_start_runs_helper_and_flips_to_running(panel, monkeypatch):
    import core.privileged_helper as ph

    calls = []
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda device, serial, **kw: calls.append((device, serial)) or {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})
    monkeypatch.setattr(
        "ui.widgets.surface_scan_panel._confirm_q",
        lambda *a, **kw: _mb_yes())
    w, _store = panel
    w.set_device("/dev/sda")
    w.set_capability(_caps(True))
    w._btn_scan_start.click()
    assert calls == [("/dev/sda", "S1")]
    assert w._scan_running
    assert w._btn_scan_stop.isEnabled() is False  # пока meta не подтвердила владельца
    assert "выполняется" in w._scan_status.text()


def _mb_yes():
    from PyQt6.QtWidgets import QMessageBox

    return QMessageBox.StandardButton.Yes


def test_own_worker_registry_used_without_host_call_async(panel):
    """Без host-call_async панель гоняет CallWorker через свой реестр."""
    import ui.widgets.surface_scan_panel as mod

    w, _store = panel
    w.set_device("/dev/sda")
    assert w._call_async_impl.__func__ is mod.SurfaceScanPanel._own_call_async \
        or w._call_async_impl == w._own_call_async


def test_bad_link_signal_forwarded(panel):
    w, _store = panel
    hits = []
    w.bad_link_clicked.connect(lambda: hits.append(1))
    w._bad_link.linkActivated.emit("repair")
    assert hits == [1]


def test_hide_stops_timer_and_bumps_gen(panel):
    w, _store = panel
    w.set_device("/dev/sda")
    w.show()
    w._scan_timer.start()
    gen = w._scan_dev_gen
    w.hide()
    assert not w._scan_timer.isActive()
    assert w._scan_dev_gen == gen + 1


# --- Ревью: кнопка «Стоп» гаснет при смене устройства ---------------

def test_device_switch_disables_stop(panel):
    w, _store = panel
    w.set_device("/dev/sda")
    w._scan_running = True
    w._scan_owner_confirmed = True
    w._update_scan_controls()
    assert w._btn_scan_stop.isEnabled()
    w.set_device("/dev/sdb")
    assert not w._btn_scan_stop.isEnabled()
    assert not w.is_running()


# --- Ревью: busy_checker блокирует старт -----------------------------

def test_busy_checker_disables_start(monkeypatch):
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _SyncWorker)
    busy = {"on": False}
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    w = mod.SurfaceScanPanel(
        store, busy_checker=lambda: busy["on"])
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        assert w._btn_scan_start.isEnabled()
        busy["on"] = True
        w.refresh_controls()
        assert not w._btn_scan_start.isEnabled()
    finally:
        w.close()
        w.deleteLater()


def test_multi_disk_reason_text(panel):
    from core.device_capabilities import Capability

    w, _store = panel
    w.set_capability(Capability(False, "multi_disk"))
    assert "несколько дисков" in w._scan_reason.text()
    assert not w._btn_scan_start.isEnabled()


# --- Ревью 64eb0e0: резерв старта не должен теряться -----------------

class _DeferredWorker:
    """Ответ приходит только при явном run() — модель отложенного вызова."""

    instances: list = []

    def __init__(self, fn, parent=None):
        self._fn = fn
        self.done = _SyncSignal()
        self.finished = _SyncSignal()
        _DeferredWorker.instances.append(self)

    def start(self):
        pass

    def run(self):
        self.done.emit(self._fn())
        self.finished.emit()


def _yes(*a, **kw):
    from PyQt6.QtWidgets import QMessageBox

    return QMessageBox.StandardButton.Yes


def test_start_reservation_released_after_hide(tmp_path, monkeypatch):
    """hide() не инвалидирует старт; ответ применяется, таймер не стартует."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(
        mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._btn_scan_start.click()
        assert w._scan_starting
        assert len(_DeferredWorker.instances) == 1

        w.show()
        w.hide()  # скрытие НЕ инвалидирует отправленный запрос
        _DeferredWorker.instances[0].run()

        assert not w._scan_starting   # резерв снят своим токеном
        assert w._scan_running        # успешный старт применён
        assert w.is_running()
        assert not w._scan_timer.isActive()  # но опрос на скрытом экране не идёт
    finally:
        w.close()
        w.deleteLater()


def test_failed_start_reenables_start_button(panel, monkeypatch):
    """Ошибка helper'а: резерв снят, кнопка Старт снова доступна."""
    import core.privileged_helper as ph
    import ui.widgets.surface_scan_panel as mod
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"error": "helper_not_found"})
    w, _store = panel
    w.set_device("/dev/sda")
    w.set_capability(Capability(True))
    w._btn_scan_start.click()
    assert not w._scan_starting
    assert w._btn_scan_start.isEnabled()


def test_stale_start_response_keeps_new_reservation(monkeypatch):
    """Старт на диске A → смена на B → старт B → ответ A не снимает резерв B."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"error": "auth_cancelled"})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    for dev in ("/dev/sda", "/dev/sdb"):
        store._devices[dev] = DeviceSnapshot(
            path=dev, model="M", serial="S", device_type="HDD")
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()                     # запрос A
        w.set_device("/dev/sdb")
        w.set_capability(Capability(True))
        w._on_scan_start()                     # запрос B
        assert len(_DeferredWorker.instances) == 2
        _DeferredWorker.instances[0].run()     # ответ A — протухший
        assert w._scan_starting                # резерв B не снят
        assert w.is_running()
        assert not w._btn_scan_start.isEnabled()
        _DeferredWorker.instances[1].run()     # ответ B — свой
        assert not w._scan_starting
        assert w._btn_scan_start.isEnabled()   # ошибка B → Старт ожил
    finally:
        w.close()
        w.deleteLater()


def test_late_start_response_does_not_revive_stopped_scan(
        tmp_path, monkeypatch):
    """Стоп до ответа старта: поздний ok от surface-scan-start не воскрешает."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_stop_via_helper", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()                       # запрос старта в полёте
        assert len(_DeferredWorker.instances) == 1
        # Статус до ack: резерв держится, running ещё не поднят —
        # остановить неподтверждённый запуск нельзя.
        f = tmp_path / "sda.S1.ndjson"
        f.write_text(_ndjson(_meta(total_blocks=4)), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        assert w._scan_starting
        assert not w._scan_running
        # Собственный ack применяет запуск — tracking с нуля.
        _DeferredWorker.instances[0].run()
        assert w._scan_running
        # Владелец подтверждается первым опросом (meta в файле).
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        assert w._scan_owner_confirmed
        # Пользователь останавливает — ответ stop ok.
        w._on_scan_stop()
        _DeferredWorker.instances[-1].run()
        assert not w._scan_running
        assert not w.is_running()
        assert w._btn_scan_start.isEnabled()
    finally:
        w.close()
        w.deleteLater()


def test_running_status_before_ack_preserves_pending(
        tmp_path, monkeypatch):
    """Статус running=True до ответа старта НЕ инвалидирует резерв:
    трекинг начинает только собственный ack."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()
        f = tmp_path / "sda.S1.ndjson"
        f.write_text(_ndjson(_meta(total_blocks=4)), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        assert w._scan_starting                  # резерв жив до ack
        assert not w._scan_running
        _DeferredWorker.instances[0].run()       # ack применяет запуск
        assert w._scan_running
        assert not w._scan_starting
    finally:
        w.close()
        w.deleteLater()


def _ndjson(*records) -> str:
    import json
    return "".join(json.dumps(r) + "\n" for r in records)


def _meta(device="/dev/sda", serial="S1", total_blocks=10):
    return {"kind": "meta", "device": device, "serial": serial,
            "total_blocks": total_blocks, "block_sectors": 2048,
            "logical": 512}


def test_running_status_before_ack_resets_file_tracking(tmp_path, monkeypatch):
    """Running-статус пришёл раньше ack: helper переиспользует файл
    результата — чтение должно идти с нуля, старые данные стёрты."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        # Прошлый прогон: ошибка чтения + done (finished=True).
        f.write_text(_ndjson(
            _meta(total_blocks=4),
            {"kind": "block", "lba": 0, "error": "read"},
            {"kind": "done", "elapsed_s": 3}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": False, "file": str(f)})
        assert w._scan_finished
        old_pos = w._scan_pos
        # Новый прогон: файл больше старого — без сброса чтение пошло бы
        # с old_pos и пережитки остались.
        f.write_text(_ndjson(
            _meta(total_blocks=10),
            *({"kind": "block", "lba": i * 2048, "ms": 1.0}
              for i in range(10))), encoding="utf-8")
        assert f.stat().st_size > old_pos

        w._on_scan_start()                       # ack в полёте
        # Статус до ack: резерв жив, трекинг не трогаем — старые данные
        # ещё видны, но смещение не смешивает прогоны (сброс сделает ack).
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        assert w._scan_starting
        assert not w._scan_running
        _DeferredWorker.instances[-1].run()            # ack — сброс трекинга
        assert w._scan_running
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        assert sum(w._scan_map.legend_counts()) == 10  # все блоки нового файла
        assert w._scan_map.legend_counts()[6] == 0     # старая ошибка стёрта
        assert not w._scan_finished
    finally:
        w.close()
        w.deleteLater()


def test_foreign_running_status_keeps_pending_start(tmp_path, monkeypatch):
    """running относится к чужому диску: резерв нашего старта сохраняется."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper", lambda *a, **kw: {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sdb.S2.ndjson"  # файл чужого диска
    f.write_text(_ndjson(
        _meta(device="/dev/sdb", serial="S2", total_blocks=4),
        {"kind": "block", "lba": 0, "ms": 1.0}), encoding="utf-8")
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()                       # наш старт в полёте
        assert w._scan_starting
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        assert w._scan_foreign or w._scan_busy_other
        assert w._scan_starting                  # резерв НЕ снят
        assert w.is_running()
        assert not w._btn_scan_start.isEnabled()
    finally:
        w.close()
        w.deleteLater()


def test_already_running_reconfirms_owner_and_enables_stop(
        tmp_path, monkeypatch):
    """Прошлый результат прочитан → конкурентный старт на том же пути с
    большим файлом → ack 'already_running' → после новой meta 'Стоп' жив."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": False, "error": "already_running"})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        # Прошлый прогон уже прочитан — офсет в конце старого файла.
        f.write_text(_ndjson(
            _meta(total_blocks=2),
            {"kind": "block", "lba": 0, "ms": 1.0},
            {"kind": "done", "elapsed_s": 2}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": False, "file": str(f)})
        # Конкурентный запуск: тот же путь, файл больше (новая meta в начале).
        f.write_text(_ndjson(
            _meta(total_blocks=10),
            *({"kind": "block", "lba": i * 2048, "ms": 1.0}
              for i in range(8))), encoding="utf-8")
        w._on_scan_start()                       # сброс курсора на старте
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        # Статус не поднимает running до ack — резерв сохранён.
        assert w._scan_starting
        assert not w._scan_running
        _DeferredWorker.instances[-1].run()      # ack already_running
        assert not w._scan_starting
        assert w._scan_timer.isActive()          # опрос продолжается
        # Следующий статус: running + наша meta → сессия наша, Стоп жив.
        w._on_scan_status({"ok": True, "running": True, "file": str(f)})
        assert w._scan_running
        assert w._scan_owner_confirmed
        assert w._btn_scan_stop.isEnabled()
    finally:
        w.close()
        w.deleteLater()


def test_unknown_running_keeps_polling_and_recovers(monkeypatch):
    """running без meta до ack: опрос продолжается, поздний already_running
    не гасит его — busy-состояние восстанавливается следующим статусом."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": False, "error": "already_running"})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()
        # Файла ещё нет — владелец неизвестен: резерв жив, опрос идёт.
        w._on_scan_status({"ok": True, "running": True,
                           "file": "/nonexistent/x.ndjson"})
        assert w._scan_starting
        assert w._scan_timer.isActive()
        _DeferredWorker.instances[0].run()       # ack already_running
        assert not w._scan_starting
        assert w._scan_timer.isActive()          # опрос не погас
        # Следующий статус: появилась чужая meta → busy_other.
        import tempfile, os, json as _j
        with tempfile.TemporaryDirectory() as td:
            ff = os.path.join(td, "sdb.S2.ndjson")
            with open(ff, "w", encoding="utf-8") as fh:
                fh.write(_ndjson(
                    _meta(device="/dev/sdb", serial="S2", total_blocks=4)))
            w._on_scan_status({"ok": True, "running": True, "file": ff})
        assert w._scan_busy_other
        assert not w._btn_scan_start.isEnabled()
    finally:
        w.close()
        w.deleteLater()


def test_late_ack_does_not_wipe_completed_results(tmp_path, monkeypatch):
    """running → done (сессия завершилась) → запоздалый ack ok:
    результаты не стираются _begin_scan_tracking."""
    import time
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": True, "pid": 4242})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()                        # ack в полёте
        # Сессия бежит: pid виден в статусе → свяжем с ack.
        f.write_text(_ndjson(
            _meta(total_blocks=2),
            {"kind": "block", "lba": 0, "ms": 1.0}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert w._scan_starting                   # резерв живёт до ack
        # Сессия завершилась: done в файле + running=False.
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(_ndjson({"kind": "done", "elapsed_s": 1}))
        w._on_scan_status({
            "ok": True, "running": False, "file": str(f),
            "last_status": {"state": "done", "ts": time.time()}})
        assert w._scan_finished
        assert sum(w._scan_map.legend_counts()) == 1
        # Запоздалый ack той же сессии — результаты не стёрты.
        _DeferredWorker.instances[0].run()
        assert w._scan_finished
        assert sum(w._scan_map.legend_counts()) == 1
        assert not w.is_running()
    finally:
        w.close()
        w.deleteLater()


def test_old_terminal_status_does_not_swallow_new_ack(monkeypatch):
    """Старый fatal (до нашего запроса) во время pending — не терминал:
    наш успешный ack применяется."""
    import time
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": True, "pid": 99})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()
        # last_status fatal ДО нашего запроса (ts = -30с, свежий по TTL).
        w._on_scan_status({"ok": True, "running": False, "last_status": {
            "state": "fatal", "ts": time.time() - 30}})
        _DeferredWorker.instances[0].run()       # ack ok — применён
        assert w._scan_running
        assert not w._scan_starting
    finally:
        w.close()
        w.deleteLater()


def test_new_pid_with_stale_done_file_does_not_preserve(tmp_path, monkeypatch):
    """running=True с новым pid, но файл ещё старый (done): терминал не
    засчитывается — ack применяет _begin_scan_tracking (сброс)."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": True, "pid": 4242})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        # Старый файл с done прошлого прогона — helper ещё не перезаписал.
        f.write_text(_ndjson(
            _meta(total_blocks=2),
            {"kind": "block", "lba": 0, "error": "EIO"},
            {"kind": "done", "elapsed_s": 1}), encoding="utf-8")
        w._on_scan_start()
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        _DeferredWorker.instances[0].run()       # ack — трекинг с нуля
        assert w._scan_running
        assert not w._scan_finished              # старый done не сохранён
        assert sum(w._scan_map.legend_counts()) == 0
    finally:
        w.close()
        w.deleteLater()


def test_verified_file_terminal_survives_late_ack(tmp_path, monkeypatch):
    """meta.pid == pid сессии → done в файле = терминал нашей сессии:
    запоздалый ack не стирает результаты."""
    import time
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": True, "pid": 4242})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()
        # Файл нашей сессии: meta.pid == pid сессии из статуса.
        meta = _meta(total_blocks=2)
        meta["pid"] = 4242
        f.write_text(_ndjson(
            meta,
            {"kind": "block", "lba": 0, "ms": 1.0},
            {"kind": "done", "elapsed_s": 1}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert w._scan_meta_verified
        assert w._scan_terminal_seen
        _DeferredWorker.instances[0].run()       # ack той же сессии
        assert w._scan_finished                  # результаты сохранены
        assert sum(w._scan_map.legend_counts()) == 1
        assert not w.is_running()
    finally:
        w.close()
        w.deleteLater()


def test_stale_session_file_records_ignored(tmp_path, monkeypatch):
    """meta.pid != pid сессии: файл от старой сессии — записи и done
    не применяются, ack ведёт себя как обычный старт."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": True, "pid": 4242})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        # Файл прошлой сессии (pid=1111) с done — helper ещё не перезаписал.
        meta = _meta(total_blocks=2)
        meta["pid"] = 1111
        f.write_text(_ndjson(
            meta,
            {"kind": "block", "lba": 0, "error": "EIO"},
            {"kind": "done", "elapsed_s": 1}), encoding="utf-8")
        w._on_scan_start()
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert w._scan_stale_file
        assert not w._scan_terminal_seen
        assert sum(w._scan_map.legend_counts()) == 0  # записи отброшены
        _DeferredWorker.instances[0].run()       # ack — обычный старт
        assert w._scan_running
        assert not w._scan_finished
    finally:
        w.close()
        w.deleteLater()


def test_pid_change_does_not_preserve_old_terminal(tmp_path, monkeypatch):
    """A/done-файл → running сессии B с тем же путём → ack B:
    терминал A не должен отбросить запуск B."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from core.device_capabilities import Capability

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    import core.privileged_helper as ph
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {"ok": True, "pid": 4242})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.set_capability(Capability(True))
        w._on_scan_start()
        # Файл завершённой сессии A.
        meta_a = _meta(total_blocks=2)
        meta_a["pid"] = 1111
        f.write_text(_ndjson(
            meta_a,
            {"kind": "block", "lba": 0, "error": "EIO"},
            {"kind": "done", "elapsed_s": 1}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 1111, "file": str(f)})
        assert w._scan_terminal_seen
        # Статус новой сессии B — привязка файла инвалидируется.
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert w._scan_stale_file            # файл всё ещё от A
        # ack B: терминал принадлежит A — запуск применяется.
        _DeferredWorker.instances[0].run()
        assert w._scan_running
        assert not w._scan_finished          # результаты A не сохранены
    finally:
        w.close()
        w.deleteLater()


def test_stale_file_rereads_header_when_replaced(tmp_path, monkeypatch):
    """Смена pid → старый файл stale → новый файл того же/большего размера:
    заголовок перечитывается с начала и файл B применяется."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        meta_a = _meta(total_blocks=2)
        meta_a["pid"] = 1111
        f.write_text(_ndjson(
            meta_a, {"kind": "block", "lba": 0, "ms": 1.0},
            {"kind": "done", "elapsed_s": 1}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 1111, "file": str(f)})
        # Сессия B по тому же пути, файл пока старый → stale.
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert w._scan_stale_file
        # Файл B размером не меньше старого — shrink-проверка не поможет.
        meta_b = _meta(total_blocks=2)
        meta_b["pid"] = 4242
        f.write_text(_ndjson(
            meta_b,
            {"kind": "block", "lba": 0, "ms": 1.0},
            {"kind": "block", "lba": 2048, "error": "EIO"}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert not w._scan_stale_file
        assert w._scan_owner_confirmed
        assert len(w._scan_buckets) > 0
    finally:
        w.close()
        w.deleteLater()


def test_stale_session_response_binds_file_by_session_pid(tmp_path, monkeypatch):
    """running=False + pid стухшей сессии + last_status предыдущей:
    файл привязывается к pid дескриптора, а не last_status."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        meta_b = _meta(total_blocks=2)
        meta_b["pid"] = 4242
        f.write_text(_ndjson(
            meta_b, {"kind": "block", "lba": 0, "error": "EIO"},
            {"kind": "done", "elapsed_s": 1}), encoding="utf-8")
        w._on_scan_status({
            "ok": True, "running": False, "pid": 4242, "file": str(f),
            "note": "stale_session",
            "last_status": {"state": "done", "pid": 1111,
                            "ts": mod.time.time()}})
        assert not w._scan_stale_file
        assert len(w._scan_buckets) > 0
        assert w._scan_finished
    finally:
        w.close()
        w.deleteLater()


def test_session_busy_resumes_polling_after_reshow(tmp_path, monkeypatch):
    """hide → show → session_busy: опрос не должен навсегда остановиться."""
    import ui.widgets.surface_scan_panel as mod
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    f = tmp_path / "sda.S1.ndjson"
    w = mod.SurfaceScanPanel(store)
    try:
        w.set_device("/dev/sda")
        w.show()
        w.hide()   # hideEvent останавливает таймер
        assert not w._scan_timer.isActive()
        w.show()   # одноразовый запрос статуса
        # Ответ приходит во время занятого лока — transient, а не «не запущен».
        w._on_scan_status({"ok": False, "error": "session_busy"})
        assert w._scan_timer.isActive()
        # Следующий опрос — нормальный running, состояние восстанавливается.
        meta_b = _meta(total_blocks=1)
        meta_b["pid"] = 4242
        f.write_text(_ndjson(
            meta_b, {"kind": "block", "lba": 0, "ms": 1.0}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert w._scan_running
        assert len(w._scan_buckets) > 0
    finally:
        w.close()
        w.deleteLater()


# --- F5: склеенный файл после продолжения + публичный API ----------

def _block(lba, ms=1.0):
    return {"kind": "block", "lba": lba, "ms": ms}


def _panel_for_sda(mod, monkeypatch):
    """Панель на /dev/sda с отложенным воркером."""
    from core.device_state_store import DeviceSnapshot, DeviceStateStore

    monkeypatch.setattr(mod, "CallWorker", _DeferredWorker)
    _DeferredWorker.instances = []
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1", device_type="HDD")
    return mod.SurfaceScanPanel(store)


def test_resumed_file_merges_confirmed_segment(tmp_path, monkeypatch):
    """meta(pid=A)+3 блока + meta(pid=B,resumed_from)+2 блока, сессия B:
    все 5 блоков засчитаны, total из meta, файл подтверждён."""
    import ui.widgets.surface_scan_panel as mod

    w = _panel_for_sda(mod, monkeypatch)
    f = tmp_path / "sda.S1.ndjson"
    try:
        w.set_device("/dev/sda")
        meta_a = _meta(total_blocks=8)
        meta_a["pid"] = 1111
        meta_b = _meta(total_blocks=8)
        meta_b["pid"] = 4242
        meta_b["resumed_from"] = 2048
        f.write_text(_ndjson(
            meta_a, _block(0), _block(512), _block(1024),
            meta_b, _block(2048), _block(4096)), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert len(w._scan_buckets) == 5
        assert w._scan_total == 8
        assert not w._scan_stale_file
        assert w._scan_meta_verified
        assert w._scan_owner_confirmed
    finally:
        w.close()
        w.deleteLater()


def test_resumed_file_foreign_session_applies_nothing(tmp_path, monkeypatch):
    """Тот же склеенный файл, но сессия C: записи не засчитаны."""
    import ui.widgets.surface_scan_panel as mod

    w = _panel_for_sda(mod, monkeypatch)
    f = tmp_path / "sda.S1.ndjson"
    try:
        w.set_device("/dev/sda")
        meta_a = _meta(total_blocks=8)
        meta_a["pid"] = 1111
        meta_b = _meta(total_blocks=8)
        meta_b["pid"] = 4242
        meta_b["resumed_from"] = 2048
        f.write_text(_ndjson(
            meta_a, _block(0), _block(512), _block(1024),
            meta_b, _block(2048), _block(4096),
            {"kind": "done", "elapsed_s": 5}), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 9999, "file": str(f)})
        assert w._scan_buckets == []
        assert w._scan_bad == []
        assert not w._scan_finished
        assert not w._scan_meta_verified
        assert w._scan_pending  # записи лежат в буфере, не в корзинах
    finally:
        w.close()
        w.deleteLater()


def test_resumed_file_skips_old_blocks_at_or_after_boundary(
        tmp_path, monkeypatch):
    """Блоки старого сегмента с lba ≥ resumed_from не засчитываются —
    их перечитает новый сегмент."""
    import ui.widgets.surface_scan_panel as mod

    w = _panel_for_sda(mod, monkeypatch)
    f = tmp_path / "sda.S1.ndjson"
    try:
        w.set_device("/dev/sda")
        meta_a = _meta(total_blocks=8)
        meta_a["pid"] = 1111
        meta_b = _meta(total_blocks=8)
        meta_b["pid"] = 4242
        meta_b["resumed_from"] = 2048
        f.write_text(_ndjson(
            # lba 0 < 2048 — засчитан; 2048 и 4096 — нет (перечитаются).
            meta_a, _block(0), _block(2048), _block(4096),
            meta_b, _block(2048), _block(4096)), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        # Старый сегмент: только lba=0; новый: 2048 и 4096.
        assert len(w._scan_buckets) == 3
        assert w._scan_pending == []
    finally:
        w.close()
        w.deleteLater()


def test_start_scan_passes_resume_lba_to_helper(panel, monkeypatch):
    """start_scan(resume_lba=N) → surface_scan_start_via_helper(start_lba=N)."""
    import core.privileged_helper as ph
    import ui.widgets.surface_scan_panel as mod

    calls = []
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda device, serial, **kw: calls.append(
            (device, serial, kw.get("start_lba"))) or {"ok": True})
    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    w, _store = panel
    w.set_device("/dev/sda")
    w.set_capability(_caps(True))
    w.start_scan(resume_lba=12345)
    assert calls == [("/dev/sda", "S1", 12345)]


def test_start_button_calls_start_scan_none(panel, monkeypatch):
    """Кнопка «Запустить» — тот же путь, что start_scan(None)."""
    import ui.widgets.surface_scan_panel as mod

    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    w, _store = panel
    w.set_device("/dev/sda")
    w.set_capability(_caps(True))
    calls = []
    monkeypatch.setattr(
        w, "start_scan", lambda resume_lba=None: calls.append(resume_lba))
    w._btn_scan_start.click()
    assert calls == [None]


def test_old_helper_arg_error_asks_update(panel, monkeypatch):
    """Старый helper не знает --start-lba: argparse-ошибка в stderr →
    понятный текст про обновление служебного модуля."""
    import core.privileged_helper as ph
    import ui.widgets.surface_scan_panel as mod

    monkeypatch.setattr(mod.QMessageBox, "question", staticmethod(_yes))
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda *a, **kw: {
            "error": "helper_nonzero", "code": 2,
            "stderr": "usage: helper [-h] ...\n"
                      "helper: error: unrecognized arguments: --start-lba"})
    w, _store = panel
    w.set_device("/dev/sda")
    w.set_capability(_caps(True))
    w.start_scan(resume_lba=12345)
    assert "Обновите служебный модуль" in w._scan_status.text()


def test_resume_point_and_result_summary(tmp_path, monkeypatch):
    """resume_point() — по core.surface_scan.resume_lba файла;
    result_summary() — slow/bad/total/done по прочитанным данным."""
    import ui.widgets.surface_scan_panel as mod

    w = _panel_for_sda(mod, monkeypatch)
    f = tmp_path / "sda.S1.ndjson"
    try:
        w.set_device("/dev/sda")
        meta = _meta(total_blocks=8)
        meta["pid"] = 4242
        f.write_text(_ndjson(
            meta, _block(0), _block(2048, ms=200.0),
            {"kind": "sector", "lba": 4099, "error": "EIO"}),
            encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        # Последний блок 2048 + шаг 2048 секторов → продолжить с 4096.
        assert w.resume_point() == 4096
        assert w.progress_percent() == 25  # 2 из 8
        assert w.result_summary() == {
            "slow": 1, "bad": 1, "total_blocks": 8, "done_blocks": 2}
    finally:
        w.close()
        w.deleteLater()


# --- ревью Этапа 3: helper_rejected_args / чужая resumed-meta -------------

def test_helper_rejected_args_only_argparse():
    """Обычный EINVAL («Invalid argument») — не ошибка версии модуля."""
    import ui.widgets.surface_scan_panel as mod

    assert mod._helper_rejected_args(
        {"error": "helper_nonzero", "code": 1,
         "stderr": "hdparm: Invalid argument"}) is False
    assert mod._helper_rejected_args(
        {"error": "helper_nonzero", "code": 2,
         "stderr": "usage: dm-helper ...\n"
                   "dm-helper: error: unrecognized arguments: --start-lba"}
    ) is True
    assert mod._helper_rejected_args(
        {"error": "helper_nonzero", "code": 2,
         "stderr": "usage: dm-helper ...\n"
                   "dm-helper: error: argument --kind: invalid choice: 'x'"}
    ) is True
    assert mod._helper_rejected_args("not a dict") is False


def test_foreign_resumed_meta_keeps_verified_file(tmp_path, monkeypatch):
    """resumed-meta с чужим pid после подтверждения файла не должна
    переводить его в stale (прогресс не должен замирать)."""
    import ui.widgets.surface_scan_panel as mod

    w = _panel_for_sda(mod, monkeypatch)
    f = tmp_path / "sda.S1.ndjson"
    try:
        w.set_device("/dev/sda")
        meta_a = _meta(total_blocks=8)
        meta_a["pid"] = 4242
        f.write_text(_ndjson(meta_a, _block(0), _block(512)),
                     encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        assert w._scan_meta_verified
        # чужой сегмент-продолжение в том же файле — игнорируем
        foreign = _meta(total_blocks=8)
        foreign["pid"] = 9999
        foreign["resumed_from"] = 1024
        w._apply_scan_line(__import__("json").dumps(foreign))
        assert w._scan_meta_verified
        assert not w._scan_stale_file
        assert len(w._scan_buckets) == 2
    finally:
        w.close()
        w.deleteLater()


def test_stop_during_start_is_applied_once_scan_is_confirmed(
        tmp_path, monkeypatch):
    """«Остановить», пока скан ждёт пароль: root-скан не остаётся работать."""
    import ui.widgets.surface_scan_panel as mod

    w = _panel_for_sda(mod, monkeypatch)
    stops = []
    monkeypatch.setattr(
        mod.privileged_helper, "surface_scan_stop_via_helper",
        lambda **kw: stops.append(kw["expected_pid"]) or {"ok": True})
    f = tmp_path / "sda.S1.ndjson"
    try:
        w.set_device("/dev/sda")
        w._scan_ui_hidden = True             # экран уже закрыли
        w.start_scan(confirm=False)
        w.stop_scan()
        assert not stops
        _DeferredWorker.instances.clear()
        w._on_scan_started({"ok": True, "pid": 4242})
        assert w._scan_timer.isActive()      # следим, хотя экран скрыт
        meta = _meta(total_blocks=8)
        meta["pid"] = 4242
        f.write_text(_ndjson(meta, _block(0)), encoding="utf-8")
        w._on_scan_status({"ok": True, "running": True,
                           "pid": 4242, "file": str(f)})
        _DeferredWorker.instances[-1]._fn()
        assert stops == [4242]
    finally:
        w.close()
        w.deleteLater()


def test_map_shows_new_times_after_refresh(panel, tmp_path):
    """Освежение дописывает recheck — карта и счётчики меняются на месте,
    и при чтении файла заново (перезапуск программы) итог тот же."""
    from core.surface_scan import summarize
    w, _store = panel
    w.set_device("/dev/sda")
    f = tmp_path / "sda.S1.ndjson"
    f.write_text(_ndjson(
        _meta(total_blocks=4),
        {"kind": "block", "lba": 0, "ms": 9},
        {"kind": "block", "lba": 2048, "ms": 300},
        {"kind": "block", "lba": 4096, "ms": 900},
        {"kind": "block", "lba": 6144, "ms": 200},
        {"kind": "done"}), encoding="utf-8")
    w._read_scan_file(str(f))
    assert w.slow_block_count() == 3
    with f.open("a", encoding="utf-8") as fh:
        fh.write(_ndjson(
            {"kind": "recheck", "lba": 2048, "ms": 9},
            {"kind": "recheck", "lba": 4096, "ms": 400},
            {"kind": "recheck", "lba": 6144, "error": "EIO"}))
    w.reload_result()
    want = [1, 1, 4, 6]
    assert w._scan_buckets == want and w.slow_block_count() == 1
    assert w._scan_map.legend_counts() == [0, 2, 0, 0, 1, 0, 1]
    w._reset_scan_state()
    w._read_scan_file(str(f))
    assert w._scan_buckets == want and w.is_finished()
    assert summarize(f.read_text().splitlines()).counts == [0, 2, 0, 0, 1, 0, 1]
