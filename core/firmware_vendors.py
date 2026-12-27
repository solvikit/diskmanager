"""core/firmware_vendors.py — где искать прошивку, если её нет в LVFS/fwupd.

Версий оттуда получить нельзя (у производителей нет открытого API) — только
указать официальную утилиту и страницу. URL проверены поиском 2026-12-17;
shortcut: список вручную, при смене адресов обновлять здесь.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from core.i18n import N_


@dataclass(frozen=True)
class VendorFirmwareHint:
    vendor: str
    tool: str
    url: str


# (токены в модели/вендоре в верхнем регистре, подсказка). Порядок важен: частные раньше общих.
_VENDORS = (
    (("SAMSUNG",), VendorFirmwareHint("Samsung", "Samsung Magician",
        "https://semiconductor.samsung.com/consumer-storage/support/tools/")),
    (("XPG", "ADATA"), VendorFirmwareHint("ADATA / XPG", "XPG SSD Toolbox",
        "https://www.xpg.com/us/ssdtoolbox")),
    (("GIGABYTE", "AORUS"), VendorFirmwareHint("GIGABYTE", N_("SSD Toolbox (страница поддержки модели)"),
        "https://www.gigabyte.com/Support/Utility/PC-Components")),
    (("SOLIDIGM",), VendorFirmwareHint("Solidigm", "Solidigm Storage Tool",
        "https://www.solidigm.com/support-page/drivers-downloads/ka-00085.html")),
    (("HYNIX",), VendorFirmwareHint("SK hynix", N_("Drive Manager / прошивки"),
        "https://ssd.skhynix.com/download/")),
    (("KINGSTON",), VendorFirmwareHint("Kingston", "Kingston SSD Manager",
        "https://www.kingston.com/en/support/technical/ksm-firmware-update")),
    (("CRUCIAL", "MICRON"), VendorFirmwareHint("Crucial / Micron", "Storage Executive",
        "https://www.crucial.com/support/ssd-support")),
    (("SANDISK", "WDC", "WD ", "WESTERN DIGITAL"), VendorFirmwareHint("Western Digital / SanDisk",
        N_("SanDisk Dashboard (SSD) / страница поддержки WD"), "https://www.westerndigital.com/support")),
    (("SEAGATE",), VendorFirmwareHint("Seagate", N_("Поиск прошивки по серийному номеру"),
        "https://www.seagate.com/support/downloads/")),
)


def vendor_firmware_hint(model: str, vendor: str = "") -> Optional[VendorFirmwareHint]:
    text = f"{model} {vendor}".upper().strip()
    words = text.split()
    for tokens, hint in _VENDORS:
        if any(t in text for t in tokens):
            return hint
    # Seagate: модели ST500DM002… — токен «ST<цифра>» в начале слова
    if any(w.startswith("ST") and len(w) > 2 and w[2].isdigit() for w in words):
        return _VENDORS[-1][1]
    # WD HDD: WD10EALX, WD5003AZEX (без пробела после WD)
    if any(w.startswith("WD") and len(w) > 2 and w[2].isdigit() for w in words):
        return next(h for t, h in _VENDORS if "SANDISK" in t)
    return None
