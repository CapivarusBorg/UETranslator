"""Configuration with support for several games.

Format of ``uetl.config.json``. Each profile has exactly the fields of
``profiles.GameProfile`` (a test checks that this text, the
``uetl.config.example.json`` and the dataclass say the same thing)::

    {
      "current": "mygame",
      "games": {
        "mygame": {
          "game_exe": "D:\\\\Games\\\\MyGame\\\\Binaries\\\\Win64\\\\MyGame-Win64-Shipping.exe",
          "launcher_exe": "",
          "process": "MyGame-Win64-Shipping.exe",
          "engine": "5.2",
          "store": "profiles/mygame/translations.json",
          "source_lang": "ja",
          "lang": "en",
          "style": "",
          "image_key": "F8",
          "last_used": 0,
          "translate_combos": true,
          "font_fallback": false,
          "images": {}
        }
      },
      "api": { ... },
      "translation": { "style": "", "glossary": {} },
      "ui_lang": "en",
      "ui_mode": "simple",
      "experimental_languages": false
    }

``ui_mode`` is how much of the window shows: ``simple`` or ``advanced`` (missing or unknown:
``simple``, see :func:`ui_mode`). It is not in ``DEFAULTS``: a file without the key is one from
before the modes, and the window says once that it now opens in Simple (so no other save may
write the key for it). ``experimental_languages`` (Tools tab) shows in the selectors the languages of
``languages.EXPERIMENTAL_LANGUAGES``, which only Google and the AI on your PC translate.
``images`` holds the profile's image translation: ``backend`` (``text`` uses the text
one), ``model``, ``url`` and ``alpha_rules``. ``translate_combos`` (default ``true``)
translates the options of dropdown lists; ``font_fallback`` (default ``false``) swaps a
widget's font for the engine's font when it lacks the letters of the target language. An
empty value means "not set" and the field's default applies; the exception is ``style``,
where empty is a choice (no style guide) and a **missing** key means the profile is old
and inherits ``translation.style``. ``api`` and ``translation`` come from
``config.DEFAULTS`` (the numbers are in ``defaults.py``). Old configs (without
``games``) are migrated automatically.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time
from typing import Iterator

from .defaults import (
    DEFAULT_BATCH,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_NUM_CTX,
    DEFAULT_NUM_PREDICT,
    DEFAULT_SPLIT_LINES,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    DEFAULT_UI_LANG,
    DEFAULT_UI_MODE,
    DEFAULT_URL,
    FIRST_RUN_BACKEND,
    UI_MODES,
)
from . import fileio
from .fileio import write_atomic
from .languages import system_ui_language
from .store import store_lock

_EDITS = threading.local()  # the configs an edit() of this thread holds (a nested edit reuses them)

DEFAULTS: dict = {
    "current": "",
    "games": {},
    "api": {
        # A file without the key means Ollama (configs from before Google was the first-run
        # default). Only a config that does not exist yet starts with FIRST_RUN_BACKEND (load).
        "backend": "ollama",
        "url": DEFAULT_URL,
        "model": "",
        "timeout": DEFAULT_TIMEOUT,
        "batch": DEFAULT_BATCH,
        "temperature": DEFAULT_TEMPERATURE,
        "num_ctx": DEFAULT_NUM_CTX,
        "num_predict": DEFAULT_NUM_PREDICT,
        "keep_alive": DEFAULT_KEEP_ALIVE,
        "split_lines": DEFAULT_SPLIT_LINES,
    },
    "translation": {"style": "", "glossary": {}},
    "ui_lang": DEFAULT_UI_LANG,
    "experimental_languages": False,
}

# Keys that sat loose in the old config (before ``games``) and become a profile.
GAME_KEYS = ("game_exe", "process", "engine", "store", "source_lang", "lang")


def _deep_merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return slug or "game"


class ConfigError(ValueError):
    """``uetl.config.json`` cannot be used as it is: the text says where and why (C3).

    Nothing is ever written over a file that raised this: the person fixes it by
    hand, or deletes it to start over.
    """


def _read_file(path: str) -> dict:
    """The config file as a dict, or ``ConfigError`` with the place of the problem."""
    try:
        # utf-8-sig: Notepad and some editors put a byte order mark at the start when they save;
        # read_text waits out a writer swapping the file in (AP4)
        text = fileio.read_text(path, encoding="utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{path} is not UTF-8 text ({exc}); save it again as UTF-8") from exc
    hint = "fix the file, or delete it to start over"
    if not text.strip():
        raise ConfigError(f"{path} is empty; {hint}")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}, line {exc.lineno} column {exc.colno}: {exc.msg}; {hint}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a JSON object ({{...}}), not {type(data).__name__}; {hint}")
    games = data.get("games")
    if games is not None:
        if not isinstance(games, dict):
            raise ConfigError(f'{path}: "games" must be an object of games; {hint}')
        for slug, game in games.items():
            if not isinstance(game, dict):
                raise ConfigError(f'{path}: the game "{slug}" must be an object; {hint}')
    for key in ("api", "translation"):
        if key in data and not isinstance(data[key], dict):
            raise ConfigError(f'{path}: "{key}" must be an object; {hint}')
    return data


def load(path: str) -> dict:
    cfg = json.loads(json.dumps(DEFAULTS))
    if os.path.exists(path):
        cfg = _deep_merge(cfg, _read_file(path))
    else:
        # First run: open in the language the operating system is using, translating with
        # Google (works with nothing to install). Only here: an existing file is never switched.
        cfg["ui_lang"] = system_ui_language()
        cfg["api"]["backend"] = FIRST_RUN_BACKEND
        # A new config was always in Simple: its first save writes the key, so it never gets the
        # "uetl now opens in Simple mode" notice meant for a config from before the modes.
        cfg["ui_mode"] = DEFAULT_UI_MODE
    return migrate(cfg)


def ui_mode(cfg: dict) -> str:
    """How much of the window shows: the saved ``ui_mode``, else (missing or unknown) Simple."""
    value = cfg.get("ui_mode")
    return value if value in UI_MODES else DEFAULT_UI_MODE


def save(path: str, cfg: dict) -> None:
    # newline=None: same line endings the file always had (the platform's).
    write_atomic(path, json.dumps(cfg, ensure_ascii=False, indent=2), newline=None)


@contextlib.contextmanager
def edit(path: str, *, force: bool = False) -> Iterator[dict]:
    """Lock the config, read it again, yield it, and save it if the body changed it.

    The GUI, the CLI and the ``play`` process all read-modify-write this file;
    without the lock the last one to save silently drops what the others did.
    Take the config from here (not from an older :func:`load`) for every change,
    and keep the body short: no network, no installs, no ``nvidia-smi``. An
    exception in the body saves nothing. ``force`` saves even when nothing
    changed (to persist a migration).

    A nested ``edit`` of the same file in the same thread gets the outer copy (C16):
    nothing is loaded or saved again, and the outermost block saves once, so no
    change made inside is lost (the same rule as ``Store.edit``).
    """
    key = os.path.normcase(os.path.abspath(path))
    held = getattr(_EDITS, "configs", None)
    if held is None:
        held = _EDITS.configs = {}
    if key in held:
        if force:
            held[key]["force"] = True
        yield held[key]["cfg"]
        return
    with store_lock(path):
        cfg = load(path)
        before = _fingerprint(cfg)
        held[key] = {"cfg": cfg, "force": force}
        try:
            yield cfg
            if held[key]["force"] or _fingerprint(cfg) != before:
                save(path, cfg)
        finally:
            held.pop(key, None)


def _fingerprint(cfg: dict) -> str:
    return json.dumps(cfg, ensure_ascii=False, sort_keys=True)


class ConfigWatch:
    """Answers "did the config change since the last time I asked?", cheaply enough for a polling loop.

    The file is compared by modification time and size. When a ``signature`` (a
    function of the loaded config) is given, a save only counts if it changed the
    signature: the config is also written when a game is chosen or launched, and a
    translator is expensive to rebuild. A file that is missing or cannot be read
    right now counts as "no change" and is looked at again next time (the change is
    not used up); the save that fixes it counts. Create it BEFORE reading the config
    the translator is built from, so a save made while that is built is still seen.
    """

    _UNREADABLE = object()

    def __init__(self, path: str, signature=None):
        self.path = path
        self.signature = signature
        self._stamp = self._stat()
        self._seen = self._signature_now()
        if self._seen is self._UNREADABLE:
            self._seen = None

    def _stat(self):
        try:
            info = os.stat(self.path)
        except OSError:
            return None
        return (info.st_mtime_ns, info.st_size)

    def _signature_now(self):
        if self.signature is None:
            return None
        try:
            return self.signature(load(self.path))
        except Exception:  # noqa: BLE001 - unreadable config, or the profile is gone
            return self._UNREADABLE

    def changed(self) -> bool:
        stamp = self._stat()
        if stamp is None or stamp == self._stamp:
            return False
        if self.signature is None:
            self._stamp = stamp
            return True
        current = self._signature_now()
        if current is self._UNREADABLE:
            return False  # the stamp stays: the next call reads the file again
        self._stamp = stamp
        if current == self._seen:
            return False
        self._seen = current
        return True


def migrate(cfg: dict) -> dict:
    """Configs in the old format (loose keys) become a profile."""
    games = cfg.get("games") or {}
    legacy = {k: cfg[k] for k in GAME_KEYS if cfg.get(k)}
    if legacy.get("game_exe"):
        exe = legacy["game_exe"]
        slug = slugify(os.path.basename(exe).replace("-Win64-Shipping.exe", "").replace(".exe", ""))
        if slug not in games:
            games[slug] = {
                "game_exe": exe,
                "process": legacy.get("process") or os.path.basename(exe),
                "engine": legacy.get("engine", ""),
                "store": legacy.get("store") or "translations.json",
                "source_lang": legacy.get("source_lang") or "ja",
                "lang": legacy.get("lang") or "en",
            }
        if not cfg.get("current"):  # DEFAULTS has current = "", so setdefault would never apply
            cfg["current"] = slug
    cfg["games"] = games
    # The style guide used to be one for every game; now each profile has its
    # own. Games that existed then keep the old text, new games start empty.
    tr = cfg.get("translation")
    if games and isinstance(tr, dict) and tr.get("style"):
        for game in games.values():
            game.setdefault("style", tr["style"])
        tr["style"] = ""
    if not cfg.get("current") and games:
        cfg["current"] = next(iter(games))
    for k in GAME_KEYS:
        cfg.pop(k, None)
    return cfg


class UnknownGameError(KeyError):
    """A profile slug was asked for explicitly but does not exist."""

    def __str__(self) -> str:  # KeyError would print the repr with quotes
        return str(self.args[0]) if self.args else "game profile not found"


def active(cfg: dict, name: str | None = None) -> tuple[str, dict]:
    """(slug, game data) of the chosen profile.

    Without ``name`` this falls back to the current profile, then the first one.
    An explicit ``name`` that does not exist raises :class:`UnknownGameError`
    instead of silently acting on a different game.
    """
    games = cfg.get("games") or {}
    if name:
        if name in games:
            return name, games[name]
        raise UnknownGameError(f"game profile not found: {name}")
    slug = cfg.get("current") or ""
    if slug and slug in games:
        return slug, games[slug]
    if games:
        first = next(iter(games))
        return first, games[first]
    return "", {}


def add_game(cfg: dict, slug: str, data: dict, make_current: bool = True) -> None:
    """Create the profile ``slug`` or update it with ``data``.

    A profile that already exists is merged, not replaced: ``setup`` again on the
    same game must keep its style, image key, launcher, languages and so on. The
    languages only get their default when the profile has none.
    """
    games = cfg.setdefault("games", {})
    game = {**(games.get(slug) or {}), **data}
    game.setdefault("source_lang", "ja")
    game.setdefault("lang", "en")
    games[slug] = game
    if make_current or not cfg.get("current"):
        cfg["current"] = slug


def mark_game_used(cfg: dict, slug: str) -> None:
    """Select a configured profile and record when it was launched or chosen."""
    game = (cfg.get("games") or {}).get(slug)
    if game is None:
        raise UnknownGameError(f"game profile not found: {slug}")
    cfg["current"] = slug
    game["last_used"] = time.time()
