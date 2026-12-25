"""The live translation bridge and the Overview (``home_state``)."""
from __future__ import annotations

import os
import threading
from ..jobs import STOPPING
from ... import bridge as bridge_mod, config, game_window, play_state, profiles, opus_model, installer
from ...messages import log_entry, msg, parse_log
from ...store import Store, StoreError
from .core import MOD_SOURCE, api_method


class BridgeMixin:
    # How long bridge_stop waits for the bridge thread; a slow call to the AI can outlast it, and then
    # the bridge keeps "stopping" until that call returns (bridge_start refuses meanwhile).
    BRIDGE_STOP_WAIT = 6.0
    # B24: how often the bridge started from the interface looks at whether its game is still open.
    GAME_WATCH_SECONDS = 5.0

    # ------------------------------------------------------------ bridge
    @property
    def bridge_running(self) -> bool:
        return self._bridge_job.running

    def _stop_when_game_closes(self, stop: threading.Event, finished: threading.Event, game: dict) -> None:
        """B24: stop the bridge once the game it follows has been opened and then closed.

        Checks every ``GAME_WATCH_SECONDS``. A bridge started with the game still closed keeps
        waiting for it (it is the player's to stop); a failed look at the process list is not
        "closed".
        """
        if not profiles.process_names(game):
            return
        seen_open = False
        while not finished.wait(self.GAME_WATCH_SECONDS):
            if stop.is_set():
                return
            running = self._game_is_running(game)
            if running is None:  # cannot tell: keep the bridge
                continue
            if running:
                seen_open = True
            elif seen_open:
                self._log(msg("log_bridge_game_closed"))
                stop.set()
                return

    @api_method
    def bridge_start(self, slug: str | None = None, collect_only: bool = False) -> dict:
            # Everything slow (config, the process scan, building the translator) happens before the claim.
        state = self._bridge_job.state()
        if state["running"]:
            return {"ok": False, "error": (
                msg("bridge_stopping") if state["stopping"]
                else msg("bridge_running"))}
        real_slug = self._game(slug)[0]

        def signature(current: dict):
            return profiles.translator_signature(current, config.active(current, real_slug)[1])

        # Watching starts before the config is read and the translator built (that can take seconds
        # for an offline model), so a save made meanwhile is still seen.
        watch = config.ConfigWatch(self.config_path, signature)
        cfg = self._cfg()
        real_slug, game = config.active(cfg, real_slug)
        source_lang = profiles.languages(game)[0]
        if real_slug in self._external_bridges() or real_slug in self._active_play_slugs():
            return {
                "ok": False,
                "error": msg("bridge_play_running"),
            }
        if self._is_opening(real_slug):  # AP8: "Play" was clicked; its play process brings the bridge
            return {"ok": False, "error": msg("game_opening")}
        store_path = self._store_path(real_slug)
        mod_dir = self._mod_dir(real_slug)
        if not os.path.isdir(mod_dir):
            return {"ok": False, "error": msg("mod_not_installed_at", path=mod_dir)}
        try:
            Store.load(store_path)  # AP6: a broken store is the answer, not a bridge that dies at once
        except StoreError as exc:
            return {"ok": False, "error": str(exc)}
        if bridge_mod.serving(mod_dir):
            return {
                "ok": False,
                "error": msg("bridge_other_window"),
            }
        translator = None if collect_only else self._make_translator(cfg, real_slug)

        def make_new():
            return self._make_translator(self._cfg(), real_slug)

        mode = "collect only" if collect_only else "translating"

        def target(stop: threading.Event) -> None:
            finished = threading.Event()
            threading.Thread(
                target=self._stop_when_game_closes, args=(stop, finished, game),
                name="uetl-bridge-watch", daemon=True,
            ).start()
            threading.Thread(
                target=game_window.keep_clickable, args=(game.get("game_exe") or "", finished),
                kwargs={"log": self._log}, name="uetl-bridge-window", daemon=True,
            ).start()
            try:
                bridge_mod.run(
                    store_path,
                    mod_dir,
                    translator=translator,
                    poll=0.5,
                    stop=stop,
                    log=self._log,
                    source_lang=source_lang,
                    scan_key=profiles.image_scan_key(game),
                    translate_combos=profiles.translate_combos(game),
                    font_fallback=profiles.font_fallback(game),
                    # the settings can change while it runs: it builds a new translator for this game
                    make_translator=None if collect_only else make_new,
                    config_changed=None if collect_only else watch.changed,
                    use_translator=self._using_translator,
                )
            except Exception as exc:  # noqa: BLE001
                self._log(msg("log_bridge_failed", error=exc))
            finally:
                finished.set()
                bridge_mod.close_translator(translator)  # the one it was given (run closes those it made)

        with self._lock:
            if real_slug in self._profile_ops:
                refusal = msg("profile_busy")
            else:
                busy = self._bridge_job.start(target, info={"slug": real_slug, "mode": mode})
                refusal = "" if not busy else (
                    msg("bridge_stopping") if busy == STOPPING else msg("bridge_running"))
        if refusal:
            bridge_mod.close_translator(translator)  # built for nothing
            return {"ok": False, "error": refusal}
        self._log(msg("log_bridge_started_collect", mod_dir=mod_dir) if collect_only
                  else msg("log_bridge_started", mod_dir=mod_dir))
        # Who runs a game's bridge also runs its image loop (when images are on), so the scan key
        # works. "Only collect" is the mode for not using the AI, so it does not start one.
        if not collect_only and os.path.isfile(os.path.join(mod_dir, "images", "enabled")):
            self._images_start_worker(real_slug)
        return {"ok": True, "mode": mode}

    @api_method
    def bridge_stop(self) -> dict:
        if not self._bridge_job.running and (self._external_bridges() or self._active_play_slugs()):
            # the bridge of the play shortcut runs in another process and ends with the game
            return {
                "ok": False,
                "error": msg("bridge_close_game"),
            }
        if not self._bridge_job.running:
            return {"ok": True, "stopped": False}  # AP24: nothing to stop, nothing to log
        if not self._bridge_job.stop(timeout=self.BRIDGE_STOP_WAIT):
            # A slow call to the AI is still running. The thread keeps its own stop signal (set), so
            # it cannot come back; bridge_start refuses until it ends.
            self._log(msg("log_bridge_stopping"))
            return {"ok": True, "stopping": True}
        self._log(msg("log_bridge_stopped"))
        return {"ok": True, "stopped": True}

    @api_method
    def bridge_state(self) -> dict:
        """Which profiles have a bridge right now, and whether it translates.

        Cheap enough to poll: no process scan, no store read.
        """
        active: dict[str, str] = {}
        current = ""
        bridge = self._bridge_job.state()
        if bridge["running"] and bridge.get("slug"):
            active[bridge["slug"]] = bridge.get("mode") or "translating"
        try:
            current = config.active(self._cfg(), None)[0] or ""
        except Exception:  # noqa: BLE001
            current = ""
        for slug, marker in self._external_bridges().items():
            active.setdefault(slug, marker["mode"])
        return {"ok": True, "current": current, "active": active}

    def _external_bridges(self) -> dict[str, dict]:
        """Bridges run by ``uetl.py play`` (shortcut / Play button) in another process.

        That process writes a marker (:mod:`play_state`) next to the config while the game is open.
        Returns {slug: marker fields} for markers whose ``play`` process is alive (or that Windows will
        not describe) and whose game has not been seen to end; markers left behind by a killed ``play``
        are removed by ``play_state.active``.
        """
        found: dict[str, dict] = {}
        for marker in play_state.active(self.config_path):
            if self._is_running(marker.game_pid) is False:  # game exited; play cleans this up shortly
                continue
            found.setdefault(marker.slug, {
                "slug": marker.slug, "game_pid": marker.game_pid, "play_pid": marker.play_pid,
                "mode": marker.mode, "log": marker.log,
            })
        return found

    @staticmethod
    def _tail_file(path: str, lines: int = 150, session: bool = True) -> list[str]:
        """The last ``lines`` lines of ``path``, reading at most its last 64 KB.

        ``session`` (the play log) starts at the last ``===== `` header: only the current run.
        """
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 64 * 1024))
                data = fh.read().decode("utf-8", errors="replace")
        except OSError:
            return []
        all_lines = data.splitlines()
        if size > 64 * 1024 and all_lines:
            all_lines = all_lines[1:]  # the read started in the middle of that line
        out = all_lines[-lines:]
        if not session:
            return out
        # Show only the current session (play writes a ===== header per run).
        for index in range(len(out) - 1, -1, -1):
            if out[index].startswith("===== "):
                return out[index:]
        return out

    def _store_stats(self, slug: str | None) -> tuple[dict, str]:
        """(the store's stats, '') or, for a store that cannot be read, (zeroed stats, why) (AP6).

        A broken ``translations.json`` must not take the whole panel down with it: the
        installation, the translator and the buttons are still drawn, and the error is shown.
        """
        try:
            return self._load_store(slug).stats(), ""
        except StoreError as exc:
            return Store(self._store_path(slug)).stats(), str(exc)

    @api_method
    def status(self, slug: str | None = None) -> dict:
        cfg = self._cfg()
        real_slug = config.active(cfg, slug)[0]
        stats, store_error = self._store_stats(real_slug)
        with self._log_lock:
            logs = list(self._logs)[-150:]
            entries = list(self._log_entries)[-150:]
        bridge = self._bridge_job.state()
        running = bool(bridge["running"] and bridge.get("slug") == real_slug)
        mode = bridge.get("mode", "") if running else ""
        vram = (
            {"ok": False, "total": 0, "used": 0, "free": 0, "models": []}
            if (cfg.get("api") or {}).get("backend") in ("opus_mt", "google")
            else self.vram()
        )
        external = False
        if not running and real_slug:
            marker = self._external_bridges().get(real_slug)
            if marker:
                running, mode, external = True, marker["mode"], True
                play_log = marker.get("log")
                if isinstance(play_log, str) and play_log:
                    tail = self._tail_file(play_log)
                    header = msg("log_play_header")
                    logs = logs + ["", str(header)] + tail
                    # Fase 8: the play process writes English text; each line made from a log_*
                    # template is read back into its code, so the screen shows it translated too.
                    entries = entries + [log_entry(""), log_entry(header)] + [parse_log(line) for line in tail]
        return {
            "ok": True,
            "running": running,
            "mode": mode,
            "external": external,
            "stats": stats,
            "store_error": store_error,
            "log": logs,
            "log_entries": entries,
            "progress": dict(self._progress),
            "vram": vram,
        }

    @api_method
    def home_state(self, slug: str | None = None) -> dict:
        """Everything the game panel shows, in one call cheap enough to poll.

        Answers "can I play translated right now, and if not, what is missing":
        the mod inside the game, the translator, whether the game is open and
        whether a bridge (this window's or the shortcut's) follows it.
        """
        cfg = self._cfg()
        real_slug, game = config.active(cfg, slug)
        if not real_slug:
            return {"ok": True, "slug": ""}
        source_lang, target_lang = profiles.languages(game)
        paths_of = profiles.game(real_slug, game)
        mod_dir = paths_of.mod_dir
        mod_check = installer.mod_check(mod_dir, MOD_SOURCE)
        install = {
            # C1: is the game's copy of the mod the app's? ("current", "outdated", "edited", "missing")
            "mod_status": mod_check["status"],
            "mod_edited": mod_check["edited"],
            "exe_found": bool(paths_of.exe) and os.path.isfile(paths_of.exe),
            "mod": paths_of.mod_installed(),
            "mod_enabled": bool(installer.mod_enabled(paths_of.ue4ss_dir)),
            "ue4ss": paths_of.ue4ss_installed(),
            "ue4ss_off": paths_of.ue4ss_disabled(),
        }

        api_cfg = cfg.get("api") or {}
        backend = api_cfg.get("backend") or "ollama"
        translator: dict = {
            "backend": backend,
            "model": api_cfg.get("model") or "",
            "ready": False,
            "problem": "",
        }
        if backend == "google":
            translator["ready"] = True
        elif backend == "opus_mt":
            try:
                spec = opus_model.get_model_spec(source_lang, target_lang)
            except ValueError:
                translator["problem"] = "opus_unsupported"
            else:
                installed = opus_model.is_model_installed(
                    self._opus_model_dir(source_lang, target_lang), source_lang, target_lang
                )
                download = self._opus_download_state(spec, installed)
                downloading = download.get("status") in ("downloading", "cancelling")
                translator.update(
                    ready=installed,
                    size_bytes=spec.size_bytes,
                    progress=download.get("progress") or 0,
                    problem="" if installed else ("opus_downloading" if downloading else "opus_missing"),
                )
        else:
            status = self.ollama_status(api_cfg.get("url"))
            translator["ollama_installed"] = bool(status.get("installed"))
            if not status.get("running"):
                translator["problem"] = "ollama_off"
            elif not translator["model"]:
                translator["problem"] = "no_model"
            else:
                translator["ready"] = True

        try:
            game_pid = self._game_pid(game)
        except OSError:  # AP16: no process list this time; the next poll asks again
            game_pid = 0

        own = self._bridge_job.state()
        bridge_slug = own.get("slug") if own["running"] else None
        bridge_mode = own.get("mode") or "translating"
        with self._lock:
            starting = real_slug in self._active_play_slugs()
            progress = dict(self._progress)
        starting = starting or self._is_opening(real_slug)
        external = self._external_bridges().get(real_slug)
        if bridge_slug == real_slug:
            bridge = {"mode": bridge_mode, "external": False}
        elif external:
            bridge = {"mode": external["mode"], "external": True}
        else:
            bridge = {"mode": "", "external": False}

        stats, store_error = self._store_stats(real_slug)
        images = paths_of.images
        dst = os.path.join(images, "dst")
        textures = 0
        if os.path.isdir(dst):
            textures = sum(
                1 for name in os.listdir(dst)
                if name.endswith(".png") and not name.endswith(".preview.png")
            )

        return {
            "ok": True,
            "slug": real_slug,
            "title": profiles.title(game),  # the name the player gave ("" in an older profile)
            "exe": paths_of.exe,
            "source_lang": source_lang,
            "lang": target_lang,
            "install": install,
            "translator": translator,
            "game_running": bool(game_pid),
            "starting": starting and not game_pid,
            "bridge": bridge,
            "other_bridge": bridge_slug if bridge_slug and bridge_slug != real_slug else "",
            "stats": stats,
            "store_error": store_error,
            "progress": progress,
            "images": {
                "enabled": os.path.isfile(os.path.join(images, "enabled")),
                "textures": textures,
                "scan_key": profiles.image_scan_key(game),
            },
            # Easy mode 6.1: the two game text fixes (Tools tab and "Something wrong?")
            "translate_combos": profiles.translate_combos(game),
            "font_fallback": profiles.font_fallback(game),
        }
