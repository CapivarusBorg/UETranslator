"""Image translation: one worker and one state per game."""
from __future__ import annotations

import collections
import importlib.util
import os
import threading
import time
from ..jobs import STOPPING, BackgroundJob
from ... import bridge as bridge_mod, config, image_worker, profiles, ocr_models
from ...messages import log_entry, msg
from .core import api_method


class GameImages:
    """What the interface keeps for the image translation of ONE game.

    Two games with images turned on each have their own worker, their own scan progress and their
    own log; nothing here is shared between games.
    """

    def __init__(self, slug: str):
        self.slug = slug
        self.worker = BackgroundJob(f"uetl-images-{slug}")
        self.retranslate = BackgroundJob(f"uetl-images-retranslate-{slug}")
        self.log: collections.deque[str] = collections.deque(maxlen=500)
        self.log_entries: collections.deque[dict] = collections.deque(maxlen=500)  # Fase 8: the same, with codes
        # Progress of the scan the user asked for (Scan now / Deep scan).
        # state: idle | waiting (asked, game has not answered) | scanning (batches
        # coming in) | done | timeout.  seq grows per request so the UI can tell
        # a new result from one it already showed.
        self.scan = {
            "state": "idle", "deep": False, "total": 0, "seq": 0,
            "last_id": None, "changed": 0.0,
        }

    def add_log(self, message) -> None:
        """One line of the Images tab log: the text, and its entry for the screen (Fase 8)."""
        self.log.append(str(message))
        self.log_entries.append(log_entry(message))


class ImagesMixin:

    def _images_trigger(self, name: str, slug: str | None = None) -> None:
        images = self._images_dir(slug)
        os.makedirs(images, exist_ok=True)
        # With the time: the mod drops a scan trigger left while the game was closed (IM21).
        with open(os.path.join(images, name), "w", encoding="utf-8") as fh:
            fh.write(f"{int(time.time())}\n")

    @staticmethod
    def _image_models(source_lang: str) -> list:
        return ocr_models.models_for(source_lang)

    def _images_models_ready(self, source_lang: str) -> bool:
        return ocr_models.models_ready(source_lang)

    @staticmethod
    def _image_translate_module():
        """The OCR module, or None when numpy/PIL/... are missing or their install is broken."""
        try:
            from ... import image_translate
        except Exception:  # noqa: BLE001 - a broken numpy/PIL/cv2 install may raise more than ImportError
            return None
        return image_translate

    @staticmethod
    def _image_deps_available() -> bool:
        for name in ("PIL", "numpy", "cv2", "rapidocr", "onnxruntime"):
            try:
                if importlib.util.find_spec(name) is None:
                    return False
            except (ImportError, ValueError):
                return False
        return True

    def _game_images(self, slug: str) -> GameImages:
        """The image worker, scan state and log of one game (created the first time it is asked for)."""
        with self._lock:
            state = self._images.get(slug)
            if state is None:
                state = self._images[slug] = GameImages(slug)
            return state

    def _images_worker_target(self, stop: threading.Event, slug: str) -> None:
        """The image loop of one game (the ``uetl-images-<slug>`` job): :func:`image_translate.watch` plus this game's state."""
        log = self._game_images(slug).add_log

        def cycle(folder: str) -> None:
            self._images_track_scan(folder, slug)
            if self._play_serves(slug):
                # the play process of this game runs the image loop now: two loops would write the same files
                log(msg("log_images_play_took_over"))
                stop.set()

        try:
            mod_dir = self._mod_dir(slug)
            store_path = self._store_path(slug)
        except Exception as exc:  # noqa: BLE001
            log(msg("log_images_start_failed", error=exc))
            return
        # AP22: the same loop as the play process (uetl/image_worker.py)
        image_worker.run(self.config_path, slug, mod_dir, store_path, stop, log=log, on_cycle=cycle,
                         translator_log=self._log)

    # Seconds without a new scan.status before "the game did not answer": a deep
    # scan renders bigger textures, so its callbacks take longer.
    SCAN_TIMEOUT_S = 30.0
    DEEP_SCAN_TIMEOUT_S = 120.0

    def _images_track_scan(self, images: str, slug: str) -> dict:
        """Follow images/scan.status of one game and say when the scan ended.

        The mod writes one status per batch and runs the next batches by itself
        (IM5), normal or deep; ``more=0`` marks its last batch.  On a timeout the
        trigger the game never took is deleted (IM21).  Called by the worker loop
        and by images_state, so a scan that finds nothing (no new dumps, worker
        idle) still gets its answer.
        """
        game_images = self._game_images(slug)
        image_translate = self._image_translate_module()
        if image_translate is None:  # numpy/PIL missing or broken: nothing to read, keep what we know
            with self._lock:
                return dict(game_images.scan)

        info = image_translate.read_scan_info(images)
        with self._lock:
            scan = game_images.scan
            now = time.time()
            if info is None or info["id"] == scan["last_id"]:
                limit = self.DEEP_SCAN_TIMEOUT_S if scan["deep"] else self.SCAN_TIMEOUT_S
                if (scan["state"] in ("waiting", "scanning")
                        and now - scan["changed"] > limit):
                    scan["state"] = "timeout"
                    # The game did not take it: a trigger left on disk would scan the
                    # next boot's first screen (IM21).
                    for name in ("scan.now", "deepscan.now"):
                        try:
                            os.remove(os.path.join(images, name))
                        except OSError:
                            pass
                    game_images.add_log(msg("log_images_scan_no_answer"))
                return dict(scan)
            tracking = scan["state"] in ("waiting", "scanning")
            first_look = scan["last_id"] is None
            scan["last_id"] = info["id"]
            if first_look and not tracking:
                # A status left from an earlier session: remember it, act on none.
                return dict(scan)
            # The mod runs the scan batch after batch by itself (IM5); more=0 is its last batch.
            if tracking:
                scan["total"] += info["count"]
                scan["changed"] = now
            if info["more"]:
                if tracking:
                    scan["state"] = "scanning"
                game_images.add_log(msg("log_images_scan_batch", count=info["count"]))
            elif tracking:
                scan["state"] = "done"
                if scan["total"]:
                    game_images.add_log(msg("log_images_deep_scan_done", count=scan["total"]) if scan["deep"]
                                        else msg("log_images_scan_done", count=scan["total"]))
                else:
                    game_images.add_log(msg("log_images_deep_scan_empty") if scan["deep"]
                                        else msg("log_images_scan_empty"))
            return dict(scan)

    def _images_start_worker(self, slug: str) -> bool:
        """Make sure the image loop of this game runs here, unless the play process of the game runs it.

        True when it runs (already, or just started); False when the mod is not installed, when the
        play shortcut owns the game, or when the previous loop is still finishing a batch.
        """
        if not os.path.isdir(self._mod_dir(slug)):
            return False
        if slug in self._profile_ops or self._play_serves(slug):
            return False  # being removed, or that process runs the image loop of its game (cli.play_images)
        worker = self._game_images(slug).worker
        busy = worker.start(self._images_worker_target, slug)
        if busy == STOPPING:
            # "off, then on" during a slow batch: wait for the old loop to end and start the new one
            if not worker.join(timeout=3):
                return False
            busy = worker.start(self._images_worker_target, slug)
        return busy != STOPPING

    # ------------------------------------------------------------ images
    @api_method
    def images_state(self, slug: str | None = None) -> dict:
        real_slug, game = self._game(slug)
        mod_dir = self._mod_dir(real_slug)
        images = os.path.join(mod_dir, "images")
        source_lang = game.get("source_lang") or "ja"
        models = self._image_models(source_lang)
        model_rows = []
        models_ready = True
        total_mb = 0.0
        for model in models:
            present = ocr_models.is_model_present(model)
            models_ready = models_ready and present
            total_mb += model.size_mb
            model_rows.append({
                "key": model.key,
                "filename": model.filename,
                "size_mb": round(model.size_mb, 2),
                "installed": present,
            })
        cache_path = os.path.join(images, "cache.lua")
        cache_version = bridge_mod.read_version(cache_path)
        requests_path = os.path.join(images, "requests.txt")
        requests = 0
        if os.path.isfile(requests_path):
            try:
                with open(requests_path, "r", encoding="utf-8", errors="replace") as fh:
                    requests = sum(1 for _line in fh)
            except OSError:
                requests = 0
        dst = os.path.join(images, "dst")
        textures = 0
        if os.path.isdir(dst):
            textures = sum(
                1 for name in os.listdir(dst)
                if name.endswith(".png") and not name.endswith(".preview.png")
            )
        cfg = self._cfg()
        api_cfg = cfg.get("api") or {}
        image_cfg = game.get("images") or {}
        image_opts = self._image_options(cfg, real_slug)
        game_images = self._game_images(real_slug)
        retranslating = game_images.retranslate.running
        alive = game_images.worker.running or retranslating
        # "missing" also covers a broken install: the packages are found but importing them fails.
        ocr_ready = self._image_translate_module() is not None and self._image_deps_available()
        ocr_deps = "ok" if ocr_ready else "missing"
        return {
            "ok": True,
            "game": real_slug,
            "mod_installed": os.path.isfile(os.path.join(mod_dir, "scripts", "main.lua")),
            "mod_dir": mod_dir,
            "enabled": os.path.isfile(os.path.join(images, "enabled")),
            "scan_key": profiles.image_scan_key(game),
            "scan_keys": list(bridge_mod.SCAN_KEYS),
            "translate_combos": profiles.translate_combos(game),
            "font_fallback": profiles.font_fallback(game),
            "running": alive,
            "retranslating": retranslating,
            "has_cache": os.path.isfile(cache_path),
            "cache_version": cache_version,
            "textures": textures,
            "requests": requests,
            "models": model_rows,
            "models_ready": models_ready,
            "ocr_supported": ocr_models.supports_language(source_lang),
            "models_total_mb": round(total_mb, 1),
            "ocr_deps": ocr_deps,
            "backend": image_opts.get("backend") or "ollama",
            "model": image_opts.get("model") or "",
            "text_backend": api_cfg.get("backend") or "ollama",
            "text_model": api_cfg.get("model") or "",
            "image_backend": image_cfg.get("backend") or "text",
            "image_model": image_cfg.get("model") or "",
            "download": dict(self._ocr_download),
            "scan": {k: v for k, v in self._images_track_scan(images, real_slug).items()
                     if k in ("state", "deep", "total", "seq")},
            "log": list(game_images.log)[-120:],
            "log_entries": list(game_images.log_entries)[-120:],
        }

    @api_method
    def images_enable(self, enabled: bool, slug: str | None = None) -> dict:
        real_slug, _game = self._game(slug)
        if (refusal := self._profile_busy(real_slug)) is not None:
            return refusal
        mod_dir = self._mod_dir(real_slug)
        if not os.path.isfile(os.path.join(mod_dir, "scripts", "main.lua")):
            return {"ok": False, "error": msg("install_mod_first")}
        images = self._images_dir(real_slug)
        os.makedirs(os.path.join(images, "dump"), exist_ok=True)
        os.makedirs(os.path.join(images, "dst"), exist_ok=True)
        enabled_path = os.path.join(images, "enabled")
        game_images = self._game_images(real_slug)
        if enabled:
            with open(enabled_path, "w", encoding="utf-8") as fh:
                fh.write("1\n")
            game_images.add_log(msg("log_images_enabled"))
            self._images_start_worker(real_slug)
            if (not os.path.isfile(os.path.join(images, "cache.lua"))
                    or not os.path.isfile(os.path.join(images, "requests.txt"))):
                self._images_trigger("scan.now", real_slug)
            self._log(msg("log_images_enabled_for", game=real_slug))
        else:
            # The loop also ends by itself once "enabled" is gone, so a slow batch does not hold this up.
            game_images.worker.stop(timeout=3)
            for name in ("enabled", "scan.now", "deepscan.now", "apply.now"):
                try:
                    os.remove(os.path.join(images, name))
                except OSError:
                    pass
            game_images.add_log(msg("log_images_disabled"))
            self._log(msg("log_images_disabled_for", game=real_slug))
        return self.images_state(real_slug)

    @api_method
    def images_scan(self, slug: str | None = None, deep: bool = False) -> dict:
        """Ask the running game for a scan of the current screen.

        ``deep``: recapture everything on screen, even textures a normal scan
        already did, at up to 4K, and OCR them in tiles.  Several times slower;
        it is the fallback when a normal scan misses text.
        """
        real_slug, _game = self._game(slug)
        if (refusal := self._profile_busy(real_slug)) is not None:
            return refusal
        if not os.path.isfile(os.path.join(self._images_dir(real_slug), "enabled")):
            return {"ok": False, "error": msg("images_enable_first")}
        game_images = self._game_images(real_slug)
        if game_images.retranslate.running:
            return {"ok": False, "error": msg("images_wait_retranslate")}
        from ... import image_translate

        images = self._images_dir(real_slug)
        info = image_translate.read_scan_info(images)
        with self._lock:
            game_images.scan.update({
                "state": "waiting", "deep": bool(deep), "total": 0,
                "seq": game_images.scan["seq"] + 1,
                "last_id": info["id"] if info else None,
                "changed": time.time(),
            })
        self._images_trigger("deepscan.now" if deep else "scan.now", real_slug)
        self._images_start_worker(real_slug)
        game_images.add_log(msg("log_images_deep_scan_asked") if deep else msg("log_images_scan_asked"))
        return self.images_state(real_slug)

    @api_method
    def images_deep_scan(self, slug: str | None = None) -> dict:
        return self.images_scan(slug, deep=True)

    @api_method
    def images_apply(self, slug: str | None = None) -> dict:
        real_slug, _game = self._game(slug)
        if not os.path.isfile(os.path.join(self._images_dir(real_slug), "enabled")):
            return {"ok": False, "error": msg("images_enable_first")}
        self._images_trigger("apply.now", real_slug)
        self._game_images(real_slug).add_log(msg("log_images_apply_asked"))
        return self.images_state(real_slug)

    @api_method
    def images_set_backend(self, backend: str, model: str = "",
                           slug: str | None = None) -> dict:
        backend = str(backend or "text")
        if backend not in ("text", "ollama", "opus_mt", "google"):
            return {"ok": False, "error": f"unknown image backend: {backend}"}
        real_slug, _game = self._game(slug)
        game_images = self._game_images(real_slug)
        if game_images.retranslate.running:
            return {"ok": False, "error": msg("images_wait_retranslate")}
        with config.edit(self.config_path) as cfg:
            games = cfg.setdefault("games", {})
            if real_slug not in games:
                return {"ok": False, "error": msg("profile_not_found")}
            if backend == "text":
                games[real_slug].pop("images", None)
            else:
                games[real_slug]["images"] = {
                    "backend": backend,
                    "model": str(model or "").strip(),
                }
        game_images.add_log(msg("log_images_backend", backend=backend, model=model) if model
                            else msg("log_images_backend_default", backend=backend))
        # Only save the choice here. A running worker builds the new translator by itself before
        # its next batch (it only works when the mod dumps something new, so changing a dropdown
        # processes nothing); stopping it would leave the scan key of the game without a worker.
        return self.images_state(real_slug)

    def _images_retranslate_target(self, _stop: threading.Event, slug: str) -> None:
        log = self._game_images(slug).add_log
        try:
            from ... import image_translate
            cfg = self._cfg()
            _real, game = self._game(slug)
            source_lang = game.get("source_lang") or "ja"
            target_lang = game.get("lang") or "en"
            options = self._image_options(cfg, slug)
            translator = self._make_image_translator(cfg, slug)
            if options.get("model"):
                log(msg("log_images_retranslating", backend=options.get("backend"), model=options.get("model")))
            else:
                log(msg("log_images_retranslating_default", backend=options.get("backend")))
            image_translate.process_requests(
                self._mod_dir(slug),
                self._store_path(slug),
                translator,
                source_lang,
                target_lang,
                force=True,
                only_existing=True,
                use_store=False,
                overrides=None,
                log=log,
                image_data=profiles.image_data(game, log=log),
            )
            self._images_trigger("apply.now", slug)
            log(msg("log_images_retranslated"))
        except Exception as exc:  # noqa: BLE001
            log(msg("log_images_retranslate_failed", error=exc))
        finally:
            if os.path.isfile(os.path.join(self._images_dir(slug), "enabled")):
                self._images_start_worker(slug)

    @api_method
    def images_retranslate(self, slug: str | None = None) -> dict:
        real_slug, _game = self._game(slug)
        if (refusal := self._profile_busy(real_slug)) is not None:
            return refusal
        if not os.path.isfile(os.path.join(self._images_dir(real_slug), "enabled")):
            return {"ok": False, "error": msg("images_enable_first")}
        game_images = self._game_images(real_slug)
        if game_images.retranslate.running:
            return {"ok": False, "error": msg("images_retranslating")}
        if not game_images.worker.stop(timeout=3):
            # I9: never run next to a loop that is still finishing a batch with the old translator
            return {"ok": False, "error": msg("images_worker_finishing")}
        if game_images.retranslate.start(self._images_retranslate_target, real_slug):
            return {"ok": False, "error": msg("images_retranslating")}
        return self.images_state(real_slug)

    @api_method
    def images_clear(self, slug: str | None = None) -> dict:
        """Delete every translated image of the game (:func:`image_translate.clear_translations`).

        For an image that misbehaves in the game (a screen whose mouse stops working) or a screen the
        player wants back in the original: after this and a restart of the game, only the screens
        scanned again are translated. ``removed`` says how many translated images were deleted.
        """
        real_slug, _game = self._game(slug)
        if (refusal := self._profile_busy(real_slug)) is not None:
            return refusal
        game_images = self._game_images(real_slug)
        if game_images.retranslate.running:
            return {"ok": False, "error": msg("images_wait_retranslate")}
        images = self._images_dir(real_slug)
        if not os.path.isdir(images):  # never translated an image (or the mod is gone): nothing to delete
            return dict(self.images_state(real_slug), removed=0)
        image_translate = self._image_translate_module()
        if image_translate is None:
            return {"ok": False, "error": msg("images_packages_missing")}
        try:
            removed = image_translate.clear_translations(images)
        except TimeoutError:
            return {"ok": False, "error": msg("images_worker_finishing")}
        game_images.add_log(msg("log_images_cleared", count=removed))
        self._log(msg("log_images_cleared_for", game=real_slug, count=removed))
        return dict(self.images_state(real_slug), removed=removed)

    @api_method
    def images_download_models(self, slug: str | None = None) -> dict:
        real_slug, game = self._game(slug)
        log = self._game_images(real_slug).add_log
        source_lang = game.get("source_lang") or "ja"
        models = self._image_models(source_lang)
        total = sum(model.size_bytes for model in models)

        def work(_stop: threading.Event) -> None:
            try:
                done = 0
                for model in models:
                    if ocr_models.is_model_present(model):
                        done += model.size_bytes
                        self._ocr_download.update({
                            "downloaded_bytes": done,
                            "progress": int(done * 100 / max(1, total)),
                        })
                        continue

                    def progress(filename: str, read: int, _total: int,
                                 _model=model, _done=done) -> None:
                        current = min(total, _done + read)
                        self._ocr_download.update({
                            "file": filename,
                            "downloaded_bytes": current,
                            "progress": int(current * 100 / max(1, total)),
                        })

                    ocr_models.ensure_model(model, progress)
                    done += model.size_bytes
                    log(msg("log_images_model_downloaded", file=model.filename))
                self._ocr_download.update({
                    "status": "installed",
                    "progress": 100,
                    "downloaded_bytes": total,
                    "total_bytes": total,
                    "file": "",
                })
                log(msg("log_images_models_ready"))
                if os.path.isfile(os.path.join(self._images_dir(real_slug), "enabled")):
                    self._images_start_worker(real_slug)
            except Exception as exc:  # noqa: BLE001
                self._ocr_download.update({"status": "error", "error": str(exc)})
                log(msg("log_images_models_failed", error=exc))

        with self._lock:
            if self._ocr_job.running:
                return {"ok": False, "error": msg("images_models_downloading")}
            self._ocr_download = {
                "status": "downloading",
                "file": "",
                "downloaded_bytes": 0,
                "total_bytes": total,
                "progress": 0,
                "error": "",
            }
            if self._ocr_job.start(work):
                return {"ok": False, "error": msg("images_models_downloading")}
        log(msg("log_images_models_downloading", count=len(models), size=f"{total / (1024 * 1024):.1f}"))
        return {"ok": True}
