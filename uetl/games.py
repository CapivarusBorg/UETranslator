"""Discovery of Unreal Engine games: finds the executable and the engine version."""
from __future__ import annotations

import os

from .installer import engine_version_of

SKIP = (
    "ue4ss",
    "crashreport",
    "eossdk",
    "epicwebhelper",
    "unrealcefsubprocess",
    "shadercompileworker",
    "dump_syms",
)


def _candidate_score(path: str) -> int:
    name = os.path.basename(path).lower()
    score = 0
    if "-win64-shipping.exe" in name:
        score += 100
    elif "shipping" in name:
        score += 80
    elif "-win64.exe" in name:
        score += 40
    if "binaries" in path.lower().replace("\\", "/"):
        score += 20
    if os.path.basename(os.path.dirname(path)).lower() == "win64":
        score += 10
    try:
        score += int(os.path.getsize(path) / (10 * 1024 * 1024))
    except OSError:
        pass
    return score


def find_exe(game_dir: str, max_depth: int = 6) -> list[str]:
    """Lists the plausible executables, from the most to the least likely."""
    found: list[str] = []
    base_depth = game_dir.rstrip("\\/").count(os.sep)
    for root, dirs, files in os.walk(game_dir):
        if root.count(os.sep) - base_depth > max_depth:
            dirs[:] = []
            continue
        for name in files:
            low = name.lower()
            if not low.endswith(".exe"):
                continue
            if any(s in low for s in SKIP):
                continue
            full = os.path.join(root, name)
            try:
                if os.path.getsize(full) < 2 * 1024 * 1024:
                    continue
            except OSError:
                continue
            found.append(full)
    found.sort(key=_candidate_score, reverse=True)
    return found


def project_of(exe: str) -> str:
    """Infer the project name from the executable path.

    ``<Project>\\Binaries\\Win64\\<Project>-Win64-Shipping.exe`` -> ``<Project>``.
    """
    win64 = os.path.dirname(os.path.abspath(exe))
    binaries = os.path.dirname(win64)
    if os.path.basename(binaries).lower() == "binaries":
        return os.path.basename(os.path.dirname(binaries))
    return os.path.basename(os.path.dirname(win64))


def is_game_module(exe: str) -> bool:
    """True for the game binary; False for launchers (the .exe at the folder root)."""
    name = os.path.basename(exe).lower()
    parent = os.path.basename(os.path.dirname(os.path.abspath(exe))).lower()
    return parent == "win64" or "-win64" in name


def shipping_near(path: str, max_depth: int = 5) -> list[str]:
    """*-Win64-Shipping.exe binaries near `path` (<root>/<Project>/Binaries/Win64)."""
    root = path if os.path.isdir(path) else os.path.dirname(os.path.abspath(path))
    base_depth = root.rstrip("\\/").count(os.sep)
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath.count(os.sep) - base_depth > max_depth:
            dirnames[:] = []
            continue
        # not worth descending into content folders
        dirnames[:] = [
            d for d in dirnames
            if d.lower() not in ("content", "plugins", "saved", "deriveddatacache", "config")
        ]
        if os.path.basename(dirpath).lower() != "win64":
            continue
        for name in filenames:
            if "-win64-shipping" in name.lower():
                found.append(os.path.join(dirpath, name))
    found.sort(key=_candidate_score, reverse=True)
    return found


def resolve_game_exe(path: str) -> tuple[str, str]:
    """(game executable, warning). A launcher at the root is swapped for the real binary:
    UE4SS only injects into the process that loads dwmapi.dll, and the launcher is not the game."""
    exe = os.path.abspath(path) if path else ""
    if exe and os.path.isfile(exe) and not is_game_module(exe):
        found = shipping_near(exe)
        if found:
            note = f"{os.path.basename(exe)} looks like a launcher — using {os.path.basename(found[0])}"
            return found[0], note
    return exe, ""


def unreal_sign(exe: str) -> str:
    """What says this .exe is an Unreal Engine game, or "" (C13). General signs only:

    the engine version (4 to 6) in its ``FileVersion``; the packaged layout
    ``<Project>\\Binaries\\Win64\\<exe>``; an ``Engine\\`` folder next to the project; or
    ``<Project>\\Content\\Paks``. A Unity game (``UnityPlayer.dll``, the .exe at the top)
    has none of them.
    """
    major, _minor = engine_version_of(exe)
    if 4 <= major <= 6:
        return f"engine {major}"
    win64 = os.path.dirname(os.path.abspath(exe))
    binaries = os.path.dirname(win64)
    project_dir = os.path.dirname(binaries)
    if os.path.basename(win64).lower() == "win64" and os.path.basename(binaries).lower() == "binaries":
        return "Binaries\\Win64"
    for folder in (project_dir, os.path.dirname(project_dir), os.path.dirname(win64)):
        if os.path.isdir(os.path.join(folder, "Engine")):
            return "Engine folder"
        if os.path.isdir(os.path.join(folder, "Content", "Paks")):
            return "Content\\Paks"
    return ""


def detect(game_dir: str) -> dict:
    """Information about the game found in `game_dir`.

    Only an Unreal Engine game counts (:func:`unreal_sign`); a folder with the
    ``-Shipping.exe`` of more than one project (a library with several games) is an
    error that lists them: the player points at the folder of one game.
    """
    exes = [exe for exe in find_exe(game_dir) if unreal_sign(exe)]
    if not exes:
        raise RuntimeError(f"no Unreal Engine game found in {game_dir}")
    shipping = [exe for exe in exes if "-shipping" in os.path.basename(exe).lower()]
    projects = sorted({project_of(exe) for exe in shipping}, key=str.lower)
    if len(projects) > 1:
        listed = ", ".join(os.path.basename(exe) for exe in shipping[:6])
        raise RuntimeError(f"{game_dir} has more than one game ({listed}): choose the folder of one of them")
    exe = exes[0]
    major, minor = engine_version_of(exe)
    return {
        "game_exe": exe,
        "process": os.path.basename(exe),
        "project": project_of(exe),
        "engine": f"{major}.{minor}" if major else "",
        "engine_major": major,
        "engine_minor": minor,
        "alternatives": exes[1:6],
    }
