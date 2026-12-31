"""Вердикт пробы «ридер или карта» (FLASH_PLAN, итерация 2).

Помощник `reader-probe` собирает признаки только чтением: отвечает ли
ридер (INQUIRY), готова ли карта (TEST UNIT READY + sense), читается ли
объём (READ CAPACITY) и сами данные (1 МиБ в начале, середине и конце).
`reader_verdict` сводит признаки в один из семи ответов пользователю;
`verdict_from_probe` добавляет правила sysfs: пустое гнездо (объём 0)
— `no_card` до `geometry_fail`, пропавшее устройство — `unknown`
(«отключён во время проверки», а не `reader_dead`).
"""

from __future__ import annotations

VERDICTS = (
    "reader_dead", "no_card", "card_init_fail", "geometry_fail",
    "media_dead", "healthy_medium", "unknown",
)


def reader_verdict(inquiry_ok: bool, ready: bool, sense: str,
                   capacity: int, read_ok) -> str:
    """Сводит признаки пробы в код вердикта (таблица из плана)."""
    sense_l = (sense or "").lower()
    no_medium = "not present" in sense_l or "no medium" in sense_l
    if not inquiry_ok:
        return "reader_dead"
    if not ready:
        return "no_card" if no_medium else "card_init_fail"
    if no_medium:
        # «Готова» + «нет носителя» — ответы противоречат друг другу.
        return "unknown"
    if capacity <= 0:
        return "geometry_fail"
    if read_ok is False:
        return "media_dead"
    if read_ok is True:
        return "healthy_medium"
    return "unknown"


def verdict_from_probe(data: dict) -> str:
    """Вердикт по JSON-ответу помощника reader-probe.

    Порядок: отключение устройства — `unknown`; мёртвый ридер —
    `reader_dead` важнее пустого гнезда; размер 0 в sysfs — `no_card`,
    чтобы пустое гнездо не выглядело «картой, которая не опознаётся».
    """
    if data.get("detached"):
        return "unknown"
    if data.get("probe_error") or data.get("unsupported_transport"):
        # Таймаут/сбой запуска sg_* или не-SCSI транспорт — не диагноз.
        return "unknown"
    if not data.get("inquiry_ok"):
        return "reader_dead"
    try:
        capacity = int(data.get("capacity_bytes") or 0)
    except (TypeError, ValueError):
        capacity = 0
    if data.get("empty_slot") and capacity <= 0 and data.get("read_ok") is not True:
        sense_l = str(data.get("sense") or "").lower()
        # Размер 0 в sysfs — косвенный признак: пустым гнездо считаем,
        # только если носитель явно «отсутствует» или sense молчит.
        # Sense об ошибке носителя — это карта, которая не опознаётся.
        if ("not present" in sense_l or "no medium" in sense_l
                or not sense_l.strip()):
            return "no_card"
    return reader_verdict(
        bool(data.get("inquiry_ok")),
        bool(data.get("ready")),
        str(data.get("sense") or ""),
        capacity,
        data.get("read_ok"),
    )


# Номер шага, на котором проба остановилась; healthy_medium прошёл все четыре.
_FAILED_STEP = {"reader_dead": 0, "no_card": 1, "card_init_fail": 1,
                "geometry_fail": 2, "media_dead": 3}


def probe_steps(data: dict) -> list:
    """Итог по шагам — ридер, карта, объём, чтение: True / False / None (не проверено)."""
    verdict = verdict_from_probe(data)
    if verdict == "healthy_medium":
        return [True] * 4
    if verdict in _FAILED_STEP:
        bad = _FAILED_STEP[verdict]
        return [True] * bad + [False] + [None] * (3 - bad)
    if data.get("detached"):
        return [None] * 4
    steps: list = []
    for ok in (data.get("inquiry_ok"), data.get("ready"),
               data.get("capacity_bytes"), data.get("read_ok")):
        steps.append(True if ok and None not in steps else None)
    return steps
