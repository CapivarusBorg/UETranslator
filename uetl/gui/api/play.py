"""Opening the game with translation: the shortcut, the ``play`` marker and the process list."""
from __future__ import annotations

import contextlib
import os
import re
import stat
import subprocess
import sys
import time
import uuid
from ... import config, paths, play_state, profiles, single_instance, opus_model, games as gamedetect, installer
from ...languages import language_name
from ...messages import msg
from .core import ENTRY_PY, HERE, _hidden, api_method


SKIP_PROC = ("ue4ss", "crashreport", "eossdk", "epicwebhelper", "unrealcefsubprocess", "shadercompileworker")

WINDOWS_DIRS = ("\\windows\\", "\\windowsapps\\", "\\system32\\", "\\syswow64\\")


class PlayMixin:
    # B5: after "Play", the game counts as "opening" until the play process publishes its marker, at most this long.
    OPENING_SECONDS = 30.0

    def _play_serves(self, slug: str) -> bool:
        """True while a ``play`` process of this game is alive (it runs the bridge and the image loop)."""
        try:
            return any(marker.slug == slug for marker in play_state.active(self.config_path))
        except Exception:  # noqa: BLE001 - cannot tell: do not start a second loop on a guess
            return True

    @staticmethod
    def _shortcut_folder(game: dict) -> str:
        """Where the game's shortcut goes: next to the launcher, else the game's root folder."""
        exe = game.get("game_exe") or ""
        exe_dir = os.path.dirname(exe)
        root = exe_dir
        if os.path.basename(exe_dir).lower() == "win64" and os.path.basename(
                os.path.dirname(exe_dir)).lower() == "binaries":
            root = os.path.dirname(os.path.dirname(exe_dir))
        launcher = game.get("launcher_exe") or ""
        if launcher and os.path.isfile(launcher):
            root = os.path.dirname(launcher)
        return root

    # Fase 8: the screen names the shortcut in its language; this is the name when it sends none.
    SHORTCUT_NAME = "Play translated"
    SHORTCUT_DESCRIPTION = "Play with automatic translation (UETranslator)"
    # A comment with one of these marks a shortcut of the app: "UETranslator" since 28/11/2026, "uetl"
    # in the shortcuts made before (they still have to be found and replaced).
    _SHORTCUT_MARKS = ("uetranslator", "uetl")
    _RESERVED_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", *(f"COM{n}" for n in range(1, 10)),
                                 *(f"LPT{n}" for n in range(1, 10))})

    @classmethod
    def _shortcut_name(cls, name) -> str:
        """``name`` as a Windows file name: no ``<>:"/\\|?*`` nor control characters, no spaces or
        dots at the end, at most 80 characters; ``SHORTCUT_NAME`` when nothing is left."""
        text = "".join(ch for ch in str(name or "") if ch >= " " and ch not in '<>:"/\\|?*')
        text = text.strip()[:80].rstrip(". ")
        if not text or text.split(".")[0].strip().upper() in cls._RESERVED_NAMES:
            return cls.SHORTCUT_NAME
        return text

    @classmethod
    def _says_ours(cls, description: str) -> bool:
        text = description.casefold()
        return any(mark in text for mark in cls._SHORTCUT_MARKS)

    @classmethod
    def _shortcut_description(cls, description) -> str:
        """The shortcut's comment; it always names the app (that is how its shortcut is told from others)."""
        text = " ".join("".join(ch if ch >= " " else " " for ch in str(description or "")).split())[:200]
        if not text:
            return cls.SHORTCUT_DESCRIPTION
        return text if cls._says_ours(text) else f"{text} (UETranslator)"

    @classmethod
    def _shortcut_path(cls, game: dict, name=None) -> str:
        return os.path.join(cls._shortcut_folder(game), cls._shortcut_name(name) + ".lnk")

    # AP3: the PowerShell script is a constant and every value reaches it through an environment
    # variable. Pasting a value into the script text broke on typographic quotes (PowerShell reads
    # ’ ‘ ‚ ‛ as single quotes too: "Tom’s Game" could not get a shortcut) and let a crafted folder
    # name run a command.
    #
    # Fase 8: WScript.Shell only takes a file name of the machine's ANSI code page (a Chinese or
    # Russian name on a Portuguese Windows fails to save) and turns the other letters of the comment
    # into "?". So the script saves the shortcut under the ASCII name it is given (UETL_NAME in
    # UETL_FOLDER) and writes its comment through Shell.Application (Unicode); Python gives it its
    # name. Any error stops the script (exit 1).
    _CREATE_SHORTCUT_PS = (
        "$ErrorActionPreference='Stop';"
        "$s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $env:UETL_FOLDER $env:UETL_NAME));"
        "$s.TargetPath=$env:UETL_TARGET;"
        "$s.Arguments=$env:UETL_ARGS;"
        "$s.WorkingDirectory=$env:UETL_WORKDIR;"
        "$s.IconLocation=$env:UETL_ICON;"
        "$s.Description=$env:UETL_DESCRIPTION;"
        "$s.Save();"
        "$link=(New-Object -ComObject Shell.Application).NameSpace($env:UETL_FOLDER).ParseName($env:UETL_NAME).GetLink;"
        "$link.Description=$env:UETL_DESCRIPTION;"
        "$link.Save()"
    )

    @staticmethod
    def _read_shortcut(path: str) -> dict:
        """The comment and the arguments of a ``.lnk`` file (MS-SHLLINK: its StringData).

        Read here, not through WScript.Shell, which cannot open a file whose name is outside the
        ANSI code page (a shortcut named in Chinese on a Portuguese Windows). ValueError when the
        file is not a shortcut.
        """
        with open(path, "rb") as fh:
            data = fh.read(1 << 20)
        if len(data) < 76 or data[:4] != b"L\x00\x00\x00":
            raise ValueError("not a shortcut")
        flags = int.from_bytes(data[20:24], "little")
        pos = 76
        if flags & 0x1:  # HasLinkTargetIDList
            pos += 2 + int.from_bytes(data[pos:pos + 2], "little")
        if flags & 0x2:  # HasLinkInfo
            pos += int.from_bytes(data[pos:pos + 4], "little")
        wide = bool(flags & 0x80)  # IsUnicode
        out = {"description": "", "arguments": ""}
        for flag, name in ((0x4, "description"), (0x8, "relative"), (0x10, "workdir"), (0x20, "arguments"),
                           (0x40, "icon")):
            if flags & flag:
                size = int.from_bytes(data[pos:pos + 2], "little") * (2 if wide else 1)
                if pos + 2 + size > len(data):
                    raise ValueError("cut shortcut")
                out[name] = data[pos + 2:pos + 2 + size].decode("utf-16-le" if wide else "mbcs", errors="replace")
                pos += 2 + size
        return out

    def _sweep_shortcuts(self, slug: str, folder: str, keep: str = "") -> tuple[int, int]:
        """Delete the uetl shortcuts of this profile in ``folder``, whatever their name (it follows the
        window's language), except ``keep``: (removed, kept).

        One of this profile has arguments that END with exactly "play --game <slug>" (a plain "contains"
        would let profile "game" delete the shortcut of profile "game2") and a comment that names the
        app (UETranslator, or uetl in an older shortcut).
        One with those arguments and another comment was made by the player: it is kept.
        """
        removed = kept = 0
        if not folder or not os.path.isdir(folder):
            return removed, kept
        ours = re.compile(r"(?:^|\s)" + re.escape(f"play --game {slug}") + r"\Z")
        for name in sorted(os.listdir(folder)):
            path = os.path.join(folder, name)
            if not name.lower().endswith(".lnk") or not os.path.isfile(path) or name == keep:
                continue
            try:
                link = self._read_shortcut(path)
            except (OSError, ValueError):
                continue  # not a shortcut it can read: not one of uetl's
            if not ours.search(link["arguments"].strip()):
                continue
            if self._says_ours(link["description"]):
                os.chmod(path, stat.S_IWRITE)  # a read-only shortcut goes too (as Remove-Item -Force did)
                os.remove(path)
                removed += 1
            else:
                kept += 1
        return removed, kept

    @staticmethod
    def _run_shortcut_script(script: str, values: dict[str, str]):
        """Run one of the constant shortcut scripts with ``values`` as ``$env:UETL_<NAME>`` variables.

        The output is read in the console's OEM code page with replacement (AP19: an accented letter
        in a PowerShell error used to kill the reader thread, and the error was lost).
        """
        env = dict(os.environ)
        env.update({f"UETL_{name.upper()}": value for name, value in values.items()})
        return _hidden(
            [paths.system_tool("powershell"), "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="oem", errors="replace", env=env, timeout=60,
        )

    def _remove_uetl_shortcut(self, slug: str, game: dict) -> str:
        """Delete every uetl shortcut of this profile in its folder, in any language.

        "removed" (at least one went), "preserved" (none went and one the player made with these
        arguments was kept), or "missing".
        """
        removed, kept = self._sweep_shortcuts(slug, self._shortcut_folder(game))
        return "removed" if removed else "preserved" if kept else "missing"

    def _play_command(self, slug: str) -> tuple[str, str, list[str]]:
        if paths.is_frozen():
            target_exe = sys.executable
            command = [target_exe, "play", "--game", slug]
        else:
            target_exe = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            if not os.path.isfile(target_exe):
                target_exe = sys.executable
            command = [target_exe, ENTRY_PY, "play", "--game", slug]
        # AP3: the shortcut's argument line, quoted the way Windows splits it back
        args = subprocess.list2cmdline(command[1:])
        return target_exe, args, command

    def _is_opening(self, slug: str) -> bool:
        """B5: "Play" was clicked for this game and its play process has not published its marker yet.

        It ends when the marker appears, when the play process is gone, or after ``OPENING_SECONDS``.
        """
        with self._lock:
            deadline = self._opening.get(slug)
            process = self._play_processes.get(slug)
        if deadline is None:
            return False
        over = time.monotonic() >= deadline or (process is not None and process.poll() is not None)
        if not over:
            over = any(marker.slug == slug for marker in play_state.active(self.config_path))
        if over:
            with self._lock:
                self._opening.pop(slug, None)
        return not over

    @api_method
    def launch_game(self, slug: str) -> dict:
        """Start a profile through the CLI play flow so its bridge follows the game."""
        cfg = self._cfg()
        game = (cfg.get("games") or {}).get(slug)
        if not game:
            return {"ok": False, "error": msg("game_not_found")}
        exe = game.get("game_exe") or ""
        if not os.path.isfile(exe):
            return {"ok": False, "error": msg("exe_not_found")}
        if self._is_opening(slug):
            return {"ok": False, "error": msg("game_opening")}
        # AP8: a play process of this game is still alive (its marker is up, or the game is between
        # a launcher and the real process): it follows the game; a second one would open it again
        if slug in self._active_play_slugs() or slug in self._external_bridges():
            return {"ok": False, "error": msg("bridge_play_running")}
        if self._bridge_job.running:
            return {"ok": False, "error": msg("stop_bridge_first")}
        if self._translate_job.running:
            return {"ok": False, "error": msg("wait_translation_launch")}
        if self._game_pid(game):  # a process list that cannot be read is an error, not "closed" (AP16)
            return {"ok": False, "error": msg("game_running")}
        api = cfg.get("api") or {}
        if api.get("backend") == "opus_mt":
            source_lang = game.get("source_lang") or "ja"
            target_lang = game.get("lang") or "en"
            model_dir = self._opus_model_dir(source_lang, target_lang)
            if not opus_model.is_model_installed(model_dir, source_lang, target_lang):
                pair = f"{language_name(source_lang)} -> {language_name(target_lang)}"
                return {
                    "ok": False,
                    "error": msg("opus_model_needed", pair=pair),
                }

        # Take the game: a second click (or call) in the next seconds finds it opening and is refused.
        with self._lock:
            if slug in self._profile_ops:
                return {"ok": False, "error": msg("profile_busy")}
            if self._bridge_job.running or self._translate_job.running:
                return {"ok": False, "error": msg("stop_bridge_first")}
            deadline = self._opening.get(slug)
            if deadline is not None and time.monotonic() < deadline:
                return {"ok": False, "error": msg("game_opening")}
            self._opening[slug] = time.monotonic() + self.OPENING_SECONDS

        # The play process runs the image loop of its game: this window's own loop steps aside.
        self._game_images(slug).worker.stop(timeout=3)
        # The interface is already open: the play process must not open another. Its output is thrown
        # away (DEVNULL), so it writes uetl-play.log, which the panel shows (AP9).
        command = self._play_command(slug)[2] + ["--no-ui", "--log-file"]
        flags = 0
        if os.name == "nt":
            flags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
        try:
            proc = subprocess.Popen(
                command,
                cwd=HERE,
                env=single_instance.detached_env(),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
        except BaseException:
            with self._lock:
                self._opening.pop(slug, None)  # nothing started: the next click may try again
            raise
        with self._lock:
            self._play_processes[slug] = proc
        warning = ""
        try:
            with config.edit(self.config_path) as latest:
                config.mark_game_used(latest, slug)
        except Exception as exc:  # noqa: BLE001
            warning = msg("recent_use_not_saved", error=exc)
        self._log(msg("log_play_started", game=slug, pid=proc.pid))
        return {"ok": True, "slug": slug, "pid": proc.pid, "warning": warning}

    @api_method
    def create_shortcut(self, slug: str | None = None, name: str | None = None,
                        description: str | None = None) -> dict:
        """The game's "Play translated" shortcut. ``name`` and ``description`` come from the screen, in
        its language (Fase 8); the profile's old shortcuts, in any language, are replaced."""
        real_slug, game = self._game(slug)
        exe = game.get("game_exe") or ""
        if not os.path.isfile(exe):
            return {"ok": False, "error": msg("exe_not_found")}
        folder = self._shortcut_folder(game)
        name = self._shortcut_name(name)
        play_command = self._play_command(real_slug)
        target_exe, args = play_command[0], play_command[1]

        # Saved first under an ASCII name: the old shortcuts only go once the new one exists.
        temp_name = f"uetl-{uuid.uuid4().hex}.lnk"
        temp = os.path.join(folder, temp_name)
        try:
            proc = self._run_shortcut_script(self._CREATE_SHORTCUT_PS, {
                "folder": folder, "name": temp_name, "target": target_exe, "args": args, "workdir": HERE,
                "icon": exe + ",0", "description": self._shortcut_description(description),
            })
            if proc.returncode != 0 or not os.path.isfile(temp):
                return {"ok": False, "error": (proc.stderr or proc.stdout or "could not create the shortcut").strip()}
            self._sweep_shortcuts(real_slug, folder, keep=temp_name)  # the old ones of this profile, any language
            target = self._shortcut_path(game, name)
            if os.path.lexists(target):
                # another profile's (or the player's) with this name: it is not overwritten
                target = self._shortcut_path(game, f"{name} ({real_slug})")
            os.replace(temp, target)
        finally:
            if os.path.lexists(temp):
                with contextlib.suppress(OSError):
                    os.remove(temp)
        self._log(msg("log_shortcut_created", path=target))
        return {"ok": True, "path": target}

    # ---------------------------------------------------------- processes
    def _active_play_slugs(self) -> set[str]:
        active = set()
        with self._lock:
            for slug, process in list(self._play_processes.items()):
                if process.poll() is None:
                    active.add(slug)
                else:
                    self._play_processes.pop(slug, None)
        return active

    @api_method
    def list_processes(self) -> dict:
        cfg = self._cfg()
        profile_by_exe = {}
        for slug, game in (cfg.get("games") or {}).items():
            game_exe = game.get("game_exe") or ""
            if game_exe:
                key = os.path.normcase(os.path.realpath(os.path.abspath(game_exe)))
                profile_by_exe[key] = slug
        with self._lock:
            using_slugs = self._active_play_slugs()
        bridge = self._bridge_job.state()
        if bridge["running"] and bridge.get("slug"):
            using_slugs.add(bridge["slug"])

        processes = self._list_processes()
        out = []
        seen = set()
        for proc in processes:
            low = proc.name.lower()
            if any(s in low for s in SKIP_PROC):
                continue
            path = self._exe_path(proc.pid)
            if not path:
                continue
            lowpath = path.lower()
            if any(w in lowpath for w in WINDOWS_DIRS):
                continue
            norm = os.path.normcase(path)
            if norm in seen:
                continue
            plausible = (
                "\\binaries\\win64\\" in lowpath
                or low.endswith("-win64-shipping.exe")
                or low.endswith("-win64.exe")
            )
            if not plausible:
                continue
            seen.add(norm)
            profile_key = os.path.normcase(os.path.realpath(os.path.abspath(path)))
            profile_slug = profile_by_exe.get(profile_key)
            major, minor = installer.engine_version_of(path)
            if major and not (4 <= major <= 6):
                continue
            paths_of = profiles.game_for_exe(path)
            out.append(
                {
                    "pid": proc.pid,
                    "name": proc.name,
                    "exe": path,
                    "profile_slug": profile_slug,
                    "using": profile_slug in using_slugs if profile_slug else False,
                    "project": gamedetect.project_of(path),
                    "engine": f"{major}.{minor}" if major else "",
                    "has_mod": paths_of.mod_installed(),
                    "anticheat": self._anticheat(paths_of.exe_dir),
                }
            )

        # The markers of play processes (B26: read in one place, play_state; a marker of a dead play
        # process is deleted there, one whose process Windows will not describe stays).
        for marker in play_state.active(self.config_path, log=self._log):
            for row in out:
                if row["pid"] == marker.game_pid and row["profile_slug"] == marker.slug:
                    row["using"] = True
                    break

        out.sort(key=lambda p: (not p["has_mod"], p["name"].lower()))
        return {"ok": True, "processes": out}
