"""Adding a game: the same rules for ``uetl.py setup`` and the interface's "Add game" (C10).

* a launcher is resolved to the game's own ``-Shipping.exe`` (UE4SS only loads
  into the process that reads the proxy DLL, and the launcher is not the game);
* the profile name always goes through :func:`config.slugify`, and Windows'
  reserved names (``con``, ``nul``, ``com1``...) are refused: the name becomes a
  folder (``profiles/<slug>/``) and a shortcut;
* a second game never takes the profile of another one (:func:`pick_slug`);
* the profile is saved only after the install went well (:func:`save_profile`
  is called by the caller after ``installer.install``).
"""
from __future__ import annotations

import os

from . import config
from . import games as gamedetect
from .messages import msg

#: Names Windows reserves for devices: a folder with one of them cannot be made or opened.
RESERVED_NAMES = frozenset(
    ["con", "prn", "aux", "nul"] + [f"com{n}" for n in range(1, 10)] + [f"lpt{n}" for n in range(1, 10)]
)


class GameRegisterError(ValueError):
    """The path or the name cannot become a game profile (the text says why)."""


def safe_slug(name: str, fallback: str = "game") -> str:
    """The profile slug for *name*: slugified, never a reserved Windows name."""
    slug = config.slugify((name or "").strip() or fallback)
    if slug in RESERVED_NAMES:
        raise GameRegisterError(msg("name_reserved", name=slug))
    return slug


def resolve(path: str) -> dict:
    """What a path the player gave stands for: ``exe``, ``launcher``, ``project``, ``engine``, ``note``.

    A file: a launcher becomes the game's binary (``launcher`` keeps the file given).
    A folder: the game is detected in it. Raises :class:`GameRegisterError` when the
    path does not exist or holds no game.
    """
    from . import installer  # noqa: PLC0415 - installer imports games, which this module imports

    path = (path or "").strip().strip('"')
    if not path:
        raise GameRegisterError(msg("path_empty"))
    if os.path.isfile(path):
        exe, note = gamedetect.resolve_game_exe(path)
        launcher = "" if os.path.normcase(exe) == os.path.normcase(os.path.abspath(path)) else os.path.abspath(path)
        major, minor = installer.engine_version_of(exe)
        return {"exe": exe, "launcher": launcher, "project": gamedetect.project_of(exe),
                "engine": f"{major}.{minor}" if major else "", "note": note}
    if os.path.isdir(path):
        try:
            info = gamedetect.detect(path)
        except RuntimeError as exc:
            raise GameRegisterError(str(exc)) from exc
        return {"exe": info["game_exe"], "launcher": "", "project": info["project"],
                "engine": info.get("engine") or "", "note": ""}
    raise GameRegisterError(msg("path_missing", path=path))


def _same_path(a: str, b: str) -> bool:
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except (TypeError, ValueError):
        return False


def pick_slug(games: dict, exe: str, wanted: str, launcher: str = "") -> str:
    """The profile an install of ``exe`` goes to, so no game ever overwrites another.

    An exe that is already registered keeps its profile (the requested slug if it is one
    of them, else the most recently used, else the first). A new exe gets ``wanted``,
    or ``wanted-2``, ``wanted-3``... when that slug belongs to another exe. A profile
    with the wanted slug but no exe yet is adopted.

    ``exe`` is the resolved game binary and ``launcher`` the launcher it was resolved from
    ('' when none). A profile saved with the launcher (an old ``setup --exe <launcher>`` kept
    it in ``game_exe``) is the same game: its stored exe resolves to ``exe``, or its
    ``launcher_exe`` is ``launcher``.
    """
    def exe_of(game) -> str:
        value = game.get("game_exe") if isinstance(game, dict) else ""
        return value if isinstance(value, str) else ""

    def last_used(slug: str) -> float:
        value = games[slug].get("last_used")
        return float(value) if isinstance(value, (int, float)) else 0.0

    def same_game(game) -> bool:
        stored = exe_of(game)
        if stored and _same_path(stored, exe):
            return True
        stored_launcher = game.get("launcher_exe") if isinstance(game, dict) else ""
        if launcher and isinstance(stored_launcher, str) and stored_launcher and _same_path(stored_launcher, launcher):
            return True
        if stored:
            try:  # the launcher path of an old profile resolves to the binary it starts
                resolved = gamedetect.resolve_game_exe(stored)[0]
                return bool(resolved) and _same_path(resolved, exe)
            except Exception:  # noqa: BLE001 - an unreadable folder is just "not the same game"
                return False
        return False

    matches = [slug for slug, game in games.items() if same_game(game)]
    if matches:
        if wanted in matches:
            return wanted
        return max(matches, key=last_used)  # max keeps the first of equal ones
    if wanted not in games or not exe_of(games[wanted]):
        return wanted
    slug, number = wanted, 2
    while slug in games:
        slug = f"{wanted}-{number}"
        number += 1
    return slug


def engine_for(games: dict, info: dict, wanted: str) -> str:
    """The engine version to install with and to keep in the profile of the game *info* describes.

    C9: the ``engine`` the profile already has wins (the player may have fixed it by hand, for a
    game whose .exe gives its own version instead of the engine's); a new profile, or one with no
    engine, gets the one read from the .exe. Registering a game again (the interface's Reinstall,
    ``uetl.py setup``) used to install with the .exe's and write it over the profile's.
    """
    slug = pick_slug(games, info["exe"], wanted, info.get("launcher") or "")
    known = str((games.get(slug) or {}).get("engine") or "").strip()
    return known or info.get("engine") or ""


def save_profile(config_path: str, info: dict, wanted: str, source_lang: str | None = None,
                 lang: str | None = None, title: str | None = None) -> str:
    """Save (or update) the profile of the game *info* describes (:func:`resolve`); returns its slug.

    Decided on the config as it is at the save: a name taken by another exe never
    overwrites it. ``title`` is the name the player gave the game (the screen shows it); none
    keeps the profile's.
    """
    exe = info["exe"]
    launcher = info.get("launcher") or ""
    with config.edit(config_path) as cfg:
        games = cfg.get("games") or {}
        slug = pick_slug(games, exe, wanted, launcher)
        if slug not in games:
            config.add_game(cfg, slug, {
                "game_exe": exe,
                "launcher_exe": launcher,
                "process": os.path.basename(exe),
                "engine": info.get("engine") or "",
                "store": f"profiles/{slug}/translations.json",
                "lang": "en",
            })
        else:
            cfg["games"][slug].update({"game_exe": exe, "process": os.path.basename(exe),
                                       "engine": engine_for(games, info, wanted)})
            if launcher:
                cfg["games"][slug]["launcher_exe"] = launcher
        if source_lang:
            cfg["games"][slug]["source_lang"] = source_lang
        if lang:
            cfg["games"][slug]["lang"] = lang
        if title and title.strip():
            cfg["games"][slug]["title"] = title.strip()
        config.mark_game_used(cfg, slug)
    return slug
