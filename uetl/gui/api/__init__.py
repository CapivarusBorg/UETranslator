"""The API the web UI calls.

Every method returns JSON-serializable structures and never raises:
errors become ``{"ok": False, "error": "..."}`` for the UI to show.
"""
from __future__ import annotations

# Everything the old single module imported stays reachable here: the tests swap names such as
# ``api_mod.list_processes`` and read ``api_mod.installer``.
import collections  # noqa: F401
import contextlib  # noqa: F401
import csv  # noqa: F401
import functools  # noqa: F401
import glob  # noqa: F401
import importlib.util  # noqa: F401
import inspect  # noqa: F401
import io  # noqa: F401
import json  # noqa: F401
import os  # noqa: F401
import shutil  # noqa: F401
import subprocess  # noqa: F401
import sys  # noqa: F401
import threading  # noqa: F401
import time  # noqa: F401
import urllib.error  # noqa: F401
import urllib.parse  # noqa: F401
import urllib.request  # noqa: F401
from ..jobs import STOPPING, BackgroundJob  # noqa: F401
from ... import (  # noqa: F401
    bridge as bridge_mod,
    config,
    paths,
    play_state,
    profiles,
    single_instance,
    opus_model,
    games as gamedetect,
    installer,
    ocr_models,
)
from ...ai import normalize_url, ollama_base  # noqa: F401
from ...languages import LANGUAGES, NATIVE_NAMES, SOURCE_LANGUAGES, UI_LANGUAGES, language_name  # noqa: F401
from ...messages import msg, with_codes  # noqa: F401
from ...processes import exe_path, is_running, list_processes  # noqa: F401
from ...store import STATUS_FAILED, STATUS_TRANSLATED, Store  # noqa: F401
from ...translator_base import BaseTranslator  # noqa: F401
from ...model_catalog import (  # noqa: F401
    FIT_CLOSED_ONLY, FIT_FITS, FIT_NO, FIT_TRY, FIT_UNKNOWN, GEMMA4_STOPS, GEMMA4_TEMPLATE, MODEL_TIERS,
    SUGGESTED_MODELS, gb as _gb, mib_to_gib as _mib_to_gib,
)
from .core import CONFIG_PATH, ENTRY_PY, HERE, MOD_SOURCE, _hidden, _num, api_method  # noqa: F401
from .bridge import BridgeMixin
from .core import CoreMixin
from ...fileio import rotate_log
from .entries import EntriesMixin
from .games import GamesMixin
from .images import GameImages, ImagesMixin
from .ollama import OllamaMixin
from .opus import OpusMixin
from .play import SKIP_PROC, WINDOWS_DIRS, PlayMixin  # noqa: F401
from .settings import SettingsMixin
from .translate import TranslateMixin


class Api(
    CoreMixin, GamesMixin, PlayMixin, BridgeMixin, TranslateMixin, EntriesMixin, SettingsMixin, OllamaMixin,
    OpusMixin, ImagesMixin,
):
    """What pywebview shows to the page: one object, with each area of the screen in its own mixin module
    (``games``, ``play``, ``bridge``, ``translate``, ``entries``, ``settings``, ``ollama``, ``opus``, ``images``;
    ``core`` has what they share). The state they use lives here, in ``__init__``."""

    def __init__(self, config_path: str = CONFIG_PATH):
        self.config_path = config_path
        self._window = None  # set by the GUI so the API can open native dialogs
        # _lock guards in-memory state only (job claims, progress, the lists below). Network, nvidia-smi,
        # uninstalls and PowerShell run outside it; the log has a lock of its own so a slow call never
        # stops it (or the polls that read it).
        self._lock = threading.RLock()
        self._log_lock = threading.Lock()
        self._bridge_job = BackgroundJob("uetl-bridge")
        self._opening: dict[str, float] = {}  # slug -> time.monotonic() until which the game counts as opening
        self._profile_ops: set[str] = set()  # slugs whose mod or profile is being removed
        self._ollama_starting = False
        self._shut_down = False  # AP2: _shutdown runs once
        self._ollama_off: dict[str, float] = {}  # AP1: endpoint -> time.monotonic() until which it counts as off
        self._play_processes: dict[str, subprocess.Popen] = {}
        self._ollama_model_lock = threading.RLock()
        self._active_ollama_calls = 0
        self._pending_ollama_unloads: list[tuple[str, str]] = []
        # retries of a deferred unload (see _schedule_unload_retry_locked); the generation tells
        # a late callback that a newer timer has replaced it
        self._unload_timer: threading.Timer | None = None
        self._unload_generation = 0
        self._unload_warned: set[str] = set()
        self._unload_failures: dict[tuple[str, str], int] = {}  # AP12: failed tries per pending unload
        self._ai_test_lock = threading.Lock()  # one test of a model at a time (ai_setup_test)
        self._ai_test_run = 0  # the newest one: an older one stops
        self._ai_test_left = ""  # the id of the one the screen left (ai_setup_test_stop)
        self._logs = collections.deque(maxlen=1000)
        self._log_entries = collections.deque(maxlen=1000)  # Fase 8: the same lines, with code and params
        # Q7: the same lines in uetl-ui.log (the deque is gone when the window closes); one rotation
        # (uetl-ui.log.1) at 1 MB, like uetl-play.log and the mod's uetl.log
        self._log_file = os.path.join(os.path.dirname(os.path.abspath(config_path)), "uetl-ui.log")
        self._log_writes = 0
        rotate_log(self._log_file)
        self._translate_job = BackgroundJob("uetl-translate")
        self._progress = {"running": False, "done": 0, "total": 0, "label": "", "error": "", "slug": ""}
        # sys.stdout is process-wide: one capture at a time (install_game, remove_game_mod, delete_game_profile).
        # Lock order: self._lock -> self._capture_lock; install_game never takes self._lock while capturing.
        self._capture_lock = threading.RLock()
        self._ollama_proc: subprocess.Popen | None = None
        self._pull_job = BackgroundJob("uetl-pull")
        self._pull = {"running": False, "model": "", "status": "", "completed": 0, "total": 0, "error": ""}
        self._vram_cache: tuple[float, dict] | None = None
        self._opus_job = BackgroundJob("uetl-opus-download")
        self._opus_download = {
            "status": "not_installed",
            "model_id": opus_model.MODEL_ID,
            "source_lang": "ja",
            "target_lang": "en",
            "downloaded_bytes": 0,
            "total_bytes": opus_model.MODEL_SIZE_BYTES,
            "progress": 0,
            "file": "",
            "file_index": 0,
            "file_count": len(opus_model.MODEL_FILES),
            "error": "",
        }
        self._images: dict[str, GameImages] = {}  # slug -> its image worker, scan state and log
        self._ocr_job = BackgroundJob("uetl-ocr-download")
        self._ocr_download = {
            "status": "idle",
            "file": "",
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "progress": 0,
            "error": "",
        }

    # ------------------------------------------------------------ dispatch
    def dispatch(self, name: str, args: list) -> dict:
        if not isinstance(name, str) or name not in _DISPATCH_METHODS:
            return {"ok": False, "error": f"unknown method: {name}"}
        if not isinstance(args, list):
            return {"ok": False, "error": "invalid arguments: args must be a list"}

        fn = getattr(self, name, None)
        if not callable(fn):
            return {"ok": False, "error": f"unknown method: {name}"}
        try:
            result = fn(*args)
        except TypeError as exc:
            return {"ok": False, "error": f"invalid arguments: {exc}"}
        except Exception as exc:  # noqa: BLE001 - a plain callable (or a mock) that is not @api_method
            return {"ok": False, "error": str(exc) or type(exc).__name__}
        if not isinstance(result, dict):
            return {"ok": False, "error": f"invalid response from API method: {name}"}
        return with_codes(result)


# Only the methods marked ``@api_method`` are part of the WebView API; internal helpers stay private.
_DISPATCH_METHODS = frozenset(
    name for name in dir(Api) if getattr(getattr(Api, name, None), "_exposed", False)
)
