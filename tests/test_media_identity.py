"""tests/test_media_identity.py — итерация 1: номер носителя для операций.

Проверяет (по docs/FLASH_PLAN.md, итерация 1):
- media_identity() возвращает «media-<diskseq>-<size>-<boot>» по имитации sysfs;
- _erase_open: смена diskseq → serial_mismatch, даже если smartctl повторяет
  старый номер; несъёмный диск без номера → serial_unknown;
- вторая защита (--media-state/--media-mark): другой diskseq, размер, метка —
  media_changed и ни одной команды записи;
- мастер стирания без серийного номера пускает дальше после ввода имени диска;
- панель поверхности отдаёт в helper номер носителя и прячет чужой результат.
"""
from __future__ import annotations

import importlib.util
import logging
import os
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent

from core.media_identity import media_capture, media_identity  # noqa: E402

_HELP_PATH = ROOT / "scripts" / "diskmanager-helper.py"
_spec = importlib.util.spec_from_loader(
    "diskmanager_helper_media",
    SourceFileLoader("diskmanager_helper_media", str(_HELP_PATH)),
)
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)

LOG = logging.getLogger("t")

SIZE = 18944 * 512  # байт; 18944 секторов по 512


@pytest.fixture(autouse=True)
def _app():
    import sys
    return QApplication.instance() or QApplication(sys.argv)


def _sysfs_node(base: Path, name: str, *, removable: str = "1",
                diskseq: str = "12", size: str = "15728640",
                parts: tuple = ()) -> Path:
    """Имитация /sys/block/<name> с нужными атрибутами и разделами."""
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "removable").write_text(removable)
    (d / "diskseq").write_text(diskseq)
    (d / "size").write_text(size)
    for part in parts:
        pd = d / part
        pd.mkdir()
        (pd / "partition").write_text(part[len(name):])
    return d


# ---------------------------------------------------------------------------
# media_identity (core) — проверки из плана
# ---------------------------------------------------------------------------

def test_media_identity_stick(tmp_path):
    stick = _sysfs_node(tmp_path, "sdz")
    assert media_identity("/dev/sdz", stick.parent, boot_id="B0") \
        == "media-12-15728640-B0"


def test_media_identity_boot_tag(tmp_path):
    """diskseq живёт в рамках загрузки: та же карта в другой загрузке —
    другой номер, файлы результатов прошлой загрузки не подхватываются."""
    stick = _sysfs_node(tmp_path, "sdz")
    a = media_identity("/dev/sdz", stick.parent, boot_id="aaaa1111")
    b = media_identity("/dev/sdz", stick.parent, boot_id="bbbb2222")
    assert a != b


def test_media_identity_fixed_disk_empty(tmp_path):
    _sysfs_node(tmp_path, "sdz", removable="0")
    assert media_identity("/dev/sdz", tmp_path) == ""


def test_media_identity_empty_slot_empty(tmp_path):
    _sysfs_node(tmp_path, "sdz", removable="1", size="0")
    assert media_identity("/dev/sdz", tmp_path) == ""


def test_media_identity_changes_on_swap(tmp_path):
    stick = _sysfs_node(tmp_path / "a", "sdz")
    new_card = _sysfs_node(tmp_path / "b", "sdz", diskseq="13")
    assert media_identity("/dev/sdz", new_card.parent, boot_id="B0") \
        != media_identity("/dev/sdz", stick.parent, boot_id="B0")


def test_media_identity_no_diskseq(tmp_path):
    """Старое ядро без diskseq — номера носителя нет."""
    d = _sysfs_node(tmp_path, "sdz")
    (d / "diskseq").unlink()
    assert media_identity("/dev/sdz", tmp_path) == ""


def test_media_identity_no_node(tmp_path):
    assert media_identity("/dev/sdz", tmp_path) == ""


# ---------------------------------------------------------------------------
# media_capture — атомарный снимок меток
# ---------------------------------------------------------------------------

def test_media_capture_consistent(tmp_path):
    _sysfs_node(tmp_path, "sdz")
    ident, state, mark = media_capture(
        "/dev/sdz", tmp_path, props_reader=lambda n: {})
    assert state == "12-15728640"
    assert mark == ""
    assert ident.startswith("media-12-15728640-")


def test_media_capture_recheck(tmp_path, monkeypatch):
    """Замена ПОСЛЕ первого чтения state, во время сбора меток: повторная
    сверка ловит окно — тройке доверять нельзя."""
    import core.media_identity as mi
    _sysfs_node(tmp_path, "sdz")
    seq = iter(["12-15728640", "13-15728640"])
    monkeypatch.setattr(mi, "media_state", lambda *a, **k: next(seq))
    assert media_capture("/dev/sdz", tmp_path,
                         props_reader=lambda n: {}) is None


# ---------------------------------------------------------------------------
# _erase_open — фейковый диск
# ---------------------------------------------------------------------------

@pytest.fixture
def disk(tmp_path, monkeypatch):
    """/dev/sdzz → файл-образ; sysfs — tmp_path/sys (несъёмный, diskseq=42)."""
    f = tmp_path / "disk.img"
    f.write_bytes(b"\xa5" * SIZE)
    real_open = os.open

    def fake_open(path, flags, *args):
        if str(path).startswith("/dev/"):
            return real_open(f, flags & ~(os.O_EXCL | os.O_DIRECT))
        return real_open(path, flags, *args)

    monkeypatch.setattr(H.os, "open", fake_open)
    monkeypatch.setattr(H, "_get_mounts_for_device", lambda d: [])
    monkeypatch.setattr(H, "_device_serial_smartctl", lambda d: "SER1234")
    monkeypatch.setattr(H, "_device_path_same", lambda fd, d: True)
    sysdir = tmp_path / "sys"
    monkeypatch.setattr(H, "_SYSFS_BLOCK_DIR", sysdir)
    _sysfs_node(sysdir, "sdzz", removable="0", diskseq="42",
                size=str(SIZE // 512))
    return f, sysdir


def test_erase_card_swap_serial_mismatch(disk, monkeypatch):
    """Карту сменили: diskseq вырос → serial_mismatch, хотя smartctl
    повторяет тот же номер (для съёмного его вообще не спрашивают)."""
    f, sysdir = disk
    _sysfs_node(sysdir, "sdzz", removable="1", diskseq="13",
                size=str(SIZE // 512))
    # «та же» карта по мнению smartctl — на исход не влияет
    monkeypatch.setattr(
        H, "_device_serial_smartctl", lambda d: "media-12-18944")
    fd, err = H._erase_open("/dev/sdzz", "media-12-18944", SIZE)
    assert fd == -1
    assert err == "serial_mismatch"
    assert f.read_bytes() == b"\xa5" * SIZE


def test_erase_card_same_identity_opens(disk, monkeypatch):
    """Та же карта: removable=1, тот же diskseq — открывает."""
    f, sysdir = disk
    _sysfs_node(sysdir, "sdzz", removable="1", diskseq="12",
                size=str(SIZE // 512))
    monkeypatch.setattr(H, "_media_mark", lambda d: None)
    ident = f"media-12-18944-{H._boot_tag()}"
    fd, err = H._erase_open("/dev/sdzz", ident, SIZE)
    assert err is None
    os.close(fd)


def test_erase_fixed_disk_without_serial_refused(disk, monkeypatch):
    """Несъёмный диск без номера → serial_unknown (как раньше)."""
    monkeypatch.setattr(H, "_device_serial_smartctl", lambda d: None)
    fd, err = H._erase_open("/dev/sdzz", "", SIZE)
    assert fd == -1 and err == "serial_unknown"


def test_erase_fixed_disk_serial_still_works(disk):
    fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE)
    assert err is None
    os.close(fd)


# ---------------------------------------------------------------------------
# Вторая защита: --media-state / --media-mark
# ---------------------------------------------------------------------------

def test_media_guard_diskseq_change(disk):
    """Тот же серийный, removable=0 — но diskseq другой → media_changed."""
    f, _ = disk
    fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE,
                            media_state="41-18944", logger=LOG)
    assert fd == -1 and err == "media_changed"
    assert f.read_bytes() == b"\xa5" * SIZE  # ни одной записи


def test_media_guard_size_change(disk):
    f, _ = disk
    fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE,
                            media_state="42-999", logger=LOG)
    assert fd == -1 and err == "media_changed"
    assert f.read_bytes() == b"\xa5" * SIZE


def test_media_guard_mark_change(disk, monkeypatch):
    f, _ = disk
    monkeypatch.setattr(H, "_media_mark", lambda d: "PT1,FS1")
    fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE,
                            media_state="42-18944", media_mark="PT1,OTHER",
                            logger=LOG)
    assert fd == -1 and err == "media_changed"
    assert f.read_bytes() == b"\xa5" * SIZE


def test_media_guard_empty_mark_checked(disk, monkeypatch):
    """Пустая метка — тоже значение: мастер открыли на пустой карте,
    её подменили картой с данными того же объёма, а ридер замену не
    сообщил. Явно переданная пустая метка обязана сверяться — иначе
    стирание пишет на чужую карту."""
    f, _ = disk
    monkeypatch.setattr(H, "_media_mark", lambda d: "PT1,FS1")
    fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE,
                            media_mark="", logger=LOG)
    assert fd == -1 and err == "media_changed"
    assert f.read_bytes() == b"\xa5" * SIZE


def test_media_guard_empty_mark_match_passes(disk, monkeypatch):
    """Пустая == пустая: карта без разметки та же — запись разрешена."""
    monkeypatch.setattr(H, "_media_mark", lambda d: "")
    fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE,
                            media_mark="", logger=LOG)
    assert err is None
    os.close(fd)


def test_media_guard_matching_passes(disk, monkeypatch):
    monkeypatch.setattr(H, "_media_mark", lambda d: "PT1,FS1")
    fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE,
                            media_state="42-18944", media_mark="PT1,FS1",
                            logger=LOG)
    assert err is None
    os.close(fd)


def test_media_guard_log_has_reason_not_serial(disk, caplog):
    """При отказе в логе причина и оба значения; полного серийного нет."""
    with caplog.at_level(logging.WARNING):
        fd, err = H._erase_open("/dev/sdzz", "SER1234", SIZE,
                                media_state="41-18944", logger=LOG)
    assert err == "media_changed"
    assert "media_changed" in caplog.text
    assert "41-18944" in caplog.text and "42-18944" in caplog.text
    assert "SER1234" not in caplog.text


# ---------------------------------------------------------------------------
# surface-scan / badblocks: media_changed без ни одной команды записи
# ---------------------------------------------------------------------------

def _emit_sink(monkeypatch):
    emitted = []
    monkeypatch.setattr(H, "_emit", lambda p, c=0: emitted.append(p) or c)
    return emitted


def test_surface_scan_start_media_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(H, "_SURFACE_DIR", tmp_path)
    monkeypatch.setattr(H, "_system_mount_block", lambda d: (False, []))
    monkeypatch.setattr(H, "_device_identity", lambda d: "S1")
    monkeypatch.setattr(H, "_SYSFS_BLOCK_DIR", tmp_path / "sys")
    _sysfs_node(tmp_path / "sys", "sda", removable="0", diskseq="42",
                size="100")
    monkeypatch.setattr(H, "_media_mark", lambda d: None)
    emitted = _emit_sink(monkeypatch)
    spawned = []
    monkeypatch.setattr(
        H.subprocess, "Popen", lambda *a, **k: spawned.append(a))

    rc = H._cmd_surface_scan_start("/dev/sda", "S1", LOG,
                                   media_state="1-100")
    assert rc == 2
    assert emitted[-1]["error"] == "media_changed"
    assert not spawned


def test_surface_scan_start_card_swap_serial_mismatch(tmp_path, monkeypatch):
    """Карта сменилась до старта скана → serial_mismatch по номеру носителя."""
    monkeypatch.setattr(H, "_system_mount_block", lambda d: (False, []))
    monkeypatch.setattr(H, "_device_identity", lambda d: "media-13-15728640")
    emitted = _emit_sink(monkeypatch)
    rc = H._cmd_surface_scan_start("/dev/sda", "media-12-15728640", LOG)
    assert rc == 2
    assert emitted[-1]["error"] == "serial_mismatch"


def test_badblocks_start_media_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(H, "_RECOVERY_DIR", tmp_path)
    monkeypatch.setattr(H, "_get_mounts_for_device", lambda d: [])
    monkeypatch.setattr(H, "_device_serial_smartctl", lambda d: "S1")
    monkeypatch.setattr(H, "_device_via_usb", lambda d: False)
    monkeypatch.setattr(H, "_SYSFS_BLOCK_DIR", tmp_path / "sys")
    _sysfs_node(tmp_path / "sys", "sdzz", removable="0", diskseq="42",
                size="100")
    monkeypatch.setattr(H, "_media_mark", lambda d: None)
    emitted = _emit_sink(monkeypatch)
    spawned = []
    monkeypatch.setattr(
        H.subprocess, "Popen", lambda *a, **k: spawned.append(a))

    rc = H._cmd_badblocks_start("/dev/sdzz", "S1", LOG, media_state="1-100")
    assert rc == 2
    assert emitted[-1]["error"] == "media_changed"
    assert not spawned


# ---------------------------------------------------------------------------
# Мастер стирания: нет серийного → ввод имени диска; identity уходит отдельно
# ---------------------------------------------------------------------------

def _wiz_providers():
    return {"manual_ok": lambda: True,
            "list_mounts": lambda: [],
            "is_system_disk": lambda m: False,
            "unmount": lambda p: None}


def test_erase_wizard_no_serial_asks_device_name(monkeypatch):
    """У карты нет серийного: «Далее» только после ввода имени устройства,
    а helper получает identity/метки отдельными параметрами."""
    import ui.wizards.erase_wizard as W

    sent = {}

    def fake_popen(device, serial, size, **kw):
        sent.update(device=device, serial=serial, size=size, **kw)
        return {"error": "test_stop"}

    monkeypatch.setattr(W.privileged_helper, "disk_erase_popen", fake_popen)
    wiz = W.EraseWizard("/dev/sdg", "", SIZE,
                        identity="media-12-15728640",
                        media_state="12-15728640", media_mark="PT,FS",
                        providers=_wiz_providers())
    confirm = wiz._steps[1]
    confirm.on_enter()

    assert confirm._ok          # проверки пройдены
    confirm.consent.setChecked(True)
    assert not confirm.can_continue()       # имя ещё не введено
    confirm.edit.setText("sdh")             # чужое имя
    assert not confirm.can_continue()
    confirm.edit.setText("sdg")
    assert confirm.can_continue()

    wiz._p["start"]()
    assert sent["serial"] == "media-12-15728640"   # в --serial идёт identity
    assert sent["media_state"] == "12-15728640"
    assert sent["media_mark"] == "PT,FS"


def test_erase_wizard_no_serial_no_identity_refused():
    """Ни серийного, ни номера носителя — стирать нельзя."""
    import ui.wizards.erase_wizard as W

    wiz = W.EraseWizard("/dev/sdg", "", SIZE, providers=_wiz_providers())
    confirm = wiz._steps[1]
    confirm.on_enter()
    assert not confirm._ok
    confirm.consent.setChecked(True)
    confirm.edit.setText("sdg")
    assert not confirm.can_continue()


def test_erase_wizard_serial_tail_unchanged(monkeypatch):
    """Обычный диск: по-прежнему последние 4 знака серийного."""
    import ui.wizards.erase_wizard as W

    sent = {}
    monkeypatch.setattr(
        W.privileged_helper, "disk_erase_popen",
        lambda device, serial, size, **kw: sent.update(serial=serial)
        or {"error": "x"})
    wiz = W.EraseWizard("/dev/sda", "WD-ABCD1234", SIZE,
                        identity="", providers=_wiz_providers())
    confirm = wiz._steps[1]
    confirm.on_enter()
    confirm.consent.setChecked(True)
    confirm.edit.setText("0000")
    assert not confirm.can_continue()
    confirm.edit.setText("1234")
    assert confirm.can_continue()
    wiz._p["start"]()
    assert sent["serial"] == "WD-ABCD1234"   # identity пуст — serial как был


# ---------------------------------------------------------------------------
# Панель поверхности: результат карты свой, после смены diskseq — чужой
# ---------------------------------------------------------------------------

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


@pytest.fixture
def panel(monkeypatch):
    import ui.widgets.surface_scan_panel as mod

    monkeypatch.setattr(mod, "CallWorker", _SyncWorker)
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    from ui.widgets.surface_scan_panel import SurfaceScanPanel

    store = DeviceStateStore()
    store._devices["/dev/sda"] = DeviceSnapshot(
        path="/dev/sda", model="M", serial="S1",
        capacity_bytes=500_000_000_000, device_type="FLASH")
    w = SurfaceScanPanel(store, helper_path="/tmp/fake-helper")
    yield w, store
    w.close()
    w.deleteLater()


def test_panel_sends_media_identity_and_hides_foreign(panel, monkeypatch):
    import core.privileged_helper as ph
    import ui.widgets.surface_scan_panel as mod

    calls = []
    monkeypatch.setattr(
        ph, "surface_scan_start_via_helper",
        lambda device, serial, **kw: calls.append(
            (device, serial, kw)) or {"ok": True})
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: {"ok": True, "running": False})
    monkeypatch.setattr(
        "ui.widgets.surface_scan_panel._confirm_q",
        lambda *a, **kw: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(
        mod, "media_identity", lambda d: "media-12-15728640")
    monkeypatch.setattr(
        mod, "media_capture",
        lambda d: ("media-12-15728640", "12-15728640", "PT1,FS1"))

    w, _store = panel
    w.set_device("/dev/sda")
    from core.device_capabilities import Capability
    w.set_capability(Capability(available=True))
    w._btn_scan_start.click()

    # в --serial ушёл номер носителя, в аргументах — метки смены
    device, serial, kw = calls[0]
    assert device == "/dev/sda" and serial == "media-12-15728640"
    assert kw["media_state"] == "12-15728640"
    assert kw["media_mark"] == "PT1,FS1"

    # результат своей карты — виден
    w._scan_meta_device = "/dev/sda"
    w._scan_meta_serial = "media-12-15728640"
    assert w._scan_identity_ok()

    # карту сменили (diskseq вырос) — тот же файл результата становится чужим
    monkeypatch.setattr(
        mod, "media_identity", lambda d: "media-13-15728640")
    assert not w._scan_identity_ok()


def test_panel_status_query_uses_identity(panel, monkeypatch):
    """Опрос статуса тоже по номеру носителя — иначе чужой файл откроется."""
    import core.privileged_helper as ph
    import ui.widgets.surface_scan_panel as mod

    seen = []
    monkeypatch.setattr(
        ph, "surface_scan_status_via_helper",
        lambda **kw: seen.append(kw) or {"ok": True, "running": False})
    monkeypatch.setattr(
        mod, "media_identity", lambda d: "media-12-15728640")
    w, _store = panel
    w.set_device("/dev/sda")
    w._check_scan_status_once()
    assert seen and seen[-1]["serial"] == "media-12-15728640"
