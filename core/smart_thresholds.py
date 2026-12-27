"""SMART thresholds and evaluation.

Default thresholds (can be made configurable later).
- Temperature: warn >50C, critical >70C
- Reallocated sectors: warn >100, critical >1000
- Wear percentage: warn >80%, critical >95%
- Critical warning bits (NVMe): any -> critical
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional, Union

try:
    import yaml
    _HAS_YAML = True
except ImportError:
    _HAS_YAML = False

logger = logging.getLogger(__name__)

# Накопительные счётчики за жизнь диска: тревога только пока они растут.
# Ключ метрики → флаг тренда в normalized (core/crc_trend.py).
# Счётчик «успокоился» (замена кабеля/разъёма, ремап завершён) — молчим,
# кроме крупных повреждений носителя (_STABLE_DAMAGE).
_COUNTER_FLAG = {
    "udma_crc_errors": "udma_crc_growing",
    "end_to_end_errors": "e2e_growing",
    "reported_uncorrectable": "uncorrectable_growing",
    "command_timeouts": "timeouts_growing",
    "offline_uncorrectable": "offline_uncorr_growing",
    "reallocation_events": "realloc_events_growing",
    "reallocated_sectors": "realloc_growing",
    "nvme_media_errors": "nvme_media_growing",
}


# Атрибут SMART → флаг тренда: для гейтинга when_failed=«now». Флаг липнет
# навсегда — стабильный накопительный счётчик не должен держать красный.
# 197 (pending) накопительным не является — гейтингу не подлежит.
_ATTR_COUNTER_FLAG = {
    5: "realloc_growing",
    184: "e2e_growing",
    187: "uncorrectable_growing",
    188: "timeouts_growing",
    196: "realloc_events_growing",
    198: "offline_uncorr_growing",
}


def _attr_failed_active(norm: Dict[str, Any]) -> bool:
    """Критический атрибут в статусе FAILING_NOW — активен ли он.

    Если все флагнутые атрибуты — стабилизировавшиеся накопительные
    счётчики (флаг тренда явно False), красного статуса нет. Для счётчиков
    повреждений носителя флаг None (тренд ещё не наблюдался) тоже не
    даёт красного — такой диск показывает жёлтый «не наблюдали». Нет
    списка id или нет данных о тренде у счётчиков канала — консервативно
    активен.
    """
    ids = norm.get("failed_attr_ids")
    if ids is None:
        return norm.get("critical_attr_failed_now") is True
    for aid in ids:
        flag = _ATTR_COUNTER_FLAG.get(int(aid))
        if flag is None or flag not in norm:
            return True                      # нет счётчика/серийника — активен
        flag_val = norm[flag]
        if flag_val is True:
            return True
        if flag_val is None and flag not in _STABLE_DAMAGE_FLAGS:
            return True                      # канал передачи, тренд неизвестен
    return False


def _suppress_stable_counters(norm: Dict[str, Any]) -> Dict[str, Any]:
    """Обнуляет накопительные счётчики, которые явно не растут.

    Флаг ``*_growing`` присутствует и не ``True`` — тренд записан, роста
    нет (``False``) или только база (``None`` — первое наблюдение):
    счётчик не должен давать красный; повреждения носителя при этом дают
    жёлтый «не наблюдали» через _has_unverified_damage. Ключ флага
    отсутствует (нет серийника — наблюдать нечего) — консервативно
    считаем счётчик активным.
    """
    suppressed = None
    for key, flag in _COUNTER_FLAG.items():
        if flag in norm and norm[flag] is not True and norm.get(key):
            if suppressed is None:
                suppressed = dict(norm)
            suppressed[key] = 0
    return suppressed if suppressed is not None else norm


# Старые, но крупные повреждения носителя: не растут — всё равно предупреждаем.
# 184/188/199 — передача данных (кабель, порт), их после ремонта глушим полностью.
# shortcut: порог 50 — оценка [ASSUMED] (равен reallocated.crit в config/),
# уточнить по отчётам с реальных дисков.
_STABLE_DAMAGE_MIN = 50
_STABLE_DAMAGE = (
    "reallocated_sectors", "reported_uncorrectable",
    "offline_uncorrectable", "nvme_media_errors",
)
_STABLE_DAMAGE_FLAGS = {_COUNTER_FLAG[k] for k in _STABLE_DAMAGE}


class SmartThresholds:
    def __init__(self,
                 temp_warn: float = 50.0,
                 temp_crit: float = 70.0,
                 realloc_warn: int = 100,
                 realloc_crit: int = 1000,
                 wear_warn: float = 80.0,
                 wear_crit: float = 95.0,
                 *,
                 config_path: Optional[Path] = None,
                 auto_load: bool = True):
        # Initialize defaults first
        self.temp_warn = temp_warn
        self.temp_crit = temp_crit
        self.realloc_warn = realloc_warn
        self.realloc_crit = realloc_crit
        self.wear_warn = wear_warn
        self.wear_crit = wear_crit

        # Auto-load default config if requested and no explicit path given
        if auto_load and not config_path:
            config_dir = Path(__file__).parent.parent / "config"
            for ext in ("json", "yaml", "yml"):
                cfg_path = config_dir / f"smart_thresholds.{ext}"
                if cfg_path.exists():
                    config_path = cfg_path
                    break

        if config_path and config_path.exists():
            try:
                with open(config_path, "r", encoding="utf-8") as f:
                    if config_path.suffix.lower() in (".yaml", ".yml"):
                        if not _HAS_YAML:
                            raise ImportError("PyYAML not installed")
                        cfg = yaml.safe_load(f)
                    else:
                        cfg = json.load(f)
                logger.info("Loaded thresholds from %s", config_path)
                self._load_from_dict(cfg)
                return
            except Exception as exc:
                logger.warning("Failed to load thresholds config %s, using defaults", config_path, exc_info=exc)

    @staticmethod
    def _validated_float(value: Any, name: str, lo: float, hi: float, default: float) -> float:
        """Return float in [lo, hi] or default on invalid input."""
        try:
            v = float(value)
        except (TypeError, ValueError):
            logger.warning("Threshold '%s': expected float, got %r — using default %s", name, value, default)
            return default
        if not (lo <= v <= hi):
            logger.warning("Threshold '%s': value %s out of range [%s, %s] — using default %s", name, v, lo, hi, default)
            return default
        return v

    @staticmethod
    def _validated_int(value: Any, name: str, lo: int, hi: int, default: int) -> int:
        """Return int in [lo, hi] or default on invalid input."""
        try:
            v = int(value)
        except (TypeError, ValueError):
            logger.warning("Threshold '%s': expected int, got %r — using default %s", name, value, default)
            return default
        if not (lo <= v <= hi):
            logger.warning("Threshold '%s': value %s out of range [%s, %s] — using default %s", name, v, lo, hi, default)
            return default
        return v

    def _load_from_dict(self, cfg: Dict[str, Any]):
        vf = self._validated_float
        vi = self._validated_int
        # Support per-type overrides
        self.temp_warn = vf(cfg.get("temperature", {}).get("warn", self.temp_warn), "temperature.warn", -40, 150, self.temp_warn)
        self.temp_crit = vf(cfg.get("temperature", {}).get("crit", self.temp_crit), "temperature.crit", -40, 150, self.temp_crit)
        self.realloc_warn = vi(cfg.get("reallocated", {}).get("warn", self.realloc_warn), "reallocated.warn", 0, 100000, self.realloc_warn)
        self.realloc_crit = vi(cfg.get("reallocated", {}).get("crit", self.realloc_crit), "reallocated.crit", 0, 100000, self.realloc_crit)
        self.wear_warn = vf(cfg.get("wear", {}).get("warn", self.wear_warn), "wear.warn", 0, 100, self.wear_warn)
        self.wear_crit = vf(cfg.get("wear", {}).get("crit", self.wear_crit), "wear.crit", 0, 100, self.wear_crit)

        # NVMe overrides if present
        nvme = cfg.get("nvme", {})
        self.temp_warn_nvme = nvme.get("temperature", {}).get("warn", self.temp_warn)
        self.temp_crit_nvme = nvme.get("temperature", {}).get("crit", self.temp_crit)
        self.wear_warn_nvme = nvme.get("wear", {}).get("warn", self.wear_warn)
        self.wear_crit_nvme = nvme.get("wear", {}).get("crit", self.wear_crit)

        # SATA overrides if present
        sata = cfg.get("sata", {})
        self.temp_warn_sata = sata.get("temperature", {}).get("warn", self.temp_warn)
        self.temp_crit_sata = sata.get("temperature", {}).get("crit", self.temp_crit)
        self.realloc_warn_sata = sata.get("reallocated", {}).get("warn", self.realloc_warn)
        self.realloc_crit_sata = sata.get("reallocated", {}).get("crit", self.realloc_crit)

        # SATA extended SMART attributes (evidence-based risk set)
        ext = sata.get("extended", {})
        self.command_timeout_warn = ext.get("command_timeout", {}).get("warn", 1)
        self.command_timeout_crit = ext.get("command_timeout", {}).get("crit", 10)
        self.crc_warn = ext.get("udma_crc", {}).get("warn", 1)
        self.crc_crit = ext.get("udma_crc", {}).get("crit", 100)
        self.reported_uncorrect_crit = ext.get("reported_uncorrect", {}).get("crit", 1)
        self.end_to_end_crit = ext.get("end_to_end", {}).get("crit", 1)
        self.pending_crit = ext.get("pending", {}).get("crit", 1)
        self.offline_uncorrect_crit = ext.get("offline_uncorrect", {}).get("crit", 1)

    def _get_int(self, norm: Dict[str, Any], key: str) -> int:
        val = norm.get(key)
        try:
            return int(val) if val is not None else 0
        except Exception:
            return 0

    def _temp_thresholds_for(self, device_type: str) -> tuple[float, float]:
        if device_type == "NVMe":
            return getattr(self, "temp_warn_nvme", self.temp_warn), getattr(self, "temp_crit_nvme", self.temp_crit)
        if device_type == "SATA":
            return getattr(self, "temp_warn_sata", self.temp_warn), getattr(self, "temp_crit_sata", self.temp_crit)
        return self.temp_warn, self.temp_crit

    def _realloc_thresholds_for(self, device_type: str) -> tuple[int, int]:
        if device_type == "SATA":
            return getattr(self, "realloc_warn_sata", self.realloc_warn), getattr(self, "realloc_crit_sata", self.realloc_crit)
        return self.realloc_warn, self.realloc_crit

    def _wear_thresholds_for(self, device_type: str) -> tuple[float, float]:
        if device_type == "NVMe":
            return getattr(self, "wear_warn_nvme", self.wear_warn), getattr(self, "wear_crit_nvme", self.wear_crit)
        return self.wear_warn, self.wear_crit

    def evaluate_temperature(self, temp: Optional[float], device_type: str = "Unknown") -> str:
        if temp is None or temp != temp:
            return "unknown"
        warn, crit = self._temp_thresholds_for(device_type)
        if temp >= crit:
            return "red"
        if temp >= warn:
            return "yellow"
        return "green"

    def evaluate_reallocated(self, count: Optional[int], device_type: str = "Unknown") -> str:
        if count is None:
            return "unknown"
        warn, crit = self._realloc_thresholds_for(device_type)
        if count >= crit:
            return "red"
        if count >= warn:
            return "yellow"
        return "green"

    def evaluate_wear(self, percentage: Optional[float], device_type: str = "Unknown") -> str:
        if percentage is None or percentage != percentage:
            return "unknown"
        warn, crit = self._wear_thresholds_for(device_type)
        if percentage >= crit:
            return "red"
        if percentage >= warn:
            return "yellow"
        return "green"

    def evaluate_critical_warning(self, cw: Any) -> str:
        # NVMe critical_warning bitmask: any nonzero => red
        try:
            if cw is None:
                return "unknown"
            if cw:
                return "red"
        except Exception as _exc:
            logger.debug("evaluate_critical_warning: %s", _exc)
        return "green"

    def _has_stable_damage(self, raw: Dict[str, Any]) -> bool:
        """Много старых повреждений носителя; raw — ДО _suppress_stable_counters."""
        realloc_crit = self._realloc_thresholds_for(raw.get("device_type", "Unknown"))[1]
        return any(
            raw.get(_COUNTER_FLAG[key]) is False
            and self._get_int(raw, key) >= (
                realloc_crit if key == "reallocated_sectors" else _STABLE_DAMAGE_MIN)
            for key in _STABLE_DAMAGE)

    def _has_unverified_damage(self, raw: Dict[str, Any]) -> bool:
        """Повреждения носителя есть, но тренд ещё не наблюдался.

        Флаг ``*_growing is None`` — первый снимок или нет серийника:
        диск купленный с руки проверяют сразу, поэтому жёлтый до тех пор,
        пока программа не увидит хотя бы два снимка без роста.
        raw — ДО _suppress_stable_counters.
        """
        return any(
            raw.get(_COUNTER_FLAG[key]) is None
            and self._get_int(raw, key) > 0
            for key in _STABLE_DAMAGE)

    def _extra_signal(self, norm: Dict[str, Any],
                      raw: Dict[str, Any]) -> Optional[tuple[str, str]]:
        """Сигналы вне классических порогов: (color, key) или None.

        Общий для get_overall_status/get_worst_metric, чтобы цвет и причина совпадали.
        """
        if norm.get("selftest_failed") is True:
            return "red", "selftest_failed"
        spare, thr = norm.get("nvme_available_spare"), norm.get("nvme_spare_threshold")
        if spare is not None and thr is not None:
            if spare <= thr:
                return "red", "nvme_spare"
            # shortcut: «2×порог» — эвристика [ASSUMED], откалибровать по полевым данным
            if spare <= 2 * thr:
                return "yellow", "nvme_spare"
        if self._get_int(norm, "nvme_media_errors") > 0:
            return "yellow", "nvme_media_errors"
        if norm.get("ata_error_recent") is True:
            return "yellow", "ata_error_recent"
        if self._has_unverified_damage(raw):
            return "yellow", "unverified_damage"
        if self._has_stable_damage(raw):
            # Крупные, но стабильные повреждения: статус зелёный, причина
            # сохраняется как пометка «были повреждения — не растут».
            return "green", "stable_damage"
        return None

    def get_worst_metric(self, device_data: Dict[str, Any]) -> tuple[str, str]:
        """Return (color, metric_key) for the metric that drives the status.

        Mirrors the decision order of get_overall_status so the UI can name
        the actual cause instead of guessing from raw fields.
        """
        raw = device_data.get("normalized", device_data)
        norm = _suppress_stable_counters(raw)
        device_type = norm.get("device_type", "Unknown")

        if norm.get("smart_passed") is False:
            return "red", "smart_selftest"
        if _attr_failed_active(norm):
            return "red", "smart_attr_failed"
        extra = self._extra_signal(norm, raw)
        if extra and extra[0] == "red":
            return extra

        if device_type == "SATA":
            for key, crit, name in (
                ("end_to_end_errors", getattr(self, "end_to_end_crit", 1), "end_to_end_errors"),
                ("reported_uncorrectable", getattr(self, "reported_uncorrect_crit", 1), "reported_uncorrectable"),
                ("current_pending_sectors", getattr(self, "pending_crit", 1), "current_pending_sectors"),
                ("offline_uncorrectable", getattr(self, "offline_uncorrect_crit", 1), "offline_uncorrectable"),
            ):
                if self._get_int(norm, key) >= crit:
                    return "red", name
            if self._get_int(norm, "command_timeouts") >= getattr(self, "command_timeout_crit", 10):
                return "red", "command_timeouts"
            if self._get_int(norm, "udma_crc_errors") >= getattr(self, "crc_crit", 100):
                # CRC — ошибки кабеля/порта, накопительные за всю жизнь; не отказ носителя
                return "yellow", "udma_crc_errors"
            if self._get_int(norm, "reallocation_events") > 0:
                return "yellow", "reallocation_events"
            if self._get_int(norm, "command_timeouts") >= getattr(self, "command_timeout_warn", 1):
                return "yellow", "command_timeouts"
            if self._get_int(norm, "udma_crc_errors") >= getattr(self, "crc_warn", 1):
                return "yellow", "udma_crc_errors"

        scored = [
            ("critical_warning", self.evaluate_critical_warning(norm.get("critical_warning"))),
            ("temperature", self.evaluate_temperature(norm.get("temperature_c"), device_type)),
            ("reallocated_sectors", self.evaluate_reallocated(norm.get("reallocated_sectors"), device_type)),
            ("wear", self.evaluate_wear(norm.get("wear_percentage"), device_type)),
        ]
        if extra:
            scored.append((extra[1], extra[0]))
        for name, color in scored:
            if color == "red":
                return "red", name
        for name, color in scored:
            if color == "yellow":
                return "yellow", name
        if any(color == "green" for _, color in scored):
            # Зелёный extra-сигнал (stable_damage) сохраняет свой ключ —
            # UI покажет пометку-причину рядом с «Всё хорошо».
            if extra and extra[0] == "green":
                return "green", extra[1]
            return "green", "ok"
        return "unknown", "no_data"

    def get_overall_status(self, device_data: Dict[str, Any]) -> str:
        raw = device_data.get("normalized", device_data)
        norm = _suppress_stable_counters(raw)
        device_type = norm.get("device_type", "Unknown")

        # SMART self-assessment or critical attribute failure immediately escalates.
        smart_passed = norm.get("smart_passed")
        if smart_passed is False:
            return "red"
        if _attr_failed_active(norm):
            return "red"
        extra = self._extra_signal(norm, raw)
        if extra and extra[0] == "red":
            return "red"

        if device_type == "SATA":
            # High-predictive SATA SMART attributes from field studies.
            if self._get_int(norm, "end_to_end_errors") >= getattr(self, "end_to_end_crit", 1):
                return "red"
            if self._get_int(norm, "reported_uncorrectable") >= getattr(self, "reported_uncorrect_crit", 1):
                return "red"
            if self._get_int(norm, "current_pending_sectors") >= getattr(self, "pending_crit", 1):
                return "red"
            if self._get_int(norm, "offline_uncorrectable") >= getattr(self, "offline_uncorrect_crit", 1):
                return "red"

            # Medium severity: timeout/CRC/realloc events often indicate path degradation.
            if self._get_int(norm, "command_timeouts") >= getattr(self, "command_timeout_crit", 10):
                return "red"
            if self._get_int(norm, "udma_crc_errors") >= getattr(self, "crc_crit", 100):
                return "yellow"  # кабель/порт, не носитель
            if self._get_int(norm, "reallocation_events") > 0:
                return "yellow"
            if self._get_int(norm, "command_timeouts") >= getattr(self, "command_timeout_warn", 1):
                return "yellow"
            if self._get_int(norm, "udma_crc_errors") >= getattr(self, "crc_warn", 1):
                return "yellow"

        scores = []
        scores.append(self.evaluate_critical_warning(norm.get("critical_warning")))
        scores.append(self.evaluate_temperature(norm.get("temperature_c"), device_type))
        scores.append(self.evaluate_reallocated(norm.get("reallocated_sectors"), device_type))
        scores.append(self.evaluate_wear(norm.get("wear_percentage"), device_type))
        if extra:
            scores.append(extra[0])

        # If all metrics are unknown, status is unknown (not green)
        if all(s == "unknown" for s in scores):
            return "unknown"
        if "red" in scores:
            return "red"
        if "yellow" in scores:
            return "yellow"
        if "green" in scores:
            return "green"
        return "unknown"
