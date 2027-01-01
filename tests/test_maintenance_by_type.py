"""W2.4: «Обслуживание» адаптируется под тип диска и USB-мост.

Группы экрана по caps.kind:
  hdd            → «Энергосбережение и шум» (PowerManagementView) + «Ремонт поверхности»
  ssd/nvme       → TRIM-блоки + прошивка
  любой          → «Если диск завис, пропадает или не отвечает» (кнопка-заглушка W3.3)
  usb            → синяя плашка + недоступные capability выключены с причиной

core.device_capabilities.detect подменяется — sysfs не трогаем.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:  # pragma: no cover
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")

import core.device_capabilities as device_capabilities
from core.device_capabilities import Capability, DeviceCapabilities
from core.device_state_store import DeviceSnapshot, DeviceStateStore
from ui.views import maintenance_view as mv_mod
from ui.views.maintenance_view import MaintenanceView


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _cap(ok: bool, reason: str = "") -> Capability:
    return Capability(ok, "" if ok else reason)


def _caps(kind: str, *, via_usb: bool = False) -> DeviceCapabilities:
    usb = "usb_bridge" if via_usb else ""
    if kind == "hdd":
        return DeviceCapabilities(
            kind="hdd", via_usb=via_usb,
            trim=_cap(False, "not_flash"),
            power_management=_cap(not via_usb, usb),
            surface_scan=_cap(True),
            remap=_cap(not via_usb, usb),
            controller_reset=_cap(not via_usb, usb),
        )
    if kind == "ssd":
        return DeviceCapabilities(
            kind="ssd", via_usb=via_usb,
            trim=_cap(True),
            power_management=_cap(False, "not_hdd"),
            surface_scan=_cap(False, "not_needed_ssd"),
            remap=_cap(False, "not_hdd"),
            controller_reset=_cap(not via_usb, usb or ""),
        )
    return DeviceCapabilities(
        kind=kind, via_usb=via_usb,
        trim=_cap(False, "unknown"),
        power_management=_cap(False, "unknown"),
        surface_scan=_cap(False, "unknown_type"),
        remap=_cap(False, "unknown"),
        controller_reset=_cap(False, "unknown_type"),
    )


def _make_view(monkeypatch, caps, *, device_type: str, transport: str = "SATA",
               path: str = "/dev/sda", serial: str = "", app_cfg=None,
               store: DeviceStateStore | None = None) -> MaintenanceView:
    monkeypatch.setattr(device_capabilities, "detect", lambda *a, **k: caps)
    if store is None:
        store = DeviceStateStore()
    store._devices[path] = DeviceSnapshot(
        path=path, model="TEST_DISK", device_type=device_type,
        transport=transport, health_status="Good", serial=serial,
    )
    view = MaintenanceView(store, app_cfg=app_cfg)
    view.set_device(path)
    return view


def _wait_workers(view: MaintenanceView) -> None:
    """Дождаться фоновых потоков и ДОСТАВИТЬ их queued-сигналы, пока виджет жив.

    Иначе done.emit() доезжает до _finish/_render_auto_trim после deleteLater()
    — обращение к удалённым QLabel даёт segfault в соседнем тесте.
    """
    for w in list(view._aux_workers):
        w.wait(5000)
    pm = getattr(view, "_pm_view", None)
    worker = getattr(pm, "_worker", None) if pm is not None else None
    if worker is not None:
        worker.wait(5000)
    QApplication.processEvents()


def _cleanup(view: MaintenanceView) -> None:
    _wait_workers(view)
    view.close()
    view.deleteLater()
    QApplication.processEvents()


# ---------------------------------------------------------------------------
# HDD (SATA)
# ---------------------------------------------------------------------------

def test_sata_hdd_shows_power_and_surface_groups(monkeypatch):
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD")
    try:
        assert not view._power_box.isHidden()
        assert not view._surface_box.isHidden()
        assert not view._hang_box.isHidden()
        # TRIM/прошивка — только для флеш-дисков
        assert view._fw_box.isHidden()
        for box in view._trim_boxes:
            assert box.isHidden()
        # не USB — плашки нет, всё доступно
        assert view._usb_banner.isHidden()
        assert view._pm_view.isEnabled()
        assert view._power_reason.isHidden()
        assert view._surface_reason.isHidden()
        # «Скопировать данные» — главная и активная; мастера W3.x подключены:
        # verify доступна (HDD напрямую), ремап ждёт найденных bad-секторов;
        # перезапуск подключения активен (мастер W3.3)
        assert view._btn_copy.isEnabled() and view._btn_copy.isDefault()
        assert not view._btn_remap.isEnabled()
        assert view._btn_verify.isEnabled()
        assert view._btn_reset.isEnabled()
    finally:
        _cleanup(view)


def test_copy_button_emits_signal(monkeypatch):
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD")
    try:
        got = []
        view.copy_data_requested.connect(got.append)
        view._btn_copy.click()
        assert got == ["/dev/sda"]
    finally:
        _cleanup(view)


def test_surface_status_from_last_scan(monkeypatch, tmp_path):
    ndjson = tmp_path / "sda.SN1.ndjson"
    ndjson.write_text(
        '{"kind": "meta", "serial": "SN1", "total_blocks": 100}\n'
        '{"kind": "block", "lba": 0, "ms": 3.1}\n'
        '{"kind": "sector", "lba": 5, "error": "EIO"}\n'
        '{"kind": "sector", "lba": 9, "error": "EIO"}\n'
        '{"kind": "done"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD", serial="SN1")
    try:
        assert "2" in view._surface_status.text()
        assert "2" in view._btn_remap.text()
        # Есть найденные bad-сектора — мастер ремапа доступен.
        assert view._btn_remap.isEnabled()
    finally:
        _cleanup(view)


def test_scan_from_replaced_disk_same_name_is_ignored(monkeypatch, tmp_path):
    """P2: Linux переиспользует имена — скан старого диска (другой serial)
    не должен показываться для нового диска под тем же /dev/sda."""
    old_scan = tmp_path / "sda.OLDSN.ndjson"
    old_scan.write_text(
        '{"kind": "meta", "serial": "OLDSN", "total_blocks": 100}\n'
        '{"kind": "block", "lba": 0, "ms": 3.1}\n'
        '{"kind": "done"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD", serial="NEWSN")
    try:
        assert view._scan_summary is None
        assert "ещё не выполнялась" in view._surface_status.text()
    finally:
        _cleanup(view)


def test_refresh_log_does_not_shadow_scan(monkeypatch, tmp_path):
    """Журнал refresh («*.refresh.ndjson») не должен подменять отчёт
    скана: он новее, но не видит найденные сканом bad-сектора."""
    scan = tmp_path / "sda.SN1.ndjson"
    scan.write_text(
        '{"kind": "meta", "serial": "SN1", "total_blocks": 100}\n'
        '{"kind": "block", "lba": 0, "ms": 3.1}\n'
        '{"kind": "sector", "lba": 5, "error": "EIO"}\n'
        '{"kind": "done"}\n',
        encoding="utf-8",
    )
    refresh = tmp_path / "sda.SN1.refresh.ndjson"
    refresh.write_text(
        '{"kind": "meta", "device": "/dev/sda", "serial": "SN1",'
        ' "total_blocks": 1}\n'
        '{"kind": "block", "lba": 5, "ms": 4.0}\n'
        '{"kind": "done"}\n',
        encoding="utf-8",
    )
    # refresh-файл новее скана — старый glob выбрал бы его.
    os.utime(scan, (1000, 1000))
    os.utime(refresh, (2000, 2000))
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD", serial="SN1")
    try:
        assert view._scan_summary is not None
        assert view._scan_summary.bad_sectors == [5]
        assert view._btn_remap.isEnabled()
    finally:
        _cleanup(view)


def test_scan_serial_mismatch_in_meta_is_rejected(monkeypatch, tmp_path):
    """P2: имя файла совпадает, но meta.serial внутри — от другого диска."""
    fake = tmp_path / "sda.SN1.ndjson"
    fake.write_text(
        '{"kind": "meta", "serial": "DIFFERENT", "total_blocks": 100}\n'
        '{"kind": "block", "lba": 0, "ms": 3.1}\n'
        '{"kind": "done"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD", serial="SN1")
    try:
        assert view._scan_summary is None
        assert "ещё не выполнялась" in view._surface_status.text()
    finally:
        _cleanup(view)


# ---------------------------------------------------------------------------
# SSD
# ---------------------------------------------------------------------------

def test_ssd_shows_trim_and_firmware_only(monkeypatch):
    view = _make_view(monkeypatch, _caps("ssd"), device_type="SSD",
                      path="/dev/nvme0n1")
    try:
        for box in view._trim_boxes:
            assert not box.isHidden()
        assert not view._fw_box.isHidden()
        assert not view._hang_box.isHidden()
        assert view._power_box.isHidden()
        assert view._surface_box.isHidden()
        assert view._usb_banner.isHidden()
        assert view._hang_reason.isHidden()
    finally:
        _cleanup(view)


# ---------------------------------------------------------------------------
# USB-HDD
# ---------------------------------------------------------------------------

def test_usb_hdd_disables_bridge_blocked_capabilities(monkeypatch):
    view = _make_view(monkeypatch, _caps("hdd", via_usb=True),
                      device_type="HDD", transport="USB")
    try:
        assert not view._usb_banner.isHidden()
        # группы видны, но содержимое недоступно + причина
        assert not view._power_box.isHidden()
        assert not view._pm_view.isEnabled()
        assert not view._power_reason.isHidden()
        assert view._power_reason.text()
        assert not view._surface_reason.isHidden()
        assert not view._hang_reason.isHidden()
        # мастер перезапуска открывается и для USB — покажет совет про кабель
        assert view._btn_reset.isEnabled()
        assert not view._btn_remap.isEnabled()
        assert not view._btn_verify.isEnabled()
        # копирование данных остаётся доступным
        assert view._btn_copy.isEnabled()
    finally:
        _cleanup(view)


def test_unknown_kind_shows_only_hang_group(monkeypatch):
    view = _make_view(monkeypatch, _caps("unknown"), device_type="Unknown")
    try:
        assert view._power_box.isHidden()
        assert view._surface_box.isHidden()
        assert view._fw_box.isHidden()
        for box in view._trim_boxes:
            assert box.isHidden()
        assert not view._hang_box.isHidden()
        assert not view._hang_reason.isHidden()
    finally:
        _cleanup(view)


# ---------------------------------------------------------------------------
# P1: встроенная панель питания не должна целиться в предыдущий диск
# ---------------------------------------------------------------------------

def _caps_for_dtype(path, dtype, **_kw):
    kind = {"HDD": "hdd", "SSD": "ssd", "NVME": "nvme"}.get(
        (dtype or "").strip().upper(), "unknown")
    return _caps(kind)


def test_power_panel_retargets_when_disk_reclassified(monkeypatch):
    """P1: select HDD A → select B(unknown) → update B=HDD.

    Панель питания не должна остаться нацеленной на A.
    """
    monkeypatch.setattr(device_capabilities, "detect", _caps_for_dtype)
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="A", device_type="HDD", transport="SATA")
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", model="B", device_type="Unknown", transport="SATA")
    view = MaintenanceView(store)
    try:
        view.set_device("/dev/sda")
        assert view._pm_view._current_path == "/dev/sda"

        # B пока unknown — цель панели должна быть очищена
        view.set_device("/dev/sdb")
        assert view._pm_view._current_path != "/dev/sda"
        assert view._power_box.isHidden()

        # B переклассифицирован в HDD — панель должна перенацелиться на B
        snap_b = DeviceSnapshot(
            path="/dev/sdb", model="B", device_type="HDD", transport="SATA")
        store._devices["/dev/sdb"] = snap_b
        store.device_updated.emit(snap_b)
        QApplication.processEvents()

        assert view._pm_view._current_path == "/dev/sdb"
        assert view._pm_view.isEnabled()
        assert not view._power_box.isHidden()
    finally:
        _cleanup(view)


# ---------------------------------------------------------------------------
# P3: app_cfg → PowerManagementView (профили питания)
# ---------------------------------------------------------------------------

class _FakeCfg:
    """Минимальный интерфейс AppConfig для профилей питания."""

    def __init__(self):
        self._d: dict = {}

    def get(self, section, key, default=None):
        return self._d.get((section, key), default)

    def set(self, section, key, value):
        self._d[(section, key)] = value

    def getbool(self, section, key, default=False):
        return bool(self._d.get((section, key), default))

    def save(self):
        pass

    def load(self):
        pass


def test_power_profile_persisted_and_loaded(monkeypatch):
    """P3: app_cfg прокинут — профиль питания сохраняется и восстанавливается."""
    from core.power_manager import get_power_profile

    cfg = _FakeCfg()
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD", app_cfg=cfg)
    try:
        pm = view._pm_view
        assert pm._app_cfg is cfg

        pm._persist_checkbox.setChecked(True)
        pm._save_persistence_profile(128, 240)
        assert get_power_profile(cfg, "/dev/sda") == {
            "apm_level": 128, "spindown_raw": 240}

        # Повторная загрузка восстанавливает контролы
        pm._apm_slider.setValue(200)
        pm._persist_checkbox.setChecked(False)
        pm._load_profile()
        assert pm._persist_checkbox.isChecked()
        assert pm._apm_slider.value() == 128
        assert int(pm._spindown_combo.currentData()) == 240
    finally:
        _cleanup(view)


def test_apply_finished_saves_profile_for_original_device(monkeypatch):
    """P1 (deep-review): запоздалый ответ apply сохраняет профиль для
    исходного диска, а не для того, что выбран сейчас."""
    from core.power_manager import get_power_profile

    cfg = _FakeCfg()
    store = DeviceStateStore()
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", model="DISK_B", device_type="HDD",
        transport="SATA", health_status="Good")
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD",
                    app_cfg=cfg, store=store)
    try:
        pm = view._pm_view
        pm._persist_checkbox.setChecked(True)

        # Применили на /dev/sda: контекст захвачен.
        pm._apply_device = "/dev/sda"
        pm._apply_params = (128, 240)
        pm._apply_persist = True

        # Пользователь переключился на /dev/sdb до прихода ответа.
        pm._current_path = "/dev/sdb"
        pm._on_apply_finished({"ok": True})

        assert get_power_profile(cfg, "/dev/sda") == {
            "apm_level": 128, "spindown_raw": 240}
        assert get_power_profile(cfg, "/dev/sdb") is None
        # UI не обновлялся под чужой ответ.
        assert pm._status_label.text() != "Параметры применены"
    finally:
        _cleanup(view)


def test_apply_profile_saved_after_container_switch(monkeypatch):
    """re-review P2: переключение через MaintenanceView.set_device пока worker
    apply ещё бежит — _on_apply_finished должен доехать и сохранить профиль
    исходного диска (раньше _sync_pm_device отсоединял колбэк)."""
    import threading

    from core.power_manager import get_power_profile

    cfg = _FakeCfg()
    store = DeviceStateStore()
    store._devices["/dev/sdb"] = DeviceSnapshot(
        path="/dev/sdb", model="DISK_B", device_type="HDD",
        transport="SATA", health_status="Good")
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD",
                    app_cfg=cfg, store=store)
    try:
        pm = view._pm_view
        # set_device уже запустил read-state воркер — дождаться, иначе
        # _start_worker проигнорирует новый запуск (single worker).
        if pm._worker is not None:
            pm._worker.wait(5000)
        QApplication.processEvents()

        pm._apply_device = "/dev/sda"
        pm._apply_params = (128, 240)
        pm._apply_persist = True

        done = threading.Event()

        def slow_apply(*_a, **_kw):
            done.wait(5)
            return {"ok": True}

        pm._start_worker(slow_apply, callback=pm._on_apply_finished)
        assert pm._worker is not None
        assert pm._worker.isRunning()

        # Пользователь переключился на /dev/sdb, пока apply ещё идёт.
        view.set_device("/dev/sdb")
        done.set()
        pm._worker.wait(5000)
        QApplication.processEvents()

        assert get_power_profile(cfg, "/dev/sda") == {
            "apm_level": 128, "spindown_raw": 240}
        assert get_power_profile(cfg, "/dev/sdb") is None
    finally:
        _cleanup(view)


# ---------------------------------------------------------------------------
# Wizards: ремап найденных секторов и проверка записью (W3.x wiring)
# ---------------------------------------------------------------------------

class _FakeWizard:
    """Заглушка мастера: записывает аргументы, даёт сигналы и open()."""

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.open_copy_wizard = _FakeSignal()
        self.run_finished = _FakeSignal()
        self.opened = False

    def open(self):
        self.opened = True


class _FakeSignal:
    def __init__(self):
        self._slots = []

    def connect(self, slot):
        self._slots.append(slot)

    def emit(self, *a):
        for s in self._slots:
            s(*a)


def _ndjson_with_bad(tmp_path, serial="SN1", bad=(5, 9)):
    lines = [
        '{"kind": "meta", "serial": "%s", "total_blocks": 100}' % serial,
        '{"kind": "block", "lba": 0, "ms": 3.1}',
    ]
    lines += ['{"kind": "sector", "lba": %d, "error": "EIO"}' % lba
              for lba in bad]
    lines.append('{"kind": "done"}')
    p = tmp_path / f"sda.{serial}.ndjson"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_remap_button_opens_wizard_with_bad_sectors(monkeypatch, tmp_path):
    _ndjson_with_bad(tmp_path, bad=(5, 9))
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    import ui.wizards.remap_wizard as rw_mod

    made = []
    monkeypatch.setattr(rw_mod, "RemapWizard",
                        lambda *a, **k: made.append(_FakeWizard(*a, **k)) or made[-1])
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD", serial="SN1")
    try:
        assert view._btn_remap.isEnabled()
        view._btn_remap.click()
        _wait_workers(view)   # метки носителя снимаются в CallWorker
        assert len(made) == 1
        wiz = made[0]
        assert wiz.args[0] == "/dev/sda"
        assert wiz.args[1] == "SN1"
        assert wiz.args[2] == [5, 9]
        assert wiz.opened
        # «Сначала скопировать данные» мастера → навигация в Safe Copy.
        got = []
        view.copy_data_requested.connect(got.append)
        wiz.open_copy_wizard.emit()
        assert got == ["/dev/sda"]
    finally:
        _cleanup(view)


def test_verify_button_opens_badblocks_wizard(monkeypatch):
    import ui.wizards.badblocks_wizard as bb_mod

    made = []
    monkeypatch.setattr(bb_mod, "BadblocksWizard",
                        lambda *a, **k: made.append(_FakeWizard(*a, **k)) or made[-1])
    view = _make_view(monkeypatch, _caps("hdd"), device_type="HDD",
                      serial="SN1")
    try:
        assert view._btn_verify.isEnabled()
        view._btn_verify.click()
        _wait_workers(view)   # метки носителя снимаются в CallWorker
        assert len(made) == 1
        wiz = made[0]
        assert wiz.args[0] == "/dev/sda"
        assert wiz.args[1] == "SN1"
        assert wiz.opened
    finally:
        _cleanup(view)


def test_surface_wizards_disabled_while_recovery_active(monkeypatch, tmp_path):
    """Busy-гейт: во время копирования данных ремонт не запускаем."""
    _ndjson_with_bad(tmp_path)
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(device_capabilities, "detect",
                        lambda *a, **k: _caps("hdd"))
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="TEST_DISK", device_type="HDD",
        transport="SATA", health_status="Good", serial="SN1")
    view = MaintenanceView(store, recovery_active=lambda: (True, 3))
    try:
        view.set_device("/dev/sda")
        assert not view._btn_remap.isEnabled()
        assert not view._btn_verify.isEnabled()
    finally:
        _cleanup(view)


def test_surface_wizards_enabled_after_recovery_flag_down(monkeypatch, tmp_path):
    """Флаг (bool, epoch) → False — кнопки возвращаются при перечтении caps."""
    _ndjson_with_bad(tmp_path)
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(device_capabilities, "detect",
                        lambda *a, **k: _caps("hdd"))
    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="TEST_DISK", device_type="HDD",
        transport="SATA", health_status="Good", serial="SN1")
    state = {"active": True}
    view = MaintenanceView(
        store, recovery_active=lambda: (state["active"], 0))
    try:
        view.set_device("/dev/sda")
        assert not view._btn_verify.isEnabled()
        state["active"] = False
        view._apply_caps()  # перечитание состояния (как на device_updated)
        assert view._btn_verify.isEnabled()
        assert view._btn_remap.isEnabled()
    finally:
        _cleanup(view)


def test_scan_summary_found_by_media_identity(monkeypatch, tmp_path):
    """Файл скана карты назван по media-<diskseq>-<size>-<boot>, не по серийнику
    ридера — «Обслуживание» ищет по той же строке, что и мастер."""
    monkeypatch.setattr(mv_mod, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(mv_mod, "media_identity",
                        lambda *a, **k: "media-12-100")
    (tmp_path / "sdz.media-12-100.ndjson").write_text(
        '{"kind": "meta", "serial": "media-12-100", "total_blocks": 10}\n'
        '{"kind": "done"}\n', encoding="utf-8")
    view = _make_view(monkeypatch, _caps("hdd"), device_type="Flash",
                      path="/dev/sdz", serial="READER-SN")
    try:
        assert view._scan_summary is not None
        assert view._scan_summary.serial == "media-12-100"
        assert view._scan_summary.finished
    finally:
        _cleanup(view)


def _flash_view_with_snap(monkeypatch, *, path="/dev/sdz",
                          media_state="11-100", serial="READER-SN"):
    monkeypatch.setattr(device_capabilities, "detect",
                        lambda *a, **k: _caps("hdd"))
    store = DeviceStateStore()
    store._devices[path] = DeviceSnapshot(
        path=path, model="READER", device_type="Flash",
        transport="USB", health_status="NoSmart", serial=serial,
        capacity_bytes=100, media_state=media_state)
    view = MaintenanceView(store)
    view.set_device(path)
    return view


def test_wizards_refuse_stale_snapshot(monkeypatch):
    """Карту заменили, а стор ещё старый: media_state снапшота ≠ sysfs —
    мастера записи не открываются со «старыми» данными носителя."""
    view = _flash_view_with_snap(monkeypatch)
    try:
        monkeypatch.setattr(mv_mod, "QMessageBox",
                            MagicMock(warning=MagicMock()))
        monkeypatch.setattr(mv_mod, "media_capture",
                            lambda *a, **k: ("media-9-100-B0", "12-100", "M"))
        view._on_erase_clicked()
        _wait_workers(view)
        assert view._erase_wizard is None
        view._on_verify_clicked()
        _wait_workers(view)
        assert view._verify_wizard is None
        # Стор догнал: снапшот и sysfs совпали — мастер открывается.
        monkeypatch.setattr(mv_mod, "media_capture",
                            lambda *a, **k: ("media-9-100-B0", "11-100", "M"))
        view._on_erase_clicked()
        _wait_workers(view)
        assert view._erase_wizard is not None
    finally:
        _cleanup(view)


def test_wizards_refuse_when_capture_failed(monkeypatch):
    """Носитель сменили прямо во время сбора меток (media_capture → None):
    мастер не открывается, pending-флаг освобождается."""
    view = _flash_view_with_snap(monkeypatch)
    try:
        monkeypatch.setattr(mv_mod, "media_capture", lambda *a, **k: None)
        monkeypatch.setattr(mv_mod, "QMessageBox",
                            MagicMock(warning=MagicMock()))
        view._on_erase_clicked()
        _wait_workers(view)
        assert view._erase_wizard is None
        assert not view._media_pending
    finally:
        _cleanup(view)


def test_wizard_refusal_warns_user(monkeypatch):
    """Отказ открыть мастер виден пользователю, а не только в логе:
    кнопка без видимого ответа выглядит сломанной."""
    view = _flash_view_with_snap(monkeypatch)
    try:
        monkeypatch.setattr(mv_mod, "media_capture", lambda *a, **k: None)
        warn = MagicMock()
        monkeypatch.setattr(mv_mod, "QMessageBox",
                            MagicMock(warning=warn))
        view._on_erase_clicked()
        _wait_workers(view)
        assert warn.called
        warn.reset_mock()
        view._on_verify_clicked()
        _wait_workers(view)
        assert warn.called
    finally:
        _cleanup(view)


def test_snapshot_carries_media_state(tmp_path, monkeypatch):
    """Снимок диска помнит diskseq+size на момент опроса — для сверки
    с живым sysfs при открытии мастеров записи."""
    from core import device_state_store as dss
    monkeypatch.setattr(dss, "_SYS_BLOCK", tmp_path)
    d = tmp_path / "sdz"
    d.mkdir()
    (d / "diskseq").write_text("12")
    (d / "size").write_text("15728640")
    snap = DeviceStateStore.snapshot_from_smart_dict("/dev/sdz", {})
    assert snap.media_state == "12-15728640"


def test_flash_without_trim_hides_trim_block(monkeypatch):
    """Карта без TRIM: блока нет совсем. С поддержкой — виден."""
    import dataclasses

    caps = _caps("usb_flash", via_usb=True)
    for trim in (False, True):
        view = _make_view(monkeypatch,
                          dataclasses.replace(caps, trim=_cap(trim, "no_discard")),
                          device_type="Flash", transport="USB")
        try:
            assert all(box.isHidden() is not trim for box in view._trim_boxes)
            assert view._trim_reason.isHidden()
        finally:
            _cleanup(view)
