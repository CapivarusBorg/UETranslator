"""What every part of the Api uses: configuration, paths, log and the ``api_method`` decorator."""
from __future__ import annotations

import contextlib
import functools
import inspect
import io
import os
import subprocess
import sys
import time
from ... import config, installer, paths, profiles, register, games as gamedetect
from ...fileio import rotate_log
from ...messages import error_of, log_entry, msg, with_codes
from ...store import Store
from ...translator_base import BaseTranslator


HERE = paths.app_dir()

CONFIG_PATH = paths.config_path()

MOD_SOURCE = paths.mod_source()

ENTRY_PY = os.path.join(paths.bundle_dir(), "uetl.py")

class InstallOutput(io.StringIO):
    """What a captured installer run says: its text (as before) and its lines, each a log line
    with its code (``installer.log``) or plain text (anything else that printed), in order (Fase 8)."""

    def __init__(self) -> None:
        super().__init__()
        self._lines: list = []
        self._partial = ""

    def write(self, text: str) -> int:  # print(): plain lines
        written = super().write(text)
        self._partial += text
        *done, self._partial = self._partial.split("\n")
        self._lines.extend(done)
        return written

    def say(self, message) -> None:  # installer.log(): the line keeps its code
        if self._partial:  # a print without its newline yet ends here
            self.write("\n")
        super().write(f"{message}\n")
        self._lines.append(message)

    def lines(self) -> list:
        return self._lines + ([self._partial] if self._partial else [])


def _num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default

def _hidden(cmd: list[str], **kwargs):
    """subprocess.run without opening a console window (the UI .exe has no console)."""
    if os.name == "nt":
        kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0  # SW_HIDE
        kwargs.setdefault("startupinfo", startup)
    return subprocess.run(cmd, **kwargs)

def api_method(fn=None, *, expose: bool = True):
    """Mark a public Api method: any exception becomes ``{"ok": False, "error": ...}``.

    ``expose`` (the default) also puts the method in the list the dev server may call
    (``Api.dispatch``, built in ``gui/api/__init__.py``); ``expose=False`` keeps a public
    method out of it.

    pywebview calls these methods straight from JavaScript (only the dev server
    goes through ``Api.dispatch``), so this is the barrier that keeps a raised
    exception from becoming a rejected promise in the UI. The wrapper is a plain
    function made with ``functools.wraps``: pywebview lists the members with
    ``inspect.isfunction``, so it must not be a callable object. Wrong-arity
    calls keep the ``invalid arguments`` message that ``dispatch`` always gave.
    """
    if fn is None:
        return lambda inner: api_method(inner, expose=expose)
    signature = inspect.signature(fn)

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        try:
            signature.bind(self, *args, **kwargs)
        except TypeError as exc:
            return {"ok": False, "error": f"invalid arguments: {exc}"}
        try:
            return with_codes(fn(self, *args, **kwargs))
        except Exception as exc:  # noqa: BLE001
            error = error_of(exc)
            # AP23: an error in the field leaves a trace (the methods no longer catch it themselves)
            log = getattr(self, "_log", None)
            if callable(log):
                try:
                    log(msg("log_api_error", method=fn.__name__, kind=type(exc).__name__, error=error))
                except Exception:  # noqa: BLE001 - logging must never hide the answer
                    pass
            return with_codes({"ok": False, "error": error})

    wrapper._api_method = True
    wrapper._exposed = expose
    return wrapper


class CoreMixin:

    # ------------------------------------------------------------- infra
    def _cfg(self) -> dict:
        return config.load(self.config_path)

    def _game(self, slug: str | None) -> tuple[str, dict]:
        cfg = self._cfg()
        return config.active(cfg, slug)

    def _paths(self, slug: str | None = None) -> profiles.Game:
        """The profile of ``slug`` (or the current one) with its paths resolved once (5.3)."""
        real_slug, game = self._game(slug)
        return profiles.game(real_slug, game)

    def _store_path(self, slug: str | None) -> str:
        return self._paths(slug).store

    def _mod_dir(self, slug: str | None) -> str:
        return self._paths(slug).mod_dir

    def _images_dir(self, slug: str | None = None) -> str:
        return self._paths(slug).images

    def _load_store(self, slug: str | None = None) -> Store:
        return Store.load(self._store_path(slug))

    def _log(self, message, tag: str = "") -> None:
        """One line of the Overview log and of uetl-ui.log.

        ``message`` is a log line (``msg("log_...")``) or plain text; ``tag`` goes in front of a
        message that is not a log line of its own (a warning of the Api). The file gets the
        English text; the screen gets the entry, shown in the window's language (Fase 8).
        """
        stamp = time.strftime("%H:%M:%S")
        entry = log_entry(message, stamp, tag)
        line = f"{stamp} {entry['text']}"
        with self._log_lock:
            self._logs.append(line)
            self._log_entries.append(entry)
            path = getattr(self, "_log_file", "")
            if not path:
                return
            self._log_writes += 1
            if self._log_writes % 200 == 0:
                rotate_log(path)
            try:
                with open(path, "a", encoding="utf-8") as fh:
                    fh.write(time.strftime("%Y-%m-%d ") + line + "\n")
            except OSError:
                pass  # a log that cannot be written never stops the app

    @staticmethod
    def _same_path(first: str, second: str) -> bool:
        return os.path.normcase(os.path.realpath(os.path.abspath(first))) == os.path.normcase(
            os.path.realpath(os.path.abspath(second))
        )

    @staticmethod
    def _path_is_within(path: str, root: str) -> bool:
        path_real = os.path.normcase(os.path.realpath(path))
        root_real = os.path.normcase(os.path.realpath(root))
        try:
            return os.path.normcase(os.path.commonpath([path_real, root_real])) == root_real
        except ValueError:
            return False

    @contextlib.contextmanager
    def _capture(self, wait: bool = True):
        """Capture what the installer prints. One capture at a time: sys.stdout is global, so two
        overlapping swaps would leave it pointing at a dead buffer.

        ``wait=False`` is for the removals (remove/delete, which hold the profile through
        ``_profile_op``, not ``self._lock``): they never wait for an install that can last minutes,
        they refuse instead.
        """
        if not self._capture_lock.acquire(blocking=wait):
            raise RuntimeError(msg("install_running"))
        try:
            buf = InstallOutput()
            old = sys.stdout
            sys.stdout = buf
            try:
                with installer.output_to(buf.say):
                    yield buf
            finally:
                sys.stdout = old
        finally:
            self._capture_lock.release()

    @staticmethod
    def _pick_slug(games: dict, exe: str, wanted: str, launcher: str = "") -> str:
        """``register.pick_slug``: the one rule for the CLI and the interface (C10)."""
        return register.pick_slug(games, exe, wanted, launcher)

    def _translate_options(self, cfg: dict, slug: str | None = None) -> dict:
        try:
            _s, game = config.active(cfg, slug)
        except config.UnknownGameError:
            game = {}
        return profiles.translate_options(cfg, game)

    def _make_translator(self, cfg: dict, slug: str | None, bulk: bool = False) -> BaseTranslator:
        _s, game = config.active(cfg, slug)
        return profiles.make_translator(cfg, game, log=self._log, bulk=bulk)

    def _image_options(self, cfg: dict, slug: str | None) -> dict:
        _s, game = config.active(cfg, slug)
        return profiles.image_options(cfg, game)

    def _make_image_translator(self, cfg: dict, slug: str | None) -> BaseTranslator:
        _s, game = config.active(cfg, slug)
        return profiles.make_translator(cfg, game, images=True, log=self._log)

    # The functions that tests swap (``api_mod.list_processes = ...``) are looked up in this package at the
    # moment of the call, so they keep working however the Api is split into modules.
    @staticmethod
    def _namespace():
        return sys.modules[__package__]

    def _list_processes(self):
        return self._namespace().list_processes()

    def _game_pid(self, game: dict) -> int:
        """The pid of the running game of this profile, 0 when it is closed (AP22: the one rule).

        Raises OSError when Windows gives no process list (AP16): that is not "closed".
        """
        names = profiles.process_names(game)
        if not names:
            return 0
        return next((proc.pid for proc in self._list_processes() if proc.name.casefold() in names), 0)

    def _game_is_running(self, game: dict) -> bool | None:
        """True or False, or None when the process list could not be read."""
        try:
            return bool(self._game_pid(game))
        except OSError:
            return None

    def _exe_path(self, pid):
        return self._namespace().exe_path(pid)

    def _is_running(self, pid):
        return self._namespace().is_running(pid)
