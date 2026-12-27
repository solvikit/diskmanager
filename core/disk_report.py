"""Разделы полного отчёта о диске: паспорт, показатели, журнал ошибок, SMART.

Паспорт снимается в момент проверки (``passport``) и хранится в metrics, чтобы
отчёт за прошлую дату показывал диск таким, каким он был тогда.
"""
from __future__ import annotations

from core.i18n import N_, _
from core.smart_thresholds import SmartThresholds

_NVME = 1000  # псевдо-атрибуты NVMe из device_state_store: 1001..1014


ERROR_COUNT_KEY = "passport.error_count"


def passport(snap) -> dict:
    """Снимок диска для отчёта. Серийный номер не кладём — он есть в записи."""
    if snap is None:
        return {}
    log = getattr(snap, "error_log", None)
    log = log if isinstance(log, dict) else {}
    hours = [e["lifetime_hours"] for e in log.get("entries") or []]
    return {
        "model": getattr(snap, "model", ""),
        "firmware": getattr(snap, "firmware", ""),
        "capacity_bytes": getattr(snap, "capacity_bytes", 0),
        "device_type": getattr(snap, "device_type", ""),
        "transport": getattr(snap, "transport", ""),
        "temperature_c": getattr(snap, "temperature_c", None),
        "power_on_hours": getattr(snap, "power_on_hours", None),
        "error_count": log.get("count"),
        "growing": getattr(snap, "counter_growth", None) or {},
        "error_hours": sorted(hours, reverse=True)[:5],
        "attributes": [[a.attr_id, a.name, a.value, a.worst, a.threshold,
                        a.raw, bool(a.failed)]
                       for a in getattr(snap, "smart_attributes", None) or []],
    }


def _age(hours: int) -> str:
    days = int(hours) // 24
    if days >= 365:
        return _("{h} ч (около {n} лет работы)").format(
            h=hours, n=f"{days / 365:.1f}")
    return _("{h} ч (около {n} суток работы)").format(h=hours, n=days)


def _passport_lines(p: dict, line, fmt_bytes, row: dict) -> list:
    out = []
    size = p.get("capacity_bytes") or row.get("size_bytes")
    for label, value in (
            (_("Модель"), p.get("model") or row.get("model")),
            (_("Серийный номер"), row.get("serial")),
            (_("Прошивка"), p.get("firmware")),
            (_("Объём"), fmt_bytes(size) if size else ""),
            (_("Тип"), p.get("device_type")),
            (_("Подключение"), p.get("transport")),
            (_("Наработка"), _age(p["power_on_hours"])
             if p.get("power_on_hours") is not None else "")):
        if value:
            out.append(line(label=label, value=str(value), state="info"))
    return out


# id атрибута -> показатель SmartThresholds и флаг его роста
_ATA_METRIC = {
    5: ("reallocated_sectors", "realloc_growing"),
    184: ("end_to_end_errors", "e2e_growing"),
    187: ("reported_uncorrectable", "uncorrectable_growing"),
    188: ("command_timeouts", "timeouts_growing"),
    197: ("current_pending_sectors", ""),
    198: ("offline_uncorrectable", "offline_uncorr_growing"),
    199: ("udma_crc_errors", "udma_crc_growing"),
}
_NVME_METRIC = {1: ("critical_warning", ""), 3: ("wear_percentage", ""),
                11: ("nvme_media_errors", "nvme_media_growing")}
_COLOR_STATE = {"red": "fail", "yellow": "warn"}

# id атрибута -> (название, что значит, есть ли норма: 1 — ноль, "wear" — износ)
_ATA_KEY = (
    (5, N_("Переназначенные сектора"),
     N_("Повреждённые места, которые диск заменил запасными."), 1),
    (197, N_("Сектора под подозрением"),
     N_("Места, которые диск не смог прочитать и ещё не заменил."), 1),
    (198, N_("Неисправимые сектора"),
     N_("Места, данные из которых восстановить не удалось."), 1),
    (187, N_("Ошибки, которые диск не смог исправить"), "", 1),
    (184, N_("Ошибки передачи данных внутри диска"), "", 1),
    (199, N_("Ошибки передачи по кабелю"),
     N_("Обычно виноват кабель или разъём, а не сам диск."), 1),
    (188, N_("Команды, не выполненные вовремя"), "", 1),
    (12, N_("Включений питания"), "", None),
)
_NVME_KEY = (
    (1, N_("Критические предупреждения диска"), "", 1),
    (11, N_("Ошибки памяти диска"), "", 1),
    (3, N_("Израсходованный ресурс записи, %"), "", "wear"),
    (2, N_("Запас резервных блоков, %"), "", None),
    (8, N_("Включений питания"), "", None),
    (10, N_("Выключений без подготовки"), "", None),
)


def _count_state(rules, metric: str, flag: str, raw: int, growing: dict,
                 device_type: str) -> str:
    """Цвет одного показателя по тем же правилам, что у общего статуса диска."""
    norm = {"device_type": device_type, metric: raw}
    if flag and flag in growing:
        norm[flag] = growing[flag]
    state = _COLOR_STATE.get(rules.get_overall_status(norm))
    if state:
        return state
    if not raw:
        return "ok"
    if metric == "wear_percentage":
        return "ok"
    # старые повреждения, которые не растут, — просто факт, не тревога
    return "warn" if growing.get(flag) else "info"


def _timeouts(raw: int, model: str) -> int:
    """188: Seagate пакует в raw три счётчика, общий — младший."""
    from core.prognosis_engine import _is_seagate
    return raw & 0xFFFF if _is_seagate(model) else raw


def _indicator_lines(p: dict, line) -> list:
    rules = SmartThresholds()
    attrs = {a[0]: a for a in p.get("attributes") or []}
    nvme = any(i > _NVME for i in attrs)
    kind = "NVMe" if nvme else "SATA" if attrs else "Unknown"
    metrics = _NVME_METRIC if nvme else _ATA_METRIC
    out = []
    t = p.get("temperature_c")
    if t is not None:
        warn, crit = rules._temp_thresholds_for(kind)
        out.append(line(
            label=_("Температура"), value=f"{t:g} °C",
            norm=_("норма: ниже {n} °C").format(n=f"{warn:g}"),
            state="fail" if t >= crit else "warn" if t >= warn else "ok"))
    for attr_id, label, hint, warn_at in (_NVME_KEY if nvme else _ATA_KEY):
        a = attrs.get(attr_id + _NVME if nvme else attr_id)
        if a is None:
            continue
        raw = a[5]
        if attr_id == 188 and not nvme:
            raw = _timeouts(raw, p.get("model") or "")
        state = "info" if warn_at is None else _count_state(
            rules, *metrics[attr_id], raw, p.get("growing") or {}, kind)
        norm = "" if warn_at is None else (
            _("норма: 0") if warn_at == 1
            else _("норма: меньше {n}").format(n=f"{rules._wear_thresholds_for(kind)[0]:g}"))
        if nvme and attr_id == 2 and a[4]:
            state = _COLOR_STATE.get(rules.get_overall_status({
                "device_type": kind, "nvme_available_spare": raw,
                "nvme_spare_threshold": a[4]}), "ok")
            norm = _("норма: выше {n}").format(n=a[4])
        if a[6]:  # диск сам считает атрибут вышедшим за порог
            state = "fail"
        out.append(line(label=_(label), value=str(raw), norm=norm,
                        state=state, hint=_(hint) if hint else ""))
    if nvme:
        for attr_id, label in ((1005, N_("Всего записано на диск")),
                               (1004, N_("Всего прочитано с диска"))):
            if attr_id in attrs:  # единица NVMe — 512 000 байт
                out.append(line(label=_(label), state="info",
                                value=f"{attrs[attr_id][5] * 512000 / 1e12:.1f} TB"))
    return out


def _error_lines(p: dict, line) -> list:
    count, hours = p.get("error_count"), p.get("error_hours") or []
    if count is None:
        return []
    out = [line(label=_("Записей об ошибках за всю жизнь диска"),
                value=str(count), state="warn" if count else "ok",
                key=ERROR_COUNT_KEY)]
    poh = p.get("power_on_hours")
    grouped: dict = {}
    for h in hours:                     # у одной ошибки час один и тот же —
        grouped[h] = grouped.get(h, 0) + 1   # строки-дубли группируем
    for h, n in grouped.items():
        ago = ("" if poh is None or h > poh else
               _("{n} ч работы назад").format(n=poh - h))
        if n > 1:
            ago = _("ошибок: {n} · {ago}").format(n=n, ago=ago) if ago else str(n)
        out.append(line(label=_("Ошибка на {h}-м часу работы").format(h=h),
                        value=ago or "—", state="info"))
    return out


def _traffic_unit(name: str) -> int:
    """Множитель raw→байты для 241/242: единицы зашиты в имя атрибута
    (smartmontools: Total_LBAs_* = 512 байт, Host_*_32MiB, Lifetime_*_GiB).
    Неизвестная единица → 0 (сырец без конвертации)."""
    n = name.lower()
    if "32mib" in n:
        return 32 * 1024 * 1024
    if "gib" in n:
        return 1024 * 1024 * 1024
    if "lba" in n:
        return 512
    if "gb" in n:
        return 1000 * 1000 * 1000
    return 0


# Составные raw: у многих вендоров в raw упаковано несколько значений —
# для таблицы «Все показатели SMART» показываем понятную часть + hex-сырец.
def _smart_raw(attr_id: int, name: str, raw, fmt_bytes, model: str) -> str:
    try:
        raw = int(raw)
    except (TypeError, ValueError):
        return str(raw)
    # у части дисков под этими id другой счётчик (190 — SATA_Error_Ct)
    if attr_id in (190, 194) and "temp" in name.lower() \
            and "x10" not in name.lower():     # младший байт — текущая
        t = raw & 0xFF
        return _("{t} °C (raw 0x{h:X})").format(t=t, h=raw) if raw > 0xFF \
            else _("{t} °C").format(t=t)
    if attr_id == 188 and "timeout" in name.lower():
        v = _timeouts(raw, model)
        return _("{v} (raw 0x{h:X})").format(v=v, h=raw) if v != raw \
            else str(v)
    if attr_id in (241, 242):          # суммарный трафик: единицы — в имени
        mult = _traffic_unit(name)
        return _("{b} (raw {n})").format(b=fmt_bytes(raw * mult), n=raw) \
            if mult else str(raw)
    if raw > 0xFFFFFFFF:               # прочие упакованные поля — честный hex
        return "0x{h:X}".format(h=raw)
    return str(raw)


def _smart_lines(p: dict, line, fmt_bytes) -> list:
    out = []
    for i, name, v, w, t, raw, failed in p.get("attributes") or []:
        if i >= _NVME:
            continue
        norm = _("сейчас {v}, худшее {w}").format(v=v, w=w)
        if t:                          # порог 0 — «нет порога», не пугаем читателя
            norm += _(", порог {t}").format(t=t)
        out.append(line(label=f"{i} · {name}",
                        value=_smart_raw(i, name, raw, fmt_bytes,
                                         p.get("model") or ""),
                        norm=norm, state="fail" if failed else "info"))
    return out


def sections(p: dict, line, section, fmt_bytes, row: dict) -> tuple:
    """(разделы до результатов проверок, разделы после них)."""
    p = p if isinstance(p, dict) else {}  # старые записи: паспорт из строки

    def make(title, lines):
        states = [ln.state for ln in lines]
        state = ("fail" if "fail" in states else
                 "warn" if "warn" in states else "info")
        return [section(title=title, state=state, lines=lines)] if lines else []

    passport_part = make(_("Паспорт диска"),
                         _passport_lines(p, line, fmt_bytes, row))
    for part in passport_part:
        part.header = True
    head = (passport_part
            + make(_("Здоровье диска"), _indicator_lines(p, line))
            + make(_("Журнал ошибок самого диска"), _error_lines(p, line)))
    return head, make(_("Все показатели SMART"),
                      _smart_lines(p, line, fmt_bytes))
