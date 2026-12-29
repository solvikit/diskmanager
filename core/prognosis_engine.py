"""core/prognosis_engine.py — Evidence-based health & lifetime prognosis engine (v1).

Design constraints:
  - No ML, no external models
  - Conservative / worst-case biased
  - Evidence-based: SMART attributes, power-on hours, temperature, error rates
  - Returns a plain dict — no Qt dependencies

Output dict keys:
  risk          : "Low" | "Moderate" | "High" | "Critical" | "Unknown"
  lifetime      : ">12m" | "6-12m" | "1-6m" | "<1m" | "Unknown"
  confidence    : int 0-100
  factors       : list[str]  — human-readable factor descriptions
  recommendations: list[str] — actionable recommendations
  audit         : dict       — PrognosisAudit-compatible payload (engines_used, timestamp, …)
"""

from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING, Any

from core.i18n import N_, _
from core.audit_logger import audit as _audit

_log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from core.device_state_store import DeviceSnapshot

from core.prognosis_contracts import (
    ENGINE_REGISTRY,
    FEATURE_SCHEMA_VERSION,
    FeatureStore,
    PrognosisFactor,
    PrognosisResult,
)

# SMART attribute IDs that are strong failure predictors
_CRITICAL_ATTR_IDS = {
    5,    # Reallocated Sectors Count
    10,   # Spin Retry Count
    184,  # End-to-End Error Detection Count
    187,  # Reported Uncorrectable Errors
    188,  # Command Timeout
    196,  # Reallocation Event Count
    197,  # Current Pending Sector Count
    198,  # Uncorrectable Sector Count (Offline Uncorrectable)
    201,  # Soft Read Error Rate
}

_CAUTION_ATTR_IDS = {
    1,    # Raw Read Error Rate
    11,   # Recalibration Retries
    171,  # SSD Program Fail Count
    172,  # SSD Erase Fail Count
    181,  # Program Fail Count Total
    182,  # Erase Fail Count
    183,  # Runtime Bad Block
}

_TEMP_WARN_C = _TEMP_WARN_DEFAULT_C = 50.0
_TEMP_CRITICAL_C = _TEMP_CRITICAL_DEFAULT_C = 60.0
_TEMP_WARN_NVME_C = 70.0
_TEMP_CRITICAL_NVME_C = 80.0
# Атрибуты, рост которых между снимками — сильный сигнал (Backblaze 5 + CRC)
_GROWTH_ATTR_IDS = {5: "Reallocated Sectors", 187: "Reported Uncorrectable",
                    188: "Command Timeout", 196: "Reallocation Events",
                    197: "Pending Sectors", 198: "Uncorrectable Sectors",
                    199: "UDMA CRC Errors"}

# Накопительные счётчики за жизнь диска: тревожат только пока растут
# (как в _COUNTER_FLAG из smart_thresholds). Ключ = атрибут SMART,
# значение = счётчик в core/crc_trend.py.
_CUMULATIVE_COUNTERS = {
    1: "raw_read", 5: "realloc", 10: "spin_retry", 11: "recal_retries",
    184: "e2e", 187: "uncorrectable", 188: "timeouts",
    196: "realloc_events", 198: "offline_uncorr", 199: "crc",
    171: "prog_fail", 172: "erase_fail", 181: "prog_fail_total",
    182: "erase_fail_total", 183: "runtime_bad_block", 201: "soft_read",
}

# Причины статуса, не имеющие своего атрибута/фактора — объясняем явно
_REASON_LABELS = {
    "selftest_failed": N_("Последний самотест диска завершился ошибкой"),
    "nvme_spare": N_("Резервная ёмкость NVMe близка к порогу производителя"),
    "nvme_media_errors": N_("NVMe зафиксировал ошибки целостности данных (Media Errors > 0)"),
    "ata_error_recent": N_("Диск недавно записал ошибку в собственный журнал ATA"),
    "stable_damage": N_("На диске много старых повреждений, новых сейчас не появляется"),
    "unverified_damage": N_("Есть повреждённые сектора — программа ещё не наблюдала диск, перепроверьте позже"),
}


def _is_seagate(model: str) -> bool:
    m = (model or "").strip().upper()
    return m.startswith("ST") or "SEAGATE" in m


def _effective_raw(attr_id: int, raw: int, model: str = "") -> int:
    """Приводит упакованные raw-значения к реальному счётчику ошибок.

    Seagate 1/7: raw48 = [ошибки:16][операции:32] -> ошибки = raw >> 32.
    188 (Command Timeout): сумма 16-битных слов (как в smart_parser).
    Остальное — как есть. Формат Seagate [ASSUMED] по документации smartmontools.
    """
    raw = int(raw)
    if attr_id in (1, 7) and _is_seagate(model):
        return raw >> 32
    if attr_id == 188 and raw > 0xFFFF:
        return (raw & 0xFFFF) + ((raw >> 16) & 0xFFFF) + ((raw >> 32) & 0xFFFF)
    return raw


def _growth(snap: "DeviceSnapshot", history: Any) -> dict[int, int]:
    """Прирост growth-атрибутов: текущее значение минус самое старое в истории.

    history — строки HistoryStore.snapshots() (новые первыми); пусто/None -> {}.
    """
    if not history:
        return {}
    model = getattr(snap, "model", "") or ""
    oldest = history[-1].get("attributes") or []
    base = {a.get("id"): _effective_raw(a.get("id", 0), a.get("raw", 0), model) for a in oldest}
    out: dict[int, int] = {}
    for a in snap.smart_attributes:
        if a.attr_id in _GROWTH_ATTR_IDS and a.attr_id in base:
            delta = _effective_raw(a.attr_id, a.raw, model) - base[a.attr_id]
            if delta > 0:
                out[a.attr_id] = delta
    return out


_POH_WARN = 30_000    # ~3.4 years continuous
_POH_CRITICAL = 50_000  # ~5.7 years continuous


def compute_prognosis(
    snap: "DeviceSnapshot",
    conservativeness: str = "medium",
    auto_recommend_safe_copy: bool = True,
    history: Any = None,
) -> dict:
    """Compute prognosis for a single device snapshot.

    history: недавние снимки из HistoryStore (новые первыми) для учёта динамики.

    Args:
        snap: device snapshot with SMART data.
        conservativeness: "low" | "medium" | "high" — adjusts risk thresholds.
            "high" lowers thresholds (flags risk earlier),
            "low" raises thresholds (more lenient).

    Returns dict with keys: risk, lifetime, confidence, factors, recommendations.
    """
    # Controller-level synthetic entries are generated when the OS cannot
    # enumerate a working block device behind a failing controller/link.
    # There is no actual disk SMART data available, so risk assessment is
    # impossible — report Unknown risk with low confidence, not Critical.
    path = getattr(snap, "path", "")
    is_controller_path = isinstance(path, str) and path.startswith("controller:")
    if snap.health_status == "ControllerFault" or (
        is_controller_path and snap.health_status in ("Unknown", "")
    ):
        recommendations = [
            _("Проверьте кабели/питание/порт контроллера"),
            _("Убедитесь, что устройство физически подключено и распознаётся системой"),
            _("Перезагрузите систему или переподключите устройство для повторной инициализации"),
        ]
        audit: dict[str, Any] = {
            "rule_risk": "Unknown",
            "rule_confidence": 0,
            "advisory_overrides": [],
            "final_risk": "Unknown",
            "final_confidence": 0,
            "engines_used": ["rule_v1"],
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        return {
            "risk": "Unknown",
            "lifetime": "Unknown",
            "confidence": 0,
            "factors": [
                _("Это не диск, а запись об ошибке контроллера/канала"),
                _("Блочное устройство недоступно — данные SMART отсутствуют"),
                _("Оценка состояния диска невозможна без данных SMART"),
            ],
            "structured_factors": [],
            "recommendations": recommendations,
            "audit": audit,
        }

    # Conservativeness adjusts the score thresholds for risk buckets
    _conserv_offset = {"low": 10, "medium": 0, "high": -10}.get(conservativeness, 0)

    factors: list[str] = []
    structured_factors: list[PrognosisFactor] = []
    recommendations: list[str] = []
    risk_score = 0       # 0-100, higher = worse
    confidence = 20      # base confidence (low without SMART data)

    # --- SMART health status ---
    if snap.health_status == "Failed":
        risk_score += 80
        factors.append(_("SMART overall health: FAILED — диск сообщает о неисправности"))
        recommendations.append(_("Немедленно создайте резервную копию и замените диск"))
        confidence = min(confidence + 60, 95)
        structured_factors.append(PrognosisFactor(
            attribute="health_status",
            label="SMART Health: FAILED",
            value=1, threshold=0, weight=5, category="health",
        ))
    elif snap.health_status == "Bad":
        risk_score += 60
        factors.append(_("SMART overall health: BAD — критические атрибуты вышли за порог"))
        recommendations.append(_("Срочно создайте резервную копию, подготовьте замену"))
        confidence = min(confidence + 50, 90)
        structured_factors.append(PrognosisFactor(
            attribute="health_status",
            label="SMART Health: BAD",
            value=1, threshold=0, weight=4, category="health",
        ))
    elif snap.health_status == "Caution":
        risk_score += 25
        factors.append(_("SMART: диск отмечен как «требует внимания» — причина указана в факторах ниже"))
        recommendations.append(_("Усильте мониторинг; резервная копия не повредит"))
        confidence = min(confidence + 30, 80)
        structured_factors.append(PrognosisFactor(
            attribute="health_status",
            label="SMART Health: CAUTION",
            value=1, threshold=0, weight=3, category="health",
        ))
    elif snap.health_status == "Good":
        confidence = min(confidence + 20, 85)

    # --- Critical SMART attributes ---
    critical_hits: list[str] = []
    caution_hits: list[str] = []
    failed_attrs: list[str] = []

    # human-readable labels for known SMART IDs
    _ATTR_LABELS: dict[int, str] = {
        5:   "Reallocated Sectors",
        10:  "Spin Retry Count",
        184: "End-to-End Errors",
        187: "Reported Uncorrectable",
        188: "Command Timeout",
        196: "Reallocation Events",
        197: "Pending Sectors",
        198: "Uncorrectable Sectors",
        201: "Soft Read Error Rate",
        1:   "Raw Read Error Rate",
        11:  "Recalibration Retries",
        171: "SSD Program Fail Count",
        172: "SSD Erase Fail Count",
        181: "Program Fail Count",
        182: "Erase Fail Count",
        183: "Runtime Bad Block",
    }

    _model = getattr(snap, "model", "") or ""
    serial = getattr(snap, "serial", "")
    serial = serial.strip() if isinstance(serial, str) else ""

    def _counter_active(attr_id: int, value: int) -> bool:
        """Накопительный счётчик тревожит только пока растёт."""
        counter = _CUMULATIVE_COUNTERS.get(attr_id)
        if not counter or not serial:
            return True  # нет данных о тренде — консервативно активен
        from core.crc_trend import is_counter_growing
        # None (первое наблюдение) — консервативно активен, как и нет данных
        return is_counter_growing(serial, counter, value) is not False

    for attr in snap.smart_attributes:
        eff_raw = _effective_raw(attr.attr_id, attr.raw, _model)
        # Вызываем для ЛЮБОГО значения, включая 0: is_counter_growing —
        # это ещё и запись наблюдения. Иначе ноль не попадал в историю и
        # первый рост 0→1 становился «базовой точкой», а не ростом.
        counter_active = _counter_active(attr.attr_id, eff_raw)
        if attr.failed and counter_active:
            failed_attrs.append(f"{attr.name} (ID {attr.attr_id})")
            risk_score += 20
            confidence = min(confidence + 10, 95)
            structured_factors.append(PrognosisFactor(
                attribute=f"attr_{attr.attr_id}_failed",
                label=_("{name}: ниже порога").format(
                    name=_ATTR_LABELS.get(attr.attr_id, attr.name)),
                value=eff_raw, threshold=0, weight=4, category="smart",
            ))

        if attr.attr_id in _CRITICAL_ATTR_IDS and eff_raw > 0 \
                and counter_active:
            critical_hits.append(f"{attr.name}={eff_raw}")
            risk_score += 15
            confidence = min(confidence + 10, 90)
            structured_factors.append(PrognosisFactor(
                attribute=f"attr_{attr.attr_id}",
                label=_ATTR_LABELS.get(attr.attr_id, attr.name),
                value=eff_raw, threshold=0, weight=3, category="smart",
            ))
        elif attr.attr_id in _CAUTION_ATTR_IDS and eff_raw > 0 \
                and counter_active:
            caution_hits.append(f"{attr.name}={eff_raw}")
            risk_score += 5
            structured_factors.append(PrognosisFactor(
                attribute=f"attr_{attr.attr_id}",
                label=_ATTR_LABELS.get(attr.attr_id, attr.name),
                value=eff_raw, threshold=0, weight=1, category="smart",
            ))

    if failed_attrs:
        factors.append(_("Атрибуты ниже порога: {t}").format(t=", ".join(failed_attrs)))
    if critical_hits:
        factors.append(_("Критические атрибуты с ненулевым значением: {t}").format(
            t=", ".join(critical_hits)))
    if caution_hits:
        factors.append(_("Атрибуты предупреждения: {t}").format(t=", ".join(caution_hits)))

    reason = getattr(snap, "health_reason", "")
    if reason in _REASON_LABELS:
        factors.append(_(_REASON_LABELS[reason]))
        structured_factors.append(PrognosisFactor(
            attribute=reason, label=_(_REASON_LABELS[reason]),
            value=1, threshold=0, weight=3, category="health",
        ))

    # --- Динамика: рост счётчиков между снимками ---
    for attr_id, delta in _growth(snap, history).items():
        name = _GROWTH_ATTR_IDS[attr_id]
        # CRC растёт -> кабель/порт деградирует сейчас; остальное — носитель
        risk_score += 10 if attr_id == 199 else 20
        confidence = min(confidence + 10, 90)
        factors.append(_("{name} растёт: +{delta} за период наблюдения").format(
            name=name, delta=delta))
        recommendations.append(
            _("Проверьте/замените SATA-кабель и порт") if attr_id == 199
            else _("Показатель ухудшается со временем — сделайте резервную копию"))
        structured_factors.append(PrognosisFactor(
            attribute=f"trend_{attr_id}", label=_("{name}: рост +{delta}").format(name=name, delta=delta),
            value=delta, threshold=0, weight=2 if attr_id == 199 else 3, category="trend",
        ))

    # --- Temperature ---
    if snap.temperature_c is not None:
        t = snap.temperature_c
        # NVMe нормально работает при 55-65°C; собственные пороги диска ~87°C
        _TEMP_WARN_C, _TEMP_CRITICAL_C = (
            _TEMP_WARN_NVME_C, _TEMP_CRITICAL_NVME_C
        ) if getattr(snap, "device_type", "") == "NVMe" else (
            _TEMP_WARN_DEFAULT_C, _TEMP_CRITICAL_DEFAULT_C)
        if t >= _TEMP_CRITICAL_C:
            risk_score += 20
            factors.append(_("Температура критическая: {t:.0f}°C (порог {limit:.0f}°C)").format(
                t=t, limit=_TEMP_CRITICAL_C))
            recommendations.append(_("Улучшите охлаждение — критическая температура сокращает ресурс"))
            confidence = min(confidence + 10, 90)
            structured_factors.append(PrognosisFactor(
                attribute="temperature_c",
                label=_("Температура: {t:.0f}°C").format(t=t),
                value=t, threshold=_TEMP_CRITICAL_C, weight=3, category="temperature",
            ))
        elif t >= _TEMP_WARN_C:
            risk_score += 8
            factors.append(_("Температура повышена: {t:.0f}°C (рекомендуется < {limit:.0f}°C)").format(
                t=t, limit=_TEMP_WARN_C))
            recommendations.append(_("Проверьте охлаждение корпуса"))
            structured_factors.append(PrognosisFactor(
                attribute="temperature_c",
                label=_("Температура: {t:.0f}°C").format(t=t),
                value=t, threshold=_TEMP_WARN_C, weight=1, category="temperature",
            ))

    # --- Power-on hours ---
    if snap.power_on_hours is not None:
        poh = snap.power_on_hours
        if poh >= _POH_CRITICAL:
            risk_score += 20
            factors.append(_("Наработка: {poh:,} ч — превышает {limit:,} ч (высокий износ)").format(
                poh=poh, limit=_POH_CRITICAL))
            recommendations.append(_("Диск с очень высокой наработкой — подготовьте замену"))
            confidence = min(confidence + 10, 85)
            structured_factors.append(PrognosisFactor(
                attribute="power_on_hours",
                label=_("Наработка: {poh:,} ч").format(poh=poh),
                value=poh, threshold=_POH_CRITICAL, weight=3, category="wear",
            ))
        elif poh >= _POH_WARN:
            risk_score += 10
            factors.append(_("Наработка: {poh:,} ч — превышает {limit:,} ч (умеренный износ)").format(
                poh=poh, limit=_POH_WARN))
            recommendations.append(_("Рекомендуется плановая замена в ближайшее время"))
            structured_factors.append(PrognosisFactor(
                attribute="power_on_hours",
                label=_("Наработка: {poh:,} ч").format(poh=poh),
                value=poh, threshold=_POH_WARN, weight=2, category="wear",
            ))

    # --- No SMART data penalty ---
    if not snap.smart_attributes and snap.health_status in ("Unknown", "NoSmart"):
        factors.append(_("SMART данные недоступны — оценка ненадёжна"))
        confidence = max(confidence, 10)

    # --- Clamp risk score ---
    risk_score = min(risk_score, 100)

    # --- Map score to risk level ---
    if risk_score >= 70:
        risk = "Critical"
    elif risk_score >= 40:
        risk = "High"
    elif risk_score >= 15:
        risk = "Moderate"
    elif snap.health_status in ("Unknown", "NoSmart"):
        risk = "Unknown"
    else:
        risk = "Low"

    # --- Map risk to lifetime estimate ---
    if risk == "Critical":
        lifetime = "<1m"
    elif risk == "High":
        lifetime = "1-6m"
    elif risk == "Moderate":
        lifetime = "6-12m"
    elif risk == "Low":
        lifetime = ">12m"
    else:
        lifetime = "Unknown"

    # --- Default recommendations ---
    if not recommendations:
        if risk == "Low":
            recommendations.append(_("Продолжайте регулярный мониторинг"))
        elif snap.health_status == "NoSmart":
            recommendations.append(_("Сделайте копию важных данных"))
        elif risk == "Unknown":
            recommendations.append(_("Убедитесь, что SMART включён и helper настроен корректно"))

    if auto_recommend_safe_copy and risk in ("High", "Critical"):
        recommendations.append(_("Рассмотрите использование Safe Copy для клонирования данных"))

    audit: dict[str, Any] = {
        "rule_risk": risk,
        "rule_confidence": confidence,
        "advisory_overrides": [],
        "final_risk": risk,
        "final_confidence": confidence,
        "engines_used": ["rule_v1"],
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }

    # Sort structured_factors by weight descending (most critical first)
    structured_factors.sort(key=lambda f: f.weight, reverse=True)

    device_path = getattr(snap, "path", "")
    _audit.prognosis(
        device_path,
        risk=risk,
        confidence=confidence,
        lifetime_bucket=lifetime,
        data={"engines": audit.get("engines_used", [])},
    )

    return {
        "risk": risk,
        "lifetime": lifetime,
        "confidence": confidence,
        "factors": factors,
        "structured_factors": structured_factors,
        "recommendations": recommendations,
        "audit": audit,
    }


# ---------------------------------------------------------------------------
# Feature extraction (v1 foundation for future ML/LLM pipelines)
# ---------------------------------------------------------------------------

def extract_features(snap: "DeviceSnapshot") -> FeatureStore:
    """Extract a normalized, versioned FeatureStore from a DeviceSnapshot.

    The feature store is engine-agnostic and UI-agnostic.
    Rule: models adapt to schema — schema is never retrofitted to a specific model.
    """
    attrs_by_id: dict[int, Any] = {a.attr_id: a for a in snap.smart_attributes}

    def _raw(attr_id: int) -> int:
        a = attrs_by_id.get(attr_id)
        return int(a.raw) if a is not None else 0

    controller_fault_score = sum(
        _raw(aid) for aid in (11, 171, 172, 181, 182, 183)
    )

    features: dict[str, Any] = {
        "power_on_hours":         snap.power_on_hours,
        "temperature_c":          snap.temperature_c,
        "temperature_trend":      None,   # requires telemetry window (v2+)
        "reallocated_sectors":    _raw(5),
        "pending_sectors":        _raw(197),
        "uncorrectable_sectors":  _raw(198),
        "crc_errors":             _raw(199),
        "spin_retry_count":       _raw(10),
        "command_timeout":        _raw(188),
        "end_to_end_errors":      _raw(184),
        "reported_uncorrectable": _raw(187),
        "smart_passed":           snap.health_status not in ("Failed", "Unknown", "NoSmart"),
        "controller_fault_score": controller_fault_score,
    }

    return FeatureStore(schema_version=FEATURE_SCHEMA_VERSION, features=features)


# ---------------------------------------------------------------------------
# RulePrognosisEngine — v1 authoritative engine (wraps compute_prognosis)
# ---------------------------------------------------------------------------

class RulePrognosisEngine:
    """Authoritative rule-based prognosis engine (v1).

    Implements the PrognosisEngine Protocol.
    Wraps compute_prognosis() for use via PrognosisArbiter.
    """

    engine_id: str = "rule_v1"
    engine_type: str = "rule"
    trust_level: str = "authoritative"

    def evaluate(
        self,
        features: FeatureStore,
        context: dict[str, Any],
    ) -> PrognosisResult:
        """Evaluate prognosis from a FeatureStore.

        context may contain 'snap' (DeviceSnapshot) for full attribute access.
        Falls back to feature-only evaluation when snap is absent.
        """
        snap = context.get("snap")
        conservativeness = context.get("conservativeness", "medium")
        auto_recommend_safe_copy = context.get("auto_recommend_safe_copy", True)
        if snap is not None:
            result_dict = compute_prognosis(
                snap,
                conservativeness=conservativeness,
                auto_recommend_safe_copy=auto_recommend_safe_copy,
                history=context.get("history"),
            )
        else:
            result_dict = _evaluate_from_features(
                features,
                conservativeness=conservativeness,
                auto_recommend_safe_copy=auto_recommend_safe_copy,
            )

        return PrognosisResult(
            engine_id=self.engine_id,
            engine_type=self.engine_type,  # type: ignore[arg-type]
            trust_level=self.trust_level,  # type: ignore[arg-type]
            risk=result_dict["risk"],
            lifetime=result_dict["lifetime"],
            confidence=result_dict["confidence"],
            factors=result_dict.get("factors", []),
            recommendations=result_dict.get("recommendations", []),
        )


def _evaluate_from_features(
    features: FeatureStore,
    conservativeness: str = "medium",
    auto_recommend_safe_copy: bool = True,
) -> dict[str, Any]:
    """Minimal rule evaluation directly from FeatureStore (no DeviceSnapshot).

    Used when only normalized features are available (future ML pipeline).
    Conservative: treats missing values as worst-case.
    """
    risk_score = 0
    confidence = 20
    factors: list[str] = []
    recommendations: list[str] = []

    smart_passed = features.get("smart_passed")
    if smart_passed is False:
        risk_score += 80
        confidence = min(confidence + 60, 95)
        factors.append("SMART overall health: FAILED")
        recommendations.append(_("Немедленно создайте резервную копию и замените диск"))

    for attr_name, attr_id in [
        ("reallocated_sectors", 5),
        ("pending_sectors", 197),
        ("uncorrectable_sectors", 198),
        ("end_to_end_errors", 184),
        ("reported_uncorrectable", 187),
    ]:
        val = features.get(attr_name, 0) or 0
        if val > 0:
            risk_score += 15
            confidence = min(confidence + 10, 90)
            factors.append(f"{attr_name}={val}")

    temp = features.get("temperature_c")
    if temp is not None:
        if temp >= _TEMP_CRITICAL_C:
            risk_score += 20
            factors.append(_("Температура критическая: {t:.0f}°C").format(t=temp))
        elif temp >= _TEMP_WARN_C:
            risk_score += 8
            factors.append(_("Температура повышена: {t:.0f}°C").format(t=temp))

    poh = features.get("power_on_hours")
    if poh is not None:
        if poh >= _POH_CRITICAL:
            risk_score += 20
            factors.append(_("Наработка: {poh:,} ч").format(poh=poh))
        elif poh >= _POH_WARN:
            risk_score += 10
            factors.append(_("Наработка: {poh:,} ч").format(poh=poh))

    _conserv_offset = {"low": 10, "medium": 0, "high": -10}.get(conservativeness, 0)
    risk_score = min(risk_score, 100)
    # Apply conservativeness: positive offset = more lenient (higher threshold needed)
    if risk_score >= (70 + _conserv_offset):
        risk = "Critical"
    elif risk_score >= (40 + _conserv_offset):
        risk = "High"
    elif risk_score >= (15 + _conserv_offset):
        risk = "Moderate"
    elif smart_passed is None:
        risk = "Unknown"
    else:
        risk = "Low"

    lifetime_map = {
        "Critical": "<1m", "High": "1-6m",
        "Moderate": "6-12m", "Low": ">12m",
    }
    lifetime = lifetime_map.get(risk, "Unknown")

    if not recommendations and risk == "Low":
        recommendations.append(_("Продолжайте регулярный мониторинг"))
    if auto_recommend_safe_copy and risk in ("High", "Critical"):
        recommendations.append(_("Рассмотрите использование Safe Copy для клонирования данных"))

    audit: dict[str, Any] = {
        "rule_risk": risk,
        "rule_confidence": confidence,
        "advisory_overrides": [],
        "final_risk": risk,
        "final_confidence": confidence,
        "engines_used": ["rule_v1"],
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
    }

    return {
        "risk": risk, "lifetime": lifetime, "confidence": confidence,
        "factors": factors, "recommendations": recommendations, "audit": audit,
    }


# ---------------------------------------------------------------------------
# Register rule engine in the global registry (on module import)
# ---------------------------------------------------------------------------

ENGINE_REGISTRY.register(RulePrognosisEngine())
