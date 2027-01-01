"""Пустое гнездо картридера — не диск; вставленная карта — диск."""
import ast
import time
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


def _main_handlers(extra_names=frozenset(), **env):
    """Обработчики вложены в main(), поэтому берём их из исходника."""
    names = {"on_device_added", "on_device_removed", "on_device_status",
             "on_device_unreadable", "_media_apply_result", "_same_size",
             "_media_worker_done"} | set(extra_names)
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text())
    funcs = [n for n in ast.walk(tree)
             if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {f.name for f in funcs} == names, \
        "в main() нет: " + repr(names - {f.name for f in funcs})
    base = {name: MagicMock() for name in (
        "logger", "monitor", "store", "time", "recompute_status", "DeviceStateStore",
        "_check_cycle_wear_alert", "_apply_persisted_power_profile_async")}
    base.update(devices_list=[], device_statuses={}, device_reasons={},
                device_meta={}, device_update_times={},
                _media_connect_ts={}, _media_fault_fp={},
                _media_eval_gen={}, _media_pending={}, _media_removed_ts={},
                _media_alerted={}, _media_probe=MagicMock(),
                _show_new_media=MagicMock(), open_media_details=MagicMock())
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
    {"smart_support_unavailable": True, "smartctl": {"messages": [
        {"string": "Smartctl open device: /dev/sdx failed: Permission denied"}]}},
    {"smart_support_unavailable": True, "smartctl": {"messages": [
        {"string": "Read Device Identity failed: Input/output error"}]}},
])
def test_flash_read_failure_stays_no_data(tmp_path, monkeypatch, answer):
    store = _fake_flash(tmp_path, monkeypatch)
    snap = store.snapshot_from_smart_dict("/dev/sdx", answer)
    assert snap.health_status == "Unknown" and snap.smart_enabled


@pytest.mark.parametrize("answer", [
    {"smart_support": {"available": True, "enabled": False}},
    {"smart_support": {"available": True, "enabled": True}, "temperature": {"current": 38}},
    {"temperature": {"current": 38}},
])
def test_reader_answers_without_health_is_no_smart(tmp_path, monkeypatch, answer):
    """Ридер отвечает от себя, а о здоровье карты молчит — это не «Нет данных»."""
    store = _fake_flash(tmp_path, monkeypatch)
    snap = store.snapshot_from_smart_dict("/dev/sdx", answer)
    assert snap.health_status == "NoSmart" and snap.health_reason == "flash_no_smart"
    failed = store.snapshot_from_smart_dict("/dev/sdx", {**answer, "smart_status": {"passed": False}})
    assert failed.health_status == "Failed"
    # тот же ответ вместе с ошибкой чтения нормой не считается
    for ctl in ({"messages": [{"string": "Read SMART Data failed: Input/output error"}]},
                {"exit_status": 4}):
        broken = store.snapshot_from_smart_dict("/dev/sdx", {**answer, "smartctl": ctl})
        assert broken.health_status != "NoSmart"
    # «здоров» без показателей — ответ самого ридера, даже если прочие команды не удались
    for ctl in ({}, {"exit_status": 4}):
        said_ok = store.snapshot_from_smart_dict(
            "/dev/sdx", {**answer, "smart_support": {"available": True, "enabled": True},
                         "smart_status": {"passed": True}, "smartctl": ctl})
        assert said_ok.health_status == "NoSmart"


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


# ---------------- круг 3: липкая пометка и чистая проверка ------------------

def _media_env(**env):
    env.setdefault("_media_workers", [])
    env.setdefault("_media_eval_gen", {})
    env.setdefault("_media_live_state", lambda p: "5-999")
    env.setdefault("_media_probe", MagicMock())
    env.setdefault("notifier", MagicMock())
    env.setdefault("URGENCY_NORMAL", 1)
    env.setdefault("time", __import__("time"))
    return _main_handlers(
        {"_media_worker_done", "_after_check", "on_device_removed"}, **env)


def test_sticky_fault_bound_to_media_generation():
    """Липкое «сбояли» хранится с поколением носителя (state) и меткой —
    замене карты на том же пути чужое предупреждение не достаётся."""
    store = MagicMock()
    env = _media_env(store=store)
    res = {"path": "/dev/sdc", "state": "5-999", "gen": 0,
           "note": {"kind": "warn", "source": "journal", "fp": "1:2",
                    "mark": "UUID-9", "notify": False, "text": "x"}}
    env["_media_worker_done"](res)
    assert env["_media_fault_fp"]["/dev/sdc"] == {
        "fp": "1:2", "mark": "UUID-9", "state": "5-999"}


def test_stale_eval_result_dropped():
    """Оценка, улетевшая до чистой проверки (gen сменился), не применяется."""
    store = MagicMock()
    env = _media_env(store=store)
    env["_media_eval_gen"]["/dev/sdc"] = 5
    res = {"path": "/dev/sdc", "state": "5-999", "gen": 4,
           "note": {"kind": "warn", "source": "journal", "fp": "1:0",
                    "mark": "", "notify": False, "text": "x"}}
    env["_media_worker_done"](res)
    assert "/dev/sdc" not in env["_media_fault_fp"]
    store.set_media_note.assert_not_called()


def test_info_check_does_not_clear_sticky_fault():
    """Бенчмарк/прерванная проверка не снимают липкое «сбояли» и не
    двигают журнальный срез — иначе хвост журнала затрёт предупреждение."""
    env = _media_env()
    env["_media_fault_fp"]["/dev/sdc"] = {
        "fp": "1:2", "mark": "M", "state": "5-999"}
    env["_media_connect_ts"]["/dev/sdc"] = (100.0, "5-999")
    for kind, result in (("benchmark", "passed"),
                         ("flash_f3", "aborted"),
                         ("full_check", "passed")):  # нет metrics.steps
        env["_after_check"]("/dev/sdc", kind, result, "M", None)
        assert env["_media_fault_fp"].get("/dev/sdc")
        assert env["_media_connect_ts"]["/dev/sdc"][0] == 100.0


def test_clean_health_check_clears_sticky_fault():
    """Чистая f3 той же карты: липкое снято, срез журнала сдвинут,
    оценки старого поколения инвалидированы."""
    env = _media_env()
    env["_media_fault_fp"]["/dev/sdc"] = {
        "fp": "1:2", "mark": "M", "state": "5-999"}
    env["_media_connect_ts"]["/dev/sdc"] = (100.0, "5-999")
    env["_after_check"]("/dev/sdc", "flash_f3", "passed", "M", None)
    assert "/dev/sdc" not in env["_media_fault_fp"]
    assert env["_media_connect_ts"]["/dev/sdc"][0] > 100.0
    assert env["_media_eval_gen"]["/dev/sdc"] == 1
    env["_media_probe"].assert_called()


def test_clean_check_of_other_media_keeps_sticky():
    """Чистая проверка ДРУГОЙ карты (метка не совпала) липкое не снимает."""
    env = _media_env()
    env["_media_fault_fp"]["/dev/sdc"] = {
        "fp": "1:2", "mark": "M", "state": "5-999"}
    env["_media_connect_ts"]["/dev/sdc"] = (100.0, "5-999")
    env["_after_check"]("/dev/sdc", "flash_f3", "passed", "OTHER", None)
    assert env["_media_fault_fp"].get("/dev/sdc")
    assert env["_media_connect_ts"]["/dev/sdc"][0] == 100.0


def test_failed_notification_retried_not_marked():
    """send() отказало (cooldown) — ключ НЕ помечается «уже уведомляли»:
    следующая оценка повторит попытку (круг 8)."""
    from unittest.mock import MagicMock
    sent = MagicMock(return_value=False)
    notifier = SimpleNamespace(status_change_alerts=True, send=sent)
    env = _main_handlers(
        extra_names={"_media_worker_done"},
        notifier=notifier, store=MagicMock(),
        _media_workers=[], _media_probing=set(), _media_pending={},
        _media_live_state=lambda p: "1-1",
        URGENCY_NORMAL="normal", _=lambda s: s)
    done = env["_media_worker_done"]
    res = {"path": "/dev/sdx", "state": "1-1", "gen": 0,
           "note": {"kind": "warn", "source": "history", "mark": "M",
                    "fp": "e1:r0", "text": "t", "notify": True}}
    done(res)
    done(dict(res))
    assert env["_media_alerted"] == {}        # не помечено — будет ретрай
    assert sent.call_count == 2


def _alerts(**env):
    """(обработчики, список отправленных) — уведомления всегда уходят."""
    sent = []
    notifier = SimpleNamespace(
        status_change_alerts=True,
        send=lambda *a, **k: sent.append((a, k)) or True)
    return _media_env(notifier=notifier, store=MagicMock(),
                      _=lambda s: s, **env), sent


def _fault(fp, mark="M", state="5-999", gen=0):
    return {"path": "/dev/sdx", "state": state, "gen": gen,
            "note": {"kind": "warn", "source": "journal", "mark": mark,
                     "fp": fp, "text": "t", "notify": True}}


def test_ongoing_fault_notifies_once():
    """Ридер сбрасывается без конца: отпечаток журнала каждую минуту новый,
    метка то читается, то нет — уведомление одно."""
    env, sent = _alerts()
    for fp, mark in (("e1", "M"), ("e2", "M"), ("e3", ""), ("e4", "M")):
        env["_media_worker_done"](_fault(fp, mark))
    assert len(sent) == 1

    env["_after_check"]("/dev/sdx", "flash_f3", "passed", "M", None)
    env["_media_worker_done"](_fault("e5", gen=1))    # сбой после чистой проверки
    assert len(sent) == 2
    env["_media_worker_done"](_fault("e6", "OTHER", gen=1))    # другая карта
    assert len(sent) == 3
    env["on_device_removed"]("/dev/sdx")              # вынули и вставили снова
    env["_media_worker_done"](_fault("e7", "OTHER", gen=2))
    assert len(sent) == 4


def test_other_card_without_eject_event_resets_notification():
    """A сбоила → на её месте B (без сбоев) → снова A: предупредить опять."""
    env, sent = _alerts()
    env["_media_worker_done"](_fault("e1", "A"))
    calm = _fault("x", "B")
    calm["note"].update(kind="unchecked", notify=False)
    env["_media_worker_done"](calm)
    env["_media_worker_done"](_fault("e2", "A"))
    assert len(sent) == 2


def test_media_state_flap_does_not_repeat_notification():
    """Сбоящий ридер меняет diskseq без извлечения карты — это не новая карта."""
    import core.maintenance_manager as mm
    env, sent = _alerts()
    env["_media_worker_done"](_fault("e1"))
    probe = _main_handlers({"_media_probe"}, **{
        k: env[k] for k in ("_media_alerted", "_media_connect_ts", "_media_eval_gen")},
        _media_probing=set(), _media_workers=[], history_store=None, time=time,
        _is_media_card=lambda p: True, _media_live_state=lambda p: "6-999")
    old, mm.CallWorker = mm.CallWorker, MagicMock()
    try:
        probe["_media_probe"]("/dev/sdx")
    finally:
        mm.CallWorker = old
    env["_media_live_state"] = lambda p: "6-999"
    env["_media_worker_done"](_fault("e2", state="6-999",
                                     gen=env["_media_eval_gen"]["/dev/sdx"]))
    assert len(sent) == 1


@pytest.mark.parametrize("state, mark, kept", [
    ("6-999", "M", True),        # ридер сбросился, карта та же
    ("6-999", "", True),         # метка из-за сбоя не прочиталась
    ("6-999", "OTHER", False),   # другая карта того же объёма
    ("6-500", "", False),        # другой объём
])
def test_warning_survives_reader_reset(monkeypatch, state, mark, kept):
    """Номер карты сменился, в журнале ещё пусто — пометка о сбое остаётся."""
    import core.maintenance_manager as mm
    from core import media_watch
    monkeypatch.setattr(media_watch, "evaluate_card", lambda *a, **k: None)
    monkeypatch.setattr(media_watch, "_mark_reader", lambda p: mark)
    got = []

    class Now:
        def __init__(self, fn, parent=None): self.fn, self.done = fn, MagicMock()
        def isRunning(self): return False
        def start(self): got.append(self.fn())
    monkeypatch.setattr(mm, "CallWorker", Now)
    _main_handlers(
        {"_media_probe", "_same_size"}, history_store=None, time=time,
        _media_probing=set(), _media_workers=[],
        _is_media_card=lambda p: True, _media_live_state=lambda p: state,
        _media_connect_ts={"/dev/sdx": (1.0, "5-999")},
        _media_fault_fp={"/dev/sdx": {"fp": "e", "mark": "M", "state": "5-999"}},
    )["_media_probe"]("/dev/sdx", check_journal=False)
    assert ((got[0]["note"] or {}).get("kind") == "warn") is kept


def test_journal_warning_applied_after_reader_reset():
    """Пока оценка шла, ридер сбросился: предупреждение журнала не теряем,
    а при другом объёме (другая карта) — отбрасываем."""
    for live, shown in (("6-999", 1), ("6-500", 0)):
        env, sent = _alerts()
        env["_media_live_state"] = lambda p, live=live: live
        env["_media_worker_done"](_fault("e1", state="5-999"))
        assert len(sent) == shown
        # Привязана к карте, которую оценивали: следующая оценка сверит метку.
        if shown:
            assert env["_media_fault_fp"]["/dev/sdx"]["state"] == "5-999"


def test_notification_says_where_to_look_and_opens_details():
    env, sent = _alerts()
    env["_media_worker_done"](_fault("e1"))
    (_title, body), kw = sent[0]
    assert "Сводка → Подробности → Проверить ридер и карту" in body
    kw["on_click"]()
    env["open_media_details"].assert_called_once_with("/dev/sdx")


def test_card_appears_before_smart_answers():
    """Карточка не ждёт опроса: сбоящий ридер держит его до минуты."""
    from core.device_state_store import DeviceSnapshot, DeviceStateStore
    store = DeviceStateStore()
    env = _main_handlers({"_show_new_media"}, store=store, time=time,
                         DeviceStateStore=DeviceStateStore,
                         _is_media_card=lambda p: p == "/dev/sdzz")
    env["on_device_added"]("/dev/sdzz")
    env["on_device_added"]("/dev/sdzz1")       # раздел — не отдельная карта
    assert store.device_paths() == ["/dev/sdzz"]
    snap = store.device("/dev/sdzz")
    assert snap.health_reason == "reading" and not snap.error_message

    env["monitor"]._is_present.return_value = True
    env["on_device_unreadable"]("/dev/sdzz")   # опрос не удался — так и сказать
    assert store.device("/dev/sdzz").error_message
    ready = DeviceSnapshot(path="/dev/sdzz", health_status="NoSmart")
    store.publish_snapshot(ready)
    env["on_device_added"]("/dev/sdzz")        # готовые показания не затираем
    assert store.device("/dev/sdzz") is ready


def test_probe_requested_while_running_is_queued():
    """Переоценка, запрошенная во время идущей, не роняется — по концу
    воркера запускается заново на свежей базе (круг 8)."""
    from unittest.mock import MagicMock
    works = []

    class FakeWorker:
        def __init__(self, fn, parent=None):
            works.append(fn)
            self.done = MagicMock()
        def isRunning(self): return True
        def start(self): pass

    import core.maintenance_manager as mm
    old = mm.CallWorker
    mm.CallWorker = FakeWorker
    try:
        env = _main_handlers(
            extra_names={"_media_probe", "_media_worker_done"},
            store=MagicMock(), history_store=None, time=time,
            _media_workers=[], _media_probing=set(), _media_pending={},
            _is_media_card=lambda p: True,
            _media_live_state=lambda p: "1-1",
            URGENCY_NORMAL="normal", _=lambda s: s)
        env["_media_probe"]("/dev/sdx")
        env["_media_probe"]("/dev/sdx")          # вторая — в очередь
        assert len(works) == 1
        assert env["_media_pending"].get("/dev/sdx") is True
        res = works[0]()
        env["_media_worker_done"](res)           # конец → отложенная оценка
        assert len(works) == 2
        assert "/dev/sdx" not in env["_media_pending"]
    finally:
        mm.CallWorker = old


def test_journal_episode_not_marked_before_send():
    """Эпизод сбоя помечается «уведомлено» только после реальной
    отправки: отказ send()/выключенные уведомления не хоронят его
    навсегда (круг 9)."""
    from unittest.mock import MagicMock
    sent = MagicMock(return_value=False)
    notifier = SimpleNamespace(status_change_alerts=True, send=sent)
    env = _main_handlers(
        notifier=notifier, store=MagicMock(),
        _media_live_state=lambda p: "1-1",
        URGENCY_NORMAL="normal", _=lambda s: s)
    done = env["_media_apply_result"]
    res = {"path": "/dev/sdx", "state": "1-1", "gen": 0,
           "note": {"kind": "warn", "source": "journal", "mark": "M",
                    "fp": "e1:r0", "text": "t", "notify": True}}
    done(res)
    done(dict(res))
    assert env["_media_alerted"] == {}   # не помечен — ретрай
    assert sent.call_count == 2

    # Уведомления выключены: эпизод тоже не сгорает — после включения
    # он всё ещё способен уведомить.
    notifier.status_change_alerts = False
    done(dict(res))
    assert sent.call_count == 2
    assert env["_media_alerted"] == {}
    notifier.status_change_alerts = True
    sent.return_value = True
    done(dict(res))
    assert sent.call_count == 3
    assert env["_media_alerted"]            # отправлено → помечен


def test_probe_cutoff_covers_detection_lag():
    """Срез журнала начинается за 3 с до обнаружения (poll-задержка) —
    ошибка вставки не теряется, но ошибки прошлого носителя (до
    последнего удаления) по-прежнему отсекаются (круг 9)."""
    from unittest.mock import MagicMock
    t0 = 1_000_000.0
    now = [t0]
    fake_time = SimpleNamespace(time=lambda: now[0])
    works = []

    class FakeWorker:
        def __init__(self, fn, parent=None):
            works.append(fn)
            self.done = MagicMock()
        def isRunning(self): return False
        def start(self): pass

    import core.maintenance_manager as mm
    old = mm.CallWorker
    mm.CallWorker = FakeWorker
    try:
        env = _main_handlers(
            extra_names={"_media_probe", "on_device_removed"},
            store=MagicMock(), history_store=None, time=fake_time,
            _media_workers=[], _media_probing=set(), _media_pending={},
            _media_removed_ts={}, _media_live_state=lambda p: "1-1",
            _is_media_card=lambda p: True,
            URGENCY_NORMAL="normal", _=lambda s: s)
        # карта извлекалась в t0-4; новую обнаружили в t0+2 (poll-лаг)
        now[0] = t0 - 4.0
        env["on_device_removed"]("/dev/sdx")     # метка rm=t0-4
        now[0] = t0 + 2.0
        env["_media_probe"]("/dev/sdx")
        since = env["_media_connect_ts"]["/dev/sdx"][0]
        assert since == t0 - 1.0                 # с лаг-запасом назад
        # а извлечение внутри лаг-окна зажимает срез — прошлое поколение
        # своих ошибок новой карте не отдаёт
        env["_media_connect_ts"].pop("/dev/sdx")
        env["_media_probing"].discard("/dev/sdx")
        now[0] = t0 - 1.0
        env["on_device_removed"]("/dev/sdx")     # rm=t0-1
        now[0] = t0 + 2.0
        env["_media_probe"]("/dev/sdx")
        assert env["_media_connect_ts"]["/dev/sdx"][0] == t0 - 1.0
    finally:
        mm.CallWorker = old
