"""Games and profiles: list, choice, languages, detection, install, removal and diagnostics."""
from __future__ import annotations

import contextlib
import glob
import os
import shutil
from ... import bridge as bridge_mod, config, profiles, opus_model, games as gamedetect, installer, register
from ...languages import EXPERIMENTAL_LANGUAGES, LANGUAGES, NATIVE_NAMES, SOURCE_LANGUAGES, native_name
from ...messages import Message, error_of, log_entry, msg
from ...store import Store
from .core import CoreMixin, HERE, MOD_SOURCE, _num, api_method


class GamesMixin:

    def _profile_busy(self, slug: str) -> dict | None:
        """The refusal for a game whose mod or profile is being removed (None when it is free)."""
        with self._lock:
            busy = slug in self._profile_ops
        return {"ok": False, "error": msg("profile_busy")} if busy else None

    def _profile_action_error(self, game: dict) -> str:
        if self._bridge_job.running:
            return msg("profile_stop_bridge")
        if self._translate_job.running:
            return msg("profile_wait_translation")
        if self._game_pid(game):
            return msg("profile_close_game")
        return ""

    def _claim_profile(self, slug: str) -> str:
        """Take a profile for removal (its mod, or the profile itself); '' when taken, else why not.

        Taking is a few lines of memory under ``_lock``; the uninstall, the shortcut and the files then
        run outside it. While a profile is taken, ``bridge_start`` and ``launch_game`` refuse it, and a
        bridge or translation that started after ``_profile_action_error`` looked is seen here.
        """
        with self._lock:
            if slug in self._profile_ops:
                return msg("profile_already_changing")
            if self._bridge_job.running:
                return msg("profile_stop_bridge")
            if self._translate_job.running:
                return msg("profile_wait_translation")
            self._profile_ops.add(slug)
        return ""

    # AP15: how long removing a mod waits for the image loop (and an image re-translation) to end
    IMAGES_STOP_WAIT = 5.0

    def _stop_game_images(self, slug: str) -> str:
        """Stop the image loop and the image re-translation of ``slug``; '' when both ended, else why not.

        Called with the profile claimed (``_profile_op``), so neither can start again meanwhile. A loop
        in the middle of a batch would recreate ``Mods\\uetl_translator\\images\\`` right after the
        uninstall deleted it (the B8 defect by another way).
        """
        images = self._game_images(slug)
        stopped = images.worker.stop(timeout=self.IMAGES_STOP_WAIT)
        stopped = images.retranslate.stop(timeout=self.IMAGES_STOP_WAIT) and stopped
        return "" if stopped else msg("images_worker_finishing")

    def _release_profile(self, slug: str) -> None:
        with self._lock:
            self._profile_ops.discard(slug)

    @contextlib.contextmanager
    def _profile_op(self, slug: str):
        """Hold a profile for removal while the block runs; yields '' when taken, else why not."""
        refusal = self._claim_profile(slug)
        try:
            yield refusal
        finally:
            if not refusal:
                self._release_profile(slug)

    @staticmethod
    def _target_language_error(cfg: dict, lang: str) -> str:
        """Why ``lang`` cannot be a game's target language ('' when it can).

        The experimental languages are accepted only while they are turned on in Tools.
        """
        if lang in LANGUAGES:
            return ""
        if lang in EXPERIMENTAL_LANGUAGES:
            if cfg.get("experimental_languages"):
                return ""
            return msg("lang_experimental_off", lang=native_name(lang))
        return msg("lang_target_unsupported", lang=lang)

    def _profile_store_path(self, game: dict) -> str:
        return profiles.store_path(game)

    def _validate_profile_store_path(self, store_path: str) -> str:
        store_path = os.path.abspath(store_path)
        if self._same_path(store_path, self.config_path):
            raise ValueError("the profile's translation store points to the config file (uetl.config.json)")
        roots = (HERE, os.path.dirname(os.path.abspath(self.config_path)))
        if not any(self._path_is_within(store_path, root) for root in roots):
            raise ValueError("the translation store is outside UETranslator's data folders; profile was not deleted")
        if os.path.lexists(store_path) and os.path.isdir(store_path) and not os.path.islink(store_path):
            raise ValueError(f"the translation store path is a directory: {store_path}")
        return store_path

    def _remove_profile_store(self, store_path: str) -> tuple[bool, bool]:
        removed = False
        if os.path.lexists(store_path):
            if not os.path.islink(store_path) and not os.path.isfile(store_path):
                raise OSError(f"the translation store is not a regular file: {store_path}")
            os.remove(store_path)
            removed = True

        profile_dir = os.path.dirname(store_path)
        if os.path.basename(os.path.dirname(profile_dir)).casefold() != "profiles":
            return removed, False
        if os.path.islink(profile_dir) or not os.path.isdir(profile_dir):
            return removed, False

        # Every Store.edit leaves '<store>.lock' behind; those files alone must not keep the folder alive.
        for lock_path in glob.glob(os.path.join(glob.escape(profile_dir), "*.lock")):
            if os.path.islink(lock_path) or not os.path.isfile(lock_path):
                continue
            try:
                os.remove(lock_path)
            except OSError:
                pass  # held by another process: the folder just stays and is reported as preserved

        if os.listdir(profile_dir):
            return removed, True
        os.rmdir(profile_dir)
        return removed, False

    @staticmethod
    def _other_profile_uses_game(games: dict, slug: str, game: dict) -> bool:
        exe = game.get("game_exe") or ""
        if not exe:
            return False
        return any(
            other_slug != slug
            and (other.get("game_exe") or "")
            and CoreMixin._same_path(exe, other["game_exe"])
            for other_slug, other in games.items()
        )

    def _backup_mod_images(self, game: dict) -> str:
        """Copy the translated images of the mod (images/overrides.json, images/dst/) into
        ``<profile folder>/images_backup``, before the mod folder is deleted.

        Returns the backup folder, or '' when the mod has no images work (nothing is created
        then). A backup that already exists is never touched: the next one is
        ``images_backup-2``, ``-3``... Raises OSError when the copy fails, after removing the
        half-made folder, so the caller can keep the mod.
        """
        images = os.path.join(profiles.mod_dir(game), "images")
        overrides = os.path.join(images, "overrides.json")
        dst = os.path.join(images, "dst")
        has_overrides = os.path.isfile(overrides)
        has_dst = os.path.isdir(dst) and bool(os.listdir(dst))
        if not has_overrides and not has_dst:
            return ""
        profile_dir = os.path.dirname(profiles.store_path(game))
        backup = os.path.join(profile_dir, "images_backup")
        number = 2
        while os.path.lexists(backup):
            backup = os.path.join(profile_dir, f"images_backup-{number}")
            number += 1
        os.makedirs(backup)
        try:
            if has_overrides:
                shutil.copy2(overrides, os.path.join(backup, "overrides.json"))
            if has_dst:
                shutil.copytree(dst, os.path.join(backup, "dst"))
        except OSError:
            shutil.rmtree(backup, ignore_errors=True)
            raise
        return backup

    # ------------------------------------------------------------- games
    @api_method
    def list_games(self) -> dict:
        cfg = self._cfg()
        out = []
        games = sorted(
            (cfg.get("games") or {}).items(),
            key=lambda item: _num(item[1].get("last_used")),
            reverse=True,
        )
        for slug, game in games:
            out.append(self._game_row(slug, game, cfg.get("current")))
        return {
            "ok": True,
            "games": out,
            "current": cfg.get("current"),
            "languages": LANGUAGES,
            "source_languages": SOURCE_LANGUAGES,
            "native_names": NATIVE_NAMES,
            # Offered as targets only while experimental_on (Tools), and never by the offline backend.
            "experimental": EXPERIMENTAL_LANGUAGES,
            "experimental_on": bool(cfg.get("experimental_languages")),
            "offline_pairs": self._offline_pairs(),
        }

    @staticmethod
    def _game_row(slug: str, game: dict, current: str | None) -> dict:
        """One game of ``list_games``: always the same keys, whatever is broken in the profile.

        Each piece (identity, files on disk, store stats) has its own try, so a corrupt
        store or an unreadable folder never hides the game or the other games; what
        failed is reported in ``store_error`` ('' when everything was read).
        """
        row = {
            "slug": slug,
            "title": "",
            "exe": "",
            "name": "",
            "engine": game.get("engine") or "?",
            "source_lang": game.get("source_lang") or "ja",
            "lang": game.get("lang") or "en",
            "current": slug == current,
            "installed": False,
            "ue4ss": False,
            "mod_enabled": False,
            "total": 0,
            "translated": 0,
            "pending": 0,
            "store_error": "",
        }
        errors: list[str] = []

        def failed(exc: Exception) -> None:
            errors.append(str(exc) or type(exc).__name__)

        try:
            row["title"] = profiles.title(game)
        except Exception as exc:  # noqa: BLE001
            failed(exc)
        try:
            paths_of = profiles.game(slug, game)
            row["name"] = os.path.basename(paths_of.exe)
            row["exe"] = paths_of.exe
            row["installed"] = paths_of.mod_installed()
            row["ue4ss"] = paths_of.ue4ss_installed()
            row["mod_enabled"] = installer.mod_enabled(paths_of.ue4ss_dir) or False
        except Exception as exc:  # noqa: BLE001 - one broken profile must not hide the others
            failed(exc)
        try:
            st = Store.load(profiles.store_path(game)).stats()
            row.update(total=st["total"], translated=st["translated"], pending=st["pending"])
        except Exception as exc:  # noqa: BLE001 - a corrupt store is reported, not raised
            failed(exc)
        row["store_error"] = "; ".join(errors)
        return row

    def _offline_pairs(self) -> list[dict]:
        """Pairs the offline backend can translate, with their download size."""
        pairs = []
        for source, target in opus_model.available_pairs():
            try:
                spec = opus_model.get_model_spec(source, target)
                installed = opus_model.is_model_installed(
                    self._opus_model_dir(source, target), source, target
                )
            except Exception:  # noqa: BLE001 - one bad pair must not hide the rest
                continue
            pairs.append(
                {
                    "source": source,
                    "target": target,
                    "size_bytes": spec.size_bytes,
                    "installed": installed,
                }
            )
        return pairs

    def _set_mod_option(self, slug: str | None, key: str, value) -> dict:
        """Save ``key`` in the profile and rewrite the mod's ``settings.lua`` from the saved profile.

        AP22: the one path for the four settings the mod reads while the game runs (no restart
        needed). Returns the saved profile.
        """
        real_slug, _game = self._game(slug)
        with config.edit(self.config_path) as cfg:
            game = cfg["games"][real_slug]
            game[key] = value
        bridge_mod.write_settings(profiles.mod_dir(game), profiles.languages(game)[0],
                                  profiles.image_scan_key(game), profiles.translate_combos(game),
                                  profiles.font_fallback(game))
        return game

    @api_method
    def use_game(self, slug: str) -> dict:
        with config.edit(self.config_path) as cfg:
            if slug not in (cfg.get("games") or {}):
                return {"ok": False, "error": msg("game_not_found")}
            config.mark_game_used(cfg, slug)
        return {"ok": True}

    @api_method
    def set_game_language(self, slug: str, lang: str) -> dict:
        with config.edit(self.config_path) as cfg:
            if slug not in (cfg.get("games") or {}):
                return {"ok": False, "error": msg("game_not_found")}
            # The language the game already has is always accepted (the experimental ones may be off now).
            if lang != cfg["games"][slug].get("lang") and (error := self._target_language_error(cfg, lang)):
                return {"ok": False, "error": error}
            cfg["games"][slug]["lang"] = lang
        return {"ok": True}

    @api_method
    def set_game_source_language(self, slug: str, source_lang: str) -> dict:
        if source_lang not in SOURCE_LANGUAGES:
            return {"ok": False, "error": msg("lang_source_unsupported", lang=source_lang)}
        if slug not in (self._cfg().get("games") or {}):
            return {"ok": False, "error": msg("game_not_found")}
        self._set_mod_option(slug, "source_lang", source_lang)
        return {"ok": True}

    @api_method
    def set_image_key(self, slug: str | None, key: str) -> dict:
        """Choose the in-game key that scans images; the running game picks it up."""
        key = str(key or "")
        if key not in bridge_mod.SCAN_KEYS:
            return {"ok": False, "error": msg("image_key_not_allowed", key=key)}
        self._set_mod_option(slug, "image_key", key)
        return {"ok": True, "key": key}

    @api_method
    def set_font_fallback(self, slug: str | None, on: bool) -> dict:
        """Give the engine font to a widget whose font lacks the translated letters (off by default).

        Opt-in: the swap changes the look of those widgets, so a game whose font already
        covers the target language should leave it off. The running game picks it up.
        """
        on = bool(on)
        self._set_mod_option(slug, "font_fallback", on)
        return {"ok": True, "font_fallback": on}

    @api_method
    def set_translate_combos(self, slug: str | None, on: bool) -> dict:
        """Translate (or not) the options of drop-down lists; the running game picks it up.

        A game that reads the option text back (``GetSelectedOption() == "..."``) in C++
        cannot be given the original, so turning this off keeps such a menu working.
        """
        on = bool(on)
        self._set_mod_option(slug, "translate_combos", on)
        return {"ok": True, "translate_combos": on}

    @api_method
    def detect(self, path: str) -> dict:
        path = (path or "").strip().strip('"')
        if not path:
            return {"ok": False, "error": msg("path_empty")}
        if os.path.isfile(path):
            exe, note = gamedetect.resolve_game_exe(path)
            launcher = "" if os.path.normcase(exe) == os.path.normcase(path) else path
            project = gamedetect.project_of(exe)
            major, minor = installer.engine_version_of(exe)
        elif os.path.isdir(path):
            info = gamedetect.detect(path)
            exe = info["game_exe"]
            project = info["project"]
            major, minor = info["engine_major"], info["engine_minor"]
            note, launcher = "", ""
        else:
            return {"ok": False, "error": msg("path_missing", path=path)}

        paths_of = profiles.game_for_exe(exe)
        cfg = self._cfg()
        known = ""
        known_game: dict = {}
        for slug, game in (cfg.get("games") or {}).items():
            if os.path.normcase(game.get("game_exe") or "") == os.path.normcase(exe):
                known, known_game = slug, game
        # a failed process scan must not block detection
        running = bool(self._game_is_running(known_game or {"game_exe": exe}))
        return {
            "ok": True,
            "exe": exe,
            "launcher": launcher,
            "note": note,
            "project": project,
            "engine": f"{major}.{minor}" if major else "",
            "ue4ss": paths_of.ue4ss_installed(),
            "mod_installed": paths_of.mod_installed(),
            "anticheat": self._anticheat(paths_of.exe_dir),
            "known": known,
            "source_lang": known_game.get("source_lang") or "",
            "lang": known_game.get("lang") or "",
            "running": running,
            "suggested_name": config.slugify(project),
            # Easy mode 4.2: what the name field starts with. A game already in uetl keeps its title
            # (or its slug, for a profile saved before titles); a new one gets the project name.
            "title": profiles.title(known_game),
            "suggested_title": profiles.title(known_game) or known or project,
        }

    @staticmethod
    def _anticheat(exe_dir: str) -> str:
        base = os.path.dirname(exe_dir)
        for folder in (exe_dir, base, os.path.dirname(base)):
            try:
                names = [n.lower() for n in os.listdir(folder)]
            except OSError:
                continue
            if any("easyanticheat" in n for n in names):
                return "EasyAntiCheat"
            if any("battleye" in n for n in names):
                return "BattlEye"
        return ""

    @api_method
    def install_game(
        self,
        path: str,
        name: str | None = None,
        source_lang: str | None = None,
        lang: str | None = None,
    ) -> dict:
        """Register the game and install the mod. Languages are optional: the
        add-game screen passes the pair the player chose; empty keeps the profile's."""
        if source_lang and source_lang not in SOURCE_LANGUAGES:
            return {"ok": False, "error": msg("lang_source_unsupported", lang=source_lang)}
        info = self.detect(path)
        if not info.get("ok"):
            return info
        # Reinstalling a game already in uetl keeps its language, even an experimental one that is off now.
        if lang and lang != info.get("lang") and (error := self._target_language_error(self._cfg(), lang)):
            return {"ok": False, "error": error}
        exe = info["exe"]
        # Easy mode 4.2: what the player typed is the game's title, as typed; the slug (profile folder,
        # --game of the command line) is still made from it. A caller that sends the slug of a game
        # already in uetl (Reinstall in the Overview, older callers) keeps the title it has.
        typed = (name or "").strip()
        title = typed or info.get("suggested_title") or ""
        if info.get("title") and typed == info.get("known"):
            title = info["title"]
        try:  # C10: the same name rules as ``uetl.py setup`` (uetl/register.py)
            wanted = register.safe_slug(title or info["suggested_name"])
        except register.GameRegisterError as exc:
            return {"ok": False, "error": str(exc)}

        # The installer runs first: a failed install (no network, bad zip) must not leave a profile
        # behind. Nothing here takes self._lock while the capture lock is held (see __init__).
        # C9: a game already in uetl is installed with the engine of its profile (it may have been
        # fixed by hand); a new one with the version read from its .exe.
        engine = register.engine_for(self._cfg().get("games") or {}, info, wanted) or None
        buf = None
        failure = ""
        rc = None
        try:
            with self._capture() as buf:
                rc = installer.install(exe, MOD_SOURCE, engine=engine)
        except Exception as exc:  # noqa: BLE001 - e.g. offline: the log written so far is still shown
            failure = error_of(exc)
        text, entries, error = self._installer_output(buf, failure)
        if failure or rc != 0:
            return {"ok": False, "error": error, "log": text, "log_entries": entries}

        try:
            slug = register.save_profile(
                self.config_path,
                {"exe": exe, "launcher": info.get("launcher") or "", "engine": info["engine"]},
                wanted, source_lang=source_lang, lang=lang, title=title,
            )
        except Exception as exc:  # noqa: BLE001
            # The add-game screen shows the log when there is one: the cause goes in it, like a failed install's.
            error = msg("install_profile_not_saved", error=exc)
            text = self._with_error_line(text, error)
            entries.append(log_entry(error, tag="[error]"))
            self._log(error, tag="[error]")
            return {"ok": False, "error": error, "log": text, "log_entries": entries}
        return {"ok": True, "slug": slug, "title": title, "log": text, "log_entries": entries, "error": ""}

    @staticmethod
    def _with_error_line(text: str, message: str) -> str:
        """The installer's output with ``[error] <message>`` as its last line."""
        return text + ("" if not text or text.endswith("\n") else "\n") + f"[error] {message}\n"

    def _installer_output(self, buf, failure="") -> tuple[str, list, object]:
        """The text, the screen entries and the error of a captured installer run (Fase 8).

        ``failure`` (what stopped it) ends it as ``[error] <failure>``. Each line also goes to the
        Overview log. The error is the line ``_install_error`` finds, as its :class:`Message` when
        that line has a code (the screen then shows it in the window's language).
        """
        lines = [(line, "") for line in (buf.lines() if buf is not None else [])]
        if failure:
            lines.append((failure, "[error]"))
        text = "".join(f"{tag} {line}\n" if tag else f"{line}\n" for line, tag in lines)
        for line, tag in lines:
            self._log(line, tag=tag)
        error = self._install_error(text)
        coded = [line for line, tag in lines if not tag and isinstance(line, Message) and str(line).strip() == error]
        return text, [log_entry(line, tag=tag) for line, tag in lines], (coded[-1] if coded else error)

    @staticmethod
    def _install_error(log: str) -> str:
        """The line that says why an install failed: the last ``[error]`` line, else the last line."""
        lines = [line.strip() for line in log.splitlines() if line.strip()]
        errors = [line for line in lines if line.startswith("[error]")]
        return (errors or lines or ["installation failed"])[-1]

    @api_method
    def remove_game_mod(self, slug: str, confirmed: bool = False) -> dict:
        """Uninstall only uetl_translator; keep the game profile and translations."""
        if not confirmed:
            return {"ok": False, "error": msg("confirmation_required")}
        cfg = self._cfg()
        game = (cfg.get("games") or {}).get(slug)
        if not game:
            return {"ok": False, "error": msg("profile_not_found")}
        if error := self._profile_action_error(game):
            return {"ok": False, "error": error}
        with self._profile_op(slug) as busy:  # the uninstall below runs outside self._lock
            if busy:
                return {"ok": False, "error": busy}
            if refusal := self._stop_game_images(slug):  # AP15
                return {"ok": False, "error": refusal}
            exe = game.get("game_exe") or ""
            if not exe:
                return {"ok": False, "error": msg("exe_missing_in_profile")}
            backup = ""
            # wait=False: an install in progress refuses this call instead of making it wait.
            with self._capture(wait=False) as buf:
                try:
                    # The mod folder holds the player's translated images: copy them out first.
                    backup = self._backup_mod_images(game)
                except OSError as exc:
                    return {
                        "ok": False,
                        "error": msg("backup_failed", error=exc),
                    }
                try:
                    result = installer.uninstall_mod(exe)
                except Exception as exc:  # noqa: BLE001
                    if not backup:
                        raise
                    # The uninstall may already have deleted part of the mod: the copy is the only one
                    # of the player's images now. It stays, and the player is told where it is.
                    self._log(msg("log_images_backed_up", folder=backup))
                    reason = str(exc) or type(exc).__name__
                    return {
                        "ok": False,
                        "error": msg("uninstall_failed_images_kept", reason=reason, path=backup),
                    }
            if backup:
                self._log(msg("log_images_backed_up", folder=backup))
            text, entries, _error = self._installer_output(buf)
            removed = bool(result["removed_dirs"] or result["updated_mod_lists"])
            return {"ok": True, "slug": slug, "removed": removed, "log": text, "log_entries": entries,
                    "images_backup": backup}

    @api_method
    def delete_game_profile(self, slug: str, confirmation: str) -> dict:
        """Delete a profile and its private data, preserving shared data and UE4SS."""
        if confirmation != slug:
            return {"ok": False, "error": msg("profile_name_mismatch")}
        cfg = self._cfg()
        games = cfg.get("games") or {}
        game = games.get(slug)
        if not game:
            return {"ok": False, "error": msg("profile_not_found")}
        if error := self._profile_action_error(game):
            return {"ok": False, "error": error}
        with self._profile_op(slug) as busy:  # the uninstall and the shortcut below run outside self._lock
            if busy:
                return {"ok": False, "error": busy}
            store_path = self._profile_store_path(game)
            shared_store = any(
                other_slug != slug
                and self._same_path(store_path, self._profile_store_path(other))
                for other_slug, other in games.items()
            )
            if not shared_store:
                store_path = self._validate_profile_store_path(store_path)

            warnings = []
            removed_mod = False
            if self._other_profile_uses_game(games, slug, game):
                warnings.append(msg("profile_mod_kept_shared"))
            else:
                exe = game.get("game_exe") or ""
                if not exe:
                    return {"ok": False, "error": msg("exe_missing_in_profile")}
                if refusal := self._stop_game_images(slug):  # AP15
                    return {"ok": False, "error": refusal}
                with self._capture(wait=False) as buf:  # refuses while an install is running
                    mod_result = installer.uninstall_mod(exe)
                self._installer_output(buf)  # its lines go to the Overview log
                removed_mod = bool(
                    mod_result["removed_dirs"] or mod_result["updated_mod_lists"]
                )

            removed_store = False
            if shared_store:
                warnings.append(msg("profile_store_kept_shared"))
            else:
                try:
                    removed_store, kept_data_dir = self._remove_profile_store(store_path)
                except OSError as exc:
                    return {
                        "ok": False,
                        "error": msg("store_remove_failed", error=exc),
                    }
                if kept_data_dir:
                    warnings.append(msg("profile_data_dir_kept"))

            removed_shortcut = False
            try:
                shortcut_result = self._remove_uetl_shortcut(slug, game)
                removed_shortcut = shortcut_result == "removed"
                if shortcut_result == "preserved":
                    warnings.append(msg("profile_shortcut_kept"))
            except Exception as exc:  # noqa: BLE001
                warnings.append(msg("profile_shortcut_failed", error=exc))

            try:
                with config.edit(self.config_path) as latest:
                    latest_games = latest.get("games") or {}
                    latest_games.pop(slug, None)
                    if latest.get("current") == slug:
                        latest["current"] = next(iter(latest_games), "")
                current = latest.get("current") or ""
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "error": msg("config_save_failed", error=exc),
                }

            with self._lock:
                gone = self._images.pop(slug, None)
            if gone is not None:  # its image loop ends by itself with the mod folder; make sure
                gone.worker.stop()
                gone.retranslate.stop()
            self._log(msg("log_profile_deleted", game=slug))
            return {
                "ok": True,
                "slug": slug,
                "removed": {
                    "mod": removed_mod,
                    "store": removed_store,
                    "shortcut": removed_shortcut,
                },
                "warnings": [str(text) for text in warnings],
                # AP20: the same warnings with their codes, for the screen to translate
                "warning_items": [{"text": str(text), "code": text.code, "params": text.params}
                                  for text in warnings],
                "current": current,
            }

    # -------------------------------------------------------- diagnostics
    @api_method
    def check_install(self, slug: str | None = None) -> dict:
        paths_of = self._paths(slug)
        items = []

        def add(label, ok, detail=""):
            items.append({"label": label, "ok": bool(ok), "detail": detail})

        add(msg("check_game_exe"), os.path.isfile(paths_of.exe), paths_of.exe)
        add(msg("check_ue4ss_injected"), paths_of.ue4ss_installed())
        add(msg("check_ue4ss_dll"), os.path.isfile(os.path.join(paths_of.ue4ss_dir, "UE4SS.dll")))
        add(msg("check_mods_folder"), os.path.isdir(os.path.join(paths_of.ue4ss_dir, "Mods")), paths_of.ue4ss_dir)
        listed = installer.mod_listing(paths_of.ue4ss_dir)
        add(msg("check_mod_listed"), listed is not None,
            msg("check_enabled") if listed else msg("check_disabled"))
        flag = paths_of.mod_flag()
        add(msg("check_flag"), os.path.isfile(flag),
            msg("check_flag_present") if os.path.isfile(flag) else msg("check_flag_absent"))
        add("scripts/main.lua", paths_of.mod_installed())
        if paths_of.mod_installed():
            check = installer.mod_check(paths_of.mod_dir, MOD_SOURCE)
            detail = {
                "current": msg("check_mod_current"),
                "outdated": msg("check_mod_outdated", files=", ".join(check["outdated"])),
                "edited": msg("check_mod_edited", files=", ".join(check["edited"])),
            }[check["status"]]
            add(msg("check_mod_version"), check["status"] == "current", detail)
        add(msg("check_cache"), os.path.isfile(os.path.join(paths_of.mod_dir, "cache.lua")))
        add("pending.txt", os.path.isfile(os.path.join(paths_of.mod_dir, "pending.txt")))
        add(msg("check_log"), os.path.isfile(os.path.join(paths_of.mod_dir, "uetl.log")))
        ini = os.path.join(paths_of.ue4ss_dir, profiles.UE4SS_SETTINGS)
        if os.path.isfile(ini):
            with open(ini, encoding="utf-8", errors="replace") as fh:
                txt = fh.read()
            add(msg("check_engine_override"),
                "MajorVersion = 5" in txt or "MajorVersion = 4" in txt)
        # C22: the UE4SS in the game, the one uetl uses, and who installed it (the Tools card)
        return {"ok": True, "items": items, "work_dir": paths_of.ue4ss_dir,
                "ue4ss": installer.ue4ss_info(paths_of.exe_dir)}

    def _ue4ss_refusal(self, slug: str | None) -> str:
        """Why the UE4SS of this game cannot be swapped or put back now ("" when it can)."""
        _real, game = self._game(slug)
        try:
            running = bool(self._game_pid(game))
        except OSError:  # AP16: no process list is not "closed"
            running = True
        return msg("ue4ss_close_game") if running else ""

    def _run_installer(self, step) -> dict:
        """Run one installer step with its output captured; the answer the Tools buttons get."""
        buf = None
        failure = ""
        rc = None
        try:
            with self._capture() as buf:
                rc = step()
        except Exception as exc:  # noqa: BLE001 - e.g. offline: the log written so far is still shown
            failure = error_of(exc)
        text, entries, error = self._installer_output(buf, failure)
        if failure or rc != 0:
            return {"ok": False, "error": error, "log": text, "log_entries": entries}
        return {"ok": True, "log": text, "log_entries": entries}

    @api_method
    def ue4ss_replace(self, slug: str | None = None) -> dict:
        """C22: swap a UE4SS uetl did not install for uetl's version, copying the old files first."""
        paths_of = self._paths(slug)
        if refusal := self._ue4ss_refusal(slug):
            return {"ok": False, "error": refusal}
        if installer.ue4ss_info(paths_of.exe_dir)["layout"] == "old":
            return {"ok": False, "error": msg("ue4ss_old_layout")}
        _real, game = self._game(slug)
        engine = game.get("engine") or None
        result = self._run_installer(
            lambda: installer.install(paths_of.exe, MOD_SOURCE, replace_ue4ss=True, engine=engine))
        result["ue4ss"] = installer.ue4ss_info(paths_of.exe_dir)
        return result

    @api_method
    def ue4ss_restore(self, slug: str | None = None) -> dict:
        """C22: put back the UE4SS that ``ue4ss_replace`` swapped (the newest backup)."""
        paths_of = self._paths(slug)
        if refusal := self._ue4ss_refusal(slug):
            return {"ok": False, "error": refusal}
        if not installer.ue4ss_backups(paths_of.exe_dir):
            return {"ok": False, "error": msg("ue4ss_no_backup")}
        result = self._run_installer(lambda: installer.restore_ue4ss(paths_of.exe))
        result["ue4ss"] = installer.ue4ss_info(paths_of.exe_dir)
        return result

    @api_method
    def tail(self, slug: str | None, which: str = "mod", lines: int = 60) -> dict:
        paths_of = self._paths(slug)
        path = (os.path.join(paths_of.mod_dir, "uetl.log")
                if which == "mod" else os.path.join(paths_of.ue4ss_dir, "UE4SS.log"))
        if not os.path.isfile(path):
            return {"ok": False, "error": msg("file_missing", path=path)}
        # AP17: only the end of the file is read, and the count is 1..500 (0 or -5 gave everything)
        try:
            count = int(lines)
        except (TypeError, ValueError):
            count = 60
        count = max(1, min(500, count))
        return {"ok": True, "lines": self._tail_file(path, count, session=False), "path": path}

    @api_method
    def toggle(self, what: str, state: str, slug: str | None = None) -> dict:
        paths_of = self._paths(slug)
        want = state == "on"
        if what == "ue4ss":
            installer.set_ue4ss_enabled(paths_of.exe_dir, want)
            return {"ok": True, "active": installer.ue4ss_state(paths_of.exe_dir) == "on"}
        installer.set_mod_enabled(paths_of.ue4ss_dir, want)
        return {"ok": True, "active": installer.mod_enabled(paths_of.ue4ss_dir) or False}
