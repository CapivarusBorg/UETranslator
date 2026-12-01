"""Everything derived from a game profile, in one place.

The CLI, the GUI, the ``play`` process started by the shortcut and the image
tool must agree on *where* a profile keeps its files and *how* it translates.
Before this module each of them had its own copy of these rules and they had
drifted apart (the GUI ignored ``mod_dir``, the image tool had another default
store path and ignored the per-profile image backend). New code that needs a
path or a translator for a profile should call these helpers.

Two layers live here: :class:`GameProfile`, the fields a profile in the config
may hold, and :class:`Game`, one profile with its paths already resolved
(:func:`game`). Everything else (also ``installer`` and the ``cli``) asks them.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from typing import Callable

from . import opus_model, paths
from .ai import create_translator
from .messages import msg
from .defaults import (
    DEFAULT_BATCH,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_NUM_CTX,
    DEFAULT_NUM_PREDICT,
    DEFAULT_SPLIT_LINES,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    DEFAULT_UI_LANG,
    DEFAULT_URL,
    SETTING_DEFAULTS,
    SETTING_RANGES,
    setting_number,
)
from .translator_base import BaseTranslator

_WARNED_SETTINGS: set = set()  # (key, value) already said by translate_options

DEFAULT_STORE = "translations.json"
MOD_NAME = "uetl_translator"
#: UE4SS working directory: the one that has this file (the only criterion; see :func:`ue4ss_dir_for_dir`).
UE4SS_SETTINGS = "UE4SS-settings.ini"
#: The UE4SS injector, next to the game executable; when turned off, it becomes ``.uetl-off``.
UE4SS_DLL = "dwmapi.dll"
UE4SS_DLL_OFF = UE4SS_DLL + ".uetl-off"
#: The file that makes UE4SS load the mod.
MOD_ENTRY = os.path.join("scripts", "main.lua")


def _num(value, default):
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def title(game: dict) -> str:
    """The name the player gave the game when adding it ("Hollow Tale"); "" in a profile saved before
    titles existed (the screen then shows the slug). The slug stays the profile's id."""
    value = game.get("title") if isinstance(game, dict) else ""
    return value.strip() if isinstance(value, str) else ""


def languages(game: dict) -> tuple[str, str]:
    """(source, target) language codes of a profile."""
    return game.get("source_lang") or "ja", game.get("lang") or "en"


@dataclass(frozen=True)
class GameProfile:
    """Every field a profile in ``uetl.config.json`` can hold (nothing else is read).

    An empty value means "not set" and the default of the field applies, except
    for ``style``: an empty style is a choice (no style guide), an absent one
    means the profile is older than per-game styles and inherits the global one.
    """

    #: The game's ``.exe`` (``Binaries/Win64/...-Shipping.exe``); the folder it is in holds UE4SS.
    game_exe: str = ""
    #: Launcher that starts the game when the ``.exe`` is not the game itself (Steam/Epic).
    launcher_exe: str = ""
    #: Process name that means "the game is open" (default: the ``.exe`` name).
    process: str = ""
    #: Engine version ("5.2"), written into ``UE4SS-settings.ini``.
    engine: str = ""
    #: The profile's ``translations.json`` (default: ``translations.json`` next to the config).
    store: str = ""
    #: Language of the text in the game.
    source_lang: str = "ja"
    #: Language it is translated into.
    lang: str = "en"
    #: Style guide of this game; ``None`` = absent (inherits the old ``translation.style``).
    style: str | None = None
    #: In-game key that scans the screen for images; ``None`` = the default one (F8).
    image_key: str | None = None
    #: When the game was launched or chosen last (only used to order the list).
    last_used: float | None = None
    #: Image translation: ``backend``, ``model``, ``url`` and ``alpha_rules``.
    images: dict = field(default_factory=dict)
    #: Translate the options of drop-down lists (on unless the profile says ``false``).
    translate_combos: bool = True
    #: A widget whose font lacks the target letters gets the engine font (off unless ``true``).
    font_fallback: bool = False

    @classmethod
    def from_dict(cls, data: dict | None) -> "GameProfile":
        """Read a profile from the config, ignoring unknown keys and unset values."""
        known = {item.name for item in fields(cls)}
        values = {
            key: value
            for key, value in (data or {}).items()
            if key in known and value is not None and (value != "" or key == "style")
        }
        return cls(**values)

    def to_dict(self) -> dict:
        """The profile as a config entry: every field that has a value (its default when unset).

        ``None`` fields (unset ``image_key``, ``last_used``, an absent ``style``) stay out,
        so writing this back keeps "absent" meaning "not set".
        """
        return {key: value for key, value in asdict(self).items() if value is not None}

    @property
    def pair(self) -> tuple[str, str]:
        """(source, target) language codes."""
        return self.source_lang or "ja", self.lang or "en"


@dataclass(frozen=True)
class Game:
    """One profile with its paths resolved once (:func:`game`).

    The audit's rule 3: nothing outside this class builds a game path. The dot
    checks below are the questions the GUI, the CLI and the diagnostics ask.
    """

    slug: str
    profile: GameProfile
    exe: str
    exe_dir: str
    ue4ss_dir: str
    mod_dir: str
    store: str
    images: str

    @property
    def pair(self) -> tuple[str, str]:
        return self.profile.pair

    def mod_installed(self) -> bool:
        return os.path.isfile(os.path.join(self.mod_dir, MOD_ENTRY))

    def ue4ss_installed(self) -> bool:
        return os.path.isfile(os.path.join(self.exe_dir, UE4SS_DLL))

    def ue4ss_disabled(self) -> bool:
        return os.path.isfile(os.path.join(self.exe_dir, UE4SS_DLL_OFF))

    def mod_flag(self) -> str:
        """Path of the ``enabled.txt`` that makes the UE4SS load the mod.

        It is in the mod folder, ``<ue4ss>/Mods/<name>``: where the installer puts the mod and where
        ``installer.set_mod_enabled`` writes it.
        """
        return os.path.join(mod_dir_in(self.ue4ss_dir), "enabled.txt")


def ue4ss_dir_for_dir(exe_dir: str) -> str:
    """UE4SS working directory: ``ue4ss\\`` when that is the folder with the ``.ini``, else the ``.exe`` folder.

    UE4SS v4 unpacks itself into ``ue4ss\\`` and works from there; older versions
    work from the ``.exe`` folder. The ``.ini`` is what tells them apart - a bare
    ``ue4ss\\`` folder without it is not a working install, so it does not count.
    """
    nested = os.path.join(exe_dir or "", "ue4ss")
    if os.path.isfile(os.path.join(nested, UE4SS_SETTINGS)):
        return nested
    return exe_dir or ""


def ue4ss_dir_for_exe(exe: str) -> str:
    """Same rule, for a game given by its ``.exe`` (a game not in the config yet)."""
    return ue4ss_dir_for_dir(os.path.dirname(exe or ""))


def mod_dir_in(ue4ss: str, name: str = MOD_NAME) -> str:
    """Folder of a mod inside a UE4SS working directory (uetl's own by default)."""
    return os.path.join(ue4ss, "Mods", name)


def mods_txt_in(ue4ss: str) -> str:
    """The ``Mods/mods.txt`` of a UE4SS working directory (the list of mods it loads)."""
    return os.path.join(ue4ss, "Mods", "mods.txt")


def mod_dir_for_exe(exe: str) -> str:
    """Default mod folder of a game given by its ``.exe``."""
    return mod_dir_in(ue4ss_dir_for_exe(exe))


def game(slug: str, data: dict | None) -> Game:
    """Resolve one profile into the paths every other module asks for."""
    profile = GameProfile.from_dict(data)
    exe = profile.game_exe
    exe_dir = os.path.dirname(exe)
    work = ue4ss_dir_for_dir(exe_dir)
    mod = mod_dir_in(work)
    return Game(
        slug=slug,
        profile=profile,
        exe=exe,
        exe_dir=exe_dir,
        ue4ss_dir=work,
        mod_dir=mod,
        store=paths.abs_path(profile.store or DEFAULT_STORE),
        images=os.path.join(mod, "images"),
    )


def game_for_exe(exe: str) -> Game:
    """A game given only by its ``.exe`` (detection, process list: not in the config yet)."""
    return game("", {"game_exe": exe})


def process_names(data: dict) -> set[str]:
    """The process names (casefolded) that mean "this game is open": its ``process`` and its ``.exe``.

    AP22: the one rule for every "is the game open?" of the interface. A profile whose
    ``process`` is not the name of its ``.exe`` counts as open when either one runs.
    """
    names = {os.path.basename(str(data.get("process") or "")).casefold(),
             os.path.basename(str(data.get("game_exe") or "")).casefold()}
    names.discard("")
    return names


def store_path(data: dict) -> str:
    """Absolute path of the profile's ``translations.json``."""
    return game("", data).store


def ue4ss_dir(data: dict) -> str:
    """UE4SS working directory (where ``Mods/`` and ``UE4SS-settings.ini`` live)."""
    return game("", data).ue4ss_dir


def mod_dir(data: dict) -> str:
    """Folder of the ``uetl_translator`` mod: always ``<ue4ss>/Mods/uetl_translator``."""
    return game("", data).mod_dir


def images_dir(data: dict) -> str:
    """Folder the image tool and the mod use for dumps, results and the cache."""
    return game("", data).images


def game_style(cfg: dict, game: dict | None) -> str:
    """The style guide of one game.

    Each profile keeps its own ``style``. Profiles from before that fall back to
    the old global ``translation.style`` until their style is saved once.
    """
    if game and "style" in game:
        return str(game.get("style") or "")
    return str((cfg.get("translation") or {}).get("style") or "")


def image_scan_key(game: dict | None) -> str:
    """The in-game key that scans the screen for images (F8 by default)."""
    from .bridge import DEFAULT_SCAN_KEY, SCAN_KEYS  # noqa: PLC0415

    key = str((game or {}).get("image_key") or "")
    return key if key in SCAN_KEYS else DEFAULT_SCAN_KEY


def font_fallback(game: dict | None) -> bool:
    """Whether a widget whose font lacks the target letters gets the engine font (off unless the profile says yes)."""
    return GameProfile.from_dict(game).font_fallback is True


def translate_combos(game: dict | None) -> bool:
    """Whether the options of drop-down lists are translated (on unless the profile says no)."""
    return GameProfile.from_dict(game).translate_combos is not False


def translate_options(cfg: dict, game: dict | None = None) -> dict:
    """Text-translation settings with defaults applied (temperature 0 stays 0).

    A number out of its range (``defaults.SETTING_RANGES``: a timeout of -5, a batch
    of 1e9, NaN) is not used: the default applies, said once per value (C14).
    """
    api = cfg.get("api") or {}
    tr = cfg.get("translation") or {}

    def number(key: str):
        raw = api.get(key)
        if raw is None or raw == "":
            return SETTING_DEFAULTS[key]
        value = setting_number(key, raw)
        if value is None:
            if (key, repr(raw)) not in _WARNED_SETTINGS:
                _WARNED_SETTINGS.add((key, repr(raw)))
                low, high, _kind = SETTING_RANGES[key]
                print(msg("log_config_out_of_range", key=key, value=repr(raw), low=low, high=high,
                          default=SETTING_DEFAULTS[key]))
            return SETTING_DEFAULTS[key]
        return value

    url, model, keep_alive = api.get("url"), api.get("model"), api.get("keep_alive")
    return {
        "backend": api.get("backend") or "ollama",
        "url": url if isinstance(url, str) and url else DEFAULT_URL,
        "model": model if isinstance(model, str) else "",
        "timeout": float(number("timeout")),
        "temperature": float(number("temperature")),
        "batch": int(number("batch")),
        "num_ctx": int(number("num_ctx")),
        "num_predict": int(number("num_predict")),
        "keep_alive": str(keep_alive or DEFAULT_KEEP_ALIVE),
        "split_lines": str(api.get("split_lines") or DEFAULT_SPLIT_LINES),
        "glossary": tr.get("glossary") or {},
        "style": game_style(cfg, game),
        "ui_lang": cfg.get("ui_lang") or DEFAULT_UI_LANG,
    }


# What uetl knows about a model family, by name without the tag (any quant).
# Measured: the E2B keeps the line breaks of a
# two-line text in 2 of 6 cases, the E4B (Light) in 4 of 6; the 12B models
# in 5 of 6. Models not listed here are trusted to keep them ("auto" = off).
# Opus-MT is not an LLM and always joins the lines of a text into one sentence
# ("はい\nいいえ" came out as "Yes. No."), so "auto" splits for it. Google stays
# as it is until it is measured.
MODEL_TRAITS: dict[str, dict] = {
    "hauhau-gemma4-e2b-aggressive": {"split_lines": True},
    "hf.co/hauhaucs/gemma-4-e2b-uncensored-hauhaucs-aggressive": {"split_lines": True},
    "hf.co/hauhaucs/gemma-4-e4b-uncensored-hauhaucs-aggressive": {"split_lines": True},
}
SPLIT_LINES_CHOICES = ("auto", "on", "off")


def model_traits(model: str) -> dict:
    base = (model or "").strip().casefold().split(":", 1)[0]
    return MODEL_TRAITS.get(base, {})


def split_lines_for(opts: dict) -> bool:
    """Translate each line of a multi-line text apart? Valid for every backend.

    "on" and "off" are the player's choice. "auto": Opus-MT yes, Google no, an
    Ollama/OpenAI model by what is known of it (MODEL_TRAITS).
    """
    choice = str(opts.get("split_lines") or "auto")
    if choice == "on":
        return True
    if choice == "off":
        return False
    backend = opts.get("backend")
    if backend == "opus_mt":
        return True
    if backend == "google":
        return False
    return bool(model_traits(opts.get("model") or "").get("split_lines"))


# "Retranslate everything" (game closed): bigger batches and room for them.
# Measured with the batch and speed runs: with the short-id
# format, 16-64 lines per request are safe on every suggested model, but the
# reply of 48+ lines no longer fits num_predict 1024.
BULK_MIN = {"batch": 24, "num_ctx": 8192, "num_predict": 4096}


def bulk_options(opts: dict) -> dict:
    """``opts`` raised to the bulk minimums (the user's bigger values stay)."""
    out = dict(opts)
    for key, value in BULK_MIN.items():
        out[key] = max(int(out.get(key) or 0), value)
    return out


def image_options(cfg: dict, game: dict) -> dict:
    """Like :func:`translate_options`, with the profile's image backend applied."""
    opts = dict(translate_options(cfg, game))
    image_cfg = game.get("images") or {}
    backend = image_cfg.get("backend") or "text"
    if backend != "text":
        opts["backend"] = backend
    if backend == "ollama":
        if image_cfg.get("model"):
            opts["model"] = image_cfg["model"]
        if image_cfg.get("url"):
            opts["url"] = image_cfg["url"]
    return opts


IMAGE_DATA_FILE = "images.json"
IMAGE_DATA_KEYS = ("glossary", "ocr_fixes", "ocr_whole_fixes", "combo_text", "alpha_rules")
_image_data_said: dict[str, str] = {}  # last complaint per file, so a pass does not repeat it


def _text_map(value) -> dict[str, str]:
    """The ``text -> text`` pairs of a JSON object (a non-empty key, a string value)."""
    if not isinstance(value, dict):
        return {}
    return {key: item for key, item in value.items() if isinstance(key, str) and key and isinstance(item, str)}


def image_data(game: dict, log=None) -> dict[str, dict[str, str]]:
    """What the image translation knows about one game, from ``images.json`` next to its store.

    ``glossary``: label -> rendering in the profile's target language (before the AI; there is no
    built-in glossary);
    ``ocr_fixes``: wrong text -> right text, anywhere in a block;
    ``ocr_whole_fixes``: same, only when it is the whole text of a block;
    ``combo_text``: option of a ComboBoxString -> rendering (sent to the mod as ``images/combo.lua``);
    ``alpha_rules``: ``ref`` pattern -> ``white_border`` forces the white-background pass for those
    textures (any other value leaves it to the image). The profile's ``images.alpha_rules`` in the
    config still counts and wins over the file.

    Always returns every key. A file that cannot be read gives no data and is said through ``log``
    (once per problem).
    """
    data: dict[str, dict[str, str]] = {key: {} for key in IMAGE_DATA_KEYS}
    path = os.path.join(os.path.dirname(store_path(game)), IMAGE_DATA_FILE)
    problems: list[str] = []
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
        except (OSError, ValueError) as exc:
            problems.append(msg("log_images_data_unreadable", path=path, error=exc))
        else:
            if not isinstance(loaded, dict):
                problems.append(msg("log_images_data_not_object", path=path))
            else:
                for key in IMAGE_DATA_KEYS:
                    if key in loaded and not isinstance(loaded[key], dict):
                        problems.append(msg("log_images_data_key_not_object", path=path, key=key))
                    data[key] = _text_map(loaded.get(key))
    cfg_rules = (game.get("images") or {}).get("alpha_rules")
    data["alpha_rules"] = {**data["alpha_rules"], **_text_map(cfg_rules)}
    message = "; ".join(problems)
    if _image_data_said.get(path, "") != message:
        _image_data_said[path] = message
        if message and log is not None:
            for problem in problems:  # Fase 8: a line each, so each has its code
                log(problem)
    return data


def translator_signature(cfg: dict, game: dict, *, images: bool = False) -> str:
    """Everything :func:`make_translator` reads, as text: two equal signatures build the same translator.

    A running bridge compares it to decide whether a save of the config means a new
    translator (model, backend, style, glossary, languages...) or only a change of
    the current game or of its ``last_used``.
    """
    opts = image_options(cfg, game) if images else translate_options(cfg, game)
    return json.dumps({"options": opts, "languages": languages(game)}, sort_keys=True,
                      ensure_ascii=False, default=str)


def make_translator(
    cfg: dict,
    game: dict,
    *,
    images: bool = False,
    dry_run: bool = False,
    log: Callable[[str], None] | None = print,
    overrides: dict | None = None,
    bulk: bool = False,
) -> BaseTranslator:
    """Build the translator a profile is configured for.

    ``overrides`` replaces option values (CLI flags such as ``--model``);
    ``None`` values are ignored.
    """
    opts = image_options(cfg, game) if images else translate_options(cfg, game)
    if bulk and opts.get("backend") == "ollama":
        opts = bulk_options(opts)
    for key, value in (overrides or {}).items():
        if value not in (None, ""):
            opts[key] = value
    source_lang, target_lang = languages(game)
    return create_translator(
        backend=opts["backend"],
        model_path=(
            opus_model.model_dir(source_lang, target_lang)
            if opts["backend"] == "opus_mt"
            else None
        ),
        url=opts["url"],
        model=opts["model"],
        timeout=float(opts["timeout"]),
        temperature=float(opts["temperature"]),
        batch=int(opts["batch"]),
        num_ctx=int(opts["num_ctx"]),
        num_predict=int(opts["num_predict"]),
        keep_alive=str(opts["keep_alive"]),
        glossary=opts["glossary"],
        split_lines=split_lines_for(opts),
        style=opts["style"],
        source_lang=source_lang,
        target_lang=target_lang,
        dry_run=dry_run,
        log=log,
    )
