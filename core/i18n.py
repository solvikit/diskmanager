"""core/i18n.py — Internationalization (i18n) support for DiskManager.

Public API:
    _()                     — translate a string
    ngettext()              — translate a plural string
    set_language(code)      — switch active language (requires app restart for UI)
    get_language()          — return active language code
    get_available_languages() — list of available language codes

Исходные строки — русские; языки перечислены в LANGUAGE_DISPLAY_NAMES,
"auto" берёт язык системы. Нет перевода — показывается английский текст.

Usage:
    from core.i18n import _
    label = _("Диагностика")

Adding a new language:
    1. Add its name to LANGUAGE_DISPLAY_NAMES
    2. Run scripts/i18n_update.py — creates the .po, compiles the .mo
    3. Add the help page: resources/help/<lang>.md

Notes:
    - Language is loaded once at startup from config.ini [ui] language=
    - Switching language requires application restart (acceptable for v1)
    - Module-level _() calls run at import, so the entry points choose the
      language before importing the rest of the program
"""

from __future__ import annotations

import gettext
import logging
import os
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DOMAIN = "diskmanager"

# Название на самом языке: его ищет в списке тот, кто не читает текущий.
LANGUAGE_DISPLAY_NAMES: dict[str, str] = {
    "en": "English",
    "ru": "Русский",
    "ar": "العربية",
    "cs": "Čeština",
    "de": "Deutsch",
    "es": "Español",
    "fr": "Français",
    "it": "Italiano",
    "ja": "日本語",
    "ko": "한국어",
    "pl": "Polski",
    "pt_BR": "Português (Brasil)",
    "tr": "Türkçe",
    "uk": "Українська",
    "zh_CN": "简体中文",
}
SUPPORTED_LANGUAGES: list[str] = list(LANGUAGE_DISPLAY_NAMES)
# Без пометки beta: ru, en и языки, прошедшие машинную проверку грамматики и
# орфографии (LanguageTool). Носители их не читали. У cs, ko, tr такой проверки
# нет, а для ja и zh_CN она почти не находит ошибок.
PROOFREAD_LANGUAGES = frozenset(
    {"ru", "en", "ar", "de", "es", "fr", "it", "pl", "pt_BR", "uk"})
LANGUAGE_CHOICES: list[tuple[str, str]] = [
    (code, name if code in PROOFREAD_LANGUAGES else f"{name} — beta")
    for code, name in LANGUAGE_DISPLAY_NAMES.items()
]
RTL_LANGUAGES = frozenset({"ar"})
SOURCE_LANGUAGE = "ru"    # язык строк в коде
DEFAULT_LANGUAGE = "en"   # если язык системы не поддерживается

# Locate the locales/ directory relative to this file:
#   core/i18n.py  →  ../locales/
_LOCALES_DIR = Path(__file__).resolve().parent.parent / "locales"

# ---------------------------------------------------------------------------
# Internal state
# ---------------------------------------------------------------------------

_current_language: str = SOURCE_LANGUAGE
_translation: gettext.GNUTranslations | gettext.NullTranslations | None = None


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _match_language(tag: str) -> str | None:
    """`de_AT.UTF-8@euro` -> `de`, `pt_PT` -> `pt_BR`; None — такого языка нет."""
    code = tag.split(".")[0].split("@")[0].replace("-", "_")
    parts = code.split("_")
    lang = parts[0].lower()
    if lang == "zh":
        # Традиционное письмо — другой перевод, упрощённым его не заменяем.
        traditional = {"TW", "HK", "MO", "HANT"} & {p.upper() for p in parts[1:]}
        return None if traditional else "zh_CN"
    if lang == "pt":
        return "pt_BR"
    return lang if lang in SUPPORTED_LANGUAGES else None


def detect_system_language() -> str:
    """Язык системы в порядке GNU gettext; неизвестный — английский."""
    env = os.environ.get
    # LANGUAGE не действует при локали C/POSIX — так же делает сам gettext.
    base = env("LC_ALL") or env("LC_MESSAGES") or env("LANG") or ""
    tags = [] if base.split(".")[0] in ("", "C", "POSIX") else [
        *(env("LANGUAGE") or "").split(":"), base]
    for tag in filter(None, tags):
        code = _match_language(tag)
        if code:
            return code
    return DEFAULT_LANGUAGE


def _load_translation(lang: str) -> gettext.GNUTranslations | gettext.NullTranslations:
    """Load a GNUTranslations object for *lang*.

    Returns NullTranslations (identity) if .mo file is not found.
    """
    if not _LOCALES_DIR.exists():
        logger.debug("i18n: locales dir not found: %s", _LOCALES_DIR)
        return gettext.NullTranslations()

    try:
        t = gettext.translation(
            domain=DOMAIN,
            localedir=str(_LOCALES_DIR),
            languages=[lang],
        )
        logger.debug("i18n: loaded translation for lang=%r from %s", lang, _LOCALES_DIR)
        if lang not in (SOURCE_LANGUAGE, DEFAULT_LANGUAGE):
            t.add_fallback(_load_translation(DEFAULT_LANGUAGE))
        return t
    except FileNotFoundError:
        logger.debug("i18n: no .mo file for lang=%r, using NullTranslations", lang)
        return gettext.NullTranslations()
    except Exception as exc:
        logger.warning("i18n: failed to load translation for lang=%r: %s", lang, exc)
        return gettext.NullTranslations()


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def set_language(lang_code: str) -> None:
    """Set the active language.

    Args:
        lang_code: ISO 639-1 code ("ru", "en") or "auto" to detect from system.

    Note: Changes take effect immediately for subsequent _() calls.
          UI widgets already rendered will NOT update — restart required.
    """
    global _current_language, _translation

    if lang_code == "auto":
        lang_code = detect_system_language()

    if lang_code not in SUPPORTED_LANGUAGES:
        logger.warning(
            "i18n: unsupported language %r, falling back to %r",
            lang_code, DEFAULT_LANGUAGE,
        )
        lang_code = DEFAULT_LANGUAGE

    _current_language = lang_code
    _translation = _load_translation(lang_code)
    logger.info("i18n: active language set to %r", lang_code)


def get_language() -> str:
    """Return the currently active language code."""
    return _current_language


def is_rtl() -> bool:
    """Активный язык пишется справа налево."""
    return _current_language in RTL_LANGUAGES


def get_available_languages() -> list[str]:
    """Return list of language codes that have a compiled .mo file available.

    Always includes DEFAULT_LANGUAGE even if its .mo is missing
    (identity fallback is used in that case).
    """
    available: list[str] = []
    for lang in SUPPORTED_LANGUAGES:
        mo_path = _LOCALES_DIR / lang / "LC_MESSAGES" / f"{DOMAIN}.mo"
        if mo_path.exists():
            available.append(lang)

    if DEFAULT_LANGUAGE not in available:
        available.insert(0, DEFAULT_LANGUAGE)

    return available


def _(message: str) -> str:
    """Translate *message* using the active language.

    Returns *message* unchanged if no translation is available.
    """
    global _translation
    if _translation is None:
        _translation = _load_translation(_current_language)
    # gettext("") отдаёт служебный заголовок .po
    return _translation.gettext(message) if message else ""


def N_(message: str) -> str:
    """Пометить строку для перевода: сам перевод — `_()` в месте показа."""
    return message


def ngettext(singular: str, plural: str, n: int) -> str:
    """Translate a plural-aware message.

    Args:
        singular: Singular form (n == 1).
        plural:   Plural form (n != 1).
        n:        The count determining which form to use.
    """
    global _translation
    if _translation is None:
        _translation = _load_translation(_current_language)
    return _translation.ngettext(singular, plural, n)
