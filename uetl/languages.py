"""Language names and normalization shared by the GUI, CLI, and backends."""
from __future__ import annotations

import os
import sys

LANGUAGES = {
    "en": "English",
    "ja": "Japanese",
    "pt-BR": "Brazilian Portuguese",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "ru": "Russian",
    "ko": "Korean",
    "zh-CN": "Simplified Chinese",
}

# Interface languages the window ships with, in menu order.
UI_LANGUAGES = ("en", "zh-CN", "ko", "es", "pt-BR", "fr", "de", "it", "ru")

SOURCE_LANGUAGES = {
    code: LANGUAGES[code]
    for code in ("ja", "zh-CN", "ko", "en")
}

# More languages to translate into, offered only when "experimental_languages" is on (Tools tab).
# Only Google and the AI on your PC (Ollama or an OpenAI-compatible server) translate into them:
# the offline translator has no model for any of them. They are targets only: the mod recognizes
# the text of the SOURCE_LANGUAGES. Picker order: the order of this table.
EXPERIMENTAL_LANGUAGES = {
    "zh-TW": "Traditional Chinese",
    "pt-PT": "European Portuguese",
    "pl": "Polish",
    "tr": "Turkish",
    "th": "Thai",
    "vi": "Vietnamese",
    "id": "Indonesian",
    "uk": "Ukrainian",
    "nl": "Dutch",
    "cs": "Czech",
    "hu": "Hungarian",
    "ro": "Romanian",
    "sv": "Swedish",
    "da": "Danish",
    "fi": "Finnish",
    "nb": "Norwegian Bokmål",
    "el": "Greek",
    "bg": "Bulgarian",
    "ar": "Arabic",
    "he": "Hebrew",
    "hi": "Hindi",
    "ms": "Malay",
    "fil": "Filipino",
}

# Every language uetl can name: the regular ones and the experimental ones.
ALL_LANGUAGES = {**LANGUAGES, **EXPERIMENTAL_LANGUAGES}

# Names as the speakers write them, used by the language picker tiles.
NATIVE_NAMES = {
    "en": "English",
    "ja": "日本語",
    "pt-BR": "Português (Brasil)",
    "es": "Español",
    "fr": "Français",
    "de": "Deutsch",
    "it": "Italiano",
    "ru": "Русский",
    "ko": "한국어",
    "zh-CN": "简体中文",
    "zh-TW": "繁體中文",
    "pt-PT": "Português (Portugal)",
    "pl": "Polski",
    "tr": "Türkçe",
    "th": "ไทย",
    "vi": "Tiếng Việt",
    "id": "Bahasa Indonesia",
    "uk": "Українська",
    "nl": "Nederlands",
    "cs": "Čeština",
    "hu": "Magyar",
    "ro": "Română",
    "sv": "Svenska",
    "da": "Dansk",
    "fi": "Suomi",
    "nb": "Norsk bokmål",
    "el": "Ελληνικά",
    "bg": "Български",
    "ar": "العربية",
    "he": "עברית",
    "hi": "हिन्दी",
    "ms": "Bahasa Melayu",
    "fil": "Filipino",
}

_LANGUAGE_ALIASES = {
    "zh": "zh-CN",
    "chinese": "zh-CN",
    "chinese (simplified)": "zh-CN",
}

# Windows primary language ids -> interface language. Anything not listed here
# (Japanese, Polish, Turkish…) has no translation in the window and falls back
# to English.
_WINDOWS_PRIMARY_UI = {
    0x04: "zh-CN",  # Chinese, every variant
    0x07: "de",
    0x09: "en",
    0x0A: "es",
    0x0C: "fr",
    0x10: "it",
    0x12: "ko",
    0x16: "pt-BR",  # Portuguese, European included
    0x19: "ru",
}

# Language subtags from POSIX locale variables ("pt_BR.UTF-8") -> interface language.
_POSIX_SUBTAG_UI = {
    "en": "en",
    "zh": "zh-CN",
    "ko": "ko",
    "es": "es",
    "pt": "pt-BR",
    "fr": "fr",
    "de": "de",
    "it": "it",
    "ru": "ru",
}


def _windows_ui_langid() -> int | None:
    try:
        import ctypes

        return int(ctypes.windll.kernel32.GetUserDefaultUILanguage())
    except Exception:  # noqa: BLE001 - detection must never break startup
        return None


def _env_ui_tag() -> str:
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = (os.environ.get(name) or "").strip()
        if value and value not in ("C", "POSIX"):
            return value
    return ""


def system_ui_language(default: str = "en") -> str:
    """Interface language matching the operating system, or ``default``."""
    code = ""
    if sys.platform == "win32":
        langid = _windows_ui_langid()
        if langid is not None:
            code = _WINDOWS_PRIMARY_UI.get(langid & 0x3FF, "")
    if not code:
        tag = _env_ui_tag().split(".")[0].split("@")[0].replace("_", "-")
        code = _POSIX_SUBTAG_UI.get(tag.split("-")[0].lower(), "")
    if code in UI_LANGUAGES:
        return code
    return default if default in UI_LANGUAGES else "en"


def target_languages(experimental: bool = False) -> dict[str, str]:
    """The languages a game can be translated into; the experimental ones only when they are on."""
    return dict(ALL_LANGUAGES) if experimental else dict(LANGUAGES)


def native_name(value: str | None, default: str = "English") -> str:
    code = normalize_language_code(value, default)
    return NATIVE_NAMES.get(code, ALL_LANGUAGES.get(code, str(value or default)))


def normalize_language_code(value: str | None, default: str = "ja") -> str:
    text = str(value or default).strip()
    folded = text.casefold()
    if folded in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[folded]
    for code, name in ALL_LANGUAGES.items():
        if code.casefold() == folded or name.casefold() == folded:
            return code
    return text


def language_name(value: str | None, default: str = "English") -> str:
    text = str(value or default).strip()
    return ALL_LANGUAGES.get(normalize_language_code(text, default), text)
