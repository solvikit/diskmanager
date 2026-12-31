"""Вердикт пробы «ридер или карта» (FLASH_PLAN, итерация 2) — только чтение."""

from core.reader_probe import reader_verdict, verdict_from_probe


def test_reader_verdict_table():
    # Таблица из плана — один в один.
    assert reader_verdict(False, False, "", 0, None) == "reader_dead"
    assert reader_verdict(True, False, "Medium not present", 0, None) == "no_card"
    assert reader_verdict(True, False, "Not ready", 0, None) == "card_init_fail"
    assert reader_verdict(True, True, "", 0, None) == "geometry_fail"
    assert reader_verdict(True, True, "", 8_000_000_000, False) == "media_dead"
    assert reader_verdict(True, True, "", 8_000_000_000, True) == "healthy_medium"
    assert reader_verdict(True, True, "Medium not present",
                          8_000_000_000, True) == "unknown"


def test_reader_verdict_sense_case_insensitive():
    assert reader_verdict(True, False, "medium not present", 0, None) == "no_card"
    assert reader_verdict(True, True, "NO MEDIUM", 8_000_000_000,
                          True) == "unknown"


def test_empty_slot_is_no_card_not_geometry_fail():
    # Пустое гнездо отвечает «готов, объём 0»: не «карта не опознаётся».
    data = {"inquiry_ok": True, "ready": True, "sense": "",
            "capacity_bytes": 0, "read_ok": None, "empty_slot": True}
    assert verdict_from_probe(data) == "no_card"


def test_detached_is_unknown_not_reader_dead():
    # Ридер вынули во время проверки — это не «ридер не отвечает».
    data = {"inquiry_ok": False, "ready": False, "sense": "",
            "capacity_bytes": 0, "read_ok": None, "detached": True}
    assert verdict_from_probe(data) == "unknown"


def test_reader_dead_beats_empty_slot():
    # Неотвечающее гнездо — всё равно reader_dead, а не «карты нет».
    data = {"inquiry_ok": False, "ready": False, "sense": "",
            "capacity_bytes": 0, "read_ok": None, "empty_slot": True}
    assert verdict_from_probe(data) == "reader_dead"


def test_empty_slot_with_medium_error_is_card_init_fail():
    """Размер 0 в sysfs + сбой носителя — карта есть, но не опознаётся."""
    payload = {"ok": True, "inquiry_ok": True, "ready": False,
               "sense": "Medium error", "capacity_bytes": 0,
               "empty_slot": True}
    assert verdict_from_probe(payload) == "card_init_fail"


def test_empty_slot_with_not_present_sense_is_no_card():
    payload = {"ok": True, "inquiry_ok": True, "ready": False,
               "sense": "Medium not present", "capacity_bytes": 0,
               "empty_slot": True}
    assert verdict_from_probe(payload) == "no_card"


def test_empty_slot_silent_still_no_card():
    """Пустое гнездо без sense-текста — всё равно «карты нет»."""
    payload = {"ok": True, "inquiry_ok": True, "ready": False,
               "sense": "", "capacity_bytes": 0, "empty_slot": True}
    assert verdict_from_probe(payload) == "no_card"


def test_empty_slot_but_media_reads_is_not_no_card():
    """sysfs пуст, но носитель читается — признакам носителя верим."""
    payload = {"ok": True, "inquiry_ok": True, "ready": True,
               "sense": "", "capacity_bytes": 4000776192,
               "read_ok": True, "empty_slot": True}
    assert verdict_from_probe(payload) == "healthy_medium"


def test_probe_steps_match_verdict():
    from core.reader_probe import probe_steps
    ok = {"inquiry_ok": True, "ready": True, "capacity_bytes": 10, "read_ok": True}
    assert probe_steps(ok) == [True] * 4
    assert probe_steps({**ok, "read_ok": False}) == [True, True, True, False]
    assert probe_steps({**ok, "capacity_bytes": 0, "read_ok": None}) == [True, True, False, None]
    # пустое гнездо отвечает «готов, объём 0» — это «нет карты», а не «объём не читается»
    assert probe_steps({**ok, "capacity_bytes": 0, "read_ok": None,
                        "empty_slot": True}) == [True, False, None, None]
    assert probe_steps({}) == [False, None, None, None]
    # чтение не ответило за отведённое время — «не проверено», а не ошибка
    assert probe_steps({**ok, "read_ok": None}) == [True, True, True, None]
    assert probe_steps({**ok, "detached": True}) == [None] * 4
