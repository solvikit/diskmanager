"""Справочник видов проверок (device_checks.kind) — единый для UI, CLI и MCP.

category: "check" — только читает диск; "action" — меняет диск или подключение.
repeat_target — куда ведёт «Повторить» в интерфейсе.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.i18n import N_, _


@dataclass(frozen=True)
class CheckKind:
    key: str            # "surface_scan"
    title: str          # «Проверка поверхности» (через _())
    category: str       # "check" | "action"
    icon: str           # имя иконки темы
    repeat_target: str  # "full_check" | "diagnostics" | "benchmark" |
                        # "recovery" | "maintenance" | ""


def _k(key: str, title: str, category: str, icon: str, repeat: str) -> CheckKind:
    return CheckKind(key, title, category, icon, repeat)


KINDS: dict[str, CheckKind] = {k.key: k for k in (
    # проверки — только чтение
    _k("selftest_short", N_("Самопроверка (короткая)"), "check",
       "drive-harddisk", "diagnostics"),
    _k("selftest_long", N_("Самопроверка (длинная)"), "check",
       "drive-harddisk", "diagnostics"),
    _k("selftest_conveyance", N_("Самопроверка (после перевозки)"), "check",
       "drive-harddisk", "diagnostics"),
    _k("selftest_selective", N_("Самопроверка (выборочная)"), "check",
       "drive-harddisk", "diagnostics"),
    _k("surface_scan", N_("Проверка поверхности"), "check",
       "system-search", "diagnostics"),
    _k("badblocks", N_("Проверка записи (badblocks)"), "check",
       "system-search", "maintenance"),
    _k("benchmark", N_("Тест скорости"), "check", "speedometer", "benchmark"),
    _k("speed_graph", N_("Быстрый график скорости"), "check",
       "speedometer", "benchmark"),
    _k("flash_f3", N_("Проверка флешки на подделку"), "check",
       "media-flash", "diagnostics"),
    _k("seek_test", N_("Позиционирование головок"), "check",
       "drive-harddisk", "diagnostics"),
    _k("read_zones", N_("Области и защита"), "check",
       "utilities-system-monitor", "diagnostics"),
    _k("interface_test", N_("Кабель и порт"), "check", "network-wired", "diagnostics"),
    _k("error_log", N_("Журнал ошибок диска"), "check",
       "dialog-warning", "diagnostics"),
    _k("fs_check", N_("Проверка файловой системы"), "check",
       "folder", "recovery"),
    _k("firmware_check", N_("Проверка прошивки"), "check",
       "applications-engineering", "maintenance"),
    _k("latency", N_("Замер отклика"), "check", "utilities-system-monitor", ""),
    _k("full_check", N_("Комплексная проверка"), "check", "view-list-icons", "full_check"),
    # действия — меняют диск или подключение
    _k("disk_erase", N_("Стирание диска"), "action", "edit-delete", ""),
    _k("recovery", N_("Копирование данных"), "action", "edit-copy", "recovery"),
    _k("remap", N_("Переназначение секторов"), "action", "tools", "maintenance"),
    _k("hw_reset", N_("Аппаратный сброс"), "action", "view-refresh", "maintenance"),
    _k("fs_repair", N_("Ремонт файловой системы"), "action", "tools", "recovery"),
)}


def kind_title(key: str) -> str:
    """Название вида для интерфейса; неизвестный ключ — вернуть как есть."""
    k = KINDS.get(key)
    return _(k.title) if k is not None else key


def kind_info(key: str) -> CheckKind:
    """CheckKind по ключу; неизвестный — минимальная заглушка «проверка»."""
    return KINDS.get(key) or CheckKind(key, key, "check", "edit-find", "")
