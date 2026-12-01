"""The image loop of one game, the same for ``play`` and for the UI (AP22).

``cli.play_images`` (the ``play`` thread) and ``Api._images_worker_target`` (the UI's
``uetl-images-<slug>`` job) were almost the same function and had already started to diverge.
:func:`run` is the common body: it reads the profile, builds the image translator and runs
:func:`image_translate.watch` with what changes when the config changes (translator, languages).
"""
from __future__ import annotations

from typing import Callable

from . import config, profiles
from .messages import msg


def run(
    config_path: str,
    slug: str,
    mod_dir: str,
    store_path: str,
    stop,
    *,
    log: Callable[[str], None],
    poll: float | None = None,
    on_cycle: Callable[[str], None] | None = None,
    translator_log: Callable[[str], None] | None = None,
) -> str:
    """Run the image loop of ``slug`` until ``stop``; returns what :func:`image_translate.watch` returned.

    ``"missing"`` when the optional OCR packages cannot be imported and ``"failed"`` when the
    profile or the translator cannot be set up (both are logged). ``translator_log`` is where the
    translator writes (the interface's main log); ``log`` gets the loop's own lines.
    """
    try:
        from . import image_translate, ocr_models  # noqa: PLC0415 - heavy, and optional
    except Exception as exc:  # noqa: BLE001 - numpy/PIL/... missing or broken
        log(msg("log_images_optional_missing", error=exc))
        return "missing"
    translator_log = translator_log or log

    def signature(current: dict):
        return profiles.translator_signature(current, config.active(current, slug)[1], images=True)

    watch_config = config.ConfigWatch(config_path, signature)  # before the config is read and the translator built
    try:
        cfg = config.load(config_path)
        _slug, game = config.active(cfg, slug)
        source_lang, target_lang = profiles.languages(game)
        translator = profiles.make_translator(cfg, game, images=True, log=translator_log)
        image_opts = profiles.image_options(cfg, game)
    except Exception as exc:  # noqa: BLE001 - a bad setting must not stop the game
        log(msg("log_images_start_failed", error=exc))
        return "failed"

    def make_new():
        fresh = config.load(config_path)
        return profiles.make_translator(fresh, config.active(fresh, slug)[1], images=True, log=translator_log)

    current_source = [source_lang]  # the models to wait for follow the source language

    def new_languages():
        pair = profiles.languages(config.active(config.load(config_path), slug)[1])
        current_source[0] = pair[0]
        return pair

    def ready() -> str:
        if not ocr_models.supports_language(current_source[0]):
            return msg("log_images_ocr_unsupported")
        if not ocr_models.models_ready(current_source[0]):
            return msg("log_images_ocr_missing")
        return ""

    if image_opts.get("model"):
        log(msg("log_images_worker_started", source=source_lang, target=target_lang,
                backend=image_opts.get("backend"), model=image_opts.get("model")))
    else:
        log(msg("log_images_worker_started_default", source=source_lang, target=target_lang,
                backend=image_opts.get("backend")))
    extra: dict = {}
    if poll is not None:
        extra["poll"] = poll
    if on_cycle is not None:  # IM5: the play loop has none, the mod runs the scan batches by itself
        extra["on_cycle"] = on_cycle
    return image_translate.watch(
        mod_dir, store_path, translator, source_lang, target_lang, stop,
        log=log, overrides=None,  # images/overrides.json is read at every pass (IM20)
        make_translator=make_new,
        config_changed=watch_config.changed,
        ready=ready,
        languages=new_languages,
        image_data=lambda: profiles.image_data(game, log=log),
        **extra,
    )
