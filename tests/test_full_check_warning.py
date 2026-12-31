"""Tests for ui/widgets/full_check_warning.py — окно «Перед проверкой» (F8)."""

import sys
from types import SimpleNamespace

import pytest
from PyQt6.QtWidgets import QApplication, QDialog

from ui.widgets.full_check_warning import (
    FullCheckWarningDialog,
    has_battery,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication(sys.argv)


class _FakeInhibitor:
    def __init__(self, available: bool):
        self._available = available

    def available(self) -> bool:
        return self._available


def _dialog(**kwargs):
    kwargs.setdefault("step_keys", ["smart", "error_log"])
    kwargs.setdefault("is_laptop", False)
    kwargs.setdefault("sleep_inhibitor", _FakeInhibitor(True))
    return FullCheckWarningDialog(**kwargs)


def test_base_items_present(app):
    dlg = _dialog()
    text = "\n".join(dlg.warning_items)
    assert "Проверка займёт" in text
    assert "не отключайте диск" in text
    assert "Не выключайте компьютер" in text
    assert "её можно свернуть" in text
    assert "копирование, форматирование" in text


def test_time_estimate_uses_fmt_remaining(app):
    # smart=15s + error_log=5s → «около минуты»
    dlg = _dialog()
    assert dlg.warning_items[0].startswith("Проверка займёт около минуты")


def test_time_estimate_from_snap(app):
    snap = SimpleNamespace(capacity_bytes=500_000_000_000,
                           device_type="hdd")
    dlg = _dialog(step_keys=["surface"], snap=snap)
    assert "Проверка займёт" in dlg.warning_items[0]
    assert "~" in dlg.warning_items[0]


def test_no_estimate_fallback(app):
    dlg = _dialog(step_keys=["unknown_step"], snap=None)
    assert "некоторое время" in dlg.warning_items[0]


def test_desktop_no_battery_line(app):
    dlg = _dialog(is_laptop=False)
    assert not any("зарядк" in i for i in dlg.warning_items)


def test_laptop_adds_battery_line(app):
    dlg = _dialog(is_laptop=True)
    assert any("Подключите зарядку" in i for i in dlg.warning_items)


def test_confirm_health_adds_wear_line(app):
    dlg = _dialog(health_status="Caution")
    assert any("признаками износа" in i for i in dlg.warning_items)


def test_good_health_no_wear_line(app):
    dlg = _dialog(health_status="Good")
    assert not any("признаками износа" in i for i in dlg.warning_items)


def test_no_health_status_no_wear_line(app):
    dlg = _dialog(health_status=None)
    assert not any("признаками износа" in i for i in dlg.warning_items)


def test_unavailable_inhibitor_adds_sleep_line(app):
    dlg = _dialog(sleep_inhibitor=_FakeInhibitor(False))
    assert any("спящий режим" in i for i in dlg.warning_items)


def test_available_inhibitor_no_sleep_line(app):
    dlg = _dialog(sleep_inhibitor=_FakeInhibitor(True))
    assert not any("спящий режим" in i for i in dlg.warning_items)


def test_all_conditions_together(app):
    dlg = _dialog(is_laptop=True, health_status="Caution",
                  sleep_inhibitor=_FakeInhibitor(False))
    items = dlg.warning_items
    assert len(items) == 6  # 3 базовых + зарядка + износ + сон
    assert any("зарядк" in i for i in items)
    assert any("износ" in i for i in items)
    assert any("спящий режим" in i for i in items)


def test_start_button_accepts(app):
    dlg = _dialog()
    dlg.start_button.click()
    assert dlg.result() == QDialog.DialogCode.Accepted


def test_cancel_button_rejects(app):
    dlg = _dialog()
    dlg.cancel_button.click()
    assert dlg.result() == QDialog.DialogCode.Rejected


def test_window_title(app):
    dlg = _dialog()
    assert dlg.windowTitle() == "Перед проверкой"


# --- has_battery ---------------------------------------------------------

def test_has_battery_true(tmp_path):
    (tmp_path / "BAT0").mkdir()
    (tmp_path / "BAT0" / "type").write_text("Battery\n")
    (tmp_path / "AC").mkdir()
    (tmp_path / "AC" / "type").write_text("Mains\n")
    assert has_battery(str(tmp_path)) is True


def test_has_battery_false_no_battery_type(tmp_path):
    (tmp_path / "AC").mkdir()
    (tmp_path / "AC" / "type").write_text("Mains\n")
    assert has_battery(str(tmp_path)) is False


def test_has_battery_missing_dir(tmp_path):
    assert has_battery(str(tmp_path / "nope")) is False


def test_flash_write_steps_warn_to_copy_first(app):
    """Предупреждение про снимки — только у флешки и только перед записью."""
    from types import SimpleNamespace

    def warned(dtype, keys):
        snap = SimpleNamespace(device_type=dtype, capacity_bytes=8 * 10**9)
        items = _dialog(snap=snap, step_keys=keys).warning_items
        return any("скопируйте снимки" in i for i in items)

    assert warned("Flash", ["flash_f3"])
    # тест скорости на карте только читает
    assert not warned("Flash", ["surface", "kernel_log", "benchmark"])
    assert not warned("HDD", ["benchmark"])
