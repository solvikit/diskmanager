"""Справочник видов проверок: все kind из обеих таблиц 4.3 плана, панель его использует."""
from __future__ import annotations

from PyQt6.QtWidgets import QApplication

from core.check_kinds import KINDS, kind_info, kind_title

# виджеты в test_panel_* создаются только внутри QApplication —
# без него Qt падает при изолированном запуске файла
_app = QApplication.instance() or QApplication([])

# kind из таблиц «уже пишутся» и «не пишутся» (раздел 4.3 CHECK_HISTORY_SCREEN_PLAN)
_REQUIRED = {
    "selftest_short", "selftest_long", "selftest_conveyance", "selftest_selective",
    "surface_scan", "badblocks", "benchmark", "recovery", "full_check",
    "flash_f3", "seek_test", "read_zones", "interface_test", "error_log",
    "fs_check", "firmware_check", "latency",
    "remap", "hw_reset", "fs_repair",
}


def test_all_kinds_from_plan_present():
    assert _REQUIRED <= set(KINDS)


def test_every_kind_has_title_and_valid_category():
    for k in KINDS.values():
        assert k.title.strip(), k.key
        assert k.category in ("check", "action"), k.key
        assert k.repeat_target in ("full_check", "diagnostics", "benchmark",
                                 "recovery", "maintenance", ""), k.key


def test_unknown_key_returns_key_itself():
    assert kind_title("неизвестно") == "неизвестно"
    assert kind_info("неизвестно").category == "check"


def test_known_titles():
    assert kind_title("surface_scan") == "Проверка поверхности"
    assert kind_title("benchmark") == "Тест скорости"


def test_panel_uses_registry_not_own_dict():
    """Словарь _KINDS удалён из панели — названия берутся из справочника."""
    import ui.widgets.check_history_panel as panel
    assert not hasattr(panel, "_KINDS")


def test_panel_renders_registry_titles():
    """Строка таблицы показывает название из справочника, а не сырое kind."""
    from types import SimpleNamespace
    import core.check_recorder as cr
    from ui.widgets.check_history_panel import CheckHistoryPanel
    cr._store.append_snapshot(SimpleNamespace(
        path="/dev/sda", serial="Z0DEMO01", power_on_hours=1,
        health_status="Good", temperature_c=30.0, smart_attributes=[],
        error_log=None, selftest_log=None))
    cr._store.append_check("Z0DEMO01", "/dev/sda", "surface_scan", "passed", {})
    p = CheckHistoryPanel(history_store=cr._store)
    p.set_device("/dev/sda")
    assert p._table.item(0, 1).text() == "Проверка поверхности"
