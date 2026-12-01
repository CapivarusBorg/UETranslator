"""Know whether the uetl interface is already open, and start it detached.

The interface holds a named Windows mutex while it runs. ``uetl play`` (the
"Play translated" shortcut) checks it so the shortcut opens the interface only
when it is not open yet. Outside Windows there is no check: ``ui_running()`` is
always False.
"""
from __future__ import annotations

import os
import subprocess
import sys

from . import paths
from .messages import msg

MUTEX_NAME = "Local\\uetl-ui"
WINDOW_TITLE = "UETranslator — Unreal Game Translator"  # the title of the interface window (gui/app.py)
_SYNCHRONIZE = 0x00100000
_ERROR_ALREADY_EXISTS = 183
_SW_RESTORE = 9
_held = None  # keeps the mutex handle alive for the life of the process


def _kernel32():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.OpenMutexW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    k32.OpenMutexW.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _user32():
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowW.restype = wintypes.HWND
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    return user32


def claim_ui() -> bool:
    """Mark this process as the running interface (call once at GUI start).

    True when this process is the interface (also on a repeated call), False when
    another interface process already holds the mutex. ``CreateMutex`` succeeds for
    a name that exists and hands back a handle to it; only the last error, 183
    (``ERROR_ALREADY_EXISTS``), says the mutex was not ours to create. Outside
    Windows there is no check and the answer is True.
    """
    global _held
    k32 = _kernel32()
    if k32 is None or _held:
        return True
    import ctypes

    handle = k32.CreateMutexW(None, False, MUTEX_NAME) or None
    if handle and ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return False
    _held = handle
    return True


def focus_existing_window() -> bool:
    """Bring the window of the interface that is already open to the front. True if it was found."""
    user32 = _user32()
    if user32 is None:
        return False
    hwnd = user32.FindWindowW(None, WINDOW_TITLE)
    if not hwnd:
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    return True


def ui_running() -> bool:
    """True when an interface process currently holds the mutex."""
    k32 = _kernel32()
    if k32 is None:
        return False
    handle = k32.OpenMutexW(_SYNCHRONIZE, False, MUTEX_NAME)
    if not handle:
        return False
    k32.CloseHandle(handle)
    return True


def ui_command() -> list[str]:
    """Command line that opens the interface (frozen .exe or source checkout)."""
    if paths.is_frozen():
        return [sys.executable]
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    exe = pythonw if os.path.isfile(pythonw) else sys.executable
    return [exe, os.path.join(paths.bundle_dir(), "uetl-ui.py")]


def detached_env() -> dict:
    """Environment for a child that must outlive this process.

    A one-file PyInstaller build would otherwise reuse this process's unpacked
    files, which are deleted when this process exits (``play`` exits with the game).
    """
    env = dict(os.environ)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def open_ui(log=print) -> bool:
    """Start the interface detached unless it is already open. True if started."""
    if ui_running():
        log(msg("log_play_ui_was_open"))
        return False
    flags = 0
    if os.name == "nt":
        flags = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
        )
    try:
        subprocess.Popen(
            ui_command(),
            cwd=paths.app_dir(),
            env=detached_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
        )
    except OSError as exc:
        log(msg("log_play_ui_failed", error=exc))
        return False
    log(msg("log_play_ui_opened"))
    return True
