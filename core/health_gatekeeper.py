"""core/health_gatekeeper.py — Health-based gate for Benchmark and other risky operations.

Decision matrix (from BENCHMARK_MODULE_DESIGN.md):
  green   (Good)            → allow start, no extra confirmation
  yellow  (Caution/Warning) → soft block: show risk dialog, proceed only on explicit confirm
  red     (Bad/Failed)      → hard block: require Manual-mode + user types "STRESS"
  black   (ControllerFault) → blocked unconditionally
  unknown (Unknown/no data) → blocked unconditionally

No GUI code here.  UI is responsible for acting on GatekeeperDecision.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional

from core.i18n import _


class GatekeeperVerdict(str, Enum):
    ALLOW   = "allow"    # proceed without dialog
    CONFIRM = "confirm"  # show risk warning; user must confirm
    STRESS  = "stress"   # hard block; Manual-mode + type STRESS required
    BLOCK   = "block"    # unconditionally blocked (controller fault / no data)


@dataclass
class GatekeeperDecision:
    verdict: GatekeeperVerdict
    health_status: str          # raw status string from DeviceSnapshot
    message: str                # primary message for user
    detail: str = ""            # optional detail / recommendation
    safe_copy_recommended: bool = False   # True for red/black/unknown


# ---------------------------------------------------------------------------
# Mapping helpers
# ---------------------------------------------------------------------------

_HEALTH_TO_VERDICT: dict[str, GatekeeperVerdict] = {
    "Good":           GatekeeperVerdict.ALLOW,
    "NoSmart":        GatekeeperVerdict.ALLOW,   # флешка: SMART не бывает
    "Caution":        GatekeeperVerdict.CONFIRM,
    "Bad":            GatekeeperVerdict.STRESS,
    "Failed":         GatekeeperVerdict.STRESS,
    "Unknown":        GatekeeperVerdict.BLOCK,
    "ControllerFault":GatekeeperVerdict.BLOCK,
}


def health_label(status: str) -> str:
    """Состояние диска словами, на языке интерфейса."""
    return {
        "Good": _("Всё хорошо"),
        "Caution": _("Нужно внимание"),
        "Bad": _("Диск может отказать"),
        "Failed": _("Диск может отказать"),
        "Unknown": _("Нет данных"),
        "NoSmart": _("Без самодиагностики"),
        "ControllerFault": _("Проблема с контроллером или кабелем"),
    }.get(status, status or _("Нет данных"))


def evaluate(health_status: str, *, op_name: str = "Benchmark") -> GatekeeperDecision:
    """Return a GatekeeperDecision for *health_status*.

    Args:
        health_status: value from DeviceSnapshot.health_status
        op_name:       operation label shown in messages (default "Benchmark")

    This function is pure (no side-effects, no GUI).
    """
    verdict = _HEALTH_TO_VERDICT.get(health_status, GatekeeperVerdict.BLOCK)

    if verdict == GatekeeperVerdict.ALLOW:
        return GatekeeperDecision(
            verdict=verdict,
            health_status=health_status,
            message=_("{op} разрешён: диск в хорошем состоянии.").format(op=op_name),
        )

    if verdict == GatekeeperVerdict.CONFIRM:
        return GatekeeperDecision(
            verdict=verdict,
            health_status=health_status,
            message=_(
                "{op}: диск показывает признаки деградации (статус: {status}).\n"
                "Тест создаёт нагрузку — риск потери данных повышен."
            ).format(op=op_name, status=health_label(health_status)),
            detail=_(
                "Продолжайте только если понимаете риски.\n"
                "Рекомендуется сначала создать резервную копию данных."
            ),
            safe_copy_recommended=False,
        )

    if verdict == GatekeeperVerdict.STRESS:
        return GatekeeperDecision(
            verdict=verdict,
            health_status=health_status,
            message=_(
                "{op} заблокирован: диск в критическом состоянии (статус: {status}).\n"
                "Запуск возможен только в Manual-режиме с явным подтверждением."
            ).format(op=op_name, status=health_label(health_status)),
            detail=_(
                "Для продолжения:\n"
                "  1. Переключитесь в Manual-режим.\n"
                '  2. Введите «STRESS» в поле подтверждения.\n\n'
                "Настоятельно рекомендуем сначала выполнить Safe Copy."
            ),
            safe_copy_recommended=True,
        )

    # BLOCK (ControllerFault / Unknown)
    return GatekeeperDecision(
        verdict=verdict,
        health_status=health_status,
        message=_(
            "{op} недоступен: статус диска «{status}» не позволяет выполнить тест.\n"
            "Надёжность данных SMART не подтверждена."
        ).format(op=op_name, status=health_label(health_status)),
        detail=_(
            "Выполните диагностику или Safe Copy перед любыми операциями с диском."
        ),
        safe_copy_recommended=True,
    )
