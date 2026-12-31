"""tests/test_full_check_rules.py — правила доступности и оценки времени (F6).

Покрытие (по docs/FULL_CHECK_PLAN.md, раздел 3):
  - availability(): каждое правило 1–10 отдельным тестом на фейковом snap
    (SimpleNamespace), зависимости подменяются через AvailabilityContext;
  - estimate_step_seconds(): вся таблица оценок, включая фолбэки;
  - estimate_total_seconds(): сумма только по выбранным шагам;
  - fmt_remaining(): перенесённый формат «осталось около …».
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from core import health_gatekeeper
from core.full_check import (
    AvailabilityContext,
    availability,
    estimate_step_seconds,
    estimate_total_seconds,
    fmt_remaining,
    _default_supports_selftest,
)


def _snap(**kw):
    base = dict(
        path="/dev/sdz",
        health_status="Good",
        capacity_bytes=1_000_000_000_000,   # 1 ТБ
        device_type="HDD",
        smart_enabled=True,
    )
    base.update(kw)
    return SimpleNamespace(**base)


def _ctx(**kw):
    """AvailabilityContext с безобидными дефолтами: диск не системный,
    не флешка, самотест умеет, место под benchmark есть, gatekeeper настоящий."""
    base = dict(
        is_system_disk=lambda snap: False,
        is_removable=lambda snap: False,
        supports_selftest=lambda snap: True,
        benchmark_target=lambda snap: (True, ""),
        is_mounted=lambda snap: True,
        gatekeeper=lambda hs, op: health_gatekeeper.evaluate(hs, op_name=op),
    )
    base.update(kw)
    return AvailabilityContext(**base)


HEAVY = ("surface", "selftest_long", "benchmark", "flash_f3")
LIGHT = ("smart", "error_log", "kernel_log", "latency", "prognosis")


# ---------------------------------------------------------------------------
# Правило 1: нет снимка — запрещено всё
# ---------------------------------------------------------------------------

def test_no_snap_blocks_everything():
    for key in LIGHT + HEAVY + ("selftest_short",):
        av = availability(None, key, _ctx())
        assert not av.allowed
        assert "Подождите" in av.reason
        assert not av.hidden


# ---------------------------------------------------------------------------
# Правило 2: лёгкие шаги разрешены всегда
# ---------------------------------------------------------------------------

def test_light_steps_always_allowed():
    for health in ("Good", "Bad", "Failed", "ControllerFault", "Unknown"):
        for key in LIGHT:
            av = availability(_snap(health_status=health), key, _ctx())
            assert av.allowed, (health, key)


# ---------------------------------------------------------------------------
# Правило 3: Bad/Failed — тяжёлые и selftest_short запрещены
# ---------------------------------------------------------------------------

def test_bad_health_blocks_heavy_and_short_selftest():
    for health in ("Bad", "Failed"):
        for key in HEAVY + ("selftest_short",):
            av = availability(_snap(health_status=health), key, _ctx())
            assert not av.allowed, (health, key)
            assert "Сначала скопируйте данные" in av.reason


# ---------------------------------------------------------------------------
# Правило 4: ControllerFault — тяжёлые запрещены
# ---------------------------------------------------------------------------

def test_controller_fault_blocks_heavy():
    for key in HEAVY:
        av = availability(_snap(health_status="ControllerFault"), key, _ctx())
        assert not av.allowed, key
        assert "кабель или порт" in av.reason
    # selftest_short правилом 4 не затронут — остаётся доступен
    assert availability(_snap(health_status="ControllerFault"),
                        "selftest_short", _ctx()).allowed


# ---------------------------------------------------------------------------
# Правило 5: surface системного диска запрещён
# ---------------------------------------------------------------------------

def test_surface_on_system_disk_blocked():
    ctx = _ctx(is_system_disk=lambda snap: True)
    av = availability(_snap(), "surface", ctx)
    assert not av.allowed
    assert "системный диск" in av.reason


def test_surface_on_non_system_disk_allowed():
    ctx = _ctx(is_system_disk=lambda snap: False)
    assert availability(_snap(), "surface", ctx).allowed


# ---------------------------------------------------------------------------
# Правило 6: flash_f3 скрыт на не-съёмном диске
# ---------------------------------------------------------------------------

def test_flash_f3_hidden_on_non_removable():
    av = availability(_snap(), "flash_f3",
                      _ctx(is_removable=lambda snap: False))
    assert not av.allowed
    assert av.hidden


def test_flash_f3_allowed_on_removable():
    av = availability(_snap(), "flash_f3",
                      _ctx(is_removable=lambda snap: True))
    assert av.allowed
    assert not av.hidden


# ---------------------------------------------------------------------------
# Правило 7: benchmark без подходящего раздела запрещён
# ---------------------------------------------------------------------------

def test_benchmark_blocked_without_partition_space():
    ctx = _ctx(benchmark_target=lambda snap: (False, "мало места"))
    av = availability(_snap(), "benchmark", ctx)
    assert not av.allowed
    assert av.reason == "мало места"           # текст из validate_target_path


def test_unmounted_card_measures_speed_but_cannot_run_f3():
    """Карта видна, но не открыта: чтение доступно, запись — с причиной."""
    ctx = _ctx(is_removable=lambda s: True, is_mounted=lambda s: False,
               benchmark_target=lambda s: (False, "не подключён"))
    card = _snap(device_type="Flash", health_status="NoSmart")
    assert availability(card, "benchmark", ctx).allowed
    av = availability(card, "flash_f3", ctx)
    assert not av.allowed and not av.hidden
    assert "файловом менеджере" in av.reason


def test_benchmark_allowed_with_partition():
    ctx = _ctx(benchmark_target=lambda snap: (True, ""))
    assert availability(_snap(), "benchmark", ctx).allowed


# ---------------------------------------------------------------------------
# Правило 8: диск не умеет самотест
# ---------------------------------------------------------------------------

def test_selftest_blocked_when_unsupported():
    ctx = _ctx(supports_selftest=lambda snap: False)
    for key in ("selftest_short", "selftest_long"):
        av = availability(_snap(), key, ctx)
        assert not av.allowed
        assert "проверять себя сам" in av.reason


def test_default_supports_selftest_fallback():
    # поля supports_selftest нет — прокси через smart_enabled
    assert _default_supports_selftest(SimpleNamespace(smart_enabled=False)) is False
    assert _default_supports_selftest(SimpleNamespace(smart_enabled=True)) is True
    # нет ни того ни другого — правило пропускается (самотест сам даст ошибку)
    assert _default_supports_selftest(SimpleNamespace()) is True
    # явное поле имеет приоритет
    assert _default_supports_selftest(
        SimpleNamespace(supports_selftest=False, smart_enabled=True)) is False


# ---------------------------------------------------------------------------
# Правило 9: износ (Caution) — разрешено, но нужно подтверждение
# ---------------------------------------------------------------------------

def test_caution_needs_confirm():
    av = availability(_snap(health_status="Caution"), "surface", _ctx())
    assert av.allowed
    assert av.needs_confirm
    assert "износа" in av.reason


def test_confirm_marker_via_fake_gatekeeper():
    decision = health_gatekeeper.evaluate("Caution", op_name="x")
    ctx = _ctx(gatekeeper=lambda hs, op: decision)
    av = availability(_snap(health_status="Caution"), "selftest_long", ctx)
    assert av.allowed and av.needs_confirm


# ---------------------------------------------------------------------------
# Правило 10: здоровый диск — всё разрешено
# ---------------------------------------------------------------------------

def test_healthy_disk_all_allowed():
    ctx = _ctx(is_removable=lambda snap: True)
    for key in HEAVY + ("selftest_short",):
        av = availability(_snap(), key, ctx)
        assert av.allowed, key
        assert not av.needs_confirm
        assert not av.hidden


# ---------------------------------------------------------------------------
# estimate_step_seconds — таблица оценок
# ---------------------------------------------------------------------------

def test_estimate_fixed_steps():
    snap = _snap()
    assert estimate_step_seconds("smart", snap) == 15
    for key in ("error_log", "kernel_log", "prognosis"):
        assert estimate_step_seconds(key, snap) == 5
    assert estimate_step_seconds("latency", snap) == 10
    assert estimate_step_seconds("benchmark", snap) == 300
    assert estimate_step_seconds(
        "benchmark", _snap(device_type="Flash")) == 120   # без записи
    assert estimate_step_seconds("unknown_key", snap) is None


def test_estimate_selftest_short():
    assert estimate_step_seconds("selftest_short", _snap()) == 120
    snap = _snap(selftest_short_minutes=3)
    assert estimate_step_seconds("selftest_short", snap) == 180
    snap = _snap(selftest_minutes={"short": 5})
    assert estimate_step_seconds("selftest_short", snap) == 300


def test_estimate_selftest_long():
    snap = _snap(selftest_long_minutes=200)
    assert estimate_step_seconds("selftest_long", snap) == 12000
    # без минут — как surface
    snap = _snap()
    assert estimate_step_seconds("selftest_long", snap) \
        == estimate_step_seconds("surface", snap)


def test_estimate_surface():
    # 1 ТБ HDD при 120 МБ/с → ~8333 с
    assert estimate_step_seconds("surface", _snap()) == 8333
    # SSD при 400 МБ/с
    assert estimate_step_seconds("surface", _snap(device_type="SSD")) == 2500
    assert estimate_step_seconds("surface", _snap(device_type="NVMe")) == 2500
    # неизвестный тип — как HDD
    assert estimate_step_seconds("surface", _snap(device_type="")) == 8333
    assert estimate_step_seconds("surface", _snap(device_type="Unknown")) == 8333
    # нет размера — оценки нет
    assert estimate_step_seconds("surface", _snap(capacity_bytes=0)) is None


def test_estimate_flash_f3():
    # 20 ГБ свободного: запись+чтение по 20 МБ/с → 2000 с
    snap = _snap(free_bytes=20_000_000_000)
    assert estimate_step_seconds("flash_f3", snap) == 2000
    # free_bytes нет в снимке — оценка по ёмкости
    snap = _snap()
    assert estimate_step_seconds("flash_f3", snap) == \
        int(1_000_000_000_000 / 20_000_000 * 2)
    # вообще ничего нет — None
    assert estimate_step_seconds("flash_f3", _snap(capacity_bytes=0)) is None


def test_estimate_total_seconds():
    snap = _snap()
    assert estimate_total_seconds(["smart", "benchmark"], snap) == 315
    assert estimate_total_seconds(
        ["smart", "surface"], snap) == 15 + 8333
    # неоценимые шаги пропускаются
    assert estimate_total_seconds(["smart", "bogus"], snap) == 15
    # ни одной оценки — None
    assert estimate_total_seconds(["bogus"], snap) is None


# ---------------------------------------------------------------------------
# fmt_remaining — перенесённый формат оставшегося времени
# ---------------------------------------------------------------------------

def test_fmt_remaining():
    assert fmt_remaining(30) == "около минуты"
    assert fmt_remaining(600) == "~10 мин"
    assert fmt_remaining(7200) == "~2 ч"


@pytest.mark.parametrize("health", ["NoSmart", "Unknown"])
def test_flash_without_smart_hides_disk_only_steps(health):
    """Флешке без данных SMART не предлагаются проверки, которых она не умеет."""
    snap = _snap(health_status=health, device_type="Flash")
    ctx = _ctx(is_removable=lambda s: True)
    keys = LIGHT + HEAVY + ("selftest_short",)
    shown = [k for k in keys if not availability(snap, k, ctx).hidden]
    assert sorted(shown) == ["benchmark", "flash_f3", "kernel_log", "latency",
                             "surface"]
    # у обычного диска без данных и у флешки со SMART всё остаётся
    for other in (_snap(health_status="Unknown", device_type="HDD"),
                  _snap(health_status="Good", device_type="Flash")):
        assert not any(availability(other, k, ctx).hidden for k in keys)
