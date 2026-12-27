"""core/llm_explain.py — LLM-объяснение прогноза через локальный Ollama.

Слой строго текстовый: LLM получает белый список фактов (без серийного
номера, путей устройств и точек монтирования) и возвращает текст
объяснения/советов. Оценка риска и уверенность всегда остаются за
rule-движком — текст не влияет на них ни при каком ответе модели.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from core.i18n import LANGUAGE_DISPLAY_NAMES, _, get_language
from core.ollama_client import OllamaClient, OllamaError

logger = logging.getLogger(__name__)

# Белый список полей снимка для prompt (никаких serial/path/mountpoints).
_SNAP_FIELDS = ("model", "device_type", "transport", "capacity_bytes",
                "temperature_c", "health_status")

_RISK_EN = {
    "Low": "low", "Moderate": "moderate", "High": "high",
    "Critical": "critical", "Unknown": "unknown",
}


def sanitize_facts(snap: Any, result: dict) -> dict:
    """Факты для prompt — только технические характеристики и сигналы.

    Серийный номер, пути /dev/* и точки монтирования намеренно
    исключены — даже локальной модели они не нужны.
    """
    facts: dict = {}
    for f in _SNAP_FIELDS:
        val = getattr(snap, f, None)
        if val is not None:
            facts[f] = val
    cap = facts.pop("capacity_bytes", None)
    if cap:
        facts["capacity_gb"] = round(cap / 1e9)
    facts["risk"] = _RISK_EN.get(result.get("risk", ""), "unknown")
    facts["confidence_pct"] = result.get("confidence", 0)
    facts["lifetime"] = result.get("lifetime", "")
    facts["factors"] = list(result.get("factors", []))[:8]
    return facts


def build_prompt(facts: dict, mode: str = "explain_only") -> str:
    """Prompt in English; the answer language is fixed by the last line.

    Small local models tend to answer in the language of the prompt itself,
    so the prompt is kept English and the requested reply language is stated
    explicitly — small models obey the end of the prompt best.
    """
    lines = [
        "You are the assistant of the disk diagnostics program DiskManager.",
        "Explain to the user in simple words why the disk received this "
        "health score. Do not change the score, do not give guarantees and "
        "do not scare them unnecessarily. 3-6 short sentences.",
        "",
        "Facts about the disk and the score:",
    ]
    for k, v in facts.items():
        lines.append(f"- {k}: {v}")
    if mode == "recommend":
        lines += [
            "",
            "At the end give 1-3 practical tips for the user "
            "(what to do with the disk/data). Start each of them "
            "with \"{}\".".format(_("Совет ИИ:")),
        ]
    lines += ["", f"Response language: {LANGUAGE_DISPLAY_NAMES[get_language()]}."]
    return "\n".join(lines)


def explain(snap: Any, result: dict, client: OllamaClient,
            mode: str = "explain_only") -> Optional[str]:
    """Текст объяснения от модели или None при любой ошибке.

    None — штатный путь «LLM недоступна»: вызывающий просто не показывает
    блок, исключения наружу не летят.
    """
    try:
        return client.generate(build_prompt(sanitize_facts(snap, result), mode))
    except OllamaError as exc:
        logger.info("LLM explain skipped: %s", exc)
        return None
    except Exception:  # noqa: BLE001 — слой не должен ронять вызывающего
        logger.exception("LLM explain unexpected failure")
        return None


def maybe_explain(app_cfg: Any, snap: Any, result: dict) -> Optional[str]:
    """Синхронный путь для фоновых шагов (полная проверка).

    Возвращает текст или None: LLM выключена, Ollama недоступна или
    endpoint не loopback — тихо, без исключений. НЕ вызывать из
    UI-потока: generate может занять до llm_timeout_s секунд.
    """
    try:
        if app_cfg is None or not app_cfg.llm_enabled:
            return None
        client = OllamaClient(
            endpoint=app_cfg.llm_endpoint,
            model=app_cfg.llm_model,
            timeout_s=app_cfg.llm_timeout_s,
        )
        return explain(snap, result, client, app_cfg.llm_mode)
    except OllamaError as exc:
        logger.info("LLM explain skipped: %s", exc)
        return None
    except Exception:  # noqa: BLE001
        logger.exception("LLM explain unexpected failure")
        return None


def disclaimer() -> str:
    return _("Объяснение сформировано локальной моделью ИИ (экспериментально). "
             "Оценка риска рассчитана правилами программы и текстом не меняется.")
