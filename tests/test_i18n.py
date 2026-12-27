"""tests/test_i18n.py — Unit tests for core/i18n.py."""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock
import gettext

import pytest

# Ensure project root is on path
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import core.i18n as i18n_module
from core.i18n import (
    _,
    ngettext,
    set_language,
    get_language,
    get_available_languages,
    SUPPORTED_LANGUAGES,
    DEFAULT_LANGUAGE,
    LANGUAGE_DISPLAY_NAMES,
    DOMAIN,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _reset_i18n(lang: str = i18n_module.SOURCE_LANGUAGE) -> None:
    """Reset internal i18n state to a known baseline."""
    i18n_module._current_language = lang
    i18n_module._translation = None


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

class TestConstants:
    def test_domain(self):
        assert DOMAIN == "diskmanager"

    def test_supported_languages_contains_ru_en(self):
        assert "ru" in SUPPORTED_LANGUAGES
        assert "en" in SUPPORTED_LANGUAGES

    def test_default_language_is_en(self):
        assert DEFAULT_LANGUAGE == "en"

    def test_display_names_keys_match_supported(self):
        for lang in SUPPORTED_LANGUAGES:
            assert lang in LANGUAGE_DISPLAY_NAMES

    def test_only_proofread_languages_have_no_beta_mark(self):
        plain = {c for c, label in i18n_module.LANGUAGE_CHOICES
                 if "beta" not in label}
        assert plain == {"ru", "en", "ar", "de", "es", "fr", "it", "pl", "pt_BR", "uk"}

    def test_locales_dir_attribute_exists(self):
        assert hasattr(i18n_module, "_LOCALES_DIR")
        assert isinstance(i18n_module._LOCALES_DIR, Path)


# ---------------------------------------------------------------------------
# get_language / set_language
# ---------------------------------------------------------------------------

class TestGetSetLanguage:
    def setup_method(self):
        _reset_i18n()

    def teardown_method(self):
        _reset_i18n()

    def test_get_language_before_set_is_source(self):
        assert get_language() == i18n_module.SOURCE_LANGUAGE

    def test_set_language_ru(self):
        set_language("ru")
        assert get_language() == "ru"

    def test_set_language_en(self):
        set_language("en")
        assert get_language() == "en"

    def test_set_language_unsupported_falls_back_to_default(self):
        set_language("zz")
        assert get_language() == DEFAULT_LANGUAGE

    def test_set_language_auto_resolves_to_supported_or_default(self):
        set_language("auto")
        lang = get_language()
        assert lang in SUPPORTED_LANGUAGES

    def test_auto_falls_back_to_english_on_unsupported_locale(self):
        """Системный язык не из SUPPORTED → английский, не русский."""
        from unittest.mock import patch
        env = {"LANGUAGE": "", "LANG": "sw_KE.UTF-8", "LC_ALL": "", "LC_MESSAGES": ""}
        with patch.dict(os.environ, env, clear=False):
            set_language("auto")
        assert get_language() == "en"

    def test_set_language_updates_translation_object(self):
        i18n_module._translation = None
        set_language("ru")
        assert i18n_module._translation is not None

    def test_set_language_twice(self):
        set_language("en")
        set_language("ru")
        assert get_language() == "ru"


# ---------------------------------------------------------------------------
# _() translation function
# ---------------------------------------------------------------------------

class TestTranslateFunction:
    def setup_method(self):
        _reset_i18n()

    def teardown_method(self):
        _reset_i18n()

    def test_returns_string(self):
        result = _("Hello")
        assert isinstance(result, str)

    def test_identity_when_no_mo_file(self):
        """When no .mo file is present, _() must return the original string."""
        with patch.object(i18n_module, "_LOCALES_DIR", Path("/nonexistent/locales")):
            i18n_module._translation = None
            result = _("SomeUniqueString_XYZ")
        assert result == "SomeUniqueString_XYZ"

    def test_lazy_loads_translation_on_first_call(self):
        i18n_module._translation = None
        _ ("test")
        assert i18n_module._translation is not None

    def test_uses_existing_translation_object(self):
        mock_t = MagicMock(spec=gettext.NullTranslations)
        mock_t.gettext.return_value = "translated"
        i18n_module._translation = mock_t
        result = _("original")
        assert result == "translated"
        mock_t.gettext.assert_called_once_with("original")

    def test_empty_string(self):
        result = _("")
        assert isinstance(result, str)


# ---------------------------------------------------------------------------
# ngettext
# ---------------------------------------------------------------------------

class TestNgettext:
    def setup_method(self):
        _reset_i18n()

    def teardown_method(self):
        _reset_i18n()

    def test_returns_singular_for_n1_when_no_mo(self):
        with patch.object(i18n_module, "_LOCALES_DIR", Path("/nonexistent/locales")):
            i18n_module._translation = None
            result = ngettext("one disk", "many disks", 1)
        assert result == "one disk"

    def test_returns_plural_for_n2_when_no_mo(self):
        with patch.object(i18n_module, "_LOCALES_DIR", Path("/nonexistent/locales")):
            i18n_module._translation = None
            result = ngettext("one disk", "many disks", 2)
        assert result == "many disks"

    def test_uses_translation_object(self):
        mock_t = MagicMock(spec=gettext.NullTranslations)
        mock_t.ngettext.return_value = "много дисков"
        i18n_module._translation = mock_t
        result = ngettext("one disk", "many disks", 5)
        assert result == "много дисков"
        mock_t.ngettext.assert_called_once_with("one disk", "many disks", 5)


# ---------------------------------------------------------------------------
# get_available_languages
# ---------------------------------------------------------------------------

class TestGetAvailableLanguages:
    def test_returns_list(self):
        result = get_available_languages()
        assert isinstance(result, list)

    def test_always_contains_default_language(self):
        result = get_available_languages()
        assert DEFAULT_LANGUAGE in result

    def test_returns_subset_of_supported(self):
        result = get_available_languages()
        for lang in result:
            assert lang in SUPPORTED_LANGUAGES

    def test_with_no_locales_dir_returns_default_only(self):
        with patch.object(i18n_module, "_LOCALES_DIR", Path("/nonexistent/locales")):
            result = get_available_languages()
        assert DEFAULT_LANGUAGE in result

    def test_with_mock_mo_files(self, tmp_path):
        """If .mo files exist, they should appear in available languages."""
        for lang in ["ru", "en"]:
            mo_dir = tmp_path / lang / "LC_MESSAGES"
            mo_dir.mkdir(parents=True)
            (mo_dir / f"{DOMAIN}.mo").write_bytes(b"")  # empty placeholder
        with patch.object(i18n_module, "_LOCALES_DIR", tmp_path):
            result = get_available_languages()
        for lang in ["ru", "en"]:
            assert lang in result


# ---------------------------------------------------------------------------
# detect_system_language
# ---------------------------------------------------------------------------

class TestDetectSystemLanguage:
    @pytest.mark.parametrize("env, expected", [
        ({"LANG": "ru_RU.UTF-8"}, "ru"),
        ({"LANG": "en_US.UTF-8", "LANGUAGE": "de:en"}, "de"),
        ({"LANG": "en_US.UTF-8", "LANGUAGE": "sw:uk"}, "uk"),
        ({"LANG": "fr_CA.UTF-8@euro"}, "fr"),
        ({"LANG": "pt_PT.UTF-8"}, "pt_BR"),
        ({"LANG": "zh_CN.UTF-8"}, "zh_CN"),
        ({"LANG": "zh_TW.UTF-8"}, "en"),
        ({"LANG": "ar_EG.UTF-8"}, "ar"),
        ({"LANG": "ru_RU.UTF-8", "LC_ALL": "ja_JP.UTF-8"}, "ja"),
        ({"LANG": "sw_KE.UTF-8"}, "en"),
        ({"LANG": "C.UTF-8", "LANGUAGE": "de"}, "en"),
        ({}, "en"),
    ])
    def test_table(self, monkeypatch, env, expected):
        for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
            monkeypatch.delenv(name, raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        assert i18n_module.detect_system_language() == expected


# ---------------------------------------------------------------------------
# _load_translation
# ---------------------------------------------------------------------------

class TestLoadTranslation:
    def test_returns_null_translations_when_no_locales_dir(self):
        with patch.object(i18n_module, "_LOCALES_DIR", Path("/nonexistent/locales")):
            t = i18n_module._load_translation("ru")
        assert isinstance(t, gettext.NullTranslations)

    def test_returns_null_translations_when_no_mo_file(self, tmp_path):
        with patch.object(i18n_module, "_LOCALES_DIR", tmp_path):
            t = i18n_module._load_translation("ru")
        assert isinstance(t, gettext.NullTranslations)

    def test_loads_real_mo_if_present(self):
        """If a real .mo file exists in the project locales/, load it."""
        locales_dir = i18n_module._LOCALES_DIR
        mo_path = locales_dir / "ru" / "LC_MESSAGES" / f"{DOMAIN}.mo"
        if not mo_path.exists():
            pytest.skip("No compiled .mo file present — run msgfmt first")
        t = i18n_module._load_translation("ru")
        assert isinstance(t, gettext.GNUTranslations)


# ---------------------------------------------------------------------------
# Integration: set_language + _() with real .mo files
# ---------------------------------------------------------------------------

class TestIntegrationWithMoFiles:
    def setup_method(self):
        _reset_i18n()

    def teardown_method(self):
        _reset_i18n()

    def test_ru_translation_loaded_when_mo_present(self):
        locales_dir = i18n_module._LOCALES_DIR
        mo_path = locales_dir / "ru" / "LC_MESSAGES" / f"{DOMAIN}.mo"
        if not mo_path.exists():
            pytest.skip("No compiled .mo file — run msgfmt first")
        set_language("ru")
        # Russian msgid == msgstr, so translation returns the original string
        result = _("Состояние дисков")
        assert isinstance(result, str)
        assert result == "Состояние дисков"

    def test_en_translation_loaded_when_mo_present(self):
        locales_dir = i18n_module._LOCALES_DIR
        mo_path = locales_dir / "en" / "LC_MESSAGES" / f"{DOMAIN}.mo"
        if not mo_path.exists():
            pytest.skip("No compiled .mo file — run msgfmt first")
        set_language("en")
        result = _("Состояние дисков")
        assert isinstance(result, str)
        # English translation should differ from Russian source
        assert result == "Disk Status"


# ---------------------------------------------------------------------------
# Permission-hint strings introduced for plain-language tray/dialog hints
# (audit 10.0 fix: these must be translated in the en catalog, not fall back
# to Russian source)
# ---------------------------------------------------------------------------


class TestPermissionHintTranslations:
    NEW_MSGIDS = [
        "Нет данных SMART: нужны права администратора",
        "Нет данных SMART: нет прав на чтение",
        "Подсказка: программе нужны права администратора для чтения SMART",
        "Подсказка: нет прав на чтение SMART — проверьте настройку прав",
        ", нужны права администратора",
        ", нет прав на чтение SMART",
        "SMART: нужны права администратора",
        "SMART: нет прав на чтение",
    ]

    @pytest.fixture()
    def en_catalog(self):
        return gettext.translation(
            DOMAIN, localedir=_ROOT / "locales", languages=["en"]
        )

    @pytest.mark.parametrize("msgid", NEW_MSGIDS)
    def test_en_translation_exists(self, en_catalog, msgid):
        translated = en_catalog.gettext(msgid)
        assert translated != msgid, f"no en translation for {msgid!r}"
