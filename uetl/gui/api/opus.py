"""The offline Opus-MT model: state, download and cancellation."""
from __future__ import annotations

import threading
from ... import config, opus_model
from ...languages import language_name
from ...messages import msg
from .core import api_method


class OpusMixin:

    def _opus_model_dir(self, source_lang: str = "ja", target_lang: str = "en") -> str:
        return opus_model.model_dir(source_lang, target_lang)

    def _opus_download_state(self, spec: opus_model.ModelSpec, installed: bool) -> dict:
        files = opus_model._files_for(spec)
        with self._lock:
            download = dict(self._opus_download)
        active = self._opus_job.running

        if download.get("model_id") == spec.model_id:
            if installed and download["status"] in {"not_installed", "failed", "cancelled"}:
                download["status"] = "installed"
            elif not installed and download["status"] == "installed":
                download["status"] = "not_installed"
            return download

        if active:
            active_source = download.get("source_lang") or "ja"
            active_target = download.get("target_lang") or "en"
            active_pair = f"{language_name(active_source)} -> {language_name(active_target)}"
            download.update(
                {
                    "status": "busy",
                    "error": msg("opus_busy", pair=active_pair),
                }
            )
            return download

        return {
            "status": "installed" if installed else "not_installed",
            "model_id": spec.model_id,
            "source_lang": spec.source_lang,
            "target_lang": spec.target_lang,
            "downloaded_bytes": spec.size_bytes if installed else 0,
            "total_bytes": spec.size_bytes,
            "progress": 100 if installed else 0,
            "file": "",
            "file_index": len(files) if installed else 0,
            "file_count": len(files),
            "error": "",
        }

    @api_method
    def opus_model_status(self, slug: str | None = None) -> dict:
        cfg = self._cfg()
        real_slug, game = config.active(cfg, slug)
        source_lang = game.get("source_lang") or "ja"
        target_lang = game.get("lang") or "en"
        spec = opus_model.get_model_spec(source_lang, target_lang)
        directory = self._opus_model_dir(source_lang, target_lang)
        installed = opus_model.is_model_installed(directory, source_lang, target_lang)
        download = self._opus_download_state(spec, installed)
        return {
            "ok": True,
            **download,
            "model": spec.model_id,
            "model_id": spec.model_id,
            "model_dir": directory,
            "installed": installed,
            "size_bytes": spec.size_bytes,
            "source_lang": source_lang,
            "target_lang": target_lang,
            "license": spec.license,
            "model_card_url": spec.model_card_url,
            "slug": real_slug,
        }

    @api_method
    def opus_download_model(self, slug: str | None = None) -> dict:
        cfg = self._cfg()
        _real_slug, game = config.active(cfg, slug)
        source_lang = game.get("source_lang") or "ja"
        target_lang = game.get("lang") or "en"
        spec = opus_model.get_model_spec(source_lang, target_lang)
        directory = self._opus_model_dir(source_lang, target_lang)
        if opus_model.is_model_installed(directory, source_lang, target_lang):
            with self._lock:
                active = self._opus_job.running
                if not active or self._opus_download.get("model_id") == spec.model_id:
                    self._opus_download.update(
                        {
                            "status": "installed",
                            "model_id": spec.model_id,
                            "source_lang": spec.source_lang,
                            "target_lang": spec.target_lang,
                            "downloaded_bytes": spec.size_bytes,
                            "total_bytes": spec.size_bytes,
                            "progress": 100,
                            "file": "",
                            "file_index": len(opus_model._files_for(spec)),
                            "file_count": len(opus_model._files_for(spec)),
                            "error": "",
                        }
                    )
            return {"ok": True, "already": True}

        with self._lock:
            if self._opus_job.running:
                active_source = self._opus_download.get("source_lang") or "ja"
                active_target = self._opus_download.get("target_lang") or "en"
                return {
                    "ok": False,
                    "error": msg("opus_running_other", pair=f"{language_name(active_source)} -> {language_name(active_target)}"),
                }

            files = opus_model._files_for(spec)
            self._opus_download = {
                "status": "downloading",
                "model_id": spec.model_id,
                "source_lang": spec.source_lang,
                "target_lang": spec.target_lang,
                "downloaded_bytes": 0,
                "total_bytes": spec.size_bytes,
                "progress": 0,
                "file": "",
                "file_index": 0,
                "file_count": len(files),
                "error": "",
            }
            if self._opus_job.start(self._download_opus_model, directory, source_lang, target_lang):
                return {"ok": False, "error": msg("opus_stopping")}
        self._log(msg("log_opus_started", source=source_lang, target=target_lang))
        return {"ok": True, "started": True}

    def _download_opus_model(self, cancel: threading.Event, directory: str, source_lang: str, target_lang: str) -> None:
        try:
            spec = opus_model.get_model_spec(source_lang, target_lang)
            files = opus_model._files_for(spec)
            opus_model.download_model(
                directory,
                progress=self._opus_download_progress,
                cancel_event=cancel,
                source_lang=source_lang,
                target_lang=target_lang,
            )
        except opus_model.ModelDownloadCancelled:
            with self._lock:
                self._opus_download.update({"status": "cancelled", "error": ""})
            self._log(msg("log_opus_cancelled"))
        except Exception as exc:  # noqa: BLE001
            with self._lock:
                self._opus_download.update({"status": "failed", "error": str(exc)})
            self._log(msg("log_opus_failed", error=exc))
        else:
            with self._lock:
                self._opus_download.update(
                    {
                        "status": "installed",
                        "downloaded_bytes": spec.size_bytes,
                        "total_bytes": spec.size_bytes,
                        "progress": 100,
                        "file": "",
                        "file_index": len(files),
                        "file_count": len(files),
                        "error": "",
                    }
                )
            self._log(msg("log_opus_done"))

    def _opus_download_progress(
        self, filename: str, downloaded: int, total: int, file_index: int, file_count: int
    ) -> None:
        with self._lock:
            self._opus_download.update(
                {
                    "status": "downloading",
                    "downloaded_bytes": downloaded,
                    "total_bytes": total,
                    "progress": round(downloaded * 100 / total) if total else 0,
                    "file": filename,
                    "file_index": file_index,
                    "file_count": file_count,
                }
            )

    @api_method
    def opus_cancel_download(self) -> dict:
        with self._lock:
            if not self._opus_job.running:
                return {"ok": False, "error": msg("opus_none_running")}
            self._opus_job.stop()
            self._opus_download["status"] = "cancelling"
        return {"ok": True}
