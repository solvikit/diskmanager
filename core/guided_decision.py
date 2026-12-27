"""core/guided_decision.py — Guided Decision Support (TODO 13.9).

Produces a context-aware action recommendation from an already-computed
PrognosisResult + DeviceSnapshot.  This module is purely advisory:

  - It never modifies risk or confidence.
  - It never triggers any action automatically.
  - It only navigates — cta_view is a view name hint, not a command.

Safety invariant: read-only, no privileged operations, no side effects.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Data contracts
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class GuidedAction:
    """Recommended action for the user based on prognosis + device state.

    Attributes:
        action:   machine-readable action key.
        urgency:  "low" | "medium" | "high" | "critical".
        title:    short translated title for the UI badge.
        message:  detailed human-readable recommendation (i18n-wrapped at call site).
        cta_view: optional view name to navigate to ("safe_copy" | "repair" | None).
        cta_label: label for the CTA button, or None if no button.
    """

    action: str
    urgency: str
    title: str
    message: str
    cta_view: Optional[str] = None
    cta_label: Optional[str] = None


# Urgency → CSS colour for the UI badge
URGENCY_CSS: dict[str, str] = {
    "low":      "background:#27ae60; color:white;",
    "medium":   "background:#f39c12; color:white;",
    "high":     "background:#e67e22; color:white;",
    "critical": "background:#e74c3c; color:white;",
    "info":     "background:#7f8c8d; color:white;",
}

# ---------------------------------------------------------------------------
# Decision matrix
# ---------------------------------------------------------------------------

def _decide(
    risk: str,
    confidence: int,
    has_pending: bool,
    has_reallocated: bool,
    has_hardware_fault: bool,
    has_no_smart: bool,
) -> GuidedAction:
    """Pure decision function — no I/O, no imports from PyQt6."""

    from core.i18n import _  # deferred to avoid import-time i18n side-effects

    # --- Controller / hardware fault placeholder ---
    if has_hardware_fault or risk == "Unknown" and has_no_smart:
        return GuidedAction(
            action="hw_investigate",
            urgency="high",
            title=_("Проверить оборудование"),
            message=_(
                "Обнаружена ошибка контроллера или канала.\n"
                "Данные SMART недоступны — оценка состояния диска невозможна.\n\n"
                "Рекомендуется:\n"
                "• Проверьте физическое подключение кабелей и питания.\n"
                "• Попробуйте SATA Soft-plug или ATA Host Reset во вкладке Repair.\n"
                "• Если диск не определяется — возможен аппаратный сбой."
            ),
            cta_view="repair",
            cta_label=_("Перейти к Repair"),
        )

    # --- No SMART data, not a fault ---
    if risk == "Unknown":
        return GuidedAction(
            action="monitor",
            urgency="info",
            title=_("Наблюдение"),
            message=_(
                "SMART-данные недоступны или диск не поддерживает SMART.\n\n"
                "Убедитесь, что helper настроен корректно и диск доступен."
            ),
        )

    # --- Critical ---
    if risk == "Critical":
        msg = _(
            "Диск находится в критическом состоянии.\n"
            "Вероятность отказа высокая.\n\n"
        )
        if has_pending:
            msg += _("• Обнаружены нечитаемые секторы (Pending) — немедленно создайте резервную копию.\n")
        if has_reallocated:
            msg += _("• Переназначенные секторы продолжают нарастать.\n")
        msg += _("\nЗапустите Safe Copy для извлечения данных прямо сейчас.")
        return GuidedAction(
            action="act_now",
            urgency="critical",
            title=_("Действовать немедленно"),
            message=msg,
            cta_view="safe_copy",
            cta_label=_("Перейти к Safe Copy"),
        )

    # --- High ---
    if risk == "High":
        msg = _(
            "Диск деградирует. Подготовьтесь к замене.\n\n"
        )
        if has_pending:
            msg += _("• Есть нечитаемые секторы — не откладывайте резервное копирование.\n")
        if has_reallocated:
            msg += _("• Переназначенные секторы присутствуют — следите за динамикой.\n")
        msg += _("\nРекомендуется создать полную резервную копию в ближайшие дни.")
        return GuidedAction(
            action="prepare_replacement",
            urgency="high",
            title=_("Подготовить замену"),
            message=msg,
            cta_view="safe_copy",
            cta_label=_("Открыть Safe Copy"),
        )

    # --- Moderate, low confidence ---
    if risk == "Moderate" and confidence < 50:
        return GuidedAction(
            action="monitor_closely",
            urgency="medium",
            title=_("Усиленный мониторинг"),
            message=_(
                "Есть признаки деградации, но данных для уверенного вывода недостаточно.\n\n"
                "• Проверьте физическое подключение кабелей (CRC-ошибки часто связаны с кабелем).\n"
                "• Создайте резервную копию важных данных для перестраховки.\n"
                "• Следите за изменениями атрибутов SMART в течение нескольких дней."
            ),
        )

    # --- Moderate, enough confidence ---
    if risk == "Moderate":
        return GuidedAction(
            action="backup_now",
            urgency="medium",
            title=_("Создать резервную копию"),
            message=_(
                "Диск в состоянии предупреждения.\n\n"
                "• Создайте резервную копию важных данных в ближайшие дни.\n"
                "• Усильте мониторинг — проверяйте SMART раз в неделю.\n"
                "• При нарастании ошибок рассмотрите замену диска."
            ),
        )

    # --- Low ---
    return GuidedAction(
        action="monitor",
        urgency="low",
        title=_("Плановый мониторинг"),
        message=_(
            "Диск в хорошем состоянии.\n\n"
            "Продолжайте регулярный мониторинг. Резервное копирование всегда разумно."
        ),
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

class GuidedDecisionSupport:
    """Converts a PrognosisResult + DeviceSnapshot into a GuidedAction.

    Invariants:
      - Never modifies prognosis risk or confidence.
      - Never triggers any action automatically.
      - Never imports PyQt6 at module level.
    """

    def recommend(self, result: dict, snap: object) -> GuidedAction:
        """Return a GuidedAction based on prognosis result and device snapshot.

        Args:
            result: dict from compute_prognosis() — keys: risk, confidence, factors, ...
            snap:   DeviceSnapshot — used for pending/reallocated/fault flags.

        Returns:
            GuidedAction (frozen dataclass).
        """
        risk: str = result.get("risk", "Unknown")
        confidence: int = int(result.get("confidence", 0))

        # Extract flags from snapshot safely
        has_pending = False
        has_reallocated = False
        has_hardware_fault = False
        has_no_smart = False

        try:
            path = getattr(snap, "path", "") or ""
            has_hardware_fault = (
                path.startswith("controller:")
                or getattr(snap, "health_status", "") == "ControllerFault"
            )
            has_no_smart = (
                not getattr(snap, "smart_attributes", None)
                and getattr(snap, "health_status", "Unknown") == "Unknown"
            )

            for attr in getattr(snap, "smart_attributes", []):
                attr_id = getattr(attr, "attr_id", None)
                raw = int(getattr(attr, "raw", 0))
                if attr_id == 197 and raw > 0:   # Current_Pending_Sector
                    has_pending = True
                if attr_id == 5 and raw > 0:     # Reallocated_Sector_Ct
                    has_reallocated = True
        except Exception:
            logger.debug("GuidedDecisionSupport: failed to extract snap flags", exc_info=True)

        try:
            action = _decide(
                risk=risk,
                confidence=confidence,
                has_pending=has_pending,
                has_reallocated=has_reallocated,
                has_hardware_fault=has_hardware_fault,
                has_no_smart=has_no_smart,
            )
        except Exception:
            logger.exception("GuidedDecisionSupport._decide failed, returning safe fallback")
            from core.i18n import _
            action = GuidedAction(
                action="monitor",
                urgency="info",
                title=_("Наблюдение"),
                message=_("Не удалось определить рекомендацию. Продолжайте мониторинг."),
            )

        logger.debug(
            "GuidedDecision: risk=%s conf=%d → action=%s urgency=%s",
            risk, confidence, action.action, action.urgency,
        )
        return action
