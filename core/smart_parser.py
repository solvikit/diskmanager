"""SMART core parser: safe access to smartctl JSON.

Provides read_smart(device) -> dict with raw data + normalized attributes.
Constraints: use smartctl -a -j only; no GUI dependencies.
"""

from __future__ import annotations

import configparser
import json
import logging
import shutil
import subprocess
from typing import Any, Dict, Optional

from .app_config import _CONFIG_PATH
from .privileged_helper import read_smart_via_helper

SMARTCTL_TIMEOUT = 12  # seconds
logger = logging.getLogger(__name__)
_DEVICE_TYPE_HINTS: Dict[str, Optional[str]] = {}

HELPER_MODE_DIRECT = "direct"
HELPER_MODE_FALLBACK = "fallback"
HELPER_MODE_PREFER = "prefer"
HELPER_MODE_ONLY = "helper_only"
HELPER_FATAL_ERRORS = {
    "pkexec_not_found",
    "helper_not_found",
    "helper_timeout",
    "helper_exec_failed",
    "helper_auth_denied",
    "helper_auth_cancelled",
}


def _scan_open_type_hints() -> Dict[str, str]:
    cmd = ["smartctl", "--scan-open", "-j"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        if proc.returncode != 0 or not proc.stdout:
            return {}
        data = json.loads(proc.stdout)
    except Exception:
        return {}

    hints: Dict[str, str] = {}
    for entry in data.get("devices", []):
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        dtype = entry.get("type")
        if isinstance(name, str) and isinstance(dtype, str):
            hints[name] = dtype
    return hints


def _candidate_device_types(device: str, *, allow_scan_open: bool = True) -> list[Optional[str]]:
    # None means smartctl auto-detect.
    candidates: list[Optional[str]] = [None]
    if device in _DEVICE_TYPE_HINTS:
        # Прошлый тип — первым, но не единственным: под тем же именем мог
        # оказаться другой диск (переподключили USB).
        candidates.insert(0, _DEVICE_TYPE_HINTS[device])
    elif allow_scan_open:
        hints = _scan_open_type_hints()
        hinted = hints.get(device)
        if hinted:
            candidates.insert(0, hinted)

    if device.startswith("/dev/nvme"):
        candidates.extend(["nvme"])
    elif device.startswith("/dev/sd"):
        # SAT/ATA fallback list for controllers that need explicit type.
        candidates.extend(["sat", "sat,12", "sat,16", "ata", "scsi"])

    # Keep order but remove duplicates.
    dedup: list[Optional[str]] = []
    seen = set()
    for c in candidates:
        if c in seen:
            continue
        seen.add(c)
        dedup.append(c)
    return dedup


def _has_useful_smart_payload(data: Dict[str, Any]) -> bool:
    if not isinstance(data, dict):
        return False
    if "nvme_smart_health_information_log" in data:
        return True
    table = data.get("ata_smart_attributes", {}).get("table")
    if isinstance(table, list) and len(table) > 0:
        return True
    # SCSI SMART support can be reported without ATA attributes.
    smart_support = data.get("smart_support", {})
    if isinstance(smart_support, dict) and smart_support.get("available") is True:
        return True
    # Прямое «диск отказывает» важнее ответа «SMART нет» от другого типа подключения.
    if (data.get("smart_status") or {}).get("passed") is False:
        return True
    # Treat a positive temperature as useful health telemetry.
    temp = data.get("temperature", {}).get("current")
    if isinstance(temp, (int, float)) and temp > 0:
        return True
    return False


def _smart_confirmed_absent(data: Optional[Dict[str, Any]]) -> bool:
    """smartctl опросил диск, и тот ответил, что SMART у него нет (не ошибка чтения)."""
    data = data or {}
    support = data.get("smart_support")
    if isinstance(support, dict):
        return support.get("available") is False
    # Дешёвые флешки на вопрос о SMART отвечают бессмыслицей. smartctl тогда выходит
    # сразу после имени и размера, до device_type (scsiprint.cpp: «some USB keys»).
    # При ошибке чтения не было бы размера, при неготовом диске — был бы device_type.
    messages = str((data.get("smartctl") or {}).get("messages") or "").lower()
    if "fail" in messages or "error" in messages:
        return False
    return ("scsi_product" in data and "device_type" not in data
            and bool((data.get("user_capacity") or {}).get("bytes")))


def _inject_probe_meta(data: Dict[str, Any], *, used_type: Optional[str], attempted: list[Optional[str]]) -> Dict[str, Any]:
    out = dict(data)
    out["_diskmanager_probe"] = {
        "used_device_type": used_type or "auto",
        "attempted_types": [t or "auto" for t in attempted],
        "useful_payload": _has_useful_smart_payload(data),
    }
    return out


def _detect_device_type(data: Dict[str, Any]) -> str:
    if "nvme_smart_health_information_log" in data or data.get("device", {}).get("type") == "nvme":
        return "NVMe"
    if "ata_smart_attributes" in data or data.get("device", {}).get("type") in {"sat", "scsi"}:
        return "SATA"
    return "Unknown"


def _parse_temperature(data: Dict[str, Any], device_type: str) -> Optional[float]:
    try:
        if device_type == "NVMe":
            temp = data.get("nvme_smart_health_information_log", {}).get("temperature")
            if isinstance(temp, dict):
                val = temp.get("current")
            else:
                val = temp
        else:
            val = data.get("temperature", {}).get("current")
        if val is None:
            return None
        # nvme часто в Кельвинах, нормализуем, если похоже на К
        if val and val > 200:
            val = val - 273
        # 0 и меньше — заглушка «датчика нет» (картридеры, SAT-мосты), а не замер.
        if val <= 0:
            return None
        return float(val)
    except Exception:
        return None


def _parse_temperature_sensors(data: Dict[str, Any]) -> Optional[Any]:
    sensors = data.get("nvme_smart_health_information_log", {}).get("temperature_sensors")
    return sensors if sensors is not None else None


def _parse_reallocated(data: Dict[str, Any]) -> Optional[int]:
    table = data.get("ata_smart_attributes", {}).get("table", [])
    for attr in table:
        if attr.get("name", "").lower().startswith("reallocated_sector"):
            raw = attr.get("raw")
            if isinstance(raw, dict) and "value" in raw:
                try:
                    return int(raw["value"])
                except Exception:
                    return None
    return None


def _parse_spin_up_time(data: Dict[str, Any]) -> Optional[int]:
    table = data.get("ata_smart_attributes", {}).get("table", [])
    for attr in table:
        name = attr.get("name", "").lower()
        if "spin_up_time" in name:
            raw = attr.get("raw")
            if isinstance(raw, dict) and "value" in raw:
                try:
                    return int(raw["value"])
                except Exception:
                    return None
    return None


def _parse_wear(data: Dict[str, Any], device_type: str) -> Optional[float]:
    if device_type == "NVMe":
        val = data.get("nvme_smart_health_information_log", {}).get("percentage_used")
        if val is not None:
            try:
                return float(val)
            except Exception:
                return None
    # SATA/HDD: иногда Percent_Lifetime_Remain
    table = data.get("ata_smart_attributes", {}).get("table", [])
    for attr in table:
        if attr.get("name", "").lower().startswith("percent_lifetime_remain"):
            raw = attr.get("raw")
            if isinstance(raw, dict) and "value" in raw:
                try:
                    return float(raw["value"])
                except Exception:
                    return None
    return None


def _parse_int(value: Any) -> Optional[int]:
    try:
        if value is None:
            return None
        return int(value)
    except Exception:
        return None


def _parse_attr_raw(attr: Dict[str, Any], *, prefer_composite_string: bool = False) -> Optional[int]:
    raw = attr.get("raw")
    if isinstance(raw, dict):
        raw_s = str(raw.get("string", "")).strip()
        if prefer_composite_string and raw_s:
            nums = []
            for token in raw_s.split():
                token_num = _parse_int(token)
                if token_num is not None:
                    nums.append(token_num)
            if nums:
                return sum(nums)
        parsed = _parse_int(raw.get("value"))
        if parsed is not None:
            return parsed
        # Some attributes (e.g. 188) may expose composite counters in raw.string.
        if raw_s:
            nums = []
            for token in raw_s.split():
                token_num = _parse_int(token)
                if token_num is not None:
                    nums.append(token_num)
            if nums:
                return sum(nums)
    return None


def _ata_attrs_by_id(data: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    table = data.get("ata_smart_attributes", {}).get("table", [])
    out: Dict[int, Dict[str, Any]] = {}
    if not isinstance(table, list):
        return out
    for attr in table:
        if not isinstance(attr, dict):
            continue
        attr_id = _parse_int(attr.get("id"))
        if attr_id is None:
            continue
        out[attr_id] = attr
    return out


def _parse_ata_attr_value(data: Dict[str, Any], attr_id: int) -> Optional[int]:
    attr = _ata_attrs_by_id(data).get(attr_id)
    if not isinstance(attr, dict):
        return None
    return _parse_attr_raw(attr, prefer_composite_string=(attr_id == 188))


def _parse_ata_failed_now_ids(data: Dict[str, Any],
                              attr_ids: list[int]) -> list[int]:
    """Атрибуты с when_failed=«now» — списком, для гейтинга по тренду."""
    ids: list[int] = []
    attrs = _ata_attrs_by_id(data)
    for attr_id in attr_ids:
        attr = attrs.get(attr_id)
        if not isinstance(attr, dict):
            continue
        when_failed = str(attr.get("when_failed", "")).strip().lower()
        if when_failed == "now":
            ids.append(attr_id)
    return ids


def _parse_ata_failed_now(data: Dict[str, Any], attr_ids: list[int]) -> bool:
    return bool(_parse_ata_failed_now_ids(data, attr_ids))


def _parse_smart_passed(data: Dict[str, Any]) -> Optional[bool]:
    status = data.get("smart_status")
    if isinstance(status, dict):
        passed = status.get("passed")
        if isinstance(passed, bool):
            return passed
    return None


def _normalize_helper_mode(mode: str, helper_enabled: bool) -> str:
    raw = (mode or "").strip().lower().replace("-", "_")
    aliases = {
        "direct": HELPER_MODE_DIRECT,
        "off": HELPER_MODE_DIRECT,
        "disabled": HELPER_MODE_DIRECT,
        "fallback": HELPER_MODE_FALLBACK,
        "auto": HELPER_MODE_PREFER,
        "prefer": HELPER_MODE_PREFER,
        "prefer_helper": HELPER_MODE_PREFER,
        "helper_prefer": HELPER_MODE_PREFER,
        "only": HELPER_MODE_ONLY,
        "helper_only": HELPER_MODE_ONLY,
    }
    mapped = aliases.get(raw, HELPER_MODE_FALLBACK)
    if not helper_enabled and mapped != HELPER_MODE_ONLY:
        return HELPER_MODE_DIRECT
    return mapped


def _permission_config() -> tuple[str, Optional[str]]:
    cfg = configparser.ConfigParser()
    cfg.read(_CONFIG_PATH)
    enabled = cfg.getboolean("permissions", "helper_fallback_enabled", fallback=False)
    mode = cfg.get("permissions", "helper_mode", fallback="fallback")
    helper_path = cfg.get("permissions", "helper_path", fallback="").strip() or None
    return _normalize_helper_mode(mode, enabled), helper_path


def should_use_helper_first(device: str) -> bool:
    """True when current config requires helper as primary SMART path."""
    mode, _ = _permission_config()
    if mode == HELPER_MODE_ONLY:
        return True
    if mode == HELPER_MODE_PREFER and device.startswith("/dev/sd"):
        # SATA/SCSI paths usually require root SG_IO on desktop distros.
        return True
    return False


def _text_has_permission_error(text: str) -> bool:
    s = (text or "").lower()
    markers = (
        "permission denied",
        "operation not permitted",
        "insufficient permissions",
        "you must specify",
        "smartctl open device",
    )
    return any(m in s for m in markers)


def _json_has_permission_error(data: Dict[str, Any]) -> bool:
    try:
        messages = data.get("smartctl", {}).get("messages", [])
        for msg in messages:
            text = msg.get("string", "") if isinstance(msg, dict) else str(msg)
            if _text_has_permission_error(text):
                return True
    except Exception:
        return False
    return False


def read_smart(device: str, timeout: int = SMARTCTL_TIMEOUT, *, logger_in: Optional[logging.Logger] = None) -> Dict[str, Any]:
    """Чтение SMART: возвращает raw JSON (dict) на успех, иначе словарь ошибки.

    Успех: <dict> из smartctl -a -j
    Ошибка: {"error": <code>, ... , "raw": None}
    """

    log = logger_in or logger

    if not device:
        return {"error": "device_not_specified", "raw": None}

    helper_mode, helper_path = _permission_config()
    if helper_mode != HELPER_MODE_ONLY and not shutil.which("smartctl"):
        log.error("smartctl not found")
        return {"error": "smartctl_not_found", "device": device, "raw": None}

    def _try_helper(reason: str, device_type: Optional[str]) -> Optional[Dict[str, Any]]:
        if helper_mode == HELPER_MODE_DIRECT:
            return None
        log.warning("Trying pkexec helper (%s, type=%s)", reason, device_type or "auto")
        via = read_smart_via_helper(
            device,
            timeout,
            device_type=device_type,
            helper_path=helper_path,
            logger_in=log,
        )
        if isinstance(via, dict):
            return via
        return {"error": "helper_invalid_payload", "device": device}

    attempted_types: list[Optional[str]] = []
    last_json: Optional[Dict[str, Any]] = None
    last_error: Optional[Dict[str, Any]] = None
    candidate_types = _candidate_device_types(device, allow_scan_open=(helper_mode != HELPER_MODE_ONLY))

    def _record_attempt(dev_type: Optional[str]) -> None:
        if dev_type not in attempted_types:
            attempted_types.append(dev_type)

    def _consume_helper_result(payload: Dict[str, Any], dev_type: Optional[str]) -> Optional[Dict[str, Any]]:
        nonlocal last_json, last_error
        if "error" not in payload:
            if _has_useful_smart_payload(payload):
                _DEVICE_TYPE_HINTS[device] = dev_type
                return _inject_probe_meta(payload, used_type=dev_type, attempted=attempted_types)
            if not _smart_confirmed_absent(last_json):
                last_json = payload
            return None
        last_error = payload
        return None

    if should_use_helper_first(device):
        for dev_type in candidate_types:
            _record_attempt(dev_type)
            helper_result = _try_helper(f"helper-primary mode ({helper_mode})", dev_type)
            if not isinstance(helper_result, dict):
                continue
            resolved = _consume_helper_result(helper_result, dev_type)
            if isinstance(resolved, dict):
                return resolved
            if helper_result.get("error") in HELPER_FATAL_ERRORS:
                break

        if helper_mode == HELPER_MODE_ONLY:
            if last_json is not None:
                if not _has_useful_smart_payload(last_json):
                    probe = _inject_probe_meta(last_json, used_type=None, attempted=attempted_types)
                    probe["smart_support_unavailable"] = True
                    return probe
                return _inject_probe_meta(last_json, used_type=None, attempted=attempted_types)
            return last_error or {"error": "helper_unavailable", "device": device, "raw": None}

    for dev_type in candidate_types:
        _record_attempt(dev_type)
        cmd = ["smartctl", "-a", "-j"]
        if dev_type:
            cmd.extend(["-d", dev_type])
        cmd.append(device)

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return {"error": "timeout", "device": device, "timeout": timeout, "raw": None}
        except Exception as exc:
            return {"error": "execution_failed", "device": device, "details": str(exc), "raw": None}

        if proc.returncode not in (0, 2):
            log.warning(
                "smartctl returned non-zero",
                extra={"device": device, "code": proc.returncode, "stderr": proc.stderr, "type": dev_type or "auto"},
            )
            helper_result = None
            if helper_mode in {HELPER_MODE_FALLBACK, HELPER_MODE_PREFER}:
                helper_result = _try_helper(f"non-zero exit {proc.returncode}", dev_type)
            if isinstance(helper_result, dict):
                resolved = _consume_helper_result(helper_result, dev_type)
                if isinstance(resolved, dict):
                    return resolved
            if _text_has_permission_error(proc.stderr):
                via_helper = None
                if helper_mode in {HELPER_MODE_FALLBACK, HELPER_MODE_PREFER}:
                    via_helper = _try_helper("permission error in stderr", dev_type)
                if isinstance(via_helper, dict):
                    resolved = _consume_helper_result(via_helper, dev_type)
                    if isinstance(resolved, dict):
                        return resolved

        try:
            data = json.loads(proc.stdout)
        except Exception as exc:
            log.error("smartctl JSON parse failed", exc_info=exc)
            helper_result = None
            if helper_mode in {HELPER_MODE_FALLBACK, HELPER_MODE_PREFER}:
                helper_result = _try_helper("JSON parse failed", dev_type)
            if isinstance(helper_result, dict):
                resolved = _consume_helper_result(helper_result, dev_type)
                if isinstance(resolved, dict):
                    return resolved
                if "error" not in helper_result:
                    continue
                return helper_result
            if _text_has_permission_error(proc.stderr):
                via_helper = None
                if helper_mode in {HELPER_MODE_FALLBACK, HELPER_MODE_PREFER}:
                    via_helper = _try_helper("permission error after JSON parse failure", dev_type)
                if isinstance(via_helper, dict):
                    resolved = _consume_helper_result(via_helper, dev_type)
                    if isinstance(resolved, dict):
                        return resolved
                    if "error" not in via_helper:
                        continue
                    return via_helper
            continue

        if _json_has_permission_error(data):
            via_helper = None
            if helper_mode in {HELPER_MODE_FALLBACK, HELPER_MODE_PREFER}:
                via_helper = _try_helper("permission message in SMART JSON", dev_type)
            if isinstance(via_helper, dict):
                resolved = _consume_helper_result(via_helper, dev_type)
                if isinstance(resolved, dict):
                    return resolved
                if "error" not in via_helper:
                    continue    # ответ helper'а не затирать отказом в доступе

        # Ясный ответ «SMART нет» не затирать отказом следующего типа подключения
        if not _smart_confirmed_absent(last_json):
            last_json = data
        if _has_useful_smart_payload(data):
            _DEVICE_TYPE_HINTS[device] = dev_type
            return _inject_probe_meta(data, used_type=dev_type, attempted=attempted_types)

    if last_json is not None:
        # Return best-effort payload with probe metadata; caller can show "SMART unavailable".
        if not _has_useful_smart_payload(last_json):
            probe = _inject_probe_meta(last_json, used_type=None, attempted=attempted_types)
            probe["smart_support_unavailable"] = True
            return probe
        return _inject_probe_meta(last_json, used_type=None, attempted=attempted_types)

    return last_error or {"error": "no_smart_data", "device": device, "raw": None}


def _parse_nvme_health(data: Dict[str, Any]) -> Dict[str, Optional[int]]:
    """Media errors / available spare (+threshold) из NVMe health log."""
    log = data.get("nvme_smart_health_information_log", {})
    out: Dict[str, Optional[int]] = {
        "nvme_media_errors": None, "nvme_available_spare": None, "nvme_spare_threshold": None,
    }
    if not isinstance(log, dict):
        return out
    out["nvme_media_errors"] = _parse_int(log.get("media_errors"))
    out["nvme_available_spare"] = _parse_int(log.get("available_spare"))
    out["nvme_spare_threshold"] = _parse_int(log.get("available_spare_threshold"))
    return out


def _parse_selftest_failed(data: Dict[str, Any]) -> Optional[bool]:
    """True, если САМЫЙ СВЕЖИЙ ATA self-test завершился сбоем чтения/механики.

    Статус-байт: старший ниббл — код (3..8 = сбой; 0 ок; 1/2 прерван; 15 идёт).
    None — журнала нет. Прерванные тесты сбоем не считаются.
    """
    table = data.get("ata_smart_self_test_log", {}).get("standard", {}).get("table")
    if not isinstance(table, list) or not table:
        return None
    entries = [e for e in table if isinstance(e, dict)]
    if not entries:
        return None
    latest = max(entries, key=lambda e: _parse_int(e.get("lifetime_hours")) or -1)
    status = latest.get("status", {})
    if not isinstance(status, dict):
        return None
    value = _parse_int(status.get("value"))
    if value is not None:
        return 3 <= (value >> 4) <= 8
    text = str(status.get("string", "")).lower()
    return "fail" in text or "error" in text


def _parse_ata_error_recent(data: Dict[str, Any], poh: Optional[int], window_h: int = 24) -> Optional[bool]:
    """True, если в ATA error log есть запись не старше window_h часов наработки."""
    log = data.get("ata_smart_error_log", {})
    if not isinstance(log, dict) or poh is None:
        return None
    hours = []
    for section in ("summary", "extended"):
        tbl = log.get(section, {})
        if isinstance(tbl, dict):
            for e in tbl.get("table", []) or []:
                h = _parse_int(e.get("lifetime_hours")) if isinstance(e, dict) else None
                if h is not None:
                    hours.append(h)
    if not hours:
        return False if log else None
    return max(hours) >= poh - window_h


def extract_ata_error_log(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Журнал ошибок самого диска: {"count": всего ошибок за жизнь, "entries": [...]}.

    Каждая запись — час наработки диска (lifetime_hours), когда ошибка случилась;
    по нему видно, была ли она до начала наблюдения. None — журнала в ответе нет.
    """
    log = raw.get("ata_smart_error_log") if isinstance(raw, dict) else None
    if not isinstance(log, dict):
        return None
    entries: list = []
    seen: set = set()
    count = None
    for section in ("extended", "summary"):
        tbl = log.get(section)
        if not isinstance(tbl, dict):
            continue
        if count is None:
            count = _parse_int(tbl.get("count"))
        for e in tbl.get("table") or []:
            if not isinstance(e, dict):
                continue
            hours = _parse_int(e.get("lifetime_hours"))
            if hours is None:
                continue
            num = _parse_int(e.get("error_number"))
            if (num, hours) in seen:
                continue
            seen.add((num, hours))
            status = e.get("completion_status")
            text = e.get("error_description") or (
                status.get("string") if isinstance(status, dict) else "")
            entries.append({"error_number": num, "lifetime_hours": hours,
                            "description": str(text or "")[:200]})
    return {"count": count, "entries": entries}


def extract_ata_selftest_log(raw: Dict[str, Any]) -> list:
    """Журнал самотестов диска: [{"lifetime_hours", "kind", "passed", "text", "num"}].

    kind: short/long/conveyance/selective/other. Даты в журнале нет — только час
    наработки диска; дату считает хранилище.
    """
    log = raw.get("ata_smart_self_test_log") if isinstance(raw, dict) else None
    if not isinstance(log, dict):
        return []
    std = log.get("standard")
    table = std.get("table") if isinstance(std, dict) else None
    out: list = []
    for e in table or []:
        if not isinstance(e, dict):
            continue
        hours = _parse_int(e.get("lifetime_hours"))
        if hours is None:
            continue
        t = e.get("type")
        tstr = str(t.get("string", "") if isinstance(t, dict) else t or "").lower()
        kind = next((k for k in ("short", "extended", "conveyance", "selective")
                     if k in tstr), "other")
        kind = "long" if kind == "extended" else kind
        st = e.get("status")
        passed = st.get("passed") if isinstance(st, dict) else None
        out.append({"lifetime_hours": hours, "kind": kind,
                    "passed": passed if isinstance(passed, bool) else None,
                    "text": str(st.get("string", "") if isinstance(st, dict) else "")[:120],
                    "num": _parse_int(e.get("num"))})
    return out


def _parse_poh(data: Dict[str, Any]) -> Optional[int]:
    v = _parse_ata_attr_value(data, 9)
    if v is not None:
        return v
    pot = data.get("power_on_time", {})
    return _parse_int(pot.get("hours")) if isinstance(pot, dict) else None


def normalize_smart(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Постпроцессинг: вычисляет тип диска и нормализованные атрибуты."""
    if not isinstance(raw, dict):
        return {"error": "invalid_raw", "normalized": {}, "raw": raw}

    device_type = _detect_device_type(raw)

    critical_warning = None
    if device_type == "NVMe":
        cw = raw.get("nvme_smart_health_information_log", {}).get("critical_warning")
        critical_warning = cw

    normalized = {
        "device_type": device_type,
        "smart_passed": _parse_smart_passed(raw),
        "temperature_c": _parse_temperature(raw, device_type),
        "reallocated_sectors": _parse_reallocated(raw),
        "wear_percentage": _parse_wear(raw, device_type),
        "critical_warning": critical_warning,
        "temperature_sensors": _parse_temperature_sensors(raw),
        "spin_up_time": _parse_spin_up_time(raw) if device_type != "NVMe" else None,
        "reallocation_events": _parse_ata_attr_value(raw, 196),
        "end_to_end_errors": _parse_ata_attr_value(raw, 184),
        "reported_uncorrectable": _parse_ata_attr_value(raw, 187),
        "command_timeouts": _parse_ata_attr_value(raw, 188),
        "current_pending_sectors": _parse_ata_attr_value(raw, 197),
        "offline_uncorrectable": _parse_ata_attr_value(raw, 198),
        "udma_crc_errors": _parse_ata_attr_value(raw, 199),
        # 199 (CRC) намеренно не здесь: кабель/порт, не отказ носителя
        "critical_attr_failed_now": _parse_ata_failed_now(raw, [5, 184, 187, 188, 196, 197, 198]),
        # какие именно атрибуты флагнуты when_failed=now — для гейтинга
        # стабильных накопительных счётчиков в smart_thresholds
        "failed_attr_ids": _parse_ata_failed_now_ids(raw, [5, 184, 187, 188, 196, 197, 198]),
        "selftest_failed": _parse_selftest_failed(raw),
        "ata_error_recent": _parse_ata_error_recent(raw, _parse_poh(raw)),
    }
    if device_type == "NVMe":
        normalized.update(_parse_nvme_health(raw))
    # Накопительные счётчики: флаг тренда — тревога только при росте
    # (см. core/crc_trend.py и _COUNTER_FLAG в smart_thresholds.py).
    serial = str(raw.get("serial_number", "")).strip()
    if serial:
        from core.crc_trend import is_counter_growing
        for key, counter, flag in (
            ("udma_crc_errors", "crc", "udma_crc_growing"),
            ("end_to_end_errors", "e2e", "e2e_growing"),
            ("reported_uncorrectable", "uncorrectable", "uncorrectable_growing"),
            ("command_timeouts", "timeouts", "timeouts_growing"),
            ("offline_uncorrectable", "offline_uncorr", "offline_uncorr_growing"),
            ("reallocation_events", "realloc_events", "realloc_events_growing"),
            ("reallocated_sectors", "realloc", "realloc_growing"),
            ("nvme_media_errors", "nvme_media", "nvme_media_growing"),
        ):
            val = normalized.get(key)
            if val is not None:
                normalized[flag] = is_counter_growing(serial, counter, val)

    return {
        "device_type": device_type,
        "normalized": normalized,
        "raw": raw,
    }
