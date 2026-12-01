"""Translate a list of texts block by block, saving each block as it comes (C2).

The CLI (``uetl.py translate``) and the interface ("Translate queue",
"Retranslate everything") both go through here, so a server that goes away in
the middle, or a Ctrl+C, keeps every block already done: each block is applied
to ``translations.json`` under the store lock, the refusals are counted, and
``cache.lua`` is written when what the game reads changed.

The bridge has its own loop (newest first, one block at a time, the game's
pending file read between blocks); this one is for a whole queue at once.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import bridge as bridge_mod
from .store import Store


@dataclass
class RunReport:
    saved: int = 0  # translations written to the store
    kept: int = 0  # translations not written: the text was edited elsewhere meanwhile
    gave_up: int = 0  # texts that became "failed" (refused several times)
    #: What the last cache.lua write did: idle (nothing changed), written, failed (the game
    #: holds the file) or no_mod (the mod folder does not exist).
    cache_state: str = "idle"
    cache_error: str = ""
    stopped: bool = False  # should_stop() asked to stop
    #: Why the run ended early: the translator raised (server gone, Ctrl+C). Every block
    #: before it is saved.
    error: BaseException | None = None


def translate_and_save(
    translator,
    store_path: str,
    mod_dir: str,
    todo: list,
    *,
    step: int,
    workers: int = 1,
    should_stop: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    on_cache_error: Callable[[OSError], None] | None = None,
) -> RunReport:
    """Translate *todo* (store entries) in blocks of *step*, saving after each block.

    ``on_progress(done, total)`` follows the translator inside a block. An exception
    from the translator (``TranslatorUnavailable``, ``KeyboardInterrupt``...) ends the
    run: it goes in ``report.error`` and is not raised, so the caller says what was
    saved and picks its exit code.
    """
    report = RunReport()
    total = len(todo)
    step = max(1, step)
    for start in range(0, total, step):
        if should_stop and should_stop():
            report.stopped = True
            break
        block = todo[start : start + step]
        refused: set[str] = set()  # answered with no translation and no error
        progress = None
        if on_progress is not None:
            def progress(done, _total, base=start):
                on_progress(min(total, base + done), total)
        try:
            result = translator.translate_all(
                block,
                on_progress=progress,
                ignore_limit=True,
                workers=workers,
                should_stop=should_stop,
                rejected=refused,
            )
        except BaseException as exc:  # noqa: BLE001 - includes KeyboardInterrupt: save what came before
            report.error = exc
            # What this block brought before the error (TranslatorUnavailable.partial) is saved too.
            result = dict(getattr(exc, "partial", None) or {})
        # Only lines nobody touched while the translator worked are replaced.
        expected = {e.id: e.target for e in block}
        version = 0
        cache_error: OSError | None = None
        with Store.edit(store_path) as fresh:
            before = fresh.translations()
            ok = fresh.apply_results(result, expected)
            report.gave_up += fresh.record_rejected(refused, expected)
            # cache.lua is written from the copy being saved, under the store lock, and only
            # when what the game reads changed.
            changed = fresh.translations() != before
            if changed:
                try:
                    version = bridge_mod.export_cache(fresh, mod_dir)
                except OSError as exc:
                    # Caught here: an exception leaving the block would drop the whole edit.
                    cache_error = exc
        report.saved += ok
        report.kept += sum(1 for text in result.values() if text) - ok
        if cache_error is not None:
            report.cache_state = "failed"
            report.cache_error = str(cache_error)
            if on_cache_error is not None:
                on_cache_error(cache_error)
        elif changed:
            report.cache_state = "written" if version else "no_mod"
        if report.error is not None:
            break
    if should_stop and should_stop() and report.error is None:
        report.stopped = True
    return report
