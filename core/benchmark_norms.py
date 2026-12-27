"""core/benchmark_norms.py — W5.1: нормы скорости последовательного чтения.

Таблица «обычных» значений (МБ/с) по типу диска и подключению и чистая
функция ``judge(kind, transport, mbps)`` для итога бенчмарка словами.

Диапазоны сверены с публичными обзорами и спецификациями (2021–2026):

- HDD SATA (5400–7200 об/мин): 80–250 МБ/с.
  Toshiba P300 ~150 МБ/с (XSReviews),
  Hitachi Deskstar 7K4000 ~161 МБ/с чтение (StorageReview),
  WD RE 4TB ~171 МБ/с (Hardware Canucks).
  https://xsreviews.co.uk/reviews/toshiba-p300-3tb-hdd-review/
  https://www.storagereview.com/review/hitachi-deskstar-7k4000-review
- SSD SATA: 450–560 МБ/с (потолок шины SATA 6 Гбит/с).
  Samsung 870 EVO: 560 МБ/с заявлено, ~564 измерено.
  https://www.tomshardware.com/reviews/samsung-870-evo-sata-ssd-review-the-best-just-got-better
  https://www.tweaktown.com/reviews/9768/samsung-870-evo-1tb-sata-ssd/index.html
- NVMe PCIe 3.0: 1500–3500 МБ/с; PCIe 4.0: 3500–7400 МБ/с; PCIe 5.0: 7000–14500.
  Samsung 970 Pro до 3500; PCIe 4.0 диски ~5000–7000+ (TechSpot, Kingston),
  Gen 5 — до ~14000 (Kingston).
  https://www.techspot.com/review/1893-pcie-4-vs-pcie-3-ssd/
  https://www.kingston.com/en/blog/pc-performance/pcie-nvme-ssd-gen3-gen4-gen5-video
- USB 2.0: до ~40 МБ/с реально (480 Мбит/с теория); нижней границы нет —
  дешёвая флеш-память законно даёт 10–20 МБ/с, поэтому «медленно» не ставим.
  https://www.ssd-tester.com/usb_flash_drive_test.php
- USB 3.x: 100–450 МБ/с реально при 5 Гбит/с.
  https://scottiestech.info/2020/10/06/how-to-get-more-speed-from-your-usb-drives/
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.i18n import _

SYSFS = Path("/sys")


@dataclass(frozen=True)
class Norm:
    kind: str        # hdd | ssd | nvme | "*" (любой)
    transport: str   # sata | usb2 | usb3 | pcie3 | pcie4 | pcie5
    low: float       # МБ/с — ниже: «медленнее обычного»
    high: float      # МБ/с — верх диапазона (выше — тоже «нормально»)
    label: str       # короткое имя для пользователя, напр. "SSD SATA"


NORMS: tuple[Norm, ...] = (
    Norm("hdd",  "sata",   80,   250, "HDD SATA"),
    Norm("ssd",  "sata",  450,   560, "SSD SATA"),
    Norm("nvme", "pcie3", 1500,  3500, "NVMe PCIe 3.0"),
    Norm("nvme", "pcie4", 3500,  7400, "NVMe PCIe 4.0"),
    Norm("nvme", "pcie5", 7000, 14500, "NVMe PCIe 5.0"),
    Norm("*",    "usb2",     0,    40, "USB 2.0"),
    Norm("*",    "usb3",   100,   450, "USB 3.x"),
)

_KIND_ALIASES = {
    "hdd": "hdd", "ssd": "ssd", "nvme": "nvme",
    "usb_flash": "usb", "usb": "usb", "flash": "usb",
}

_TRANSPORT_ALIASES = {
    "sata": "sata", "ata": "sata",
    "usb2": "usb2", "usb20": "usb2",
    "usb3": "usb3", "usb30": "usb3", "usb31": "usb3", "usb32": "usb3",
    "usb": "usb",
    "nvme": "nvme",
    "pcie3": "pcie3", "pcie30": "pcie3", "gen3": "pcie3",
    "pcie4": "pcie4", "pcie40": "pcie4", "gen4": "pcie4",
    "pcie5": "pcie5", "pcie50": "pcie5", "gen5": "pcie5",
    "pcie6": "pcie5",  # ближайший якорь в таблице
}

_PCIE_LINK_SPEEDS = {
    "8.0": "pcie3", "16.0": "pcie4", "32.0": "pcie5", "64.0": "pcie5",
}


def _norm_kind(kind: str) -> str:
    return _KIND_ALIASES.get((kind or "").strip().lower(), "unknown")


def _norm_transport(transport: str) -> str:
    t = (transport or "").strip().lower().replace(" ", "").replace(".", "")
    # "PCIe4" / "pcie4.0" → "pcie4"/"pcie40" уже покрыты алиасами
    return _TRANSPORT_ALIASES.get(t, "")


def _find_norm(kind: str, transport: str) -> Norm | None:
    k, t = _norm_kind(kind), _norm_transport(transport)
    if t == "nvme":
        t = ""  # поколение PCIe неизвестно — честный unknown
    candidates = [(k, t), ("*", t)]
    if k in ("hdd", "ssd") and t == "" and not (transport or "").strip():
        # транспорт не задан вовсе: не-USB HDD/SSD почти всегда SATA
        candidates.append((k, "sata"))
    by_key = {(n.kind, n.transport): n for n in NORMS}
    for key in candidates:
        if key in by_key:
            return by_key[key]
    return None


# fio отдаёт bw в KiB/s; core/benchmark_manager делит на 1024 → значение
# в мебибайтах/с (MiB/s), а нормы выше — в десятичных МБ/с.
_MIB_TO_MB = 1_048_576 / 1_000_000

# Физический потолок линка, МБ/с: быстрее него интерфейс не пропустит.
# Замер выше предела значит, что fio --direct=1 был проигнорирован
# (FUSE/tmpfs/overlay) и цифра пришла из page cache, а не с диска.
_LINK_CAP = {
    "sata": 600,      # SATA III 6 Гбит/с
    "usb2": 60,       # 480 Мбит/с
    "usb3": 2500,     # USB 3.2 Gen2x2 20 Гбит/с — верхний край «usb3»
    "pcie3": 3940,    # PCIe 3.0 x4
    "pcie4": 7880,    # PCIe 4.0 x4
    "pcie5": 15760,   # PCIe 5.0 x4
}

# …и потолок самого носителя: шпиндель физически не читает быстрее
# ~300 МБ/с (пределы линейной плотности и оборотов), что бы ни
# пропускал интерфейс.
_KIND_CAP = {
    "hdd": 300,
}


def _range_text(low: float, high: float) -> str:
    if low > 0:
        return _("{lo}–{hi} МБ/с").format(lo=int(low), hi=int(high))
    return _("до {hi} МБ/с").format(hi=int(high))


def judge(kind: str, transport: str, mbps: float, *, mib: bool = False) -> tuple[str, str]:
    """Оценить скорость последовательного чтения.

    Возвращает (verdict, текст):
      verdict — "ok" | "slow" | "unknown";
      текст   — короткая фраза простым языком для показа рядом с цифрой.

    Нормы — в десятичных МБ/с, как в спецификациях производителей.
    ``mib=True`` означает, что *mbps* пришёл из fio (bw/1024) и на самом
    деле в MiB/s: сравнение идёт после перевода в десятичные МБ/с, а
    диапазон в тексте показывается в единицах аргумента — тогда цифра
    вердикта совпадает с колонкой таблицы результатов.
    """
    norm = _find_norm(kind, transport)
    if norm is None or mbps <= 0:
        return "unknown", _("нет эталона для этого типа диска")
    scale = _MIB_TO_MB if mib else 1.0
    mb = mbps * scale
    cap = _LINK_CAP.get(norm.transport)
    kind_cap = _KIND_CAP.get(_norm_kind(kind))
    if cap is None or (kind_cap is not None and kind_cap < cap):
        cap = kind_cap
    if cap is not None and mb > cap:
        return "suspicious", _(
            "выше предела интерфейса {label} — вероятно, "
            "замер пошёл через кэш, а не через диск"
        ).format(label=norm.label)
    rng = _range_text(norm.low / scale, norm.high / scale)
    if norm.low > 0 and mb < norm.low:
        return "slow", _("медленнее обычного для {label} (обычно {rng})").format(
            label=norm.label, rng=rng)
    return "ok", _("нормально для {label} (обычно {rng})").format(
        label=norm.label, rng=rng)


def _read_up(start: Path, filename: str, limit: int = 15) -> str:
    """Идти вверх по каталогам sysfs и прочитать первый файл *filename*."""
    cur = start
    for _ in range(limit):
        try:
            f = cur / filename
            if f.is_file():
                return f.read_text().strip()
        except OSError:
            pass
        parent = cur.parent
        if parent == cur:
            break
        cur = parent
    return ""


def transport_class(device: str, device_type: str = "", transport: str = "",
                    *, sysfs: Path = SYSFS) -> str:
    """Уточнить класс подключения по sysfs без root.

    Возвращает "sata" | "usb2" | "usb3" | "usb" | "pcie3" | "pcie4" | "pcie5"
    | "nvme" | "" — то, что принимает :func:`judge`.

    USB: файл ``speed`` у usb-устройства (480 → usb2, выше → usb3).
    NVMe: ``current_link_speed`` у PCI-устройства (8.0→pcie3, 16.0→pcie4, 32.0→pcie5).
    SATA: строка transport из снимка или «/ata» в пути sysfs.
    """
    name = Path(device).name
    if not name:
        return ""
    base = sysfs / "block" / name
    try:
        real = base.resolve()
    except OSError:
        real = base
    real_s = str(real)

    if "/usb" in real_s:
        speed_s = _read_up(real, "speed")
        try:
            return "usb3" if float(speed_s) > 480 else "usb2"
        except ValueError:
            return "usb"

    dt = (device_type or "").strip().lower()
    if dt == "nvme" or name.startswith("nvme"):
        link = _read_up(real, "current_link_speed")
        if link:
            return _PCIE_LINK_SPEEDS.get(link.split()[0], "nvme")
        return "nvme"

    if (transport or "").strip().lower() == "sata" or "/ata" in real_s:
        return "sata"
    if dt in ("hdd", "ssd"):
        return "sata"
    return ""
