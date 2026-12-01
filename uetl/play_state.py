"""The marker a ``uetl play`` process leaves while its game is open.

``play`` writes ``.uetl-play-<play pid>.json`` next to the config; the interface reads
it to know that a game of a profile is open and that a bridge (the one of the ``play``
process) follows it. Writing, updating, reading and cleaning up all live here so the
two readers (the process list and the bridge state) apply the same rules.
"""
from __future__ import annotations

import contextlib
import glob
import json
import os
from dataclasses import dataclass
from typing import Callable

from . import paths
from .fileio import read_text, write_atomic
from .messages import msg
from .processes import is_running, start_time

PREFIX = ".uetl-play-"
SUFFIX = ".json"


@dataclass(frozen=True)
class PlayMarker:
    path: str
    slug: str
    game_pid: int
    play_pid: int
    mode: str
    log: str
    play_started: int | None = None  # processes.start_time of the play process; None in older markers


def marker_path(play_pid: int, config_file: str | None = None) -> str:
    return paths.play_status_path(play_pid, config_file)


def write(slug: str, game_pid: int, play_pid: int, mode: str, log: str = "",
          config_file: str | None = None) -> str:
    """Write the marker of this ``play`` process; returns its path. Raises OSError."""
    path = marker_path(play_pid, config_file)
    payload = {"slug": slug, "game_pid": game_pid, "play_pid": play_pid, "mode": mode, "log": log,
               # AP7: with the pid, it identifies the play process (a pid is reused after a reboot)
               "play_started": start_time(play_pid)}
    write_atomic(path, json.dumps(payload))
    return path


def update(path: str, **fields) -> None:
    """Change some fields of a marker this process wrote (e.g. the game relaunched itself)."""
    with open(path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    payload.update(fields)
    write_atomic(path, json.dumps(payload))


def remove(path: str) -> None:
    """Delete a marker; a marker that is already gone is not an error. Other OSError is raised."""
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


def read(path: str, log: Callable[[str], None] | None = None) -> PlayMarker | None:
    """The marker in ``path``, or None when it is gone, unreadable or not a valid marker."""
    try:
        data = json.loads(read_text(path, encoding="utf-8"))  # waits out a writer (AP4)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        if log:
            log(msg("log_play_state_unreadable", path=path, error=exc))
        return None
    if not isinstance(data, dict) or not isinstance(data.get("slug"), str) or type(data.get("game_pid")) is not int:
        if log:
            log(msg("log_play_state_invalid", path=path))
        return None
    play_pid = data.get("play_pid")
    if type(play_pid) is not int:  # markers written before play_pid existed: the file name has it
        digits = os.path.basename(path)[len(PREFIX):-len(SUFFIX)]
        play_pid = int(digits) if digits.isdigit() else 0
    log_path = data.get("log")
    return PlayMarker(
        path=path,
        slug=data["slug"],
        game_pid=data["game_pid"],
        play_pid=play_pid,
        mode=str(data.get("mode") or "translating"),
        log=log_path if isinstance(log_path, str) else "",
        play_started=data["play_started"] if type(data.get("play_started")) is int else None,
    )


def markers(config_file: str | None = None, log: Callable[[str], None] | None = None) -> list[PlayMarker]:
    """Every valid marker next to the config, in file-name order."""
    folder = os.path.dirname(os.path.abspath(config_file or paths.config_path()))
    found = []
    for path in sorted(glob.glob(os.path.join(glob.escape(folder), PREFIX + "*" + SUFFIX))):
        marker = read(path, log)
        if marker is not None:
            found.append(marker)
    return found


def _reused(marker: PlayMarker) -> bool:
    """True when the marker's pid now belongs to another process (AP7: a marker left by a PC turned
    off with the game open, and a new process that got the same pid). Unknown is not reused."""
    if marker.play_started is None:
        return False
    now = start_time(marker.play_pid)
    return now is not None and now != marker.play_started


def active(config_file: str | None = None, log: Callable[[str], None] | None = None) -> list[PlayMarker]:
    """Markers of ``play`` processes that are alive, or that Windows will not say about.

    A marker whose ``play`` process is definitely gone (killed, crashed, or its pid now belongs to
    another process: AP7) is deleted:
    nobody runs that bridge any more. When the answer is "not allowed" the marker
    stays; deleting it would hide a bridge that is still running. The game is not
    checked here: a game that closed leaves its ``play`` a moment to clean up.
    """
    alive = []
    for marker in markers(config_file, log):
        if marker.play_pid and (is_running(marker.play_pid) is False or _reused(marker)):
            try:
                remove(marker.path)
            except OSError as exc:
                if log:
                    log(msg("log_play_state_not_removed", path=marker.path, error=exc))
            continue
        alive.append(marker)
    return alive
