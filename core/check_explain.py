"""core/check_explain.py — расшифровка строки истории проверок (задача R2).

Один модуль превращает запись из ``device_checks`` (как её возвращает
``HistoryStore.checks()``) в понятный отчёт: вердикт, заголовок для списка,
«что это значит», «что делать» и секции с показателями. Тексты пишутся
один раз и используются экраном, HTML/PDF, JSON, текстом и позже CLI/MCP.

Виды без собственного расшифровщика проходят через ``_explain_generic`` —
показатели выводятся как записаны, вердикт выводится из ``result``.
Никакого Qt — чистый core-модуль.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Optional

from core import disk_report, surface_places
from core.check_kinds import kind_title
# то же разворачивание вложенных metrics в плоские ключи «a.b», что и в
# diff_latest — ключи MetricLine.key совпадают с ключами сравнения.
from core.check_recorder import _flat
from core.i18n import N_, _


# ---------------------------------------------------------------------------
# Модель отчёта
# ---------------------------------------------------------------------------

@dataclass
class MetricLine:
    label: str            # «Нечитаемых секторов»
    value: str            # «0»
    norm: str = ""        # «норма: 0»
    state: str = "ok"     # ok | warn | fail | info
    hint: str = ""        # что это такое, для ⓘ
    key: str = ""         # ключ из metrics — для сравнения
    worse_if: str = ""    # "up" | "down" | "" — направление «хуже»


@dataclass
class Section:
    title: str
    state: str
    lines: list = field(default_factory=list)
    header: bool = False  # паспорт диска: в файле отчёта стоит в шапке


@dataclass
class Explained:
    kind_title: str       # «Полная проверка»
    verdict: str          # ok | attention | problem | incomplete | info
    verdict_title: str    # «Есть замечания»
    headline: str         # одна фраза для списка
    meaning: str          # «Что это значит»
    advice: str           # «Что делать»
    sections: list = field(default_factory=list)
    estimated_date: bool = False
    # исходные metrics записи — нужны compare() (Explained приходит без row)
    metrics: dict = field(default_factory=dict, repr=False)


# ---------------------------------------------------------------------------
# Общие таблицы и помощники
# ---------------------------------------------------------------------------

# result из device_checks -> вердикт расшифровки
_RESULT_VERDICT = {
    "passed": "ok",
    "failed": "problem",
    "aborted": "incomplete",
    "partial": "attention",
    "warning": "attention",
    "info": "info",
}

_VERDICT_TITLES = {
    "ok": N_("Диск в порядке"),
    "attention": N_("Есть замечания"),
    "problem": N_("Скопируйте важные данные"),
    "incomplete": N_("Проверка не закончена"),
    "info": N_("Измерение"),
}

# показатели, по которым рост числа означает «стало хуже»
_WORSE_UP = {"bad_sectors", "slow_blocks", "bad_blocks", "read_errors",
             "latency_us", "bad_sector_bytes", "lost_sectors", "errors", "bad", "slow",
             "min_ms", "avg_ms", "p50_ms", "p95_ms", "max_ms", "remapped",
             "skipped", "failed", "await_ms", "entries", "crc_errors",
             "e2e_errors", "kernel_events", "uncorrected_errors",
             "updates_available", "critical_updates", "hpa_enabled",
             "sec_enabled", "sec_locked", "sec_frozen", "sec_expired",
             "dips_count", "access_ms"}

_STATE_ORDER = {"info": 0, "ok": 1, "warn": 2, "fail": 3}

# статус шага полной проверки (OK/WARN/FAIL/ERROR по FULL_CHECK_PLAN 5.2) -> state
_STEP_STATE = {"OK": "ok", "WARN": "warn", "FAIL": "fail", "ERROR": "fail",
               "SKIPPED": "info", "PENDING": "info", "RUNNING": "info"}

# ключи шагов полной проверки, которых нет в справочнике видов, и алиасы
_STEP_ALIASES = {"surface": "surface_scan"}
_STEP_TITLES = {"smart": N_("Состояние диска"),
                "kernel_log": N_("Журнал системы"),
                "prognosis": N_("Прогноз")}


def _num(v) -> Optional[float]:
    """Число из metrics; строки и None -> None (None допустим, см. exit_code)."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _num_text(v) -> str:
    """Число без лишних нулей: 150.0 -> «150», 1.5 -> «1.5»."""
    try:
        f = float(v)
        return str(int(f)) if f.is_integer() else f"{f:g}"
    except (TypeError, ValueError):
        return str(v)


def _fmt_bytes(v) -> str:
    """Байты в понятных единицах (в core готовой функции нет)."""
    n = _num(v)
    if n is None:
        return str(v) if isinstance(v, str) else "—"
    for limit, unit, fmt in ((1e12, _("ТБ"), "{:.2f}"), (1e9, _("ГБ"), "{:.2f}"),
                             (1e6, _("МБ"), "{:.1f}"), (1e3, _("КБ"), "{:.0f}")):
        if abs(n) >= limit:
            return fmt.format(n / limit) + " " + unit
    return str(int(n)) + " " + _("Б")


def _fmt_duration(sec) -> str:
    n = _num(sec)
    if n is None:
        return "—"
    n = int(n)
    m, s = divmod(n, 60)
    h, m = divmod(m, 60)
    if h:
        return _("{h} ч {m} мин").format(h=h, m=m)
    if m:
        return _("{m} мин {s} с").format(m=m, s=s)
    return _("{s} с").format(s=s)


def _worse_if(key: str) -> str:
    """Направление «хуже» для числового показателя."""
    leaf = key.rsplit(".", 1)[-1]
    if leaf in _WORSE_UP:
        return "up"
    if leaf == "ok_sectors" or leaf.endswith("_mbps") or leaf.endswith("_iops"):
        return "down"
    return ""


def _worst(*states: str) -> str:
    return max(states, key=lambda s: _STATE_ORDER.get(s, 0), default="info")


def _broken(metrics: dict, *keys: str) -> bool:
    """Ключ присутствует, не None, но не число — запись не читается."""
    return any(k in metrics and metrics[k] is not None
               and _num(metrics[k]) is None for k in keys)


def _verdict_title(verdict: str, ok_title: str = "") -> str:
    if verdict == "ok" and ok_title:
        return ok_title
    return _(_VERDICT_TITLES.get(verdict, verdict))


def _mk(row: dict, verdict: str, headline: str, meaning: str, advice: str,
        sections: list, ok_title: str = "") -> Explained:
    kind = str(row.get("kind") or "")
    return Explained(kind_title=kind_title(kind), verdict=verdict,
                     verdict_title=_verdict_title(verdict, ok_title),
                     headline=headline, meaning=meaning, advice=advice,
                     sections=sections)


def _broken_explained(row: dict, metrics: dict) -> Explained:
    """Показатели записи не читаются — честное «info» вместо неверного вывода."""
    return _mk(row, "info", _("Показатели записи не читаются"),
               _("Числа в записи проверки не читаются — возможно, "
                 "запись повреждена или неполная."),
               _("Повторите проверку, если нужен актуальный результат."),
               [_generic_section(metrics)])


def _empty_explained(row: dict) -> Explained:
    return _mk(row, "info", _("Показатели не записаны"),
               _("В записи проверки нет показателей — по ней нельзя "
                 "сделать вывод о состоянии диска."),
               _("Повторите проверку, если нужен актуальный результат."),
               [])


def _generic_section(metrics: dict) -> Section:
    """Показатели как записаны: числа — с ключами для сравнения."""
    lines = []
    for k, v in (metrics or {}).items():
        n = _num(v)
        if n is not None:
            lines.append(MetricLine(label=str(k), value=_num_text(n),
                                    state="info", key=str(k),
                                    worse_if=_worse_if(str(k))))
        elif isinstance(v, str) and v and len(v) <= 120:
            lines.append(MetricLine(label=str(k), value=v, state="info"))
    return Section(title=_("Показатели"), state="info", lines=lines)


# ---------------------------------------------------------------------------
# Расшифровщики по видам
# ---------------------------------------------------------------------------

def _explain_surface_scan(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "bad_sectors", "slow_blocks", "total_blocks"):
        return _broken_explained(row, metrics)
    bad = int(_num(metrics.get("bad_sectors")) or 0)
    slow = int(_num(metrics.get("slow_blocks")) or 0)
    total = _num(metrics.get("total_blocks"))

    # порог «медленного» участка — тот же, что у classify()/панели (>=150 мс)
    from core.surface_scan import BUCKET_BOUNDS_MS
    slow_ms = int(BUCKET_BOUNDS_MS[3])

    lines = [
        MetricLine(label=_("Нечитаемых секторов"), value=str(bad),
                   norm=_("норма: 0"),
                   state="fail" if bad else "ok",
                   hint=_("Место, откуда диск не смог прочитать данные."),
                   key="bad_sectors", worse_if="up"),
        MetricLine(label=_("Медленных участков"), value=str(slow),
                   state="warn" if slow else "ok",
                   hint=_("Участок, который диск читал дольше {ms} мс. "
                          "Так бывает при начале износа.").format(ms=slow_ms),
                   key="slow_blocks", worse_if="up"),
    ]
    if total is not None:
        lines.append(MetricLine(label=_("Проверено участков"),
                                value=_num_text(total), state="info",
                                key="total_blocks"))
    places = surface_places.unpack(metrics)
    for kind, label in (("slow", _("Где медленные участки")),
                        ("bad", _("Где нечитаемые секторы"))):
        if places and places[kind]:
            lines.append(MetricLine(
                label=label, state="info",
                value=_("{list} ГБ").format(
                    list=surface_places.positions(places[kind]))))
    section = Section(title=kind_title("surface_scan"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if bad:
        return _mk(row, "problem",
                   _("Нечитаемых секторов: {n}").format(n=bad),
                   _("Есть места, откуда диск не смог прочитать данные. "
                     "Даже одно такое место — повод сразу скопировать важное."),
                   _("Скопируйте важные файлы на другой диск как можно скорее, "
                     "потом проверьте диск ещё раз."),
                   [section])
    if slow:
        return _mk(row, "attention",
                   _("Медленных участков: {n}").format(n=slow),
                   _("Есть места, которые читаются медленно. "
                     "Так бывает при начале износа."),
                   _("Скопируйте важное на всякий случай и повторите "
                     "проверку через пару недель: если участков стало "
                     "больше — диск изнашивается."),
                   [section])
    return _mk(row, "ok", _("Плохих мест не найдено"),
               _("Диск прочитал всю поверхность без ошибок и без "
                 "медленных мест."),
               _("Ничего делать не нужно. Проверяйте диск время от времени."),
               [section])


def _explain_disk_erase(row: dict, metrics: dict) -> Explained:
    failed = int(_num(metrics.get("failed_bytes")) or 0)
    bad = int(_num(metrics.get("verify_bad")) or 0)
    percent = _num(metrics.get("percent")) or 0
    lines = [
        MetricLine(label=_("Стёрто"), value=f"{percent:.0f}%", state="info",
                   key="percent"),
        MetricLine(label=_("Не удалось стереть"),
                   value=_("{n} КБ").format(n=failed // 1024),
                   state="fail" if failed else "ok", key="failed_bytes"),
    ]
    section = Section(title=kind_title("disk_erase"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)
    if row.get("result") == "aborted":
        return _mk(row, "incomplete", _("Стирание не закончено"),
                   _("Часть старых данных осталась на диске, и их можно "
                     "восстановить."),
                   _("Запустите стирание ещё раз и дождитесь конца."), [section])
    if failed or bad:
        return _mk(row, "problem", _("Диск стёрт не полностью"),
                   _("Диск не дал перезаписать часть места: там могли остаться "
                     "старые данные."),
                   _("Не отдавайте этот диск другим. Если на нём было что-то "
                     "секретное, уничтожьте его физически."), [section])
    return _mk(row, "ok", _("Диск стёрт"),
               _("Весь диск заполнен нулями, выборочная проверка это "
                 "подтвердила."),
               _("Чтобы пользоваться диском, создайте на нём раздел заново."),
               [section])


def _explain_badblocks(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "bad_blocks"):
        return _broken_explained(row, metrics)
    bad = int(_num(metrics.get("bad_blocks")) or 0)
    code = metrics.get("exit_code")

    lines = [
        MetricLine(label=_("Повреждённых блоков"), value=str(bad),
                   norm=_("норма: 0"),
                   state="fail" if bad else "ok",
                   hint=_("Блок, который не удалось записать и прочитать "
                          "обратно без ошибки."),
                   key="bad_blocks", worse_if="up"),
    ]
    if code is not None:
        lines.append(MetricLine(label=_("Код завершения"),
                                value=_num_text(code), state="info"))
    section = Section(title=kind_title("badblocks"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if bad:
        return _mk(row, "problem",
                   _("Повреждённых блоков: {n}").format(n=bad),
                   _("Диск не смог без ошибок записать и прочитать часть "
                     "места — поверхность уже не в порядке."),
                   _("Скопируйте важные файлы на другой диск как можно скорее."),
                   [section])
    if code not in (None, 0) or row.get("result") == "aborted":
        return _mk(row, "incomplete", _("Проверка не завершилась"),
                   _("Проверка остановилась раньше конца, поэтому часть "
                     "диска осталась непроверенной."),
                   _("Запустите проверку ещё раз и дайте ей дойти до конца."),
                   [section])
    return _mk(row, "ok", _("Повреждённых блоков нет"),
               _("Диск выдержал проверку записью: все блоки пишутся и "
                 "читаются без ошибок."),
               _("Ничего делать не нужно."), [section])


def _explain_selftest(row: dict, metrics: dict) -> Explained:
    verdict = _RESULT_VERDICT.get(str(row.get("result") or ""), "info")
    state = {"ok": "ok", "attention": "warn", "problem": "fail"}.get(
        verdict, "info")

    text = str(metrics.get("text") or "").strip()
    lines = [MetricLine(label=_("Результат диска"), value=text or "—",
                        state=state)]
    if _num(row.get("poh")) is not None:
        lines.append(MetricLine(label=_("Наработка в момент проверки"),
                                value=_("{h} ч").format(h=_num_text(row["poh"])),
                                state="info"))
    estimated = bool(row.get("source") == "disk")
    if estimated:
        lines.append(MetricLine(
            label=_("Дата проверки"),
            value=_("примерная — диск хранит только часы работы"),
            state="info"))
    section = Section(title=kind_title(str(row.get("kind") or "")),
                      state=state, lines=lines)

    base = _("Диск сам проверил себя встроенным тестом, компьютер только "
             "запустил его и прочитал итог.")
    if estimated:
        base += " " + _("Дата примерная — диск хранит только часы работы.")

    if verdict == "problem":
        headline = _("Самопроверка завершилась ошибкой")
        advice = _("Скопируйте важные файлы на другой диск и проверьте "
                   "поверхность — встроенный тест диска нашёл проблему.")
    elif verdict == "incomplete":
        headline = _("Самопроверка прервана")
        advice = _("Запустите самопроверку ещё раз и дождитесь конца.")
    elif verdict == "ok":
        headline = _("Диск прошёл самопроверку")
        advice = _("Ничего делать не нужно.")
    else:
        headline = _("Самопроверка")
        advice = ""
    return _mk(row, verdict, headline, base, advice, [section],
               ok_title=_("Самопроверка пройдена"))


def _explain_benchmark(row: dict, metrics: dict) -> Explained:
    from core.benchmark_norms import judge

    # в строке истории типа диска и подключения нет — эталон «—»
    dkind = str(metrics.get("device_kind") or "unknown")
    transport = str(metrics.get("transport") or "unknown")

    sections = []
    tests = 0
    for label, res in metrics.items():
        if not isinstance(res, dict):
            continue
        tests += 1
        lines = []
        for key, text in (("read_mbps", _("Чтение")),
                          ("write_mbps", _("Запись"))):
            n = _num(res.get(key))
            if n is None:
                continue
            v, norm_text = judge(dkind, transport, n, mib=True)
            # случайная запись на флешке — тысячные доли МБ/с, это не ноль
            iops = _num(res.get(key.replace("mbps", "iops")))
            shown = "< 0.01" if n == 0 and iops else _num_text(n)
            lines.append(MetricLine(
                label=text, value=_("{v} МБ/с").format(v=shown),
                norm=norm_text if v != "unknown" else "—",
                state="warn" if v in ("slow", "suspicious") else "info",
                key=f"{label}.{key}", worse_if="down"))
        for key in ("read_iops", "write_iops"):
            n = _num(res.get(key))
            if n is None:
                continue
            lines.append(MetricLine(
                label=key, value=_("{v} IOPS").format(v=_num_text(n)),
                state="info", key=f"{label}.{key}", worse_if="down"))
        n = _num(res.get("latency_us"))
        if n is not None:
            lines.append(MetricLine(
                label=_("Задержка"), value=_("{v} мкс").format(v=_num_text(n)),
                state="info", key=f"{label}.latency_us", worse_if="up"))
        state = _worst(*(ln.state for ln in lines)) if lines else "info"
        sections.append(Section(title=str(label), state=state, lines=lines))

    headline = (_("Измерено тестов: {n}").format(n=tests) if tests
                else _("Результаты тестов не записаны"))
    return _mk(row, "info", headline,
               _("Скорость диска измерена в разных режимах. Это не проверка "
                 "здоровья — числа нужны, чтобы сравнивать диск с самим "
                 "собой позже."),
               _("Если скорость заметно упала по сравнению с прошлым "
                 "измерением — проверьте диск."),
               sections)


def _explain_recovery(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "rescued_bytes", "read_errors",
               "bad_sector_bytes", "duration_seconds"):
        return _broken_explained(row, metrics)
    rescued = _num(metrics.get("rescued_bytes"))
    errors = int(_num(metrics.get("read_errors")) or 0)
    lost = _num(metrics.get("bad_sector_bytes"))
    dur = _num(metrics.get("duration_seconds"))

    lines = []
    if rescued is not None:
        lines.append(MetricLine(label=_("Скопировано данных"),
                                value=_fmt_bytes(rescued), state="info",
                                key="rescued_bytes"))
    lines.append(MetricLine(label=_("Ошибок чтения"), value=str(errors),
                            norm=_("норма: 0"),
                            state="warn" if errors else "ok",
                            hint=_("Место, которое не получилось прочитать "
                                   "даже с повторными попытками."),
                            key="read_errors", worse_if="up"))
    if lost is not None:
        lines.append(MetricLine(label=_("Не удалось прочитать"),
                                value=_fmt_bytes(lost),
                                state="warn" if lost else "ok",
                                key="bad_sector_bytes", worse_if="up"))
    if dur is not None:
        lines.append(MetricLine(label=_("Длительность"),
                                value=_fmt_duration(dur), state="info",
                                key="duration_seconds"))
    section = Section(title=kind_title("recovery"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    verdict = _RESULT_VERDICT.get(str(row.get("result") or ""), "info")
    if errors and verdict in ("ok", "info"):
        verdict = "attention"
    if verdict == "ok":
        return _mk(row, "ok", _("Данные скопированы"),
                   _("Файлы с диска скопированы в безопасное место без "
                     "пропусков."),
                   _("Ничего делать не нужно."), [section],
                   ok_title=_("Данные скопированы"))
    if verdict == "attention":
        lost_text = _fmt_bytes(lost) if lost else _("часть данных")
        return _mk(row, "attention", _("Скопировано с пропусками"),
                   _("Часть данных прочитать не удалось: {lost}.").format(
                       lost=lost_text),
                   _("Откройте скопированные файлы и убедитесь, что важное "
                     "на месте. Пропущенное иногда удаётся вычитать "
                     "повторным копированием."),
                   [section])
    if verdict == "incomplete":
        return _mk(row, "incomplete", _("Копирование прервано"),
                   _("Копирование остановили до конца — часть данных "
                     "осталась на старом диске."),
                   _("Продолжите копирование, пока диск ещё читается."),
                   [section])
    if verdict == "problem":
        return _mk(row, "problem", _("Копирование не удалось"),
                   _("Скопировать данные не получилось: диск читался "
                     "слишком плохо или место назначения недоступно."),
                   _("Попробуйте скопировать ещё раз; если диск отваливается "
                     "— сначала проверьте кабель и порт."),
                   [section])
    return _mk(row, "info", _("Копирование данных"),
               _("Результат копирования записан без итогового статуса."),
               "", [section])


# показатель шага -> (название, вид значения)
_STEP_NUMBERS = {"bad_sectors": (N_("Нечитаемых секторов"), "{v}"),
                 "bad": (N_("Нечитаемых секторов"), "{v}"),
                 "slow_blocks": (N_("Медленных участков"), "{v}"),
                 "slow": (N_("Медленных участков"), "{v}"),
                 "await_ms": (N_("Средний отклик, мс"), "{v}"),
                 "read_mbps": (N_("Скорость чтения"), N_("{v} МБ/с")),
                 "write_mbps": (N_("Скорость записи"), N_("{v} МБ/с")),
                 "read_iops": (N_("IOPS чтение"), "{v}"),
                 "write_iops": (N_("IOPS запись"), "{v}"),
                 "latency_us": (N_("Задержка"), N_("{v} мкс")),
                 "ok_sectors": (N_("Целых секторов"), "{v}"),
                 "lost_sectors": (N_("Потерянных секторов"), "{v}")}
# 0 здесь — «не измеряли», а не результат
_ZERO_IS_EMPTY = {"read_mbps", "write_mbps", "read_iops", "write_iops",
                  "latency_us"}


def _explain_full_check(row: dict, metrics: dict) -> Explained:
    verdict = metrics.get("verdict")
    if verdict not in ("ok", "attention", "problem", "incomplete", "info"):
        verdict = _RESULT_VERDICT.get(str(row.get("result") or ""), "info")

    results, skipped, extra = [], [], []
    steps = metrics.get("steps")
    for sk, st in (steps.items() if isinstance(steps, dict) else ()):
        if not isinstance(st, dict):
            continue
        status = str(st.get("status") or "").upper()
        summary = st.get("summary")
        title = _step_title(str(sk))
        if not summary and status not in ("OK", "WARN", "FAIL", "ERROR"):
            if status != "UNAVAILABLE":
                skipped.append(title)
            continue
        results.append(MetricLine(label=title, value=str(summary or "—"),
                                  state=_STEP_STATE.get(status, "info")))
        for k, v in st.items():
            if k == "llm_explanation" and isinstance(v, str) and v:
                extra.append(MetricLine(label=_("Объяснение ИИ"), value=v,
                                        state="info"))
            elif (k in _STEP_NUMBERS and _num(v) is not None
                    and status in ("OK", "WARN", "FAIL")
                    and (_num(v) or k not in _ZERO_IS_EMPTY)):
                label, fmt = _STEP_NUMBERS[k]
                test = st.get("test")   # из какого замера скорости число
                label = f"{_(label)} · {test}" if test else _(label)
                # ключ в том же виде, что даёт _flat/diff_latest: "steps.x.y"
                results.append(MetricLine(
                    label=label, value=_(fmt).format(v=_num_text(v)),
                    state="info", key=f"steps.{sk}.{k}",
                    worse_if=_worse_if(k)))
    if skipped:
        results.append(MetricLine(label=_("Не проверялось"),
                                  value=", ".join(skipped), state="info"))
    dur = _num(metrics.get("duration_s"))
    if dur is not None:
        results.append(MetricLine(label=_("Длительность"),
                                  value=_fmt_duration(dur),
                                  state="info", key="duration_s"))

    passport = metrics.get("passport")
    head, tail = disk_report.sections(
        passport[0] if isinstance(passport, list) and passport else {},
        MetricLine, Section, _fmt_bytes, row)
    results += extra
    res_found = [ln for ln in results if ln.state in ("warn", "fail")]
    # шаг «журнал ошибок» уже сказал то же, что строка паспорта
    log_step = steps.get("error_log") if isinstance(steps, dict) else None
    log_found = (isinstance(log_step, dict) and _STEP_STATE.get(
        str(log_step.get("status") or "").upper()) in ("warn", "fail"))
    found = list(res_found)
    seen = {(ln.label, ln.value) for ln in found}
    for s in head:
        for ln in s.lines:
            if ln.state not in ("warn", "fail"):
                continue
            if (ln.label, ln.value) in seen:
                continue
            if log_found and ln.key == disk_report.ERROR_COUNT_KEY:
                continue
            seen.add((ln.label, ln.value))
            found.append(ln)
    sections = []
    if found:
        sections.append(Section(
            title=_("Что обнаружено"),
            state=_worst(*(ln.state for ln in found)), lines=found))
    sections += head
    if results:
        sections.append(Section(
            title=_("Результаты проверок"),
            state=_worst(*(ln.state for ln in results)), lines=results))
    sections += tail

    texts = {
        "ok": (_("Все проверки пройдены"),
               _("Диск прошёл комплексную проверку — серьёзных проблем не найдено."),
               _("Ничего делать не нужно. Проверяйте диск время от времени.")),
        "attention": (_("Есть замечания"),
                      _("Большинство проверок прошло, но по некоторым шагам "
                        "есть замечания — детали ниже."),
                      _("Прочитайте замечания и повторите проверку позже; "
                        "если они повторяются — скопируйте важные данные.")),
        "problem": (_("Найдены проблемы"),
                    _("При комплексной проверке нашлись серьёзные проблемы — "
                      "детали по шагам ниже."),
                    _("Скопируйте важные файлы на другой диск как можно "
                      "скорее.")),
        "incomplete": (_("Проверка не дошла до конца"),
                       _("Проверку остановили раньше конца, поэтому часть "
                         "шагов не выполнена."),
                       _("Запустите комплексную проверку ещё раз, когда будет время.")),
        "info": (_("Комплексная проверка"),
                 _("Результаты проверки записаны без общего вердикта."),
                 ""),
    }
    headline, meaning, advice = texts.get(verdict, texts["info"])
    return _mk(row, verdict, headline, meaning, advice, sections)


def _step_title(key: str) -> str:
    """Название шага полной проверки — через справочник видов."""
    title = kind_title(_STEP_ALIASES.get(key, key))
    if title == key or title == _STEP_ALIASES.get(key):
        return _(_STEP_TITLES.get(key, title))
    return title


def _flag(n) -> bool:
    """metrics хранит флаги числами 0/1; «да» — только явное ненулевое."""
    v = _num(n)
    return v is not None and v != 0


def _explain_flash_f3(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "ok_sectors", "lost_sectors"):
        return _broken_explained(row, metrics)
    ok_s = _num(metrics.get("ok_sectors"))
    lost = int(_num(metrics.get("lost_sectors")) or 0)
    ok_h = str(metrics.get("ok_h") or "")
    lost_h = str(metrics.get("lost_h") or "")

    lines = [
        MetricLine(label=_("Целых секторов"),
                   value=ok_h or (_num_text(ok_s) if ok_s is not None else "—"),
                   state="info", key="ok_sectors", worse_if="down",
                   hint=_("Сектора, которые записались и прочитались "
                          "обратно без потерь.")),
        MetricLine(label=_("Потерянных секторов"),
                   value=lost_h or str(lost), norm=_("норма: 0"),
                   state="fail" if lost else "ok",
                   hint=_("Данные записались, но обратно прочитались с "
                          "ошибкой: это износ, подделка или неисправный "
                          "ридер."),
                   key="lost_sectors", worse_if="up"),
    ]
    for key, label in (("write_speed", _("Скорость записи")),
                       ("read_speed", _("Скорость чтения"))):
        v = str(metrics.get(key) or "")
        if v:
            lines.append(MetricLine(label=label, value=v, state="info"))
    section = Section(title=kind_title("flash_f3"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if row.get("result") == "aborted":
        return _mk(row, "incomplete", _("Проверка остановлена"),
                   _("Проверку остановили до конца — объём проверен "
                     "не полностью."),
                   _("Запустите проверку ещё раз и дайте ей дойти до конца."),
                   [section])
    if lost or row.get("result") == "failed":
        return _mk(row, "problem",
                   _("Носитель теряет данные"),
                   _("Часть записанных данных прочиталась с ошибкой "
                     "({lost}). Так бывает у изношенных и поддельных "
                     "флешек и карт, а также из-за неисправного "
                     "ридера.").format(lost=lost_h or str(lost)),
                   _("Не храните на этом носителе важное и не снимайте на "
                     "него. Скопируйте с него файлы и повторите проверку в "
                     "другом ридере или порту: если ошибки останутся, "
                     "замените носитель."),
                   [section])
    return _mk(row, "ok", _("Объём честный"),
               _("Проверили всю флешку записью и чтением: заявленный "
                 "объём совпадает с реальным."),
               _("Ничего делать не нужно."), [section],
               ok_title=_("Объём честный"))


def _explain_speed_graph(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "min_mbps", "avg_mbps", "max_mbps", "errors",
               "dips_count", "access_ms"):
        return _broken_explained(row, metrics)
    errors = int(_num(metrics.get("errors")) or 0)
    dips = int(_num(metrics.get("dips_count")) or 0)
    lines = []
    for key, label, unit, worse in (
            ("avg_mbps", _("Средняя скорость чтения"), _("{v} МБ/с"), "down"),
            ("max_mbps", _("Самое быстрое место"), _("{v} МБ/с"), "down"),
            ("min_mbps", _("Самое медленное место"), _("{v} МБ/с"), "down"),
            ("access_ms", _("Ожидание первого ответа"), _("{v} мс"), "up")):
        n = _num(metrics.get(key))
        if n is not None:
            lines.append(MetricLine(
                label=label, value=unit.format(v=_num_text(n)), state="info",
                key=key, worse_if=worse))
    lines.append(MetricLine(
        label=_("Провалов скорости"), value=str(dips), norm=_("норма: 0"),
        state="warn" if dips else "ok",
        hint=_("Место, которое читается заметно медленнее соседних."),
        key="dips_count", worse_if="up"))
    lines.append(MetricLine(
        label=_("Мест с ошибкой чтения"), value=str(errors),
        norm=_("норма: 0"), state="fail" if errors else "ok",
        key="errors", worse_if="up"))
    section = Section(title=kind_title("speed_graph"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)
    if errors:
        return _mk(row, "problem",
                   _("Мест с ошибкой чтения: {n}").format(n=errors),
                   _("Диск не смог прочитать некоторые места."),
                   _("Скопируйте важные файлы и запустите проверку "
                     "поверхности."), [section])
    if dips:
        return _mk(row, "attention",
                   _("Провалов скорости: {n}").format(n=dips),
                   _("В некоторых местах диск читает заметно медленнее, чем "
                     "рядом. Так бывает из-за износа или если в это время "
                     "диск читала другая программа."),
                   _("Закройте другие программы и повторите. Если провалы "
                     "остались, запустите проверку поверхности."), [section])
    return _mk(row, "ok", _("Скорость ровная"),
               _("Провалов нет. У жёсткого диска скорость к концу плавно "
                 "падает — это нормально."),
               _("Ничего делать не нужно."), [section])


def _explain_seek_test(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "count", "errors", "min_ms", "avg_ms", "p50_ms",
               "p95_ms", "max_ms"):
        return _broken_explained(row, metrics)
    count = _num(metrics.get("count"))
    errors = int(_num(metrics.get("errors")) or 0)
    p50 = _num(metrics.get("p50_ms"))
    p95 = _num(metrics.get("p95_ms"))
    spread = (p50 is not None and p95 is not None and p50 > 0
              and p95 > 3 * p50)

    def _ms(key, label, state="info"):
        n = _num(metrics.get(key))
        if n is None:
            return None
        return MetricLine(label=label,
                          value=_("{v} мс").format(v=_num_text(n)),
                          state=state, key=key, worse_if="up")

    lines = []
    if count is not None:
        lines.append(MetricLine(label=_("Обращений"),
                                value=_num_text(count), state="info",
                                key="count"))
    lines.append(MetricLine(label=_("Ошибок"), value=str(errors),
                            norm=_("норма: 0"),
                            state="fail" if errors else "ok",
                            hint=_("Обращение к диску, которое завершилось "
                                   "ошибкой чтения."),
                            key="errors", worse_if="up"))
    for key, label, st in (("min_ms", _("Минимум"), "info"),
                           ("avg_ms", _("Средняя"), "info"),
                           ("p50_ms", _("Медиана"), "info"),
                           ("p95_ms", _("95-й процентиль"),
                            "warn" if spread else "info"),
                           ("max_ms", _("Максимум"), "info")):
        ln = _ms(key, label, st)
        if ln is not None:
            lines.append(ln)
    pattern = str(metrics.get("pattern") or "")
    if pattern:
        lines.append(MetricLine(label=_("Шаблон обращений"), value=pattern,
                                state="info"))
    section = Section(title=kind_title("seek_test"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if errors:
        return _mk(row, "problem",
                   _("Обращений с ошибкой: {e} из {n}").format(
                       e=errors, n=_num_text(count) if count is not None else "—"),
                   _("Часть обращений к диску завершилась ошибкой — "
                     "диск не смог прочитать некоторые места."),
                   _("Проверьте поверхность диска и скопируйте важные "
                     "файлы на другой диск."),
                   [section])
    if spread:
        return _mk(row, "attention", _("Задержки сильно различаются"),
                   _("Большой разброс задержек — механика диска изношена "
                     "или диск был занят фоновой работой."),
                   _("Повторите тест без фоновой нагрузки; если разброс "
                     "остаётся — диск изнашивается."),
                   [section])
    return _mk(row, "ok", _("Позиционирование в норме"),
               _("Задержки при обращениях к разным местам диска ровные — "
                 "механика в норме."),
               _("Ничего делать не нужно."), [section])


def _explain_read_zones(row: dict, metrics: dict) -> Explained:
    flags = ("hpa_enabled", "dco_available", "sec_supported", "sec_enabled",
             "sec_locked", "sec_frozen", "sec_expired")
    if _broken(metrics, *flags, "hpa_max_current", "hpa_max_native"):
        return _broken_explained(row, metrics)
    f = {k: _flag(metrics.get(k)) for k in flags}
    warn = f["hpa_enabled"] or f["sec_locked"] or f["sec_expired"]

    def _yn(b):
        return _("да") if b else _("нет")

    lines = [
        MetricLine(label=_("Скрытая область (HPA)"),
                   value=_yn(f["hpa_enabled"]),
                   state="warn" if f["hpa_enabled"] else "ok",
                   hint=_("Часть диска, скрытая от системы. Иногда её "
                          "создаёт производитель или другое ПО."),
                   key="hpa_enabled", worse_if="up"),
    ]
    if f["hpa_enabled"]:
        cur = _num(metrics.get("hpa_max_current"))
        nat = _num(metrics.get("hpa_max_native"))
        if cur is not None:
            lines.append(MetricLine(label=_("Доступно секторов"),
                                    value=_num_text(cur), state="info",
                                    key="hpa_max_current"))
        if nat is not None:
            lines.append(MetricLine(label=_("Всего секторов"),
                                    value=_num_text(nat), state="info",
                                    key="hpa_max_native"))
    lines.append(MetricLine(label=_("Конфигурация диска (DCO)"),
                            value=_("есть") if f["dco_available"] else _("нет"),
                            state="info"))
    sec_state, sec_value = "ok", _("нет")
    if f["sec_locked"]:
        sec_state, sec_value = "warn", _("заблокирована")
    elif f["sec_expired"]:
        sec_state, sec_value = "warn", _("попытки ввода исчерпаны")
    elif f["sec_enabled"]:
        sec_state, sec_value = "info", _("включена")
    elif f["sec_supported"]:
        sec_state, sec_value = "info", _("поддерживается, не включена")
    lines.append(MetricLine(label=_("Защита паролем"), value=sec_value,
                            state=sec_state,
                            hint=_("Диск можно защитить паролем; "
                                   "заблокированный диск не читается "
                                   "без пароля."),
                            key="sec_locked", worse_if="up"))
    if f["sec_frozen"]:
        lines.append(MetricLine(label=_("Заморозка защиты"), value=_("да"),
                                state="info",
                                hint=_("Система запретила менять настройки "
                                       "защиты до перезагрузки.")))
    section = Section(title=_("Области и защита"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if warn:
        return _mk(row, "attention",
                   _("Есть скрытая область или блокировка"),
                   _("На диске есть скрытая область или включённая "
                     "защита: реальный объём отличается от видимого, "
                     "и часть функций может быть недоступна."),
                   _("Если вы сами не включали защиту и не создавали "
                     "скрытую область — разберитесь, кто это сделал, "
                     "прежде чем менять."),
                   [section])
    return _mk(row, "info", _("Скрытых областей и блокировок нет"),
               _("Проверены скрытые области и защита диска — ограничений "
                 "не найдено."),
               "", [section])


_IFACE_REASON_TEXT = {
    "e2e": (_("Данные искажались внутри самого диска"),
            _("Проверьте кабель, но это может быть и неисправность диска.")),
    "cable": (_("Подозрение на кабель или порт"),
              _("Выключите компьютер и переподключите кабель с обеих "
                "сторон; если не помогло — замените кабель.")),
    "cable_old": (_("Ошибки подключения были в прошлом"),
                  _("Сейчас ошибки не растут — ничего делать не нужно.")),
    "e2e_old": (_("Ошибки передачи были в прошлом"),
                _("Сейчас ошибки не растут — ничего делать не нужно.")),
    "kernel": (_("Система фиксировала сбои связи с диском"),
               _("Переподключите кабель с обеих сторон при выключенном "
                 "компьютере.")),
    "speed": (_("Подключение работает не на полной скорости"),
              _("Если диск работает нормально — ничего делать не нужно; "
                "при желании попробуйте другой кабель или порт.")),
    "read": (_("Были ошибки при чтении диска"),
             _("Переподключите кабель и проверьте поверхность диска.")),
    "none": (_("Подключение в порядке"), _("Ничего делать не нужно.")),
}

_IFACE_REASON_VERDICT = {"e2e": "attention", "cable": "problem",
                         "cable_old": "info", "e2e_old": "info",
                         "kernel": "attention",
                         "speed": "info", "read": "attention",
                         "none": "ok"}


def _explain_iface_qd(row: dict, metrics: dict) -> Explained:
    """Действие над очередью команд: metrics.action = qd_limit/qd_restore."""
    if _broken(metrics, "depth", "prev_depth"):
        return _broken_explained(row, metrics)
    action = str(metrics.get("action") or "")
    depth = _num(metrics.get("depth"))
    prev = _num(metrics.get("prev_depth"))
    error = str(metrics.get("error") or "")
    restore = action == "qd_restore"

    lines = []
    if prev is not None:
        lines.append(MetricLine(label=_("Была глубина очереди"),
                                value=_num_text(prev), state="info",
                                key="prev_depth"))
    if depth is not None:
        lines.append(MetricLine(label=_("Стала глубина очереди"),
                                value=_num_text(depth), state="info",
                                key="depth"))
    if error:
        lines.append(MetricLine(label=_("Ошибка"), value=error[:120],
                                state="fail"))
    section = Section(title=kind_title("interface_test"),
                      state=_worst(*(ln.state for ln in lines))
                      if lines else "info", lines=lines)

    if row.get("result") == "failed":
        return _mk(row, "problem",
                   _("Не удалось изменить глубину очереди"),
                   _("Действие над параметрами подключения завершилось "
                     "ошибкой."),
                   _("Проверьте кабель и права, затем повторите."),
                   [section])
    if restore:
        return _mk(row, "ok", _("Глубина очереди команд восстановлена"),
                   _("Очередь команд диска возвращена к прежнему "
                     "значению."),
                   "", [section], ok_title=_("Действие выполнено"))
    return _mk(row, "ok", _("Глубина очереди команд ограничена"),
               _("Очередь команд диска уменьшена — так система пытается "
                 "обойти сбои канала. Скорость при этом может быть "
                 "ниже обычной."),
               _("Если диск стал работать стабильно — причину сбоев "
                 "стоит искать в кабеле и порте."),
               [section], ok_title=_("Действие выполнено"))


def _explain_interface_test(row: dict, metrics: dict) -> Explained:
    if metrics.get("action") is not None:
        return _explain_iface_qd(row, metrics)
    if _broken(metrics, "crc_errors", "e2e_errors", "kernel_events",
               "errors", "link_speed_gbps", "link_width"):
        return _broken_explained(row, metrics)

    lines = []
    for key, label, hint in (
            ("crc_errors", _("Искажений данных по кабелю"),
             _("Раз диск получил по кабелю искажённые данные — "
               "считает сам диск.")),
            ("e2e_errors", _("Искажений внутри диска"),
             _("Раз данные исказились между платой диска и его "
               "поверхностью.")),
            ("kernel_events", _("Сбоев связи в журнале системы"),
             _("Записи о сбоях канала, которые заметила система.")),
            ("errors", _("Ошибок"), "")):
        n = _num(metrics.get(key))
        if n is None:
            continue
        lines.append(MetricLine(label=label, value=_num_text(n),
                                norm=_("норма: 0"),
                                state="warn" if n else "ok",
                                hint=hint, key=key, worse_if="up"))
    speed = _num(metrics.get("link_speed_gbps"))
    if speed is not None:
        lines.append(MetricLine(label=_("Скорость подключения"),
                                value=_("{v} Гбит/с").format(
                                    v=_num_text(speed)),
                                state="info", key="link_speed_gbps"))
    width = _num(metrics.get("link_width"))
    if width is not None:
        lines.append(MetricLine(label=_("Линий подключения"),
                                value=_num_text(width), state="info",
                                key="link_width"))
    section = Section(title=kind_title("interface_test"),
                      state=_worst(*(ln.state for ln in lines))
                      if lines else "info", lines=lines)

    reason = str(metrics.get("reason") or "")
    verdict = _IFACE_REASON_VERDICT.get(
        reason, _RESULT_VERDICT.get(str(row.get("result") or ""), "info"))
    headline, advice = _IFACE_REASON_TEXT.get(
        reason, (kind_title("interface_test"), ""))
    if reason not in _IFACE_REASON_VERDICT:
        headline = {  # reason не записан — выводим по вердикту записи
            "ok": _("Подключение в порядке"),
            "attention": _("Есть замечания по подключению"),
            "problem": _("Подозрение на кабель или порт"),
        }.get(verdict, _("Проверка подключения"))
        advice = _("Переподключите кабель с обеих сторон при выключенном "
                   "компьютере.") if verdict in ("attention", "problem") else ""
    return _mk(row, verdict, headline,
               _("Проверка кабеля и порта: счётчики искажённых данных и "
                 "сбои связи в системном журнале."),
               advice, [section],
               ok_title=_("Подключение в порядке"))


def _explain_error_log(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "entries", "lines", "log_chars"):
        return _broken_explained(row, metrics)
    entries = _num(metrics.get("entries"))
    lines_n = _num(metrics.get("lines"))
    chars = _num(metrics.get("log_chars"))

    lines = []
    if entries is not None:
        lines.append(MetricLine(label=_("Записей об ошибках"),
                                value=_num_text(entries), norm=_("норма: 0"),
                                state="warn" if entries else "ok",
                                hint=_("Запись, которую диск сам сделал "
                                       "об ошибке в своей работе."),
                                key="entries", worse_if="up"))
    if lines_n is not None:
        lines.append(MetricLine(label=_("Строк в выводе"),
                                value=_num_text(lines_n), state="info",
                                key="lines"))
    if chars is not None:
        lines.append(MetricLine(label=_("Размер вывода"),
                                value=_fmt_bytes(chars), state="info",
                                key="log_chars"))
    section = Section(title=kind_title("error_log"),
                      state=_worst(*(ln.state for ln in lines))
                      if lines else "info", lines=lines)

    if row.get("result") == "failed":
        return _mk(row, "problem", _("Журнал не удалось прочитать"),
                   _("Диск не отдал свой журнал ошибок — это бывает при "
                     "сбоях связи или неисправности диска."),
                   _("Проверьте кабель и повторите; если диск снова не "
                     "отвечает — скопируйте важные данные."),
                   [section])
    if entries:
        return _mk(row, "attention",
                   _("В журнале диска есть записи об ошибках: {n}").format(
                       n=_num_text(entries)),
                   _("Диск сам фиксировал ошибки в своей работе — записи "
                     "говорят о сбоях чтения или связи."),
                   _("Проверьте поверхность диска и кабель; важные файлы "
                     "лучше скопировать."),
                   [section])
    verdict = _RESULT_VERDICT.get(str(row.get("result") or ""), "info")
    if verdict in ("ok",):
        return _mk(row, "ok", _("Журнал ошибок пуст"),
                   _("Диск не записал ни одной ошибки в свой журнал."),
                   _("Ничего делать не нужно."), [section])
    return _mk(row, verdict, _("Журнал ошибок получен"),
               _("Журнал диска прочитан; записи об ошибках не разобраны "
                 "или их нет."),
               "", [section])


def _explain_fs(row: dict, metrics: dict) -> Explained:
    kind = str(row.get("kind") or "")
    repair = kind == "fs_repair"
    if _broken(metrics, "returncode", "uncorrected_errors"):
        return _broken_explained(row, metrics)
    tool = str(metrics.get("tool") or "")
    rc = _num(metrics.get("returncode"))
    uncorrected = _flag(metrics.get("uncorrected_errors"))
    error = str(metrics.get("error") or "")
    failed = error == "fsck_failed" or row.get("result") == "failed"

    lines = []
    if tool:
        lines.append(MetricLine(label=_("Инструмент"), value=tool,
                                state="info"))
    if rc is not None:
        lines.append(MetricLine(label=_("Код завершения"),
                                value=_num_text(rc), state="info"))
    lines.append(MetricLine(label=_("Неисправленных ошибок"),
                            value=_("есть") if uncorrected else _("нет"),
                            norm=_("норма: нет"),
                            state="fail" if uncorrected else "ok",
                            hint=_("Ошибка файловой системы, которую "
                                   "не удалось исправить."),
                            key="uncorrected_errors", worse_if="up"))
    section = Section(title=kind_title(kind),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if repair:
        if not failed and row.get("result") == "passed":
            return _mk(row, "ok",
                       _("Файловая система исправлена"),
                       _("Найденные ошибки файловой системы исправлены."),
                       _("Откройте свои файлы и убедитесь, что важное "
                         "на месте."), [section],
                       ok_title=_("Исправлено"))
        return _mk(row, "problem",
                   _("Исправить файловую систему не удалось"),
                   _("Часть ошибок файловой системы осталась — файлы "
                     "могут читаться не полностью."),
                   _("Скопируйте важные файлы на другой диск, затем "
                     "проверьте поверхность диска."),
                   [section])
    if failed or uncorrected:
        return _mk(row, "problem", _("Файловая система повреждена"),
                   _("В файловой системе есть ошибки, которые не "
                     "исправлены — часть файлов может не читаться."),
                   _("Скопируйте важные файлы, затем запустите исправление "
                     "файловой системы."),
                   [section])
    if row.get("result") == "warning" or (rc is not None and rc != 0):
        return _mk(row, "attention",
                   _("Найдены исправимые ошибки файловой системы"),
                   _("Проверка только чтением нашла ошибки, которые "
                     "можно исправить."),
                   _("Запустите исправление файловой системы."),
                   [section])
    return _mk(row, "ok", _("Файловая система в порядке"),
               _("Проверка не нашла ошибок в файловой системе."),
               _("Ничего делать не нужно."), [section])


def _explain_firmware_check(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "updates_available", "critical_updates"):
        return _broken_explained(row, metrics)
    state = str(metrics.get("state") or "")
    cur = str(metrics.get("current_version") or "")
    latest = str(metrics.get("latest_version") or "")
    updates = _num(metrics.get("updates_available"))
    critical = int(_num(metrics.get("critical_updates")) or 0)

    lines = []
    if cur:
        lines.append(MetricLine(label=_("Текущая версия"), value=cur,
                                state="info"))
    if latest:
        lines.append(MetricLine(label=_("Доступная версия"), value=latest,
                                state="info"))
    if updates is not None:
        lines.append(MetricLine(label=_("Обновлений доступно"),
                                value=_num_text(updates),
                                state="warn" if updates else "info",
                                key="updates_available", worse_if="up"))
    if critical:
        lines.append(MetricLine(label=_("Важных обновлений"),
                                value=str(critical), state="warn",
                                key="critical_updates", worse_if="up"))
    section = Section(title=kind_title("firmware_check"),
                      state=_worst(*(ln.state for ln in lines))
                      if lines else "info", lines=lines)

    if critical or state == "update_available" or updates:
        return _mk(row, "attention",
                   _("Важное обновление прошивки") if critical
                   else _("Доступно обновление прошивки"),
                   _("Для диска есть новая прошивка — в ней исправляют "
                     "ошибки в работе диска."),
                   _("Перед обновлением сделайте копию важных данных."),
                   [section])
    if state == "up_to_date":
        return _mk(row, "ok", _("Прошивка актуальна"),
                   _("Установлена последняя известная версия прошивки."),
                   _("Ничего делать не нужно."), [section])
    return _mk(row, "info", _("Прошивка проверена"),
               _("Обновлений не найдено или источник обновлений для "
                 "этого диска недоступен."),
               "", [section])


def _explain_latency(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "await_ms"):
        return _broken_explained(row, metrics)
    ms = _num(metrics.get("await_ms"))
    verdict_m = str(metrics.get("verdict") or "")
    verdict = {"fast": "ok", "slow": "attention"}.get(
        verdict_m, _RESULT_VERDICT.get(str(row.get("result") or ""), "info"))

    lines = []
    if ms is not None:
        lines.append(MetricLine(label=_("Отклик диска"),
                                value=_("{v} мс").format(v=_num_text(ms)),
                                state="warn" if verdict == "attention"
                                else "info",
                                hint=_("Сколько времени диск отвечает "
                                       "на обращение."),
                                key="await_ms", worse_if="up"))
    section = Section(title=kind_title("latency"),
                      state=_worst(*(ln.state for ln in lines))
                      if lines else "info", lines=lines)

    if verdict == "attention":
        return _mk(row, "attention",
                   _("Диск отвечает медленно ({n} мс)").format(
                       n=_num_text(ms) if ms is not None else "—"),
                   _("Диск долго отвечает на обращения — так бывает при "
                     "фоновой нагрузке, перегреве или начале износа."),
                   _("Повторите замер без нагрузки; если отклик всё "
                     "ещё медленный — проверьте диск."),
                   [section])
    if verdict == "ok":
        return _mk(row, "ok", _("Диск отвечает быстро"),
                   _("Диск отвечает на обращения без задержек."),
                   _("Ничего делать не нужно."), [section])
    return _mk(row, "info", _("Замер отклика"),
               _("Отклик диска измерен, оценки «быстро/медленно» нет."),
               "", [section])


def _explain_remap(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "sectors", "processed", "remapped", "skipped",
               "failed"):
        return _broken_explained(row, metrics)
    sectors = _num(metrics.get("sectors"))
    processed = _num(metrics.get("processed"))
    remapped = int(_num(metrics.get("remapped")) or 0)
    skipped = int(_num(metrics.get("skipped")) or 0)
    failed = int(_num(metrics.get("failed")) or 0)

    lines = []
    if sectors is not None:
        lines.append(MetricLine(label=_("Мест в списке"),
                                value=_num_text(sectors), state="info",
                                key="sectors"))
    if processed is not None:
        lines.append(MetricLine(label=_("Обработано"),
                                value=_num_text(processed), state="info",
                                key="processed"))
    lines += [
        MetricLine(label=_("Переназначено"), value=str(remapped),
                   state="warn" if remapped else "ok",
                   hint=_("Нечитаемое место заменено резервным — диск "
                          "делает это сам, операция только просит его."),
                   key="remapped", worse_if="up"),
        MetricLine(label=_("Пропущено"), value=str(skipped),
                   state="info", key="skipped"),
        MetricLine(label=_("Не удалось"), value=str(failed),
                   norm=_("норма: 0"), state="fail" if failed else "ok",
                   key="failed", worse_if="up"),
    ]
    section = Section(title=kind_title("remap"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if row.get("result") == "aborted":
        return _mk(row, "incomplete",
                   _("Переназначение прервано: обработано {p} из {s}").format(
                       p=_num_text(processed) if processed is not None else "—",
                       s=_num_text(sectors) if sectors is not None else "—"),
                   _("Действие остановили до конца — часть отмеченных "
                     "мест не обработана."),
                   _("Запустите переназначение ещё раз и дайте ему "
                     "дойти до конца."),
                   [section])
    if failed or row.get("result") == "failed":
        return _mk(row, "problem",
                   _("Переназначить удалось не все места"),
                   _("Диск отказался переназначать часть мест или "
                     "действие завершилось ошибкой — резервная область "
                     "может быть исчерпана."),
                   _("Скопируйте важные файлы на другой диск как можно "
                     "скорее."),
                   [section])
    if remapped:
        return _mk(row, "attention",
                   _("Переназначено мест: {n}").format(n=remapped),
                   _("Нечитаемые места заменены резервными. Само по себе "
                     "это не страшно, но бывает признаком износа "
                     "поверхности."),
                   _("Проверяйте поверхность время от времени: если "
                     "таких мест становится больше — диск изнашивается."),
                   [section])
    return _mk(row, "ok", _("Переназначать было нечего"),
               _("Все отмеченные места обработаны, переназначение не "
                 "понадобилось."),
               _("Ничего делать не нужно."), [section])


def _explain_hw_reset(row: dict, metrics: dict) -> Explained:
    if _broken(metrics, "returncode", "steps", "executed", "answered"):
        return _broken_explained(row, metrics)
    reset_type = str(metrics.get("reset_type") or "")
    rc = _num(metrics.get("returncode"))
    steps = _num(metrics.get("steps"))
    executed = _num(metrics.get("executed"))
    answered = _flag(metrics.get("answered"))

    lines = []
    if reset_type:
        lines.append(MetricLine(label=_("Способ сброса"), value=reset_type,
                                state="info"))
    if steps is not None:
        lines.append(MetricLine(label=_("Способов пробовали"),
                                value=_num_text(steps), state="info",
                                key="steps"))
    if executed is not None:
        lines.append(MetricLine(label=_("Выполнено"),
                                value=_num_text(executed), state="info",
                                key="executed"))
    lines.append(MetricLine(label=_("Диск ответил"),
                            value=_("да") if answered else _("нет"),
                            state="ok" if answered else "fail",
                            key="answered"))
    if rc is not None:
        lines.append(MetricLine(label=_("Код завершения"),
                                value=_num_text(rc), state="info"))
    section = Section(title=kind_title("hw_reset"),
                      state=_worst(*(ln.state for ln in lines)), lines=lines)

    if answered:
        n = int(executed) if executed is not None else 1
        return _mk(row, "ok",
                   _("Диск ответил после {n} попыток").format(n=n),
                   _("Аппаратный сброс подействовал: диск снова "
                     "отвечает на команды."),
                   _("Если зависания повторятся — проверьте кабель, "
                     "питание и поверхность диска."),
                   [section], ok_title=_("Диск ответил"))
    if row.get("result") == "aborted":
        return _mk(row, "incomplete", _("Сброс прерван"),
                   _("Последовательность сбросов остановили до конца — "
                     "ответа от диска не дождались."),
                   _("Повторите сброс, когда будет время дождаться "
                     "всех шагов."),
                   [section])
    if row.get("result") == "passed":
        return _mk(row, "ok", _("Сброс выполнен"),
                   _("Аппаратный сброс выполнен — диск ответил."),
                   _("Если зависания повторятся — проверьте кабель, "
                     "питание и поверхность диска."),
                   [section], ok_title=_("Диск ответил"))
    return _mk(row, "problem", _("Диск не ответил на сброс"),
               _("Выполнены способы аппаратного сброса, но диск так и "
                 "не ответил."),
               _("Проверьте кабель и питание; если диск снова не "
                 "ответит — скопируйте данные, пока он читается."),
               [section])


def _explain_generic(row: dict, metrics: dict) -> Explained:
    """Вид без своего расшифровщика: показатели как есть, вердикт по result."""
    verdict = _RESULT_VERDICT.get(str(row.get("result") or ""), "info")
    section = _generic_section(metrics)
    result_word = {
        "ok": _("завершена без ошибок"),
        "attention": _("завершена с замечаниями"),
        "problem": _("завершена с ошибками"),
        "incomplete": _("не закончена"),
        "info": _("измерение"),
    }.get(verdict, "")
    headline = " ".join(x for x in (kind_title(str(row.get("kind") or "")),
                                    result_word) if x)
    return _mk(row, verdict, headline,
               _("Подробной расшифровки для этого вида проверки пока нет — "
                 "показатели приведены как записаны."),
               "", [section])


_EXPLAINERS: dict[str, Callable[[dict, dict], Explained]] = {
    "selftest_short": _explain_selftest,
    "selftest_long": _explain_selftest,
    "selftest_conveyance": _explain_selftest,
    "selftest_selective": _explain_selftest,
    "surface_scan": _explain_surface_scan,
    "badblocks": _explain_badblocks,
    "disk_erase": _explain_disk_erase,
    "benchmark": _explain_benchmark,
    "recovery": _explain_recovery,
    "full_check": _explain_full_check,
    "flash_f3": _explain_flash_f3,
    "seek_test": _explain_seek_test,
    "speed_graph": _explain_speed_graph,
    "read_zones": _explain_read_zones,
    "interface_test": _explain_interface_test,
    "error_log": _explain_error_log,
    "fs_check": _explain_fs,
    "fs_repair": _explain_fs,
    "firmware_check": _explain_firmware_check,
    "latency": _explain_latency,
    "remap": _explain_remap,
    "hw_reset": _explain_hw_reset,
}


# ---------------------------------------------------------------------------
# Публичный вход
# ---------------------------------------------------------------------------

def explain(row: dict) -> Explained:
    """Строка из ``HistoryStore.checks()`` -> понятный отчёт.

    Никогда не падает: битая строка -> отчёт с вердиктом ``info``.
    """
    if not isinstance(row, dict):
        row = {}
    metrics = row.get("metrics")
    if not isinstance(metrics, dict) or not metrics:
        ex = _empty_explained(row)
        metrics = {}
    else:
        fn = _EXPLAINERS.get(str(row.get("kind") or ""), _explain_generic)
        try:
            ex = fn(row, metrics)
        except Exception:  # расшифровка не должна ломать экран
            ex = _broken_explained(row, metrics)
    ex.metrics = metrics
    if not ex.estimated_date:
        ex.estimated_date = bool(
            row.get("date_estimated") or metrics.get("date_estimated")
            or row.get("source") == "disk")
    return ex


def compare(now: Explained, prev_row: dict) -> list:
    """Сравнить свежий отчёт с прошлой проверкой того же вида.

    Возвращает ``[(MetricLine, было, стало, "better"|"worse"|"same")]``
    для строк с непустым ``key``, у которых то же числовое поле есть в
    ``prev_row["metrics"]`` (вложенные словари разворачиваются так же,
    как в ``check_recorder.diff_latest``). Показатели без направления
    ``worse_if`` пропускаются — «лучше/хуже» для них не определено.
    """
    if not isinstance(prev_row, dict):
        return []
    prev_metrics = prev_row.get("metrics")
    prev_flat = _flat(prev_metrics if isinstance(prev_metrics, dict) else {})
    if not prev_flat:
        return []
    now_flat = _flat(now.metrics)
    out = []
    for section in now.sections:
        for line in section.lines:
            if not line.key or not line.worse_if:
                continue
            if line.key not in prev_flat or line.key not in now_flat:
                continue
            prev_v, now_v = prev_flat[line.key], now_flat[line.key]
            if now_v == prev_v:
                direction = "same"
            elif line.worse_if == "up":
                direction = "worse" if now_v > prev_v else "better"
            else:  # "down"
                direction = "worse" if now_v < prev_v else "better"
            out.append((line, _num_text(prev_v), _num_text(now_v), direction))
    return out


def places_section(now: Explained, prev_row: dict) -> Optional[Section]:
    """Какие участки поверхности остались, исчезли и появились.

    None — это не проверка поверхности, в одной из записей нет адресов
    или участки разного размера.
    """
    cur = surface_places.unpack(now.metrics)
    old = surface_places.unpack((prev_row or {}).get("metrics"))
    if cur is None or old is None or cur["block"] != old["block"]:
        return None
    # участок, где теперь есть нечитаемый сектор, нормальным не стал
    broken = {b - b % cur["block"] for b in cur["bad"]}
    lines = []
    for label, found, state in (
            (_("Остались медленными"), cur["slow"] & old["slow"], "warn"),
            (_("Стали нормальными"),
             old["slow"] - cur["slow"] - broken, "ok"),
            (_("Появились новые медленные"), cur["slow"] - old["slow"], "warn"),
            (_("Новые нечитаемые секторы"), cur["bad"] - old["bad"], "fail")):
        value = "0" if not found else "{n}: ".format(n=len(found)) + _(
            "{list} ГБ").format(list=surface_places.positions(found))
        lines.append(MetricLine(label=label, value=value,
                                state=state if found else "ok"))
    return Section(title=_("Места на поверхности"),
                   state=_worst(*(ln.state for ln in lines)), lines=lines)
