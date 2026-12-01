"""Project paths, with support for the packaged build (PyInstaller).

- ``bundle_dir()``: where the read-only data lives (web/, Lua mod).
  In the .exe this is PyInstaller's temporary folder (_MEIPASS).
- ``app_dir()``: where the config and translations live (must be writable).
  In the .exe this is the executable's folder.
"""
from __future__ import annotations

import os
import sys
import threading


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def bundle_dir() -> str:
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return str(meipass)
    # this file lives at <root>/uetl/paths.py
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_dir() -> str:
    if is_frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return bundle_dir()


def legacy_model_dir() -> str:
    """Where models were kept before they moved next to uetl (per-user app data)."""
    root = os.environ.get("LOCALAPPDATA") or os.environ.get("XDG_DATA_HOME")
    if not root:
        root = os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(root, "uetl", "models")


_models_moved = False
_models_lock = threading.Lock()


def model_cache_dir() -> str:
    """Model storage (Opus-MT, OCR, downloads): the ``models`` folder next to uetl.

    ``UETL_MODELS`` overrides it. Models downloaded by older versions to the
    per-user folder are moved here the first time.
    """
    global _models_moved
    override = os.environ.get("UETL_MODELS")
    if override:
        return os.path.abspath(override)
    folder = os.path.join(app_dir(), "models")
    with _models_lock:  # a second thread waits for the move instead of using a half-moved folder
        if not _models_moved:
            try:
                _move_legacy_models(legacy_model_dir(), folder)
            finally:
                _models_moved = True  # even a failed move is not retried on every call
    return folder


def _move_legacy_models(old: str, new: str) -> None:
    import shutil  # noqa: PLC0415 - only needed once

    if not os.path.isdir(old) or os.path.abspath(old) == os.path.abspath(new):
        return
    try:
        os.makedirs(new, exist_ok=True)
        for name in os.listdir(old):
            src = os.path.join(old, name)
            dst = os.path.join(new, name)
            if os.path.exists(dst):
                continue
            shutil.move(src, dst)
        if not os.listdir(old):
            os.rmdir(old)
    except OSError:
        pass  # best effort: a model left behind is downloaded again when needed


# Q7: where the Windows tools uetl runs live. A bare name ("taskkill") is looked for in the
# app's own folder first, so a file of that name next to UETranslator.exe would run instead.
SYSTEM_TOOLS = {
    "powershell": (r"%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe",),
    "taskkill": (r"%SystemRoot%\System32\taskkill.exe",),
    # the NVIDIA driver puts it in System32; very old drivers in NVSMI
    "nvidia-smi": (r"%SystemRoot%\System32\nvidia-smi.exe",
                   r"%ProgramFiles%\NVIDIA Corporation\NVSMI\nvidia-smi.exe"),
}


def _expand(path: str) -> str:
    system_root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    program_files = os.environ.get("ProgramFiles") or r"C:\Program Files"
    return path.replace("%SystemRoot%", system_root).replace("%ProgramFiles%", program_files)


def system_tool(name: str) -> str:
    """The full path of a Windows tool of :data:`SYSTEM_TOOLS` (the first that exists).

    When none exists the first path is returned anyway: running it fails with
    FileNotFoundError, as a missing tool did before. Off Windows it is the bare name.
    """
    if os.name != "nt":
        return name
    candidates = [_expand(path) for path in SYSTEM_TOOLS[name]]
    return next((path for path in candidates if os.path.isfile(path)), candidates[0])


def config_path() -> str:
    override = os.environ.get("UETL_CONFIG")
    if override:
        return os.path.abspath(override)
    return os.path.join(app_dir(), "uetl.config.json")


def play_status_path(pid: int, config_file: str | None = None) -> str:
    config_file = config_file or config_path()
    folder = os.path.dirname(os.path.abspath(config_file))
    return os.path.join(folder, f".uetl-play-{pid}.json")


def mod_source() -> str:
    return os.path.join(bundle_dir(), "ue4ss", "uetl_translator")


def abs_path(path: str) -> str:
    """A path of the config (a profile's ``store``) made absolute: relative to the config's folder (C12).

    Without ``UETL_CONFIG`` that is the app folder, as always; with it, a second config
    (a test, a portable copy) keeps its ``profiles\\`` next to itself. Models stay next to
    the app (:func:`model_cache_dir`).
    """
    return path if os.path.isabs(path) else os.path.join(os.path.dirname(config_path()), path)
