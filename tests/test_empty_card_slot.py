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


def test_reinserted_card_returns_to_tray_menu():
    """Обработчики вложены в main(), поэтому берём их из исходника."""
    names = {"on_device_added", "on_device_removed", "on_device_status"}
    tree = ast.parse((Path(__file__).parents[1] / "main.py").read_text())
    funcs = [n for n in ast.walk(tree)
             if isinstance(n, ast.FunctionDef) and n.name in names]
    assert {f.name for f in funcs} == names
    env = {name: MagicMock() for name in (
        "logger", "monitor", "store", "time", "recompute_status", "DeviceStateStore",
        "_check_cycle_wear_alert", "_apply_persisted_power_profile_async")}
    env.update(devices_list=["/dev/sdx"], device_statuses={}, device_reasons={},
               device_meta={}, device_update_times={})
    exec(compile(ast.Module(body=funcs, type_ignores=[]), "main.py", "exec"), env)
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
