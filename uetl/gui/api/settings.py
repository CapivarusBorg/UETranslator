"""Translator settings and external links."""
from __future__ import annotations

from ... import config, profiles
from ...languages import LANGUAGES, UI_LANGUAGES
from ...defaults import SETTING_RANGES, UI_MODES, setting_number
from ...messages import msg
from .core import api_method
from ... import model_catalog
from ...model_catalog import SUGGESTED_MODELS, gb as _gb


class SettingsMixin:

    # ---------------------------------------------------------------- AI
    @api_method
    def get_settings(self, slug: str | None = None) -> dict:
        cfg = self._cfg()
        opts = self._translate_options(cfg, slug)
        try:
            opts["style_game"] = config.active(cfg, slug)[0]
        except config.UnknownGameError:
            opts["style_game"] = ""
        opts["ok"] = True
        opts["suggested"] = SUGGESTED_MODELS
        opts["suggested_tiers"] = [
            {
                **{k: v for k, v in tier.items() if k != "gguf"},
                "size_gb": _gb(tier["size_bytes"]),
            }
            for tier in model_catalog.MODEL_TIERS
        ]
        opts["languages"] = LANGUAGES
        opts["experimental_languages"] = bool(cfg.get("experimental_languages"))
        # Easy mode 7.1: how much of the window shows. ui_mode_saved is false only for a config
        # from before the modes (no key): the window then says once that it opens in Simple.
        opts["ui_mode"] = config.ui_mode(cfg)
        opts["ui_mode_saved"] = "ui_mode" in cfg
        # W22: the limits of the number boxes are the ones set_settings checks (C14)
        opts["ranges"] = {key: {"low": low, "high": high, "integer": kind is int}
                          for key, (low, high, kind) in SETTING_RANGES.items()}
        return opts

    @api_method
    def set_settings(self, data: dict) -> dict:
            # Validate first: nothing is saved when any value is refused.
        if "backend" in data and data["backend"] not in {"ollama", "opus_mt", "google"}:
            return {"ok": False, "error": f"unknown translation backend: {data['backend']}"}
        if "split_lines" in data and data["split_lines"] not in profiles.SPLIT_LINES_CHOICES:
            return {"ok": False, "error": f"invalid split_lines: {data['split_lines']}"}
        if "ui_lang" in data and data["ui_lang"] not in UI_LANGUAGES:
            return {"ok": False, "error": f"unsupported interface language: {data['ui_lang']}"}
        if "ui_mode" in data and data["ui_mode"] not in UI_MODES:
            return {"ok": False, "error": f"unknown interface mode: {data['ui_mode']}"}
        if "experimental_languages" in data and not isinstance(data["experimental_languages"], bool):
            return {"ok": False, "error": "experimental_languages must be true or false"}
        # C14: the same ranges as translate_options, checked before anything is saved.
        numbers: dict = {}
        for key, (low, high, _kind) in SETTING_RANGES.items():
            if key in data:
                value = setting_number(key, data[key])
                if value is None:
                    return {"ok": False, "error": msg("setting_out_of_range", key=key, low=low, high=high)}
                numbers[key] = value
        for key in ("url", "model", "keep_alive", "style"):
            if key in data and not isinstance(data[key], str):
                return {"ok": False, "error": f"{key} must be text"}
        if "glossary" in data and data["glossary"] is not None and not (
                isinstance(data["glossary"], dict)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in data["glossary"].items())):
            return {"ok": False, "error": "glossary must map text to text"}

        with config.edit(self.config_path) as cfg:
            api = cfg.setdefault("api", {})
            previous = {
                "backend": api.get("backend") or "ollama",
                "url": api.get("url") or "",
                "model": api.get("model") or "",
            }
            tr = cfg.setdefault("translation", {})
            if "backend" in data:
                api["backend"] = data["backend"]
            for key in ("url", "model", "keep_alive"):
                if key in data:
                    api[key] = data[key]
            if "split_lines" in data:
                api["split_lines"] = data["split_lines"]
            api.update(numbers)
            if "style" in data:
                # The style belongs to one game; without any game it stays global. An explicit
                # slug that does not exist raises UnknownGameError: config.edit then saves
                # nothing, so the call is refused whole (no global style, no half-applied keys).
                _s, game = config.active(cfg, data.get("slug") or None)
                if game:
                    game["style"] = data["style"]
                else:
                    tr["style"] = data["style"]
            if "glossary" in data:
                tr["glossary"] = data["glossary"] or {}
            if "ui_lang" in data:
                cfg["ui_lang"] = data["ui_lang"]
            if "ui_mode" in data:
                cfg["ui_mode"] = data["ui_mode"]
            if "experimental_languages" in data:
                # Only what the pickers offer: a game already set to one of them keeps it when they go off.
                cfg["experimental_languages"] = data["experimental_languages"]

        old_backend = previous["backend"]
        old_url = previous["url"]
        old_model = previous["model"]
        new_backend = api.get("backend") or "ollama"
        new_url = api.get("url") or ""
        new_model = api.get("model") or ""
        changed = (
            old_backend != new_backend
            or self._ollama_endpoint_key(old_url) != self._ollama_endpoint_key(new_url)
            or self._ollama_model_key(old_model) != self._ollama_model_key(new_model)
        )
        unload_state = "unchanged"
        warning = ""
        if old_backend == "ollama" and old_model and changed:
            if self._is_native_ollama_url(old_url):
                with self._ollama_model_lock:
                    old_key = (self._ollama_endpoint_key(old_url), self._ollama_model_key(old_model))
                    if not any(
                        (self._ollama_endpoint_key(url), self._ollama_model_key(model)) == old_key
                        for url, model in self._pending_ollama_unloads
                    ):
                        self._pending_ollama_unloads.append((old_url, old_model))
                result = self._flush_pending_ollama_unloads()  # outside the lock (AP12)
                with self._ollama_model_lock:
                    # AP11: deferred here (a game open by the shortcut): the timer asks again later;
                    # a translation running now arms it when it ends
                    if not self._active_ollama_calls:
                        self._schedule_unload_retry_locked()
                unload_state = result["state"]
                warning = result["warning"]
            else:
                unload_state = "unsupported"
                warning = msg("unload_unsupported")
        return {"ok": True, "unload_state": unload_state, "warning": warning}

    OPEN_URLS = ("https://ollama.com/download",)

    @api_method
    def open_url(self, url: str) -> dict:
        """Open one of the known help pages in the browser."""
        if url not in self.OPEN_URLS:
            return {"ok": False, "error": "unknown address"}
        import webbrowser  # noqa: PLC0415

        webbrowser.open(url)
        return {"ok": True}
