"""Bridge between the UE4SS Lua mod and the translation store.

The mod cannot speak HTTP, so it appends every source-language string it finds
to ``pending.txt`` (base64, one per line) and reads translations from
``cache.lua``. ``settings.lua`` tells the mod which language to look for.
This module keeps ``translations.json`` in sync with those files and exports the
Lua cache used by the game.

``translations.json`` is shared with the GUI, the CLI and the image worker, so
this loop never keeps a private copy it later writes back: every change goes
through :meth:`Store.edit` (lock, re-read, change, save).
"""
from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import threading
import time
from typing import Callable

from . import numbers
from .defaults import DEFAULT_BATCH
from .fileio import write_atomic
from .messages import msg
from .store import STATUS_FAILED, STATUS_TRANSLATED, Store, StoreError, order_key, store_lock

PENDING = "pending.txt"
CACHE = "cache.lua"
SETTINGS = "settings.lua"
LIVE_HISTORY = 4  # previous lines sent as context (measured)
REST_SLICE = 2.0  # the pause after failures checks the config every slice of this length (T5)
LIVE_TIMEOUT = 120  # seconds to wait for a live request; "Retranslate" uses the config's (T4)


def lua_quote(text: str) -> str:
    out = ['"']
    for ch in text:
        if ch == "\\":
            out.append("\\\\")
        elif ch == '"':
            out.append('\\"')
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif ord(ch) < 0x20:
            out.append(f"\\{ord(ch):03d}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def read_version(path: str) -> int:
    """Version number in the ``-- version N`` header of a generated Lua file (0 if none)."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            first = fh.readline()
    except OSError:
        return 0
    match = re.match(r"^--\s*version\s*(\d+)", first)
    return int(match.group(1)) if match else 0


def next_version(path: str) -> int:
    """A version strictly greater than the one on disk.

    The mod reloads a file only when the number changes, and several writers
    (bridge, GUI, image worker) export the same files. Time-based numbers from
    two writers in the same second used to collide and the newer file was ignored.
    """
    return max(int(time.time()), read_version(path) + 1)


def export_cache(store: Store, mod_dir: str, version: int | None = None) -> int:
    """Write <mod_dir>/cache.lua with every ready translation. Returns the version.

    Returns 0 and writes nothing when ``mod_dir`` is empty, relative (a profile
    without game_exe) or not an existing folder: the mod is not installed there
    and the folder is never created just to hold the cache.
    """
    if not mod_dir or not os.path.isabs(mod_dir) or not os.path.isdir(mod_dir):
        return 0
    pairs = [(e.source, e.target) for e in store._sorted() if e.target and e.status == STATUS_TRANSLATED]
    # A number template the translator could not keep ("{0}月" became "December"): false tells
    # the mod to ask for those texts with their real numbers instead (numbers.py).
    refused = [e.source for e in store._sorted() if e.status == STATUS_FAILED and numbers.is_template(e.source)]
    if version is None:
        version = next_version(os.path.join(mod_dir, CACHE))
    lines = [f"-- version {version}", "return {"]
    for src, dst in pairs:
        lines.append(f"  [{lua_quote(src)}] = {lua_quote(dst)},")
    for src in refused:
        lines.append(f"  [{lua_quote(src)}] = false,")
    lines.append("}")
    payload = "\n".join(lines) + "\n"

    write_atomic(os.path.join(mod_dir, CACHE), payload)
    return version


def cache_digest(store: Store) -> str:
    """Fingerprint of what ``export_cache`` writes: the translations and the refused number templates."""
    refused = sorted(e.source for e in store.entries.values()
                     if e.status == STATUS_FAILED and numbers.is_template(e.source))
    payload = {"translations": store.translations(), "refused": refused}
    return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


# Keys the player can pick for the image scan (UE4SS RegisterKeyBind codes live
# in images.lua). F9 is taken: it reapplies the translated images.
SCAN_KEYS = ("F1", "F2", "F3", "F4", "F5", "F6", "F7", "F8", "F10", "F11", "F12",
             "Insert", "Home", "End", "PageUp", "PageDown", "Pause", "ScrollLock")
DEFAULT_SCAN_KEY = "F8"


def _current_scan_key(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as fh:
            found = re.search(r'image_scan_key\s*=\s*"([^"]+)"', fh.read())
    except OSError:
        return DEFAULT_SCAN_KEY
    return found.group(1) if found and found.group(1) in SCAN_KEYS else DEFAULT_SCAN_KEY


def _current_translate_combos(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as fh:
            found = re.search(r"translate_combos\s*=\s*(true|false)", fh.read())
    except OSError:
        return True
    return found.group(1) != "false" if found else True


def _current_font_fallback(path: str) -> bool:
    try:
        with open(path, encoding="utf-8") as fh:
            found = re.search(r"font_fallback\s*=\s*(true|false)", fh.read())
    except OSError:
        return False
    return found.group(1) == "true" if found else False


def write_settings(mod_dir: str, source_lang: str, scan_key: str | None = None,
                   translate_combos: bool | None = None, font_fallback: bool | None = None) -> bool:
    """Write <mod_dir>/settings.lua: the language to collect, the image-scan key and whether
    the options of drop-down lists are translated.

    ``scan_key`` / ``translate_combos`` / ``font_fallback`` None keep what is already in the file
    (a new file: F8, combos on, font fallback off). Returns True when the file changed. The mod re-reads it while the game runs.
    """
    if not mod_dir or not os.path.isdir(mod_dir):
        return False
    path = os.path.join(mod_dir, SETTINGS)
    if scan_key is None:
        scan_key = _current_scan_key(path)
    if scan_key not in SCAN_KEYS:
        scan_key = DEFAULT_SCAN_KEY
    if translate_combos is None:
        translate_combos = _current_translate_combos(path)
    if font_fallback is None:
        font_fallback = _current_font_fallback(path)
    body = (f"return {{ source_lang = {lua_quote(source_lang or 'ja')}, "
            f"image_scan_key = {lua_quote(scan_key)}, "
            f"translate_combos = {'true' if translate_combos else 'false'}, "
            f"font_fallback = {'true' if font_fallback else 'false'} }}\n")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            current = fh.read()
        if current.split("\n", 1)[-1] == body:
            return False
    except OSError:
        pass
    write_atomic(path, f"-- version {next_version(path)}\n{body}")
    return True


HEAD_BYTES = 64


class PendingOffset(int):
    """Position in pending.txt, plus the first bytes of the file when it was read.

    The game recreates the file on every boot. If we only kept a number, a file
    that is already longer than the old position by the time we look would be
    read from the middle. When the first bytes changed, the file is another one.
    A plain ``int`` still works as an offset (it just cannot tell).
    """

    head: bytes = b""

    def __new__(cls, value: int, head: bytes = b""):
        obj = super().__new__(cls, value)
        obj.head = head
        return obj


def read_pending(mod_dir: str, offset: int = 0) -> tuple[PendingOffset, list[str]]:
    """Read complete new lines from pending.txt. Returns (new_offset, texts)."""
    path = os.path.join(mod_dir, PENDING)
    if not os.path.exists(path):
        return PendingOffset(0), []
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        head = fh.read(HEAD_BYTES)
        saved = getattr(offset, "head", b"")
        if size < offset or (offset and saved and head[: len(saved)] != saved):
            offset = 0  # truncated or recreated by the game (it does so on every boot)
        if size == offset:
            return PendingOffset(offset, head), []
        fh.seek(offset)
        data = fh.read()
    consumed = data.rfind(b"\n")
    if consumed < 0:
        return PendingOffset(offset, head), []  # incomplete line, wait for more
    texts = []
    for raw in data[:consumed].splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            text = base64.b64decode(raw, validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            continue
        if text:
            texts.append(text)
    return PendingOffset(offset + consumed + 1, head), texts


def pending_has_new(mod_dir: str, offset: int) -> bool:
    """True when the game wrote to pending.txt after ``offset`` (cheap: one stat)."""
    try:
        return os.path.getsize(os.path.join(mod_dir, PENDING)) != offset
    except OSError:
        return False


def _status_translated(_entry, _text) -> str:
    return STATUS_TRANSLATED


def close_translator(translator) -> None:
    """Release what a translator holds (a connection, a model); never raises."""
    close = getattr(translator, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001 - nothing useful to do about it
            pass


LOCK_NAME = ".uetl-bridge"  # store_lock adds ".lock": <mod folder>/.uetl-bridge.lock
EXIT_BUSY = 3  # another bridge already serves this game
LOCK_WAIT = 1.0  # a real second bridge holds the lock for good; this only rides out a probe (serving()) in flight
RETRY_SECONDS = 30.0  # after a translator could not be built, try again this often until it can


def serving(mod_dir: str) -> bool:
    """True when a bridge (of any process) holds the lock of this game's mod folder right now.

    A probe: it takes the lock and lets go at once. Whoever wants to run a bridge
    still calls :func:`run`, which takes the lock for good; this only lets a caller
    say why it did not start one.
    """
    if not os.path.isdir(mod_dir):
        return False
    try:
        with store_lock(os.path.join(mod_dir, LOCK_NAME), timeout=0, reentrant=False):
            return False
    except TimeoutError:
        return True
    except OSError:
        return False  # the lock file cannot be made (permissions): nobody serves it, and run() will say why


def run(
    store_path: str,
    mod_dir: str,
    translator=None,
    poll: float = 0.4,
    once: bool = False,
    log: Callable[[str], None] = print,
    stop: threading.Event | None = None,
    limit: int = 0,
    source_lang: str | None = None,
    scan_key: str | None = None,
    make_translator: Callable[[], object] | None = None,
    config_changed: Callable[[], bool] | None = None,
    use_translator: Callable[[object], contextlib.AbstractContextManager] | None = None,
    translate_combos: bool | None = None,
    font_fallback: bool | None = None,
) -> int:
    """Main loop: ingest -> translate -> export cache. Returns 0, or 3 when another bridge has the game.

    One bridge at a time serves a game, whoever starts it (the CLI, the ``play``
    shortcut or the interface): the mod folder holds a lock file while this runs.
    The folder is not created for it; with no mod folder there is nothing to serve
    and nothing to lock.

    A write that fails (the file is held open by the game, an antivirus or the
    GUI, or the store lock times out) is logged and tried again on the next lap:
    it never ends the bridge while the player is in the game.

    ``make_translator`` and ``config_changed`` keep the translator current: when
    ``config_changed()`` says the settings changed, checked at the top of a lap and
    between two blocks, ``make_translator()`` builds the new one (``None`` means
    "only collect"). If it raises, the old translator stays and the error is
    logged. ``use_translator(translator)`` is a context manager entered while a
    translator is in use and left when it is replaced or the bridge ends.
    """
    with contextlib.ExitStack() as held:
        if os.path.isdir(mod_dir):
            try:
                held.enter_context(store_lock(os.path.join(mod_dir, LOCK_NAME), timeout=LOCK_WAIT, reentrant=False))
            except TimeoutError:
                log(msg("log_bridge_other_running"))
                return EXIT_BUSY
            except OSError as exc:  # the lock file cannot be made (permissions, antivirus): serve without it
                log(msg("log_bridge_no_lock", error=exc))
        return _serve(store_path, mod_dir, translator, poll, once, log, stop, limit, source_lang, scan_key,
                      make_translator, config_changed, use_translator, held, translate_combos, font_fallback)


def _engine_of(translator) -> tuple[str, str]:
    """What answers the requests: the backend (the translator's class) and its model (T11).

    Two translators with the same engine differ only in settings (temperature, batch, URL of the
    same server...): a text the old one refused would most likely be refused again.
    """
    return (type(translator).__name__, str(getattr(translator, "model", "") or ""))


def _serve(
    store_path: str,
    mod_dir: str,
    translator,
    poll: float,
    once: bool,
    log: Callable[[str], None],
    stop: threading.Event | None,
    limit: int,
    source_lang: str | None,
    scan_key: str | None,
    make_translator: Callable[[], object] | None,
    config_changed: Callable[[], bool] | None,
    use_translator: Callable[[object], contextlib.AbstractContextManager] | None,
    cleanup: contextlib.ExitStack,
    translate_combos: bool | None = None,
    font_fallback: bool | None = None,
) -> int:
    warned: dict[str, float] = {}

    def warn(name: str, exc: BaseException) -> None:
        """Log a failed write; while it keeps failing, again only every 30 s."""
        now = time.monotonic()
        if now - warned.get(name, -1e9) >= 30:
            warned[name] = now
            log(msg("log_bridge_write_failed", name=name, error=exc))

    settings_done = not source_lang

    def sync_settings() -> None:
        nonlocal settings_done
        if settings_done:
            return
        try:
            changed = write_settings(mod_dir, source_lang, scan_key, translate_combos, font_fallback)
        except OSError as exc:  # TimeoutError is an OSError too
            warn(SETTINGS, exc)
            return
        settings_done = True
        if changed:
            log(msg("log_bridge_source_lang", lang=source_lang))

    sync_settings()
    # Read-only snapshot; refreshed after our own writes or when the file
    # changes on disk (GUI edit, CSV import, another worker).
    store = Store.load(store_path)  # a file that is already broken at the start ends the bridge, with the reason
    off = 0
    version = 0
    last_digest = ""
    digest_stale = True  # the digest of the translations is rebuilt only after the store changed
    unreadable = False  # translations.json cannot be read right now: wait for a file that can be
    failures = 0

    def reread() -> None:
        """Read translations.json again. A file that cannot be read keeps the last good copy, and it is said once.

        The player (or a text editor half way through a save) can leave the file broken while the game is
        running. Nothing is read from the game, translated or written until it can be read again; the
        game keeps the translations it already has in cache.lua.
        """
        nonlocal store, unreadable, digest_stale
        try:
            stamp = os.stat(store_path).st_mtime_ns  # before the read: a save that lands during it counts
        except OSError:
            stamp = 0
        try:
            fresh = Store.load(store_path)
        except StoreError as exc:
            store.mtime_ns = stamp  # same broken file: not read again until it is saved again
            unreadable = True
            log(msg("log_bridge_store_unreadable", error=exc))
            return
        if unreadable:
            log(msg("log_bridge_store_readable"))
        unreadable = False
        store = fresh
        digest_stale = True

    def read_failed() -> None:
        """A ``Store.edit`` failed to read the file: read it again on the next lap (``reread`` says why)."""
        nonlocal unreadable
        unreadable = True
        store.mtime_ns = -1  # never equal to a real modification time
    log(msg("log_bridge_mod", path=mod_dir))
    log(msg("log_bridge_store", path=store_path, count=len(store.entries)))

    # The context of the translator in use (use_translator) is left when it is replaced or the
    # bridge ends; a translator made here is closed at the end, a replaced one right away.
    scope = cleanup.enter_context(contextlib.ExitStack())
    made_here: list = []
    cleanup.callback(lambda: [close_translator(item) for item in made_here])

    def adopt() -> None:
        """Take ``translator`` into use: its scope, its log line, the live history."""
        scope.close()
        if translator is None:
            return
        if use_translator is not None:
            scope.enter_context(use_translator(translator))
        details = f"batch={getattr(translator, 'batch', 0)}"
        if getattr(translator, "backend", "") == "ctranslate2":
            details += " backend=CPU/INT8"
        elif hasattr(translator, "num_ctx"):
            details += f" ctx={translator.num_ctx} predict={getattr(translator, 'num_predict', '-')}"
        log(msg("log_bridge_translator", translator=getattr(translator, "label", "") or type(translator).__name__,
                model=getattr(translator, "model", "?") or "?", details=details))
        if hasattr(translator, "history_size"):
            translator.history_size = LIVE_HISTORY  # the last lines go along as context
        timeout = getattr(translator, "timeout", None)
        if isinstance(timeout, (int, float)) and timeout > LIVE_TIMEOUT:
            # In play a stuck server must not hold the game's queue for ten minutes (T4); the
            # first request, with the model still loading, fits in LIVE_TIMEOUT.
            translator.timeout = LIVE_TIMEOUT

    retry_at = 0.0  # when a translator that could not be built is tried again (0: nothing to retry)

    def refresh_translator() -> None:
        """Build a new translator when the settings changed; the old one stays if that fails.

        A failure is not forgotten: the change was already reported by ``config_changed``, so the
        build is tried again every ``RETRY_SECONDS`` (a model that finishes downloading, a server
        that comes up) and not only when the settings change once more.
        """
        nonlocal translator, retry_at, store, digest_stale
        if make_translator is None or config_changed is None:
            return
        changed = config_changed()
        retrying = bool(retry_at) and time.monotonic() >= retry_at
        if not changed and not retrying:
            return
        try:
            fresh = make_translator()
        except Exception as exc:  # noqa: BLE001 - a bad setting must not stop the game's bridge
            retry_at = time.monotonic() + RETRY_SECONDS
            if changed:  # said once per change, not at every retry
                log(msg("log_bridge_translator_not_updated", error=exc))
            return
        retry_at = 0.0
        previous, translator = translator, fresh
        if fresh is not None:
            made_here.append(fresh)
        close_translator(previous)
        if previous in made_here:
            made_here.remove(previous)
        log(msg("log_bridge_translator_updated"))
        adopt()
        if previous is not None and fresh is not None and _engine_of(previous) != _engine_of(fresh):
            # T11: the "failed" ones were refused by the old model; the new one gets one try at them.
            try:
                with Store.edit(store_path) as edited:
                    revived = edited.retry_failed()
            except (StoreError, OSError) as exc:
                log(msg("log_bridge_requeue_failed", error=exc))
                return
            store = edited
            digest_stale = True
            if revived:
                log(msg("log_bridge_requeued", count=revived))

    adopt()
    log(msg("log_bridge_watching"))

    def wait(seconds: float) -> bool:
        """Sleep; True when asked to stop."""
        if stop is not None:
            return stop.wait(seconds)
        time.sleep(seconds)
        return False

    def rest(seconds: float) -> bool:
        """The pause after failures, in slices: a translator fixed meanwhile ends it (T5). True: stop."""
        nonlocal failures
        end = time.monotonic() + seconds
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                return False
            if wait(min(REST_SLICE, remaining)):
                return True
            before = translator
            refresh_translator()
            if translator is not before:
                failures = 0  # a new translator: the count of failures was the old one's
                return False

    while True:
        sync_settings()
        refresh_translator()
        if unreadable:
            if store.changed_on_disk():
                reread()
            if unreadable:  # still the same broken file: pending.txt stays unread for later
                if once or wait(poll):
                    return 0
                continue
        previous_off = off
        off, texts = read_pending(mod_dir, off)
        if texts:
            try:
                with Store.edit(store_path) as fresh:
                    added = sum(1 for text in texts if fresh.ensure(text))
            except StoreError:
                read_failed()
                off = previous_off  # the lines are still in pending.txt: read them again
            except OSError as exc:
                warn("translations.json", exc)
                off = previous_off  # the lines are still in pending.txt: read them again
            else:
                store = fresh
                digest_stale = True
                if added:
                    log(msg("log_bridge_new_strings", count=added, total=len(store.entries)))
        elif store.changed_on_disk():
            reread()

        if translator is not None and not unreadable:
            todo = store.pending()
            if limit:
                todo = todo[:limit]
            if todo:
                ready = len(store.translations())
                log(msg("log_bridge_queue", queue=len(todo), ready=ready))
                # Newest first: the line on screen now is the one the player is
                # waiting for. Each block reaches the game as soon as it is done.
                todo.sort(key=order_key, reverse=True)
                size = max(1, int(getattr(translator, "batch", 0) or DEFAULT_BATCH))
                answered = 0
                for start in range(0, len(todo), size):
                    if start:  # the first block follows the check at the top of the lap
                        refresh_translator()
                        if translator is None:
                            break  # the settings now say "only collect"
                    block = sorted(todo[start : start + size], key=order_key)
                    expected = {e.id: e.target for e in block}
                    refused: set[str] = set()  # answered with no translation and no error
                    started = time.time()
                    down = False  # the service is out: what was refused is saved, then the lap ends
                    try:
                        result = translator.translate_all(block, ignore_limit=True, rejected=refused)
                    except Exception as exc:  # noqa: BLE001 - keep serving the game
                        log(msg("log_bridge_ai_failed", error=exc))
                        result = dict(getattr(exc, "partial", None) or {})  # what came before the error
                        down = True
                    elapsed = time.time() - started
                    got = sum(1 for text in result.values() if text)
                    if not got and not refused:
                        break  # nothing came back and nobody refused: the server is not answering
                    # A block in which every text was refused does not end the lap (T3.2): the
                    # service answered, so the next blocks go on.
                    answered += got + len(refused)
                    try:
                        with Store.edit(store_path) as fresh:
                            ok = fresh.apply_results(result, expected, _status_translated)
                            gave_up = fresh.record_rejected(refused, expected)
                    except StoreError:
                        read_failed()
                        break  # nothing can be saved until the file can be read again
                    except OSError as exc:
                        warn("translations.json", exc)
                        break  # the queue is rebuilt from the file on the next lap
                    store = fresh
                    digest_stale = True
                    if gave_up:
                        log(msg("log_bridge_gave_up", count=gave_up))
                    if ok:
                        log(msg("log_bridge_translated", count=ok, seconds=f"{elapsed:.1f}"))
                        try:
                            version = export_cache(store, mod_dir)
                        except OSError as exc:
                            # last_digest stays as it was: the end of the lap writes it again
                            warn(CACHE, exc)
                        else:
                            # 0: the mod folder is not there, nothing was written; last_digest stays
                            if version:
                                last_digest = cache_digest(store)
                    if got > ok:
                        log(msg("log_bridge_kept_edited", count=got - ok))
                    if stop is not None and stop.is_set():
                        return 0
                    if down:
                        break
                    if start + size < len(todo) and pending_has_new(mod_dir, off):
                        break  # new text on screen: read it before the rest of the queue
                if answered:
                    failures = 0
                else:
                    failures += 1
                    pause = min(120, 5 * (2 ** min(failures - 1, 5)))
                    log(msg("log_bridge_no_translation", count=failures, seconds=pause))
                    if getattr(translator, "uses_ollama", False):  # VRAM is a local model's problem only
                        log(msg("log_bridge_vram_hint"))
                    if not once and rest(pause):
                        return 0

        if digest_stale:
            digest = cache_digest(store)
            digest_stale = False
            if digest != last_digest:
                try:
                    version = export_cache(store, mod_dir)
                except OSError as exc:
                    warn(CACHE, exc)  # last_digest is not updated: the next lap compares again
                    digest_stale = True
                else:
                    # 0: the mod folder is not there, nothing was written; no log and last_digest
                    # stays, so the next change of the store tries again (no retry on every lap)
                    if version:
                        last_digest = digest
                        log(msg("log_bridge_cache", version=version, count=len(store.translations())))

        if once:
            return 0
        if wait(poll):
            return 0
