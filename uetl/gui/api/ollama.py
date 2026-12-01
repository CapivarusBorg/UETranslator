"""The Ollama server: state, start/stop, models, download, VRAM and whether the model fits."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from ... import paths, play_state, profiles
from ...ai import ollama_base
from ...messages import msg
from .core import _hidden, api_method
from ... import model_catalog
from ...model_catalog import gb as _gb, FIT_FITS, FIT_TRY, FIT_CLOSED_ONLY, FIT_NO, FIT_UNKNOWN, mib_to_gib as _mib_to_gib, GEMMA4_TEMPLATE, GEMMA4_STOPS
from ... import ollama_admin


class OllamaMixin:

    # AP1: after a local server was found off, calls in the next seconds answer "refused" at once
    # (home_state and the other polls ask several times a second when the app opens).
    OLLAMA_OFF_MEMORY = 3.0

    def _forget_ollama_off(self) -> None:
        with self._lock:
            self._ollama_off.clear()

    def _ollama(self, url: str, path: str, payload: dict | None = None, timeout: float = 6):
        base = ollama_base(url)
        candidates = [base]
        if "://127.0.0.1" in base:
            candidates.append(base.replace("://127.0.0.1", "://localhost"))
        elif "://localhost" in base:
            candidates.append(base.replace("://localhost", "://127.0.0.1"))
        if ollama_admin.is_local_url(base):
            # AP1: a closed local port is found in a fraction of a second instead of the 2 s Windows
            # takes to refuse each address; the request then goes once, to the address that answered.
            key = self._ollama_endpoint_key(base)
            now = time.monotonic()
            with self._lock:
                off_until = self._ollama_off.get(key, 0.0)
            if off_until > now:
                raise RuntimeError(ollama_admin.REFUSED_TEXT.format(base=base))
            tried: set = set()
            found = ""
            for cand in candidates:
                ip = ollama_admin.listening_address(cand, tried=tried)
                if ip:
                    found = ollama_admin.with_host(cand, ip) if "://localhost" in cand else cand
                    break
            if not found:
                with self._lock:
                    self._ollama_off[key] = time.monotonic() + self.OLLAMA_OFF_MEMORY
                raise RuntimeError(ollama_admin.REFUSED_TEXT.format(base=base))
            with self._lock:
                self._ollama_off.pop(key, None)
            candidates = [found]
        last: Exception | None = None
        for cand in candidates:
            target = cand.rstrip("/") + path
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            req = urllib.request.Request(
                target, data=data, headers={"Content-Type": "application/json"},
                method="POST" if data else "GET",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as exc:
                last = exc
        raise RuntimeError(str(last) if last else "no response")

    _is_native_ollama_url = staticmethod(ollama_admin.is_native_url)

    _ollama_endpoint_key = staticmethod(ollama_admin.endpoint_key)

    _ollama_model_key = staticmethod(ollama_admin.model_key)

    UNLOAD_RETRY_SECONDS = 30.0

    # AP12: an unload that keeps failing (the server answers, but not to the unload) is given up after
    # this many tries instead of being asked again every UNLOAD_RETRY_SECONDS for as long as the app runs.
    UNLOAD_MAX_FAILURES = 10

    def _flush_pending_ollama_unloads(self) -> dict:
        """Unload the models that were left loaded. Called WITHOUT ``_ollama_model_lock`` (AP12).

        The lock is taken only to read and change the pending list: the config read, the process
        scan and the requests to Ollama (up to seconds each) run outside it, so ``set_settings``
        and the next batch of the bridge do not wait for them.

        Each warning is logged once while the unload stays pending (a game left open, a failing
        unload): not at the start and the end of every use of the translator, not by every retry
        of the timer. The answer's ``warning`` always carries it, and ``logged`` says that this
        call took care of the log line (the 'active translation' warning is left to the caller).
        """
        result = self._flush_pending_ollama_unloads_once()
        with self._ollama_model_lock:
            if not self._pending_ollama_unloads:
                self._unload_warned.clear()  # settled: a later situation warns again
        return result

    def _drop_pending_unload(self, item: tuple[str, str]) -> None:
        with self._ollama_model_lock:
            if item in self._pending_ollama_unloads:
                self._pending_ollama_unloads.remove(item)
            self._unload_failures.pop(item, None)

    def _flush_pending_ollama_unloads_once(self) -> dict:
        """One pass over the pending unloads (see ``_flush_pending_ollama_unloads``)."""
        def warn(warning: str) -> None:
            with self._ollama_model_lock:
                if warning in self._unload_warned:
                    return
                if len(self._unload_warned) > 20:
                    self._unload_warned.clear()
                self._unload_warned.add(warning)
            self._log(warning, tag="[ollama]")

        with self._ollama_model_lock:
            if self._active_ollama_calls:
                return {
                    "state": "pending",
                    "unloaded": [],
                    "warning": msg("unload_pending"),
                }
            if not self._pending_ollama_unloads:
                return {"state": "unchanged", "unloaded": [], "warning": ""}
        try:
            cfg = self._cfg()
        except Exception as exc:  # noqa: BLE001
            warning = msg("unload_no_settings", error=exc)
            warn(warning)
            return {"state": "pending", "unloaded": [], "warning": warning, "logged": True}

        api = cfg.get("api") or {}
        current_backend = api.get("backend") or "ollama"
        current_url = api.get("url") or ""
        current_model = api.get("model") or ""
        kept_current = False
        with self._ollama_model_lock:
            for item in list(self._pending_ollama_unloads):
                url, model = item
                if (
                    current_backend == "ollama"
                    and self._is_native_ollama_url(current_url)
                    and self._ollama_endpoint_key(url) == self._ollama_endpoint_key(current_url)
                    and self._ollama_model_key(model) == self._ollama_model_key(current_model)
                ):
                    self._pending_ollama_unloads.remove(item)
                    self._unload_failures.pop(item, None)
                    kept_current = True
                    self._log(msg("log_ollama_kept", model=model))
            pending = list(self._pending_ollama_unloads)
        if not pending:
            return {
                "state": "kept" if kept_current else "unchanged",
                "unloaded": [],
                "warning": "",
            }

        process_names: set[str] = set()
        for game in (cfg.get("games") or {}).values():
            process_names |= profiles.process_names(game)
        if process_names:
            try:
                running = any(
                    (proc.name or "").casefold() in process_names
                    for proc in self._list_processes()
                )
            except Exception as exc:  # noqa: BLE001
                warning = msg("unload_game_unknown", error=exc)
                warn(warning)
                return {"state": "pending", "unloaded": [], "warning": warning, "logged": True}
            if running:
                warning = msg("unload_after_game")
                warn(warning)
                return {"state": "pending", "unloaded": [], "warning": warning, "logged": True}

        unloaded = []
        not_loaded = False
        warnings = []
        for url, model in pending:
            try:
                status = self._ollama(url, "/api/ps", timeout=3)
                models = status.get("models") if isinstance(status, dict) else None
                if not isinstance(models, list):
                    raise RuntimeError("Ollama /api/ps response did not contain a models list")
                loaded = any(
                    self._ollama_model_key(item.get("name") or item.get("model") or "")
                    == self._ollama_model_key(model)
                    for item in models
                    if isinstance(item, dict)
                )
                if not loaded:
                    self._drop_pending_unload((url, model))
                    not_loaded = True
                    self._log(msg("log_ollama_not_loaded", model=model))
                    continue
                result = self._ollama(
                    url,
                    "/api/generate",
                    {"model": model, "keep_alive": 0},
                    timeout=6,
                )
                if not isinstance(result, dict) or result.get("error"):
                    detail = result.get("error") if isinstance(result, dict) else "invalid response"
                    raise RuntimeError(str(detail))
                self._drop_pending_unload((url, model))
                unloaded.append(model)
                self._log(msg("log_ollama_unloaded", model=model))
            except Exception as exc:  # noqa: BLE001
                if self._ollama_down(exc):
                    # Server is gone: nothing is loaded there, nothing to free.
                    self._drop_pending_unload((url, model))
                    not_loaded = True
                    self._log(msg("log_ollama_down_no_unload", model=model))
                    continue
                with self._ollama_model_lock:
                    failures = self._unload_failures.get((url, model), 0) + 1
                    self._unload_failures[(url, model)] = failures
                if failures >= self.UNLOAD_MAX_FAILURES:
                    self._drop_pending_unload((url, model))
                    self._log(msg("log_ollama_unload_gave_up", model=model, count=failures, error=exc))
                    continue
                warning = msg("unload_failed", model=model, error=exc)
                warnings.append(warning)
                warn(warning)

        with self._ollama_model_lock:
            left = bool(self._pending_ollama_unloads)
        state = "pending" if left else (
            "unloaded" if unloaded else "not_loaded" if not_loaded else "kept"
        )
        return {"state": state, "unloaded": unloaded, "warning": "; ".join(warnings), "logged": bool(warnings)}

    def _schedule_unload_retry_locked(self) -> None:
        """Ask again for the deferred unloads in ``UNLOAD_RETRY_SECONDS`` (caller holds ``_ollama_model_lock``).

        Nothing else would: a model left loaded because the game was open stays loaded
        until the next translation or settings change. A new timer replaces the previous one.
        """
        if not self._pending_ollama_unloads:
            return
        if self._unload_timer is not None:
            self._unload_timer.cancel()
        self._unload_generation += 1
        timer = threading.Timer(self.UNLOAD_RETRY_SECONDS, self._retry_pending_unloads,
                                args=(self._unload_generation,))
        timer.daemon = True
        self._unload_timer = timer
        timer.start()

    def _retry_pending_unloads(self, generation: int) -> None:
        """The timer callback. It keeps going every ``UNLOAD_RETRY_SECONDS`` until nothing is pending."""
        try:
            with self._ollama_model_lock:
                if generation != self._unload_generation:
                    return  # it waited for the lock while a newer timer was armed: that one owns the retry
                self._unload_timer = None
            self._flush_pending_ollama_unloads()  # logs its own warnings, once; outside the lock (AP12)
            with self._ollama_model_lock:
                # a translation in progress arms it again when it ends; a timer armed meanwhile owns the retry
                if not self._active_ollama_calls and generation == self._unload_generation:
                    self._schedule_unload_retry_locked()
        except Exception as exc:  # noqa: BLE001 - a timer thread must not die silently
            self._log(msg("log_ollama_unload_retry_failed", error=exc))

    @contextlib.contextmanager
    def _using_translator(self, translator):
        """Count a translator that holds an Ollama model in VRAM, so unloads wait for it."""
        url = getattr(translator, "url", "") or ""
        model = getattr(translator, "model", "") or ""
        if (not getattr(translator, "uses_ollama", False) or not model or not url
                or not self._is_native_ollama_url(url)):
            yield
            return

        result = self._flush_pending_ollama_unloads()  # before the model is used: frees its VRAM first
        if result["warning"] and not result.get("logged"):  # only the 'active translation' one
            self._log(result["warning"], tag="[ollama]")
        with self._ollama_model_lock:
            self._active_ollama_calls += 1
        try:
            yield
        finally:
            with self._ollama_model_lock:
                self._active_ollama_calls -= 1
                idle = self._active_ollama_calls == 0
            if idle:
                result = self._flush_pending_ollama_unloads()
                if result["warning"] and not result.get("logged"):
                    self._log(result["warning"], tag="[ollama]")
                with self._ollama_model_lock:
                    if not self._active_ollama_calls:
                        self._schedule_unload_retry_locked()  # does nothing when nothing is pending

    def _translator_problem(self, translator) -> str:
        """Why a translator that talks to Ollama cannot work right now ('' when it is ready).

        Only the native Ollama endpoint is checked, with the same test as ``_using_translator``:
        Opus-MT, Google and OpenAI-compatible servers have nothing to ask here. "Retranslate
        everything" calls this first, so a dead server or a missing model is an answer at once
        instead of a job that finds nothing to do.
        """
        url = getattr(translator, "url", "") or ""
        if not getattr(translator, "uses_ollama", False) or not url or not self._is_native_ollama_url(url):
            return ""
        status = self.ollama_status(url)
        if not status.get("ok", True):
            return str(status.get("error") or "could not read the Ollama status")
        if not status.get("running"):
            detail = f" ({status['error']})" if status.get("error") else ""
            return msg("translator_ollama_down", detail=detail)
        model = (getattr(translator, "model", "") or "").strip()
        if not model:
            return msg("translator_no_model")
        listing = self.list_models(url)
        if not listing.get("ok"):
            return str(listing.get("error") or "could not list the Ollama models")
        wanted = self._ollama_model_key(model)
        installed = listing.get("models") or []
        if not any(self._ollama_model_key(item.get("name") or "") == wanted for item in installed):
            return msg("translator_model_missing", model=model)
        return ""

    # ------------------------------------------------------------- ollama
    OLLAMA_PATHS = (
        r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe",
        r"%ProgramFiles%\Ollama\ollama.exe",
        r"%ProgramFiles(x86)%\Ollama\ollama.exe",
    )
    # The tray app applies the user's configuration (e.g. OLLAMA_MODELS in another folder);
    # a bare "ollama serve" always uses %USERPROFILE%\.ollama\models.
    OLLAMA_APP_PATHS = (
        r"%LOCALAPPDATA%\Programs\Ollama\ollama app.exe",
        r"%ProgramFiles%\Ollama\ollama app.exe",
    )

    def _ollama_app(self) -> str:
        for pattern in self.OLLAMA_APP_PATHS:
            path = os.path.expandvars(pattern)
            if "%" not in path and os.path.isfile(path):
                return path
        return ""

    def _ollama_launcher(self) -> tuple[list[str], str]:
        """The command that starts the server, together with the executable used."""
        app = self._ollama_app()
        if app:
            return [app], app
        exe = self._ollama_exe()
        if exe:
            return [exe, "serve"], exe
        return [], ""

    _net_error = staticmethod(ollama_admin.net_error)

    _ollama_down = staticmethod(ollama_admin.ollama_down)

    def _ollama_exe(self) -> str:
        """Path of ollama.exe: PATH first, then the installer's default locations."""
        found = shutil.which("ollama")
        if found:
            return found
        for pattern in self.OLLAMA_PATHS:
            path = os.path.expandvars(pattern)
            if "%" not in path and os.path.isfile(path):
                return path
        return ""

    def _ollama_proc_state(self) -> tuple[int, bool]:
        """(pid, exited) of the 'ollama serve' this app started."""
        proc = self._ollama_proc
        if proc is None:
            return 0, False
        return (0, True) if proc.poll() is not None else (proc.pid, False)

    @api_method
    def ollama_status(self, url: str | None = None) -> dict:
        """Is the Ollama server responding right now?"""
        cfg = self._cfg()
        target = (url or "").strip() or cfg.get("api", {}).get("url")
        _cmd, exe = self._ollama_launcher()
        pid, exited = self._ollama_proc_state()
        try:
            version = self._ollama(target, "/api/version", timeout=3)
            return {
                "ok": True, "running": True, "version": version.get("version", "?"),
                "exe": exe, "installed": bool(exe), "pid": pid, "owned": bool(pid),
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": True, "running": False, "error": self._net_error(exc),
                "exe": exe, "installed": bool(exe), "pid": pid, "owned": bool(pid),
                "exited": exited,
            }

    @api_method
    def ollama_start(self, url: str | None = None) -> dict:
        """Starts the Ollama server in the background; does not start a second instance."""
        with self._lock:
            if self._ollama_starting:  # a second click while the first is still starting it
                return {"ok": True, "running": False, "starting": True, "pid": 0}
            self._ollama_starting = True
        try:
            status = self.ollama_status(url)
            if not status.get("ok", True):
                # The status check failed (e.g. unreadable config): do not guess and launch a second Ollama.
                return status
            if status.get("running"):
                return {"ok": True, "running": True, "already": True,
                        "version": status.get("version", "?"), "pid": status.get("pid", 0)}
            if status.get("pid"):
                return {"ok": True, "running": False, "starting": True, "pid": status["pid"]}
            cmd, exe = self._ollama_launcher()
            if not cmd:
                return {"ok": False, "running": False, "installed": False,
                        "error": msg("ollama_not_found")}
            flags = 0
            if os.name == "nt":
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | getattr(subprocess, "DETACHED_PROCESS", 0)
            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=os.path.dirname(exe) or None,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=flags,
                )
            except OSError as exc:
                return {"ok": False, "running": False, "error": str(exc)}
            with self._lock:
                self._ollama_proc = proc
            self._forget_ollama_off()  # AP1: it is coming up; the next status asks for real
            self._log(msg("log_ollama_started", command=" ".join(cmd), pid=proc.pid))
            return {"ok": True, "running": False, "starting": True, "pid": proc.pid, "exe": exe}
        finally:
            with self._lock:
                self._ollama_starting = False

    _is_local_url = staticmethod(ollama_admin.is_local_url)

    @api_method
    def ollama_stop(self, url: str | None = None) -> dict:
        """Stop the Ollama this app started; one that was already running is only emptied of models.

        The app's own ``ollama serve`` (or tray app) is ended with its children. An Ollama that was
        running before (a service, the tray app, another program's) is not ours to kill: when it is on
        this machine its loaded models are unloaded and it is left running (``external``); on another
        machine nothing is touched.
        """
        cfg = self._cfg()
        target = (url or "").strip() or cfg.get("api", {}).get("url")
        with self._lock:
            proc = self._ollama_proc
        own = proc is not None and proc.poll() is None
        if not own and not self._is_local_url(target):
            return {
                "ok": False,
                "error": msg("ollama_remote"),
            }
        # the app's own process may serve a URL that was changed to another machine since
        unloaded = self._ollama_unload_everything(target) if self._is_local_url(target) else []

        stopped: list[int] = []
        self._forget_ollama_off()  # AP1: the status read below asks for real
        if own:
            stopped.extend(self._kill_pid(proc.pid))
            try:
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001 - it may have exited already
                pass
            with self._lock:
                self._ollama_proc = None

        still_running = bool(self.ollama_status(url).get("running"))
        self._log(msg("log_ollama_shutdown", models=len(unloaded), processes=len(stopped)))
        if not own:
            # It was running outside the app: the models are out of the card, the server stays.
            return {"ok": True, "running": still_running, "unloaded": unloaded, "stopped": [],
                    "external": True}
        if still_running:
            return {
                "ok": False,
                "running": True,
                "unloaded": unloaded,
                "stopped": stopped,
                "error": msg("ollama_still_answering"),
            }
        return {"ok": True, "running": False, "unloaded": unloaded, "stopped": stopped}

    def _shutdown(self) -> None:
        """The window closed (called by the GUI; not part of the page's API, hence the underscore).

        Cancels the retry timer of the deferred unloads, stops the jobs, and ends the Ollama this app
        started, unless a game opened by the shortcut is still running (its bridge uses that Ollama).
        Only the first call does anything (AP2: ``app.run`` calls it when the window is gone).
        """
        with self._lock:
            if self._shut_down:
                return
            self._shut_down = True
        with self._ollama_model_lock:
            if self._unload_timer is not None:
                self._unload_timer.cancel()
                self._unload_timer = None
            self._unload_generation += 1  # a callback already waiting for the lock does nothing
        self._bridge_job.stop(timeout=1)
        self._translate_job.stop(timeout=1)
        self._pull_job.stop(timeout=1)  # a GGUF download keeps its .part and resumes next time
        with self._lock:
            games = list(self._images.values())
        for state in games:
            state.worker.stop(timeout=1)
        with self._lock:
            proc = self._ollama_proc
        if proc is not None and proc.poll() is None:
            try:
                # a play process this window just launched has no marker for a few seconds
                playing = bool(play_state.active(self.config_path)) or bool(self._active_play_slugs())
            except Exception:  # noqa: BLE001 - cannot tell: leave the server running
                playing = True
            if not playing:
                self._kill_pid(proc.pid)

    def _ollama_unload_everything(self, url: str) -> list[str]:
        unloaded: list[str] = []
        try:
            ps = self._ollama(url, "/api/ps", timeout=4)
        except Exception:  # noqa: BLE001 - server may already be gone
            return unloaded
        for item in ps.get("models") or []:
            name = item.get("name") or item.get("model") or ""
            if not name:
                continue
            try:
                self._ollama(url, "/api/generate", {"model": name, "keep_alive": 0}, timeout=8)
                unloaded.append(name)
            except Exception:  # noqa: BLE001 - keep stopping the process anyway
                continue
        return unloaded

    def _kill_pid(self, pid: int) -> list[int]:
        if pid <= 0:
            return []
        try:
            _hidden([paths.system_tool("taskkill"), "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=10)
        except Exception:  # noqa: BLE001 - best effort
            return []
        return [pid]

    @api_method
    def list_models(self, url: str | None = None) -> dict:
        """Models installed in Ollama, with their size, which ones are in VRAM and how each fits the card.

        ``need_gb`` is what ``_model_gb`` counts (the catalog ``vram_gb``, else the size x 1.1 in GiB),
        ``fit`` the ``_fit_level`` on this card and ``tier`` the catalog tier id ("" for other models).
        """
        try:
            cfg = self._cfg()
            target = (url or "").strip() or cfg.get("api", {}).get("url")
            tags = self._ollama(target, "/api/tags", timeout=8)
            total_gb = _mib_to_gib(self.vram().get("total") or 0)  # once per listing (cached 6 s)
            tiers = {self._ollama_model_key(tier["model"]): tier for tier in model_catalog.MODEL_TIERS}
            models = []
            for item in tags.get("models") or []:
                details = item.get("details") or {}
                tier = tiers.get(self._ollama_model_key(item.get("name") or ""))
                need_gb = (float(tier["vram_gb"]) if tier
                           else round((item.get("size") or 0) / 1024 ** 3 * 1.1, 1))  # as _model_gb (AP24)
                models.append(
                    {
                        "name": item.get("name") or "",
                        "size_gb": _gb(item.get("size") or 0),
                        "size_mb": int((item.get("size") or 0) / 1000 ** 2),
                        "family": details.get("family") or "",
                        "params": details.get("parameter_size") or "",
                        "quant": details.get("quantization_level") or "",
                        "modified": item.get("modified_at") or "",
                        "loaded": False,
                        "need_gb": need_gb,
                        "fit": self._fit_level(need_gb, total_gb),
                        "tier": tier["id"] if tier else "",
                    }
                )
            loaded = set()
            try:
                ps = self._ollama(target, "/api/ps", timeout=4)
                loaded = {m.get("name") for m in (ps.get("models") or [])}
            except Exception:  # noqa: BLE001 - /api/ps is optional
                pass
            for model in models:
                model["loaded"] = model["name"] in loaded
            models.sort(key=lambda m: m["name"].lower())
            return {"ok": True, "models": models, "count": len(models)}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": self._net_error(exc)}

    @api_method
    def model_tiers(self) -> dict:
        """The recommended model sizes, which are installed, and how each one fits this PC.

        Every tier has a "fit" (see model_fit). "recommended" is the biggest tier that
        fits while playing (else the biggest worth a try); "recommended_closed" is the
        biggest that fits with the game closed. Both are "" when no card could be read.
        """
        installed: set[str] = set()
        server_ok = True
        try:
            cfg = self._cfg()
            tags = self._ollama(cfg.get("api", {}).get("url"), "/api/tags", timeout=6)
            installed = {m.get("name") or "" for m in (tags.get("models") or [])}
        except Exception:  # noqa: BLE001 - Ollama may be off; the list still shows
            server_ok = False
            cfg = self._cfg()
        vram_mb = int(self.vram().get("total") or 0)
        total_gb = _mib_to_gib(vram_mb)
        tiers = []
        recommended = recommended_try = recommended_closed = ""
        for tier in model_catalog.MODEL_TIERS:  # smallest first, so the last match is the biggest
            name = tier["model"]
            short = name[: -len(":latest")] if name.endswith(":latest") else name
            info = {k: v for k, v in tier.items() if k != "gguf"}
            info["download_gb"] = _gb(tier["size_bytes"])
            fit = self._fit_level(tier["vram_gb"], total_gb)
            tiers.append({**info, "fit": fit, "installed": name in installed or short in installed})
            if fit == FIT_FITS:
                recommended = tier["id"]
            elif fit == FIT_TRY:
                recommended_try = tier["id"]
            if fit in (FIT_FITS, FIT_TRY, FIT_CLOSED_ONLY):
                recommended_closed = tier["id"]
        return {
            "ok": True,
            "tiers": tiers,
            "server_ok": server_ok,
            "vram_mb": vram_mb,
            # while playing: the biggest that fits, else the biggest worth a try;
            # with the game closed (the retranslate wizard): the biggest that fits
            "recommended": recommended or recommended_try,
            "recommended_closed": recommended_closed,
            "current_model": (cfg.get("api") or {}).get("model") or "",
            "backend": (cfg.get("api") or {}).get("backend") or "ollama",
        }

    @api_method
    def ollama_pull(self, model: str) -> dict:
        """Download a model into Ollama in the background (see ollama_pull_state)."""
        model = (model or "").strip()
        if not model:
            return {"ok": False, "error": "no model given"}
        with self._lock:
            if self._pull_job.running:
                return {"ok": False, "error": msg("already_downloading", model=self._pull["model"])}
            self._pull = {"running": True, "model": model, "status": "starting",
                          "completed": 0, "total": 0, "error": ""}
            self._pull_job.start(lambda stop: self._pull_worker(model, stop))
        return {"ok": True}

    @api_method
    def ollama_pull_state(self) -> dict:
        with self._lock:
            return {"ok": True, **self._pull}

    def _ollama_base(self) -> str:
        return ollama_base((self._cfg().get("api") or {}).get("url"))

    _gguf_total = staticmethod(ollama_admin.gguf_total)

    # AP13: room left on the disk after the download, besides the file itself
    DISK_MARGIN_BYTES = 256 * 1024 * 1024

    @staticmethod
    def _sha256_of(path: str, update=None) -> str:
        import hashlib  # noqa: PLC0415

        digest = hashlib.sha256()
        done = 0
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 22), b""):
                digest.update(chunk)
                done += len(chunk)
                if update is not None:
                    update(completed=done)
        return digest.hexdigest()

    def _fetch_gguf(self, url: str, target: str, part: str, update, sha256: str = "", stop=None) -> None:
        """Leave a complete ``target`` in place, downloading it (or what is missing of it) when needed.

        The request is opened first: its length is the size the file must have. A
        ``target`` of that size is kept without reading the body, one of another size is
        deleted before the download starts. A download that ends short raises and leaves
        the ``.part`` so the next try resumes from it with ``Range``.

        AP13: a ``.part`` the server says is already whole (416) is kept when it has the
        ``sha256`` of the catalog (else it is downloaded again); the download does not start
        without room for it on the disk; ``stop`` (the job's) ends it, keeping the ``.part``.
        """
        have = os.path.getsize(part) if os.path.exists(part) else 0
        resp = None
        error: Exception = RuntimeError("no answer from Hugging Face")
        for attempt in (1, 2):
            headers = {"User-Agent": "uetl"}
            if have:
                headers["Range"] = f"bytes={have}-"
            try:
                resp = urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60)
                break
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and have and attempt == 1:
                    if sha256 and self._sha256_of(part) == sha256:
                        # the .part was already whole (the last try ended right after the last byte)
                        os.replace(part, target)
                        self._log(msg("log_ollama_file_was_there", name=os.path.basename(target)))
                        return
                    # the leftover .part is not smaller than the file: start over, once
                    self._log(msg("log_ollama_partial_invalid"))
                    os.remove(part)
                    have = 0
                    continue
                error = exc
                break
            except Exception as exc:  # noqa: BLE001 - offline, timeout, bad answer
                error = exc
                break
        if resp is None:
            if os.path.exists(target):
                self._log(msg("log_ollama_hf_unreachable", error=error, name=os.path.basename(target)))
                return
            raise error

        with resp:
            if have and resp.status != 206:
                have = 0  # the server ignored the range: start over
            expected = self._gguf_total(resp, have)
            if os.path.exists(target):
                size = os.path.getsize(target)
                if not expected:
                    self._log(msg("log_ollama_file_unverified", name=os.path.basename(target)))
                    return
                if size == expected:
                    self._log(msg("log_ollama_file_downloaded", name=os.path.basename(target)))
                    return
                self._log(msg("log_ollama_file_wrong_size", name=os.path.basename(target), size=size,
                              expected=expected))
                os.remove(target)
            if not expected:
                self._log(msg("log_ollama_no_length", name=os.path.basename(target)))
            if expected:
                free = shutil.disk_usage(os.path.dirname(part)).free
                need = expected - have
                if need + self.DISK_MARGIN_BYTES > free:
                    raise RuntimeError(f"not enough disk space for {os.path.basename(target)}: "
                                       f"{need / 1e9:.1f} GB needed, {free / 1e9:.1f} GB free")
            self._log(msg("log_ollama_downloading", name=os.path.basename(target)))
            update(status="downloading", total=expected, completed=have)
            done = have
            with open(part, "ab" if have else "wb") as fh:
                while True:
                    if stop is not None and stop.is_set():
                        # the .part stays: the next download resumes from it
                        raise RuntimeError("download cancelled")
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    done += len(chunk)
                    update(completed=done)
        if expected and done != expected:
            # Python's http.client returns b"" on a dropped connection instead of raising
            raise RuntimeError(f"download incomplete: got {done} of {expected} bytes")
        os.replace(part, target)

    def _install_gguf(self, model: str, spec: dict, update, stop=None) -> None:
        """Download a GGUF from Hugging Face and register it in Ollama as ``model``.

        The file goes to the models folder next to uetl, is copied into Ollama
        through its blob API (so a remote Ollama works too) and is then deleted.
        AP13: Ollama must answer before gigabytes are downloaded for it; the file is read
        from the catalog's ``revision`` and must have its ``sha256`` (when the catalog has them).
        """
        base = self._ollama_base()
        self._ollama(base, "/api/version", timeout=3)  # raises "refused" when Ollama is off
        folder = os.path.join(paths.model_cache_dir(), "downloads")
        os.makedirs(folder, exist_ok=True)
        target = os.path.join(folder, spec["file"])
        part = target + ".part"
        revision = spec.get("revision") or "main"
        expected_sha = (spec.get("sha256") or "").lower()
        url = f"https://huggingface.co/{spec['repo']}/resolve/{revision}/{spec['file']}"
        self._fetch_gguf(url, target, part, update, sha256=expected_sha, stop=stop)

        size = os.path.getsize(target)
        update(status="checking the file", total=size, completed=0)
        digest = self._sha256_of(target, update)
        if expected_sha and digest != expected_sha:
            os.remove(target)
            raise RuntimeError(f"{spec['file']} is not the expected file (its SHA-256 differs); "
                               "it was deleted, try again")
        blob = "sha256:" + digest

        exists = False
        try:
            head = urllib.request.Request(f"{base}/api/blobs/{blob}", method="HEAD")
            with urllib.request.urlopen(head, timeout=10) as resp:
                exists = resp.status == 200
        except urllib.error.HTTPError:
            exists = False
        if not exists:
            update(status="copying into Ollama", total=size, completed=0)

            class _Reader:
                def __init__(self, fh):
                    self.fh = fh
                    self.done = 0

                def read(self, n=-1):
                    chunk = self.fh.read(1 << 20 if n is None or n < 0 else n)
                    self.done += len(chunk)
                    update(completed=self.done)
                    return chunk

            with open(target, "rb") as fh:
                req = urllib.request.Request(
                    f"{base}/api/blobs/{blob}", data=_Reader(fh), method="POST",
                    headers={"Content-Length": str(size), "Content-Type": "application/octet-stream"},
                )
                with urllib.request.urlopen(req, timeout=600) as resp:
                    resp.read()

        update(status="registering the model", total=0, completed=0)
        body = {
            "model": model,
            "files": {spec["file"]: blob},
            "template": GEMMA4_TEMPLATE,
            "parameters": {"stop": GEMMA4_STOPS},
            "stream": False,
        }
        req = urllib.request.Request(
            f"{base}/api/create", data=json.dumps(body).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=600) as resp:
            answer = json.loads(resp.read().decode("utf-8") or "{}")
        if answer.get("error"):
            raise RuntimeError(answer["error"])
        try:
            os.remove(target)
        except OSError:
            pass

    def _pull_worker(self, model: str, stop=None) -> None:
        def update(**fields) -> None:
            with self._lock:
                self._pull.update(fields)

        try:
            spec = next((t.get("gguf") for t in model_catalog.MODEL_TIERS if t["model"] == model and t.get("gguf")), None)
            if spec:
                self._install_gguf(model, spec, update, stop=stop)
                update(running=False, status="success")
                self._log(msg("log_ollama_model_installed", model=model))
                return
            base = self._ollama_base()
            req = urllib.request.Request(
                base + "/api/pull",
                data=json.dumps({"model": model, "stream": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            self._log(msg("log_ollama_downloading", name=model))
            finished = False
            with urllib.request.urlopen(req, timeout=120) as resp:
                for raw in resp:
                    if stop is not None and stop.is_set():
                        raise RuntimeError("download cancelled")
                    line = raw.decode("utf-8", "replace").strip()
                    if not line:
                        continue
                    item = json.loads(line)
                    if item.get("error"):
                        raise RuntimeError(item["error"])
                    if item.get("status") == "success":
                        finished = True
                    fields = {"status": item.get("status") or ""}
                    if item.get("total"):
                        fields["total"] = int(item["total"])
                        fields["completed"] = int(item.get("completed") or 0)
                    update(**fields)
            if not finished:
                # AP14: a stream that ends without {"status": "success"} was cut, not completed
                raise RuntimeError("the download ended before Ollama said it was complete")
            update(running=False, status="success")
            self._log(msg("log_ollama_model_downloaded", model=model))
        except Exception as exc:  # noqa: BLE001
            update(running=False, status="error", error=self._net_error(exc))
            self._log(msg("log_ollama_model_failed", model=model, error=exc))

    @api_method
    def test_connection(self, url: str) -> dict:
        try:
            version = self._ollama(url, "/api/version")
            tags = self._ollama(url, "/api/tags")
            models = [m.get("name") for m in (tags.get("models") or []) if m.get("name")]
            loaded = []
            try:
                ps = self._ollama(url, "/api/ps")
                loaded = [
                    {"name": m.get("name"), "vram": m.get("size_vram", 0)}
                    for m in (ps.get("models") or [])
                ]
            except RuntimeError:
                pass
            return {"ok": True, "version": version.get("version", "?"), "models": models, "loaded": loaded}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": self._net_error(exc)}

    # Windows and the desktop keep ~1.5 GiB of the card; a game needs about
    # ~3.5 GiB more. Measured peaks are ~0.4 GiB above what Ollama reports.
    DESKTOP_GB = 1.5
    GAME_GB = 3.5

    @classmethod
    def _fit_level(cls, need_gb: float, total_gb: float) -> str:
        """FIT_FITS (model + Windows + game), FIT_TRY (model + game), FIT_CLOSED_ONLY (model + Windows) or FIT_NO.

        ``total_gb`` comes from ``_mib_to_gib``, whose one-decimal rounding is what absorbs the few MiB
        a card reports under its nominal size (8188 MiB is 8.0): do not loosen it. The ``round()`` of the
        sums below only removes float noise (3.3 + 1.5 + 3.5 is not exactly 8.3).
        """
        if not need_gb or not total_gb:
            return FIT_UNKNOWN
        if round(need_gb + cls.DESKTOP_GB + cls.GAME_GB, 1) <= total_gb:
            return FIT_FITS
        if round(need_gb + cls.GAME_GB, 1) <= total_gb:
            return FIT_TRY
        if round(need_gb + cls.DESKTOP_GB, 1) <= total_gb:
            return FIT_CLOSED_ONLY
        return FIT_NO

    def _model_gb(self, model: str) -> float:
        """VRAM the model takes once loaded (GiB, as ``vram_gb`` of the catalog); 0 when unknown."""
        key = self._ollama_model_key(model or "")
        if not key:
            return 0.0
        for tier in model_catalog.MODEL_TIERS:
            if self._ollama_model_key(tier["model"]) == key:
                return float(tier["vram_gb"])
        try:
            cfg = self._cfg()
            tags = self._ollama(cfg.get("api", {}).get("url"), "/api/tags", timeout=4)
        except Exception:  # noqa: BLE001
            return 0.0
        for m in tags.get("models") or []:
            if self._ollama_model_key(m.get("name") or "") == key:
                return round((m.get("size") or 0) / 1024 ** 3 * 1.1, 1)  # weights + context, GiB (AP24)
        return 0.0

    @api_method
    def model_fit(self, model: str | None = None) -> dict:
        """Does the model fit this video card, alone and with a game running?

        level: "fits" (Windows and a game fit with it: model + 5 GiB), "try" (model
        + 3.5 GiB: it can work while playing, but the game or the translation may
        get slow), "closed_only" (model + 1.5 GiB: only with the game closed, to
        retranslate), "no" (does not fit at all: Ollama puts part of it on the CPU
        and it gets very slow) or "unknown". total_gb and need_gb are GiB.

        A model given is measured whatever translator is saved (the AI setup asks about a model while
        Google is still the translator). With no model given, the saved one is measured only when the
        AI is the translator: the play check relies on that to stay quiet with Google or Opus-MT.
        """
        cfg = self._cfg()
        api = cfg.get("api") or {}
        given = (model or "").strip()
        model = given or (api.get("model") or "").strip()
        if not model or (not given and (api.get("backend") or "ollama") != "ollama"):
            return {"ok": True, "level": FIT_UNKNOWN, "model": model}
        total_gb = _mib_to_gib(self.vram().get("total") or 0)
        need = self._model_gb(model)
        return {"ok": True, "level": self._fit_level(need, total_gb), "model": model,
                "total_gb": total_gb, "need_gb": need}

    def _bulk_workers(self, model: str) -> int:
        """How many batches to send at once when retranslating everything.

        Only used with the game closed (bulk retranslation); it only helps when the
        Ollama server runs with OLLAMA_NUM_PARALLEL > 1 (each extra slot takes more
        VRAM); with 1, the batches just wait in line.
        """
        # AP24: GiB on both sides, as model_fit counts (decimal GB of the card gave 4 batches on a
        # 12 GiB card with the Medium model, where the GiB sum gives 2)
        total_gb = _mib_to_gib(self.vram(fresh=True).get("total") or 0)
        need = self._model_gb(model)
        if not total_gb or not need:
            return 1
        spare = total_gb - need - self.DESKTOP_GB
        return 4 if spare >= 3 else 2 if spare >= 1 else 1

    @api_method(expose=False)
    def vram(self, fresh: bool = False) -> dict:
        """GPU VRAM + loaded models.

        The Translator tab asks for this every 2 s, so the result is cached
        briefly: without that, nvidia-smi would run all the time (and flashed a
        console window on every query in the build without a console).
        """
        with self._lock:
            cached = self._vram_cache
        if cached and not fresh and (time.time() - cached[0]) < 6:
            return cached[1]
        info = {"ok": False, "total": 0, "used": 0, "free": 0, "models": []}
        try:
            proc = _hidden(
                [paths.system_tool("nvidia-smi"), "--query-gpu=memory.total,memory.used,memory.free",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=8,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                total, used, free = [int(float(x)) for x in proc.stdout.strip().splitlines()[0].split(",")]
                info.update({"ok": True, "total": total, "used": used, "free": free})
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        try:
            cfg = self._cfg()
            ps = self._ollama(cfg.get("api", {}).get("url"), "/api/ps", timeout=3)
            info["models"] = [
                {"name": m.get("name"), "vram_mb": int((m.get("size_vram") or 0) / (1024 * 1024))}
                for m in (ps.get("models") or [])
            ]
        except Exception:  # noqa: BLE001
            pass
        with self._lock:
            self._vram_cache = (time.time(), info)
        return info
