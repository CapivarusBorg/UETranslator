"""Background work of the interface: one thread, one stop signal per run, one place to read its state.

The interface runs several long jobs (the bridge, a batch translation, model downloads, the
image worker of a game). Each used to keep a ``Thread`` and an ``Event`` in separate attributes,
and "stop" followed by "start" cleared the *shared* event: a thread that had not noticed the stop
yet (a slow call to the AI) woke up with the event cleared and went on, next to the new one.
``BackgroundJob`` creates a new ``Event`` for every run, so an old thread only ever sees its own,
and refuses to start while the previous run is still alive.
"""
from __future__ import annotations

import threading
from typing import Callable

RUNNING = "running"    # what ``start`` answers while the previous run is alive
STOPPING = "stopping"  # ... and was already asked to stop, but has not ended yet


class BackgroundJob:
    def __init__(self, name: str):
        self.name = name
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()  # the stop signal of the current (or last) run
        self._info: dict = {}

    def start(self, target: Callable, *args, info: dict | None = None, **kwargs) -> str:
        """Run ``target(stop, *args, **kwargs)`` in a new daemon thread.

        ``stop`` is the ``threading.Event`` of this run only. ``info`` is kept with the run
        (which game, which mode) and comes back from :meth:`state`. Returns ``""`` when the
        run started, ``"running"`` or ``"stopping"`` when the previous one is still alive.
        """
        with self._lock:
            thread = self._thread
            if thread is not None and thread.is_alive():
                return STOPPING if self._stop.is_set() else RUNNING
            stop = threading.Event()
            self._stop = stop
            self._info = dict(info or {})
            self._thread = threading.Thread(
                target=target, args=(stop, *args), kwargs=kwargs, name=self.name, daemon=True
            )
            self._thread.start()
            return ""

    @property
    def running(self) -> bool:
        thread = self._thread  # read once: it can be replaced between two reads
        return thread is not None and thread.is_alive()

    @property
    def stopping(self) -> bool:
        return self.state()["stopping"]

    def state(self) -> dict:
        """``{"running", "stopping", **info}`` of the current (or last) run, read together."""
        with self._lock:
            thread, stop, info = self._thread, self._stop, dict(self._info)
        running = thread is not None and thread.is_alive()
        return {"running": running, "stopping": running and stop.is_set(), **info}

    def stop(self, timeout: float = 0.0) -> bool:
        """Ask the current run to stop and wait up to ``timeout`` seconds. True when it has ended.

        The run is never abandoned: a thread still alive after ``timeout`` keeps its own (set)
        event and ``start`` refuses until it ends.
        """
        with self._lock:
            thread, stop = self._thread, self._stop
        if thread is None:
            return True
        stop.set()
        return self.join(timeout)

    def join(self, timeout: float | None = None) -> bool:
        """Wait for the current run to end; True when no run is alive."""
        thread = self._thread
        if thread is None:
            return True
        if thread is not threading.current_thread():
            thread.join(timeout)
        return not thread.is_alive()
