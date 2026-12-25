"""Keep the game taking clicks when its window loses the front while the game loads.

Unreal keeps its own "this application is active" flag, fed by Windows' WM_ACTIVATEAPP, and hands
the mouse to a button only while the flag is on. With it off, the buttons light up under the cursor
and none of them works. The flag can stay wrong: the engine puts off the messages that arrive while
it loads and handles the others at once, so a window that loses the front during the loading and
gets it back handles "active" first and the older "inactive" last. The screen then ignores every
click until the player goes to another window and comes back. (FWindowsApplication::DeferMessage and
FSlateApplication::ProcessReply; the same code in UE 4.27 and in 5.6.)

Anything can take the front for a moment while a game opens: a console, a launcher, a notification,
the window of UETranslator. So whoever runs the bridge of a game tells it that it is active, with
the message Windows itself sends, and only while that is true: its window is the one in front.

To a game whose flag is right this says nothing new, but it is not free: the engine looks at Shift,
Ctrl and Alt again, and one of them pressed in that same frame can go unnoticed. So the reminders
are for the moments that can leave the flag wrong, grow rarer and stop.
"""
from __future__ import annotations

import math
import os
import time

from .messages import msg

UNREAL_WINDOW = "UnrealWindow"  # FWindowsWindow::AppWindowClass: the windows that feed the flag
POLL_SECONDS = 0.2
REMIND_SECONDS = 1.0  # between two reminders, while the front may just have been lost
OPENING_REMINDERS = 60  # that many when the window first appears: the loading is what puts messages off
RETURN_REMINDERS = 3  # and each time the game comes back to the front after that
WAIT_GROWTH = 1.5  # after them each wait is this much longer than the last (a loading can take minutes)...
LONGEST_WAIT = 300.0  # ...up to this; then no more
ANSWER_MS = 500  # how long the game gets to handle one


class Desktop:
    """What this module asks Windows (the tests give another one)."""

    _WM_ACTIVATEAPP = 0x001C
    _SMTO_ABORTIFHUNG = 0x0002
    _ERROR_ACCESS_DENIED = 5

    def __init__(self) -> None:
        import ctypes  # noqa: PLC0415 - Windows only
        from ctypes import wintypes  # noqa: PLC0415

        self._ct = ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
        ]
        user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
        self._user32 = user32
        self._dword = wintypes.DWORD

    def front(self) -> tuple[int, int]:
        """The window in front and its process, or (0, 0) when it is not a window of Unreal."""
        hwnd = self._user32.GetForegroundWindow()
        if not hwnd:
            return 0, 0
        name = self._ct.create_unicode_buffer(64)
        self._user32.GetClassNameW(hwnd, name, len(name))
        if name.value != UNREAL_WINDOW:
            return 0, 0
        pid = self._dword()
        self._user32.GetWindowThreadProcessId(hwnd, self._ct.byref(pid))
        return hwnd, pid.value

    def program(self, pid: int) -> str:
        """The .exe of a process, or "" when Windows does not say."""
        from .processes import exe_path  # noqa: PLC0415 - Windows only

        return exe_path(pid) or ""

    def tell(self, hwnd: int, active: bool) -> bool | None:
        """WM_ACTIVATEAPP to the window. True: the game handled it; False: it did not answer in time
        (still loading); None: Windows does not let the message through (a game run as administrator)."""
        result = self._ct.c_size_t()
        self._ct.set_last_error(0)
        if self._user32.SendMessageTimeoutW(hwnd, self._WM_ACTIVATEAPP, 1 if active else 0, 0,
                                            self._SMTO_ABORTIFHUNG, ANSWER_MS, self._ct.byref(result)):
            return True
        return None if self._ct.get_last_error() == self._ERROR_ACCESS_DENIED else False


def keep_clickable(game_exe: str, stop, *, log=print, desktop=None, now=time.monotonic) -> None:
    """Thread of whoever runs the bridge, until ``stop`` is set: remind the game that it is active
    while it is in front.

    The game is any program in the folder of ``game_exe`` or below it: a launcher or a store
    protection hands over to another process. Only the reminders the game handled count: one sent
    while it does not look at its messages says nothing.
    """
    if not game_exe or (desktop is None and os.name != "nt"):
        return
    desktop = desktop or Desktop()

    def real(path: str) -> str:
        return os.path.normcase(os.path.realpath(path))

    folder = os.path.join(real(os.path.dirname(game_exe)), "")
    ours: dict[int, bool] = {}  # process -> is it the game?
    followed = 0  # the process of the game last seen in front
    in_front = told = False
    left = 0  # reminders still to give one per second
    wait = REMIND_SECONDS
    due = 0.0
    while not stop.wait(POLL_SECONDS):
        hwnd, pid = desktop.front()
        if hwnd and pid not in ours:
            program = desktop.program(pid)
            if program:  # no answer: ask again on the next look
                ours[pid] = real(program).startswith(folder)
        if not ours.get(pid):
            in_front = False
            continue
        if pid != followed:  # the game opened (or a launcher handed over to it)
            followed, left, wait, due = pid, OPENING_REMINDERS, REMIND_SECONDS, now()
        elif not in_front:  # it lost the front and has it back
            if left > RETURN_REMINDERS and not told:
                told = True
                log(msg("log_play_window_back"))
            left, wait, due = max(left, RETURN_REMINDERS), REMIND_SECONDS, now()
        in_front = True
        if now() < due:
            continue
        handled = desktop.tell(hwnd, True)
        if handled is None:
            return
        if handled and left:
            left -= 1
        elif handled:
            wait *= WAIT_GROWTH
        due = now() + (REMIND_SECONDS if not handled else wait if wait <= LONGEST_WAIT else math.inf)
        if desktop.front() != (hwnd, pid):  # it left the front meanwhile: what was said is no longer true
            desktop.tell(hwnd, False)
            in_front = False
