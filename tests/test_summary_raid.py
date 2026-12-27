"""W5.6: строка состояния RAID-массивов на экране «Сводка».

Только показ: чтение /proc/mdstat подменяется DI-параметром
mdstat_reader. Массивов нет → строка скрыта.
"""

from __future__ import annotations

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication(sys.argv)
    HAS_QT = True
except Exception:  # pragma: no cover - PyQt6 not installed
    HAS_QT = False

pytestmark = pytest.mark.skipif(not HAS_QT, reason="PyQt6 not available")


@pytest.fixture(autouse=True)
def _mock_block_device_presence(monkeypatch):
    from ui import main_window as mw

    monkeypatch.setattr(mw, "_is_present_block_device", lambda _p: True)


def _snap(path: str = "/dev/sda"):
    from core.device_state_store import DeviceSnapshot

    return DeviceSnapshot(
        path=path,
        model="TEST_DISK",
        health_status="Good",
        capacity_bytes=256_000_000_000,
        device_type="SSD",
        transport="SATA",
        temperature_c=33.0,
        last_updated_ts=time.monotonic() - 60.0,
    )


def _make_view(mdstat_reader):
    from core.device_state_store import DeviceStateStore
    from ui.views.summary_view import SummaryView

    store = DeviceStateStore()
    store._devices["/dev/sda"] = _snap("/dev/sda")
    return SummaryView(store, mdstat_reader=mdstat_reader)


def _arrays(text: str):
    from core.mdstat import parse

    return lambda: parse(text)


MDSTAT_OK = """Personalities : [raid1]
md0 : active raid1 sda1[0] sdb1[1]
      1953514496 blocks [2/2] [UU]

unused devices: <none>
"""

MDSTAT_DEGRADED = """Personalities : [raid1]
md0 : active raid1 sda1[0]
      1953514496 blocks [2/1] [U_]

unused devices: <none>
"""

MDSTAT_RESYNC = """Personalities : [raid5]
md1 : active raid5 sdd1[0] sde1[1] sdf1[2]
      5859436032 blocks level 5, 64k chunk, algorithm 2 [3/3] [UUU]
      [==========>..........]  resync = 52.5% (3073729920/5859436032) finish=244.9min speed=18951K/sec

unused devices: <none>
"""

MDSTAT_DEGRADED_CHECK = """Personalities : [raid1]
md0 : active raid1 sda1[0]
      1953514496 blocks [2/1] [U_]
      [=>...........]  check = 10.0% (195351449/1953514496) finish=88.2min speed=22123K/sec

unused devices: <none>
"""


def test_raid_line_hidden_when_no_arrays():
    view = _make_view(mdstat_reader=lambda: [])
    try:
        assert not view._raid_line.isVisible()
        assert view.raid_status_text() == ""
    finally:
        view.deleteLater()


def test_raid_line_ok():
    view = _make_view(mdstat_reader=_arrays(MDSTAT_OK))
    try:
        text = view.raid_status_text()
        assert "md0" in text
        assert "в порядке" in text
        assert view._raid_line.isVisible() or not view.isVisible()
    finally:
        view.deleteLater()


def test_raid_line_degraded():
    view = _make_view(mdstat_reader=_arrays(MDSTAT_DEGRADED))
    try:
        text = view.raid_status_text()
        assert "md0" in text
        assert "не хватает одного диска" in text
    finally:
        view.deleteLater()


def test_raid_line_resync_progress():
    view = _make_view(mdstat_reader=_arrays(MDSTAT_RESYNC))
    try:
        text = view.raid_status_text()
        assert "md1" in text
        assert "идёт перестроение" in text
        assert "52%" in text or "53%" in text
    finally:
        view.deleteLater()


def test_raid_line_degraded_during_check_keeps_warning():
    """Ревью: проверка массива не должна скрывать предупреждение о диске."""
    view = _make_view(mdstat_reader=_arrays(MDSTAT_DEGRADED_CHECK))
    try:
        text = view.raid_status_text()
        assert "md0" in text
        assert "не хватает дисков" in text
        assert "проверка" in text
        assert "10%" in text
    finally:
        view.deleteLater()


def test_raid_line_reader_error_hides_line():
    def _boom():
        raise OSError("no mdstat")

    view = _make_view(mdstat_reader=_boom)
    try:
        assert view.raid_status_text() == ""
        assert not view._raid_line.isVisible()
    finally:
        view.deleteLater()


def test_raid_line_no_action_buttons():
    """W5.6 — только просмотр: кнопок действий у RAID-строки нет."""
    from PyQt6.QtWidgets import QPushButton

    view = _make_view(mdstat_reader=_arrays(MDSTAT_DEGRADED))
    try:
        assert view._raid_line.findChildren(QPushButton) == []
        assert view._raid_line.accessibleName()
    finally:
        view.deleteLater()
