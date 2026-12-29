"""Пустое гнездо картридера — не диск; вставленная карта — диск."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import core.device_listener as dl
import core.mounts as mounts


@pytest.mark.parametrize("removable, size, empty", [
    ("1", "0", True),            # пустое гнездо
    ("1", "62333952", False),    # карта вставлена
    ("0", "0", False),           # отказавший диск: прятать нельзя
    ("0", "976773168", False),
])
def test_is_empty_slot(tmp_path, monkeypatch, removable, size, empty):
    monkeypatch.setattr(mounts, "_SYS_BLOCK", tmp_path)
    base = tmp_path / "sdx"
    base.mkdir()
    (base / "removable").write_text(removable + "\n")
    (base / "size").write_text(size + "\n")
    assert mounts.is_empty_slot("/dev/sdx") is empty


def test_missing_device_is_not_a_slot():
    assert mounts.is_empty_slot("/dev/sdx") is False


def test_card_insert_and_eject_look_like_hotplug(monkeypatch):
    listener = dl.DeviceListener()
    seen = []
    listener.device_added.connect(lambda d: seen.append(("added", d)))
    listener.device_removed.connect(lambda d: seen.append(("removed", d)))
    listener.device_changed.connect(lambda d: seen.append(("changed", d)))
    empty = [True]
    monkeypatch.setattr(dl, "is_empty_slot", lambda _d: empty[0])
    monkeypatch.setattr(listener, "_scan_sysfs",
                        lambda: set() if empty[0] else {"/dev/sdx"})

    listener._on_change("/dev/sdx")      # пустое гнездо молчит
    empty[0] = False
    listener._on_change("/dev/sdx")      # вставили карту
    listener._on_change("/dev/sdx")      # обычное изменение
    listener._on_change("/dev/sdx1")     # раздел — не новый диск
    empty[0] = True
    listener._on_change("/dev/sdx")      # вынули
    listener._on_change("/dev/sdx")
    assert seen == [("added", "/dev/sdx"), ("changed", "/dev/sdx"),
                    ("changed", "/dev/sdx1"), ("removed", "/dev/sdx")]


def test_monitor_skips_slot_while_card_is_out(tmp_path, monkeypatch):
    import modules.smart_monitor as sm
    from tests.test_smart_monitor import _make_monitor, _run_two_cycles
    card = tmp_path / "sdx"
    card.touch()
    polled = []

    def poll(device):
        polled.append(device)
        monkeypatch.setattr(sm, "is_empty_slot", lambda _d: True)
        return object()

    monitor = _make_monitor()
    assert _run_two_cycles(monitor, [str(card)], poll) == []
    assert polled == [str(card)]

    # Карту вернули раньше, чем пришло событие: опрос продолжается сам
    monkeypatch.setattr(sm, "is_empty_slot", lambda _d: False)
    updated = _run_two_cycles(monitor, monitor._devices, lambda _d: object())
    assert updated == [str(card)] * 2


def _main_handlers(**env):
    """Обработчики вложены в main(), поэтому берём их из исходника."""
    names = {"on_device_added", "on_device_removed", "on_device_status",
             "on_device_unreadable"}
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text())
    funcs = [n for n in ast.walk(tree)
             if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {f.name for f in funcs} == names
    base = {name: MagicMock() for name in (
        "logger", "monitor", "store", "time", "recompute_status", "DeviceStateStore",
        "_check_cycle_wear_alert", "_apply_persisted_power_profile_async")}
    base.update(devices_list=[], device_statuses={}, device_reasons={},
                device_meta={}, device_update_times={})
    base.update(env)
    exec(compile(ast.Module(body=funcs, type_ignores=[]), "main.py", "exec"), base)
    return base


def test_reinserted_card_returns_to_tray_menu():
    env = _main_handlers(devices_list=["/dev/sdx"])
    disk = SimpleNamespace(get_overall_status_color=lambda: "green", get_raw=lambda: {})

    env["on_device_removed"]("/dev/sdx")
    env["monitor"]._is_present.return_value = False
    env["on_device_status"]("/dev/sdx", disk)      # запоздавший ответ опроса
    assert env["devices_list"] == [] and env["device_statuses"] == {}
    env["monitor"]._is_present.return_value = True
    env["on_device_added"]("/dev/sdx")
    env["monitor"].request_refresh.assert_called_once()
    env["on_device_status"]("/dev/sdx", disk)
    env["on_device_status"]("/dev/sdx", disk)
    assert env["devices_list"] == ["/dev/sdx"]


def test_unreadable_disk_gets_a_card():
    """SMART не прочитался — диск всё равно виден; прежние показания целы."""
    import time
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    store = DeviceStateStore()
    env = _main_handlers(store=store, DeviceStateStore=DeviceStateStore, time=time)

    env["monitor"]._is_present.return_value = False
    env["on_device_unreadable"]("/dev/sdzz")
    assert store.device("/dev/sdzz") is None and env["devices_list"] == []

    env["monitor"]._is_present.return_value = True
    env["on_device_unreadable"]("/dev/sdzz")
    first = store.device("/dev/sdzz")
    assert first.health_status == "Unknown" and first.error_message
    assert first.transport == ""
    assert env["devices_list"] == ["/dev/sdzz"]
    assert env["device_statuses"] == {"/dev/sdzz": "unknown"}
    env["on_device_unreadable"]("/dev/sdzz")       # карточка не «устаревает»
    assert store.device("/dev/sdzz").last_updated_ts > first.last_updated_ts
    assert env["devices_list"] == ["/dev/sdzz"]

    # Показания с прошлого запуска целы, но в трее диск уже учтён
    cached = DeviceSnapshot(path="/dev/sdyy", model="WD Blue",
                            health_status="Good", from_cache=True)
    store.publish_snapshot(cached)
    env["on_device_unreadable"]("/dev/sdyy")
    assert store.device("/dev/sdyy") is cached
    assert env["device_statuses"]["/dev/sdyy"] == "unknown"
    assert env["device_meta"]["/dev/sdyy"]["model"] == "WD Blue"


@pytest.mark.parametrize("poll", [lambda _d: None, lambda _d: 1 / 0])
def test_monitor_reports_unreadable_disk(tmp_path, poll):
    from tests.test_smart_monitor import _make_monitor, _run_two_cycles
    disk = tmp_path / "sdx"
    disk.touch()
    monitor = _make_monitor()
    failed = []
    monitor.device_unreadable.connect(failed.append)
    assert _run_two_cycles(monitor, [str(disk)], poll) == []
    assert failed == [str(disk)] * 2


def _fake_flash(tmp_path, monkeypatch, *, luns=1, product="UDisk"):
    import core.device_state_store as dss
    usb = tmp_path / "devices/usb1/1-1"
    block = None
    for lun in range(luns):
        scsi = usb / f"1-1:1.0/host6/target6:0:0/6:0:0:{lun}"
        disk = scsi / "block" / f"sdx{lun or ''}"
        (disk / "queue").mkdir(parents=True)
        for name, text in {"removable": "1", "size": "15728640",
                           "queue/rotational": "1"}.items():
            (disk / name).write_text(text + "\n")
        (scsi / "vendor").write_text("General \n")
        (scsi / "model").write_text("UDisk           \n")
        (disk / "device").symlink_to(scsi)
        block = block or disk
    (usb / "idVendor").write_text("abcd\n")
    (usb / "serial").write_text("SN42\n")
    (usb / "product").write_text(product + "\n")
    root = tmp_path / "block"
    root.mkdir()
    (root / "sdx").symlink_to(block)
    monkeypatch.setattr(dss, "_SYS_BLOCK", root)
    return dss.DeviceStateStore


def test_flash_drive_without_smart_is_not_a_problem(tmp_path, monkeypatch):
    from core.device_capabilities import _kind
    from core.guided_decision import GuidedDecisionSupport
    from core.health_gatekeeper import GatekeeperVerdict, evaluate
    store = _fake_flash(tmp_path, monkeypatch)
    snap = store.snapshot_from_smart_dict("/dev/sdx", {"smart_support": {"available": False}})
    assert (snap.model, snap.serial) == ("General UDisk", "SN42")
    assert (snap.device_type, snap.transport) == ("Flash", "USB")   # ядро твердит «HDD»
    assert snap.capacity_bytes == 15728640 * 512
    assert snap.health_status == "NoSmart" and not snap.smart_enabled
    assert _kind("flash", True, True, True) == "usb_flash"
    # тест скорости разрешён, кнопка карточки ведёт к проверке, а не к сбросу порта
    assert evaluate(snap.health_status).verdict == GatekeeperVerdict.ALLOW
    assert GuidedDecisionSupport().recommend({"risk": "Unknown"}, snap).action == "monitor"

    # Диск со SMART остаётся собой, а ошибка опроса не выдаётся за норму
    hdd = store.snapshot_from_smart_dict("/dev/sdx", {"rotation_rate": 5400})
    assert hdd.device_type == "HDD" and hdd.health_status == "Unknown"
    failed = store.unreadable_snapshot("/dev/sdx")
    assert failed.model == "General UDisk" and failed.health_status == "Unknown"


@pytest.mark.parametrize("answer", [
    {},
    {"smart_support": {"available": True, "enabled": False}},
    {"smart_support_unavailable": True, "smartctl": {"messages": [
        {"string": "Smartctl open device: /dev/sdx failed: Permission denied"}]}},
    {"smart_support_unavailable": True, "smartctl": {"messages": [
        {"string": "Read Device Identity failed: Input/output error"}]}},
])
def test_flash_read_failure_stays_no_data(tmp_path, monkeypatch, answer):
    store = _fake_flash(tmp_path, monkeypatch)
    snap = store.snapshot_from_smart_dict("/dev/sdx", answer)
    assert snap.health_status == "Unknown" and snap.smart_enabled


@pytest.mark.parametrize("reader", [{"luns": 2}, {"product": "USB Card Reader"}])
def test_card_reader_serial_is_not_the_card_serial(tmp_path, monkeypatch, reader):
    store = _fake_flash(tmp_path, monkeypatch, **reader)
    assert store.snapshot_from_smart_dict("/dev/sdx", {}).serial == ""


def test_disk_volumes(monkeypatch):
    import json
    from ui.widgets.disk_card import volumes_text

    def part(name, fstype, label=None, mp=None, size=None, used=None, free=None):
        return {"name": name, "fstype": fstype, "label": label, "mountpoints": mp if isinstance(mp, list) else [mp],
                "fssize": size, "fsused": used, "fsavail": free}

    def volumes(*parts):
        out = json.dumps({"blockdevices": [{"name": "sdx", "children": list(parts)}]})
        monkeypatch.setattr(mounts.subprocess, "run",
                            lambda *a, **k: SimpleNamespace(stdout=out))
        return mounts.disk_volumes("/dev/sdx")

    # /boot, swap и неподключённые не показываем; большой том — первым; LUKS — по содержимому
    luks = {**part("sdx5", "crypto_LUKS"), "children": [
        part("home", "ext4", mp="/home", size="500000000000", used="100000000000",
             free="375000000000")]}
    vols = volumes(part("sdx1", "vfat", mp="/boot/efi", size="5", used="1", free="4"),
                   part("sdx2", "swap", mp="[SWAP]"), part("sdx3", "ntfs", label="System"),
                   part("sdx4", "exfat", label="L", mp="/media/me/MY", size="8000000000",
                        used="8000000000", free="0"), luks)
    assert [(v["name"], v["fstype"]) for v in vols] == [("/home", "ext4"), ("MY", "exfat")]
    first, second = volumes_text(vols).split("\n")
    assert all(x in first for x in ("100", "500", "375")) and "0.0" in second
    assert volumes_text(vols * 2).endswith(" · +1")

    # btrfs подключён сразу в несколько мест, одно из них под /boot
    btrfs = part("sdx1", "btrfs", mp=["/boot/grub2", "/home", "/"], size="9", used="1", free="8")
    assert [v["name"] for v in volumes(btrfs)] == ["/"]

    # ничего не подключено — хотя бы метка и файловая система
    assert volumes_text(volumes(part("sdx1", "exfat", label="MY"))) == "MY · exfat"
    assert volumes_text(volumes()) == ""


def test_tray_does_not_count_flash_as_unknown():
    snap = SimpleNamespace(health_status="NoSmart", model="General UDisk", serial="")
    env = _main_handlers()
    env["DeviceStateStore"].snapshot_from_smart_dict.return_value = snap
    disk = SimpleNamespace(get_overall_status_color=lambda: "unknown", get_raw=lambda: {"a": 1})
    env["on_device_status"]("/dev/sdx", disk)
    assert env["device_statuses"] == {"/dev/sdx": "nosmart"}
    assert env["device_meta"]["/dev/sdx"]["model"] == "General UDisk"


def test_helper_answer_survives_local_permission_error(monkeypatch):
    """Режим fallback: ответ helper'а о флешке не затирается локальным отказом."""
    import json
    import core.smart_parser as sp
    denied = {"smartctl": {"messages": [{"string": "open failed: Permission denied"}]}}
    monkeypatch.setattr(sp, "should_use_helper_first", lambda _d: False)
    monkeypatch.setattr(sp, "_candidate_device_types", lambda *a, **k: [None, "scsi"])
    monkeypatch.setattr(sp.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=2, stdout=json.dumps(denied), stderr=""))
    monkeypatch.setattr(sp, "read_smart_via_helper",
                        lambda *a, **k: {"user_capacity": {"bytes": 8}})
    monkeypatch.setattr(sp, "_permission_config", lambda: (sp.HELPER_MODE_FALLBACK, "x"))
    result = sp.read_smart("/dev/sdx")
    assert result["smart_support_unavailable"] and result["user_capacity"] == {"bytes": 8}


@pytest.mark.parametrize("helper_first", [True, False])
@pytest.mark.parametrize("scsi_first", [True, False])
@pytest.mark.parametrize("scsi_answer, status", [
    ({"user_capacity": {"bytes": 8}, "smart_support": {"available": False}}, "NoSmart"),
    ({"rotation_rate": 0, "smart_support": {"available": False}}, "NoSmart"),
    # дешёвая флешка: smartctl вышел сразу после имени и размера
    ({"scsi_product": "UDisk", "user_capacity": {"bytes": 8}}, "NoSmart"),
    # имя и размер есть, но диск не готов к работе
    ({"scsi_product": "UDisk", "user_capacity": {"bytes": 8},
      "device_type": {"name": "disk"}}, "Unknown"),
    # размер есть, но smartctl прямо сообщает об ошибке чтения
    ({"scsi_product": "UDisk", "user_capacity": {"bytes": 8}, "smartctl": {"messages": [
        {"string": "Read Device Identity failed: Input/output error"}]}}, "Unknown"),
    ({"scsi_product": "UDisk"}, "Unknown"),          # размер прочитать не удалось
    ({}, "Unknown"),                                 # диск отвечает только ошибками
])
def test_flash_status_from_all_probe_types(tmp_path, monkeypatch, helper_first,
                                           scsi_first, scsi_answer, status):
    import json
    import core.smart_parser as sp
    store = _fake_flash(tmp_path, monkeypatch)
    broken = {"smartctl": {"messages": [
        {"string": "Read Device Identity failed: Input/output error"}]}}
    answers = {None: broken, "sat": broken, "scsi": scsi_answer or broken}
    order = ["scsi", None, "sat"] if scsi_first else [None, "sat", "scsi"]
    mode = sp.HELPER_MODE_ONLY if helper_first else sp.HELPER_MODE_DIRECT
    monkeypatch.setattr(sp, "_permission_config", lambda: (mode, "x"))
    monkeypatch.setattr(sp, "should_use_helper_first", lambda _d: helper_first)
    monkeypatch.setattr(sp, "_candidate_device_types", lambda *a, **k: order)
    monkeypatch.setattr(sp.shutil, "which", lambda _n: "/usr/sbin/smartctl")
    monkeypatch.setattr(sp, "read_smart_via_helper",
                        lambda *a, device_type=None, **k: answers[device_type])
    monkeypatch.setattr(sp.subprocess, "run", lambda cmd, **k: SimpleNamespace(
        returncode=2, stderr="",
        stdout=json.dumps(answers[cmd[cmd.index("-d") + 1] if "-d" in cmd else None])))
    snap = store.snapshot_from_smart_dict("/dev/sdx", sp.read_smart("/dev/sdx"))
    assert snap.health_status == status


def test_failure_report_beats_smart_absent(monkeypatch):
    import core.smart_parser as sp
    answers = {None: {"smart_support": {"available": False}},
               "scsi": {"smart_status": {"passed": False}}}
    monkeypatch.setattr(sp, "_permission_config", lambda: (sp.HELPER_MODE_ONLY, "x"))
    monkeypatch.setattr(sp, "should_use_helper_first", lambda _d: True)
    monkeypatch.setattr(sp, "_candidate_device_types", lambda *a, **k: [None, "scsi"])
    monkeypatch.setattr(sp, "read_smart_via_helper",
                        lambda *a, device_type=None, **k: answers[device_type])
    assert sp.read_smart("/dev/sdx")["smart_status"] == {"passed": False}
