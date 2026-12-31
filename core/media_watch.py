"""Оценка съёмного носителя при подключении (итерация 2г).

По метке карты (media_mark) смотрит историю проверок и свежие строки
журнала ядра → пометка для карточки диска и, при беде, уведомление.
Все вызовы меток/журнала — подпроцессы: вызывать только вне UI-потока.
"""
from __future__ import annotations

import datetime
import logging
from typing import Optional

from core.i18n import _

logger = logging.getLogger(__name__)

ISSUE_RESULTS = ("failed", "warning", "partial")
# Виды проверок, говорящие о здоровье карты: только они устанавливают и
# снимают предупреждение. Информационные прогоны (benchmark, seek…) и
# недошедшие до конца итоги (aborted, info) ни на что не влияют.
HEALTH_KINDS = {"surface_scan", "badblocks", "flash_f3", "full_check", "remap"}
NONCOMMITTAL = {"aborted", "info"}
# Шаги «полной проверки», реально испытывающие носитель: только их итог
# говорит о карте. Прогон из одних бенчмарков/замеров задержек — нет.
INTEGRITY_STEPS = {"surface", "flash_f3"}
_STEP_TO_RESULT = {"ok": "passed", "warn": "warning", "fail": "failed"}
_RESULT_RANK = {"passed": 0, "warning": 1, "partial": 1, "failed": 2}


def _full_check_media_result(metrics) -> Optional[str]:
    """Итог прогона полной проверки ДЛЯ КАРТЫ — по шагам целостности.

    Общий вердикт прогона может провалиться на бенчмарке при исправной
    карте или пройти без единого шага, трогающего носитель, — оба случая
    картой не являются."""
    steps = (metrics or {}).get("steps") or {}
    worst = None
    for key in INTEGRITY_STEPS:
        st = (steps.get(key) or {}).get("status") or ""
        # f3 «не удалось определить» (fake=None → warn) — итог
        # нерешённый, а не «карта с ошибками»: пропускаем.
        if key == "flash_f3" and st == "warn":
            continue
        res = _STEP_TO_RESULT.get(st)
        if res and (worst is None
                    or _RESULT_RANK[res] > _RESULT_RANK[worst]):
            worst = res
    return worst


def health_outcome(kind: str, result: str, metrics=None) -> Optional[str]:
    """Что итог проверки говорит о здоровье карты: 'passed'/'warning'/
    'failed'/'partial' — или None, если вид или итог ничего о носителе
    не доказывает (benchmark, aborted, лёгкий full_check)."""
    if kind not in HEALTH_KINDS or result in NONCOMMITTAL:
        return None
    if kind == "full_check":
        return _full_check_media_result(metrics)
    return result


def _mark_reader(device: str) -> str:
    """Метка носителя через udev — точка инъекции для тестов."""
    from core.media_identity import media_mark
    return media_mark(device)


def _faults_reader(device: str, since_ts: float) -> dict:
    """Сбои в журнале ядра — точка инъекции для тестов."""
    from core.device_listener import collect_media_faults
    return collect_media_faults(device, since_ts)


def _issue_date(iso: str) -> str:
    """«31.12» из ISO-времени проверки — в локальном поясе пользователя.

    started_at хранится в UTC: проверка в 03:30 (+05) записана как
    22:30 UTC, без перевода дата показалась бы вчерашней.
    """
    try:
        return (datetime.datetime.fromisoformat(iso)
                .astimezone().strftime("%d.%m"))
    except (TypeError, ValueError):
        return "?"


def evaluate_card(device: str, *, history,
                  since_ts: float = 0.0,
                  check_journal: bool = True) -> Optional[dict]:
    """Пометка для карточки носителя или None (ничего показывать не надо).

    Приоритет: сбои журнала > прошлые ошибки по метке > «ещё не
    проверялась». Пустая метка — карту не угадываем и по истории не
    ищем, но сбои журнала привязаны к подключению и показываются.
    Результат: {"kind": "warn"|"unchecked", "text": str,
    "mark": str, "notify": bool}.
    """
    mark = _mark_reader(device)

    if check_journal:
        try:
            faults = _faults_reader(device, since_ts)
        except Exception:
            logger.debug("media faults collect failed for %s", device,
                         exc_info=True)
            faults = {"warning": False}
        if faults.get("warning"):
            # Отпечаток по содержимому эпизода: повторная ошибка ПОСЛЕ
            # чистой проверки даёт другой fp — уведомление придёт снова
            # (одни счётчики «1:0» второй эпизод глушили бы).
            import hashlib
            errors = faults.get("errors") or []
            resets = faults.get("reset_ts") or []
            fp = "{}:{}:{}".format(
                len(errors), len(resets),
                hashlib.sha1("||".join(
                    [str(errors[-1] if errors else ""),
                     str(resets[-1] if resets else "")]
                ).encode()).hexdigest()[:12])
            return journal_warn_note(mark, fp)

    if not mark:
        return None
    # Последняя ЗНАЧИМАЯ проверка: фильтры видов/итогов на уровне SQL
    # (страница в 50 info-строк не прячет старый провал); full_check
    # дополнительно оценивается по шагам целостности — листаем, пока не
    # найдём итог, говорящий о носителе.
    last = None
    offset = 0
    while last is None and offset < 1000:
        rows = history.checks_by_mark(
            mark, limit=50, kinds=HEALTH_KINDS,
            exclude_results=NONCOMMITTAL, offset=offset)
        if not rows:
            break
        for row in rows:
            outcome = health_outcome(row.get("kind"), row.get("result"),
                                     row.get("metrics"))
            if outcome is not None:
                last = {**row, "result": outcome}
                break
        if len(rows) < 50:
            break
        offset += 50
    if last is None:
        return {
            "kind": "unchecked",
            "text": _("Карта ещё не проверялась"),
            "mark": mark,
            "notify": False,
        }
    if last.get("result") in ISSUE_RESULTS:
        text = _("{date} на этой карте найдены ошибки. "
                 "Не снимайте на неё").format(
            date=_issue_date(last.get("started_at") or ""))
        return {"kind": "warn", "text": text, "mark": mark,
                "notify": True, "source": "history"}
    return None


def journal_warn_note(mark: str = "", fp: str = "") -> dict:
    """Заметка «карта или ридер сбоят» — и для свежих сбоев, и для
    прилипшего состояния, когда старые строки ушли из хвоста журнала."""
    return {
        "kind": "warn",
        "source": "journal",
        "text": _("Карта или ридер сбоят. Сначала скопируйте файлы, "
                  "затем проверьте карту в другом ридере"),
        "mark": mark,
        "fp": fp,
        "notify": True,
    }
