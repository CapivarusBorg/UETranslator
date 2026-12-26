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
import time

from . import paths
from .messages import msg

MUTEX_NAME = "Local\\uetl-ui"
WINDOW_TITLE = "UETranslator — Unreal Game Translator"  # the title of the interface window (gui/app.py)
WINDOW_CLASS = "WindowsForms"  # how the class of its window starts (pywebview)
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
    user32.FindWindowExW.argtypes = [wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.FindWindowExW.restype = wintypes.HWND
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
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


def release_ui() -> None:
    """Give the claim back, so the interface this process is about to start can have it."""
    global _held
    if _held:
        _kernel32().CloseHandle(_held)
        _held = None


def _ui_window(user32) -> int:
    """The window of the interface, or 0. The title alone does not tell: the taskbar of Windows 11 keeps
    windows of its own (TabProxyWindow) with the title of others, even of some that are gone."""
    import ctypes

    hwnd = 0
    while hwnd := user32.FindWindowExW(None, hwnd, None, WINDOW_TITLE):
        name = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, name, len(name))
        if name.value.startswith(WINDOW_CLASS):
            return hwnd
    return 0


def focus_existing_window() -> bool:
    """Bring the window of the interface that is already open to the front. True if it was found."""
    user32 = _user32()
    if user32 is None:
        return False
    hwnd = _ui_window(user32)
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


def ui_window_shown() -> bool | None:
    """Is the window of the interface on the screen? None outside Windows, where there is no telling."""
    user32 = _user32()
    if user32 is None:
        return None
    hwnd = _ui_window(user32)
    return bool(hwnd and user32.IsWindowVisible(hwnd))


def open_ui(log=print, wait: float = 0.0) -> bool:
    """Start the interface detached unless it is already open. True if started.

    ``wait``: go on only when its window is on the screen, after at most this many seconds.
    """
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
        process = subprocess.Popen(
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
    end = time.monotonic() + wait
    while time.monotonic() < end and process.poll() is None and ui_window_shown() is False:
        time.sleep(0.05)
    return True
