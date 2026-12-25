"""Translate the queue, retranslate everything, export the cache, test a sentence and write the style."""
from __future__ import annotations

import json
import statistics
import threading
import time
from ... import bridge as bridge_mod, config
from ...defaults import AI_TEST_GOOD_SECONDS, AI_TEST_SLOW_SECONDS
from ...languages import language_name
from ...messages import msg
from ...store import STATUS_TRANSLATED, Store
from ...translate_run import translate_and_save
from .core import api_method

#: Lines the AI setup test translates when the game has no text collected yet, by source language
#: (anything else uses the English ones). Short, like most lines of a game.
AI_TEST_SAMPLES = {
    "ja": ["扉が開いた。", "ここで少し休もう。", "宝箱を見つけた！"],
    "zh-CN": ["门开了。", "我们在这里休息一下吧。", "你找到了一个宝箱！"],
    "ko": ["문이 열렸다.", "여기서 잠깐 쉬자.", "보물 상자를 찾았다!"],
    "en": ["The door is open.", "Let's rest here for a while.", "You found a treasure chest!"],
}
AI_TEST_LINES = 3


def processor_of(model: str, ps: dict | None, key) -> tuple[str, int]:
    """Where Ollama put ``model``, from an ``/api/ps`` answer: ("gpu" | "cpu" | "mixed" | "unknown", % on the card).

    "gpu" when at least 95% of it is in video memory, "cpu" when none is, "mixed" in between and
    "unknown" when the model is not listed (or there is no ``/api/ps``: an OpenAI-compatible server).
    ``key`` normalizes a model name (``model:latest`` is ``model``).
    """
    wanted = key(model or "")
    for item in (ps or {}).get("models") or []:
        if key(item.get("name") or item.get("model") or "") != wanted:
            continue
        size = int(item.get("size") or 0)
        vram = int(item.get("size_vram") or 0)
        if size <= 0:
            return "unknown", 0
        percent = round(vram * 100 / size)
        if vram >= 0.95 * size:
            return "gpu", min(100, percent)
        if vram == 0:
            return "cpu", 0
        return "mixed", percent
    return "unknown", 0


def verdict_of(seconds: float) -> str:
    """"good", "slow" or "too_slow" for the seconds per line of the AI setup test."""
    if seconds <= AI_TEST_GOOD_SECONDS:
        return "good"
    if seconds <= AI_TEST_SLOW_SECONDS:
        return "slow"
    return "too_slow"


class TranslateMixin:

    def _ai_test_samples(self, cfg: dict, slug: str | None) -> list[str]:
        """``AI_TEST_LINES`` lines to translate: the shortest collected ones of the game (over 6
        characters), completed with the fixed ones of its source language."""
        try:
            _s, game = config.active(cfg, slug)
        except Exception:  # noqa: BLE001 - a game that is gone: the fixed lines
            game = {}
        picked: list[str] = []
        if game:
            try:
                store = self._load_store(slug)
                sources = sorted({e.source.strip() for e in store.entries.values()
                                  if len(e.source.strip()) > 6 and "\n" not in e.source.strip()},
                                 key=lambda text: (len(text), text))
                picked = sources[:AI_TEST_LINES]
            except Exception:  # noqa: BLE001 - no store yet
                picked = []
        fixed = AI_TEST_SAMPLES.get(game.get("source_lang") or "ja", AI_TEST_SAMPLES["en"])
        for line in fixed:
            if len(picked) >= AI_TEST_LINES:
                break
            if line not in picked:
                picked.append(line)
        return picked

    @api_method
    def ai_setup_test(self, model: str, slug: str | None = None, test_id: str = "") -> dict:
        """The AI setup's "Test this model": translate a few short lines with ``model`` and measure it.

        Nothing is saved: the translator is built from a copy of the config with the AI and this
        model (as ``suggest_style`` does). The lines go one per request, as while playing. The first
        request also loads the model (``load_seconds``); ``seconds`` is the median of the others.
        ``processor`` says where Ollama put the model (see ``processor_of``) and ``verdict`` how
        the seconds per line compare with ``AI_TEST_GOOD_SECONDS`` / ``AI_TEST_SLOW_SECONDS``.

        The screen does not wait for a test: one left behind (``ai_setup_test_stop``, or a newer
        test) stops at its next line and answers ``replaced``.
        """
        model = (model or "").strip()
        if not model:
            return {"ok": False, "error": msg("translator_no_model")}
        with self._lock:
            self._ai_test_run += 1
            run = self._ai_test_run
        cfg = json.loads(json.dumps(self._cfg()))  # a copy: nothing of this test is saved
        cfg.setdefault("api", {}).update({"backend": "ollama", "model": model})
        samples = self._ai_test_samples(cfg, slug)
        tr = self._make_translator(cfg, slug)
        try:
            problem = self._translator_problem(tr)
            if problem:
                return {"ok": False, "error": problem}
            times: list[float] = []
            outputs: list[str] = []
            # One at a time: two models sharing the card would change what is measured here.
            with self._ai_test_lock, self._using_translator(tr):
                for n, line in enumerate(samples):
                    if run != self._ai_test_run or (test_id and test_id == self._ai_test_left):
                        return {"ok": False, "replaced": True}
                    started = time.time()
                    out = tr.translate_batch([{"id": f"s{n}", "source": line, "max_chars": 0}])
                    times.append(time.time() - started)
                    outputs.append((out.get(f"s{n}") or "").strip())
        finally:
            bridge_mod.close_translator(tr)  # AP21
        if not any(outputs):
            return {"ok": False, "error": msg("model_returned_nothing")}
        url = getattr(tr, "url", "") or ""
        ps = None
        if url and self._is_native_ollama_url(url):
            try:
                ps = self._ollama(url, "/api/ps", timeout=4)
            except Exception:  # noqa: BLE001 - the place stays unknown
                ps = None
        processor, gpu_percent = processor_of(model, ps, self._ollama_model_key)
        seconds = round(statistics.median(times[1:]) if len(times) > 1 else times[0], 2)
        shown = next((n for n, text in enumerate(outputs) if text), 0)
        self._log(msg("log_ai_setup_speed", model=model, seconds=seconds, load=round(times[0], 1), processor=processor))
        return {
            "ok": True,
            "model": model,
            "sample": samples[shown],
            "translation": outputs[shown],
            "seconds": seconds,
            "load_seconds": round(times[0], 1),
            "processor": processor,
            "gpu_percent": gpu_percent,
            "verdict": verdict_of(seconds),
        }

    @api_method
    def ai_setup_test_stop(self, test_id: str) -> dict:
        """The screen left this test: it stops at its next line. By its id, because each call runs on a
        thread of its own: a late stop must not end the next test, nor an early one be missed."""
        self._ai_test_left = str(test_id or "")
        return {"ok": True}

    @api_method
    def test_phrase(self, text: str, slug: str | None = None) -> dict:
        text = (text or "").strip()
        if not text:
            return {"ok": False, "error": msg("text_empty")}
        cfg = self._cfg()
        tr = self._make_translator(cfg, slug)
        started = time.time()
        try:
            with self._using_translator(tr):
                out = tr.translate_batch([{"id": "x", "source": text, "max_chars": 0}])
        finally:
            bridge_mod.close_translator(tr)  # AP21: the Google connection, the Opus-MT model in memory
        return {
            "ok": True,
            "translation": out.get("x", ""),
            "seconds": round(time.time() - started, 1),
            "model": tr.model,
            "lang": language_name(tr.target_lang),
        }

    # ------------------------------------------------------------ system
    @api_method
    def progress(self, slug: str | None = None) -> dict:
        """Progress of the batch translation, without the cost of querying the VRAM."""
        with self._lock:
            prog = dict(self._progress)
        try:
            stats = self._load_store(slug).stats()
        except Exception:  # noqa: BLE001
            stats = {}
        return {"ok": True, "progress": prog, "stats": stats}

    @api_method
    def suggest_style(self, slug: str | None = None, samples: int = 48, model: str | None = None) -> dict:
        """Reads a sample of the text already collected and writes a style guide.

        ``model`` (W7): the retranslate wizard asks with the Ollama model the player picked there,
        before anything is saved; without it, the translator of the settings writes the guide.
        """
        store = self._load_store(slug)
        entries = [e for e in store.entries.values() if e.source.strip()]
        if len(entries) < 5:
            return {
                "ok": False,
                "error": msg("style_not_enough_text"),
            }
        entries.sort(key=lambda e: len(e.source))
        step = max(1, len(entries) // samples)
        picked = entries[::step][:samples]
        lines = [e.source.replace("\n", " / ")[:160] for e in picked]
        cfg = self._cfg()
        if model:
            cfg = json.loads(json.dumps(cfg))  # a copy: nothing of this choice is saved
            cfg.setdefault("api", {}).update({"backend": "ollama", "model": str(model)})
        tr = self._make_translator(cfg, slug)
        try:
            if not getattr(tr, "supports_style", True):
                return {"ok": False, "error": msg("style_needs_ollama")}
            tr.style = ""  # the old guide must not influence the new one
            started = time.time()
            with self._using_translator(tr):
                style = tr.suggest_style(lines)
        finally:
            bridge_mod.close_translator(tr)  # AP21
        if not style:
            return {"ok": False, "error": msg("style_empty")}
        self._log(msg("log_style_generated", count=len(lines), seconds=round(time.time() - started, 1)))
        return {
            "ok": True,
            "style": style,
            "samples": len(lines),
            "seconds": round(time.time() - started, 1),
            "model": tr.model,
        }

    @api_method
    def translate_pending(self, slug: str | None = None, limit: int = 0, force: bool = False) -> dict:
        """Translate the queue, or with ``force`` every text of the game ("Retranslate everything").

        ``force`` takes the translated texts first, then the waiting ones and the "failed" ones (the AI
        gets one more chance at those; one it refuses again stays "failed").
        """
        if self._translate_job.running:
            return {"ok": False, "error": msg("translation_running")}
        # B15: everything below that can be slow (the process scan, building the translator, the
        # server check, nvidia-smi) runs before the claim and outside self._lock.
        cfg = self._cfg()
        store_path = self._store_path(slug)
        mod_dir = self._mod_dir(slug)
        real_slug, game = self._game(slug)
        game_running = self._game_is_running(game) is not False  # unknown: as if open (no bulk)
        # Retranslating everything with the game closed: bigger batches and,
        # when the card has room, several batches at once.
        bulk = force and not game_running
        translator = self._make_translator(cfg, slug, bulk=bulk)
        try:
            if force:
                # Server down or model gone: answer now, before any thread or progress.
                problem = self._translator_problem(translator)
                if problem:
                    bridge_mod.close_translator(translator)  # AP21: built for nothing
                    return {"ok": False, "error": problem}
            workers = self._bulk_workers(getattr(translator, "model", "")) if bulk else 1
        except BaseException:
            bridge_mod.close_translator(translator)
            raise
        label = "retranslating" if force else "translating"

        def work(stop: threading.Event) -> None:
            try:
                store = Store.load(store_path)
                if force:
                    todo = [e for e in store.entries.values() if e.target.strip()]
                    seen = {e.id for e in todo}
                    todo += [e for e in store.entries.values() if e.id not in seen]
                else:
                    todo = store.pending()
                if limit:
                    todo = todo[:limit]
                total = len(todo)
                self._progress["total"] = total
                if not todo:
                    self._log(msg("log_job_nothing"))
                    return
                if workers > 1:
                    self._log(msg("log_job_retranslating_parallel", count=total, workers=workers) if force
                              else msg("log_job_translating_parallel", count=total, workers=workers))
                else:
                    self._log(msg("log_job_retranslating", count=total) if force
                              else msg("log_job_translating", count=total))
                # Saved block by block: stopping (or closing) keeps what was done.
                step = max(48, getattr(translator, "batch", 8) * max(1, workers) * 2)
                with self._using_translator(translator):
                    report = translate_and_save(
                        translator, store_path, mod_dir, todo, step=step, workers=workers,
                        should_stop=stop.is_set,
                        on_progress=lambda done, _t: self._progress.update({"done": done}),
                        on_cache_error=lambda exc: self._log(msg("log_cache_not_written", error=exc)),
                    )
                if report.error is not None:
                    raise report.error  # the blocks before it are saved; the page shows the reason
                saved, kept, gave_up, cache_state = report.saved, report.kept, report.gave_up, report.cache_state
                self._progress["done"] = saved
                if stop.is_set():
                    self._progress["stopped"] = True
                    self._log(msg("log_job_stopped", count=saved))
                elif cache_state == "failed":
                    self._log(msg("log_job_saved_cache_pending", count=saved))
                elif cache_state == "no_mod":
                    self._log(msg("log_job_saved_no_mod", count=saved))
                elif cache_state == "written":
                    self._log(msg("log_job_exported", count=saved))
                else:
                    self._log(msg("log_job_saved", count=saved))
                # Fase 8: what happened to some of them, each on a line of its own
                if kept > 0:
                    self._log(msg("log_job_kept", count=kept))
                if gave_up:
                    self._log(msg("log_job_gave_up", count=gave_up))
            except Exception as exc:  # noqa: BLE001 - includes TranslatorUnavailable (the server went away)
                # The page reads this once running is False; set before the finally below.
                self._progress["error"] = str(exc) or type(exc).__name__
                self._log(msg("log_job_failed", error=exc))
            finally:
                bridge_mod.close_translator(translator)  # AP21: the job owns it from here
                self._progress["running"] = False

        # The claim: a few lines of memory under the lock. The job refuses a second run, so two
        # calls that got here together cannot both start.
        with self._lock:
            refusal = ""
            if real_slug in self._profile_ops:
                refusal = msg("profile_busy")
            elif self._translate_job.running:
                refusal = msg("translation_running")
            else:
                self._progress.update(
                    {"running": True, "done": 0, "total": 0, "label": label, "stopped": False, "error": "",
                     "slug": real_slug}
                )
                if self._translate_job.start(work, info={"slug": real_slug, "label": label}):
                    refusal = msg("translation_running")
                    self._progress["running"] = False
        if refusal:
            bridge_mod.close_translator(translator)  # AP21: built for nothing
            return {"ok": False, "error": refusal}
        return {"ok": True, "label": label}

    @api_method
    def translate_stop(self) -> dict:
        """Stop the running translate/retranslate job after the current batch."""
        self._translate_job.stop()
        return {"ok": True, "running": self._translate_job.running}

    @api_method
    def export_cache(self, slug: str | None = None) -> dict:
        mod_dir = self._mod_dir(slug)
        # AP18: under the store lock, from the copy on disk now (as the bridge and update_entry do):
        # a copy read before a translation that lands meanwhile would write an older cache.lua
        with Store.edit(self._store_path(slug)) as store:
            version = bridge_mod.export_cache(store, mod_dir)
        if not version:  # no mod folder: nothing was written, so there is no export to report
            return {"ok": False, "error": msg("translator_mod_missing")}
        ready = sum(1 for e in store.entries.values() if e.status == STATUS_TRANSLATED)
        self._log(msg("log_cache_exported", version=version, count=ready))
        return {"ok": True, "version": version, "ready": ready}

    @api_method
    def translate_entry(self, slug: str | None, entry_id: str) -> dict:
        """Translates ONE entry again with the current model (saves nothing)."""
        store = self._load_store(slug)
        entry = store.entries.get(entry_id)
        if not entry:
            return {"ok": False, "error": msg("entry_not_found")}
        cfg = self._cfg()
        tr = self._make_translator(cfg, slug)
        started = time.time()
        try:
            with self._using_translator(tr):
                out = tr.translate_batch([{"id": entry_id, "source": entry.source, "max_chars": 0}])
        finally:
            bridge_mod.close_translator(tr)  # AP21
        text = (out.get(entry_id) or "").strip()
        if not text:
            return {"ok": False, "error": msg("model_returned_nothing")}
        return {
            "ok": True,
            "translation": text,
            "seconds": round(time.time() - started, 1),
            "model": tr.model,
            "lang": language_name(tr.target_lang),
        }
