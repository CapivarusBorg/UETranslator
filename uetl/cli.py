"""uetl - Unreal Engine game translation (Japanese) via UE4SS + local AI."""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time

from . import config, installer, paths, profiles, register
from .messages import msg
from .processes import list_processes
from .store import Store, StoreError
from .translate_run import translate_and_save
from .translator_base import BaseTranslator, TranslatorUnavailable

HERE = paths.app_dir()
CONFIG_PATH = paths.config_path()
MOD_SOURCE = paths.mod_source()


# --------------------------------------------------------------------- helpers
def load_config() -> dict:
    cfg = config.load(CONFIG_PATH)
    # persists migrations (old format and a missing engine)
    legacy = False
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
            legacy = "games" not in json.load(fh)
    except (OSError, json.JSONDecodeError):
        pass

    from .installer import engine_version_of

    # Read outside the lock (reads the .exe); saved inside it, on the re-read config.
    detected: dict[str, str] = {}
    for slug, game in (cfg.get("games") or {}).items():
        exe = game.get("game_exe") or ""
        if not game.get("engine") and exe and os.path.isfile(exe):
            major, minor = engine_version_of(exe)
            if major:
                detected[slug] = f"{major}.{minor}"

    if legacy or detected:
        with config.edit(CONFIG_PATH, force=True) as cfg:
            for slug, engine in detected.items():
                game = (cfg.get("games") or {}).get(slug)
                if game is not None and not game.get("engine"):
                    game["engine"] = engine
    return cfg


def pick_game(args, cfg) -> tuple[str, dict]:
    try:
        return config.active(cfg, getattr(args, "game", None))
    except config.UnknownGameError as exc:
        raise SystemExit(f"[error] {exc} (see 'python uetl.py games')") from None


def configured_game(game: dict) -> bool:
    """A game with its .exe in the profile; otherwise say so (C17: no acting on the current folder)."""
    if (game or {}).get("game_exe"):
        return True
    print("[error] no game configured. Run 'python uetl.py setup --game-dir <folder>' (or use --game)")
    return False


def store_path(args, cfg) -> str:
    path = getattr(args, "store", None)
    if path:
        return paths.abs_path(path)
    _slug, game = pick_game(args, cfg)
    return profiles.store_path(game)


def resolve_mod_dir(args, cfg) -> str:
    mod_dir = getattr(args, "mod_dir", None) or ""
    if mod_dir:
        return paths.abs_path(mod_dir)
    _slug, game = pick_game(args, cfg)
    return profiles.mod_dir(game)


def make_translator(args, cfg, dry_run: bool, bulk: bool = False) -> BaseTranslator:
    _slug, game = pick_game(args, cfg)
    return profiles.make_translator(
        cfg,
        game,
        dry_run=dry_run,
        log=print,
        bulk=bulk,
        overrides={
            "url": getattr(args, "api_url", None),
            "model": getattr(args, "model", None),
            "batch": getattr(args, "batch", None) or None,
        },
    )


GOOGLE_NOTICE = "[uetl] translator: Google Translate (web). The game text is sent to Google."


def say_if_google(translator) -> None:
    """Google is the translator of a new config: say once that the game text leaves the PC."""
    if translator is None or getattr(translator, "dry_run", False):
        return
    from .google_web import GoogleWebTranslator
    if isinstance(translator, GoogleWebTranslator):
        print(GOOGLE_NOTICE)


def _describe_game(slug: str, game: dict, cfg: dict) -> str:
    mark = "*" if slug == cfg.get("current") else " "
    engine = game.get("engine") or "?"
    return f" {mark} {slug:<22} UE {engine:<5} {game.get('game_exe', '')}"


# --------------------------------------------------------------------- commands
def cmd_games(args, cfg) -> int:
    games = cfg.get("games") or {}
    if not games:
        print("no game configured. Run:")
        print('  python uetl.py setup --game-dir "D:\\path\\to\\game"')
        return 0
    print("configured games (* = current):")
    for slug, game in games.items():
        print(_describe_game(slug, game, cfg))
    return 0


def cmd_use(args, cfg) -> int:
    with config.edit(CONFIG_PATH) as latest:
        if args.slug not in (latest.get("games") or {}):
            print(f"[error] game '{args.slug}' does not exist. See 'python uetl.py games'")
            return 2
        config.mark_game_used(latest, args.slug)
    print(f"[ok] current game: {args.slug}")
    return 0


def cmd_detect(args, cfg) -> int:
    from . import games as gamedetect

    try:
        info = gamedetect.detect(args.game_dir)
    except RuntimeError as exc:
        print(f"[error] {exc}")
        return 2
    print(f"executable : {info['game_exe']}")
    print(f"project    : {info['project']}")
    print(f"engine     : {info['engine'] or 'not detected'}")
    print(f"process    : {info['process']}")
    if info["alternatives"]:
        print("other candidates:")
        for alt in info["alternatives"]:
            print(f"  {alt}")
    return 0


def cmd_setup(args, cfg) -> int:
    # C10: the same rules as the interface's "Add game" (uetl/register.py): the launcher becomes
    # the game's binary, the name is always a safe slug, another game's profile is never taken,
    # and the profile is saved only after the install went well.
    game_dir = args.game_dir
    if not args.exe and not os.path.isdir(game_dir):
        print(f"[error] folder not found: {game_dir}")
        return 2
    try:
        info = register.resolve(args.exe or game_dir)
        wanted = register.safe_slug(args.name or info["project"])
    except register.GameRegisterError as exc:
        print(f"[error] {exc}")
        return 2
    if info["note"]:
        print(f"[i] {info['note']}")
    print(f"[i] game found: {info['exe']}")
    print(f"[i] engine: {info['engine'] or 'not detected'}")

    # C9: a game registered again keeps the engine of its profile (it may have been fixed by hand)
    engine = register.engine_for(cfg.get("games") or {}, info, wanted) or None
    if args.dry_run:
        # C15: a dry run writes nothing and asks nothing of the network.
        print(f"[dry-run] the profile would be '{register.pick_slug(cfg.get('games') or {}, info['exe'], wanted, info['launcher'])}'"
              f" in {CONFIG_PATH} (nothing saved)")
        if args.no_install:
            return 0
        return installer.install(info["exe"], MOD_SOURCE, dry_run=True, engine=engine)

    if args.no_install:
        print("[i] --no-install: did not touch UE4SS")
    else:
        if not os.path.isdir(MOD_SOURCE):
            print(f"[error] source mod not found: {MOD_SOURCE}")
            return 2
        code = installer.install(info["exe"], MOD_SOURCE, engine=engine)
        if code != 0:
            print("[error] the install failed; the profile was not saved")
            return code
    slug = register.save_profile(CONFIG_PATH, info, wanted)
    print(f"[ok] profile '{slug}' saved in {CONFIG_PATH}")
    return 0


def cmd_find(args, cfg) -> int:
    _slug, game = pick_game(args, cfg)
    frag = (getattr(args, "name", None) or game.get("process") or "").lower()
    procs = list_processes() if not frag else [p for p in list_processes() if frag in p.name.lower()]
    if not procs:
        print(f"no process containing '{frag}'" if frag else "no process")
        return 1
    for p in sorted(procs, key=lambda p: p.pid):
        print(f"{p.pid:>8}  {p.name}")
    return 0


def cmd_selftest(args, cfg) -> int:
    """Check that the heavy engines load and work (also inside UETranslator.exe).

    Run after a build: ``UETranslator.exe selftest`` and read uetl-play.log.  A part
    whose model is not downloaded is skipped, not failed.
    """
    from types import SimpleNamespace

    failed = 0

    print("[selftest] Opus-MT (ctranslate2 + sentencepiece)")
    try:
        from . import opus_model
        if opus_model.is_model_installed(None, "ja", "en"):
            from .opus_mt import OpusMTTranslator
            lines = ["設定", "セーブしますか？"]
            out = OpusMTTranslator(source_lang="ja", target_lang="en").translate_all(
                [SimpleNamespace(id=str(i), source=t, max_chars=0) for i, t in enumerate(lines)]
            )
            print(f"  ok: {[out.get(str(i), '') for i in range(len(lines))]}")
            if not all(out.get(str(i)) for i in range(len(lines))):
                failed += 1
        else:
            print("  skipped: ja->en model not downloaded")
    except Exception as exc:  # noqa: BLE001
        failed += 1
        print(f"  FAILED: {exc!r}")

    print("[selftest] OCR (rapidocr + onnxruntime + OpenCV)")
    try:
        from PIL import Image, ImageDraw, ImageFont
        from . import ocr_models
        from .image_pipeline import ImageProcessor

        det, rec, cls = ocr_models.triage_models("ja")
        if all(ocr_models.is_model_present(m) for m in (det, rec, cls)):
            font = None
            for name in ("meiryo.ttc", "msgothic.ttc", "YuGothM.ttc"):
                path = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", name)
                if os.path.isfile(path):
                    font = ImageFont.truetype(path, 64)
                    break
            image = Image.new("RGB", (480, 140), (255, 255, 255))
            ImageDraw.Draw(image).text((30, 30), "ゲーム設定", font=font, fill=(0, 0, 0))
            lines = [line.text for line in ImageProcessor("ja", "en").triage(image)[0].lines]
            print(f"  ok: {lines}")
            if not lines:
                failed += 1
        else:
            print("  skipped: OCR models not downloaded")
    except Exception as exc:  # noqa: BLE001
        failed += 1
        print(f"  FAILED: {exc!r}")

    print(f"[selftest] {'OK' if not failed else f'{failed} FAILED'}")
    return 1 if failed else 0


def cmd_stats(args, cfg) -> int:
    store = Store.load(store_path(args, cfg))
    st = store.stats()
    print(json.dumps(st, indent=2, ensure_ascii=False))
    if args.show_pending:
        for e in store.pending()[: args.show_pending]:
            print(f"  {e.source}")
    return 0


def cmd_prune(args, cfg) -> int:
    """Shows (and with --apply removes) the pieces of typing animations in the store (T1)."""
    import shutil
    import time as _time

    from . import bridge as bridge_mod
    from . import prune

    path = store_path(args, cfg)
    if not os.path.isfile(path):
        print(f"[error] translations file not found: {path}")
        return 2
    entries = Store.load(path).entries
    pairs = prune.typing_pieces(entries.values())
    print(f"[prune] {len(pairs)} of {len(entries)} texts are typing animation fragments")
    for piece, final in pairs[:20]:
        print(f"  {piece!r}  ->  {final!r}")
    if len(pairs) > 20:
        print(f"  ... and {len(pairs) - 20} more")
    if not args.apply:
        if pairs:
            print("[i] nothing was deleted; run again with --apply to delete (with a backup)")
        return 0
    if not pairs:
        return 0
    backup = f"{path}.bak-{_time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(path, backup)
    print(f"[ok] backup: {backup}")
    with Store.edit(path) as store:
        # recomputed on the copy under the lock: the bridge may have added texts meanwhile
        pieces = {piece for piece, _final in prune.typing_pieces(store.entries.values())}
        removed = store.remove([e.id for e in list(store.entries.values()) if e.source in pieces])
        mod_dir = ""
        try:
            mod_dir = resolve_mod_dir(args, cfg)
        except SystemExit:
            pass
        exported = mod_dir and os.path.isdir(mod_dir)
        if exported:
            bridge_mod.export_cache(store, mod_dir)
    print(f"[ok] {removed} fragments deleted")
    print("[ok] cache.lua exported" if exported else "[i] mod not installed: cache.lua not exported")
    return 0


def cmd_install(args, cfg) -> int:
    exe = args.exe
    engine = None
    if not exe:
        _slug, game = pick_game(args, cfg)
        exe = game.get("game_exe") or ""
        engine = game.get("engine") or None
    if not exe:
        print("[error] give the executable with --exe (or run 'uetl.py setup --game-dir ...')")
        return 2
    if not os.path.isdir(MOD_SOURCE):
        print(f"[error] source mod not found: {MOD_SOURCE}")
        return 2
    if args.mod_only:
        return installer.install_mod(exe, MOD_SOURCE, dry_run=args.dry_run, engine=engine)
    return installer.install(exe, MOD_SOURCE, dry_run=args.dry_run, engine=engine,
                             replace_ue4ss=args.replace_ue4ss, latest=args.latest_ue4ss)


def cmd_ue4ss(args, cfg) -> int:
    slug, game = pick_game(args, cfg)
    if not configured_game(game):
        return 2
    paths_of = profiles.game(slug, game)
    labels = {"on": "ON", "off": "OFF", "missing": "MISSING"}
    on = os.path.join(paths_of.exe_dir, profiles.UE4SS_DLL)

    if args.state == "status":
        print(f"UE4SS ({profiles.UE4SS_DLL}): {labels[installer.ue4ss_state(paths_of.exe_dir)]}")
        print(f"  {on}")
        info = installer.ue4ss_info(paths_of.exe_dir)
        origins = {"uetl": "installed by uetl", "changed": "installed by uetl and changed afterwards",
                   "unknown": "not installed by uetl"}
        if info["origin"] != "missing":
            print(f"  version in the game: {info['version'] or 'unknown'} ({origins[info['origin']]})")
        print(f"  uetl version: {info['pinned']}")
        if info["backup"]:
            print(f"  old UE4SS kept in {info['backup']} (python uetl.py ue4ss restore)")
        return 0
    if args.state == "restore":
        return installer.restore_ue4ss(paths_of.exe)
    want = args.state == "on"
    if installer.set_ue4ss_enabled(paths_of.exe_dir, want):
        if want:
            print("[ok] UE4SS turned back on")
        else:
            print(f"[ok] UE4SS turned off: {profiles.UE4SS_DLL} -> {profiles.UE4SS_DLL_OFF}")
            print("     now the game starts with no injection.")
        return 0
    print(f"[i] {'nothing to restore' if want else 'nothing to do'} "
          f"({labels[installer.ue4ss_state(paths_of.exe_dir)]})")
    if want:
        print("     run 'python uetl.py install' to reinstall UE4SS")
    return 0


def cmd_mod(args, cfg) -> int:
    slug, game = pick_game(args, cfg)
    if not configured_game(game):
        return 2
    paths_of = profiles.game(slug, game)
    mods_txt = profiles.mods_txt_in(paths_of.ue4ss_dir)
    flag = paths_of.mod_flag()

    def describe() -> str:
        st = installer.mod_enabled(paths_of.ue4ss_dir)
        if st is None:
            return "NOT INSTALLED"
        return "ON" if st else "OFF"

    if args.state == "status":
        print(f"mod {profiles.MOD_NAME}: {describe()}")
        print(f"  {mods_txt}")
        print(f"  {flag} ({'present' if os.path.exists(flag) else 'absent'})")
        print("  the mod loads if mods.txt says 1 or if enabled.txt exists")
        return 0
    want = args.state == "on"
    if installer.set_mod_enabled(paths_of.ue4ss_dir, want):
        print(f"[ok] mod {profiles.MOD_NAME} -> {'ON' if want else 'OFF'}")
    else:
        print(f"[i] nothing changed ({describe()})")
        if describe() == "NOT INSTALLED":
            print("     run 'python uetl.py install --mod-only'")
    return 0


def cmd_translate(args, cfg) -> int:
    store = Store.load(store_path(args, cfg))
    todo = store.pending()
    if args.limit:
        todo = todo[: args.limit]
    if not todo:
        print("nothing to translate.")
        return 0
    tr = build_translator(args, cfg, dry_run=args.dry_run, bulk=True)  # everything at once: bigger batches
    if tr is None:
        return 2
    say_if_google(tr)
    print(f"translating {len(todo)} texts via {tr.label} ({'dry-run' if args.dry_run else tr.model})")

    def progress(done: int, total: int) -> None:
        print(f"  {done}/{total}", flush=True)

    mod_dir = resolve_mod_dir(args, cfg)
    # The mod is installed: the game reads the new translations from cache.lua (written block by block).
    cache_dir = mod_dir if os.path.isfile(os.path.join(mod_dir, "scripts", "main.lua")) else ""
    step = max(48, getattr(tr, "batch", 8) * 2)
    # C2: saved block by block, so a server that goes away (or Ctrl+C) keeps what was done.
    report = translate_and_save(
        tr, store.path, cache_dir, todo, step=step, on_progress=progress,
        on_cache_error=lambda exc: print(
            f"[warn] cache.lua was not written ({exc}); run 'uetl.py bridge --once' to write it"),
    )
    print(f"[ok] translated={report.saved} (file: {store.path})")
    if report.cache_state == "written":
        print(f"     cache.lua updated in {mod_dir}")
    if report.gave_up:
        print(f'     {report.gave_up} text(s) marked as "failed": the AI did not translate them after several attempts.')
    error = report.error
    if isinstance(error, KeyboardInterrupt):
        print("[stopped] interrupted; what had already come back was saved")
        return 130
    if isinstance(error, TranslatorUnavailable):
        print(f"[error] {error}")
        print("       check that the model server is running and the address in 'api.url'"
              " (what had already come back was saved).")
        return 1
    if error is not None:
        print(f"[error] the translation stopped: {error} (what had already come back was saved)")
        return 1
    return 0


def build_translator(args, cfg, dry_run: bool, bulk: bool = False):
    """``make_translator`` with the expected errors (no model for the pair, model not
    downloaded, unknown backend) said in one line; ``None`` then (C4)."""
    try:
        return make_translator(args, cfg, dry_run=dry_run, bulk=bulk)
    except (RuntimeError, ValueError, ImportError) as exc:
        print(f"[error] translator unavailable: {exc}")
        print("       check the game's 'backend' and model (python uetl.py games / the Settings tab).")
        return None


def _play_log(always: bool = False) -> str:
    """Make sure ``play`` output lands somewhere readable; return the log path.

    The shortcut runs without a console (pythonw / windowed exe), so ``print``
    would go nowhere. The GUI shows this file in the log of the Overview tab.
    ``always`` (``--log-file``, what the interface passes: AP9) writes the file even
    when there is a stdout: the interface starts ``play`` with its output thrown away.
    """
    log_path = os.path.join(HERE, "uetl-play.log")
    current = getattr(sys.stdout, "name", "")
    if isinstance(current, str) and current and os.path.abspath(current) == os.path.abspath(log_path):
        return log_path  # uetl-ui.py already redirected us
    if sys.stdout is not None and not always:
        return ""
    from .fileio import rotate_log  # noqa: PLC0415

    rotate_log(log_path)  # C19: the log does not grow forever
    try:
        fh = open(log_path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return ""
    sys.stdout = fh
    sys.stderr = fh
    print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} =====")
    return log_path


QUICK_EXIT_SECONDS = 15.0  # a game that ends sooner than this probably handed over to another process
FIND_GAME_SECONDS = 120.0  # how long play looks for that process before giving up (C11: a slow DRM)
LONG_RUN_GRACE_SECONDS = 10.0  # after a long run, how long play still looks for a relaunched game
UI_WINDOW_SECONDS = 5.0  # how long play waits for the window of the interface before it opens the game


class AttachedGame:
    """A game that was already open when ``play`` ran: waited for like a process play started (C11)."""

    def __init__(self, pid: int, alive=None, sleep=None):
        self.pid = pid
        self._alive = alive
        self._sleep = sleep or time.sleep

    def wait(self) -> None:
        alive = self._alive
        if alive is None:
            from .processes import is_running as alive  # noqa: PLC0415 - Windows only
        while alive(self.pid) is not False:  # None (cannot tell) still counts as running
            self._sleep(1.0)


def find_game_pids(process_name: str) -> list[int]:
    """Pids of the running processes called ``process_name`` (the name, without case)."""
    wanted = (process_name or "").casefold()
    if not wanted:
        return []
    return [proc.pid for proc in list_processes() if proc.name.casefold() == wanted]


def wait_for_game(
    proc,
    process_name: str,
    on_new_pid=None,
    *,
    log=print,
    find=None,
    alive=None,
    sleep=None,
    now=None,
) -> None:
    """Wait until the game really ended; blocks.

    ``proc`` is what play started. A launcher or a store protection may start the
    game and exit, and the real game is another process (C11): whenever ``proc``
    ends, look for another process called ``process_name`` and wait for that one
    (``on_new_pid`` is told its pid). After a quick exit (under ``QUICK_EXIT_SECONDS``)
    the search lasts ``FIND_GAME_SECONDS``; after a long run, ``LONG_RUN_GRACE_SECONDS``
    (a game that simply closed ends the play soon). ``find``, ``alive``, ``sleep`` and
    ``now`` are the real ones unless a test gives others.
    """
    if alive is None:
        from .processes import is_running as alive  # noqa: PLC0415 - Windows only
    find = find or find_game_pids
    sleep = sleep or time.sleep
    now = now or time.monotonic
    own = getattr(proc, "pid", None)
    started = now()
    proc.wait()
    lived = now() - started
    quick = lived < QUICK_EXIT_SECONDS
    if quick:
        log(msg("log_play_process_ended", seconds=f"{lived:.0f}", process=process_name))
    deadline = now() + (FIND_GAME_SECONDS if quick else LONG_RUN_GRACE_SECONDS)
    while True:
        try:
            pids = [pid for pid in find(process_name) if pid != own]
        except OSError:  # AP16: no process list this time; ask again on the next turn
            pids = []
        if pids:
            log(msg("log_play_following", process=process_name, pid=pids[0]))
            if on_new_pid is not None:
                on_new_pid(pids[0])
            while alive(pids[0]) is not False:  # None (cannot tell) still counts as running
                sleep(1.0)
            return
        if now() >= deadline:
            break
        sleep(1.0)
    if quick:
        log(msg("log_play_process_lost", process=process_name))


def play_images(slug: str, mod_dir: str, store_file: str, stop, *, log=print, poll: float = 2.0) -> None:
    """Thread of ``play``: translate the textures of this game while its images are turned on.

    It waits for ``images/enabled`` (the interface can turn it on in the middle of a
    session), imports the OCR packages only then, and runs the same loop the
    interface runs for a game (:func:`image_translate.watch`).
    """
    images = os.path.join(mod_dir, "images")
    enabled = os.path.join(images, "enabled")
    while not stop.is_set():
        if not os.path.isfile(enabled):
            if stop.wait(poll):
                return
            continue
        from . import image_worker  # noqa: PLC0415 - imports the OCR packages only now

        outcome = image_worker.run(CONFIG_PATH, slug, mod_dir, store_file, stop, log=log, poll=poll)
        if outcome != "disabled":  # asked to stop, or the OCR packages are not there
            return


def sync_installed_mod(mod_dir: str, mod_source: str = MOD_SOURCE) -> str:
    """Before the game opens, bring its copy of the mod up to the app's (C1.3).

    The game runs a copy of the Lua: after uetl is updated, that copy is the old one.
    ``outdated`` is copied over (only the mod's files: the switches, the ``.ini`` and
    the ``mods.txt`` stay); ``edited`` (a file changed by hand) is left alone and
    said once. Returns the status found. Never stops the game from opening.
    """
    try:
        check = installer.mod_check(mod_dir, mod_source)
        if check["status"] == "outdated":
            installer.update_mod_at(mod_dir, mod_source)
            print(msg("log_play_mod_updated", files=", ".join(check["outdated"])))
        elif check["status"] == "edited":
            print(msg("log_play_mod_edited", files=", ".join(check["edited"])))
        return check["status"]
    except OSError as exc:
        print(msg("log_play_mod_check_failed", error=exc))
        return "error"


def cmd_play(args, cfg) -> int:
    """Opens the game with the bridge running; stops the bridge when the game closes."""
    import copy
    import subprocess as sp

    log_path = _play_log(always=getattr(args, "log_file", False))
    slug, game = pick_game(args, cfg)
    exe = game.get("game_exe") or ""
    if not os.path.isfile(exe):
        print(msg("log_exe_missing", path=exe))
        return 2

    from . import bridge as bridge_mod
    from . import play_state

    stop = threading.Event()
    store_file = store_path(args, cfg)
    mod_dir = resolve_mod_dir(args, cfg)
    sync_installed_mod(mod_dir)
    store = Store.load(store_file)
    before = store.stats()
    translator = None
    make_new = None
    config_changed = None
    already_served = bridge_mod.serving(mod_dir)  # before anything is built that would sit unused
    if not args.no_ai and not already_served:
        # The settings can change while the game runs (the interface writes them): the bridge
        # builds a new translator for this game, whatever profile is current by then. The watch
        # starts before the translator is built, so a save made while it loads is still seen.
        pinned = copy.copy(args)
        pinned.game = slug

        def make_new():
            return make_translator(pinned, config.load(CONFIG_PATH), dry_run=False)

        def signature(current: dict):
            return profiles.translator_signature(current, config.active(current, slug)[1])

        config_changed = config.ConfigWatch(CONFIG_PATH, signature).changed
        # A bad backend setting (e.g. an Opus-MT pair that does not exist) must
        # not stop the game from opening: fall back to collecting texts.
        try:
            translator = make_translator(args, cfg, dry_run=False)
        except Exception as exc:  # noqa: BLE001
            print(msg("log_play_no_translator", error=exc))
        say_if_google(translator)

    def run_bridge():
        try:
            code = bridge_mod.run(
                store_file,
                mod_dir,
                translator=translator,
                poll=0.5,
                stop=stop,
                log=print,
                source_lang=profiles.languages(game)[0],
                scan_key=profiles.image_scan_key(game),
                translate_combos=profiles.translate_combos(game),
                font_fallback=profiles.font_fallback(game),
                make_translator=make_new,
                config_changed=config_changed,
            )
            if code == bridge_mod.EXIT_BUSY:
                print(msg("log_play_other_bridge_keeps"))
        except Exception as exc:  # noqa: BLE001
            print(msg("log_play_bridge_crashed", error=exc))

    thread = images_thread = None
    print(msg("log_play_game", game=slug))
    if already_served:
        # The interface (or another play) runs the bridge and the image loop of this game.
        print(msg("log_play_other_bridge_open"))
    else:
        thread = threading.Thread(target=run_bridge, daemon=True)
        thread.start()
        if translator:
            print(msg("log_play_bridge_translating"))
        else:
            print(msg("log_play_bridge_collecting_no_ai") if args.no_ai else msg("log_play_bridge_collecting"))
        if not args.no_ai:
            images_thread = threading.Thread(
                target=play_images, args=(slug, mod_dir, store_file, stop), kwargs={"log": print}, daemon=True,
            )
            images_thread.start()

    try:
        # Before the interface opens: it starts on the current game. The config may have changed since
        # play started (the UI writes to it): the mark goes in the re-read config, not in the one read
        # at the start.
        with config.edit(CONFIG_PATH) as latest:
            config.mark_game_used(latest, slug)
    except (OSError, KeyError) as exc:  # KeyError: the profile was deleted meanwhile
        print(msg("log_play_recent_failed", error=exc))

    if not getattr(args, "no_ui", False):
        from . import single_instance

        # The interface first, and the game once its window is up. A window that shows up after the one
        # of the game takes the front from it, in the middle of its loading (see game_window), and
        # leaves it behind.
        single_instance.open_ui(wait=UI_WINDOW_SECONDS)

    process_name = game.get("process") or os.path.basename(exe)
    open_already = find_game_pids(process_name)
    if open_already:
        # C11: a second copy of the game is not opened; the bridge serves the one that is open.
        print(msg("log_play_already_open", pid=open_already[0]))
        proc = AttachedGame(open_already[0])
    else:
        try:
            proc = sp.Popen([exe], cwd=os.path.dirname(exe))
        except OSError as exc:
            stop.set()
            print(msg("log_play_open_failed", error=exc))
            return 2

    status_path = ""
    if not already_served:
        try:
            status_path = play_state.write(
                slug, proc.pid, os.getpid(), "translating" if translator else "collect only", log_path,
                config_file=CONFIG_PATH,
            )
        except OSError as exc:
            print(msg("log_play_register_failed", error=exc))

    from . import game_window

    # A window that takes the front while the game loads can leave every button of it dead.
    threading.Thread(target=game_window.keep_clickable, args=(exe, stop), kwargs={"log": print}, daemon=True).start()

    def adopt_pid(pid: int) -> None:
        """The game relaunched itself: the interface must look for the new process."""
        if status_path:
            try:
                play_state.update(status_path, game_pid=pid)
            except (OSError, ValueError) as exc:
                print(msg("log_play_update_failed", error=exc))

    print(msg("log_play_opened"))
    try:
        wait_for_game(proc, process_name, adopt_pid, log=print)
    except KeyboardInterrupt:
        print()
        print(msg("log_play_stopping"))
    finally:
        stop.set()
        for worker in (thread, images_thread):
            if worker is not None:
                worker.join(timeout=6)
        bridge_mod.close_translator(translator)
        if status_path:
            try:
                play_state.remove(status_path)
            except OSError as exc:
                print(msg("log_play_cleanup_failed", error=exc))

    after = Store.load(store_file).stats()
    print(msg("log_play_session_end", count=after["translated"] - before["translated"],
              pending=after["pending"], total=after["total"]))
    return 0


def cmd_bridge(args, cfg) -> int:
    from . import bridge, game_window

    mod_dir = resolve_mod_dir(args, cfg)
    if not os.path.isdir(mod_dir):
        print(f"[warn] the mod folder does not exist yet: {mod_dir}")
        print("        run 'python uetl.py setup --game-dir <folder>' with the game closed.")
    translator = None
    if not args.no_ai:
        translator = build_translator(args, cfg, dry_run=args.fake_ai)
        if translator is None:
            return 2
        say_if_google(translator)
        url = getattr(translator, "url", "")
        model = getattr(translator, "model", "") or "default model"
        print(f"[ai] {url} ({model})" if url else f"[ai] {model}")
    else:
        print("[ai] off: only collects texts and exports the cache")
    game = pick_game(args, cfg)[1]
    finished = threading.Event()
    if not args.once:
        # A window that takes the front while the game loads can leave every button of it dead.
        threading.Thread(target=game_window.keep_clickable, args=(game.get("game_exe") or "", finished),
                         kwargs={"log": print}, daemon=True).start()
    try:
        return bridge.run(
            store_path(args, cfg),
            mod_dir,
            translator=translator,
            poll=args.poll,
            once=args.once,
            limit=args.limit,
            source_lang=profiles.languages(game)[0],
            scan_key=profiles.image_scan_key(game),
            translate_combos=profiles.translate_combos(game),
            font_fallback=profiles.font_fallback(game),
        )
    except KeyboardInterrupt:
        print("\n[bridge] stopped")
        return 0
    finally:
        finished.set()


# ------------------------------------------------------------------------ main
def build_parser() -> argparse.ArgumentParser:
    # allow_abbrev=False: an abbreviation was taken as another option ("setup --game X" ran as --game-dir X)
    p = argparse.ArgumentParser(prog="uetl", description="Unreal Engine game translation via UE4SS + local AI",
                                allow_abbrev=False)
    sub = p.add_subparsers(dest="cmd", required=True)

    def command(name: str, **kwargs) -> argparse.ArgumentParser:
        return sub.add_parser(name, allow_abbrev=False, **kwargs)

    def common(sp):
        sp.add_argument("--game", help="game profile (see 'uetl games')")
        sp.add_argument("--store", help="translations file (.json)")
        sp.add_argument("--api-url", help="AI server endpoint")
        sp.add_argument("--model", help="model")

    sp = command("setup", help="detects the game, installs UE4SS and creates the profile")
    sp.add_argument("--game-dir", required=True, help="game root folder")
    sp.add_argument("--exe", help="specific executable (if the detection gets it wrong)")
    sp.add_argument("--name", help="profile name (default: the project folder)")
    sp.add_argument("--no-install", action="store_true", help="only creates the profile")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_setup)

    sp = command("detect", help="shows which executable/engine was detected")
    sp.add_argument("--game-dir", required=True)
    sp.set_defaults(func=cmd_detect)

    sp = command("games", help="lists the configured games")
    sp.set_defaults(func=cmd_games)

    sp = command("use", help="chooses the current game")
    sp.add_argument("slug")
    sp.set_defaults(func=cmd_use)

    sp = command("find", help="lists candidate processes")
    sp.add_argument("--game")
    sp.add_argument("--name")
    sp.set_defaults(func=cmd_find)

    sp = command("install", help="installs UE4SS and the mod in the game")
    sp.add_argument("--exe", help="the game's executable")
    sp.add_argument("--game")
    sp.add_argument("--mod-only", action="store_true", help="only reinstalls/updates the mod")
    sp.add_argument("--replace-ue4ss", action="store_true",
                    help="replaces a UE4SS that uetl did not install with uetl's version "
                         "(copies the old files first; 'ue4ss restore' undoes it)")
    sp.add_argument("--latest-ue4ss", action="store_true",
                    help="uses the latest UE4SS version on GitHub instead of the version tested with uetl")
    sp.add_argument("--dry-run", action="store_true")
    sp.set_defaults(func=cmd_install)

    sp = command("ue4ss", help="turns the UE4SS injector on/off (to isolate a crash); restore puts the old UE4SS back")
    sp.add_argument("state", choices=["on", "off", "status", "restore"])
    sp.add_argument("--game")
    sp.set_defaults(func=cmd_ue4ss)

    sp = command("mod", help="turns only the uetl_translator mod on/off")
    sp.add_argument("state", choices=["on", "off", "status"])
    sp.add_argument("--game")
    sp.set_defaults(func=cmd_mod)

    sp = command("bridge", help="links the Lua mod to the local AI (collect + translate + cache)")
    common(sp)
    sp.add_argument("--mod-dir", help="mod folder inside the game")
    sp.add_argument("--poll", type=float, default=0.4)
    sp.add_argument("--batch", type=int, default=0, help="texts per request (0 = use the config)")
    sp.add_argument("--no-ai", action="store_true", help="only collects and exports, without calling the AI")
    sp.add_argument("--fake-ai", action="store_true", help="fake translation (no network)")
    sp.add_argument("--limit", type=int, default=0, help="maximum texts per run")
    sp.add_argument("--once", action="store_true", help="process once and exit")
    sp.set_defaults(func=cmd_bridge)

    sp = command("play", help="opens the game with the bridge on (used by the shortcut)")
    sp.add_argument("--game")
    sp.add_argument("--store")
    sp.add_argument("--api-url")
    sp.add_argument("--model")
    sp.add_argument("--no-ai", action="store_true", help="only collects during the game")
    sp.add_argument("--no-ui", action="store_true",
                    help="does not open the UI along with it (it opens by default, if not already open)")
    sp.add_argument("--log-file", action="store_true",
                    help="writes the output to uetl-play.log even with a console (the UI uses it)")
    sp.set_defaults(func=cmd_play)

    sp = command("translate", help="translates the pending texts with the local AI")
    common(sp)
    sp.add_argument("--dry-run", action="store_true", help="does not call the AI, generates a fake translation")
    sp.add_argument("--limit", type=int, default=0)
    sp.set_defaults(func=cmd_translate)

    sp = command("selftest", help="tests OCR and Opus-MT (use after a build)")
    sp.set_defaults(func=cmd_selftest)

    sp = command("prune", help="shows (and with --apply deletes) the typing animation fragments")
    sp.add_argument("--game")
    sp.add_argument("--store")
    sp.add_argument("--mod-dir", help="mod folder inside the game (to export cache.lua)")
    sp.add_argument("--apply", action="store_true", help="deletes the fragments (copies translations.json first)")
    sp.set_defaults(func=cmd_prune)

    sp = command("stats", help="summary of the translations file")
    sp.add_argument("--game")
    sp.add_argument("--store")
    sp.add_argument("--show-pending", type=int, default=0)
    sp.set_defaults(func=cmd_stats)

    return p


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        pass
    args = build_parser().parse_args(argv)
    try:
        cfg = load_config()  # inside the try: a broken uetl.config.json is one line, not a traceback (C3)
        return args.func(args, cfg)
    # StoreError / ConfigError: translations.json / uetl.config.json cannot be read (the text says where)
    except (OSError, StoreError, config.ConfigError) as exc:
        print(f"[error] {exc}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
