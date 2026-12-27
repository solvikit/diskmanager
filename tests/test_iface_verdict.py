"""D1: judge_link — вердикт «Кабель и порт» по фактам (правила 1–7 плана §2.3)."""
from __future__ import annotations

import pytest

from core.iface_verdict import IfaceFacts, judge_link

_FORBIDDEN = ("NCQ", "CRC", "E2E", "link", "errno")


def _facts(**kw):
    base = dict(crc_errors=None, crc_growing=None, e2e_errors=None,
                e2e_growing=None,
                kernel_lines=[], link_speed=None, link_limit=None,
                reads_ok=True)
    base.update(kw)
    return IfaceFacts(**base)


def _check_no_jargon(v):
    for field in (v.title, v.meaning, *v.actions):
        for bad in _FORBIDDEN:
            assert bad not in field, f"{bad} в «{field}»"


def test_rule1_no_data_unknown():
    v = judge_link(_facts(reads_ok=False))
    assert v.level == "unknown"
    _check_no_jargon(v)


def test_rule2_e2e_beats_growing_crc():
    v = judge_link(_facts(e2e_errors=3, crc_errors=100, crc_growing=True))
    assert v.level == "attention"
    assert v.reason == "e2e"
    _check_no_jargon(v)


def test_rule3_crc_growing_problem():
    v = judge_link(_facts(crc_errors=410240, crc_growing=True))
    assert v.level == "problem"
    assert v.reason == "cable"
    _check_no_jargon(v)


def test_rule4_crc_old_not_growing_info():
    v = judge_link(_facts(crc_errors=166, crc_growing=False))
    assert v.level == "info"
    assert v.reason == "cable_old"
    assert "166" in v.meaning
    _check_no_jargon(v)


def test_rule4_crc_zero_not_triggered():
    v = judge_link(_facts(crc_errors=0, crc_growing=False))
    assert v.level == "ok"


def test_rule5_kernel_reset_lines_attention():
    lines = ["Dec 24 10:00:00 host kernel: ata1.00: hard resetting link",
             "Dec 24 10:01:00 host kernel: ata1: exception Emask"]
    v = judge_link(_facts(crc_errors=0, crc_growing=False, kernel_lines=lines))
    assert v.level == "attention"
    assert v.reason == "kernel"
    _check_no_jargon(v)


def test_rule5_unrelated_kernel_lines_ignored():
    lines = ["Dec 24 10:00:00 host kernel: Bluetooth: hci0: something"]
    v = judge_link(_facts(crc_errors=0, crc_growing=False, kernel_lines=lines))
    assert v.level == "ok"


def test_rule6_speed_below_limit_info():
    v = judge_link(_facts(crc_errors=0, crc_growing=False,
                          link_speed="3.0 Gbps", link_limit="6.0 Gbps"))
    assert v.level == "info"
    assert v.reason == "speed"
    _check_no_jargon(v)


def test_rule6_speed_at_limit_ok():
    v = judge_link(_facts(crc_errors=0, crc_growing=False,
                          link_speed="6.0 Gbps", link_limit="6.0 Gbps"))
    assert v.level == "ok"


def test_rule6_unknown_limit_not_penalty():
    v = judge_link(_facts(crc_errors=0, crc_growing=False,
                          link_speed="3.0 Gbps", link_limit="<unknown>"))
    assert v.level == "ok"


def test_rule7_ok():
    v = judge_link(_facts(crc_errors=0, crc_growing=False))
    assert v.level == "ok"
    assert v.actions
    _check_no_jargon(v)


def test_reads_failures_attention():
    v = judge_link(_facts(crc_errors=0, crc_growing=False, reads_ok=False))
    assert v.level in ("attention", "problem")
    _check_no_jargon(v)


def test_every_level_has_word_and_actions():
    for facts in (_facts(reads_ok=False),
                  _facts(e2e_errors=1),
                  _facts(crc_errors=5, crc_growing=True),
                  _facts(crc_errors=5, crc_growing=False)):
        v = judge_link(facts)
        assert v.title.strip() and v.meaning.strip()
        if v.level == "problem":
            assert v.actions


def test_e2e_growing_attention():
    v = judge_link(_facts(e2e_errors=6, e2e_growing=True))
    assert v.level == "attention" and v.reason == "e2e"
    _check_no_jargon(v)


def test_e2e_stable_is_old_info():
    v = judge_link(_facts(e2e_errors=6, e2e_growing=False))
    assert v.level == "info" and v.reason == "e2e_old"
    _check_no_jargon(v)


def test_e2e_unknown_stays_attention():
    v = judge_link(_facts(e2e_errors=6, e2e_growing=None))
    assert v.level == "attention" and v.reason == "e2e"


def test_e2e_old_yields_to_growing_crc():
    # растущий кабель тревожнее старых e2e-ошибок
    v = judge_link(_facts(e2e_errors=6, e2e_growing=False,
                          crc_errors=100, crc_growing=True))
    assert v.level == "problem" and v.reason == "cable"
