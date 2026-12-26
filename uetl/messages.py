"""Messages the Api returns to the screen, each with a stable code (F9).

A message is a ``code`` plus an English text with ``{placeholders}``. :func:`msg` returns
a :class:`Message`: a ``str`` with the English text (what the CLI, the log and the tests see)
that also knows its code and its parameters. The ``api_method`` decorator looks at the result
and, wherever it finds a ``Message`` in ``error`` or ``warning``, adds ``error_code`` and
``error_params`` (``warning_code`` and ``warning_params``). The UI translates by the code
(``msg.<code>`` in ``gui/web/i18n.js``, with this same text in the English column) and uses the
English text when it does not know the code; an error that comes from an exception (``str(exc)``)
stays plain text.

A test checks that every code here is in ``i18n.js`` with nine translations, and that the English
there is the English here.
"""
from __future__ import annotations

import string

_FORMATTER = string.Formatter()  # splits a template into its literal parts and {names}

MESSAGES: dict[str, str] = {
    # profile and game
    "profile_busy": "this profile is being changed; try again in a moment",
    "game_not_found": "game not found",
    "lang_target_unsupported": "unsupported target language: {lang}",
    "lang_source_unsupported": "unsupported source language: {lang}",
    "lang_experimental_off": "{lang} is an experimental language: turn on Experimental languages in Tools first",
    "path_empty": "empty path",
    "path_missing": "does not exist: {path}",
    "name_reserved": "\"{name}\" is a name Windows reserves; choose another name for the game",
    "file_missing": "file does not exist: {path}",
    "profile_not_found": "game profile not found",
    "exe_missing_in_profile": "game executable is missing from this profile",
    "backup_failed": "could not back up the translated images: {error}; the mod was not removed",
    "profile_name_mismatch": "profile name did not match; nothing was changed",
    "store_remove_failed": (
        "could not remove the translation store: {error}; "
        "the profile remains, but its mod may already be removed"
    ),
    "config_save_failed": "profile data was removed, but the config could not be saved: {error}",
    "profile_stop_bridge": "stop the translation bridge before changing this profile",
    "profile_wait_translation": "wait for the current translation to finish before changing this profile",
    "profile_close_game": "close the game before removing its mod or profile",
    # C22: the UE4SS of the game (Tools)
    "ue4ss_close_game": "close the game before changing its UE4SS",
    "ue4ss_no_backup": "there is no older UE4SS of this game to put back",
    "ue4ss_old_layout": "this UE4SS is from before version 4: its mods are next to the game's .exe and a newer UE4SS would not load them, so UETranslator does not replace it",
    "profile_already_changing": "this profile is already being changed",
    # launching
    "exe_not_found": "game executable not found",
    "game_opening": "the game is already opening",
    "game_running": "this game is already running",
    "stop_bridge_first": "stop the active bridge before launching a game",
    "wait_translation_launch": "wait for the current translation to finish before launching a game",
    "opus_model_needed": "download the Opus-MT model for {pair} before launching a game",
    # Opus-MT download
    "opus_busy": "Downloading {pair}; wait for it to finish or cancel it first.",
    "opus_running_other": "an Opus-MT download is already running for {pair}",
    "opus_stopping": "the previous Opus-MT download is still stopping; try again in a moment",
    "opus_none_running": "no Opus-MT download is running",
    # Ollama
    "unload_pending": "the previous Ollama model will be unloaded after the active translation finishes",
    "ollama_not_found": "ollama not found - install it from https://ollama.com/download",
    "ollama_remote": (
        "this Ollama runs on another machine; UETranslator does not stop it or unload its models from here"
    ),
    "ollama_still_answering": "ollama is still answering - it may be running as a service or on another machine",
    "already_downloading": "already downloading {model}",
    "translator_ollama_down": "Ollama is not running{detail} - start it and try again",
    "translator_no_model": "no model selected",
    "translator_model_missing": "the model '{model}' is not installed in Ollama",
    "net_refused": "connection refused - the server is not running",
    "net_timeout": "timeout - the server did not answer",
    "net_host": "host not found - check the Server URL",
    # texts and style
    "text_empty": "empty text",
    "style_not_enough_text": (
        "not enough text collected yet - collect a bit of the game first "
        "(open it and play a little with UETranslator running), then try again"
    ),
    "style_needs_ollama": "style generation is available only with the Ollama backend",
    "style_empty": "the model returned an empty style guide - try again",
    "entry_not_found": "entry not found",
    "model_returned_nothing": "the model returned nothing",
    "csv_no_profile": "select a game profile before importing translations",
    "csv_columns": "CSV must include columns: id, original, translation",
    # images
    "install_mod_first": "install the mod for this profile first",
    "images_enable_first": "enable image translation first",
    "images_wait_retranslate": "wait for image re-translation to finish",
    "images_retranslating": "re-translation is already running",
    "images_worker_finishing": "the image worker is still finishing a batch; try again in a moment",
    "images_models_downloading": "models are already downloading",
    "images_packages_missing": "the image packages are not installed (requirements-images.txt)",
    # bridge and translation
    "bridge_stopping": "the bridge is still stopping; try again in a moment",
    "bridge_running": "the bridge is already running",
    "bridge_play_running": "this game was opened with the UETranslator shortcut and its bridge is already running",
    "mod_not_installed_at": "mod is not installed at {path}",
    "bridge_other_window": (
        "another bridge already serves this game (another UETranslator window or the play shortcut)"
    ),
    "bridge_close_game": "close the game to stop the translation started by the play shortcut",
    "translation_running": "a translation is already running",
    "translator_mod_missing": "the translator mod is not installed in this game",
    # no WebView2 on this PC: the small window of gui/webview2.py
    "webview2_missing": "WebView2 is missing on this PC",
    "webview2_missing_why": "It is the free Microsoft component that draws the window of UETranslator. Microsoft's installer downloads about 300 MB, and UETranslator opens when it ends. You can also use UETranslator in your browser, with nothing to install.",
    "webview2_install": "Install WebView2",
    "webview2_browser": "Use in the browser",
    "webview2_installing": "Installing WebView2",
    "webview2_installing_wait": "Follow Microsoft's installer. UETranslator opens when it ends.",
    "webview2_not_installed": "WebView2 was not installed. Check your internet connection and try again, or use UETranslator in your browser.",
    "browser_mode": "UETranslator is open in your browser",
    "browser_mode_how": "Keep this window open while you use the page: closing it closes UETranslator. If the page did not open, go to {url}",
    "browser_mode_open": "Open the page again",
    "browser_mode_quit": "Close UETranslator",
    # installation check (labels and details of the Diagnostics list)
    "check_game_exe": "Game executable exists",
    "check_ue4ss_injected": "UE4SS injected (dwmapi.dll)",
    "check_ue4ss_dll": "UE4SS.dll present",
    "check_mods_folder": "Mods folder",
    "check_mod_listed": "mod listed in mods.txt",
    "check_flag": "enabled.txt in the mod folder",
    "check_cache": "cache.lua generated",
    "check_log": "uetl.log (the mod has run)",
    "check_engine_override": "EngineVersionOverride set",
    "check_enabled": "enabled",
    "check_disabled": "disabled",
    "check_flag_present": "present: the mod loads even if mods.txt says 0",
    "check_flag_absent": "absent",
    "check_mod_version": "mod in the game is this UETranslator's version",
    "check_mod_current": "up to date",
    "check_mod_outdated": "older copy ({files}): updated when you play through UETranslator, or with Reinstall",
    "check_mod_edited": "edited by hand ({files}): UETranslator does not update it; Reinstall overwrites it",
    # AP20: messages that reached the screen without a code
    "confirmation_required": "confirmation required",
    "install_running": "an installation is running",
    "uninstall_failed_images_kept": "{reason}; the translated images were copied to {path} and kept",
    "profile_mod_kept_shared": "the translator mod was kept because another profile uses this game",
    "profile_store_kept_shared": "the translation store was kept because another profile uses it",
    "profile_data_dir_kept": "a non-empty profile data folder was preserved",
    "profile_shortcut_kept": "a shortcut was preserved because it could not be verified as UETranslator-owned",
    "profile_shortcut_failed": "the UETranslator shortcut could not be removed: {error}",
    "recent_use_not_saved": "game started, but recent-use state could not be saved: {error}",
    "setting_out_of_range": "{key} must be a number between {low} and {high}",
    "unload_unsupported": "the previous endpoint is not the native Ollama API, so UETranslator cannot unload its model",
    "unload_after_game": "the previous Ollama model will be unloaded after the running game closes",
    "unload_failed": "could not unload '{model}': {error}",
    "unload_game_unknown": "could not verify whether a game is running; model unload deferred: {error}",
    "unload_no_settings": "could not read settings to unload the previous Ollama model: {error}",
    "image_key_not_allowed": "key not allowed: {key}",
    "install_profile_not_saved": "the mod was installed, but the profile could not be saved: {error}",
    # ------------------------------------------------------------ log lines (Fase 8)
    # Shown in the log boxes in the window's language; the files keep this English. A [tag] at the
    # start and the {names} stay the same in every language (a test checks both). Only plain
    # {name} placeholders: the screen fills them as they are, so numbers come formatted.
    # the Overview log: the play process (read back from uetl-play.log)
    "log_play_header": "----- uetl play (shortcut) -----",
    # the bridge of the window
    "log_bridge_started": "bridge started (translating) in {mod_dir}",
    "log_bridge_started_collect": "bridge started (collect only) in {mod_dir}",
    "log_bridge_stopped": "bridge stopped",
    # the bridge loop (this window or the play process)
    "log_bridge_translated": "[bridge] +{count} translated in {seconds}s",
    # the window: bridge, texts, games
    "log_bridge_game_closed": "the game was closed; the bridge stopped by itself",
    "log_bridge_failed": "bridge failed: {error}",
    "log_bridge_stopping": "the bridge was asked to stop; it ends when the call in progress returns",
    "log_entries_pruned": "removed {count} typing pieces (copy: {backup})",
    "log_cache_not_written": "cache.lua not written ({error}); it is written again on the next export",
    "log_cache_exported": "cache exported (v{version}, {count} translations)",
    "log_csv_exported": "CSV exported: {path} ({count} entries)",
    "log_csv_imported": "imported {count} translations for {game}",
    "log_images_backed_up": "translated images copied to {folder}",
    "log_profile_deleted": "profile deleted: {game}",
    "log_play_started": "started game profile {game} with UETranslator (pid {pid})",
    "log_shortcut_created": "shortcut created: {path}",
    "log_api_error": "[error] {method}: {kind}: {error}",
    # translation jobs of the window
    "log_job_nothing": "nothing to translate",
    "log_job_translating": "translating {count} strings...",
    "log_job_translating_parallel": "translating {count} strings ({workers} at a time)...",
    "log_job_retranslating": "retranslating {count} strings...",
    "log_job_retranslating_parallel": "retranslating {count} strings ({workers} at a time)...",
    "log_job_stopped": "stopped: {count} translated and saved",
    "log_job_saved_cache_pending": "{count} translated and saved, cache.lua still to write",
    "log_job_saved_no_mod": "{count} translated and saved, cache.lua not written (the translator mod is not installed in this game)",
    "log_job_exported": "{count} translated and cache exported",
    "log_job_saved": "{count} translated and saved",
    "log_job_kept": "  {count} edited meanwhile, kept",
    "log_job_gave_up": "  {count} marked as failed: the AI did not translate them after several tries",
    "log_job_failed": "translation failed: {error}",
    "log_ai_setup_speed": "[ai setup] {model}: {seconds}s per line, {load}s to load, on {processor}",
    "log_style_generated": "[style] guide generated from {count} lines in {seconds}s",
    "log_opus_started": "[opus-mt] model download started: {source} -> {target}",
    "log_opus_cancelled": "[opus-mt] model download cancelled",
    "log_opus_failed": "[opus-mt] model download failed: {error}",
    "log_opus_done": "[opus-mt] model downloaded and verified",
    # Ollama
    "log_ollama_kept": "[ollama] kept selected model '{model}' loaded",
    "log_ollama_not_loaded": "[ollama] previous model '{model}' was not loaded",
    "log_ollama_unloaded": "[ollama] unloaded previous model '{model}'",
    "log_ollama_down_no_unload": "[ollama] server is down; '{model}' needs no unload",
    "log_ollama_unload_gave_up": "[ollama] gave up unloading '{model}' after {count} tries: {error}",
    "log_ollama_unload_retry_failed": "[ollama] unload retry failed: {error}",
    "log_ollama_started": "[ollama] started: {command} (pid {pid})",
    "log_ollama_shutdown": "[ollama] shutdown: {models} model(s) unloaded, {processes} process(es) stopped",
    "log_ollama_file_was_there": "[ollama] {name} was already downloaded",
    "log_ollama_partial_invalid": "[ollama] the partial download is not valid for the server's file; starting over",
    "log_ollama_hf_unreachable": "[ollama] could not reach Hugging Face ({error}); the downloaded file {name} is kept and could not be verified",
    "log_ollama_file_unverified": "[ollama] {name} is kept: the server did not give its size, so it could not be verified",
    "log_ollama_file_downloaded": "[ollama] {name} is already downloaded",
    "log_ollama_file_wrong_size": "[ollama] {name} has the wrong size ({size} of {expected} bytes): downloading it again",
    "log_ollama_no_length": "[ollama] warning: no Content-Length for {name}; the downloaded size cannot be checked",
    "log_ollama_downloading": "[ollama] downloading {name}",
    "log_ollama_model_installed": "[ollama] {model} installed",
    "log_ollama_model_downloaded": "[ollama] {model} downloaded",
    "log_ollama_model_failed": "[ollama] failed to download {model}: {error}",
    # the Images tab
    "log_images_scan_no_answer": "[images] the game did not answer the scan; is it open with image translation on?",
    "log_images_scan_batch": "[images] scan batch: {count} texture(s); the game goes on",
    "log_images_scan_done": "[images] scan finished: {count} texture(s) captured; translating them",
    "log_images_deep_scan_done": "[images] deep scan finished: {count} texture(s) captured; translating them",
    "log_images_scan_empty": "[images] scan finished: nothing new on this screen",
    "log_images_deep_scan_empty": "[images] deep scan finished: nothing new on this screen",
    "log_images_enabled": "[images] enabled",
    "log_images_enabled_for": "image translation enabled for {game}",
    "log_images_disabled": "[images] disabled (restart the game to restore the original textures)",
    "log_images_disabled_for": "image translation disabled for {game}",
    "log_images_scan_asked": "[images] scan requested",
    "log_images_deep_scan_asked": "[images] deep scan requested (up to 4K, slower)",
    "log_images_apply_asked": "[images] cache apply requested",
    "log_images_backend": "[images] backend: {backend}/{model} (next scan/re-translate uses this model)",
    "log_images_backend_default": "[images] backend: {backend}/default (next scan/re-translate uses this model)",
    "log_images_cleared": "[images] {count} translated image(s) deleted; restart the game to see the original pictures",
    "log_images_cleared_for": "translated images deleted for {game} ({count})",
    # the bridge loop (this window or the play process)
    "log_bridge_other_running": "[bridge] another bridge already serves this game; this one will not run (close the other one, or the game opened by the shortcut)",
    "log_bridge_no_lock": "[bridge] could not create the bridge lock ({error}); going on without it",
    "log_bridge_write_failed": "[bridge] could not write {name} ({error}); will try again on the next cycle",
    "log_bridge_source_lang": "[bridge] settings.lua: source language = {lang}",
    "log_bridge_store_unreadable": "[bridge] translations.json cannot be read ({error}); the translations in memory stay as they were, and nothing is read from the game or translated until the file is fixed",
    "log_bridge_store_readable": "[bridge] translations.json can be read again",
    "log_bridge_mod": "[bridge] mod={path}",
    "log_bridge_store": "[bridge] store={path} ({count} entries)",
    "log_bridge_translator": "[bridge] translator={translator} model={model} {details}",
    "log_bridge_translator_not_updated": "[bridge] could not update the translator ({error}); keeping the previous one",
    "log_bridge_translator_updated": "[bridge] translator updated",
    "log_bridge_requeue_failed": "[bridge] could not put the failed ones back in the queue ({error})",
    "log_bridge_requeued": "[bridge] new model: {count} text(s) that were \"failed\" go back to the queue",
    "log_bridge_watching": "[bridge] watching... (ctrl+c to quit)",
    "log_bridge_new_strings": "[bridge] +{count} new strings from the game (total {total})",
    "log_bridge_queue": "[bridge] translating: queue={queue} ready={ready}",
    "log_bridge_ai_failed": "[bridge] AI failed: {error}",
    "log_bridge_gave_up": "[bridge] {count} text(s) marked as \"failed\" (the AI did not translate them after several attempts)",
    "log_bridge_kept_edited": "[bridge] kept {count} line(s) that were edited elsewhere meanwhile",
    "log_bridge_no_translation": "[bridge] no translation came back ({count} failure(s) in a row); waiting {seconds}s before retrying",
    "log_bridge_vram_hint": "[bridge] hint: if the game is running, the model may not fit in the remaining VRAM.",
    "log_bridge_cache": "[bridge] cache.lua v{version}: {count} translations available in the game",
    # the translators
    "log_tr_batch_failed_stop": "  ! batch of {count} failed ({error}); not trying one by one",
    "log_tr_batch_failed": "  ! batch of {count} failed ({error}); trying one by one",
    "log_tr_item_failed_stop": "  ! item {id} failed ({error}); stopping the one-by-one pass",
    "log_tr_item_refused": "  ! item {id} refused ({error})",
    "log_tr_item_failed": "  ! item {id} failed ({error})",
    "log_ai_failed": "  ! failed ({error})",
    "log_ai_timeout_twice": "  ! failed ({error}); the AI server did not answer in {seconds} s, twice",
    "log_ai_failed_attempt": "  ! failed ({error}); attempt {attempt}/{attempts}",
    "log_ai_failed_attempt_vram": "  ! failed ({error}) (the model does not fit in the remaining VRAM - close the game or use a smaller model); attempt {attempt}/{attempts}",
    "log_ai_failed_attempt_context": "  ! failed ({error}) (prompt longer than the context - lower 'batch' or raise 'num_ctx'); attempt {attempt}/{attempts}",
    "log_google_skip_long": "  ! skipping {size}-char line (limit {limit})",
    "log_google_start": "google: {count} strings ({distinct} distinct)",
    "log_google_error": "  ! {error}",
    "log_google_line_failed": "  ! line failed ({error}); {count}/{limit} in a row",
    "log_google_progress": "google: {done}/{count} done ({requests} requests)",
    "log_google_stopped": "google stopped: {error}",
    "log_google_done": "google: finished with {requests} requests, {failures} failure(s)",
    "log_opus_answer_cut": "  ! {id}: the answer stopped at {tokens} tokens or is empty",
    # the play process (uetl-play.log, read back by the Overview log)
    "log_play_state_unreadable": "could not read active Play state {path}: {error}",
    "log_play_state_invalid": "ignoring invalid active Play state {path}",
    "log_play_state_not_removed": "could not remove stale active Play state {path}: {error}",
    "log_play_process_ended": "[play] the process that was started ended after {seconds}s; looking for {process}",
    "log_play_following": "[play] following {process} (pid {pid})",
    "log_play_process_lost": "[play] could not find the process {process} after the first one ended; stopping the bridge",
    "log_play_mod_updated": "[play] mod updated ({files})",
    "log_play_mod_edited": "[play] mod not updated: changed by hand ({files}); 'Reinstall' (or 'uetl.py install --mod-only') overwrites it",
    "log_play_mod_check_failed": "[warn] could not check/update the game's mod: {error}",
    "log_exe_missing": "[error] executable not found: {path}",
    "log_play_no_translator": "[warn] translator unavailable ({error}); only collecting texts this session",
    "log_play_other_bridge_keeps": "[play] another bridge already serves this game; it keeps going until the game closes",
    "log_play_bridge_crashed": "[bridge] crashed: {error}",
    "log_play_game": "[play] game: {game}",
    "log_play_other_bridge_open": "[play] another bridge already serves this game; only opening the game",
    "log_play_bridge_translating": "[play] bridge: translating",
    "log_play_bridge_collecting": "[play] bridge: only collecting",
    "log_play_bridge_collecting_no_ai": "[play] bridge: only collecting (--no-ai)",
    "log_play_already_open": "[play] the game is already open (pid {pid}); only starting the bridge",
    "log_play_open_failed": "[error] could not open the game: {error}",
    "log_play_recent_failed": "[warn] game opened, but could not update the recent profile: {error}",
    "log_play_register_failed": "[warn] could not register the active game for the UI: {error}",
    "log_play_update_failed": "[warn] could not update the active game for the UI: {error}",
    "log_play_opened": "[play] game opened. Close the game to stop the bridge.",
    "log_play_window_back": "[play] another window took the front while the game was opening; told the game it is active again, so its buttons take clicks",
    "log_play_stopping": "[play] stopping",
    "log_play_cleanup_failed": "[warn] could not clean up the active game state: {error}",
    "log_play_session_end": "[play] end of session: +{count} translated, {pending} pending, {total} in total",
    # the images (the Images tab, or the Overview log when the play process runs them)
    "log_images_overrides_ignored": "[images] overrides ignored: {error}",
    "log_images_overrides_not_object": "[images] overrides ignored: the file is not an object",
    "log_images_error": "[images] {error}",
    "log_images_ocr_unsupported": "[images] OCR for this source language is not supported yet",
    "log_images_ocr_missing": "[images] download the OCR models first",
    "log_images_translator_not_updated": "[images] could not update the translator ({error}); keeping the old one",
    "log_images_translator_updated": "[images] translator updated",
    "log_images_cache_updated": "[images] cache updated; the game applies it in a few seconds",
    "log_images_missing_packages": "[images] missing packages: {error}",
    "log_images_failed": "[images] failed: {error}",
    "log_images_worker_stopped": "[images] worker stopped",
    "log_images_optional_missing": "[images] optional packages missing: {error}",
    "log_images_start_failed": "[images] could not start: {error}",
    "log_images_worker_started": "[images] worker started ({source} -> {target}, {backend}/{model})",
    "log_images_worker_started_default": "[images] worker started ({source} -> {target}, {backend}/default)",
    "log_images_data_unreadable": "[images] cannot read {path}: {error}",
    "log_images_data_not_object": "[images] {path} must hold a JSON object",
    "log_images_data_key_not_object": "[images] {path}: '{key}' must be an object",
    "log_img_dump_missing": "[img] dump missing: {path}",
    "log_img_dump_unreadable": "[img] dump unreadable {path}: {error}",
    "log_img_redraw_data": "[img] redrawing without OCR (data changed): {ref}",
    "log_img_redraw_retranslate": "[img] redrawing without OCR (retranslate): {ref}",
    "log_img_redraw_retry": "[img] redrawing without OCR (retry): {ref}",
    "log_img_reusing": "[img] reusing {name}",
    "log_img_retry": "[img] translation retry without OCR: {ref}",
    "log_img_ocr": "[img] OCR {ref} ({width}x{height})",
    "log_img_ocr_deep": "[img] OCR deep {ref} ({width}x{height})",
    "log_img_failed": "[img] failed {ref}: {error}",
    "log_img_empty": "[img] render target empty: {ref}",
    "log_img_skipped": "[img] skipped ({reason}): {ref}",
    "log_img_skipped_no_text": "[img] skipped (no source text): {ref}",
    "log_img_skipped_blurry": "[img] skipped (blurry dump (mips not loaded)): {ref}",
    "log_img_skipped_unavailable": "[img] skipped (translator unavailable): {ref}",
    "log_img_skipped_no_translation": "[img] skipped (no translation): {ref}",
    "log_img_translated": "[img] translated: {ref} -> {output}",
    "log_img_translated_incomplete": "[img] translated: {ref} -> {output} (incomplete: another try later)",
    "log_img_cache": "[img] cache v{version}: {count} texture(s)",
    "log_img_downscale": "[img] OCR/render at {width}x{height} (original {original_width}x{original_height})",
    "log_img_tiled": "[img] tiled pass found {count} small text(s)",
    "log_img_shortened": "[img] {count} translation(s) shortened to fit",
    "log_img_kept_no_raqm": "[img] kept the original of {text}: this Pillow has no raqm for this script",
    "log_img_kept_no_font": "[img] kept the original of {text}: no system font has these letters",
    "log_ocr_loading": "[ocr] loading {mode} models (det={det}, rec={rec})",
    "log_ocr_ready": "[ocr] ready ({mode})",
    # the installer (Add game, the Overview, Tools); the CLI prints the same English
    "log_install_launcher": "[i] {launcher} looks like a launcher — using {exe}",
    "log_install_ue4ss_off": "[i] UE4SS stays turned off, as you left it ({file})",
    "log_install_kept_file": "[i] kept your {file}",
    "log_install_mods_added": "[ok] added the missing mods to {file}",
    "log_restore_no_backup": "[error] there is no backup of an older UE4SS in this game",
    "log_restore_game_open": "[error] the game is open: close it before putting the old UE4SS back",
    "log_restore_backup_unreadable": "[error] the backup {backup} cannot be read: {error}",
    "log_restore_failed": "[error] the old UE4SS was not put back: {error}",
    "log_restore_done": "[ok] the old UE4SS ({version}) is back in {folder}",
    "log_uninstall_link": "[ok] removed mod link: {path}",
    "log_uninstall_folder": "[ok] removed mod folder: {path}",
    "log_uninstall_mods_txt": "[ok] removed uetl_translator from: {path}",
    "log_uninstall_absent": "[i] uetl_translator was already absent",
    "log_install_engine_from_profile": "[i] engine version {profile} comes from the game's profile; the .exe says {exe}. If the game was updated, change \"engine\" in uetl.config.json",
    "log_install_work_dir": "[i] UE4SS working directory: {path}",
    "log_install_dest": "[i] mod destination: {path}",
    "log_install_stray_moved": "[ok] moved {files} from the copy in the wrong place to {dest}",
    "log_install_stray_removed": "[ok] removed the copy in the wrong place: {path}",
    "log_install_kept": "[ok] kept: {files}",
    "log_install_mod_done": "[ok] mod installed at {path}",
    "log_install_mod_done_off": "[ok] mod installed at {path} (still turned off, as you left it)",
    "log_install_settings_changed": "[ok] {file}: {changes}",
    "log_install_settings_ok": "[ok] {file}: already correct",
    "log_install_settings_missing": "[!] {file} not found at {path}",
    "log_install_mods_txt_added": "[ok] uetl_translator added to mods.txt",
    "log_install_mods_txt_had": "[ok] mods.txt already had uetl_translator",
    "log_install_next_step": "Next step (game open): python uetl.py bridge --mod-dir \"{dest}\"",
    "log_install_game": "[i] game: {path}",
    "log_install_engine": "[i] engine detected: {version}",
    "log_install_engine_unknown": "[!] engine version not detected",
    "log_install_foreign_ue4ss": "[!] this game has a UE4SS that UETranslator did not install ({version}); UETranslator uses {pinned}",
    "log_install_ue4ss_conflict": "[!] different UE4SS versions can conflict: a mod made for one may not work with the other",
    "log_install_swap_hint": "[i] to swap it for UETranslator's version (the old files are copied to a backup first): python uetl.py install --replace-ue4ss",
    "log_install_mod_only": "[i] installing only the mod (UE4SS is left as it is)",
    "log_install_old_ue4ss": "[error] this UE4SS ({version}) is from before v4: its mods are in {path}, and a UE4SS v4 would not load them. UETranslator does not swap it",
    "log_install_swapping": "[i] swapping the UE4SS UETranslator did not install ({version}); the old files are copied first",
    "log_install_looking_up": "[i] looking up the latest UE4SS release...",
    "log_install_ue4ss_present": "[i] UE4SS {version} (installed by UETranslator) is already in this game: installing only the mod (no download)",
    "log_install_ue4ss_upgrade": "[i] UE4SS {version} was installed by UETranslator; UETranslator now uses {wanted}: reinstalling it",
    "log_install_game_open": "[error] the game is open: close it before installing UE4SS",
    "log_install_ue4ss_failed": "[error] UE4SS was not installed: {error}",
    "log_install_ue4ss_asset": "[i] UE4SS {version} -> {name} ({size} MB)",
    "log_install_downloading": "[i] downloading...",
    "log_install_backup_done": "[ok] the old UE4SS files are in {folder}",
    "log_install_ue4ss_done": "[ok] UE4SS {version} extracted to {folder}",
    "log_install_restore_hint": "[i] to put the old UE4SS back: python uetl.py ue4ss restore",
    # the image worker of the window and the OCR models; the UI opened by uetl play
    "log_images_play_took_over": "[images] the play process of this game runs the image worker now; this one stops",
    "log_images_retranslating": "[images] re-translating cached images with {backend}/{model}",
    "log_images_retranslating_default": "[images] re-translating cached images with {backend}/default",
    "log_images_retranslated": "[images] re-translation done; apply requested",
    "log_images_retranslate_failed": "[images] re-translation failed: {error}",
    "log_images_model_downloaded": "[images] downloaded {file}",
    "log_images_models_ready": "[images] OCR models ready",
    "log_images_models_failed": "[images] model download failed: {error}",
    "log_images_models_downloading": "[images] downloading {count} OCR model(s), {size} MB",
    "log_play_ui_was_open": "[play] the UI was already open",
    "log_play_ui_failed": "[warn] could not open the UI: {error}",
    "log_play_ui_opened": "[play] UI opened",
    # a setting out of range (printed by the play process)
    "log_config_out_of_range": "[config] api.{key} = {value} is not between {low} and {high}; using {default}",
}


def _json_param(value):
    """A parameter as it crosses to the screen: numbers and text as they are, anything else (an
    exception, a path object, another :class:`Message`) as its plain text."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


class Message(str):
    """The English text of a message that also knows its code and parameters."""

    code: str
    params: dict

    def __new__(cls, code: str, params: dict | None = None):
        # Fase 8: plain values only, so an answer or a log entry always goes through json.dumps
        # (an exception given as {error} used to stay an exception object here).
        params = {key: _json_param(value) for key, value in (params or {}).items()}
        self = super().__new__(cls, MESSAGES[code].format(**params))
        self.code = code
        self.params = params
        return self


def msg(code: str, **params) -> Message:
    """The message ``code`` with its ``{placeholders}`` filled from ``params``."""
    return Message(code, params)


def error_of(exc: BaseException):
    """What to show for an exception: the :class:`Message` it was raised with (its code goes along),
    else its text, else the name of its type (never an empty toast)."""
    if len(exc.args) == 1 and isinstance(exc.args[0], Message):
        return exc.args[0]
    return str(exc) or type(exc).__name__


def _plain(value):
    return str(value) if isinstance(value, Message) else value


def with_codes(result):
    """Add ``<key>_code``/``<key>_params`` next to every ``error``/``warning`` that is a :class:`Message`.

    Returns a new dict of plain strings (a ``Message`` does not need to cross the JSON boundary), and
    does the same one level down for the dicts of a ``items`` list (the installation check).
    """
    if not isinstance(result, dict):
        return result
    out = dict(result)
    for key in ("error", "warning", "label", "detail"):
        value = out.get(key)
        if isinstance(value, Message):
            out[key + "_code"] = value.code
            if value.params:
                out[key + "_params"] = value.params
            out[key] = str(value)
    items = out.get("items")
    if isinstance(items, list):
        out["items"] = [with_codes(item) for item in items]
    return out


# ---------------------------------------------------------------- log lines (Fase 8)
# A log line is a Message too (codes ``log_*``): the files keep the English text, the three log
# boxes of the screen show it in the window's language. An entry is what the screen gets per line.

def log_entry(message, time: str = "", tag: str = "") -> dict:
    """``{time, code, params, text, tag}`` for one log line; ``code`` is empty for plain text.

    ``tag`` (``[ollama]``...) goes in front of a message that is not a log line of its own (a
    warning of the Api, logged as it is); ``text`` already has it.
    """
    text = str(message)
    if tag:
        text = f"{tag} {text}"
    if isinstance(message, Message):
        return {"time": time, "code": message.code, "params": dict(message.params), "text": text, "tag": tag}
    return {"time": time, "code": "", "params": {}, "text": text, "tag": tag}


_PARSERS: list | None = None
_PARSED: dict[str, dict] = {}

# The parameters of the log lines that are always a number: read back from a file, they only take digits,
# so a path with " (" before "({count} entries)" is not cut there.
_NUMBERS = frozenset({
    "attempt", "attempts", "count", "distinct", "done", "expected", "failures", "height", "limit", "load",
    "original_height", "original_width", "pending", "pid", "queue", "ready", "requests", "seconds", "size",
    "tokens", "total", "width", "workers",
})


def _log_parsers() -> list:
    """The ``log_*`` templates as anchored patterns, the most literal first (``{name}`` = any text,
    or a number for the names of ``_NUMBERS``)."""
    global _PARSERS
    if _PARSERS is None:
        import re  # noqa: PLC0415

        parsers = []
        for code, template in MESSAGES.items():
            if not code.startswith("log_"):
                continue
            pattern, seen = [], set()
            for literal, name, _spec, _conv in _FORMATTER.parse(template):
                pattern.append(re.escape(literal))
                if name is None:
                    continue
                value = r"-?\d+(?:\.\d+)?(?:e[-+]?\d+)?" if name in _NUMBERS else ".*?"
                pattern.append(f"(?P={name})" if name in seen else f"(?P<{name}>{value})")
                seen.add(name)
            prefix = template.split("{", 1)[0]
            literal_size = len(re.sub(r"\{\w+\}", "", template))
            parsers.append((literal_size, prefix, code, re.compile("".join(pattern) + r"\Z", re.S)))
        parsers.sort(key=lambda item: -item[0])
        _PARSERS = parsers
    return _PARSERS


def parse_log(line: str) -> dict:
    """The entry of a line read back from a log file (the play process writes English text only).

    A line made from a ``log_*`` template comes back with its code and parameters; any other line
    (a traceback, a line of an older uetl, text from outside) stays plain text.
    """
    found = _PARSED.get(line)
    if found is not None:
        return dict(found)
    entry = log_entry(line)
    for _size, prefix, code, pattern in _log_parsers():
        if not line.startswith(prefix):
            continue
        match = pattern.match(line)
        if match:
            entry = {"time": "", "code": code, "params": match.groupdict(), "text": line, "tag": ""}
            break
    if len(_PARSED) > 4000:
        _PARSED.clear()
    _PARSED[line] = entry
    return dict(entry)
