"""Tests of the UI backend (block 7 of PLANO_MELHORIAS: AP1-AP24), without opening a window.

``test_gui.py`` covers the whole API; the block 7 cases live here, each with its item id.
Nothing uses the network, a real Ollama, an installed game or the real ``uetl.config.json``: the servers
are fake and local (random port on 127.0.0.1) and each case has its own folder in ``_tmp_gui_api``.
"""
from __future__ import annotations

import http.server
import json
import os
import shutil
import socket
import sys
import threading
import time
import types
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tests", "_tmp_gui_api")
sys.path.insert(0, ROOT)
# nothing here may touch the real models folder or the real config
os.environ["UETL_MODELS"] = os.path.join(TMP, "_models")
os.environ["UETL_CONFIG"] = os.path.join(TMP, "_default", "uetl.config.json")

from uetl import config  # noqa: E402
from uetl.gui.api import Api  # noqa: E402

failures: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}{'' if cond else '  ' + detail}")
    if not cond:
        failures.append(label)


def make_game(root: str, project: str, exe_name: str) -> str:
    win64 = os.path.join(root, project, "Binaries", "Win64")
    os.makedirs(win64, exist_ok=True)
    exe = os.path.join(win64, exe_name)
    with open(exe, "wb") as fh:
        fh.write(b"MZ" + b"\0" * 4096)
    return exe


def make_api(folder: str, backend: str = "google", url: str = "", mod: bool = True):
    """An Api over a temp config with one profile, ``mygame``; returns (api, root, cfg_path, exe)."""
    root = os.path.join(TMP, folder)
    shutil.rmtree(root, ignore_errors=True)
    os.makedirs(root)
    exe = make_game(root, "MyGame", "MyGame-Win64-Shipping.exe")
    cfg_path = os.path.join(root, "uetl.config.json")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(cfg, "mygame", {
        "game_exe": exe,
        "process": "MyGame-Win64-Shipping.exe",
        "engine": "5.2",
        "store": os.path.join(root, "profiles", "mygame", "translations.json"),
        "lang": "en",
    })
    cfg["api"]["backend"] = backend
    if url:
        cfg["api"]["url"] = url
    config.save(cfg_path, cfg)
    api = Api(cfg_path)
    if mod:
        mod_dir = api._mod_dir("mygame")
        os.makedirs(os.path.join(mod_dir, "scripts"), exist_ok=True)
        with open(os.path.join(mod_dir, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
            fh.write("-- mod\n")
    return api, root, cfg_path, exe


def closed_port() -> int:
    """A port of 127.0.0.1 that nothing listens on (bound once, then released)."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class FakeOllama:
    """A tiny Ollama on 127.0.0.1 only (a random port): /api/version, /api/tags, /api/ps."""

    def __init__(self, answers: dict | None = None) -> None:
        seen = self.seen = []
        table = {"/api/version": {"version": "9.9.9"}, "/api/tags": {"models": []}, "/api/ps": {"models": []}}
        table.update(answers or {})

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self) -> None:
                seen.append(self.path)
                body = table.get(self.path)
                data = json.dumps(body or {}).encode("utf-8")
                self.send_response(200 if body is not None else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = _answer  # noqa: N815
            do_POST = _answer  # noqa: N815

            def log_message(self, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


# ---------------------------------------------------------------------------------------- AP1
def check_ollama_off_is_fast() -> None:
    """AP1: with nothing listening, the Ollama calls answer in well under a second, and say "refused"."""
    print("== AP1. Ollama off answers quickly ==")
    port = closed_port()
    api, _root, _cfg, _exe = make_api("ap1", backend="ollama", url=f"http://127.0.0.1:{port}/api/generate")
    started = time.perf_counter()
    status = api.ollama_status()
    took = time.perf_counter() - started
    check(status.get("running") is False and took < 1.0, f"ollama_status off in {took:.2f}s (< 1 s)", str(status))
    check("refused" in str(status.get("error")).lower() or status.get("error_code") == "net_refused",
          "and the error is still 'refused' (net_error classifies it)", str(status))
    api._forget_ollama_off()
    started = time.perf_counter()
    home = api.home_state("mygame")
    took = time.perf_counter() - started
    check(home.get("ok") is True and home["translator"]["problem"] == "ollama_off" and took < 1.0,
          f"home_state off in {took:.2f}s with problem ollama_off", str(home.get("translator")))
    # remembered: the next calls do not probe again
    with patch("uetl.ollama_admin.listening_address", side_effect=AssertionError("probed again")):
        again = api.ollama_status()
    check(again.get("running") is False, "a second call within the memory window does not probe", str(again))
    # ollama_start forgets it (what it started is asked for real)
    api._forget_ollama_off()
    check(not api._ollama_off, "the memory can be forgotten")

    api2, _r, _c, _e = make_api("ap1b", backend="ollama", url=f"http://localhost:{port}")
    started = time.perf_counter()
    status = api2.ollama_status()
    took = time.perf_counter() - started
    check(status.get("running") is False and took < 1.0, f"localhost url, port closed: {took:.2f}s (< 1 s)", str(status))

    server = FakeOllama()
    try:
        api3, _r, _c, _e = make_api("ap1c", backend="ollama", url=f"http://localhost:{server.port}/api/generate")
        status = api3.ollama_status()
        check(status.get("running") is True and status.get("version") == "9.9.9",
              "a server on 127.0.0.1 only is still found through a localhost url", str(status))
        listing = api3.list_models()
        check(listing.get("ok") is True, "and list_models works through it", str(listing))
    finally:
        server.close()


# ---------------------------------------------------------------------------------------- AP2
def check_shutdown_after_window() -> None:
    """AP2: run() cleans up on the main thread right after webview.start(), once."""
    print("== AP2. closing the window shuts down Ollama ==")
    from uetl import single_instance  # noqa: PLC0415
    from uetl.gui import app, webview2  # noqa: PLC0415

    order: list[str] = []
    _api, _root, cfg_path, _exe = make_api("ap2")

    class CountingApi(Api):
        def __init__(self, *_a, **_kw):
            super().__init__(cfg_path)

        def _shutdown(self):
            order.append("shutdown")
            super()._shutdown()

    class Events:
        def __init__(self) -> None:
            self.loaded = self.closed = self

        def __iadd__(self, _handler):
            return self

    window = types.SimpleNamespace(events=Events())
    fake = types.ModuleType("webview")
    fake.create_window = lambda *a, **kw: window
    fake.start = lambda *a, **kw: order.append("start")
    dom = types.ModuleType("webview.dom")
    dom.DOMEventHandler = lambda *a, **kw: None
    with patch.dict(sys.modules, {"webview": fake, "webview.dom": dom}), \
            patch.object(app, "Api", CountingApi), \
            patch.object(webview2, "installed", lambda: True), \
            patch.object(single_instance, "claim_ui", lambda: True):
        code = app.run()
    check(code == 0 and order == ["start", "shutdown"], "start(), then _shutdown once", str(order))

    api, _root, _cfg, _exe = make_api("ap2b")
    killed: list[int] = []

    class Proc:
        pid = 4242

        def poll(self):
            return None

    api._ollama_proc = Proc()
    api._kill_pid = lambda pid: killed.append(pid) or [pid]
    api._shutdown()
    api._shutdown()
    check(killed == [4242], "two calls end the Ollama once", str(killed))


# ---------------------------------------------------------------------------------------- AP3
def _api_in(folder_name: str):
    """An Api whose game lives in a folder with this exact name (quotes and all)."""
    root = os.path.join(TMP, "ap3", folder_name)
    os.makedirs(root, exist_ok=True)
    exe = make_game(root, "MyGame", "MyGame-Win64-Shipping.exe")
    cfg_path = os.path.join(root, "uetl.config.json")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(cfg, "mygame", {"game_exe": exe, "process": "MyGame-Win64-Shipping.exe",
                                    "store": os.path.join(root, "translations.json"), "lang": "en"})
    config.save(cfg_path, cfg)
    return Api(cfg_path)


def check_shortcut_quotes() -> None:
    """AP3: a shortcut in a folder with ’ and ' is made and removed; a crafted name runs nothing."""
    print("== AP3. shortcut with quotes in the path ==")
    if os.name != "nt":
        print("  (only on Windows)")
        return
    api = _api_in("Tom’s ‘Game’ it's")
    made = api.create_shortcut("mygame")
    lnk = made.get("path") or ""
    check(made.get("ok") is True and os.path.isfile(lnk), "the shortcut is made with ’ ‘ and ' in the path", str(made))
    game = api._game("mygame")[1]
    check(api._remove_uetl_shortcut("mygame", game) == "removed" and not os.path.exists(lnk),
          "and removed again (it is recognised as uetl's)", lnk)

    mark = os.path.join(ROOT, "uetl_ap3_mark")
    if os.path.exists(mark):
        os.remove(mark)
    api = _api_in("x’;New-Item -ItemType File uetl_ap3_mark;‘y")
    made = api.create_shortcut("mygame")
    check(not os.path.exists(mark), "a folder name that closes the quote does not run a command", str(made))
    check(made.get("ok") is True and os.path.isfile(made.get("path") or ""), "and the shortcut is made", str(made))
    if os.path.exists(mark):
        os.remove(mark)

    target_exe, args, command = api._play_command("mygame")
    check(args == __import__("subprocess").list2cmdline(command[1:]),
          "the shortcut arguments are the play command, quoted by list2cmdline", args)


_MAKE_LNK_PS = (  # a shortcut made outside uetl (the player's, or one of an older uetl)
    "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:UETL_LNK);"
    "$s.TargetPath=$env:UETL_TARGET;$s.Arguments=$env:UETL_ARGS;$s.Description=$env:UETL_DESCRIPTION;$s.Save()"
)


def check_shortcut_language() -> None:
    """Fase 8.5: the shortcut is named in the window's language; the old ones of the profile go, in any language."""
    print("== F8.5. the shortcut in the window's language ==")
    names = (Api._shortcut_name('a<b>:c"/d\\e|f?g*. '), Api._shortcut_name("  "), Api._shortcut_name("CON"),
             Api._shortcut_name("nul.txt"), Api._shortcut_name("x" * 200), Api._shortcut_name("Jogar\ttraduzido"))
    check(names == ("abcdefg", "Play translated", "Play translated", "Play translated", "x" * 80, "Jogartraduzido"),
          "the name is cleaned for a Windows file (characters, end, reserved names, length)", str(names))
    check(Api._shortcut_description("Jogar com tradução automática (UETranslator)")
          == "Jogar com tradução automática (UETranslator)"
          and Api._shortcut_description("Jogar com tradução automática (uetl)") == "Jogar com tradução automática (uetl)"
          and Api._shortcut_description("Spielen") == "Spielen (UETranslator)"
          and Api._shortcut_description("") == Api.SHORTCUT_DESCRIPTION == "Play with automatic translation (UETranslator)",
          "the comment always names the app (that is how the sweep knows its shortcuts; uetl in the older ones)")
    if os.name != "nt":
        print("  (only on Windows)")
        return
    api = _api_in("f8 shortcut (EU)")
    cfg_path = api.config_path
    cfg = config.load(cfg_path)
    game = dict(cfg["games"]["mygame"])
    config.add_game(cfg, "mygame2", dict(game, store=os.path.join(os.path.dirname(cfg_path), "t2.json")))
    config.save(cfg_path, cfg)
    folder = api._shortcut_folder(game)
    for name in os.listdir(folder):  # a run before this one
        if name.lower().endswith(".lnk"):
            os.remove(os.path.join(folder, name))
    target_exe, _args, _cmd = api._play_command("mygame")

    def make(name, args, description):
        api._run_shortcut_script(_MAKE_LNK_PS, {"lnk": os.path.join(folder, name), "target": target_exe,
                                                "args": args, "description": description})

    def links():
        return sorted(name for name in os.listdir(folder) if name.lower().endswith(".lnk"))

    def args_of(name):
        return api._read_shortcut(os.path.join(folder, name))["arguments"]

    from uetl.gui.api.core import HERE  # noqa: PLC0415 - the working folder of the shortcut

    with patch.object(Api, "_shortcut_folder", staticmethod(lambda _game: os.path.join(folder, "no such folder"))):
        lost = api.create_shortcut("mygame", "Play translated", "Play with automatic translation (UETranslator)")
    check(lost.get("ok") is False and lost.get("error"),
          "a shortcut that could not be saved is an error, not 'Shortcut created'", str(lost))

    make("Notes.lnk", "", "my notes")  # the player's, of nothing of uetl
    make("Mine.lnk", "uetl.py play --game mygame", "my own way to open it")  # the player's, of this profile
    make("Other game.lnk", "uetl.py play --game mygame2", "Play with automatic translation (UETranslator)")
    # Fase 7, made before the app was called UETranslator: its comment says uetl, and it is still replaced
    make("Jogar traduzido.lnk", "uetl.py play --game mygame", "Play with automatic translation (uetl)")
    make("Old en.lnk", "uetl.py play --game mygame", "Play with automatic translation (uetl)")

    pt = api.create_shortcut("mygame", "Jogar traduzido", "Jogar com tradução automática (UETranslator)")
    check(pt.get("ok") is True and os.path.basename(pt.get("path", "")) == "Jogar traduzido.lnk",
          "a shortcut made in pt-BR is named in pt-BR", str(pt))
    check("Old en.lnk" not in links() and "Mine.lnk" in links(),
          "an older shortcut of this profile, whose comment says uetl, is still recognized and replaced", str(links()))
    en = api.create_shortcut("mygame", "Play translated", "Play with automatic translation (UETranslator)")
    check(en.get("ok") is True and links() == ["Mine.lnk", "Notes.lnk", "Other game.lnk", "Play translated.lnk"],
          "made again in English: only Play translated.lnk is left of this profile; the player's and the "
          "other profile's stay", str(links()))
    check(args_of("Other game.lnk").endswith("play --game mygame2") and args_of("Mine.lnk").endswith("--game mygame"),
          "...and they are untouched")
    before = links()
    failed = types.SimpleNamespace(returncode=1, stdout="", stderr="boom")
    with patch.object(api, "_run_shortcut_script", lambda *_a, **_k: failed):
        broken = api.create_shortcut("mygame", "Jogar traduzido", "Jogar com tradução automática (uetl)")
    check(broken.get("ok") is False and links() == before,
          "a shortcut that could not be made leaves the old one where it was", f"{broken} {links()}")

    other = api.create_shortcut("mygame2", "Play translated", "Play with automatic translation (UETranslator)")
    check(other.get("ok") is True and os.path.basename(other.get("path", "")) == "Play translated (mygame2).lnk"
          and "Other game.lnk" not in links() and args_of("Play translated.lnk").endswith("play --game mygame"),
          "a second profile of the same folder does not overwrite the first one's shortcut: its name has the profile",
          str(other) + " " + str(links()))

    # Languages outside the machine's ANSI code page (WScript.Shell alone cannot save or read these names)
    for name, description in (("翻译模式游玩", "使用自动翻译游玩（UETranslator）"), ("번역된 상태로 플레이", "자동 번역으로 플레이 (UETranslator)"),
                              ("Играть с переводом", "Играть с автоматическим переводом (UETranslator)")):
        made = api.create_shortcut("mygame", name, description)
        link = api._read_shortcut(made.get("path") or os.path.join(folder, "missing.lnk")) \
            if os.path.isfile(made.get("path") or "") else {}
        check(made.get("ok") is True and os.path.basename(made.get("path", "")) == name + ".lnk"
              and link.get("arguments", "").endswith("play --game mygame") and link.get("description") == description
              and link.get("workdir") == HERE
              and links() == sorted(["Mine.lnk", "Notes.lnk", "Play translated (mygame2).lnk", name + ".lnk"]),
              f"a shortcut named in {name}: that exact name, its arguments and comment, the one before it gone",
              f"{made} {link} {links()}")
    check(not [n for n in os.listdir(folder) if n.startswith("uetl-")], "no temporary file is left in the folder",
          str(os.listdir(folder)))

    make("Spiel übersetzt.lnk", "uetl.py play --game mygame", "Mit automatischer Übersetzung spielen (uetl)")
    read_only = os.path.join(folder, "Spiel übersetzt.lnk")
    os.chmod(read_only, 0o444)
    try:
        removed = api._remove_uetl_shortcut("mygame", game)
    except OSError as exc:  # the profile delete turns it into a warning; here it is the failure
        removed = f"error: {exc}"
    finally:
        if os.path.exists(read_only):  # left behind, it would stop the cleanup of the test folder
            os.chmod(read_only, 0o666)
    check(removed == "removed" and links() == ["Mine.lnk", "Notes.lnk", "Play translated (mygame2).lnk"],
          "removing the game deletes its shortcuts in any language (a read-only one too), and only them",
          f"{removed} {links()}")
    check(api._remove_uetl_shortcut("mygame", game) == "preserved",
          "...then only the player's own shortcut of this profile is left: 'preserved' (the warning)")


# ---------------------------------------------------------------------------------------- AP4
def check_reads_wait_out_writers() -> None:
    """AP4: config.load, Store.load and play_state.read never fail while another thread swaps the file."""
    print("== AP4. reading during a write ==")
    from uetl import fileio, play_state  # noqa: PLC0415
    from uetl.store import Store  # noqa: PLC0415

    _api, root, cfg_path, _exe = make_api("ap4")
    store_path = os.path.join(root, "store.json")
    with Store.edit(store_path) as store:
        for number in range(1500):
            store.ensure(f"テキスト{number}")
    store_text = open(store_path, encoding="utf-8").read()
    cfg_text = open(cfg_path, encoding="utf-8").read()
    marker = play_state.write("mygame", 1, 2, "translating", config_file=cfg_path)
    marker_text = open(marker, encoding="utf-8").read()

    stop = threading.Event()

    def writer(path: str, text: str) -> None:
        while not stop.is_set():
            try:
                fileio.write_atomic(path, text)
            except OSError:
                pass  # the writer gives up after its own retries; only the readers are under test

    errors: dict[str, list[str]] = {"config": [], "store": [], "marker": []}
    reads = {"config": 0, "store": 0, "marker": 0}

    def reader(name: str, fn) -> None:
        while not stop.is_set():
            try:
                if fn() is None:
                    errors[name].append("None")
                reads[name] += 1
            except Exception as exc:  # noqa: BLE001
                errors[name].append(f"{type(exc).__name__}: {exc}")

    threads = [
        threading.Thread(target=writer, args=(cfg_path, cfg_text)),
        threading.Thread(target=writer, args=(store_path, store_text)),
        threading.Thread(target=writer, args=(marker, marker_text)),
        threading.Thread(target=reader, args=("config", lambda: config.load(cfg_path))),
        threading.Thread(target=reader, args=("store", lambda: Store.load(store_path))),
        threading.Thread(target=reader, args=("marker", lambda: play_state.read(marker))),
    ]
    for thread in threads:
        thread.start()
    time.sleep(2.5)
    stop.set()
    for thread in threads:
        thread.join(10)
    for name in ("config", "store", "marker"):
        check(not errors[name] and reads[name] > 0,
              f"{name}: {reads[name]} reads while it was being replaced, none failed",
              f"{len(errors[name])} failures, first: {errors[name][:1]}")
    play_state.remove(marker)


# ----------------------------------------------------------------------------------- AP5, AP18
def check_import_and_export_cache() -> None:
    """AP5: a CSV import is kept when cache.lua cannot be written. AP18: "Re-export cache" works under the lock."""
    print("== AP5/AP18. CSV import and cache re-export ==")
    from uetl import bridge as bridge_mod  # noqa: PLC0415
    from uetl import store as store_mod  # noqa: PLC0415
    from uetl.store import Store  # noqa: PLC0415

    api, _root, _cfg, _exe = make_api("ap5")
    store_path = api._store_path("mygame")
    with Store.edit(store_path) as store:
        for text in ("こんにちは", "さようなら", "ありがとう"):
            store.ensure(text)
    ids = [store_mod.make_id(text) for text in ("こんにちは", "さようなら", "ありがとう")]
    sources = {e.id: e.source for e in Store.load(store_path).entries.values()}
    lines = ["id,original,translation"] + [f"{i},{sources[i]},T{n}" for n, i in enumerate(ids)]

    def locked(*_a, **_kw):
        raise PermissionError(13, "the game holds cache.lua")

    with patch.object(bridge_mod, "export_cache", locked):
        result = api.import_translations("mygame", "\n".join(lines))
    saved = Store.load(store_path)
    check(result.get("ok") is True and result.get("updated") == 3 and result.get("cache_exported") is False,
          "the import answers ok, with cache_exported False", str(result))
    check(all(saved.entries[i].target == f"T{n}" for n, i in enumerate(ids)),
          "and the store keeps the 3 imported rows", str({i: saved.entries[i].target for i in ids}))

    inside: list[bool] = []
    real_export = bridge_mod.export_cache

    def spy(store, mod_dir):
        key = os.path.normcase(os.path.abspath(store_path))
        inside.append(key in getattr(store_mod._HELD, "stores", {}))
        return real_export(store, mod_dir)

    with patch.object(bridge_mod, "export_cache", spy):
        result = api.export_cache("mygame")
    check(result.get("ok") is True and result.get("ready") == 3, "re-export answers with the 3 translations", str(result))
    check(inside == [True], "and writes cache.lua from inside Store.edit (under the store lock)", str(inside))


# ---------------------------------------------------------------------------------------- AP6
def check_broken_store_panel() -> None:
    """AP6: a broken translations.json leaves the panel drawable and bridge_start says why."""
    print("== AP6. broken translations.json ==")
    api, _root, _cfg, _exe = make_api("ap6")
    store_path = api._store_path("mygame")
    os.makedirs(os.path.dirname(store_path), exist_ok=True)
    with open(store_path, "w", encoding="utf-8") as fh:
        fh.write('{"entries": [ {"id": ')
    home = api.home_state("mygame")
    check(home.get("ok") is True and "install" in home and "translator" in home,
          "home_state still answers with the installation and the translator", str(home)[:300])
    check(bool(home.get("store_error")) and home.get("stats", {}).get("total", 0) == 0,
          "with the store error and zeroed stats", str((home.get("store_error"), home.get("stats"))))
    status = api.status("mygame")
    check(status.get("ok") is True and bool(status.get("store_error")),
          "status answers too, with the store error", str(status.get("store_error")))
    started = api.bridge_start("mygame")
    check(started.get("ok") is False and "JSON" in str(started.get("error")) and not api.bridge_running,
          "bridge_start refuses with the store error instead of a bridge that dies", str(started))


# ----------------------------------------------------------------------------------- AP7
def check_marker_pid_reuse() -> None:
    """AP7: a marker whose play pid now belongs to another process is stale."""
    print("== AP7. marker with a reused PID ==")
    from uetl import play_state, processes  # noqa: PLC0415

    _api, _root, cfg_path, _exe = make_api("ap7")
    own = os.getpid()
    marker = play_state.write("mygame", 1, own, "translating", config_file=cfg_path)
    data = json.load(open(marker, encoding="utf-8"))
    check(data.get("play_started") == processes.start_time(own) and data["play_started"],
          "the marker records when the play process was created", str(data))
    check([m.slug for m in play_state.active(cfg_path)] == ["mygame"], "its own process: active")

    with patch.object(play_state, "start_time", lambda pid: data["play_started"] + 1):
        found = play_state.active(cfg_path)
    check(found == [] and not os.path.exists(marker), "same pid, another creation time: stale and removed",
          str(found))

    marker = play_state.write("mygame", 1, own, "translating", config_file=cfg_path)
    with patch.object(play_state, "start_time", lambda pid: None):
        check(len(play_state.active(cfg_path)) == 1, "Windows will not say: the marker stays")
    payload = json.load(open(marker, encoding="utf-8"))
    payload.pop("play_started")
    with open(marker, "w", encoding="utf-8") as fh:
        json.dump(payload, fh)
    check(len(play_state.active(cfg_path)) == 1, "an older marker (no creation time) keeps today's rule")
    play_state.remove(marker)


# ---------------------------------------------------------------------------------- AP16, AP22
def check_process_list() -> None:
    """AP16: a failed process snapshot is an error, not "no game". AP22: one rule for "the game is open"."""
    print("== AP16/AP22. process list and 'is the game open?' ==")
    from uetl import processes  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415
    from uetl.processes import ProcessInfo  # noqa: PLC0415

    with patch.object(processes.k32, "CreateToolhelp32Snapshot", lambda *_a: processes.INVALID_HANDLE_VALUE):
        try:
            processes.list_processes()
            raised = False
        except OSError:
            raised = True
    check(raised, "list_processes raises OSError when Windows gives no snapshot")
    check(len(processes.list_processes()) > 1, "and lists the processes normally")

    api, _root, _cfg, exe = make_api("ap16")

    def broken():
        raise OSError("no snapshot")

    with patch.object(api_mod, "list_processes", broken):
        home = api.home_state("mygame")
        check(home.get("ok") is True and home.get("game_running") is False,
              "home_state still answers when the list fails", str(home)[:200])
        launched = api.launch_game("mygame")
        check(launched.get("ok") is False and "no snapshot" in str(launched.get("error")),
              "launch_game refuses instead of reading 'closed'", str(launched))
        check(api._game_is_running(api._game("mygame")[1]) is None, "the state is 'unknown'")

    # a profile whose process is not its .exe: every check sees it under either name
    with config.edit(api.config_path) as cfg:
        cfg["games"]["mygame"]["process"] = "MyGameReal.exe"
    for running_name in ("MyGameReal.exe", "MyGame-Win64-Shipping.exe"):
        with patch.object(api_mod, "list_processes", lambda: [ProcessInfo(77, running_name)]):
            game = api._game("mygame")[1]
            home = api.home_state("mygame")
            launched = api.launch_game("mygame")
            action = api._profile_action_error(game)
        check(home.get("game_running") is True, f"{running_name} running: the panel sees the game open")
        check(launched.get("ok") is False and launched.get("error_code") == "game_running",
              f"{running_name} running: Play refuses", str(launched))
        check(bool(action), f"{running_name} running: removing the mod refuses", action)


# ---------------------------------------------------------------------------------------- AP8
def check_no_second_launch() -> None:
    """AP8: with a live play process, or while the game is opening, Play and the bridge refuse."""
    print("== AP8. opening the game twice ==")
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _root, _cfg, _exe = make_api("ap8")

    class Alive:
        pid = 999

        def poll(self):
            return None

    with patch.object(api_mod, "list_processes", lambda: []):  # the game is between two processes
        api._play_processes["mygame"] = Alive()
        launched = api.launch_game("mygame")
        check(launched.get("ok") is False and launched.get("error_code") == "bridge_play_running",
              "Play refuses while the play process of the game is alive", str(launched))
        bridge = api.bridge_start("mygame", collect_only=True)
        check(bridge.get("ok") is False and bridge.get("error_code") == "bridge_play_running"
              and not api.bridge_running, "and so does the bridge", str(bridge))
        api._play_processes.clear()
        api._opening["mygame"] = time.monotonic() + 30
        bridge = api.bridge_start("mygame", collect_only=True)
        check(bridge.get("ok") is False and bridge.get("error_code") == "game_opening" and not api.bridge_running,
              "the bridge refuses while the game is opening", str(bridge))


# ---------------------------------------------------------------------------------------- AP9
def check_play_log_from_button() -> None:
    """AP9: the play started by the Play button writes uetl-play.log even with a stdout."""
    print("== AP9. log of the play opened by the button ==")
    import io  # noqa: PLC0415

    from uetl import cli  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, root, _cfg, _exe = make_api("ap9")
    seen: list[list[str]] = []

    class Proc:
        pid = 1234

        def poll(self):
            return None

    def fake_popen(command, **_kw):
        seen.append(list(command))
        return Proc()

    with patch.object(api_mod, "list_processes", lambda: []), \
            patch("uetl.gui.api.play.subprocess.Popen", fake_popen):
        launched = api.launch_game("mygame")
    check(launched.get("ok") is True and seen and seen[0][-2:] == ["--no-ui", "--log-file"],
          "Play starts 'play --no-ui --log-file'", str(seen))

    old_out, old_err = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = io.StringIO()
    try:
        with patch.object(cli, "HERE", root):
            path = cli._play_log(always=True)
            print("ap9 line")
        log_out = sys.stdout
    finally:
        sys.stdout, sys.stderr = old_out, old_err
    log_out.close()
    text = open(os.path.join(root, "uetl-play.log"), encoding="utf-8").read() if path else ""
    check(path.endswith("uetl-play.log") and "ap9 line" in text,
          "with --log-file the output goes to uetl-play.log even when there is a stdout", repr(text))
    with patch.object(cli, "HERE", root):
        check(cli._play_log() == "", "without it, a console keeps its output (as before)")
    args = cli.build_parser().parse_args(["play", "--no-ui", "--log-file"])
    check(args.log_file is True, "the parser knows --log-file")


# ----------------------------------------------------------------------------------- AP11, AP12
def check_deferred_unload_outside_lock() -> None:
    """AP11: a deferred unload born in set_settings gets its timer. AP12: no network under the lock; give up."""
    print("== AP11/AP12. deferred model unload ==")
    from uetl.gui import api as api_mod  # noqa: PLC0415
    from uetl.processes import ProcessInfo  # noqa: PLC0415

    native = "http://127.0.0.1:11434/api/generate"
    api, _root, _cfg, _exe = make_api("ap11", backend="ollama", url=native)
    with config.edit(api.config_path) as cfg:
        cfg["api"]["model"] = "old:latest"
    armed: list = []

    class Timer:
        def __init__(self, interval, function, args=None, kwargs=None):
            self.interval, self.function, self.args = interval, function, tuple(args or ())
            self.daemon = False
            armed.append(self)

        def start(self):
            pass

        def cancel(self):
            pass

    game_open = [True]
    api._ollama = lambda url, path, payload=None, timeout=6: {"models": [{"name": "old:latest"}]} \
        if path == "/api/ps" else {"done": True}
    with patch.object(api_mod, "list_processes",
                      lambda: [ProcessInfo(5, "MyGame-Win64-Shipping.exe")] if game_open[0] else []), \
            patch.object(api_mod.threading, "Timer", Timer):
        changed = api.set_settings({"model": "new:latest"})
        check(changed.get("unload_state") == "pending" and api._unload_timer is not None and armed,
              "set_settings with the game open: deferred, and a retry timer is armed", str(changed))

    # AP12: while the unload request is on the wire, the model lock is free
    api2, _r, _c, _e = make_api("ap12", backend="ollama", url=native)
    entered, release = threading.Event(), threading.Event()

    def slow_ollama(url, path, payload=None, timeout=6):
        if path == "/api/ps":
            return {"models": [{"name": "old:latest"}]}
        entered.set()
        release.wait(10)
        return {"done": True}

    api2._ollama = slow_ollama
    api2._pending_ollama_unloads.append((native, "old:latest"))
    with patch.object(api_mod, "list_processes", lambda: []):
        worker = threading.Thread(target=api2._flush_pending_ollama_unloads)
        worker.start()
        entered.wait(10)
        free = api2._ollama_model_lock.acquire(timeout=1)
        if free:
            api2._ollama_model_lock.release()
        release.set()
        worker.join(10)
    check(free, "the model lock is free while the unload request runs")
    check(api2._pending_ollama_unloads == [], "and the unload still completes", str(api2._pending_ollama_unloads))

    # AP12: an unload that keeps failing is given up after UNLOAD_MAX_FAILURES tries
    def failing(url, path, payload=None, timeout=6):
        if path == "/api/ps":
            return {"models": [{"name": "old:latest"}]}
        raise RuntimeError("model is busy")

    api2._ollama = failing
    api2._pending_ollama_unloads.append((native, "old:latest"))
    with patch.object(api_mod, "list_processes", lambda: []):
        for _round in range(api2.UNLOAD_MAX_FAILURES - 1):
            api2._flush_pending_ollama_unloads()
        still = list(api2._pending_ollama_unloads)
        api2._flush_pending_ollama_unloads()
    check(still and api2._pending_ollama_unloads == [] and not api2._unload_failures,
          f"given up after {api2.UNLOAD_MAX_FAILURES} failed tries", f"{still} {api2._pending_ollama_unloads}")
    check(any("gave up unloading 'old:latest'" in line for line in api2._logs), "and the log says so")


# ----------------------------------------------------------------------------------- AP13, AP14
class _Resp:
    """A urlopen answer: a body read in chunks, or iterated line by line (the /api/pull stream)."""

    def __init__(self, body: bytes, status: int = 200, headers: dict | None = None) -> None:
        self._body, self.status, self.headers, self._pos = body, status, headers or {}, 0

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self, amount=-1):
        end = len(self._body) if amount is None or amount < 0 else min(self._pos + amount, len(self._body))
        chunk, self._pos = self._body[self._pos:end], end
        return chunk

    def __iter__(self):
        return iter(self._body.splitlines(keepends=True))


def check_gguf_checks() -> None:
    """AP13: Ollama first, pinned revision, SHA-256, a whole .part on 416, disk space, cancel."""
    print("== AP13. GGUF download ==")
    import hashlib  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415

    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, root, _cfg, _exe = make_api("ap13", backend="ollama", url="http://127.0.0.1:11434/api/generate")
    models = os.path.join(root, "models")
    folder = os.path.join(models, "downloads")
    target = os.path.join(folder, "m.gguf")
    part = target + ".part"
    full = bytes(range(256)) * 8
    good = hashlib.sha256(full).hexdigest()
    spec = {"repo": "owner/repo", "file": "m.gguf", "revision": "abc123", "sha256": good}
    seen: list[tuple[str, str]] = []
    state = {"body": full}

    def fake_urlopen(req, timeout=None):
        method, url = req.get_method(), req.full_url
        seen.append((method, url))
        if url.startswith("https://huggingface.co/"):
            wanted = req.headers.get("Range")
            start = int(wanted.split("=")[1].rstrip("-")) if wanted else 0
            body = state["body"]
            if start >= len(body):
                raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable", {}, None)
            headers = {"Content-Length": str(len(body) - start)}
            if start:
                headers["Content-Range"] = f"bytes {start}-{len(body) - 1}/{len(body)}"
            return _Resp(body[start:], 206 if start else 200, headers)
        if method == "HEAD":
            return _Resp(b"", 200)
        if url.endswith("/api/create"):
            return _Resp(b'{"status": "success"}')
        raise AssertionError(f"unexpected {method} {url}")

    def clean() -> None:
        seen.clear()
        os.makedirs(folder, exist_ok=True)
        for path in (target, part):
            if os.path.exists(path):
                os.remove(path)

    def run(stop=None) -> str:
        try:
            api._install_gguf("m:1", spec, lambda **_f: None, stop=stop)
            return ""
        except Exception as exc:  # noqa: BLE001
            return str(exc)

    def hf() -> list[str]:
        return [url for _m, url in seen if url.startswith("https://huggingface.co/")]

    with patch.dict(os.environ, {"UETL_MODELS": models}), \
            patch.object(api_mod.urllib.request, "urlopen", fake_urlopen):
        clean()
        api._ollama = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("connection refused (10061)"))
        err = run()
        check("refused" in err and hf() == [], "Ollama off: an error before anything is downloaded", f"{err} {seen}")
        api._ollama = lambda *a, **kw: {"version": "9.9.9"}

        clean()
        err = run()
        check(err == "" and hf() == ["https://huggingface.co/owner/repo/resolve/abc123/m.gguf"],
              "the file is read from the pinned revision", f"{err} {hf()}")

        clean()
        state["body"] = full[:-1] + b"X"  # same size, other bytes: a newer upload under the same name
        err = run()
        check("SHA-256" in err and not os.path.exists(target), "a file with another SHA-256 is refused and deleted", err)
        state["body"] = full

        clean()
        with open(part, "wb") as fh:
            fh.write(full)  # the last try ended right after the last byte
        err = run()
        check(err == "" and len(hf()) == 1 and not os.path.exists(part),
              "416 with a whole .part of the right hash: kept, not downloaded again", f"{err} {hf()}")

        clean()
        with patch.object(api_mod.shutil, "disk_usage", lambda _p: type("U", (), {"free": 100})()):
            err = run()
        check("not enough disk space" in err and not os.path.exists(target), "no room on the disk: refused first", err)

        clean()
        stop = threading.Event()
        stop.set()
        err = run(stop)
        check(err == "download cancelled" and os.path.exists(part) and not os.path.exists(target),
              "the job's stop ends the download and keeps the .part", err)


def check_pull_needs_success() -> None:
    """AP14: /api/pull is done only when the stream says {"status": "success"}."""
    print("== AP14. /api/pull requires the success line ==")
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _root, _cfg, _exe = make_api("ap14", backend="ollama", url="http://127.0.0.1:11434/api/generate")
    streams = {
        "complete": b'{"status":"pulling manifest"}\n{"status":"downloading","total":10,"completed":10}\n'
                    b'{"status":"success"}\n',
        "cut": b'{"status":"pulling manifest"}\n{"status":"downloading","total":10,"completed":4}\n',
        "error": b'{"status":"pulling manifest"}\n{"error":"pull model manifest: file does not exist"}\n',
    }
    for name, body in streams.items():
        with patch.object(api_mod.urllib.request, "urlopen", lambda req, timeout=None, b=body: _Resp(b)):
            api._pull_worker("some-model:1b")
        result = dict(api._pull)
        if name == "complete":
            check(result.get("status") == "success", "a complete stream ends in success", str(result))
        else:
            check(result.get("status") == "error" and result.get("error"),
                  f"a {name} stream ends in an error", str(result))


# ---------------------------------------------------------------------------------------- AP15
def check_remove_mod_stops_images() -> None:
    """AP15: removing the mod stops the image loop first, and refuses while it cannot stop."""
    print("== AP15. removing the mod with the image worker running ==")
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _root, _cfg, _exe = make_api("ap15")
    order: list[str] = []

    def loop(stop: threading.Event) -> None:
        stop.wait(10)
        order.append("images stopped")

    def uninstall(_exe):
        order.append("uninstall")
        return {"removed_dirs": ["x"], "updated_mod_lists": []}

    api._backup_mod_images = lambda _game: ""
    with patch.object(api_mod, "list_processes", lambda: []), \
            patch.object(api_mod.installer, "uninstall_mod", uninstall):
        api._game_images("mygame").worker.start(loop)
        result = api.remove_game_mod("mygame", True)
        check(result.get("ok") is True and order == ["images stopped", "uninstall"],
              "the image loop ends before the mod is uninstalled", f"{result} {order}")

        order.clear()
        release = threading.Event()
        api._game_images("mygame").worker.start(lambda _stop: release.wait(10))  # ignores its stop
        api.IMAGES_STOP_WAIT = 0.2
        result = api.remove_game_mod("mygame", True)
        check(result.get("ok") is False and result.get("error_code") == "images_worker_finishing"
              and "uninstall" not in order, "a loop that does not stop in time: refused, nothing removed",
              f"{result} {order}")
        check(not api._profile_ops, "and the profile is released", str(api._profile_ops))
        release.set()
        api._game_images("mygame").worker.join(timeout=5)


# ---------------------------------------------------------------------------------------- AP17
def check_tail_limits() -> None:
    """AP17: tail reads only the end of the log and keeps the count in 1..500."""
    print("== AP17. log tail ==")
    api, _root, _cfg, _exe = make_api("ap17")
    log = os.path.join(api._mod_dir("mygame"), "uetl.log")
    with open(log, "w", encoding="utf-8") as fh:
        for number in range(5000):
            fh.write(f"line {number:05d} " + "x" * 40 + "\n")
    got = api.tail("mygame", "mod", 3)
    check(got.get("lines", [""])[-1].startswith("line 04999") and len(got["lines"]) == 3, "the last 3 lines",
          str(got.get("lines")))
    for asked, size in ((0, 1), (-5, 1), ("x", 60), (10**6, 500), ("12", 12)):
        got = api.tail("mygame", "mod", asked)
        check(got.get("ok") is True and len(got["lines"]) == size, f"lines={asked!r} gives {size}",
              f"{len(got.get('lines') or [])} {got.get('error')}")
    got = api.tail("mygame", "mod", 500)  # 500 lines of 51 bytes fit in the 64 KB that are read
    check(all(line.startswith("line ") and len(line) == 51 for line in got["lines"]),
          "no half line at the start of the 64 KB window", str(got["lines"][:1]))


# ---------------------------------------------------------------------------------------- AP21
def check_translators_closed() -> None:
    """AP21: every translator the interface builds is closed, also when the call fails or is refused."""
    print("== AP21. translators closed ==")
    api, _root, _cfg, _exe = make_api("ap21")
    store_mod = __import__("uetl.store", fromlist=["Store"])
    with store_mod.Store.edit(api._store_path("mygame")) as store:
        for number in range(6):
            store.ensure(f"Hello number {number}")
    built: list = []

    class Fake:
        model = "fake"
        target_lang = "pt-BR"
        batch = 8
        supports_style = False

        def __init__(self, fail=False):
            self.closed = 0
            self.fail = fail
            built.append(self)

        def translate_batch(self, items):
            if self.fail:
                raise RuntimeError("boom")
            return {item["id"]: "ola" for item in items}

        def close(self):
            self.closed += 1

    def run(label, call, fail=False):
        built.clear()
        api._make_translator = lambda _cfg, _slug, bulk=False: Fake(fail)
        call()
        api._translate_job.join(timeout=10)
        check(built and all(tr.closed == 1 for tr in built), f"{label}: closed once",
              str([tr.closed for tr in built]))

    entry_id = next(iter(api._load_store("mygame").entries))
    run("test_phrase", lambda: api.test_phrase("Hello", "mygame"))
    run("test_phrase that fails", lambda: api.test_phrase("Hello", "mygame"), fail=True)
    run("translate_entry", lambda: api.translate_entry("mygame", entry_id))
    run("suggest_style refused (not Ollama)", lambda: api.suggest_style("mygame"))
    with patch.object(api, "_game_is_running", lambda _game: True):
        run("translate_pending", lambda: api.translate_pending("mygame"))
        with api._lock:
            api._profile_ops.add("mygame")
        run("translate_pending refused (profile busy)", lambda: api.translate_pending("mygame"))
        with api._lock:
            api._profile_ops.discard("mygame")


# ---------------------------------------------------------------------------------------- AP24
def check_small_items() -> None:
    """AP24: bridge_stop with nothing running, GiB in _bulk_workers, the --dev server, --port."""
    print("== AP24. small items ==")
    import http.client  # noqa: PLC0415
    from uetl.gui import app as app_mod  # noqa: PLC0415

    api, _root, _cfg, _exe = make_api("ap24")
    before = len(api._logs)
    result = api.bridge_stop()
    check(result.get("ok") is True and result.get("stopped") is False and len(api._logs) == before,
          "bridge_stop with nothing running: ok, and no 'bridge stopped' in the log", str(list(api._logs)[before:]))

    api.vram = lambda fresh=False: {"total": 12288}  # a 12 GiB card
    api._model_gb = lambda _model: 7.6  # the Medium tier
    check(api._bulk_workers("m") == 2, "12 GiB card + Medium model: 2 batches at once (GiB on both sides)",
          str(api._bulk_workers("m")))

    class FakeApi:
        def dispatch(self, name, args):
            return {"ok": True, "name": name, "args": args}

    httpd = app_mod.make_server(FakeApi(), 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    try:
        def request(method, path, body=None, headers=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request(method, path, body=body, headers=headers or {})
                resp = conn.getresponse()
                return resp.status, resp.read().decode("utf-8", errors="replace")
            finally:
                conn.close()

        status, page = request("GET", "/index.html")
        check(status == 200 and httpd.dev_token in page, "GET with our own Host: the page with the token", str(status))
        status, page = request("GET", "/index.html", headers={"Host": f"rebind.example:{port}"})
        check(status == 403 and httpd.dev_token not in page, "GET with another Host (DNS rebinding): refused",
              str(status))
        headers = {app_mod.TOKEN_HEADER: httpd.dev_token, "Content-Type": "application/json"}
        status, body = request("POST", "/api/list_games", "[1, 2]", headers)
        check(status == 400 and "JSON object" in body, "a body that is not an object: a clear 400", f"{status} {body}")
        status, body = request("POST", "/api/list_games", '{"args": []}', headers)
        check(status == 200 and '"ok": true' in body, "a normal call still works", f"{status} {body}")
    finally:
        httpd.shutdown()
        httpd.server_close()

    check(app_mod.parse_port([]) == 8765 and app_mod.parse_port(["--dev", "--port", "9000"]) == 9000,
          "--port: default and a valid value")
    for bad in (["--port", "x"], ["--port", "70000"], ["--port", "-1"], ["--port"]):
        try:
            app_mod.parse_port(bad)
            check(False, f"--port {bad[1:]} refused")
        except ValueError as exc:
            check("--port" in str(exc), f"--port {bad[1:]} refused with a clear message", str(exc))


# ---------------------------------------------------------------------------------- AP20/22/23
# Plain-text errors that stay without a code: they answer a call the screen never makes with these
# values (a fixed list of choices, the dev dispatcher), so nobody sees them in another language.
UNCODED_ALLOWED = {
    "CSV content must be text", "duplicate CSV column: {name}", "unknown image backend: {backend}",
    "no model given", "unknown translation backend: {data['backend']}", "invalid split_lines: {data['split_lines']}",
    "unsupported interface language: {data['ui_lang']}", "unknown interface mode: {data['ui_mode']}",
    "experimental_languages must be true or false",
    "{key} must be text", "glossary must map text to text", "unknown address", "unknown method: {name}",
    "invalid arguments: args must be a list", "invalid arguments: {exc}", "invalid response from API method: {name}",
}


def check_coded_messages() -> None:
    """AP20: every error/warning text of gui/api has a code, but the explicit list above."""
    print("== AP20. messages with a code ==")
    import ast  # noqa: PLC0415

    def text_of(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return "".join(part.value if isinstance(part, ast.Constant)
                           else "{" + ast.unparse(part.value) + "}" for part in node.values)
        return None

    folder = os.path.join(ROOT, "uetl", "gui", "api")
    found = set()
    for name in os.listdir(folder):
        if not name.endswith(".py"):
            continue
        with open(os.path.join(folder, name), encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
        for node in ast.walk(tree):
            texts = []
            if isinstance(node, ast.Dict):
                texts = [value for key, value in zip(node.keys, node.values)
                         if isinstance(key, ast.Constant) and key.value in ("error", "warning")]
            elif isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "warning"
                                                      for t in node.targets):
                texts = [node.value]
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)                     and node.func.attr == "append" and isinstance(node.func.value, ast.Name)                     and node.func.value.id == "warnings":
                texts = list(node.args)
            for value in texts:
                text = text_of(value)
                if text:
                    found.add(text)
    loose = sorted(found - UNCODED_ALLOWED)
    stale = sorted(UNCODED_ALLOWED - found - {"unknown method: {name}", "invalid arguments: args must be a list",
                                               "invalid response from API method: {name}"})
    check(not stale, "the scan sees every text of the explicit list (the list is not stale)", str(stale))
    check(not loose, "no error or warning text without a code (outside the explicit list)", str(loose))

    api, _root, _cfg, _exe = make_api("ap20")
    with api._lock:
        api._profile_ops.clear()
    with patch.object(api, "_other_profile_uses_game", lambda *_a: True), \
            patch.object(api, "_game_is_running", lambda _game: False), \
            patch.object(api, "_remove_uetl_shortcut", lambda *_a: "preserved"), \
            patch("uetl.gui.api.list_processes", lambda: []):
        result = api.delete_game_profile("mygame", "mygame")
    codes = [item.get("code") for item in result.get("warning_items") or []]
    check(result.get("ok") is True and "profile_mod_kept_shared" in codes and "profile_shortcut_kept" in codes
          and len(result["warnings"]) == len(codes), "delete_game_profile: each warning comes with its code",
          str(result))


def check_decorator_logs() -> None:
    """AP23: the decorator logs the error, keeps a raised Message's code, never answers an empty error."""
    print("== AP23. the decorator logs the error ==")
    from uetl.gui.api.core import api_method  # noqa: PLC0415
    from uetl.messages import msg  # noqa: PLC0415

    class Thing:
        def __init__(self):
            self.lines = []

        def _log(self, line):
            self.lines.append(line)

        @api_method
        def empty(self):
            raise KeyError()

        @api_method
        def coded(self):
            raise RuntimeError(msg("install_running"))

    thing = Thing()
    result = thing.empty()
    check(result == {"ok": False, "error": "KeyError"}, "an exception with no text: its type, not an empty toast",
          str(result))
    check(thing.lines and thing.lines[-1].startswith("[error] empty: KeyError"), "and it is in the log",
          str(thing.lines))
    result = thing.coded()
    check(result.get("error_code") == "install_running", "a Message raised keeps its code", str(result))

    api, _root, _cfg, _exe = make_api("ap23")
    with patch.object(api, "_paths", side_effect=OSError("disk gone")):
        result = api.toggle("mod", "on", "mygame")
    check(result == {"ok": False, "error": "disk gone"} and any("[error] toggle: OSError: disk gone" in line
                                                                 for line in api._logs),
          "a method without its own try: the decorator answers and logs", f"{result} {list(api._logs)[-1:]}")


def check_mod_options_kept() -> None:
    """AP22: each of the four setters rewrites settings.lua keeping the other three values."""
    print("== AP22. the four mod settings ==")
    api, _root, _cfg, _exe = make_api("ap22")
    written = []
    with patch("uetl.bridge.write_settings", lambda *a: written.append(a)):
        key = sorted(__import__("uetl.bridge", fromlist=["x"]).SCAN_KEYS)[0]
        api.set_image_key("mygame", key)
        api.set_translate_combos("mygame", False)
        api.set_font_fallback("mygame", True)
        api.set_game_source_language("mygame", "zh-CN")
    last = written[-1]
    check(last[1:] == ("zh-CN", key, False, True), "the last write has all four values", str(last))
    check(config.load(api.config_path)["games"]["mygame"]["image_key"] == key, "and the profile has them too")
    result = api.set_image_key("mygame", "not a key")
    check(result.get("error_code") == "image_key_not_allowed", "a key outside the list: coded refusal", str(result))


# ------------------------------------------------------------------------------- W5 / W22
def check_entries_cursor_and_ranges() -> None:
    """W5: 'Load more' continues after the last row shown; W22: get_settings gives the C14 limits."""
    print("== W5/W22. entries cursor and settings limits ==")
    from uetl.defaults import SETTING_RANGES  # noqa: PLC0415
    from uetl.store import Store  # noqa: PLC0415

    api, _root, _cfg, _exe = make_api("w5")
    store_path = api._store_path("mygame")
    os.makedirs(os.path.dirname(store_path), exist_ok=True)
    with Store.edit(store_path) as seeded:
        for n in range(6):
            seeded.ensure(f"line {n}")
    first = api.entries("mygame", "pending", "", 0, 3)
    check([row["source"] for row in first["rows"]] == ["line 0", "line 1", "line 2"] and first["more"] is True,
          "the first page has the first three and says there is more", str(first.get("rows")))
    # two lines of the first page are translated: by offset the next page would skip them
    for row in first["rows"][:2]:
        api.update_entry("mygame", row["id"], "done")
    second = api.entries("mygame", "pending", "", 3, 3, first["cursor"])
    check([row["source"] for row in second["rows"]] == ["line 3", "line 4", "line 5"],
          "the next page starts right after the last row shown", str([r["source"] for r in second["rows"]]))
    check(second["more"] is False, "and says when there is no more", str(second.get("more")))
    last = api.entries("mygame", "pending", "", 6, 3, second["cursor"])
    check(last["rows"] == [] and last["cursor"] == second["cursor"], "past the end: nothing, the same cursor",
          str(last))

    ranges = api.get_settings().get("ranges", {})
    check(set(ranges) == set(SETTING_RANGES) and ranges["batch"] == {"low": 1, "high": 64, "integer": True}
          and ranges["temperature"]["integer"] is False,
          "get_settings gives the limits of the C14 table", str(ranges))


# ---------------------------------------------------------------------------------------- Q5
def check_connection_and_pull_calls() -> None:
    """Q5: test_connection (what the Translator tab shows) and ollama_pull (one download at a time)."""
    print("== Q5. test_connection and ollama_pull ==")
    server = FakeOllama({
        "/api/tags": {"models": [{"name": "qwen3:8b"}, {"name": ""}, {"name": "gemma3:4b"}]},
        "/api/ps": {"models": [{"name": "qwen3:8b", "size_vram": 5 * 1048576}]},
    })
    try:
        api, _root, _cfg, _exe = make_api("q5c", backend="ollama")
        url = f"http://127.0.0.1:{server.port}/api/generate"
        r = api.test_connection(url)
        check(r.get("ok") is True and r.get("version") == "9.9.9" and r.get("models") == ["qwen3:8b", "gemma3:4b"]
              and r.get("loaded") == [{"name": "qwen3:8b", "vram": 5 * 1048576}],
              "the version, the models (no empty name) and the loaded one", str(r))
        check(server.seen[:3] == ["/api/version", "/api/tags", "/api/ps"],
              "the address of the box (…/api/generate) is reduced to the server", str(server.seen))
    finally:
        server.close()
    server = FakeOllama({"/api/ps": None})  # an older Ollama without /api/ps
    try:
        api, _root, _cfg, _exe = make_api("q5d", backend="ollama")
        r = api.test_connection(f"http://127.0.0.1:{server.port}")
        check(r.get("ok") is True and r.get("loaded") == [], "no /api/ps: still connected, nothing loaded", str(r))
    finally:
        server.close()
    api, _root, _cfg, _exe = make_api("q5e", backend="ollama")
    r = api.test_connection(f"http://127.0.0.1:{closed_port()}")
    check(r.get("ok") is False and r.get("error"), "a closed port is an error with a text", str(r))

    started: list = []

    class Job:
        running = False

        def start(self, fn):
            started.append(fn)
            self.running = True

    api._pull_job = Job()
    check(api.ollama_pull("  ").get("ok") is False and not started, "no name: nothing starts")
    first = api.ollama_pull(" qwen3:8b ")
    second = api.ollama_pull("gemma3:4b")
    check(first.get("ok") is True and len(started) == 1 and api.ollama_pull_state()["model"] == "qwen3:8b",
          "the name is trimmed and the download starts", str(first))
    check(second.get("ok") is False and "qwen3:8b" in str(second.get("error")) and len(started) == 1,
          "a second download is refused while one runs, naming it", str(second))


def check_cli_commands_match_the_parser() -> None:
    """Q5: every subcommand of the CLI parser runs from UETranslator.exe (else it opens the window)."""
    print("== Q5. uetl-ui.py commands = parser subcommands ==")
    import argparse  # noqa: PLC0415
    import importlib.util  # noqa: PLC0415

    from uetl import cli  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location("uetl_ui_script", os.path.join(ROOT, "uetl-ui.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    parser = cli.build_parser()
    names = set()
    for action in parser._actions:  # noqa: SLF001 - argparse keeps subparsers here
        if isinstance(action, argparse._SubParsersAction):  # noqa: SLF001
            names |= set(action.choices)
    check(names and module.CLI_COMMANDS == names, "the same commands",
          f"only in the parser: {sorted(names - module.CLI_COMMANDS)}; only in uetl-ui.py: "
          f"{sorted(module.CLI_COMMANDS - names)}")


# ---------------------------------------------------------------------------------------- Q7
def check_tools_and_log_file() -> None:
    """Q7: Windows tools by full path (never a bare name found in the app folder); uetl-ui.log on disk."""
    print("== Q7. Windows tools by full path; uetl-ui.log ==")
    import ast  # noqa: PLC0415

    from uetl import paths  # noqa: PLC0415

    if os.name == "nt":
        fake_root = os.path.join(TMP, "q7", "Windows")
        fake_pf = os.path.join(TMP, "q7", "Program Files")
        os.makedirs(os.path.join(fake_root, "System32"), exist_ok=True)
        os.makedirs(os.path.join(fake_pf, "NVIDIA Corporation", "NVSMI"), exist_ok=True)
        open(os.path.join(fake_root, "System32", "taskkill.exe"), "wb").close()
        old_nv = os.path.join(fake_pf, "NVIDIA Corporation", "NVSMI", "nvidia-smi.exe")
        open(old_nv, "wb").close()
        with patch.dict(os.environ, {"SystemRoot": fake_root, "ProgramFiles": fake_pf}):
            check(paths.system_tool("taskkill") == os.path.join(fake_root, "System32", "taskkill.exe"),
                  "taskkill comes from System32", paths.system_tool("taskkill"))
            check(paths.system_tool("nvidia-smi") == old_nv, "an old driver's nvidia-smi is found in NVSMI",
                  paths.system_tool("nvidia-smi"))
            missing = paths.system_tool("powershell")
            check(os.path.isabs(missing) and missing.startswith(fake_root),
                  "a missing tool is still a full path (never the bare name)", missing)

    # no call in uetl runs one of these tools by its bare name
    bare = []
    for folder, _dirs, files in os.walk(os.path.join(ROOT, "uetl")):
        for name in files:
            if not name.endswith(".py"):
                continue
            path = os.path.join(folder, name)
            with open(path, encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.List) and node.elts and isinstance(node.elts[0], ast.Constant) \
                        and str(node.elts[0].value).lower().removesuffix(".exe") in paths.SYSTEM_TOOLS:
                    bare.append(f"{os.path.relpath(path, ROOT)}:{node.lineno}")
    check(not bare, "no command list starts with a bare tool name", str(bare))

    api, _root, cfg_path, _exe = make_api("q7log")
    log_path = os.path.join(os.path.dirname(cfg_path), "uetl-ui.log")
    api._log("[test] first line")
    with open(log_path, encoding="utf-8") as fh:
        text = fh.read()
    check(text.endswith("[test] first line\n") and len(api._logs) >= 1,
          "a log line goes to uetl-ui.log next to the config, and to the screen's list", text[-200:])
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write("x" * (1024 * 1024 + 10))
    api2 = Api(cfg_path)  # the next start
    api2._log("[test] after the rotation")
    with open(log_path, encoding="utf-8") as fh:
        fresh = fh.read()
    check(os.path.isfile(log_path + ".1") and "first line" not in fresh and "after the rotation" in fresh,
          "over 1 MB, the next start keeps it as uetl-ui.log.1 and begins a new one", fresh[:200])


def check_prune_from_the_tools_tab() -> None:
    """T1.3: the Tools tab shows the typing pieces first, then removes only the ones it showed."""
    print("== T1.3. cleaning the typing pieces from the Tools tab ==")
    from uetl import store as store_mod  # noqa: PLC0415
    from uetl.store import Store  # noqa: PLC0415

    api, _root, _cfg, _exe = make_api("t13")
    store_path = api._store_path("mygame")
    empty = api.prune_preview("mygame")
    check(empty.get("ok") is True and empty.get("count") == 0 and empty.get("pieces") == [],
          "a game with no store yet: nothing to clean, no error", str(empty))

    chain = ["ゆ", "ゆっ", "ゆっく", "ゆっくり"]
    labels = ["設定", "設定を適用して再起動"]  # a real label that starts another text is not a piece
    with Store.edit(store_path) as store:
        for text in chain + labels:
            store.ensure(text)
        store.set_translation(store_mod.make_id("ゆっくり"), "Slowly")
    before = os.path.getmtime(store_path)
    preview = api.prune_preview("mygame")
    pieces = preview.get("pieces") or []
    check(preview.get("ok") is True and preview.get("count") == 3 and preview.get("total") == 6,
          "the preview counts the 3 pieces of 6 texts", str(preview))
    check([p["source"] for p in pieces] == ["ゆ", "ゆっ", "ゆっく"] and {p["final"] for p in pieces} == {"ゆっくり"},
          "each piece with the text it became", str(pieces))
    check(os.path.getmtime(store_path) == before and len(Store.load(store_path).entries) == 6,
          "the preview changes nothing", "")

    # the player applies what they saw; meanwhile the game sends a longer text, and "ゆっくり"
    # becomes a piece too: it was not in the list, so it stays
    with Store.edit(store_path) as store:
        store.ensure("ゆっくりし")
    shown = [p["id"] for p in pieces] + [store_mod.make_id("設定")]  # "設定" is not a piece: never removed
    result = api.prune_apply("mygame", shown)
    left = {e.source for e in Store.load(store_path).entries.values()}
    check(result.get("ok") is True and result.get("removed") == 3, "the 3 shown pieces are removed", str(result))
    check(left == {"ゆっくり", "ゆっくりし", *labels}, "the final text, the labels and what was not shown stay",
          str(sorted(left)))
    backup = result.get("backup") or ""
    check(os.path.basename(backup).startswith("translations.json.bak-") and os.path.isfile(backup)
          and len(Store.load(backup).entries) == 7, "a copy of translations.json is kept first", backup)
    cache = os.path.join(api._mod_dir("mygame"), "cache.lua")
    with open(cache, encoding="utf-8") as fh:
        text = fh.read()
    check(result.get("cache_exported") is True and "Slowly" in text, "cache.lua is written again", text[:200])
    again = api.prune_apply("mygame", [])
    check(again.get("ok") is True and again.get("removed") == 0 and not again.get("backup"),
          "nothing chosen: nothing removed and no copy", str(again))


def check_ue4ss_from_the_tools_tab() -> None:
    """C22: the Tools tab gets both UE4SS versions and who installed it; swap and restore with the game closed."""
    print("== C22. UE4SS version on the Tools tab ==")
    from uetl import installer  # noqa: PLC0415

    api, _root, _cfg, exe = make_api("c22")
    game_dir = os.path.dirname(exe)
    for rel, text in (("dwmapi.dll", "their proxy"), ("ue4ss/UE4SS.dll", "their core"),
                      ("ue4ss/UE4SS-settings.ini", "[General]\n"), ("ue4ss/Mods/mods.txt", "OtherMod : 1\n")):
        path = os.path.join(game_dir, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
    with patch.object(installer, "product_version_of", return_value="1a2b3c4d"):
        state = api.check_install("mygame")
    ue = state.get("ue4ss") or {}
    check(state.get("ok") is True and (ue.get("origin"), ue.get("version"), ue.get("pinned"), ue.get("same"))
          == ("unknown", "1a2b3c4d", installer.UE4SS_PINNED["tag"], False),
          "check_install says the game's version, uetl's, and that uetl did not install it", str(ue))

    with patch.object(api, "_game_pid", return_value=4242):
        refused = api.ue4ss_replace("mygame")
        no_restore = api.ue4ss_restore("mygame")
    check(refused.get("ok") is False and refused.get("error_code") == "ue4ss_close_game",
          "with the game open the swap is refused, with a code", str(refused))
    check(no_restore.get("ok") is False and no_restore.get("error_code") in ("ue4ss_close_game", "ue4ss_no_backup"),
          "and so is the restore", str(no_restore))
    nothing = api.ue4ss_restore("mygame")
    check(nothing.get("ok") is False and nothing.get("error_code") == "ue4ss_no_backup",
          "restore with no backup: a coded refusal", str(nothing))

    calls = []

    def fake_install(game_exe, mod_source, **kwargs):
        calls.append(("install", game_exe, kwargs))
        print("[ok] UE4SS v4.0.0 extracted")
        return 0

    with patch.object(installer, "install", fake_install):
        done = api.ue4ss_replace("mygame")
    check(done.get("ok") is True and calls and calls[0][2].get("replace_ue4ss") is True
          and calls[0][2].get("engine") == "5.2",
          "the swap runs the installer with replace_ue4ss (and the profile's engine)", str((done, calls)))
    check("extracted" in (done.get("log") or "") and "ue4ss" in done, "and answers with its log and the new state",
          str(done))

    def failing_install(game_exe, mod_source, **kwargs):
        print("[error] UE4SS was not installed: no network")
        return 2

    with patch.object(installer, "install", failing_install):
        failed = api.ue4ss_replace("mygame")
    check(failed.get("ok") is False and failed.get("error") == "[error] UE4SS was not installed: no network",
          "a failed swap says the installer's error line", str(failed))

    restored = []
    with patch.object(installer, "ue4ss_backups", return_value=["uetl-backup-ue4ss-1"]), \
            patch.object(installer, "restore_ue4ss", lambda game_exe: restored.append(game_exe) or 0):
        back = api.ue4ss_restore("mygame")
    check(back.get("ok") is True and restored == [exe], "restore runs the installer's restore for this game",
          str((back, restored)))

    old = os.path.join(TMP, "c22_old")
    os.makedirs(old, exist_ok=True)
    for name in ("dwmapi.dll", "UE4SS.dll", "UE4SS-settings.ini"):
        with open(os.path.join(old, name), "w", encoding="utf-8") as fh:
            fh.write("old")
    with patch.object(api, "_paths", lambda slug=None: types.SimpleNamespace(
            exe=os.path.join(old, "x.exe"), exe_dir=old)):
        old_layout = api.ue4ss_replace("mygame")
    check(old_layout.get("ok") is False and old_layout.get("error_code") == "ue4ss_old_layout",
          "a UE4SS from before v4 is not swapped (coded refusal)", str(old_layout))


def check_reinstall_keeps_the_profile_engine() -> None:
    """C9 in the interface: Reinstall uses the engine of the profile and does not write the .exe's over it."""
    print("== C9. Reinstall uses the profile's engine ==")
    from uetl import installer  # noqa: PLC0415

    api, root, cfg_path, exe = make_api("engine")
    with config.edit(cfg_path) as cfg:
        cfg["games"]["mygame"]["engine"] = "4.27"  # fixed by hand: this .exe gives its own version
    seen: list = []

    def fake_install(game_exe, mod_source, **kwargs):
        seen.append(kwargs.get("engine"))
        return 0

    with patch.object(installer, "engine_version_of", return_value=(5, 1)), \
            patch.object(installer, "install", fake_install):
        again = api.install_game(exe, "mygame")
        kept = config.load(cfg_path)["games"]["mygame"].get("engine")
        check(again.get("ok") is True and seen == ["4.27"] and kept == "4.27",
              "Reinstall installs with the profile's 4.27 and keeps it", str((again, seen, kept)))
        with config.edit(cfg_path) as cfg:
            cfg["games"]["mygame"]["engine"] = ""
        seen.clear()
        api.install_game(exe, "mygame")
        filled = config.load(cfg_path)["games"]["mygame"].get("engine")
        check(seen == ["5.1"] and filled == "5.1", "a profile with no engine gets the .exe's", str((seen, filled)))
        other = make_game(root, "Other", "Other-Win64-Shipping.exe")
        seen.clear()
        added = api.install_game(other, "other")
        new = config.load(cfg_path)["games"].get(added.get("slug") or "", {}).get("engine")
        check(added.get("ok") is True and seen == ["5.1"] and new == "5.1",
              "a new game is installed with the .exe's version, as before", str((added, seen, new)))


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(TMP, exist_ok=True)

    check_ollama_off_is_fast()
    check_shutdown_after_window()
    check_shortcut_quotes()
    check_shortcut_language()
    check_reads_wait_out_writers()
    check_import_and_export_cache()
    check_broken_store_panel()
    check_marker_pid_reuse()
    check_process_list()
    check_no_second_launch()
    check_play_log_from_button()
    check_deferred_unload_outside_lock()
    check_gguf_checks()
    check_pull_needs_success()
    check_remove_mod_stops_images()
    check_tail_limits()
    check_translators_closed()
    check_small_items()
    check_coded_messages()
    check_decorator_logs()
    check_mod_options_kept()
    check_entries_cursor_and_ranges()
    check_connection_and_pull_calls()
    check_cli_commands_match_the_parser()
    check_tools_and_log_file()
    check_prune_from_the_tools_tab()
    check_ue4ss_from_the_tools_tab()
    check_reinstall_keeps_the_profile_engine()

    shutil.rmtree(TMP, ignore_errors=True)
    print()
    if failures:
        print(f"FAILED {len(failures)}:")
        for label in failures:
            print("  - " + label)
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
