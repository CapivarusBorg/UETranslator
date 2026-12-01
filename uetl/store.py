"""Translation store: a plain JSON file that is easy to edit by hand or with an AI."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Iterator

from . import fileio
from .fileio import write_atomic

STATUS_NEW = "new"
STATUS_TRANSLATED = "translated"
STATUS_FAILED = "failed"
# Stores written before the character limit was removed may still say this.
_LEGACY_TOO_LONG = "too_long"


class StoreError(ValueError):
    """translations.json exists but cannot be read: broken JSON, or JSON that is not a list of entries.

    It is a ValueError because ``json.load`` raised one before (a handler written for that still matches).
    The file is never overwritten after this: an edit raises before it saves.
    """


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_THREAD_LOCKS: dict[str, threading.RLock] = {}
_THREAD_LOCKS_GUARD = threading.Lock()


def _thread_lock(path: str) -> threading.RLock:
    key = os.path.normcase(os.path.abspath(path))
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = _THREAD_LOCKS[key] = threading.RLock()
        return lock


_HELD = threading.local()  # per thread: {normalized path: how many nested blocks hold it}


@contextlib.contextmanager
def store_lock(path: str, timeout: float = 30.0, reentrant: bool = True) -> Iterator[None]:
    """Exclusive lock on a file, across threads *and* processes (``<path>.lock`` is the lock file).

    The GUI, the ``play`` process started by the shortcut, the CLI and the image
    worker can all write the same ``translations.json``. Every read-modify-write
    must happen inside this lock (use :meth:`Store.edit`), otherwise the last
    writer silently drops what the others saved. The bridge uses the same lock on
    ``<mod folder>/.uetl-bridge`` to be the only one serving a game.

    The thread that already holds the lock can take it again (the nested block
    does not touch the file lock, and only the outermost block releases it). With
    ``reentrant=False`` it is refused with ``TimeoutError`` instead, like any other
    holder: a lock that means "I am the only one" must not let a second run through.
    """
    key = os.path.normcase(os.path.abspath(path))
    held = getattr(_HELD, "depth", None)
    if held is None:
        held = _HELD.depth = {}
    if held.get(key):
        if not reentrant:
            raise TimeoutError(f"already locked by this thread: {path}")
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    tlock = _thread_lock(path)
    if not tlock.acquire(timeout=timeout):
        raise TimeoutError(f"timed out waiting for the lock on {path}")
    try:
        lock_path = os.path.abspath(path) + ".lock"
        os.makedirs(os.path.dirname(lock_path) or ".", exist_ok=True)
        fh = open(lock_path, "a+b")
        try:
            _lock_file(fh, timeout, path)
            held[key] = 1
            try:
                yield
            finally:
                held.pop(key, None)
                _unlock_file(fh)
        finally:
            fh.close()
    finally:
        tlock.release()


def _lock_file(fh, timeout: float, path: str) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if os.name == "nt":
                import msvcrt

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"timed out waiting for the lock on {path}") from None
            time.sleep(0.05)


def _unlock_file(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _mtime_ns(path: str) -> int:
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def _status_of(raw_status) -> str:
    """The limit is gone: a text that was "too long" waits for a translation again (its target stays)."""
    status = raw_status or STATUS_NEW
    return STATUS_NEW if status == _LEGACY_TOO_LONG else status


def make_id(source: str) -> str:
    return hashlib.sha1(source.encode("utf-16-le")).hexdigest()[:12]


# The interface puts the id into HTML; only the format the app itself writes is accepted.
_ENTRY_ID_RE = re.compile(r"^[0-9a-f]{12}$")


_SPACE_RUN = re.compile(r"[\t ]+")


def normalize(text: str) -> str:
    """The form the mod compares texts in (``normalize`` in main.lua, the same rules, T7).

    No zero-width space, ``\\r\\n`` and ``\\r`` become ``\\n``, no ASCII space at the ends,
    and a run of spaces and tabs is one space. The store keeps the text as the game
    shows it; this form only says when two texts are the same one.
    """
    text = (text or "").replace("​", "")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = text.strip(" \t\n\v\f\r")
    return _SPACE_RUN.sub(" ", text)


def order_key(entry: "Entry") -> tuple:
    """The order texts arrived in: the second they were seen, then the order inside it (T6)."""
    return (entry.first_seen, entry.seq, entry.id)


@dataclass
class Entry:
    id: str
    source: str
    target: str = ""
    status: str = STATUS_NEW
    first_seen: str = field(default_factory=utcnow)
    translated_at: str = ""
    note: str = ""
    attempts: int = 0  # times the AI answered without a usable translation (see record_rejected)
    # Order of arrival (T6): first_seen has a resolution of one second, and a burst of texts
    # (a menu, a dialogue) shares the second. 0 in entries from before it existed.
    seq: int = 0

    @property
    def done(self) -> bool:
        return bool(self.target) and self.status == STATUS_TRANSLATED


class Store:
    def __init__(self, path: str, meta: dict | None = None):
        self.path = path
        self.meta = meta or {}
        self.entries: dict[str, Entry] = {}
        self._dirty = False
        self.mtime_ns = 0  # file mtime when this copy was loaded/saved
        self._last_seq = 0  # the highest Entry.seq in this copy
        self._by_form: dict[str, str] = {}  # normalize(source) -> id, so a spacing variant is not new (T7)

    # ---------------------------------------------------------------- io
    @classmethod
    def load(cls, path: str) -> "Store":
        store = cls(path)
        if not os.path.exists(path):
            return store
        store.mtime_ns = _mtime_ns(path)
        try:
            # utf-8-sig: Notepad and some editors put a byte order mark at the start when they save;
            # read_text waits out a writer swapping the file in (AP4)
            data = json.loads(fileio.read_text(path, encoding="utf-8-sig"))
        except ValueError as exc:  # json.JSONDecodeError and UnicodeDecodeError
            raise StoreError(
                f"{path} is not valid JSON ({exc}); fix the file (or put a copy back) and save it again"
            ) from exc
        if not isinstance(data, dict):
            raise StoreError(f"{path} must hold a JSON object with an \"entries\" list")
        store.meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        entries = data.get("entries", [])
        if not isinstance(entries, list):
            raise StoreError(f"{path}: \"entries\" must be a list")
        for number, raw in enumerate(entries, 1):
            try:
                store._add_raw(raw)
            except (KeyError, TypeError, ValueError, AttributeError) as exc:
                raise StoreError(f"{path}: entry {number} is not valid ({exc})") from exc
        return store

    def _add_raw(self, raw) -> None:
        """One entry of the file. Raises when it is not an object with a text ``source`` (and text ``target``)."""
        if not isinstance(raw, dict):
            raise TypeError("it must be an object")
        source = raw.get("source")
        if not isinstance(source, str):
            raise ValueError("it needs a \"source\" text")
        target = raw.get("target", "") or ""
        if not isinstance(target, str):
            raise TypeError("\"target\" must be text")
        raw_id = str(raw.get("id") or "")
        if not _ENTRY_ID_RE.match(raw_id):
            # A hand-edited or third-party file may carry anything here; the id goes into the
            # page, so it is recalculated instead of accepted.
            raw_id = make_id(source)
        e = Entry(
            id=raw_id,
            source=source,
            target=target,
            status=_status_of(raw.get("status")),
            first_seen=raw.get("first_seen") or utcnow(),
            translated_at=raw.get("translated_at") or "",
            note=raw.get("note") or "",
            attempts=int(raw.get("attempts") or 0),
            seq=int(raw.get("seq") or 0),
        )
        self.entries[e.id] = e
        self._last_seq = max(self._last_seq, e.seq)
        self._by_form.setdefault(normalize(e.source), e.id)

    def save(self) -> None:
        self.meta["updated"] = utcnow()
        self.meta.setdefault("tool", "uetl")
        self.meta.setdefault("format", 1)
        payload = {"meta": self.meta, "entries": [asdict(e) for e in self._sorted()]}
        # newline=None: the platform's line ending, as this file always had.
        write_atomic(self.path, json.dumps(payload, ensure_ascii=False, indent=2), newline=None)
        self._dirty = False
        self.mtime_ns = _mtime_ns(self.path)

    @classmethod
    @contextlib.contextmanager
    def edit(cls, path: str) -> Iterator["Store"]:
        """Lock, load the current file, yield it, and save it if it changed.

        This is the only safe way to modify a store that another thread or
        process may also be writing. A nested ``edit`` of the same file in the
        same thread gets the outer copy (nothing is loaded or saved again): the
        outermost block saves once, so no change made inside is lost.
        """
        key = os.path.normcase(os.path.abspath(path))
        open_stores = getattr(_HELD, "stores", None)
        if open_stores is None:
            open_stores = _HELD.stores = {}
        if key in open_stores:
            yield open_stores[key]
            return
        with store_lock(path):
            store = cls.load(path)
            open_stores[key] = store
            try:
                yield store
                if store._dirty:
                    store.save()
            finally:
                open_stores.pop(key, None)

    def changed_on_disk(self) -> bool:
        """True when someone else rewrote the file after this copy was read."""
        return _mtime_ns(self.path) != self.mtime_ns

    def _sorted(self) -> list[Entry]:
        return sorted(self.entries.values(), key=order_key)

    def pending(self) -> list[Entry]:
        """Entries that wait for a translation. A "failed" one is out of the queue."""
        return [e for e in self._sorted() if not e.done and e.status != STATUS_FAILED]

    def remove(self, entry_ids: Iterable[str]) -> int:
        """Drop these entries. Returns how many were there."""
        removed = 0
        for entry_id in entry_ids:
            entry = self.entries.pop(entry_id, None)
            if entry is not None:
                removed += 1
                form = normalize(entry.source)
                if self._by_form.get(form) == entry_id:
                    del self._by_form[form]
        if removed:
            self._dirty = True
        return removed

    def set_translation(self, entry_id: str, target: str, status: str = STATUS_TRANSLATED, note: str = "") -> None:
        e = self.entries.get(entry_id)
        if not e:
            return
        e.target = target
        e.status = status
        e.translated_at = utcnow() if target else ""
        e.attempts = 0  # whatever was refused before, this text has an answer now
        if note:
            e.note = note
        self._dirty = True

    def record_rejected(self, ids: Iterable[str], expected: dict[str, str], max_attempts: int = 3) -> int:
        """Count one more refusal for each id the AI answered without a translation.

        ``expected`` is the same snapshot ``apply_results`` takes (id -> target when
        the work started): an entry that someone translated meanwhile is left
        alone. At ``max_attempts`` the entry becomes "failed" and leaves the queue,
        so the bridge stops asking for it every lap. Returns how many turned
        "failed" now.
        """
        failed = 0
        for eid in ids:
            entry = self.entries.get(eid)
            if entry is None or eid not in expected or entry.status == STATUS_FAILED:
                continue
            if entry.target or entry.target != expected[eid]:
                continue
            entry.attempts += 1
            self._dirty = True
            if entry.attempts >= max_attempts:
                entry.status = STATUS_FAILED
                entry.note = f"the AI could not translate ({max_attempts} attempts)"
                failed += 1
        return failed

    def retry_failed(self, ids: Iterable[str] | None = None) -> int:
        """Put "failed" entries (all of them, or only ``ids``) back in the queue."""
        wanted = None if ids is None else set(ids)
        revived = 0
        for entry in self.entries.values():
            if entry.status != STATUS_FAILED or (wanted is not None and entry.id not in wanted):
                continue
            entry.status = STATUS_NEW
            entry.attempts = 0
            entry.note = ""
            revived += 1
        if revived:
            self._dirty = True
        return revived

    def apply_results(
        self,
        results: dict[str, str],
        expected: dict[str, str],
        status_for=None,
    ) -> int:
        """Apply translations computed from an older snapshot of this store.

        ``expected`` maps entry id -> the target the entry had when the work
        started. An entry whose target changed meanwhile (a manual edit, an
        import, another worker) is left alone, so slow AI calls never undo a
        newer human decision. ``status_for(entry, text)`` picks the status.
        Returns how many entries were updated.
        """
        applied = 0
        for eid, text in results.items():
            entry = self.entries.get(eid)
            if entry is None or not text or eid not in expected:
                continue
            if entry.target != expected[eid]:
                continue
            status = status_for(entry, text) if status_for else STATUS_TRANSLATED
            self.set_translation(eid, text, status=status)
            applied += 1
        return applied

    def ensure(self, source: str) -> bool:
        """Register a source string seen at runtime. True when it was new.

        The same text with other spacing at the ends (or ``\\r\\n`` for ``\\n``) is not new:
        the mod finds the translation by the normalized form either way.
        """
        eid = make_id(source)
        if eid in self.entries:
            return False
        form = normalize(source)
        if form in self._by_form and self._by_form[form] in self.entries:
            return False
        self._last_seq += 1
        self.entries[eid] = Entry(id=eid, source=source, seq=self._last_seq)
        self._by_form[form] = eid
        self._dirty = True
        return True

    def translations(self) -> dict[str, str]:
        return {e.source: e.target for e in self.entries.values() if e.target and e.status == STATUS_TRANSLATED}

    def stats(self) -> dict:
        total = len(self.entries)
        done = sum(1 for e in self.entries.values() if e.target and e.status == STATUS_TRANSLATED)
        failed = sum(1 for e in self.entries.values() if e.status == STATUS_FAILED)
        pending = sum(1 for e in self.entries.values() if not e.done and e.status != STATUS_FAILED)
        return {"total": total, "translated": done, "failed": failed, "pending": pending}
