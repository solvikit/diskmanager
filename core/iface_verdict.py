"""Вердикт «Кабель и порт» — чистая логика (D1 плана DIAGNOSTICS_REDESIGN).

На вход — уже собранные факты (см. `IfaceFacts`), на выход — `IfaceVerdict`
с уровнем и текстами простыми словами. Ту же функцию использует расшифровка
истории (`core/check_explain.py`, вид `interface_test`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from core.i18n import _

# Сбои связи, которые считаем «системой зафиксированными проблемами подключения»
# (подмножество шаблонов collect_kernel_errors, именно про линк/сбросы).
_LINK_FAULT_RE = re.compile(
    r"(resetting link|hard resetting|COMRESET|link is slow to respond"
    r"|failed to IDENTIFY|exception Emask|ICRC)",
    re.IGNORECASE,
)

_SPEED_RE = re.compile(r"([\d.]+)")


@dataclass
class IfaceFacts:
    crc_errors: Optional[int] = None    # атрибут 199 (UDMA CRC)
    crc_growing: Optional[bool] = None  # core/crc_trend.py::is_crc_growing
    e2e_errors: Optional[int] = None    # атрибут 184 (End-to-End)
    e2e_growing: Optional[bool] = None  # тренд счётчика 184, см. crc_trend
    kernel_lines: list[str] = field(default_factory=list)  # collect_kernel_errors
    link_speed: Optional[str] = None    # «6.0 Gbps»
    link_limit: Optional[str] = None    # «<unknown>» → None
    reads_ok: bool = True               # главная проверка прошла без ошибок чтения


@dataclass
class IfaceVerdict:
    level: str               # ok | info | attention | problem | unknown
    title: str
    meaning: str
    actions: list[str] = field(default_factory=list)
    reason: str = ""         # e2e | cable | cable_old | kernel | speed | read | none
    details: str = ""        # техническая строка для свёрнутых «Подробностей»


def _speed_gbps(text: Optional[str]) -> Optional[float]:
    if not text or "unknown" in text:
        return None
    m = _SPEED_RE.search(text)
    return float(m.group(1)) if m else None


def _fault_lines(lines: list[str]) -> list[str]:
    return [ln for ln in lines if _LINK_FAULT_RE.search(ln)]


def _fmt_errors(n: int) -> str:
    """«N раз» с русским склонением."""
    if 11 <= n % 100 <= 14:
        return _("{n} раз").format(n=n)
    tail = n % 10
    if tail == 1:
        return _("{n} раз").format(n=n)
    if 2 <= tail <= 4:
        return _("{n} раза").format(n=n)
    return _("{n} раз").format(n=n)


def judge_link(facts: IfaceFacts) -> IfaceVerdict:
    """Первое сработавшее правило решает (порядок 1–7 из плана §2.3)."""
    no_facts = (facts.crc_errors is None and facts.e2e_errors is None
                and facts.crc_growing is None and not facts.kernel_lines
                and facts.link_speed is None)

    # 1. данных нет вообще
    if no_facts:
        return IfaceVerdict(
            "unknown", _("Нет данных о подключении"),
            _("Не удалось получить данные о подключении. "
              "Возможно, диск подключён через USB-адаптер "
              "или нужны права администратора."))

    # 2. искажения внутри диска (E2E), ещё растут или тренд неизвестен
    if (facts.e2e_errors or 0) > 0 and facts.e2e_growing is not False:
        return IfaceVerdict(
            "attention", _("Есть замечания по подключению"),
            _("Данные искажались внутри самого диска. "
              "Проверьте кабель, но это может быть и неисправность диска."),
            [_("Переподключите кабель с обеих сторон при выключенном компьютере"),
             _("Если ошибки продолжатся — проверьте поверхность диска")],
            reason="e2e",
            details=f"attr184={facts.e2e_errors}")

    # 3. ошибки подключения растут — кабель/порт плохие сейчас
    if facts.crc_growing is True and (facts.crc_errors or 0) > 0:
        return IfaceVerdict(
            "problem", _("Подозрение на кабель или порт"),
            _("Диск {n} получил искажённые данные по кабелю, "
              "и ошибки продолжают расти. "
              "Сам диск при этом может быть исправен.").format(
                  n=_fmt_errors(facts.crc_errors)),
            [_("Выключите компьютер и переподключите кабель с обеих сторон"),
             _("Если не помогло — замените кабель (стоит недорого)"),
             _("Пока не заменили — сделайте копию важных данных")],
            reason="cable",
            details=f"attr199={facts.crc_errors}, growing")

    # 3б. старые ошибки внутри диска (E2E), не растут
    if (facts.e2e_errors or 0) > 0 and facts.e2e_growing is False:
        return IfaceVerdict(
            "info", _("Ошибки передачи были в прошлом"),
            _("В прошлом данные искажались ({n}), сейчас ошибки "
              "не растут. Если вы меняли кабель или разъём — "
              "проблема устранена.").format(n=_fmt_errors(facts.e2e_errors)),
            [_("Ничего делать не нужно"),
             _("Если ошибки снова начнут расти — проверьте кабель и диск")],
            reason="e2e_old",
            details=f"attr184={facts.e2e_errors}, stable")

    # 4. старые ошибки подключения, не растут
    if (facts.crc_errors or 0) > 0 and facts.crc_growing is False:
        return IfaceVerdict(
            "info", _("Ошибки подключения были в прошлом"),
            _("В прошлом были ошибки подключения ({n}), "
              "сейчас они не растут. Если вы уже меняли кабель — "
              "всё в порядке.").format(n=_fmt_errors(facts.crc_errors)),
            [_("Ничего делать не нужно"),
             _("Если ошибки снова начнут расти — замените кабель")],
            reason="cable_old",
            details=f"attr199={facts.crc_errors}, stable")

    # 5. система фиксировала сбои связи
    faults = _fault_lines(facts.kernel_lines)
    if faults:
        last = faults[-1][:80]
        return IfaceVerdict(
            "attention", _("Система фиксировала сбои связи с диском"),
            _("В системном журнале есть сбои связи с диском "
              "({n} записей, последняя: «{line}»).").format(
                  n=len(faults), line=last),
            [_("Переподключите кабель с обеих сторон при выключенном компьютере"),
             _("Если сбои повторятся — замените кабель")],
            reason="kernel",
            details=last)

    # 6. скорость ниже предела порта
    speed, limit = _speed_gbps(facts.link_speed), _speed_gbps(facts.link_limit)
    if speed is not None and limit is not None and speed < limit:
        return IfaceVerdict(
            "info", _("Подключение работает не на полной скорости"),
            _("Диск работает на {speed} вместо {limit} — возможно, "
              "кабель или порт старые.").format(
                  speed=facts.link_speed, limit=facts.link_limit),
            [_("Если диск работает нормально — ничего делать не нужно"),
             _("При желании попробуйте другой кабель или порт")],
            reason="speed",
            details=f"speed={facts.link_speed}, limit={facts.link_limit}")

    # чтения падали, хотя косвенных фактов нет
    if not facts.reads_ok:
        return IfaceVerdict(
            "attention", _("Были ошибки при чтении диска"),
            _("При проверке подключения были ошибки чтения. "
              "Это может быть плохой кабель или износ диска."),
            [_("Переподключите кабель с обеих сторон"),
             _("Проверьте поверхность диска")],
            reason="read")

    # 7. всё чисто
    return IfaceVerdict(
        "ok", _("Подключение в порядке"),
        _("Ошибок подключения не найдено."),
        [_("Ничего делать не нужно")],
        reason="none")
