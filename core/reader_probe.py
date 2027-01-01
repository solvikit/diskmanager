"""Вердикт пробы «ридер или карта» (FLASH_PLAN, итерация 2).

Помощник `reader-probe` собирает признаки только чтением: отвечает ли
ридер (INQUIRY), готова ли карта (TEST UNIT READY + sense), читается ли
объём (READ CAPACITY) и сами данные (1 МиБ в начале, середине и конце).
`reader_verdict` сводит признаки в один из ответов пользователю;
`verdict_from_probe` добавляет правила sysfs: пустое гнездо (объём 0)
— `no_card` до `geometry_fail`, пропавшее устройство — `unknown`
(«отключён во время проверки», а не `reader_dead`).
"""

from __future__ import annotations

VERDICTS = (
    "reader_dead", "no_card", "card_init_fail", "geometry_fail",
    "media_dead", "healthy_medium", "link_unstable",
    "reader_tag_bug", "reader_bypassed", "reader_hang", "data_unstable", "unknown",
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

    ``link`` — ответы ридера из записи обмена (usbmon). Она точнее косвенных
    признаков: кто ошибся, видно прямо, поэтому смотрим её раньше обрывов.
    """
    link = data.get("link") or {}
    wrong, media, silent = (int(link.get(k) or 0) for k in (
        "wrong_tag", "media_errors", "no_reply"))
    failed = data.get("read_ok") is not True
    # Ридер отвечал с чужим номером — это видно, даже если он потом пропал.
    # Один чужой ответ бывает после сброса, поэтому нужно два.
    if failed and wrong >= 2 and wrong >= media:
        return "reader_tag_bug"
    if data.get("detached"):
        return "unknown"
    if data.get("read_differs"):
        return "data_unstable"
    if failed and media:
        return "media_dead"
    if failed and silent:
        return "reader_hang"
    if data.get("link_lost"):
        # Связь рвалась посреди пробы: ни «исправна», ни «карта мертва»
        # по таким ответам сказать нельзя.
        return "link_unstable"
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
    verdict = reader_verdict(
        bool(data.get("inquiry_ok")),
        bool(data.get("ready")),
        str(data.get("sense") or ""),
        capacity,
        data.get("read_ok"),
    )
    # Читается только благодаря обходу — «всё исправно» было бы неправдой.
    if verdict == "healthy_medium" and data.get("bypass"):
        return "reader_bypassed"
    return verdict


# Номер шага, на котором проба остановилась; healthy_medium прошёл все четыре.
_FAILED_STEP = {"reader_dead": 0, "no_card": 1, "card_init_fail": 1,
                "geometry_fail": 2, "media_dead": 3, "reader_tag_bug": 3,
                "reader_hang": 3, "data_unstable": 3}


def probe_steps(data: dict) -> list:
    """Итог по шагам — ридер, карта, объём, чтение: True / False / None (не проверено)."""
    verdict = verdict_from_probe(data)
    if verdict in ("healthy_medium", "reader_bypassed"):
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
    if verdict == "link_unstable" and data.get("read_ok") is False:
        steps[3] = False
    return steps
