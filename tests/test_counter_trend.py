"""Тренд накопительных счётчиков (CRC-199, E2E-184): тревога только при росте."""
from core.crc_trend import is_counter_growing, is_crc_growing


def test_first_observation_is_baseline():
    assert is_counter_growing("S1", "e2e", 6) is None   # база записана, тренд неизвестен
    assert is_counter_growing("S1", "e2e", 6) is False


def test_growth_marks_growing():
    assert is_counter_growing("S1", "e2e", 6) is None
    assert is_counter_growing("S1", "e2e", 8) is True
    assert is_counter_growing("S1", "e2e", 8) is True   # рост ещё свежий


def test_counters_tracked_independently():
    assert is_counter_growing("S1", "e2e", 6) is None
    # тот же диск, другой счётчик — своя базовая точка
    assert is_crc_growing("S1", 100) is None
    assert is_counter_growing("S1", "e2e", 7) is True  # e2e вырос
    assert is_crc_growing("S1", 100) is False


def test_engine_records_zero_observation(tmp_path, monkeypatch):
    """0→1 у накопительного счётчика = рост: ноль тоже пишется в историю,
    иначе первая ошибка становилась «базовой точкой» и тревога терялась."""
    from unittest.mock import MagicMock
    from core.prognosis_engine import compute_prognosis
    monkeypatch.setattr("core.crc_trend.STATE_PATH", tmp_path / "trend.json")

    def snap(raw):
        s = MagicMock()
        s.path = "/dev/sdz"
        s.health_status = "Good"
        s.model = ""
        s.serial = "ZEROSN"
        a = MagicMock()
        a.attr_id = 184      # e2e — накопительный счётчик
        a.raw = raw
        a.name = "End-to-End_Error"
        a.failed = False
        s.smart_attributes = [a]
        s.temperature_c = None
        s.power_on_hours = None
        return s

    r0 = compute_prognosis(snap(0))
    assert r0["risk"] == "Low"           # 0 — только запись наблюдения
    r1 = compute_prognosis(snap(1))
    assert r1["risk"] != "Low"           # рост 0→1 зафиксирован
    assert any(f.attribute == "attr_184" for f in r1["structured_factors"])


def _count_up(path, serial):
    import core.crc_trend as ct
    ct.STATE_PATH = path
    for i in range(1, 101):
        ct.is_counter_growing(serial, "e2e", i)


def test_two_processes_do_not_lose_records(tmp_path):
    """Окно и MCP пишут один файл: чужая запись не должна пропасть."""
    import json
    import multiprocessing
    path = tmp_path / "trend.json"
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_count_up, args=(path, s)) for s in ("A", "B")]
    for p in procs:
        p.start()
    for p in procs:
        p.join(30)
    assert [p.exitcode for p in procs] == [0, 0]
    state = json.loads(path.read_text())
    assert (state["A:e2e"]["value"], state["B:e2e"]["value"]) == (100, 100)
