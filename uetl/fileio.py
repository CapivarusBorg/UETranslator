"""Atomic file writes (and reads that wait them out) shared by the store, the bridge, the config and the image worker.

Several of these files are read by someone else while we write them: the game
reads ``cache.lua``, the GUI polls ``translations.json``, an antivirus scans
whatever just changed. On Windows an open handle makes ``os.replace`` fail with
``PermissionError`` for a moment, so every writer needs the same short retry.
"""
from __future__ import annotations

import os
import tempfile
import time


def write_atomic(
    path: str,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str | None = "\n",
    attempts: int = 20,
    delay: float = 0.05,
) -> None:
    """Write ``text`` to ``path`` so a reader sees the old file or the new one, never half.

    The text goes to a temporary file with a **unique name** in the same folder
    (two writers on the same path never share it), then ``os.replace`` swaps it
    in. ``PermissionError`` is retried up to ``attempts`` times, ``delay``
    seconds apart; the last one is raised. The temporary file never stays behind.

    ``newline`` is passed to ``open``: ``"\\n"`` writes exactly what is in
    ``text``, ``None`` uses the platform line ending.
    """
    path = os.fspath(path)
    folder = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=os.path.basename(path) + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline=newline) as fh:
            fh.write(text)
        attempts = max(1, attempts)
        for attempt in range(attempts):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(delay)
    finally:
        try:
            os.unlink(tmp)  # already gone after a successful replace
        except OSError:
            pass


def read_text(path: str, *, encoding: str = "utf-8-sig", attempts: int = 20, delay: float = 0.05) -> str:
    """The text of ``path``, with the same short retry as ``write_atomic`` (AP4).

    While another process swaps the file in with ``os.replace``, opening it on Windows can fail
    with ``PermissionError`` for a moment; the read is tried again up to ``attempts`` times,
    ``delay`` seconds apart, and the last error is raised. Other errors (the file is gone, the
    text does not decode) are raised at once. ``utf-8-sig`` by default: Notepad puts a byte
    order mark at the start when it saves.
    """
    attempts = max(1, attempts)
    for attempt in range(attempts):
        try:
            with open(path, "r", encoding=encoding) as fh:
                return fh.read()
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)
    raise AssertionError("unreachable")


#: A log over this size becomes ``<name>.1`` (the previous ``.1`` goes) before it is opened again (C19).
LOG_MAX_BYTES = 1024 * 1024


def rotate_log(path: str, max_bytes: int = LOG_MAX_BYTES) -> bool:
    """Start a fresh log when *path* is over *max_bytes*: it is kept as ``<path>.1``. True when it rotated.

    The same rule as the mod's ``uetl.log`` (M10). A file held open by another
    process stays as it is (it is tried again next time).
    """
    try:
        if os.path.getsize(path) <= max_bytes:
            return False
        os.replace(path, path + ".1")
    except OSError:
        return False
    return True
