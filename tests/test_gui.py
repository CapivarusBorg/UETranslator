"""Tests of the GUI API (without opening a window)."""
from __future__ import annotations

import contextlib
import csv
import inspect
import io
import html
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tests", "_tmp_gui")
sys.path.insert(0, ROOT)

from uetl import bridge as bridge_mod  # noqa: E402
from uetl import config, languages, ollama_admin, paths  # noqa: E402
from uetl.gui.api import Api  # noqa: E402

failures: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}{'' if cond else '  ' + detail}")
    if not cond:
        failures.append(label)


def _fake_listening_address(base: str, timeout: float = 0.25, tried=None) -> str:
    """Stand-in for ``ollama_admin.listening_address``: every local address answers."""
    return "::1" if "://[::1]" in base else "127.0.0.1"


def make_game(root: str, project: str, exe_name: str) -> str:
    win64 = os.path.join(root, project, "Binaries", "Win64")
    os.makedirs(win64, exist_ok=True)
    exe = os.path.join(win64, exe_name)
    with open(exe, "wb") as fh:
        fh.write(b"MZ" + b"\0" * (3 * 1024 * 1024))
    with open(os.path.join(win64, "UE4SS.dll"), "wb") as fh:
        fh.write(b"\0" * 64)
    return exe


def check_home_state() -> None:
    """The overview panel reads one call: install, translator, game and bridge state."""
    from uetl.gui import api as api_mod  # noqa: PLC0415
    from uetl.processes import ProcessInfo  # noqa: PLC0415

    root = os.path.join(TMP, "home")
    exe = make_game(root, "HomeGame", "Home-Win64-Shipping.exe")
    cfg_path = os.path.join(root, "uetl.config.json")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(cfg, "home", {
        "game_exe": exe,
        "process": "Home-Win64-Shipping.exe",
        "engine": "5.2",
        "store": os.path.join(root, "profiles", "home", "translations.json"),
        "lang": "en",
    })
    cfg["api"]["backend"] = "google"
    config.save(cfg_path, cfg)
    api = Api(cfg_path)
    base = os.path.dirname(exe)

    with patch.object(api_mod, "list_processes", return_value=[]):
        r = api.home_state()
    check(r["ok"] and r["slug"] == "home", "home_state uses the current profile", str(r))
    check(r["install"]["exe_found"] and not r["install"]["mod"], "mod not installed yet", str(r["install"]))
    check(r["translator"]["ready"] and r["translator"]["backend"] == "google",
          "Google is ready with nothing to download", str(r["translator"]))
    check(not r["game_running"] and r["bridge"]["mode"] == "" and not r["starting"],
          "game closed and no bridge", str(r))
    check(r["stats"]["total"] == 0 and r["images"] == {"enabled": False, "textures": 0, "scan_key": "F8"},
          "no texts or images yet", str(r))

    mod_dir = api._mod_dir("home")
    os.makedirs(os.path.join(mod_dir, "scripts"), exist_ok=True)
    with open(os.path.join(mod_dir, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- mod\n")
    with open(os.path.join(base, "Mods", "mods.txt"), "w", encoding="utf-8") as fh:
        fh.write("uetl_translator : 0\n")
    with open(os.path.join(base, "dwmapi.dll.uetl-off"), "wb") as fh:
        fh.write(b"\0")
    with patch.object(api_mod, "list_processes", return_value=[]):
        inst = api.home_state("home")["install"]
    check(inst["mod"] and not inst["mod_enabled"], "mod present but switched off in mods.txt", str(inst))
    check(not inst["ue4ss"] and inst["ue4ss_off"], "UE4SS switched off by the toggle and recognized", str(inst))

    os.replace(os.path.join(base, "dwmapi.dll.uetl-off"), os.path.join(base, "dwmapi.dll"))
    with open(os.path.join(base, "Mods", "mods.txt"), "w", encoding="utf-8") as fh:
        fh.write("uetl_translator : 1\n")
    images = os.path.join(mod_dir, "images", "dst")
    os.makedirs(images, exist_ok=True)
    for name in ("menu.png", "menu.preview.png"):
        with open(os.path.join(images, name), "wb") as fh:
            fh.write(b"\0")
    with open(os.path.join(mod_dir, "images", "enabled"), "w", encoding="utf-8") as fh:
        fh.write("1\n")
    running = [ProcessInfo(4321, "home-win64-shipping.EXE")]
    with patch.object(api_mod, "list_processes", return_value=running):
        r = api.home_state("home")
    check(r["install"]["mod"] and r["install"]["mod_enabled"] and r["install"]["ue4ss"],
          "instalacao completa", str(r["install"]))
    check(r["game_running"], "open game recognized by the process name (ignoring case)", str(r))
    check(r["images"] == {"enabled": True, "textures": 1, "scan_key": "F8"}, "counts translated images without the previews",
          str(r["images"]))
    # C1: a copy of the mod that is not the app's is "outdated" (no manifest to say it was edited)
    check(r["install"]["mod_status"] == "outdated", "an old copy of the mod shows as outdated",
          str(r["install"]))
    items = {item.get("label_code"): item for item in api.check_install("home")["items"]}
    version = items.get("check_mod_version") or {}
    check(version.get("ok") is False and version.get("detail_code") == "check_mod_outdated"
          and "scripts/main.lua" in version.get("detail_params", {}).get("files", ""),
          "the install check says which file is outdated", str(version))
    from uetl import installer as installer_mod  # noqa: PLC0415
    installer_mod._sync_mod_files(api_mod.MOD_SOURCE, mod_dir)
    with patch.object(api_mod, "list_processes", return_value=running):
        inst = api.home_state("home")["install"]
    check(inst["mod_status"] == "current" and inst["mod_edited"] == [], "copy identical to the app's: up to date", str(inst))
    items = {item.get("label_code"): item for item in api.check_install("home")["items"]}
    check(items.get("check_mod_version", {}).get("ok") is True, "...and the check turns green", str(items.get("check_mod_version")))

    api.set_settings({"backend": "opus_mt"})
    api.set_game_language("home", "pt-BR")
    with patch.object(api_mod, "list_processes", return_value=[]):
        tr = api.home_state("home")["translator"]
    check(tr["problem"] == "opus_unsupported" and not tr["ready"], "pair without an offline model", str(tr))
    api.set_game_language("home", "en")
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api_mod.opus_model, "is_model_installed", return_value=False):
        tr = api.home_state("home")["translator"]
    check(tr["problem"] == "opus_missing" and tr["size_bytes"] > 0, "offline model still to download", str(tr))
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api_mod.opus_model, "is_model_installed", return_value=True):
        tr = api.home_state("home")["translator"]
    check(tr["ready"] and not tr["problem"], "offline model installed", str(tr))

    api.set_settings({"backend": "ollama", "model": ""})
    off = {"ok": True, "running": False, "installed": True}
    on = {"ok": True, "running": True, "installed": True}
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api, "ollama_status", return_value=off):
        tr = api.home_state("home")["translator"]
    check(tr["problem"] == "ollama_off" and tr["ollama_installed"], "Ollama off", str(tr))
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api, "ollama_status", return_value=on):
        tr = api.home_state("home")["translator"]
    check(tr["problem"] == "no_model", "Ollama on with no model chosen", str(tr))
    api.set_settings({"model": "qwen3:8b"})
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api, "ollama_status", return_value=on):
        tr = api.home_state("home")["translator"]
    check(tr["ready"] and tr["model"] == "qwen3:8b", "Ollama ready with a model", str(tr))

    check(api.home_state("does-not-exist")["ok"] is False, "a missing profile fails instead of using another")
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api, "ollama_status", return_value=on):
        check(api.dispatch("home_state", ["home"])["ok"], "home_state exposed through dispatch")

    empty_cfg = os.path.join(root, "empty.json")
    config.save(empty_cfg, json.loads(json.dumps(config.DEFAULTS)))
    r = Api(empty_cfg).home_state()
    check(r == {"ok": True, "slug": ""}, "no games: returns an empty slug", str(r))


def check_game_title() -> None:
    """Easy mode 4.2: the name typed in Add game is the game's title; the slug is still made from it."""
    from uetl import register  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    root = os.path.join(TMP, "gametitle")
    exe = make_game(root, "HollowTale", "HollowTale-Win64-Shipping.exe")
    cfg_path = os.path.join(root, "uetl.config.json")
    config.save(cfg_path, json.loads(json.dumps(config.DEFAULTS)))
    api = Api(cfg_path)
    off = {"ok": True, "running": False}
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api_mod.installer, "install", return_value=0), \
            patch.object(api, "ollama_status", return_value=off):
        r = api.detect(exe)
        check(r.get("suggested_title") == "HollowTale" and r.get("title") == "" and r.get("suggested_name") == "hollowtale",
              "a new game: the field starts with the project name", str(r))
        r = api.install_game(exe, "  Hollow Tale  ")
        game = config.load(cfg_path)["games"].get(r.get("slug"), {})
        check(r.get("ok") and r.get("slug") == "hollow-tale" and game.get("title") == "Hollow Tale"
              and r.get("title") == "Hollow Tale",
              "the title is saved as typed (ends trimmed); the slug comes from it as before", str((r, game)))
        rows = {row["slug"]: row for row in api.list_games()["games"]}
        check(rows.get("hollow-tale", {}).get("title") == "Hollow Tale", "list_games gives the title", str(rows))
        check(api.home_state("hollow-tale").get("title") == "Hollow Tale", "home_state gives the title")
        r = api.detect(exe)
        check(r.get("known") == "hollow-tale" and r.get("suggested_title") == "Hollow Tale",
              "a game already in uetl: the field starts with its title", str(r))
        r = api.install_game(exe, r["suggested_title"])
        game = config.load(cfg_path)["games"]["hollow-tale"]
        check(r.get("slug") == "hollow-tale" and game.get("title") == "Hollow Tale",
              "reinstalling without changing the field keeps the title", str(game))
        r = api.install_game(exe, "hollow-tale")  # the Overview's Reinstall used to send the slug
        check(config.load(cfg_path)["games"]["hollow-tale"].get("title") == "Hollow Tale",
              "reinstalling with the slug keeps the title", str(config.load(cfg_path)["games"]["hollow-tale"]))
        r = api.install_game(exe, "Hollow Tale Remastered")
        games = config.load(cfg_path)["games"]
        check(r.get("slug") == "hollow-tale" and games["hollow-tale"].get("title") == "Hollow Tale Remastered"
              and len(games) == 1, "a new title renames the game; the profile stays the same", str(games))
        register.save_profile(cfg_path, {"exe": exe, "engine": "5.2"}, "hollow-tale")  # uetl.py setup: no title
        check(config.load(cfg_path)["games"]["hollow-tale"].get("title") == "Hollow Tale Remastered",
              "saving a profile without a title keeps the one it has")

        with config.edit(cfg_path) as cfg:  # a profile from before titles
            cfg["games"]["hollow-tale"].pop("title", None)
        check(api.list_games()["games"][0].get("title") == "" and api.home_state("hollow-tale").get("title") == "",
              "a profile without a title gives '' (the screen shows the slug)")
        r = api.detect(exe)
        check(r.get("suggested_title") == "hollow-tale", "a profile without a title: the field starts with the slug",
              str(r))


def check_add_wizard() -> None:
    """The add-game screen: detect warns about an open game, install takes the languages."""
    from uetl.gui import api as api_mod  # noqa: PLC0415
    from uetl.processes import ProcessInfo  # noqa: PLC0415

    root = os.path.join(TMP, "wizard")
    exe = make_game(root, "WizGame", "Wiz-Win64-Shipping.exe")
    cfg_path = os.path.join(root, "uetl.config.json")
    config.save(cfg_path, json.loads(json.dumps(config.DEFAULTS)))
    api = Api(cfg_path)

    with patch.object(api_mod, "list_processes", return_value=[]):
        r = api.detect(exe)
    check(r["ok"] and r["running"] is False and r["known"] == "", "detect: new game, closed", str(r))
    check(r["source_lang"] == "" and r["lang"] == "", "detect: new game with no saved languages", str(r))

    with patch.object(api_mod, "list_processes", return_value=[ProcessInfo(77, "wiz-win64-shipping.EXE")]):
        r = api.detect(exe)
    check(r["running"] is True, "detect: notices the open game (ignoring case)", str(r))

    with patch.object(api_mod, "list_processes", side_effect=OSError("no access")):
        r = api.detect(exe)
    check(r["ok"] and r["running"] is False, "detect: a failing process list does not block", str(r))

    calls = []
    with patch.object(api_mod.installer, "install", side_effect=lambda *a, **k: calls.append(a) or 0):
        r = api.install_game(exe, "wiz", "xx", "en")
        check(not r["ok"] and "source language" in r["error"] and not calls,
              "install_game rejects an invalid source language before installing", str(r))
        r = api.install_game(exe, "wiz", "ja", "zz")
        check(not r["ok"] and "target language" in r["error"] and not calls,
              "install_game rejects an invalid target language before installing", str(r))
        check("wiz" not in (config.load(cfg_path).get("games") or {}), "an invalid language creates no profile")

        with patch.object(api_mod, "list_processes", return_value=[]):
            r = api.install_game(exe, "wiz", "ko", "pt-BR")
        game = config.load(cfg_path)["games"].get("wiz") or {}
        check(r["ok"] and r["slug"] == "wiz" and len(calls) == 1, "install_game installs with languages", str(r))
        check(game.get("source_lang") == "ko" and game.get("lang") == "pt-BR",
              "install_game saves the chosen languages", str(game))

        with patch.object(api_mod, "list_processes", return_value=[]):
            r = api.detect(exe)
        check(r["known"] == "wiz" and r["source_lang"] == "ko" and r["lang"] == "pt-BR",
              "detect: a known game brings its saved languages", str(r))

        with patch.object(api_mod, "list_processes", return_value=[]):
            r = api.install_game(exe, "wiz")
        game = config.load(cfg_path)["games"]["wiz"]
        check(r["ok"] and game["source_lang"] == "ko" and game["lang"] == "pt-BR",
              "reinstalling without languages keeps the profile's", str(game))

        with patch.object(api_mod, "list_processes", return_value=[]):
            r = api.dispatch("install_game", [exe, "wiz", "zh-CN", "en"])
        game = config.load(cfg_path)["games"]["wiz"]
        check(r["ok"] and game["source_lang"] == "zh-CN" and game["lang"] == "en",
              "dispatch passes the languages on to install_game", str(game))


def check_experimental_languages() -> None:
    """The Tools switch adds the experimental target languages; Google and Ollama only, a game keeps its own."""
    from uetl import google_web  # noqa: PLC0415
    from uetl.ai import create_translator  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    extra = languages.EXPERIMENTAL_LANGUAGES
    check(extra and not set(extra) & set(languages.LANGUAGES), "the experimental languages are not regular ones",
          str(sorted(set(extra) & set(languages.LANGUAGES))))
    check(not set(extra) & set(languages.SOURCE_LANGUAGES), "the experimental languages are targets only")
    flags = _read_web("flags.js")
    check(all(code in languages.NATIVE_NAMES for code in extra), "every experimental language has its native name",
          str([code for code in extra if code not in languages.NATIVE_NAMES]))
    check(all(code in google_web.GOOGLE_CODES for code in extra), "every experimental language has a Google code",
          str([code for code in extra if code not in google_web.GOOGLE_CODES]))
    check(all(f'id="f-{code}"' in flags for code in {**languages.LANGUAGES, **extra}),
          "every language has a flag (or a badge) in flags.js",
          str([code for code in {**languages.LANGUAGES, **extra} if f'id="f-{code}"' not in flags]))
    check(languages.language_name("pl") == "Polish" and languages.normalize_language_code("zh-tw") == "zh-TW"
          and languages.language_name("Traditional Chinese") == "Traditional Chinese",
          "the experimental languages are named and normalized like the regular ones")
    check(set(languages.target_languages(False)) == set(languages.LANGUAGES)
          and set(languages.target_languages(True)) == set(languages.LANGUAGES) | set(extra),
          "target_languages adds the experimental ones only when asked")
    google = create_translator("google", source_lang="ja", target_lang="nb")
    check(google.target_code == "no", "Google gets its own code for Norwegian", google.target_code)
    check(create_translator("google", source_lang="ja", target_lang="he").target_code == "iw"
          and create_translator("google", source_lang="ja", target_lang="fil").target_code == "tl",
          "Google gets its own codes for Hebrew and Filipino")
    ollama = create_translator("ollama", source_lang="ja", target_lang="zh-TW", model="x",
                               url="http://127.0.0.1:11434")
    check(ollama.target_lang == "Traditional Chinese", "the AI prompt names the experimental language in English",
          ollama.target_lang)

    root = os.path.join(TMP, "experimental")
    exe = make_game(root, "ExpGame", "Exp-Win64-Shipping.exe")
    new_exe = make_game(os.path.join(root, "new"), "NewGame", "New-Win64-Shipping.exe")
    cfg_path = os.path.join(root, "uetl.config.json")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(cfg, "exp", {"game_exe": exe, "process": "Exp-Win64-Shipping.exe", "engine": "5.2",
                                 "store": os.path.join(root, "profiles", "exp", "translations.json"), "lang": "en"})
    config.save(cfg_path, cfg)
    api = Api(cfg_path)

    r = api.list_games()
    check(r["ok"] and r["experimental"] == extra and r["experimental_on"] is False,
          "list_games sends the experimental languages, off by default", str({k: r.get(k) for k in ("experimental_on",)}))
    check(api.get_settings()["experimental_languages"] is False, "get_settings says the switch is off")
    r = api.set_game_language("exp", "pl")
    check(not r["ok"] and r.get("error_code") == "lang_experimental_off" and "Polski" in r["error"],
          "an experimental language is refused while the switch is off", str(r))
    check(api.set_settings({"experimental_languages": "yes"})["ok"] is False, "the switch only takes true or false")

    check(api.set_settings({"experimental_languages": True})["ok"], "the switch turns on")
    check(api.list_games()["experimental_on"] is True and api.get_settings()["experimental_languages"] is True
          and config.load(cfg_path)["experimental_languages"] is True, "and is saved in the config")
    check(api.set_game_language("exp", "pl")["ok"] and api.list_games()["games"][0]["lang"] == "pl",
          "with the switch on, a game can be translated into an experimental language")
    check(not api.set_game_language("exp", "xx")["ok"], "an unknown language is still refused")

    check(api.set_settings({"experimental_languages": False})["ok"], "the switch turns off")
    check(api.list_games()["games"][0]["lang"] == "pl", "a game keeps its experimental language when it goes off")
    check(api.set_game_language("exp", "pl")["ok"], "saving the language the game already has is accepted")
    check(not api.set_game_language("exp", "th")["ok"], "another experimental language is refused again")

    calls = []
    with patch.object(api_mod.installer, "install", side_effect=lambda *a, **k: calls.append(a) or 0), \
            patch.object(api_mod, "list_processes", return_value=[]):
        r = api.install_game(new_exe, "newgame", "ja", "th")
        check(not r["ok"] and r.get("error_code") == "lang_experimental_off" and not calls,
              "install_game refuses an experimental language that is off, before installing", str(r))
        r = api.install_game(exe, "exp", "ja", "pl")
        check(r["ok"] and len(calls) == 1 and config.load(cfg_path)["games"]["exp"]["lang"] == "pl",
              "reinstalling keeps the game's experimental language even with the switch off", str(r))

    # The picker: Opus offers its pairs only; the others every language, the experimental ones when on;
    # the game's own language always stays on the list.
    app_js = _read_web("app.js")
    names = ("languageLabel", "isExperimentalLanguage", "orderedCodes", "targetsForSource", "preferredTarget",
             "localLanguageName")
    sources = "\n".join(_js_source(app_js, name) for name in ("PICKER_ORDER", "DISPLAY_CODES") + names)
    check(all(_js_source(app_js, name) for name in names), "app.js has the picker helpers")
    state = {
        "languages": languages.LANGUAGES, "sourceLanguages": languages.SOURCE_LANGUAGES,
        "experimentalLanguages": extra, "experimentalOn": False,
        "offlinePairs": [{"source": "ja", "target": "en"}],
    }
    out = _run_node("experimental_picker", [
        f"const STATE = {json.dumps(state)};",
        "let backend = 'google';",
        "function isOpusBackend() { return backend === 'opus_mt'; }",
        "function uiLanguage() { return 'pt-BR'; }",
        sources,
        "const res = {};",
        "res.off = targetsForSource('ja');",
        "STATE.experimentalOn = true;",
        "res.on = orderedCodes(targetsForSource('ja'));",
        "backend = 'opus_mt';",
        "res.opus = targetsForSource('ja');",
        "res.opusKeep = targetsForSource('ja', 'pl');",
        "res.keepSource = targetsForSource('ja', 'ja');",
        "backend = 'google'; STATE.experimentalOn = false;",
        "res.offKeep = targetsForSource('ja', 'th');",
        "res.pref = preferredTarget(['en', 'pt-BR', 'pl'], ['xx', '']);",
        "res.prefWanted = preferredTarget(['en', 'pt-BR', 'pl'], ['pl']);",
        "res.isExp = [isExperimentalLanguage('pl'), isExperimentalLanguage('en')];",
        "res.local = [localLanguageName('ja'), localLanguageName('zh-CN')];",
        "console.log(JSON.stringify(res));",
    ])
    if out is not None:
        check(set(out["off"]) == set(languages.LANGUAGES) - {"ja"}, "switch off: the regular languages only", str(out["off"]))
        check(set(out["on"]) == (set(languages.LANGUAGES) | set(extra)) - {"ja"}
              and out["on"][-len(extra):] == list(extra),
              "switch on: the experimental languages too, after the regular ones and in the table's order",
              str(out["on"]))
        check(out["opus"] == ["en"], "the offline translator offers only its pairs, never an experimental language",
              str(out["opus"]))
        check(out["opusKeep"] == ["en", "pl"] and out["keepSource"] == ["en"],
              "the game's own language stays on the list (but never the source)", str(out))
        check("th" in out["offKeep"] and "pl" not in out["offKeep"],
              "switch off: only the game's own experimental language is listed", str(out["offKeep"]))
        check(out["pref"] == "pt-BR" and out["prefWanted"] == "pl",
              "the fallback target is the wanted one, else the window's language", str(out))
        check(out["isExp"] == [True, False], "isExperimentalLanguage", str(out["isExp"]))
        check(out["local"][0] in ("Japonês", "Japanese") and out["local"][1] in ("Chinês simplificado", "Simplified Chinese"),
              "the tile names the language in the window's language", str(out["local"]))

    index = _read_web("index.html")
    check('id="add-source"' not in index and 'id="add-target"' not in index,
          "Add game has no language drop-down any more")
    check(re.search(r'id="add-pair"[^>]*onclick="openAddLangPicker\(\)"', index) is not None,
          "Add game opens the same language picker as the overview")
    check('id="sw-experimental"' in index and 'onchange="setExperimentalLanguages(this.checked)"' in index,
          "Tools has the experimental languages switch")
    tools = index[index.index('id="tab-diag"'):]
    check(tools.index('data-i18n="Experimental languages"') < tools.index('data-i18n="Installation check"'),
          "Tools: the installation check comes after the experimental languages")


def check_images_clear() -> None:
    """"Delete translated images": the guards of images_clear (the files themselves: test_image_pipeline)."""
    import types  # noqa: PLC0415

    api, _cfg_path = _mygame_api("imgclear")
    images = os.path.join(api._mod_dir("mygame"), "images")
    calls: list[str] = []

    def module(clear):
        """The OCR module as images_clear sees it, without numpy/PIL."""
        stub = types.SimpleNamespace(clear_translations=clear, read_scan_info=lambda _images: None,
                                     trigger_scan=lambda _images: None)
        return patch.object(Api, "_image_translate_module", staticmethod(lambda: stub))

    def clears(path, timeout=5.0):
        calls.append(path)
        return 3

    with module(clears):
        r = api.images_clear("mygame")
    check(r.get("ok") is True and r.get("removed") == 0 and not calls and not os.path.exists(images),
          "no images folder: nothing to delete and nothing is created", str({k: r.get(k) for k in ("ok", "removed")}))

    os.makedirs(os.path.join(images, "dst"))
    with module(clears):
        r = api.images_clear("mygame")
    check(r.get("ok") is True and r.get("removed") == 3 and calls == [images] and "textures" in r,
          "images_clear deletes and answers with the new image state", str({k: r.get(k) for k in ("ok", "removed")}))
    check(any("3 translated image(s) deleted" in line for line in r.get("log", [])),
          "the image log says how many went", str(r.get("log")))

    def busy(path, timeout=5.0):
        raise TimeoutError("a pass holds results.json")

    with module(busy):
        r = api.images_clear("mygame")
    check(r.get("ok") is False and r.get("error_code") == "images_worker_finishing",
          "a pass that holds the lock: try again in a moment", str(r))

    with patch.object(Api, "_image_translate_module", staticmethod(lambda: None)):
        r = api.images_clear("mygame")
    check(r.get("ok") is False and r.get("error_code") == "images_packages_missing",
          "without the image packages it says so", str(r))

    release = threading.Event()
    job = api._game_images("mygame").retranslate
    job.start(lambda _stop: release.wait(10))
    try:
        calls.clear()
        with module(clears):
            r = api.images_clear("mygame")
    finally:
        release.set()
        job.join(timeout=5)
    check(r.get("ok") is False and r.get("error_code") == "images_wait_retranslate" and not calls,
          "not while the images are being translated again", str(r))

    index = _read_web("index.html")
    check(re.search(r'id="images-clear"[^>]*onclick="clearImages\(\)"', index) is not None,
          "the Images tab has the Delete translated images button")
    js = _read_web("app.js")
    check("API.call('images_clear', currentGame())" in js and "window.confirm(" in js[js.index("async function clearImages"):],
          "the button asks before it deletes")


def check_retranslate_everything() -> None:
    """"Retranslate everything" takes the waiting and the failed texts too: no option to leave them out."""
    import inspect  # noqa: PLC0415

    params = list(inspect.signature(Api.translate_pending).parameters)
    check(params == ["self", "slug", "limit", "force"], "translate_pending has no include_pending any more", str(params))
    index = _read_web("index.html")
    check('id="rt-include-pending"' not in index and 'id="rt-sum-failed"' in index,
          "the wizard shows the failed texts and has no 'also the waiting ones' box")
    js = _read_web("app.js")
    check("r.stats && r.stats.total" in js and "STATE.translated" not in js,
          "the Texts button counts every text, not only the translated ones")


def check_api_method() -> None:
    """@api_method: no public Api method raises, and dispatch turns any Exception into an answer."""
    import inspect  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    from uetl.gui import api as api_mod  # noqa: PLC0415

    root = os.path.join(TMP, "apimethod")
    os.makedirs(root, exist_ok=True)

    # A. an unreadable config must not escape from the methods the UI polls
    bad_path = os.path.join(root, "bad.config.json")
    with open(bad_path, "w", encoding="utf-8") as fh:
        fh.write("{ not json")
    bad = Api(bad_path)
    launched: list[list[str]] = []
    bad._ollama_exe = lambda: r"C:\fake\ollama.exe"
    bad._ollama_app = lambda: ""

    def fake_popen(cmd, **_kw):
        launched.append(list(cmd))
        raise OSError("fake launcher")

    with patch.object(subprocess, "Popen", fake_popen):
        for name in ("ollama_status", "ollama_start", "model_tiers"):
            raised = ""
            r = None
            try:
                r = getattr(bad, name)()
            except Exception as exc:  # noqa: BLE001
                raised = f"{type(exc).__name__}: {exc}"
            check(not raised and isinstance(r, dict) and r.get("ok") is False and bool(r.get("error")),
                  f"{name} with an unreadable config answers ok False instead of raising", raised or str(r))
            if isinstance(r, dict):
                check(bool(json.dumps(r)), f"{name} error answer is JSON serializable")
    check(launched == [], "ollama_start does not launch Ollama when the status check failed", str(launched))

    # B. the decorator itself
    api_method = getattr(api_mod, "api_method", None)
    check(callable(api_method), "api_method decorator exists in uetl.gui.api")
    if callable(api_method):
        class Probe:
            @api_method
            def boom(self):
                raise RuntimeError("boom")

            @api_method
            def empty(self):
                raise KeyError()

            @api_method
            def type_bug(self):
                raise TypeError("inner bug")

            @api_method
            def fine(self):
                return {"ok": True, "x": 1}

            @api_method
            def arity(self, a, b=2):
                return {"ok": True, "a": a, "b": b}

        probe = Probe()
        check(probe.boom() == {"ok": False, "error": "boom"}, "exception becomes {ok: False, error}",
              str(probe.boom()))
        r = probe.empty()
        check(r.get("ok") is False and bool(r.get("error")), "an exception with an empty message still has an error",
              str(r))
        r = probe.type_bug()
        check(r.get("ok") is False and r.get("error") == "inner bug",
              "a TypeError raised inside the method keeps its own message", str(r))
        check(probe.fine() == {"ok": True, "x": 1}, "a normal answer passes through untouched")
        check(probe.arity(1) == {"ok": True, "a": 1, "b": 2} and probe.arity(a=3, b=4) == {"ok": True, "a": 3, "b": 4},
              "positional and keyword arguments reach the method")
        r = probe.arity()
        check(r.get("ok") is False and "invalid arguments" in r.get("error", ""),
              "wrong arity keeps the 'invalid arguments' message", str(r))
        r = probe.arity(1, 2, 3)
        check(r.get("ok") is False and "invalid arguments" in r.get("error", ""),
              "too many arguments is reported as invalid arguments", str(r))
        check(Probe.fine.__name__ == "fine" and inspect.isfunction(Probe.fine),
              "the wrapper is a plain function that keeps the name (pywebview lists members with inspect)")
        check(getattr(Probe.fine, "_api_method", False) is True, "the wrapper carries the _api_method marker")
        signature_calls: list[object] = []
        real_signature = inspect.signature

        def counting_signature(fn, *a, **kw):
            signature_calls.append(fn)
            return real_signature(fn, *a, **kw)

        with patch.object(inspect, "signature", counting_signature):
            class Counted:
                @api_method
                def one(self, x):
                    return {"ok": True}

            at_definition = len(signature_calls)
            Counted().one(1)
            Counted().one(2)
        check(at_definition == 1 and len(signature_calls) == 1,
              "the signature is read once when decorating, not on every call", str(len(signature_calls)))

    # C. coverage guard: a public method added later without the decorator fails the suite
    public = [name for name, _fn in inspect.getmembers(Api, inspect.isfunction)
              if not name.startswith("_") and name != "dispatch"]
    unwrapped = [name for name in public if not getattr(getattr(Api, name), "_api_method", False)]
    check(not unwrapped, "every public Api method is decorated with @api_method", str(unwrapped))
    check("vram" in public and getattr(Api.vram, "_api_method", False),
          "vram (public, not in the whitelist) is decorated too")
    stale = sorted(api_mod._DISPATCH_METHODS - set(public))
    check(not stale, "_DISPATCH_METHODS names only methods that exist", str(stale))
    unlisted = sorted(set(public) - api_mod._DISPATCH_METHODS - {"vram"})
    check(not unlisted, "every public method the UI can call is in _DISPATCH_METHODS", str(unlisted))
    check(isinstance(inspect.getattr_static(Api, "bridge_running"), property), "bridge_running stays a plain property")
    check(not hasattr(Api, "api_method"), "the decorator is module level, not an Api member")

    # D. dispatch also catches whatever a non-decorated callable raises
    good_path = os.path.join(root, "uetl.config.json")
    config.save(good_path, json.loads(json.dumps(config.DEFAULTS)))
    api = Api(good_path)

    def dispatch_safely(name, args):
        try:
            return api.dispatch(name, args)
        except Exception as exc:  # noqa: BLE001
            return {"raised": f"{type(exc).__name__}: {exc}"}

    with patch.object(api, "list_games", side_effect=RuntimeError("boom")):
        r = dispatch_safely("list_games", [])
    check(r.get("ok") is False and "boom" in r.get("error", ""), "dispatch turns a raised exception into an error",
          str(r))
    with patch.object(api, "list_games", side_effect=KeyError()):
        r = dispatch_safely("list_games", [])
    check(r.get("ok") is False and bool(r.get("error")), "dispatch gives a non-empty error for an empty exception",
          str(r))
    with patch.object(api, "list_games", side_effect=TypeError("bad call")):
        r = dispatch_safely("list_games", [])
    check(r.get("ok") is False and "invalid arguments" in r.get("error", ""),
          "dispatch still labels a TypeError of a plain callable as invalid arguments", str(r))
    r = dispatch_safely("entries", ["mygame", "all", "", 0, 1] + [1] * 20)
    check(r.get("ok") is False and "invalid arguments" in r.get("error", ""),
          "dispatch: too many arguments to a decorated method is invalid arguments", str(r))
    r = dispatch_safely("entries", ["mygame"])
    check(r.get("ok") is False and "invalid arguments" not in r.get("error", "") and "raised" not in r,
          "dispatch: a method failure (no such profile) is its own error, not invalid arguments", str(r))


def _mygame_api(folder: str):
    """An Api over a temp config with one profile, ``mygame``, in its own folder of TMP."""
    root = os.path.join(TMP, folder)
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
    cfg["api"]["backend"] = "google"
    config.save(cfg_path, cfg)
    return Api(cfg_path), cfg_path


def check_ollama_url() -> None:
    """Every Ollama admin call goes through ai.ollama_base: /v1, no scheme or /api/... reach one server."""
    import urllib.error  # noqa: PLC0415

    api, cfg_path = _mygame_api("ollamaurl")
    api._ollama_exe = lambda: r"C:\fake\ollama.exe"
    api._ollama_app = lambda: ""
    origin = "http://127.0.0.1:11434"
    requested: list[str] = []

    class Answer:
        def __init__(self, body: dict):
            self._body = json.dumps(body).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return self._body

    def fake_urlopen(req, timeout=None):
        # Strict: only the exact admin URL of the server answers (127.0.0.1 or localhost),
        # anything else is a 404.
        full = req.full_url
        requested.append(full)
        url = full.replace("://localhost:", "://127.0.0.1:")
        if url == origin + "/api/version":
            return Answer({"version": "0.9.9"})
        if url == origin + "/api/tags":
            return Answer({"models": [{"name": "mygame-model:latest", "size": 1000000}]})
        if url == origin + "/api/ps":
            return Answer({"models": []})
        raise urllib.error.HTTPError(full, 404, "not found", {}, None)

    def attempt(fn):
        try:
            return fn(), ""
        except Exception as exc:  # noqa: BLE001
            return None, f"{type(exc).__name__}: {exc}"

    with patch("urllib.request.urlopen", fake_urlopen):
        for given, path in (
            (origin + "/v1", "/api/version"),
            ("127.0.0.1:11434", "/api/tags"),
            ("127.0.0.1:11434/v1/chat/completions", "/api/tags"),
            (origin + "/api/generate", "/api/tags"),
            (origin + "/api/chat", "/api/tags"),
            (origin + "/", "/api/tags"),
        ):
            requested.clear()
            _r, err = attempt(lambda: api._ollama(given, path))
            check(requested == [origin + path] and not err,
                  f"_ollama({given!r}) asks {origin}{path}", f"{requested} {err}")

        requested.clear()
        r, err = attempt(lambda: api.ollama_status(origin + "/v1"))
        check(isinstance(r, dict) and r.get("running") is True and r.get("version") == "0.9.9",
              "ollama_status with a /v1 url finds the server", f"{r} {err}")
        r, err = attempt(lambda: api.list_models("127.0.0.1:11434/v1"))
        check(isinstance(r, dict) and r.get("ok") is True and r.get("count") == 1,
              "list_models with a scheme-less /v1 url lists the models", f"{r} {err}")

        # AP1: the localhost <-> 127.0.0.1 alternative is chosen by the port probe, before the request:
        # 127.0.0.1 closed and localhost answering on ::1 -> one request, straight to [::1]
        requested.clear()
        with patch.object(ollama_admin, "listening_address",
                          lambda base, timeout=0.25, tried=None: "::1" if "://localhost" in base else ""):
            attempt(lambda: api._ollama(origin + "/v1", "/api/version"))
        check(requested == ["http://[::1]:11434/api/version"],
              "a closed 127.0.0.1 is asked on the address of localhost that answers, once", str(requested))

        # a reverse-proxy prefix is kept
        requested.clear()
        attempt(lambda: api._ollama("http://proxy.invalid:8080/prefix/v1", "/api/tags"))
        check(requested[:1] == ["http://proxy.invalid:8080/prefix/api/tags"],
              "_ollama keeps a reverse-proxy path prefix", str(requested))

    # _ollama_base() reads the configured url on every call
    cases = (
        "127.0.0.1:11434/v1",
        origin + "/v1/chat/completions",
        origin + "/api/generate",
        origin + "/api/chat",
        origin + "/",
        origin,
    )
    for given in cases:
        with config.edit(api.config_path) as cfg:
            cfg["api"]["url"] = given
        got, err = attempt(api._ollama_base)
        check(got == origin, f"_ollama_base() with url {given!r} gives the origin", f"{got} {err}")
    with config.edit(api.config_path) as cfg:
        cfg["api"]["url"] = ""
    got, err = attempt(api._ollama_base)
    check(got == origin, "_ollama_base() with an empty url gives the default origin", f"{got} {err}")
    with config.edit(api.config_path) as cfg:
        cfg["api"]["url"] = "http://proxy.invalid:8080/prefix/api/generate"
    got, err = attempt(api._ollama_base)
    check(got == "http://proxy.invalid:8080/prefix", "_ollama_base() keeps a reverse-proxy path prefix",
          f"{got} {err}")


def check_images_state_without_ocr() -> None:
    """Without numpy/PIL the image tab still gets an answer: ok, ocr_deps 'missing', the rest filled."""
    import builtins  # noqa: PLC0415
    import importlib.util  # noqa: PLC0415
    import types  # noqa: PLC0415

    api, _cfg_path = _mygame_api("imgnoocr")
    real_import = builtins.__import__
    # The suite must not depend on the machine having numpy/PIL/...: the OCR module and the
    # package lookup are faked, never imported for real.
    ocr_stub = types.SimpleNamespace(read_scan_info=lambda images: None, trigger_scan=lambda images: None)

    def importing(outcome):
        """A builtins.__import__ whose ``from .. import image_translate`` raises ``outcome``
        (an exception) or gives it back (a module); every other import is the real one."""
        def fake_import(name, globals=None, locals=None, fromlist=(), level=0):  # noqa: A002
            if level == 3 and "image_translate" in (fromlist or ()):
                if isinstance(outcome, BaseException):
                    raise outcome
                return types.SimpleNamespace(image_translate=outcome)
            return real_import(name, globals, locals, fromlist, level)
        return fake_import

    fake_import = importing(ModuleNotFoundError("No module named 'numpy'", name="numpy"))

    def find_spec_missing(*absent):
        """importlib.util.find_spec as if every OCR package were installed, except ``absent``."""
        def fake_find_spec(name, package=None):
            return None if name in absent else types.SimpleNamespace(name=name)
        return fake_find_spec

    def state():
        try:
            return api.images_state("mygame")
        except Exception as exc:  # noqa: BLE001
            return {"raised": f"{type(exc).__name__}: {exc}"}

    with patch("builtins.__import__", importing(ocr_stub)), \
            patch.object(importlib.util, "find_spec", find_spec_missing()):
        ok_state = state()
        module_ok = Api._image_translate_module()
        deps_ok = Api._image_deps_available()
    check(ok_state.get("ok") is True and ok_state.get("ocr_deps") == "ok",
          "images_state with the OCR packages installed: ocr_deps 'ok'",
          str({k: ok_state.get(k) for k in ("ok", "error", "ocr_deps", "raised")}))
    check(module_ok is ocr_stub and deps_ok is True,
          "the helpers hand back the module and True when the packages are there", f"{module_ok!r} {deps_ok!r}")

    log_before = list(api._game_images("mygame").log)
    with patch("builtins.__import__", fake_import):
        r = state()
        r2 = state()
    check(r.get("ok") is True, "images_state still answers ok when the OCR packages cannot be imported",
          str({k: r.get(k) for k in ("ok", "error", "raised")}))
    check(r.get("ocr_deps") == "missing", "ocr_deps is 'missing' when the OCR packages cannot be imported",
          str(r.get("ocr_deps")))
    scan = r.get("scan") or {}
    check(scan.get("state") == "idle" and "seq" in scan, "scan comes from the in-memory state", str(scan))
    check(all(k in r for k in ("models", "textures", "cache_version", "requests", "enabled", "log")),
          "the other fields are still there", str(sorted(r)))
    check(r2.get("ok") is True and r2.get("ocr_deps") == "missing", "a second poll gives the same answer",
          str({k: r2.get(k) for k in ("ok", "error", "ocr_deps", "raised")}))
    check(list(api._game_images("mygame").log) == log_before, "polling without the OCR packages does not write to the log",
          str(list(api._game_images("mygame").log)[len(log_before):]))

    # A broken install fails at import time with something that is not an ImportError (numpy's own
    # sanity check, a binary mismatch, a DLL that will not load): still 'missing', never an error.
    for exc in (
        ImportError("DLL load failed while importing cv2"),
        RuntimeError("The current Numpy installation fails to pass a sanity check"),
        OSError("cannot load library 'onnxruntime.dll'"),
        ValueError("numpy.dtype size changed, may indicate binary incompatibility"),
    ):
        label = type(exc).__name__
        with patch("builtins.__import__", importing(exc)), \
                patch.object(importlib.util, "find_spec", find_spec_missing()):
            r = state()
            try:
                module = Api._image_translate_module()
            except Exception as raised:  # noqa: BLE001
                module = f"raised {type(raised).__name__}: {raised}"
        check(r.get("ok") is True and r.get("ocr_deps") == "missing",
              f"an import that raises {label} is 'missing' too, never an error",
              str({k: r.get(k) for k in ("ok", "error", "ocr_deps", "raised")}))
        check(module is None, f"_image_translate_module gives None when the import raises {label}", repr(module))
        check(isinstance(r.get("scan"), dict) and "state" in r["scan"],
              f"the scan state is still there when the import raises {label}", str(r.get("scan")))

    # find_spec failing alone (a package not installed at all) is 'missing' too
    with patch.object(Api, "_image_deps_available", staticmethod(lambda: False)):
        r = state()
    check(r.get("ok") is True and r.get("ocr_deps") == "missing",
          "ocr_deps is 'missing' when a package is not installed", str({k: r.get(k) for k in ("ok", "ocr_deps")}))
    with patch("builtins.__import__", importing(ocr_stub)), \
            patch.object(importlib.util, "find_spec", find_spec_missing("cv2")):
        r = state()
        deps = Api._image_deps_available()
    check(r.get("ok") is True and r.get("ocr_deps") == "missing" and deps is False,
          "one OCR package that find_spec cannot find makes ocr_deps 'missing'",
          str({k: r.get(k) for k in ("ok", "error", "ocr_deps")}) + f" deps={deps}")

    def find_spec_raises(name, package=None):
        raise ValueError(f"{name}.__spec__ is None")

    with patch.object(importlib.util, "find_spec", find_spec_raises):
        deps = Api._image_deps_available()
    check(deps is False, "a find_spec that raises counts as 'not available'", repr(deps))

    # the frontend must test the string, not the old boolean
    js = _read_web("app.js")
    check("r.ocr_deps === 'missing'" in js and "!r.ocr_deps" not in js,
          "app.js shows the install hint for ocr_deps === 'missing'")


def check_images_state_version() -> None:
    """images_state reads the cache.lua version through bridge.read_version."""
    api, _cfg_path = _mygame_api("imgversion")
    images = os.path.join(api._mod_dir("mygame"), "images")
    cache = os.path.join(images, "cache.lua")
    os.makedirs(images, exist_ok=True)

    r = api.images_state("mygame")
    check(r.get("cache_version") == 0 and r.get("has_cache") is False, "no cache.lua: version 0, has_cache False",
          str({k: r.get(k) for k in ("cache_version", "has_cache")}))

    with open(cache, "w", encoding="utf-8") as fh:
        fh.write("-- version 123\nreturn {}\n")
    r = api.images_state("mygame")
    check(r.get("cache_version") == 123 and r.get("has_cache") is True, "cache.lua header gives the version",
          str({k: r.get(k) for k in ("cache_version", "has_cache")}))

    with open(cache, "w", encoding="utf-8") as fh:
        fh.write("-- version 9 -- generated\nreturn {}\n")
    r = api.images_state("mygame")
    check(r.get("cache_version") == 9, "a header with trailing text still gives the version",
          str(r.get("cache_version")))

    with patch.object(bridge_mod, "read_version", return_value=555):
        r = api.images_state("mygame")
    check(r.get("cache_version") == 555, "images_state delegates to bridge.read_version", str(r.get("cache_version")))

    with open(cache, "w", encoding="utf-8") as fh:
        fh.write("return {}\n")
    r = api.images_state("mygame")
    check(r.get("cache_version") == 0, "a cache.lua without a header: version 0", str(r.get("cache_version")))


def check_list_games_broken_store() -> None:
    """One broken profile (corrupt store, unreadable folder) never hides the other games of list_games."""
    from uetl.gui import api as api_mod  # noqa: PLC0415
    from uetl.store import Store  # noqa: PLC0415

    root = os.path.join(TMP, "broken")
    cfg_path = os.path.join(root, "uetl.config.json")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    stores = {}
    for slug, project, exe_name in (("mygame", "MyGame", "MyGame-Win64-Shipping.exe"),
                                    ("badgame", "BadGame", "BadGame-Win64-Shipping.exe")):
        exe = make_game(root, project, exe_name)
        stores[slug] = os.path.join(root, "profiles", slug, "translations.json")
        config.add_game(cfg, slug, {
            "game_exe": exe, "process": exe_name, "engine": "5.2", "store": stores[slug],
            "lang": "en",
        }, make_current=(slug == "mygame"))
    config.save(cfg_path, cfg)
    good = Store(stores["mygame"])
    good.ensure("はい")
    good.save()
    os.makedirs(os.path.dirname(stores["badgame"]), exist_ok=True)
    with open(stores["badgame"], "w", encoding="utf-8") as fh:
        fh.write("{ not json")
    api = Api(cfg_path)

    def rows(r: dict) -> dict:
        return {g["slug"]: g for g in r.get("games", [])}

    def good_row_is_intact(by_slug: dict) -> bool:
        row = by_slug.get("mygame", {})
        return (not row.get("store_error") and row.get("total") == 1 and row.get("current") is True
                and row.get("exe", "").endswith("MyGame-Win64-Shipping.exe")
                and row.get("name") == "MyGame-Win64-Shipping.exe")

    def zeroed(row: dict) -> bool:
        return all(row.get(k) == 0 for k in ("total", "translated", "pending"))

    r = api.list_games()
    check(r.get("ok") is True, "a corrupt store does not fail the whole list", str(r.get("error")))
    by_slug = rows(r)
    check(set(by_slug) == {"mygame", "badgame"}, "both games are listed", str(sorted(by_slug)))
    check(bool(by_slug.get("badgame", {}).get("store_error")), "the broken game carries store_error",
          str(by_slug.get("badgame")))
    check(zeroed(by_slug.get("badgame", {})), "a broken store counts 0 / 0 / 0", str(by_slug.get("badgame")))
    check(good_row_is_intact(by_slug), "the healthy game keeps its numbers and fields", str(by_slug.get("mygame")))
    check(by_slug.get("mygame", {}).get("store_error") == "", "a healthy row has store_error ''",
          repr(by_slug.get("mygame", {}).get("store_error", "<missing>")))
    check({"slug", "exe", "name", "engine", "source_lang", "lang", "current", "installed", "ue4ss",
           "mod_enabled", "total", "translated", "pending", "store_error"} <= set(by_slug.get("badgame", {})),
          "the broken row has the same keys as a healthy one", str(sorted(by_slug.get("badgame", {}))))
    check(all(k in r for k in ("current", "languages", "source_languages", "native_names", "offline_pairs")),
          "the rest of the answer is unchanged", str(sorted(r)))

    # a store that fails with something other than bad JSON (locked file, entry without 'source')
    real_load = Store.load

    def flaky_load(path):
        if str(path).endswith(os.path.join("badgame", "translations.json")):
            raise PermissionError("locked")
        return real_load(path)

    with patch.object(Store, "load", staticmethod(flaky_load)):
        r = api.list_games()
    by_slug = rows(r)
    check(r.get("ok") is True and set(by_slug) == {"mygame", "badgame"},
          "an unreadable store (PermissionError) does not hide the list", str(r.get("error") or sorted(by_slug)))
    check("locked" in by_slug.get("badgame", {}).get("store_error", ""),
          "the PermissionError text is in store_error", str(by_slug.get("badgame")))
    check(good_row_is_intact(by_slug), "the healthy game is intact next to an unreadable one",
          str(by_slug.get("mygame")))

    # a failure in the other fields of one game (filesystem checks) still gives a full row
    real_enabled = api_mod.installer.mod_enabled

    def flaky_enabled(work):
        if "BadGame" in str(work):
            raise OSError("disk gone")
        return real_enabled(work)

    with patch.object(api_mod.installer, "mod_enabled", flaky_enabled):
        r = api.list_games()
    by_slug = rows(r)
    bad = by_slug.get("badgame", {})
    check(r.get("ok") is True and set(by_slug) == {"mygame", "badgame"},
          "a failing filesystem check does not drop the game", str(r.get("error") or sorted(by_slug)))
    check(bad.get("exe", "").endswith("BadGame-Win64-Shipping.exe") and bad.get("lang") == "en"
          and bad.get("source_lang") == "ja" and bad.get("mod_enabled") is False,
          "that row keeps exe / languages (the UI reads them) and defaults the failed field", str(bad))
    check("disk gone" in bad.get("store_error", ""), "the failure text is in store_error", str(bad))
    check(good_row_is_intact(by_slug), "the healthy game is intact next to it", str(by_slug.get("mygame")))

    # several parts of ONE game fail (the folder check and the store): every cause is in store_error
    with patch.object(api_mod.installer, "mod_enabled", flaky_enabled), \
            patch.object(Store, "load", staticmethod(flaky_load)):
        r = api.list_games()
    by_slug = rows(r)
    bad = by_slug.get("badgame", {})
    check(r.get("ok") is True and set(by_slug) == {"mygame", "badgame"},
          "two failures in one game do not drop it either", str(r.get("error") or sorted(by_slug)))
    check("disk gone" in bad.get("store_error", "") and "locked" in bad.get("store_error", ""),
          "store_error carries every failure of the game, not only the first", repr(bad.get("store_error")))
    check(bad.get("store_error") == "disk gone; locked", "the failures are joined with '; ', in the order they were read",
          repr(bad.get("store_error")))
    check(zeroed(bad) and bad.get("exe", "").endswith("BadGame-Win64-Shipping.exe"),
          "that row is still the default shape with its identity", str(bad))
    check(good_row_is_intact(by_slug), "the healthy game is intact next to it", str(by_slug.get("mygame")))

    # a game block that cannot even be read (game_exe not a string) is still listed, with default fields
    raw = config.load(cfg_path)
    raw["games"]["badgame"]["game_exe"] = ["not", "a", "path"]
    config.save(cfg_path, raw)
    r = Api(cfg_path).list_games()
    by_slug = rows(r)
    bad = by_slug.get("badgame", {})
    check(r.get("ok") is True and set(by_slug) == {"mygame", "badgame"},
          "a game with a corrupt game_exe is still listed", str(r.get("error") or sorted(by_slug)))
    check(bad.get("exe") == "" and bad.get("installed") is False and bool(bad.get("store_error")),
          "its row is the default shape with the error text", str(bad))
    check(good_row_is_intact(by_slug), "and the healthy game is intact", str(by_slug.get("mygame")))


def check_set_settings_unknown_slug() -> None:
    """A style sent with a slug that does not exist is refused whole; it never lands in the global style."""
    api, cfg_path = _mygame_api("unkslug")

    def snapshot() -> dict:
        raw = config.load(cfg_path)
        return {"api": json.dumps(raw["api"], sort_keys=True),
                "global_style": raw["translation"].get("style", ""),
                "game_style": raw["games"]["mygame"].get("style", "")}

    before = snapshot()
    r = api.set_settings({"style": "global?", "slug": "does-not-exist", "batch": 9})
    after = snapshot()
    check(r.get("ok") is False and "does-not-exist" in str(r.get("error")),
          "an unknown slug sent with a style is an error naming the slug", str(r))
    check(after["global_style"] == before["global_style"] and after["game_style"] == before["game_style"],
          "an unknown slug saves no style, global or per game", f"{before} -> {after}")
    check(after["api"] == before["api"], "the other keys of the refused call are not half-applied",
          f"{before['api']} -> {after['api']}")

    r = api.dispatch("set_settings", [{"style": "x", "slug": "does-not-exist"}])
    check(r.get("ok") is False and snapshot()["global_style"] == before["global_style"],
          "the same refusal through dispatch", str(r))

    # an existing slug and no slug at all keep working
    r = api.set_settings({"style": "mine", "slug": "mygame"})
    after = snapshot()
    check(r.get("ok") is True and after["game_style"] == "mine" and after["global_style"] == before["global_style"],
          "an existing slug saves the style on that profile only", f"{r} {after}")
    r = api.set_settings({"style": "current game"})
    check(r.get("ok") is True and snapshot()["game_style"] == "current game",
          "no slug: the style goes to the current game", str(r))

    # a slug that is sent without a style is still ignored (it is only read for the style)
    r = api.set_settings({"batch": 3, "slug": "does-not-exist"})
    check(r.get("ok") is True and config.load(cfg_path)["api"]["batch"] == 3,
          "a slug without a style is ignored", str(r))

    # no game at all: the global style stays the fallback, an explicit slug is still an error
    empty_path = os.path.join(TMP, "unkslug", "empty.json")
    config.save(empty_path, json.loads(json.dumps(config.DEFAULTS)))
    empty_api = Api(empty_path)
    r = empty_api.set_settings({"style": "g", "slug": "x"})
    check(r.get("ok") is False and config.load(empty_path)["translation"].get("style", "") == "",
          "no games and an explicit slug: refused, global style untouched", str(r))
    r = empty_api.set_settings({"style": "g"})
    check(r.get("ok") is True and config.load(empty_path)["translation"].get("style") == "g",
          "no games and no slug: the style is the global one", str(r))


def check_remove_profile_store_locks() -> None:
    """Deleting a profile also sweeps the *.lock files a Store.edit leaves in its data folder (and only those)."""
    api, _cfg_path = _mygame_api("profilelocks")
    root = os.path.join(TMP, "profilelocks", "tree")

    def make_profile(base: str, slug: str = "mygame") -> tuple[str, str]:
        folder = os.path.join(base, "profiles", slug)
        os.makedirs(folder, exist_ok=True)
        store = os.path.join(folder, "translations.json")
        with open(store, "w", encoding="utf-8") as fh:
            json.dump({"entries": []}, fh)
        return folder, store

    # (1) the store and its .lock only: both go, the folder goes, nothing is preserved
    folder, store = make_profile(os.path.join(root, "a"))
    open(store + ".lock", "w").close()
    try:
        r = api._remove_profile_store(store)
    except Exception as exc:  # noqa: BLE001
        r = f"raised {type(exc).__name__}: {exc}"
    check(r == (True, False), "store + .lock only: removed, nothing preserved", str(r))
    check(not os.path.exists(folder), "store + .lock only: the profile folder is gone", str(os.listdir(folder))
          if os.path.isdir(folder) else "")

    # (2) a user file in the folder keeps it, the .lock is still swept
    folder, store = make_profile(os.path.join(root, "b"))
    open(store + ".lock", "w").close()
    open(os.path.join(folder, "other.lock"), "w").close()
    with open(os.path.join(folder, "notes.txt"), "w", encoding="utf-8") as fh:
        fh.write("keep")
    os.makedirs(os.path.join(folder, "images_backup"))
    r = api._remove_profile_store(store)
    check(r == (True, True), "a user file in the folder: the folder is preserved", str(r))
    check(os.path.isfile(os.path.join(folder, "notes.txt")) and os.path.isdir(os.path.join(folder, "images_backup")),
          "notes.txt and images_backup are kept")
    check(not os.path.exists(store + ".lock") and not os.path.exists(os.path.join(folder, "other.lock")),
          "every *.lock directly in the folder is gone", str(os.listdir(folder)))

    # (3) a *.lock inside a sub folder is never touched; the sub folder keeps the profile folder alive
    folder, store = make_profile(os.path.join(root, "c"))
    sub = os.path.join(folder, "sub")
    os.makedirs(sub)
    open(os.path.join(sub, "inner.lock"), "w").close()
    r = api._remove_profile_store(store)
    check(r == (True, True) and os.path.isfile(os.path.join(sub, "inner.lock")),
          "a .lock in a sub folder is left alone", str((r, os.listdir(sub))))

    # (4) a folder that is not <something>/profiles/<slug>: the guard comes first, the lock stays
    other = os.path.join(root, "d", "elsewhere")
    os.makedirs(other)
    store = os.path.join(other, "translations.json")
    with open(store, "w", encoding="utf-8") as fh:
        json.dump({"entries": []}, fh)
    open(store + ".lock", "w").close()
    r = api._remove_profile_store(store)
    check(r == (True, False) and os.path.isfile(store + ".lock") and os.path.isdir(other),
          "outside a 'profiles' folder nothing but the store is touched", str((r, os.listdir(other))))

    # (5) a lock another process still holds (Windows refuses the delete): no exception, folder preserved
    if os.name == "nt":
        folder, store = make_profile(os.path.join(root, "e"))
        held = open(store + ".lock", "a+b")
        try:
            try:
                r = api._remove_profile_store(store)
            except Exception as exc:  # noqa: BLE001
                r = f"raised {type(exc).__name__}: {exc}"
        finally:
            held.close()
        check(r == (True, True), "a lock that cannot be deleted does not raise: folder preserved", str(r))


def check_duplicate_slugs() -> None:
    """Adding a game never overwrites another profile: a taken name gets -2, -3; a known exe keeps its profile."""
    from uetl import games as games_mod  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    root = os.path.join(TMP, "slugs")
    cfg_path = os.path.join(root, "uetl.config.json")
    config.save(cfg_path, json.loads(json.dumps(config.DEFAULTS)))
    api = Api(cfg_path)
    exes = [make_game(os.path.join(root, folder), "MyGame", "MyGame-Win64-Shipping.exe")
            for folder in ("a", "b", "c", "d")]

    def games() -> dict:
        return config.load(cfg_path)["games"]

    def install(exe: str, name: str | None = None, source: str | None = None, target: str | None = None) -> dict:
        with patch.object(api_mod.installer, "install", side_effect=lambda *a, **k: 0), \
                patch.object(api_mod, "list_processes", return_value=[]):
            return api.install_game(exe, name, source, target)

    def exe_of(slug: str) -> str:
        return games().get(slug, {}).get("game_exe", "")

    def same(first: str, second: str) -> bool:
        return bool(first) and Api._same_path(first, second)

    # three different games whose project name gives the same slug: none overwrites another
    slugs = [install(exe).get("slug") for exe in exes[:3]]
    check(slugs == ["mygame", "mygame-2", "mygame-3"], "same name, different exe: mygame, mygame-2, mygame-3", str(slugs))
    found = games()
    check(set(found) == {"mygame", "mygame-2", "mygame-3"}, "exactly three profiles", str(sorted(found)))
    check(same(exe_of("mygame"), exes[0]), "the first profile keeps its own exe", exe_of("mygame"))
    check(same(exe_of("mygame-2"), exes[1]) and same(exe_of("mygame-3"), exes[2]),
          "each new slug has its own exe", str((exe_of("mygame-2"), exe_of("mygame-3"))))
    check(found.get("mygame-2", {}).get("store") == "profiles/mygame-2/translations.json"
          and found.get("mygame", {}).get("store") == "profiles/mygame/translations.json",
          "each profile has its own translation store", str((found.get("mygame-2"), found.get("mygame"))))

    # an exe that is already registered reuses its profile, whatever name is typed
    with config.edit(cfg_path) as cfg:
        cfg["games"]["mygame"]["style"] = "keep me"
    store_before = games().get("mygame", {}).get("store")
    check(install(exes[1]).get("slug") == "mygame-2" and len(games()) == 3,
          "a known exe without a name reuses its profile", str(sorted(games())))
    r = install(exes[0], "another-name")
    check(r.get("slug") == "mygame" and "another-name" not in games(),
          "a known exe with another typed name reuses its profile, no new one", str((r.get("slug"), sorted(games()))))
    r = install(exes[1], "mygame")
    check(r.get("slug") == "mygame-2" and len(games()) == 3,
          "a name that belongs to another exe does not hijack: the exe's own profile wins", str((r.get("slug"), sorted(games()))))
    check(games()["mygame"].get("style") == "keep me" and games()["mygame"].get("store") == store_before,
          "a reused profile keeps its style and store", str(games()["mygame"]))
    r = install(exes[1], "mygame-2", "ko", "pt-BR")
    found = games()
    check(r.get("ok") and found["mygame-2"].get("source_lang") == "ko" and found["mygame-2"].get("lang") == "pt-BR"
          and found["mygame"].get("source_lang") == "ja" and found["mygame"].get("lang") == "en",
          "the languages go to the reused profile only", str((found["mygame-2"], found["mygame"])))

    # the same exe under several slugs: the requested one, else the most recently used
    with config.edit(cfg_path) as cfg:
        cfg["games"]["mygame-3"]["last_used"] = 10.0
        cfg["games"]["old-copy"] = {**cfg["games"]["mygame-3"], "last_used": 20.0,
                                    "store": "profiles/old-copy/translations.json"}
    r = install(exes[2])
    check(r.get("slug") == "old-copy", "an exe under two slugs: the most recently used one", str(r.get("slug")))
    r = install(exes[2], "mygame-3")
    check(r.get("slug") == "mygame-3", "an exe under two slugs: the requested one if it is among them",
          str(r.get("slug")))

    # a profile with the wanted slug but no exe yet is adopted, not skipped
    with config.edit(cfg_path) as cfg:
        cfg["games"]["emptyone"] = {"game_exe": "", "store": "profiles/emptyone/translations.json",
                                    "source_lang": "ja", "lang": "en"}
    r = install(exes[3], "emptyone")
    check(r.get("slug") == "emptyone" and same(exe_of("emptyone"), exes[3]) and "emptyone-2" not in games(),
          "a profile with the wanted slug and an empty exe is adopted", str((r.get("slug"), sorted(games()))))

    # the choice itself, without any installer
    pick = getattr(Api, "_pick_slug", None)

    def picked(games_map: dict, exe: str, wanted: str, *launcher: str) -> str:
        try:
            return pick(games_map, exe, wanted, *launcher)
        except Exception as exc:  # noqa: BLE001
            return f"raised {type(exc).__name__}: {exc}"

    x, y, z = (os.path.join(root, "pure", name) for name in ("x.exe", "y.exe", "z.exe"))
    check(picked({"a": {"game_exe": x}}, y, "a") == "a-2", "pick: a taken slug with another exe gets -2",
          picked({"a": {"game_exe": x}}, y, "a"))
    check(picked({"a": {"game_exe": x}, "a-2": {"game_exe": y}}, y, "a") == "a-2", "pick: the exe's own profile wins")
    check(picked({"a": {"game_exe": x}, "a-2": {"game_exe": z}}, y, "a") == "a-3", "pick: -2 taken too gives -3")
    check(picked({"a": {"game_exe": x}}, y, "b") == "b", "pick: a free slug is used as is")
    check(picked({"a": {"game_exe": ""}}, y, "a") == "a", "pick: a taken slug with an empty exe is adopted")
    check(picked({"a": {"game_exe": x}, "b": {"game_exe": x}}, x, "zzz") == "a", "pick: no last_used: the first")
    check(picked({"a": {"game_exe": x, "last_used": 1}, "b": {"game_exe": x, "last_used": 2}}, x, "zzz") == "b",
          "pick: the greatest last_used")
    check(picked({"a": {"game_exe": x}, "b": {"game_exe": x, "last_used": 2}}, x, "a") == "a",
          "pick: the requested slug beats last_used")
    check(picked({"a": {"game_exe": x.upper() if os.name == "nt" else x}}, x, "q") == "a",
          "pick: the exe is compared as a path (case-insensitive on Windows)")

    # A profile saved with a LAUNCHER exe (cli setup --exe <launcher>) is the same game as the shipping binary the
    # launcher resolves to: 'Install / repair' of it repairs it in place, it does not start mygame-2.
    launch_api, launch_cfg = _mygame_api("launcher")
    launch_root = os.path.join(TMP, "launcher")
    real_exe = config.load(launch_cfg)["games"]["mygame"]["game_exe"]
    launcher = os.path.join(launch_root, "MyGame.exe")
    with open(launcher, "wb") as fh:
        fh.write(b"MZ" + b"\0" * (3 * 1024 * 1024))
    resolved = games_mod.resolve_game_exe(launcher)[0]
    check(Api._same_path(resolved, real_exe),
          "setup: the launcher resolves to the shipping binary of the profile", resolved)
    with config.edit(launch_cfg) as cfg:
        cfg["games"]["mygame"]["game_exe"] = launcher
        cfg["games"]["mygame"]["process"] = "MyGame.exe"
        cfg["games"]["mygame"]["style"] = "keep me"
    check(picked({"mygame": {"game_exe": launcher}}, real_exe, "mygame") == "mygame",
          "pick: a profile saved with the launcher is the same game as the binary it resolves to",
          picked({"mygame": {"game_exe": launcher}}, real_exe, "mygame"))
    check(picked({"mygame": {"game_exe": launcher}}, real_exe, "other") == "mygame",
          "pick: ... whatever name was typed", picked({"mygame": {"game_exe": launcher}}, real_exe, "other"))
    check(picked({"mygame": {"game_exe": os.path.join(root, "nowhere", "Game.exe")}}, real_exe, "mygame") == "mygame-2",
          "pick: a stored exe that resolves to nothing is another game (the old rule)")
    check(picked({"mygame": {"game_exe": os.path.join(root, "nowhere", "Gone-Win64-Shipping.exe"),
                             "launcher_exe": launcher}}, real_exe, "mygame", launcher) == "mygame",
          "pick: a profile whose launcher_exe is the launcher that was resolved is the same game",
          picked({"mygame": {"game_exe": os.path.join(root, "nowhere", "Gone-Win64-Shipping.exe"),
                             "launcher_exe": launcher}}, real_exe, "mygame", launcher))
    check(picked({"mygame": {"game_exe": os.path.join(root, "nowhere", "Gone-Win64-Shipping.exe"),
                             "launcher_exe": launcher}}, real_exe, "mygame") == "mygame-2",
          "pick: ... but only when that launcher is the one given")
    check(picked({"mygame": {"game_exe": os.path.join(root, "nowhere", "Gone-Win64-Shipping.exe"),
                             "launcher_exe": os.path.join(root, "nowhere", "Other.exe")}},
                 real_exe, "mygame", launcher) == "mygame-2",
          "pick: another game's launcher_exe does not match")

    with patch.object(api_mod.installer, "install", side_effect=lambda *a, **k: 0), \
            patch.object(api_mod, "list_processes", return_value=[]):
        r = launch_api.install_game(launcher, "mygame")
    found = config.load(launch_cfg)["games"]
    check(r.get("ok") is True and r.get("slug") == "mygame" and set(found) == {"mygame"},
          "Install / repair of a profile saved with the launcher reuses the slug, no mygame-2",
          str((r.get("slug"), sorted(found), r.get("error"))))
    check(same(found["mygame"].get("game_exe", ""), real_exe) and found["mygame"].get("process") == os.path.basename(real_exe),
          "... and the profile now points at the real binary", str(found["mygame"]))
    check(Api._same_path(found["mygame"].get("launcher_exe") or os.path.join(root, "nowhere"), launcher),
          "... with the launcher remembered", str(found["mygame"].get("launcher_exe")))
    check(found["mygame"].get("style") == "keep me" and config.load(launch_cfg)["current"] == "mygame",
          "... keeping the rest of the profile and staying current", str(found["mygame"]))

    # the stored binary is gone (the game was moved) but the profile remembers its launcher: still the same game
    with config.edit(launch_cfg) as cfg:
        cfg["games"]["mygame"]["game_exe"] = os.path.join(root, "nowhere", "Gone-Win64-Shipping.exe")
    with patch.object(api_mod.installer, "install", side_effect=lambda *a, **k: 0), \
            patch.object(api_mod, "list_processes", return_value=[]):
        r = launch_api.install_game(launcher, "mygame")
    found = config.load(launch_cfg)["games"]
    check(r.get("ok") is True and r.get("slug") == "mygame" and set(found) == {"mygame"}
          and same(found["mygame"].get("game_exe", ""), real_exe),
          "a profile whose stored binary is gone but whose launcher_exe matches is repaired in place",
          str((r.get("slug"), sorted(found), found.get("mygame", {}).get("game_exe"))))


def check_install_failure() -> None:
    """The profile is written only after a successful install; a failure answers with the end of the log."""
    import urllib.error  # noqa: PLC0415

    from uetl.gui import api as api_mod  # noqa: PLC0415

    root = os.path.join(TMP, "installfail")
    other_exe = make_game(os.path.join(root, "other"), "OtherGame", "OtherGame-Win64-Shipping.exe")
    exe = make_game(os.path.join(root, "my"), "MyGame", "MyGame-Win64-Shipping.exe")
    cfg_path = os.path.join(root, "uetl.config.json")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(cfg, "othergame", {
        "game_exe": other_exe, "process": "OtherGame-Win64-Shipping.exe", "engine": "5.2",
        "store": os.path.join(root, "profiles", "othergame", "translations.json"), "lang": "en",
    })
    config.save(cfg_path, cfg)
    api = Api(cfg_path)
    at_call: list[dict] = []

    def failing(game_exe, mod_source, **kwargs):
        print("[i] downloading...")
        print("[error] UE4SS was not installed: bad zip")
        print("")
        return 2

    def offline(game_exe, mod_source, **kwargs):
        print("[i] looking up the latest UE4SS release...")
        raise urllib.error.URLError("offline")

    def silent(game_exe, mod_source, **kwargs):
        return 2

    def no_error_marker(game_exe, mod_source, **kwargs):
        print("[i] game: x")
        print("[!] something odd happened")
        print("")
        return 3

    def error_then_noise(game_exe, mod_source, **kwargs):
        print("[i] unpacking")
        print("[error] UE4SS was not installed: bad zip")
        print("[i] cleaning up...")
        print("")
        return 2

    def two_errors(game_exe, mod_source, **kwargs):
        print("[error] first problem: no space left")
        print("[i] retrying")
        print("[error] second problem: bad zip")
        print("[i] giving up, cleaning up...")
        print("[!] nothing was changed")
        return 2

    def succeeding(game_exe, mod_source, **kwargs):
        at_call.append(config.load(cfg_path)["games"])
        print("[ok] mod installed")
        return 0

    def run(fake, *args) -> dict:
        with patch.object(api_mod.installer, "install", side_effect=fake), \
                patch.object(api_mod, "list_processes", return_value=[]):
            return api.install_game(exe, *args)

    def games() -> dict:
        return config.load(cfg_path)["games"]

    before = config.load(cfg_path)
    r = run(failing, "mygame", "ja", "en")
    check(r.get("ok") is False and "bad zip" in r.get("error", ""),
          "a failed install answers with the [error] line of the log", str(r.get("error")))
    check("downloading" in r.get("log", "") and "bad zip" in r.get("log", ""),
          "the failure answer carries the whole log", str(r.get("log")))
    check("slug" not in r, "the failure answer has no slug", str(sorted(r)))
    check(config.load(cfg_path) == before and "mygame" not in games(),
          "a failed install writes nothing: no profile, current unchanged", str(sorted(games())))
    check(any("bad zip" in line for line in list(api._logs)), "the failed install is in the Log tab too",
          str(list(api._logs)[-3:]))

    r = run(offline, "mygame", "ja", "en")
    check(r.get("ok") is False and "offline" in r.get("error", ""), "an installer exception is the error",
          str(r.get("error")))
    check("looking up" in r.get("log", "") and "offline" in r.get("log", ""),
          "the exception answer still has the log, with the cause in it", str(r.get("log")))
    check("mygame" not in games(), "an installer exception creates no profile", str(sorted(games())))

    r = run(silent, "mygame")
    check(r.get("ok") is False and r.get("error") == "installation failed",
          "a failure with no output has the generic error", str(r))
    r = run(no_error_marker, "mygame")
    check(r.get("ok") is False and "something odd happened" in r.get("error", "") and "\n" not in r.get("error", ""),
          "no [error] line: the last non-empty line, one line", repr(r.get("error")))
    # the reason is the [error] line even when the installer prints more lines after it
    r = run(error_then_noise, "mygame")
    check(r.get("ok") is False and "bad zip" in r.get("error", "") and "cleaning up" not in r.get("error", ""),
          "an [error] line followed by other lines: the error is the [error] line, not the last line",
          repr(r.get("error")))
    check("cleaning up" in r.get("log", ""), "the lines after the [error] line are still in the log", str(r.get("log")))
    r = run(two_errors, "mygame")
    check(r.get("ok") is False and "second problem" in r.get("error", "") and "first problem" not in r.get("error", "")
          and "giving up" not in r.get("error", "") and "\n" not in r.get("error", ""),
          "several [error] lines: the LAST [error] line, one line", repr(r.get("error")))
    check("mygame" not in games(), "those failures created no profile", str(sorted(games())))

    # success: the profile exists only AFTER the installer ran
    r = run(succeeding, "mygame", "ko", "pt-BR")
    check(r.get("ok") is True and r.get("slug") == "mygame" and r.get("error") == "" and "mod installed" in r.get("log", ""),
          "a successful install is ok with slug and log", str(r))
    check(len(at_call) == 1 and "mygame" not in at_call[0], "the profile did not exist yet while the installer ran",
          str([sorted(g) for g in at_call]))
    check(games().get("mygame", {}).get("source_lang") == "ko" and config.load(cfg_path)["current"] == "mygame",
          "after the install the profile exists with its languages and is current", str(games().get("mygame")))

    # a failed REINSTALL leaves the existing profile exactly as it was
    api.use_game("othergame")
    snapshot = config.load(cfg_path)
    r = run(failing, "mygame", "ja", "en")
    check(r.get("ok") is False and config.load(cfg_path) == snapshot,
          "a failed reinstall changes nothing (languages, last_used, current)", str(r.get("error")))

    # the mod went in but the config could not be saved: an error that says so, with the log
    with patch.object(api_mod.config, "edit", side_effect=OSError("disk full")):
        r = run(succeeding, "mygame")
    check(r.get("ok") is False and "disk full" in r.get("error", "") and "mod installed" in r.get("log", ""),
          "a config that cannot be saved after the install: ok False, the cause and the log", str(r))
    # The add-game screen shows r.log when there is one and r.error only otherwise: the reason must be IN the log.
    log_lines = [line.strip() for line in r.get("log", "").splitlines() if line.strip()]
    check(bool(log_lines) and log_lines[-1].startswith("[error]") and "disk full" in log_lines[-1]
          and "the mod was installed, but the profile could not be saved" in log_lines[-1],
          "the log of that failure ends with an [error] line that says why", str(log_lines[-2:]))
    check(r.get("error") == log_lines[-1][len("[error]"):].strip() if log_lines else False,
          "the answer's error is that same cause", str((r.get("error"), log_lines[-1:])))
    check(0 <= r.get("log", "").find("mod installed") < r.get("log", "").find("[error]"),
          "the installer output stays before the [error] line", str(r.get("log")))
    check(any("disk full" in line for line in list(api._logs)), "the Log tab has the cause of the profile-save failure",
          str(list(api._logs)[-3:]))


def check_capture_lock() -> None:
    """Two captures never overlap (sys.stdout stays sane); remove/delete refuse while an install is running."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, cfg_path = _mygame_api("capturelock")

    # (1) two captures: the second waits for the first, and stdout comes back to what it was
    original = sys.stdout
    entered, release, second_in = threading.Event(), threading.Event(), threading.Event()

    def hold():
        with api._capture():
            entered.set()
            release.wait(5)

    def second():
        entered.wait(5)
        with api._capture():
            second_in.set()

    # daemon: a regression that leaks the lock leaves `second` blocked in acquire() for good; that must
    # fail the check below (join has a timeout), not keep the interpreter from exiting
    threads = [threading.Thread(target=hold, daemon=True), threading.Thread(target=second, daemon=True)]
    try:
        for thread in threads:
            thread.start()
        entered.wait(5)
        # sys.stdout is a capture buffer right now: no check() until it is restored
        waited = not second_in.wait(0.3)
        release.set()
        for thread in threads:
            thread.join(5)
        restored = second_in.is_set() and sys.stdout is original
    finally:
        release.set()
        sys.stdout = original
    check(waited, "a second capture waits for the first one")
    check(restored, "both captures ran and sys.stdout is back to the original")

    # (2) an install in progress: remove_game_mod / delete_game_profile answer at once, touching nothing
    root = os.path.join(TMP, "capturelock")
    cfg = config.load(cfg_path)
    mygame_exe = cfg["games"]["mygame"]["game_exe"]
    mod = os.path.join(os.path.dirname(mygame_exe), "Mods", "uetl_translator")
    os.makedirs(os.path.join(mod, "scripts"), exist_ok=True)
    with open(os.path.join(mod, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- uetl")
    new_exe = make_game(os.path.join(root, "new"), "NewGame", "NewGame-Win64-Shipping.exe")
    in_install, let_go = threading.Event(), threading.Event()

    def blocking_install(game_exe, mod_source, **kwargs):
        print("[i] downloading...")
        in_install.set()
        let_go.wait(10)
        return 0

    answers: dict[str, dict] = {}
    returned: dict[str, bool] = {}

    def attempt(key: str, fn, *args) -> None:
        def call() -> None:
            answers[key] = fn(*args)

        thread = threading.Thread(target=call, daemon=True)
        thread.start()
        thread.join(3)
        returned[key] = not thread.is_alive()
        if not returned[key]:
            let_go.set()  # it is waiting for the install: let everything unwind
            thread.join(10)

    installing: dict = {}
    try:
        with patch.object(api_mod.installer, "install", side_effect=blocking_install), \
                patch.object(api_mod, "list_processes", return_value=[]):
            installer_thread = threading.Thread(
                target=lambda: installing.update(api.install_game(new_exe, "newgame")), daemon=True)
            installer_thread.start()
            in_install.wait(5)
            # sys.stdout is the install's buffer: no check() and no print here
            attempt("remove", api.remove_game_mod, "mygame", True)
            attempt("delete", api.delete_game_profile, "mygame", "mygame")
            mod_kept = os.path.isfile(os.path.join(mod, "scripts", "main.lua"))
            profile_kept = "mygame" in config.load(cfg_path)["games"]
            let_go.set()
            installer_thread.join(10)
    finally:
        let_go.set()
        sys.stdout = original

    for key in ("remove", "delete"):
        check(returned.get(key) is True, f"{key} does not wait for the install", str(answers.get(key)))
        check(answers.get(key, {}).get("ok") is False and "installation is running" in str(answers.get(key, {}).get("error")),
              f"{key} is refused while an install is running", str(answers.get(key)))
    check(mod_kept and profile_kept, "the refused calls touched neither the mod nor the profile")
    check(installing.get("ok") is True and installing.get("slug") == "newgame",
          "the install itself finished fine", str(installing))
    check(sys.stdout is original, "sys.stdout is intact after all of it")

    # once the install is over both work again
    with patch.object(api_mod, "list_processes", return_value=[]):
        r = api.remove_game_mod("mygame", True)
    check(r.get("ok") is True and r.get("removed") is True and not os.path.exists(mod),
          "remove_game_mod works again after the install", str(r))


def check_remove_mod_images_backup() -> None:
    """Removing the translation copies the translated images to <profile folder>/images_backup first."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, cfg_path = _mygame_api("imgbak")
    root = os.path.join(TMP, "imgbak")
    exe = config.load(cfg_path)["games"]["mygame"]["game_exe"]
    ue4ss = os.path.join(os.path.dirname(exe), "ue4ss")
    mod = os.path.join(ue4ss, "Mods", "uetl_translator")
    mods_txt = os.path.join(ue4ss, "Mods", "mods.txt")
    profile_dir = os.path.join(root, "profiles", "mygame")
    images = os.path.join(mod, "images")

    def listing(folder: str) -> list[str]:
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def build_mod(overrides: str | None, dst_files: dict | None) -> None:
        shutil.rmtree(mod, ignore_errors=True)
        os.makedirs(os.path.join(mod, "scripts"))
        with open(os.path.join(ue4ss, "UE4SS-settings.ini"), "w", encoding="utf-8") as fh:
            fh.write("[General]\n")
        with open(os.path.join(mod, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
            fh.write("-- uetl")
        with open(mods_txt, "w", encoding="utf-8") as fh:
            fh.write("OtherMod : 1\nuetl_translator : 1\n")
        if overrides is not None:
            os.makedirs(images, exist_ok=True)
            with open(os.path.join(images, "overrides.json"), "w", encoding="utf-8") as fh:
                fh.write(overrides)
        if dst_files is not None:
            os.makedirs(os.path.join(images, "dst"), exist_ok=True)
            for name, data in dst_files.items():
                with open(os.path.join(images, "dst", name), "wb") as fh:
                    fh.write(data)

    def remove() -> dict:
        with patch.object(api_mod, "list_processes", return_value=[]):
            return api.remove_game_mod("mygame", True)

    def read(path: str, mode: str = "rb") -> bytes | None:
        try:
            with open(path, mode) as fh:
                return fh.read()
        except OSError:
            return None

    # both overrides.json and dst/ (with its previews)
    build_mod('{"a": 1}', {"menu.png": b"PNG1", "menu.preview.png": b"PNG2"})
    r = remove()
    backup = os.path.join(profile_dir, "images_backup")
    check(r.get("ok") is True and r.get("removed") is True and not os.path.exists(mod),
          "the mod is removed", str(r))
    check(read(os.path.join(backup, "overrides.json")) == b'{"a": 1}', "overrides.json is in images_backup", str(r))
    check(read(os.path.join(backup, "dst", "menu.png")) == b"PNG1"
          and read(os.path.join(backup, "dst", "menu.preview.png")) == b"PNG2",
          "dst/ is in images_backup with its previews", str(os.path.isdir(backup) and os.listdir(backup)))
    check(r.get("images_backup") == backup, "the answer names the backup folder", str(r.get("images_backup")))
    check(any("images_backup" in line for line in list(api._logs)), "the backup is in the Log tab",
          str(list(api._logs)[-3:]))

    # no images work at all: no backup folder, empty answer
    build_mod(None, None)
    r = remove()
    check(r.get("ok") is True and r.get("images_backup") == "" and not os.path.exists(backup + "-2"),
          "a mod without images makes no backup", str((r.get("images_backup"), listing(profile_dir))))
    build_mod(None, {})  # an empty dst/ is nothing either
    r = remove()
    check(r.get("images_backup") == "" and not os.path.exists(backup + "-2"), "an empty dst/ makes no backup",
          str((r.get("images_backup"), listing(profile_dir))))

    # a backup already there is never overwritten: images_backup-2, -3
    build_mod('{"b": 2}', None)
    r = remove()
    second = backup + "-2"
    check(r.get("images_backup") == second and read(os.path.join(second, "overrides.json")) == b'{"b": 2}'
          and not os.path.exists(os.path.join(second, "dst")),
          "only overrides.json: the second backup is images_backup-2, no dst", str((r.get("images_backup"), listing(profile_dir))))
    check(read(os.path.join(backup, "overrides.json")) == b'{"a": 1}', "the first backup is untouched")
    build_mod(None, {"only.png": b"PNG3"})
    r = remove()
    third = backup + "-3"
    check(r.get("images_backup") == third and read(os.path.join(third, "dst", "only.png")) == b"PNG3"
          and not os.path.exists(os.path.join(third, "overrides.json")),
          "only dst/: images_backup-3, no overrides.json", str((r.get("images_backup"), listing(profile_dir))))

    # the copy fails: nothing is removed and no half backup is left behind
    build_mod('{"c": 3}', {"menu.png": b"PNG4"})
    folders_before = listing(profile_dir)
    with patch.object(api_mod.shutil, "copytree", side_effect=OSError("disk full")):
        r = remove()
    check(r.get("ok") is False and "disk full" in str(r.get("error")), "a failed backup is an error with the cause", str(r))
    check(os.path.isfile(os.path.join(mod, "scripts", "main.lua")) and "uetl_translator" in (read(mods_txt, "r") or ""),
          "a failed backup keeps the mod and its mods.txt line")
    check(listing(profile_dir) == folders_before, "a failed backup leaves no partial folder",
          str(listing(profile_dir)))
    r = remove()
    check(r.get("ok") is True and r.get("images_backup") == backup + "-4",
          "and the next try works (images_backup-4)", str(r))

    # the uninstall fails AFTER the copy was made: the copy stays, is logged and is named in the error
    build_mod('{"d": 4}', {"menu.png": b"PNG6"})
    fifth = backup + "-5"
    logs_before = len(api._logs)
    with patch.object(api_mod.installer, "uninstall_mod", side_effect=PermissionError("locked file")):
        r = remove()
    check(r.get("ok") is False and "locked file" in str(r.get("error")), "a failed uninstall is an error with the cause",
          str(r))
    check(fifth in str(r.get("error")) and "images_backup-5" in str(r.get("error")),
          "the error names the backup folder that was made", str(r.get("error")))
    check(read(os.path.join(fifth, "overrides.json")) == b'{"d": 4}' and read(os.path.join(fifth, "dst", "menu.png")) == b"PNG6",
          "the backup is kept whole, not deleted", str(listing(profile_dir)))
    check(any(fifth in line for line in list(api._logs)[logs_before:]),
          "the backup folder is in the Log tab", str(list(api._logs)[logs_before:]))
    check(os.path.isfile(os.path.join(mod, "scripts", "main.lua")), "the mod is still there (the uninstall was refused)")
    # a mod with no images: nothing was copied, so the error is just the cause
    build_mod(None, None)
    folders_before = listing(profile_dir)
    with patch.object(api_mod.installer, "uninstall_mod", side_effect=PermissionError("locked file")):
        r = remove()
    check(r.get("ok") is False and r.get("error") == "locked file" and listing(profile_dir) == folders_before,
          "a failed uninstall with no images work: the plain cause and no backup folder",
          str((r.get("error"), listing(profile_dir))))

    # deleting the whole profile does not back anything up
    del_api, del_cfg = _mygame_api("imgbak-del")
    del_root = os.path.join(TMP, "imgbak-del")
    del_exe = config.load(del_cfg)["games"]["mygame"]["game_exe"]
    del_mod = os.path.join(os.path.dirname(del_exe), "Mods", "uetl_translator")
    os.makedirs(os.path.join(del_mod, "scripts"))
    os.makedirs(os.path.join(del_mod, "images", "dst"))
    with open(os.path.join(del_mod, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- uetl")
    with open(os.path.join(del_mod, "images", "dst", "menu.png"), "wb") as fh:
        fh.write(b"PNG5")
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(del_api, "_remove_uetl_shortcut", return_value="missing"):
        r = del_api.delete_game_profile("mygame", "mygame")
    check(r.get("ok") is True and not os.path.exists(os.path.join(del_root, "profiles", "mygame", "images_backup")),
          "delete_game_profile makes no images backup", str(r))


def _i18n_table() -> dict[str, list[str]]:
    """The T table of i18n.js: English text -> the nine translations (one JSON object per line)."""
    table: dict[str, list[str]] = {}
    with open(os.path.join(ROOT, "uetl", "gui", "web", "i18n.js"), encoding="utf-8") as fh:
        for line in fh:
            text = line.strip().rstrip(",")
            if text.startswith('"') and '": [' in text:
                try:
                    table.update(json.loads("{" + text + "}"))
                except ValueError:
                    continue
    return table


def check_remove_mod_messages() -> None:
    """removeGameMod's confirm and toasts say the images are copied; every text has its 9 translations."""
    app_js = _read_web("app.js")
    start = app_js.find("async function removeGameMod(")
    body = app_js[start:app_js.find("\nasync function ", start + 10)] if start >= 0 else ""
    check(bool(body), "app.js has removeGameMod")
    literals = [text.replace("\\'", "'") for text in re.findall(r"\b(?:t|tpl)\('((?:[^'\\]|\\.)*)'", body)]
    table = _i18n_table()
    check(len(literals) == 5, "removeGameMod uses five texts: confirm, two toasts, not installed and the error fallback", str(literals))
    for text in literals:
        row = table.get(text)
        check(row is not None and len(row) == 9 and all(isinstance(item, str) and item for item in row),
              f"i18n has nine translations of: {text[:60]}", str(None if row is None else len(row)))
        if row:
            holders = set(re.findall(r"\{(\w+)\}", text))
            check(all(set(re.findall(r"\{(\w+)\}", item)) == holders for item in row),
                  f"every translation keeps the placeholders of: {text[:60]}")
    confirm = next((text for text in literals if text.startswith("Remove the translation from")), "")
    toast = next((text for text in literals if "{path}" in text), "")
    check("images_backup" in confirm and "profile folder" in confirm,
          "the confirm text says the images go to images_backup in the profile folder", confirm)
    check("images" in toast and "{path}" in toast, "the toast after a backup names the folder", toast)
    check("r.images_backup" in body, "removeGameMod reads images_backup from the answer")
    check("Remove the translation from \"{name}\"? Your translations are kept, and you can install it again later. Close the game first."
          not in table, "the old confirm text is not left orphaned in i18n.js")


def check_retranslate_precheck() -> None:
    """'Retranslate everything' checks Ollama and the model before it starts; a run that dies says why."""
    from uetl.gui import api as api_mod  # noqa: PLC0415
    from uetl.store import Store, make_id  # noqa: PLC0415
    from uetl.translator_base import TranslatorUnavailable  # noqa: PLC0415

    api, _cfg_path = _mygame_api("retrcheck")
    store_path = api._store_path("mygame")
    os.makedirs(os.path.dirname(store_path), exist_ok=True)
    with Store.edit(store_path) as seeded:
        for text in ("one", "two", "three"):
            seeded.ensure(text)
        seeded.set_translation(make_id("one"), "Uno")

    class _Fake:
        uses_ollama = True
        url = "http://127.0.0.1:11434/api/generate"
        model = "qwen3:8b"
        batch = 8
        target_lang = "English"

        def __init__(self, **attrs):
            self.calls = 0
            self.error: Exception | None = None
            for key, value in attrs.items():
                setattr(self, key, value)

        def translate_all(self, entries, on_progress=None, ignore_limit=False, context="",
                          workers=1, should_stop=None, rejected=None):
            self.calls += 1
            if self.error is not None:
                raise self.error
            return {e.id: "RT: " + e.source for e in entries}

    def store_bytes() -> bytes:
        with open(store_path, "rb") as fh:
            return fh.read()

    original_bytes = store_bytes()

    def reset_store() -> None:
        with open(store_path, "wb") as fh:
            fh.write(original_bytes)

    def targets() -> list[str]:
        return sorted(row["target"] for row in api.entries("mygame", "all")["rows"] if row["target"])

    def run(fake, force: bool = True):
        """translate_pending with the fake; returns (answer, how many times _bulk_workers ran)."""
        api._make_translator = lambda *a, **kw: fake
        with patch.object(api_mod, "list_processes", return_value=[]), \
                patch.object(api, "_bulk_workers", return_value=1) as bulk:
            r = api.translate_pending("mygame", 0, force)
            api._translate_job.join(timeout=20)
        return r, bulk.call_count

    def alive() -> bool:
        return api._translate_job.running

    off = {"ok": True, "running": False, "error": "connection refused - the server is not running"}
    on = {"ok": True, "running": True, "version": "0.0.0"}

    def models(*names: str) -> dict:
        return {"ok": True, "models": [{"name": name} for name in names], "count": len(names)}

    check(api._progress.get("error") == "", "_progress starts with an empty error", str(api._progress))

    # server down: the answer is immediate, nothing starts
    fake = _Fake()
    progress_before = dict(api._progress)
    with patch.object(api, "ollama_status", return_value=off), \
            patch.object(api, "list_models", side_effect=AssertionError("no model list without a server")):
        r, bulk_calls = run(fake)
    check(r.get("ok") is False and "Ollama" in str(r.get("error")) and "not running" in str(r.get("error")),
          "server down: the answer is an error that names Ollama", str(r))
    check(fake.calls == 0 and not alive() and store_bytes() == original_bytes,
          "server down: no thread, no translation, store untouched", f"{fake.calls} {alive()}")
    check(bulk_calls == 0, "server down: _bulk_workers (nvidia-smi) never ran", str(bulk_calls))
    check(dict(api._progress) == progress_before and api._progress.get("running") is False,
          "server down: _progress untouched", str(api._progress))
    reset_store()

    # the status itself fails ({ok: False}, what @api_method answers when it cannot even read the config):
    # that cause is the answer, not "Ollama is not running"
    for status, expected in (
        ({"ok": False, "error": "unreadable config"}, "unreadable config"),
        ({"ok": False}, "could not read the Ollama status"),
    ):
        fake = _Fake()
        with patch.object(api, "ollama_status", return_value=status), \
                patch.object(api, "list_models", side_effect=AssertionError("no model list without a status")):
            r, bulk_calls = run(fake)
        check(r.get("ok") is False and r.get("error") == expected,
              f"ollama_status {status}: the answer is {expected!r}", str(r))
        check("not running" not in str(r.get("error")), "... not blamed on a server that is off", str(r))
        check(fake.calls == 0 and not alive() and bulk_calls == 0 and store_bytes() == original_bytes,
              "... and nothing started", f"{fake.calls} {alive()} {bulk_calls}")
        reset_store()

    # model not installed
    fake = _Fake()
    with patch.object(api, "ollama_status", return_value=on), \
            patch.object(api, "list_models", return_value=models("other:latest", "llama3:8b")):
        r, bulk_calls = run(fake)
    check(r.get("ok") is False and "qwen3:8b" in str(r.get("error")),
          "model missing: the error names the model", str(r))
    check(fake.calls == 0 and not alive() and bulk_calls == 0 and store_bytes() == original_bytes,
          "model missing: nothing started", f"{fake.calls} {alive()} {bulk_calls}")
    reset_store()

    # the model list cannot be read
    fake = _Fake()
    with patch.object(api, "ollama_status", return_value=on), \
            patch.object(api, "list_models", return_value={"ok": False, "error": "timeout"}):
        r, _bulk = run(fake)
    check(r.get("ok") is False and "timeout" in str(r.get("error")) and fake.calls == 0 and not alive(),
          "model list failed: its error is the answer", str(r))
    reset_store()
    fake = _Fake()
    with patch.object(api, "ollama_status", return_value=on), \
            patch.object(api, "list_models", return_value={"ok": False}):
        r, _bulk = run(fake)
    check(r.get("ok") is False and r.get("error") == "could not list the Ollama models" and fake.calls == 0
          and not alive(), "model list failed with no text: a plain answer, nothing started", str(r))
    reset_store()

    # no model chosen
    fake = _Fake(model="")
    with patch.object(api, "ollama_status", return_value=on), \
            patch.object(api, "list_models", return_value=models("qwen3:8b")):
        r, _bulk = run(fake)
    check(r.get("ok") is False and "no model" in str(r.get("error")).lower() and fake.calls == 0 and not alive(),
          "empty model: 'no model selected'", str(r))
    reset_store()

    # the same check through the dispatcher (what the page calls)
    api._make_translator = lambda *a, **kw: _Fake()
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api, "_bulk_workers", return_value=1), \
            patch.object(api, "ollama_status", return_value=off):
        r = api.dispatch("translate_pending", ["mygame", 0, True])
    check(r.get("ok") is False and "Ollama" in str(r.get("error")), "dispatch: the page gets the same error", str(r))
    api._translate_job.join(timeout=20)
    reset_store()

    # server and model fine (:latest and case do not matter): the run starts and ends without an error
    for installed in ("qwen3:8b", "QWEN3:8B:latest"):
        fake = _Fake()
        with patch.object(api, "ollama_status", return_value=on), \
                patch.object(api, "list_models", return_value=models("other:latest", installed)):
            r, bulk_calls = run(fake)
        # "Retranslate everything": the translated text and the waiting ones
        check(r.get("ok") is True and fake.calls == 1 and bulk_calls == 1
              and targets() == ["RT: one", "RT: three", "RT: two"],
              f"server and model ok ({installed}): the run starts", f"{r} {fake.calls} {bulk_calls} {targets()}")
        check(api.progress("mygame")["progress"].get("error") == "" and api._progress.get("running") is False,
              "a good run ends with an empty error", str(api._progress))
        reset_store()
    fake = _Fake(model="llama3")
    with patch.object(api, "ollama_status", return_value=on), \
            patch.object(api, "list_models", return_value=models("llama3:latest")):
        r, _bulk = run(fake)
    check(r.get("ok") is True and fake.calls == 1, "'llama3' matches the installed 'llama3:latest'", str(r))
    reset_store()

    # the whole chain with no patched helper: only the real admin URLs of the server answer
    import urllib.error  # noqa: PLC0415

    api._ollama_exe = lambda: r"C:\fake\ollama.exe"
    api._ollama_app = lambda: ""
    server = {"up": False, "tags": ["qwen3:8b"]}

    class _Answer:
        def __init__(self, body: dict):
            self._body = json.dumps(body).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self):
            return self._body

    def fake_urlopen(req, timeout=None):
        full = req.full_url.replace("://localhost:", "://127.0.0.1:")
        if not server["up"]:
            raise urllib.error.URLError("[WinError 10061] connection refused")
        if full == "http://127.0.0.1:11434/api/version":
            return _Answer({"version": "0.9.9"})
        if full == "http://127.0.0.1:11434/api/tags":
            return _Answer({"models": [{"name": name, "size": 1000000} for name in server["tags"]]})
        if full == "http://127.0.0.1:11434/api/ps":
            return _Answer({"models": []})
        raise urllib.error.HTTPError(full, 404, "not found", {}, None)

    with patch("urllib.request.urlopen", fake_urlopen):
        fake = _Fake()
        r, _bulk = run(fake)
        check(r.get("ok") is False and "not running" in str(r.get("error")) and fake.calls == 0,
              "real chain, server off: 'not running'", str(r))
        server["up"] = True
        server["tags"] = ["llama3:latest"]
        fake = _Fake()
        r, _bulk = run(fake)
        check(r.get("ok") is False and "qwen3:8b" in str(r.get("error")) and fake.calls == 0,
              "real chain, server on without the model: names it", str(r))
        server["tags"] = ["llama3:latest", "qwen3:8b"]
        fake = _Fake()
        r, _bulk = run(fake)
        check(r.get("ok") is True and fake.calls == 1, "real chain, server and model there: the run starts", str(r))
    reset_store()

    # only Ollama and only "Retranslate everything" are checked
    boom = {"ollama_status": AssertionError("ollama_status must not be called"),
            "list_models": AssertionError("list_models must not be called")}
    for label, fake, force in (
        ("no uses_ollama (Opus-MT / Google / older fakes)", _Fake(uses_ollama=False), True),
        ("an OpenAI-compatible server", _Fake(url="http://127.0.0.1:1234/v1/chat/completions"), True),
        ("the plain queue (force False)", _Fake(), False),
    ):
        with patch.object(api, "ollama_status", side_effect=boom["ollama_status"]), \
                patch.object(api, "list_models", side_effect=boom["list_models"]):
            r, _bulk = run(fake, force)
        check(r.get("ok") is True and fake.calls == 1 and api._progress.get("running") is False,
              f"no pre-check: {label}", f"{r} {fake.calls}")
        reset_store()
    # a fake with no uses_ollama attribute at all (what the older sections of this file use)
    plain_cls = type("_Plain", (), {"model": "fake", "target_lang": "English", "batch": 8,
                                    "translate_all": _Fake.translate_all})
    plain = plain_cls()
    plain.calls = 0
    plain.error = None
    with patch.object(api, "ollama_status", side_effect=boom["ollama_status"]), \
            patch.object(api, "list_models", side_effect=boom["list_models"]):
        r, _bulk = run(plain)
    check(r.get("ok") is True and plain.calls == 1, "no pre-check: a translator without uses_ollama", str(r))
    reset_store()

    # a run that dies because the AI server went away: the error reaches the page
    api._logs.clear()
    fake = _Fake(uses_ollama=False, error=TranslatorUnavailable("could not talk to the AI server: refused"))
    r, _bulk = run(fake)
    progress = api.progress("mygame")
    check(r.get("ok") is True and progress["progress"].get("running") is False
          and "could not talk" in str(progress["progress"].get("error")),
          "TranslatorUnavailable: progress.error holds the message", str(progress))
    logs = " | ".join(api._logs)
    check("translation failed" in logs and progress["stats"]["failed"] == 0 and store_bytes() == original_bytes,
          "TranslatorUnavailable: still logged, nothing marked failed, nothing lost", logs)
    # the next run clears it
    fake = _Fake(uses_ollama=False)
    run(fake)
    check(api.progress("mygame")["progress"].get("error") == "", "the next run starts with an empty error",
          str(api._progress))
    reset_store()

    # any other failure of the job is shown too
    api._logs.clear()
    fake = _Fake(uses_ollama=False, error=RuntimeError("the model ran out of memory"))
    run(fake)
    progress = api.progress("mygame")["progress"]
    check(progress.get("running") is False and "ran out of memory" in str(progress.get("error"))
          and "translation failed" in " | ".join(api._logs),
          "any other failure: progress.error holds it as well", str(progress))
    run(_Fake(uses_ollama=False), False)
    check(api.progress("mygame")["progress"].get("error") == "", "and is cleared by the next run too",
          str(api._progress))
    reset_store()

    # the page shows the error of a run that ended with one
    app_js = _read_web("app.js")
    start = app_js.find("function pollRestyle(")
    body = app_js[start:app_js.find("\n}\n", start)] if start >= 0 else ""
    check("p.error" in body and "toast(p.error, true)" in body,
          "app.js pollRestyle toasts progress.error when the run ended with one")
    check(0 <= body.find("p.error") < body.find("p.stopped"),
          "the error wins over the 'Nothing to translate again' toast")


class _RetranslateFake:
    """A translator that answers 'RT: <source>' (or whatever ``answer`` says) and never talks to a server."""

    model = "fake"
    target_lang = "English"
    batch = 8

    def __init__(self, answer=None):
        self.answer = answer

    def translate_all(self, entries, on_progress=None, ignore_limit=False, context="",
                      workers=1, should_stop=None, rejected=None):
        entries = list(entries)
        if self.answer is not None:
            return self.answer(entries)
        return {e.id: "RT: " + e.source for e in entries}


def _run_translate_pending(api, fake, force: bool = False):
    """translate_pending with ``fake``; waits for the worker. Never runs nvidia-smi or lists processes."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api._make_translator = lambda *a, **kw: fake
    with patch.object(api_mod, "list_processes", return_value=[]), \
            patch.object(api, "_bulk_workers", return_value=1):
        r = api.translate_pending("mygame", 0, force)
        api._translate_job.join(timeout=20)
    return r


def _lock_held_elsewhere(path: str) -> bool:
    """True when ANOTHER thread cannot take the store lock of ``path`` right now (the caller holds it)."""
    from uetl.store import store_lock  # noqa: PLC0415

    outcome = {"blocked": False}

    def probe() -> None:
        try:
            with store_lock(path, timeout=0.3):
                pass
        except TimeoutError:
            outcome["blocked"] = True

    thread = threading.Thread(target=probe)
    thread.start()
    thread.join()
    return outcome["blocked"]


def check_export_cache_without_mod() -> None:
    """cache.lua goes only into a mod folder that exists: nothing recreates Mods\\uetl_translator."""
    from uetl.store import Store, make_id  # noqa: PLC0415

    api, _cfg_path = _mygame_api("nomod")
    mod_dir = api._mod_dir("mygame")
    mods_dir = os.path.dirname(mod_dir)
    store_path = api._store_path("mygame")
    os.makedirs(os.path.dirname(store_path), exist_ok=True)
    with Store.edit(store_path) as seeded:
        seeded.ensure("one")
        seeded.ensure("two")
    first, second = [row["id"] for row in api.entries("mygame")["rows"]]

    def logs() -> str:
        return " | ".join(api._logs)

    check(not os.path.exists(mod_dir) and not os.path.exists(mods_dir),
          "the profile starts with no mod folder", mod_dir)

    # editing a line (what "Remove the translation" leaves behind: profile and store, no mod)
    r = api.update_entry("mygame", first, "Uno")
    check(r.get("ok") is True, "update_entry works without the mod folder", str(r))
    check(not os.path.exists(mod_dir) and not os.path.exists(mods_dir),
          "editing a line does not recreate Mods\\uetl_translator", mod_dir)
    check(Store.load(store_path).entries[first].target == "Uno", "and the edit is saved")
    check(r.get("cache_exported") is False, "update_entry says the cache was not written", str(r))

    # the "Re-export cache" button
    api._logs.clear()
    r = api.export_cache("mygame")
    check(r.get("ok") is False and r.get("error") == "the translator mod is not installed in this game",
          "export_cache answers that the mod is not installed", str(r))
    check(not os.path.exists(mod_dir) and not os.path.exists(mods_dir),
          "export_cache does not create the mod folder", mod_dir)
    check("cache exported" not in logs(), "export_cache does not log a successful export", logs())

    # CSV import
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(("id", "original", "translation"))
    writer.writerow((second, "two", "Dos"))
    r = api.import_translations("mygame", out.getvalue())
    check(r.get("ok") is True and r.get("updated") == 1, "the CSV import still works", str(r))
    check(r.get("cache_exported") is False, "the import reports that cache.lua was not written", str(r))
    check(Store.load(store_path).entries[second].target == "Dos", "and the rows are saved")
    check(not os.path.exists(mods_dir), "the import does not create the mod folder", mods_dir)

    # a run of the translator: saved, no claim about the cache, no folder
    with Store.edit(store_path) as more:
        more.ensure("three")
    api._logs.clear()
    r = _run_translate_pending(api, _RetranslateFake())
    check(r.get("ok") is True, "translate_pending starts", str(r))
    check(Store.load(store_path).entries[make_id("three")].target == "RT: three",
          "translate_pending saves the translations")
    check(not os.path.exists(mods_dir), "translate_pending does not create the mod folder", mods_dir)
    check("cache exported" not in logs() and "not installed" in logs(),
          "the end-of-run log does not claim a cache export and says the mod is missing", logs())

    # with the mod installed it all writes
    os.makedirs(mod_dir)
    api._logs.clear()
    r = api.export_cache("mygame")
    cache_path = os.path.join(mod_dir, "cache.lua")
    check(r.get("ok") is True and r.get("version", 0) >= 1 and r.get("ready") == 3,
          "with the mod folder, export_cache reports the version", str(r))
    check(os.path.isfile(cache_path) and "cache exported (v" in logs(),
          "and writes cache.lua and logs it", logs())
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(("id", "original", "translation"))
    writer.writerow((second, "two", "Dos!"))
    r = api.import_translations("mygame", out.getvalue())
    check(r.get("ok") is True and r.get("cache_exported") is True,
          "with the mod folder, the import reports the cache as written", str(r))

    # a profile with no game_exe: its mod folder is a relative path; nothing is written in the cwd
    nogame_root = os.path.join(TMP, "noexe")
    os.makedirs(os.path.join(nogame_root, "cwd"), exist_ok=True)
    nogame_cfg = json.loads(json.dumps(config.DEFAULTS))
    nogame_store = os.path.join(nogame_root, "profiles", "mygame", "translations.json")
    config.add_game(nogame_cfg, "mygame", {
        "game_exe": "", "process": "", "engine": "5.2", "store": nogame_store, "lang": "en",
    })
    nogame_cfg["api"]["backend"] = "google"
    nogame_cfg_path = os.path.join(nogame_root, "uetl.config.json")
    config.save(nogame_cfg_path, nogame_cfg)
    nogame_api = Api(nogame_cfg_path)
    os.makedirs(os.path.dirname(nogame_store), exist_ok=True)
    with Store.edit(nogame_store) as seeded:
        seeded.ensure("one")
    entry_id = nogame_api.entries("mygame")["rows"][0]["id"]
    check(not os.path.isabs(nogame_api._mod_dir("mygame")), "a profile without game_exe has a relative mod folder",
          nogame_api._mod_dir("mygame"))
    cwd = os.getcwd()
    os.chdir(os.path.join(nogame_root, "cwd"))
    try:
        r = nogame_api.update_entry("mygame", entry_id, "Uno")
        exported = nogame_api.export_cache("mygame")
        created = os.listdir(".")
    finally:
        os.chdir(cwd)
    check(r.get("ok") is True and Store.load(nogame_store).entries[entry_id].target == "Uno",
          "without game_exe the edit is saved", str(r))
    check(exported.get("ok") is False, "without game_exe export_cache refuses", str(exported))
    check(created == [], "and nothing is written in the working folder", str(created))


def check_cache_export_in_lock() -> None:
    """update_entry and translate_pending write cache.lua INSIDE Store.edit and only when the translations changed."""
    from uetl.store import Store, make_id  # noqa: PLC0415

    api, _cfg_path = _mygame_api("cacheinlock")
    mod_dir = api._mod_dir("mygame")
    os.makedirs(mod_dir, exist_ok=True)
    cache_path = os.path.join(mod_dir, "cache.lua")
    store_path = api._store_path("mygame")
    os.makedirs(os.path.dirname(store_path), exist_ok=True)

    def seed() -> list[str]:
        if os.path.exists(store_path):
            os.remove(store_path)
        with Store.edit(store_path) as seeded:
            for text in ("one", "two", "three"):
                seeded.ensure(text)
            seeded.set_translation(make_id("one"), "Uno")
        return [make_id(text) for text in ("one", "two", "three")]

    def cache_text() -> str:
        with open(cache_path, encoding="utf-8") as fh:
            return fh.read()

    real_export = bridge_mod.export_cache
    held: list[bool] = []

    def spy(store, mod, version=None):
        held.append(_lock_held_elsewhere(store_path))
        return real_export(store, mod, version)

    def logs() -> str:
        return " | ".join(api._logs)

    one, two, _three = seed()

    # update_entry: inside the lock, once per change
    with patch.object(bridge_mod, "export_cache", side_effect=spy):
        r = api.update_entry("mygame", two, "Dos")
    check(r.get("ok") is True and r.get("cache_exported") is True,
          "update_entry answers ok and says the cache was written", str(r))
    check(held == [True], "update_entry writes cache.lua while it still holds the store lock", str(held))
    check('"Dos"' in cache_text(), "and cache.lua has the new line")
    with patch.object(bridge_mod, "export_cache", side_effect=spy):
        r = api.update_entry("mygame", two, "Dos")
    check(r.get("ok") is True and r.get("cache_exported") is False and held == [True],
          "saving the same text exports nothing", f"{r} {held}")
    with patch.object(bridge_mod, "export_cache", side_effect=spy):
        r = api.update_entry("mygame", two, "")
    check(held == [True, True] and '"Dos"' not in cache_text(),
          "clearing a translation does export: the line leaves cache.lua", f"{held}")
    with patch.object(bridge_mod, "export_cache", side_effect=spy):
        r = api.update_entry("mygame", "000000000000", "x")
    check(r.get("ok") is False and r.get("error") == "entry not found" and held == [True, True],
          "an unknown entry exports nothing", f"{r} {held}")

    # update_entry: a cache.lua held open by the game must not lose the edit
    seen_log_lock: list[bool] = []
    real_log = api._log

    def probing_log(message):
        if "cache.lua not written" in str(message):
            seen_log_lock.append(_lock_held_elsewhere(store_path))
        return real_log(message)

    api._logs.clear()
    api._log = probing_log
    try:
        with patch.object(bridge_mod, "export_cache", side_effect=PermissionError("held open")):
            r = api.update_entry("mygame", two, "Dos!")
    finally:
        api._log = real_log
    saved = Store.load(store_path).entries[two]
    check((saved.target, saved.status) == ("Dos!", "translated"),
          "a cache.lua that cannot be written does not lose the edit", f"{saved.target!r} {saved.status}")
    check(r.get("ok") is True and r.get("cache_exported") is False,
          "update_entry still answers ok, with cache_exported False", str(r))
    check("cache.lua not written" in logs() and "held open" in logs(),
          "and logs that cache.lua was not written", logs())
    check(seen_log_lock == [False], "the log line is written after the store lock is released", str(seen_log_lock))

    # translate_pending: inside the lock, once per block that changed something
    seed()
    held.clear()
    with patch.object(bridge_mod, "export_cache", side_effect=spy):
        r = _run_translate_pending(api, _RetranslateFake(), force=True)
    check(r.get("ok") is True and held == [True],
          "translate_pending exports once, while it holds the store lock", f"{r} {held}")
    check('"RT: one"' in cache_text(), "and cache.lua carries the new translation")
    check("translated and cache exported" in logs(),
          "the end-of-run log says the cache was exported", logs())

    seed()
    held.clear()
    with patch.object(bridge_mod, "export_cache", side_effect=spy):
        r = _run_translate_pending(api, _RetranslateFake(), force=False)
    check(r.get("ok") is True and held == [True],
          "the plain queue run also exports inside the lock", f"{r} {held}")

    # nothing changed: nothing is exported and the log does not claim it
    for label, answer, force in (
        ("the AI answers nothing", lambda entries: {}, False),
        ("a forced run gets the same text back", lambda entries: {e.id: e.target for e in entries}, True),
    ):
        seed()
        held.clear()
        api._logs.clear()
        with patch.object(bridge_mod, "export_cache", side_effect=spy):
            r = _run_translate_pending(api, _RetranslateFake(answer), force=force)
        check(r.get("ok") is True and held == [], f"{label}: cache.lua is not rewritten", f"{r} {held}")
        check("cache exported" not in logs(), f"{label}: the end-of-run log does not say 'cache exported'", logs())

    # a cache.lua that cannot be written: logged after the lock, work and translations kept
    seed()
    seen_log_lock.clear()
    api._logs.clear()
    api._log = probing_log
    try:
        with patch.object(bridge_mod, "export_cache", side_effect=PermissionError("held open")):
            _run_translate_pending(api, _RetranslateFake(), force=True)
    finally:
        api._log = real_log
    check(Store.load(store_path).entries[one].target == "RT: one",
          "translate_pending keeps the translations when cache.lua cannot be written")
    check(seen_log_lock == [False], "translate_pending logs it after the store lock is released", str(seen_log_lock))
    check("cache.lua still to write" in logs() and "translation failed" not in logs(),
          "the end-of-run log says cache.lua is still to write", logs())


def _gui_api_source() -> str:
    """The text of the whole ``uetl/gui/api`` package (the Api used to be one file, ``api.py``)."""
    folder = os.path.join(ROOT, "uetl", "gui", "api")
    parts = []
    for name in sorted(os.listdir(folder)):
        if name.endswith(".py"):
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                parts.append(fh.read())
    return "\n".join(parts)


def _read_web(name: str) -> str:
    """One file of the web interface (index.html, i18n.js, ...) as text; static checks read it only here.

    ``app.js`` is not one file any more (5.5): it is every ``js/...`` script of ``index.html``, in the order
    the page loads them, joined into one text.
    """
    web = os.path.join(ROOT, "uetl", "gui", "web")
    if name == "app.js":
        with open(os.path.join(web, "index.html"), encoding="utf-8") as fh:
            sources = re.findall(r'<script src="(js/[^"]+)"></script>', fh.read())
        assert sources, "index.html has no js/ scripts"
        parts = []
        for source in sources:
            with open(os.path.join(web, *source.split("/")), encoding="utf-8") as fh:
                parts.append(fh.read())
        return "\n".join(parts)
    with open(os.path.join(web, name), encoding="utf-8") as fh:
        return fh.read()


def _js_source(js: str, name: str) -> str:
    """The source of a top-level function (or object constant) of app.js, '' when it is not there."""
    found = re.search(rf"^(?:async )?function {name}\(.*?^\}}", js, re.S | re.M)
    found = found or re.search(rf"^const {name} = (?:[^\n]*;$|\{{$.*?^\}};)", js, re.S | re.M)
    return found.group(0) if found else ""


def check_vram_rule() -> None:
    """B10/D27: the fit of a model on the player's card, counted in GiB: fits (+5.0), try (+3.5), closed_only (+1.5), no."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _cfg_path = _mygame_api("vramrule")
    api.set_settings({"backend": "ollama"})
    api._ollama = lambda *args, **kwargs: {"models": []}  # no server: the tier sizes are known without asking it
    models = {tier["id"]: tier["model"] for tier in api_mod.MODEL_TIERS}

    def on_card(mb: int) -> tuple[dict, dict, dict]:
        """model_fit level per tier id, model_tiers fit per tier id, and the model_tiers answer, on a card of mb MiB."""
        api.vram = lambda fresh=False: {"total": mb}
        levels = {tid: api.model_fit(model).get("level") for tid, model in models.items()}
        answer = api.model_tiers()
        return levels, {tier.get("id"): tier.get("fit") for tier in answer.get("tiers", [])}, answer

    check(api_mod.Api.DESKTOP_GB == 1.5 and api_mod.Api.GAME_GB == 3.5,
          "the rule counts 1.5 GB for Windows and 3.5 GB for a game", f"{api_mod.Api.DESKTOP_GB} {api_mod.Api.GAME_GB}")
    check(all("min_vram_gb" not in tier for tier in api_mod.MODEL_TIERS), "MODEL_TIERS has no min_vram_gb")

    plan = [
        (6144, {"extra_light": "try"}),
        (8192, {"extra_light": "fits", "light": "try"}),
        (12288, {"medium": "try"}),
        (16384, {"medium": "fits", "full": "closed_only"}),
        # nvidia-smi reports a little under the nominal size: the rounding absorbs it
        (6140, {"extra_light": "try"}),
        (8188, {"extra_light": "fits", "light": "try"}),
        (12282, {"medium": "try"}),
        (16376, {"medium": "fits", "full": "closed_only"}),
    ]
    for mb, expected in plan:
        levels, fits, _answer = on_card(mb)
        for tid, state in expected.items():
            check(levels.get(tid) == state, f"{mb} MiB: model_fit says {tid} -> {state}", str(levels))
            check(fits.get(tid) == state, f"{mb} MiB: model_tiers says {tid} -> {state}", str(fits))

    # The one-decimal rounding of _mib_to_gib is what absorbs the few MiB nvidia-smi reports under the nominal
    # size, so it is tested at its edges: 8188/8191/8192 MiB are all 8.0 GiB, 8140 MiB (7.949) must NOT round up.
    for mib, gib in ((8188, 8.0), (8191, 8.0), (8192, 8.0), (8140, 7.9), (8141, 8.0), (7164, 7.0), (7117, 7.0),
                     (7116, 6.9), (12282, 12.0), (16376, 16.0), (0, 0.0), (None, 0.0)):
        got = api_mod._mib_to_gib(mib)
        check(got == gib, f"_mib_to_gib({mib}) -> {gib}", str(got))
    # A 7 GiB card (7164 MiB): the smallest model (2.0 + 5.0 = 7.0) must still fit while playing; 7116 MiB is
    # 6.949 GiB, which rounds to 6.9 and is not enough.
    for mb, state in ((7168, "fits"), (7164, "fits"), (7117, "fits"), (7116, "try")):
        levels, fits, _answer = on_card(mb)
        check(levels.get("extra_light") == state and fits.get("extra_light") == state,
              f"{mb} MiB: extra_light -> {state} (the card rounds to one decimal)", str((levels, fits)))

    levels, fits, _answer = on_card(4096)
    check(fits == {"extra_light": "closed_only", "light": "no", "medium": "no", "full": "no"},
          "4 GiB: only the smallest model is left, and only with the game closed", str(fits))
    levels, fits, _answer = on_card(24576)
    check(set(fits.values()) == {"fits"} and set(levels.values()) == {"fits"},
          "24 GiB: every model fits while playing", str(fits))

    on_card(8192)
    fit = api.model_fit(models["extra_light"])
    check(fit.get("total_gb") == 8.0 and fit.get("need_gb") == 2.0 and fit.get("model") == models["extra_light"],
          "model_fit keeps its keys and gives the card in GiB", str(fit))

    # recommended (the biggest that fits while playing, else the biggest worth a try) and recommended_closed
    table = {6144: ("extra_light", "light"), 8192: ("extra_light", "light"), 12288: ("light", "medium"),
             16384: ("medium", "full"), 24576: ("full", "full"), 4096: ("", "extra_light"), 3072: ("", "")}
    for mb, (recommended, closed) in table.items():
        answer = on_card(mb)[2]
        check(answer.get("recommended") == recommended and answer.get("recommended_closed") == closed,
              f"{mb} MiB: recommended {recommended!r}, recommended_closed {closed!r}",
              f"{answer.get('recommended')!r} {answer.get('recommended_closed')!r}")
    check(on_card(8192)[2].get("vram_mb") == 8192, "model_tiers still gives the card size in MiB")

    # the exact edges, on an 8 GiB card
    api.vram = lambda fresh=False: {"total": 8192}
    original_gb = api._model_gb
    try:
        edges = {3.0: "fits", 3.1: "try", 4.5: "try", 4.6: "closed_only", 6.5: "closed_only", 6.6: "no"}
        for need, state in edges.items():
            api._model_gb = lambda _model, need=need: need
            got = api.model_fit("anything").get("level")
            check(got == state, f"{need} GB on an 8 GiB card -> {state}", str(got))
    finally:
        api._model_gb = original_gb

    # no card to read: nothing is recommended and the state is unknown
    api.vram = lambda fresh=False: {"total": 0}
    answer = api.model_tiers()
    check(answer.get("recommended") == "" and answer.get("recommended_closed") == "",
          "no card: nothing is recommended", str(answer.get("recommended")))
    check({tier.get("fit") for tier in answer.get("tiers", [])} == {"unknown"}, "no card: every tier is unknown")
    check(api.model_fit(models["light"]).get("level") == "unknown", "no card: model_fit is unknown")

    # no field computed from the old minimum is left anywhere in the answers
    check(all("min_vram_gb" not in tier for tier in answer.get("tiers", [])), "model_tiers has no min_vram_gb")
    suggested = api.get_settings().get("suggested_tiers", [])
    check(len(suggested) == 4 and all("min_vram_gb" not in tier for tier in suggested),
          "get_settings.suggested_tiers has no min_vram_gb", str(suggested[:1]))

    # D28: the top tier is called Heavy everywhere (its id stays "full")
    check([tier.get("name") for tier in answer.get("tiers", [])] == ["Extra light", "Light", "Medium", "Heavy"]
          and [tier.get("id") for tier in answer.get("tiers", [])] == ["extra_light", "light", "medium", "full"],
          "model_tiers names the tiers Extra light, Light, Medium and Heavy", str(answer.get("tiers")))
    check([tier.get("name") for tier in suggested][-1:] == ["Heavy"], "get_settings.suggested_tiers: the last tier is Heavy")

    # Easy mode 2.1: a model given is measured whatever translator is saved (the AI setup asks about a model
    # while Google is still the translator); with no model given, only the AI gets an answer, so the play
    # check (confirmModelForPlay) stays quiet with Google or Opus-MT.
    api.vram = lambda fresh=False: {"total": 8192}
    for backend in ("google", "opus_mt"):
        api.set_settings({"backend": backend, "model": models["extra_light"]})
        given = api.model_fit(models["extra_light"])
        check(given.get("level") == "fits" and given.get("total_gb") == 8.0 and given.get("need_gb") == 2.0,
              f"{backend} saved: model_fit(model) still measures the model", str(given))
        check(api.model_fit().get("level") == "unknown",
              f"{backend} saved: model_fit() with no model stays unknown", str(api.model_fit()))
    api.set_settings({"backend": "ollama", "model": models["extra_light"]})
    check(api.model_fit().get("level") == "fits", "ollama saved: model_fit() measures the saved model",
          str(api.model_fit()))


def check_ai_setup_test() -> None:
    """Easy mode 2.3: ai_setup_test measures a model with nothing saved; where it ran and the verdict."""
    from uetl.defaults import AI_TEST_GOOD_SECONDS, AI_TEST_SLOW_SECONDS  # noqa: PLC0415
    from uetl.gui.api import translate as translate_mod  # noqa: PLC0415
    from uetl.store import Store  # noqa: PLC0415

    key = Api._ollama_model_key
    gb = 1024 ** 3

    def place(size, size_vram, name="m:latest"):
        return translate_mod.processor_of("m", {"models": [{"name": name, "size": size, "size_vram": size_vram}]}, key)

    check(place(4 * gb, 4 * gb) == ("gpu", 100), "all of it on the card: gpu", str(place(4 * gb, 4 * gb)))
    check(place(100, 95)[0] == "gpu" and place(100, 94)[0] == "mixed", "95% on the card is still gpu, 94% is mixed",
          str((place(100, 95), place(100, 94))))
    check(place(4 * gb, 0) == ("cpu", 0), "nothing on the card: cpu", str(place(4 * gb, 0)))
    check(place(4 * gb, 2 * gb) == ("mixed", 50), "half on the card: mixed, 50%", str(place(4 * gb, 2 * gb)))
    check(place(4 * gb, 4 * gb, name="other") == ("unknown", 0), "the model is not listed: unknown")
    check(translate_mod.processor_of("m", None, key) == ("unknown", 0), "no /api/ps (OpenAI-compatible): unknown")

    verdicts = {s: translate_mod.verdict_of(s) for s in
                (0.1, AI_TEST_GOOD_SECONDS, AI_TEST_GOOD_SECONDS + 0.01, AI_TEST_SLOW_SECONDS, AI_TEST_SLOW_SECONDS + 0.01)}
    check(list(verdicts.values()) == ["good", "good", "slow", "slow", "too_slow"],
          f"verdicts at the limits ({AI_TEST_GOOD_SECONDS} s / {AI_TEST_SLOW_SECONDS} s)", str(verdicts))
    check((AI_TEST_GOOD_SECONDS, AI_TEST_SLOW_SECONDS) == (1, 5), "the limits chosen by the user: 1 s and 5 s")

    api, cfg_path = _mygame_api("aisetuptest")
    built: list[dict] = []
    asked: list[list[dict]] = []

    class FakeAi:
        model = "tiny:latest"
        url = "http://127.0.0.1:11434/api/generate"
        uses_ollama = False  # nothing to count for unloads in this test

        def translate_batch(self, items):
            asked.append(list(items))
            return {item["id"]: "T: " + item["source"] for item in items}

    def make(cfg, slug, bulk=False):
        built.append(json.loads(json.dumps(cfg)))
        return FakeAi()

    ps_answer = {"models": [{"name": "tiny:latest", "size": 2 * gb, "size_vram": 0}]}
    api._make_translator = make
    api._translator_problem = lambda tr: ""
    api._ollama = lambda url, path, payload=None, timeout=6: ps_answer if path == "/api/ps" else {}
    with open(cfg_path, "rb") as fh:
        before = fh.read()

    r = api.ai_setup_test("tiny", "mygame")
    check(r.get("ok") and r.get("processor") == "cpu" and r.get("gpu_percent") == 0 and r.get("verdict") == "good",
          "a fast model on the processor: ran on the cpu, verdict good", str(r))
    check(set(r) >= {"ok", "model", "sample", "translation", "seconds", "load_seconds", "processor", "gpu_percent",
                     "verdict"}, "the answer has every field", str(sorted(r)))
    check(built and built[0]["api"]["backend"] == "ollama" and built[0]["api"]["model"] == "tiny",
          "the translator is built with the AI and the model asked for", str(built[:1] and built[0]["api"]))
    check(len(asked) == 3 and all(len(items) == 1 for items in asked), "three lines, one per request", str(asked))
    check([items[0]["source"] for items in asked] == translate_mod.AI_TEST_SAMPLES["ja"],
          "no text collected: the fixed Japanese lines", str(asked))
    check(r.get("translation") == "T: " + r.get("sample", "?"), "the sample and its translation", str(r))

    store = Store.load(api._store_path("mygame"))
    for text in ("はい", "ゲームを開始する", "セーブしますか？", "とても長い文章がここに入ります。", "つづく"):
        store.ensure(text)
    store.save()
    asked.clear()
    api.ai_setup_test("tiny", "mygame")
    check([items[0]["source"] for items in asked] == ["ゲームを開始する", "セーブしますか？", "とても長い文章がここに入ります。"],
          "collected texts: the three shortest with more than 6 characters", str(asked))

    # The screen does not wait for a test: one left behind stops at its next line, and the new one only
    # measures after that (two models sharing the card would change the numbers).
    order: list[str] = []
    first_line, go_on = threading.Event(), threading.Event()

    class SlowAi(FakeAi):
        def __init__(self, name):
            self.name = name

        def translate_batch(self, items):
            order.append(self.name)
            if self.name == "old" and not go_on.is_set():
                first_line.set()
                go_on.wait(10)
            return super().translate_batch(items)

    api._make_translator = lambda cfg, slug, bulk=False: SlowAi(cfg["api"]["model"])
    answers: dict[str, dict] = {}

    def run_test(name):
        answers[name] = api.ai_setup_test(name, "mygame")

    old = threading.Thread(target=run_test, args=("old",), daemon=True)
    old.start()
    first_line.wait(10)
    new = threading.Thread(target=run_test, args=("new",), daemon=True)
    new.start()
    _wait_until(lambda: api._ai_test_run >= 4)  # two tests above, "old" and "new"
    _wait_until(lambda: len(order) > 1, 0.2)  # (the new one must not get in)
    waited = list(order)
    go_on.set()
    old.join(10)
    new.join(10)
    check(waited == ["old"] and order == ["old", "new", "new", "new"],
          "a newer test waits for the line of the one left behind, which stops there", str((waited, order)))
    check(answers.get("old") == {"ok": False, "replaced": True} and (answers.get("new") or {}).get("ok") is True,
          "the one left behind gives no measure; the newer one does", str(answers))

    # Back, the last button or the ✕ in the middle of a test: the screen says which one it left, and that
    # one stops at its next line. The word can come first (each call has its own thread) or late.
    class CountingAi(FakeAi):
        def translate_batch(self, items):
            order.append("line")
            if len(order) == 1 and leave_at_first:
                api.ai_setup_test_stop("t1")
            return super().translate_batch(items)

    api._make_translator = lambda cfg, slug, bulk=False: CountingAi()
    order.clear()
    leave_at_first = True
    left = api.ai_setup_test("m", "mygame", "t1")
    check(left == {"ok": False, "replaced": True} and order == ["line"], "a test the screen left stops at its next line",
          str((left, order)))
    order.clear()
    leave_at_first = False
    early = api.ai_setup_test("m", "mygame", "t1")  # "t1" was left before this call got to run
    check(early == {"ok": False, "replaced": True} and order == [], "...even when the word got here first", str((early, order)))
    after = api.ai_setup_test("m", "mygame", "t2")
    check(after.get("ok") is True and order == ["line"] * 3, "...and the next test runs whole", str((after, order)))
    api._make_translator = make

    api._translator_problem = lambda tr: "Ollama is not running - start it and try again"
    down = api.ai_setup_test("tiny", "mygame")
    check(down.get("ok") is False and "not running" in str(down.get("error")), "Ollama down: an error", str(down))
    check(api.ai_setup_test("", "mygame").get("ok") is False, "no model: an error")
    with open(cfg_path, "rb") as fh:
        check(fh.read() == before, "uetl.config.json is the same before and after the test")


def check_vram_web() -> None:
    """B10/D27/F19 + D28 on the web side: the 4 states, the GiB label, recommended_closed, Heavy, nine-language texts."""
    app_js, index_html = _read_web("app.js"), _read_web("index.html")
    table = _i18n_table()

    check("1.048576" not in app_js and "r.vram_mb / 1024" in app_js,
          "F19: the wizard shows the card in GiB (vram_mb / 1024)")
    wizard = _js_source(app_js, "rtLoadTiers")
    check("rt.recommended = r.recommended_closed || ''" in wizard and "rtRenderTiers(rt.recommended)" in wizard
          and re.search(r"r\.recommended\b", wizard) is None,
          "the wizard picks and marks recommended_closed, extra_light when there is none")
    check("too_big" not in app_js and "no_game" not in app_js, "app.js no longer knows the old levels")
    check("min_vram_gb" not in app_js and "cards with {min} GB+" not in app_js, "app.js no longer reads min_vram_gb")
    check(re.search(r"\bFull\b", app_js) is None, "app.js has no 'Full' tier name")
    check(re.search(r"const TIER_NAMES = \{[^}]*full: 'Heavy'", app_js) is not None
          and "RT_TIER_NAMES" not in app_js and "SUGGEST_WEIGHT" not in app_js,
          "the tier id full is shown as Heavy in both name tables")
    check("Medium or Full" not in index_html and "Full" not in re.sub(r"data-i18n[-a-z]*=\"[^\"]*\"", "", index_html),
          "index.html does not call a tier Full")
    check("recommended for your card" in _js_source(app_js, "renderSuggestedModels")
          and "tierFacts(" in _js_source(app_js, "renderSuggestedModels")
          and "'model_tiers'" in _js_source(app_js, "loadTierFit"),
          "the Translator tab marks the recommended tier and says the fit of every tier")
    check("tierFacts(tier)" in _js_source(app_js, "rtRenderTiers"), "the wizard rows say the fit of every tier")

    # every text the new code shows has nine translations, and nothing it replaced is left in i18n.js
    code = "".join(_js_source(app_js, name) for name in (
        "modelFitText", "confirmModelForPlay", "tierFacts", "fitStateLabel", "FIT_LABELS", "loadTierFit",
        "renderSuggestedModels", "rtRenderTiers", "rtLoadTiers"))
    literals = {text.replace("\\'", "'") for text in re.findall(r"\b(?:t|tpl)\('((?:[^'\\]|\\.)*)'", code)}
    literals |= {text for text in re.findall(r": '([^']+)'", _js_source(app_js, "FIT_LABELS"))}
    check(len(literals) >= 12, "the fit code uses its texts as literals (t / tpl / FIT_LABELS)", str(len(literals)))
    for text in sorted(literals):
        row = table.get(text)
        check(row is not None and len(row) == 9 and all(isinstance(item, str) and item for item in row),
              f"i18n has nine translations of: {text[:70]}", str(None if row is None else len(row)))
    new_keys = (
        "uses ~{vram} GB",
        "fits while playing",
        "can try while playing, may be slow",
        "only with the game closed",
        "does not fit",
        "recommended for your card",
        "{model} needs about {need} GB of the {total} GB of your card. You can try it while playing, but the game or the translation may get slow.",
        "The game is open. Close it before retranslating: these models are sized for your card with the game closed (model + ~1.5 GB for Windows).",
        "Rule of thumb: Windows keeps ~1.5 GB of the card and a game needs ~3.5 GB more. A model fits while playing if ~5 GB are left after it; with ~3.5 GB left you can try it but it may be slow; with the game closed ~1.5 GB is enough.",
    )
    for key in new_keys:
        row = table.get(key)
        check(row is not None and len(row) == 9 and row[0] == key and all(isinstance(item, str) and item for item in row),
              f"new i18n key with nine entries: {key[:60]}", str(None if row is None else len(row)))
        if row:
            holders = set(re.findall(r"\{(\w+)\}", key))
            check(all(set(re.findall(r"\{(\w+)\}", item)) == holders for item in row),
                  f"every translation keeps the placeholders of: {key[:60]}")
        check(f"'{key}'" in app_js or f'data-i18n="{key}"' in index_html,
              f"the new key is used by app.js or index.html: {key[:60]}")
    for key in ("Full", "fits your PC", "uses ~{vram} GB · cards with {min} GB+",
                "The game is open. Close it before using the Medium or Full model.",
                "Rule of thumb: game + model + ~1 GB must fit. Below ~1 GB free the game may crash on start."):
        check(key not in table, f"the replaced i18n key is gone: {key[:60]}")
    heavy = table.get("Heavy") or []
    check(len(heavy) == 9 and heavy[0] == "Heavy" and heavy[3] == "Pesado" and heavy[4] == "Pesado",
          "Heavy has its nine translations (es and pt-BR: Pesado)", str(heavy))
    check(re.search(r'id="rt-game-open"[^>]*data-i18n="The game is open\. Close it before retranslating', index_html) is not None
          and 'data-i18n="Rule of thumb: Windows keeps ~1.5 GB' in index_html,
          "index.html carries the rewritten static texts")


def check_vram_confirm_runtime() -> None:
    """Runs the real fit functions of app.js under node (skipped without node): which state asks, which only warns,
    and that a warning is still on screen in the LAST toast of launchGame / startBridge (a later toast replaces
    an earlier one, so a warning toasted before the success toast was never read)."""
    node = shutil.which("node")
    if not node:
        print("  [SKIP] node is not installed: the fit functions of app.js were only checked statically")
        return
    app_js = _read_web("app.js")
    names = ("tpl", "msgText", "errText", "warnText", "FIT_LABELS", "fitStateLabel", "tierFacts", "modelFitText",
             "confirmModelForPlay", "playToast", "launchGame", "startBridge")
    sources = [_js_source(app_js, name) for name in names]
    check(all(sources), "app.js has " + ", ".join(names), str([n for n, s in zip(names, sources) if not s]))
    script = "\n".join([
        "let FIT = null, ANSWER = false, LAUNCH = { ok: true };",
        "const seen = { confirms: 0, messages: [], errors: [], calls: [] };",
        "const window = { confirm: () => { seen.confirms += 1; return ANSWER; } };",
        "const t = (text) => text;",
        "const shortModelName = (name) => name;",
        "const API = { call: async (name) => {",
        "  seen.calls.push(name);",
        "  return name === 'model_fit' ? FIT : name === 'launch_game' ? LAUNCH : { ok: true };",
        "} };",
        "function toast(message, isError) { seen.messages.push(message); seen.errors.push(!!isError); }",
        "const refreshGames = async () => {};",
        "const refreshHome = () => {};",
        "const currentGame = () => 'mygame';",
        *sources,
        "function reset(fit, answer) {",
        "  FIT = fit; ANSWER = answer; LAUNCH = { ok: true };",
        "  seen.confirms = 0; seen.messages = []; seen.errors = []; seen.calls = [];",
        "}",
        "function snapshot() { return { confirms: seen.confirms, messages: seen.messages.slice(), errors: seen.errors.slice(), calls: seen.calls.slice() }; }",
        "(async () => {",
        "  const out = {};",
        "  const fitOf = (level) => ({ ok: true, level, model: 'mymodel', need_gb: 3.3, total_gb: 8 });",
        "  for (const answer of [false, true]) {",
        "    for (const level of ['fits', 'try', 'closed_only', 'no', 'unknown']) {",
        "      reset(fitOf(level), answer);",
        "      const result = await confirmModelForPlay();",
        "      const alone = { result, confirms: seen.confirms, toasts: seen.messages.length, text: modelFitText(FIT) };",
        "      reset(fitOf(level), answer); await launchGame('mygame'); const launch = snapshot();",
        "      reset(fitOf(level), answer); await startBridge(false); const bridge = snapshot();",
        "      out[level + ':' + answer] = { ...alone, launch, bridge };",
        "    }",
        "  }",
        "  reset(fitOf('try'), false); LAUNCH = { ok: true, warning: 'the shortcut was not made' };",
        "  await launchGame('mygame'); out.launchWarning = snapshot();",
        "  reset(fitOf('try'), false); LAUNCH = { ok: false, error: 'no exe' };",
        "  await launchGame('mygame'); out.launchFailed = snapshot();",
        "  reset(fitOf('no'), false); await startBridge(true); out.collect = snapshot();",
        "  reset(fitOf('fits'), true); await Promise.all([launchGame('mygame'), launchGame('mygame')]); out.double = snapshot();",
        "  reset(fitOf('fits'), true); await launchGame('mygame'); out.after = snapshot();",
        "  reset(fitOf('fits'), true); LAUNCH = { ok: false, error: 'no exe' };",
        "  await launchGame('mygame'); LAUNCH = { ok: true }; await launchGame('mygame'); out.afterError = snapshot();",
        "  FIT = { ok: false }; out.failed = await confirmModelForPlay();",
        "  out.facts = ['fits', 'try', 'closed_only', 'no', 'unknown', undefined].map((fit) => tierFacts({ vram_gb: 3.3, fit }));",
        "  console.log(JSON.stringify(out));",
        "})();",
    ])
    path = os.path.join(TMP, "fit_functions.js")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(script)
    proc = subprocess.run([node, path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        check(False, "the fit functions of app.js run under node", (proc.stderr or proc.stdout)[:300])
        return

    def row(level: str, answer: bool) -> dict:
        return out.get(f"{level}:{str(answer).lower()}", {})

    started = "Starting the game with the translation on…"
    live = "Live translation is on."

    def last(snap: dict) -> tuple[str, bool]:
        """The toast that is on screen when the action ends: the last one, since each replaces the one before."""
        messages, errors = snap.get("messages") or [], snap.get("errors") or []
        return (messages[-1] if messages else "", bool(errors[-1]) if errors else False)

    for answer in (False, True):
        for level in ("fits", "unknown"):
            check(row(level, answer).get("result") == "" and row(level, answer).get("confirms") == 0
                  and row(level, answer).get("toasts") == 0 and row(level, answer).get("text") == "",
                  f"{level}: no question, no warning, no text", str(row(level, answer)))
            launch, bridge = row(level, answer).get("launch") or {}, row(level, answer).get("bridge") or {}
            check(last(launch) == (started, False) and len(launch.get("messages") or []) == 1
                  and "launch_game" in (launch.get("calls") or []),
                  f"{level}: launchGame shows only its own toast", str(launch))
            check(last(bridge) == (live, False) and len(bridge.get("messages") or []) == 1,
                  f"{level}: startBridge shows only its own toast", str(bridge))
        warn = row("try", answer)
        check(warn.get("result") == warn.get("text") and warn.get("text") and warn.get("confirms") == 0
              and warn.get("toasts") == 0,
              "try: confirmModelForPlay asks nothing, blocks nothing, hands the warning back and toasts nothing",
              str(warn))
        for key, success, calls in (("launch", started, "launch_game"), ("bridge", live, "bridge_start")):
            snap = warn.get(key) or {}
            message, is_error = last(snap)
            check(calls in (snap.get("calls") or []) and snap.get("confirms") == 0,
                  f"try: {key} goes ahead without asking", str(snap))
            check(message.startswith(success) and warn.get("text") and warn.get("text") in message and is_error,
                  f"try: the warning is part of the LAST toast of {key} (nothing replaces it)", str(snap))
            check(len(snap.get("messages") or []) == 1, f"try: {key} shows one toast, success and warning together",
                  str(snap.get("messages")))
        for level in ("closed_only", "no"):
            blocked = row(level, answer)
            check(blocked.get("confirms") == 1 and blocked.get("result") == ("" if answer else None)
                  and blocked.get("text") and blocked.get("toasts") == 0,
                  f"{level}: asks 'Play anyway?' and obeys the answer ({answer})", str(blocked))
            for key, success, calls in (("launch", started, "launch_game"), ("bridge", live, "bridge_start")):
                snap = blocked.get(key) or {}
                if answer:
                    check(calls in (snap.get("calls") or []) and last(snap) == (success, False),
                          f"{level}: {key} goes ahead after 'yes', its own toast only", str(snap))
                else:
                    check(calls not in (snap.get("calls") or []) and not snap.get("messages") and snap.get("confirms") == 1,
                          f"{level}: {key} does nothing after 'no'", str(snap))
    check(len({row(level, False).get("text") for level in ("try", "closed_only", "no")}) == 3,
          "the three states that warn each have their own text")
    both = out.get("launchWarning") or {}
    message, is_error = last(both)
    check("the shortcut was not made" in message and (row("try", False).get("text") or "?") in message and is_error
          and len(both.get("messages") or []) == 1,
          "launchGame: its own warning and the fit warning are in the one last toast", str(both))
    check(last(out.get("launchFailed") or {}) == ("no exe", True), "launchGame: a failure shows its error",
          str(out.get("launchFailed")))
    collect = out.get("collect") or {}
    check(collect.get("confirms") == 0 and "model_fit" not in (collect.get("calls") or [])
          and last(collect) == ("Collecting texts; nothing is translated now.", False),
          "startBridge(collect only) never asks about the model", str(collect))
    check(out.get("failed") == "", "an unreadable answer never blocks the play")
    # B5: the second click while the first is working does nothing; the button works again afterwards
    double = out.get("double") or {}
    check((double.get("calls") or []).count("launch_game") == 1,
          "launchGame: two clicks in a row call launch_game once", str(double))
    check((out.get("after") or {}).get("calls", []).count("launch_game") == 1,
          "launchGame: a later click works once the first has finished", str(out.get("after")))
    check((out.get("afterError") or {}).get("calls", []).count("launch_game") == 2,
          "launchGame: after a failed start the button is free again", str(out.get("afterError")))
    facts = out.get("facts") or []
    check(len(facts) == 6 and facts[4] == facts[5] == "uses ~3.3 GB" and facts[0] != facts[1] != facts[2] != facts[3],
          "tierFacts: the size alone when the card is unknown, the fit state after it otherwise", str(facts))
    check(all(item.startswith("uses ~3.3 GB") for item in facts) and all(" · " in item for item in facts[:4]),
          "tierFacts: 'uses ~X GB · <state>'", str(facts))


def check_frontend_style_owner() -> None:
    """F1/F2/F3/F14: the style box belongs to one game; 0 is a real temperature; style saves without a model."""
    app_js = _read_web("app.js")
    table = _i18n_table()
    save = _js_source(app_js, "saveSettings")
    check("STATE.styleGame === currentGame()" in save and "data.style" in save and "data.slug" in save,
          "F1: saveSettings only sends style/slug while the box shows the current game")
    check("reloadGameStyle" in _js_source(app_js, "refreshGames"),
          "F1: refreshGames reloads the box when the current game changed")
    check("STATE.styleGame = r.style_game" in _js_source(app_js, "showGameStyle"),
          "F1: showGameStyle remembers the owner of the box")
    autofill = _js_source(app_js, "autofillStyle")
    check("const slug = currentGame()" in autofill and "slug !== currentGame()" in autofill,
          "F2: autofillStyle checks the game after the await", autofill[:200])
    check("suggest_style', slug)" in autofill, "F2: the style is generated for the game that asked")
    check("temperatureValue(" in save and "Number($('api-temp').value) || 0.2" not in save,
          "F3: saveSettings uses temperatureValue, not || 0.2")
    check("set_settings', partial" in save and "partial.style" in save and "pick a model to translate" in save,
          "F14: style and glossary are saved without a model")
    for key in ("style and glossary saved; pick a model to translate",
                "the style was written for {name}; nothing was saved"):
        row = table.get(key)
        check(row is not None and len(row) == 9 and all(isinstance(item, str) and item for item in row),
              f"i18n has nine translations of: {key[:60]}", str(None if row is None else len(row)))
        if row:
            holders = set(re.findall(r"\{(\w+)\}", key))
            check(all(set(re.findall(r"\{(\w+)\}", item)) == holders for item in row),
                  f"every translation keeps the placeholders of: {key[:60]}")

    node = shutil.which("node")
    if not node:
        print("  [SKIP] node is not installed: temperatureValue was only checked statically")
        return
    source = _js_source(app_js, "temperatureValue")
    check(bool(source), "app.js has temperatureValue")
    script = "\n".join([
        source,
        "const cases = ['0', '0.0', '0.7', '', '  ', 'abc', null, undefined, '2'];",
        "console.log(JSON.stringify(cases.map((value) => temperatureValue(value))));",
    ])
    path = os.path.join(TMP, "temperature_value.js")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(script)
    proc = subprocess.run([node, path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    try:
        values = json.loads(proc.stdout)
    except ValueError:
        check(False, "temperatureValue runs under node", (proc.stderr or proc.stdout)[:300])
        return
    check(values == [0, 0, 0.7, 0.2, 0.2, 0.2, 0.2, 0.2, 2],
          "F3: 0 stays 0, an empty/unknown value keeps 0.2", str(values))


def check_frontend_entries() -> None:
    """F4/F5/F6/F17: one page load at a time, working Stop, per-game progress, escaped ids."""
    app_js = _read_web("app.js")
    load = _js_source(app_js, "loadEntries")
    check("entriesInFlight" in load and "const seq = ++entriesSeq" in load
          and "seq !== entriesSeq" in load,
          "F4: loadEntries has an in-flight lock and a request token", load[:200])
    check("data-id=\"${esc(row.id)}\"" in load, "F17: data-id goes through esc()")
    check(".replace(/'/g, '&#39;')" in _js_source(app_js, "esc"),
          "F17: esc() escapes single quotes")
    state = _js_source(app_js, "stateRestyle")
    check("$('btn-restyle-stop').disabled = false" in state and "STATE.stopping" in state,
          "F5: the Stop button is enabled when a translation runs and when it ends")
    stop = _js_source(app_js, "stopTranslating")
    check("STATE.stopping = true" in stop, "F5: a stop in flight is remembered")
    pending = _js_source(app_js, "translatePending")
    check("startRestyleBar()" in pending and "pollRestyle(slug)" in pending,
          "F6: 'translate the queue now' follows the job")
    poll = _js_source(app_js, "pollRestyle")
    check("progress', slug" in poll and "slug !== currentGame()" in poll,
          "F6: the progress poll names its game and ignores other games")
    check("p.slug && p.slug !== currentGame()" in state, "F6: progress from another game is not shown")
    api_py = _gui_api_source()
    check('"slug": real_slug' in api_py, "F6: the backend records which game the translation belongs to")

    node = shutil.which("node")
    if not node:
        print("  [SKIP] node is not installed: loadEntries was only checked statically")
        return
    source = _js_source(app_js, "loadEntries")
    instrumented = source.replace(
        "body.insertAdjacentHTML('beforeend', r.rows.map",
        "seen.push(r.rows.length), body.insertAdjacentHTML('beforeend', r.rows.map",
    )
    script = "\n".join([
        "const calls = [];",
        "let release = [];",
        "const API = { call: (...args) => new Promise((resolve) => { calls.push(args); release.push(resolve); }) };",
        "const rows = { textContent: '', innerHTML: '', value: '', style: {}, classList: { toggle() {}, add() {}, remove() {} }, insertAdjacentHTML() {}, querySelectorAll() { return []; } };",
        "const dirtyRows = () => []; const saveDirtyRows = async () => true; const fitRow = () => {};",
        "const $ = () => rows;",
        "const document = { querySelector: () => rows };",
        "const STATE = { entries: { offset: 0, limit: 200, filter: 'all', query: '' } };",
        "const currentGame = () => 'mygame';",
        "const updateRestyleLabel = () => {};",
        "const t = (x) => x; const tpl = (x, v) => x; const formatCount = (x) => String(x);",
        "const esc = (x) => String(x); const EMPTY_TEXTS = { all: '', failed: '' };",
        "const requestAnimationFrame = () => {}; const fitAllRows = () => {}; const toast = () => {};",
        "const seen = [];",
        "let entriesSeq = 0; let entriesInFlight = 0;",
        instrumented,
        "(async () => {",
        "  const out = {};",
        "  const first = loadEntries(false);",
        "  const second = loadEntries(false);  // double click on 'load more'",
        "  out.callsAfterDoubleClick = calls.length;",
        "  release.shift()({ ok: true, total: 4, rows: [{ id: 'a', source: 's', target: '' }] });",
        "  await Promise.all([first, second]);",
        "  out.offsetAfterFirst = STATE.entries.offset;",
        "  const more = loadEntries(false);",
        "  const reset = loadEntries(true);     // filter changed while 'more' was in flight",
        "  out.callsForReset = calls.length;",
        "  release.shift()({ ok: true, total: 4, rows: [{ id: 'old', source: 's', target: '' }, { id: 'old2', source: 's', target: '' }] });",
        "  release.shift()({ ok: true, total: 1, rows: [{ id: 'new', source: 's', target: '' }] });",
        "  await Promise.all([more, reset]);",
        "  out.offsetAfterReset = STATE.entries.offset;",
        "  out.rendered = seen.slice();",
        "  console.log(JSON.stringify(out));",
        "})();",
    ])
    path = os.path.join(TMP, "load_entries.js")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(script)
    proc = subprocess.run([node, path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    try:
        out = json.loads(proc.stdout)
    except ValueError:
        check(False, "loadEntries runs under node", (proc.stderr or proc.stdout)[:300])
        return
    check(out.get("callsAfterDoubleClick") == 1, "F4: a double click calls the backend once", str(out))
    check(out.get("callsForReset") == 3, "F4: a new filter starts even with a page on the way", str(out))
    check(out.get("offsetAfterReset") == 1, "F4: the stale page is dropped, the new filter wins", str(out))
    check(out.get("rendered") == [1, 1], "F4: the stale 'more' page never reaches the table", str(out.get("rendered")))


def check_frontend_home() -> None:
    """F7/F10/F11/F12/F13/F20/D3/D4: model download, Ollama label, live overview, wizard, boot."""
    app_js = _read_web("app.js")
    table = _i18n_table()
    check("STATE.installedModels.has(modelKey(tr.model))" in _js_source(app_js, "translatorCheck"),
          "F7: the overview does not say 'ready' for a model that is not installed")
    # Easy mode 3.3: the check opens the AI setup, which selects the model of the settings and offers its download
    check("aiNotReadyActions()" in _js_source(app_js, "translatorCheck")
          and "return current ||" in _js_source(app_js, "aiSetupFirstChoice"),
          "F7: the overview check leads to a real download (the AI setup, with the model of the settings)")
    pick = _js_source(app_js, "pickModel")
    check("window.confirm" not in pick and "Download it now?" not in app_js,
          "easy mode 5.2: picking a model asks nothing (a missing one has its own download button)")
    check('data-download="${esc(tier.model)}"' in _js_source(app_js, "renderSuggestedModels")
          and "Download and use ({gb} GB)" in _js_source(app_js, "renderSuggestedModels"),
          "F7: the suggested row has a download button")
    ollama = _js_source(app_js, "renderOllamaState")
    check("stopBtn.textContent = t('Shutdown Ollama')" in ollama,
          "F10: the Ollama stop button gets its label back on every state")
    check("startPoll('home', refreshHome, 3000)" in _js_source(app_js, "init"),
          "F11: the overview refreshes from every tab")
    check("await refreshHome()" in _js_source(app_js, "openRetranslateWizard"),
          "F11: opening the wizard reads the game state now")
    rt_load = _js_source(app_js, "rtLoadTiers")
    check("rt.recommended = r.recommended_closed" in rt_load, "F12: the wizard keeps which tier is recommended")
    check("rtRenderTiers(rt.recommended)" in _js_source(app_js, "rtPickTier"),
          "F12: choosing a tier does not erase the other tiers' fit")
    check("ollama_pull_state" in rt_load and "pull.model === tier.model" in rt_load,
          "F12: reopening during a download finds the running pull")
    home = _js_source(app_js, "refreshHome")
    check("const slug = currentGame()" in home and "r.slug !== currentGame()" in home,
          "F13: the overview drops an answer from another game")
    check("API.call('opus_model_status', slug)" in _js_source(app_js, "refreshOpusModelStatus")
          and "askForGame(" in _js_source(app_js, "refreshOpusModelStatus")
          and "opus_download_model', currentGame()" in app_js,
          "F20: the Opus-MT status and download name the game")
    menu = _js_source(app_js, "renderGameMenu")
    for field in ("g.installed", "g.ue4ss", "g.mod_enabled", "g.total", "g.translated", "g.pending",
                  "g.engine", "g.name", "g.store_error", "g.current"):
        check(field in menu, f"F20: the game menu uses {field}")
    init = _js_source(app_js, "init")
    check("p.profile_slug" in init and "await useGame(openSlug, true)" in init,
          "D3: a game that is already open becomes the current profile at boot")
    on_tab = _js_source(app_js, "onTab")
    check("!currentGame()" in on_tab and "'Add a game first.'" in on_tab,
          "D4: the tools tab asks for a game instead of listing errors")
    for key in ("{model} is not downloaded yet",
                "The AI on your PC is set to this model, but it is not in Ollama yet.",
                "Downloading {model}… You can keep using the app.",
                "could not start the download",
                "Download this model into Ollama"):
        row = table.get(key)
        check(row is not None and len(row) == 9 and all(isinstance(item, str) and item for item in row),
              f"i18n has nine translations of: {key[:60]}", str(None if row is None else len(row)))
        if row:
            holders = set(re.findall(r"\{(\w+)\}", key))
            check(all(set(re.findall(r"\{(\w+)\}", item)) == holders for item in row),
                  f"every translation keeps the placeholders of: {key[:60]}")


def _run_node(name: str, lines: list[str]) -> dict | None:
    """Run a small JS harness under node; its last stdout line is JSON. None when node is not installed."""
    node = shutil.which("node")
    if not node:
        print(f"  [SKIP] node is not installed: {name} was not run")
        return None
    path = os.path.join(TMP, name + ".js")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    proc = subprocess.run([node, path], capture_output=True, text=True, encoding="utf-8", timeout=60)
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(False, f"{name} runs under node", (proc.stderr or proc.stdout)[:300])
        return None


def check_messages() -> None:
    """F9: what the Api says to the screen has a code; the screen translates by code, English is the fallback."""
    import ast  # noqa: PLC0415
    from uetl import messages  # noqa: PLC0415

    # the pieces
    text = messages.msg("path_missing", path="D:/x")
    check(text == "does not exist: D:/x" and text.code == "path_missing" and text.params == {"path": "D:/x"},
          "a Message is the English text and knows its code and parameters", str(text))
    coded = messages.with_codes({"ok": False, "error": text, "items": [
        {"label": messages.msg("check_game_exe"), "detail": "plain text"}]})
    check(coded["error"] == "does not exist: D:/x" and type(coded["error"]) is str
          and coded["error_code"] == "path_missing" and coded["error_params"] == {"path": "D:/x"},
          "with_codes adds error_code/error_params and hands over plain strings", str(coded))
    check(coded["items"][0]["label_code"] == "check_game_exe" and "detail_code" not in coded["items"][0],
          "...also for the labels of an installation check, and leaves a plain text alone")
    check(messages.with_codes({"ok": False, "error": "boom"}) == {"ok": False, "error": "boom"},
          "an error that is only text (an exception) is left as it is")

    # through the Api (the decorator is what adds the codes)
    api, _cfg_path = _mygame_api("f9")
    answer = api.use_game("nope")
    check(answer.get("ok") is False and answer.get("error") == "game not found"
          and answer.get("error_code") == "game_not_found", "an Api method answers with error_code", str(answer))
    answer = api.dispatch("use_game", ["nope"])
    check(answer.get("error_code") == "game_not_found", "...also through dispatch (the dev server)", str(answer))
    checks = api.check_install("mygame")
    labels = [item.get("label_code") for item in checks.get("items", [])]
    check("check_game_exe" in labels and "check_ue4ss_injected" in labels and "check_mods_folder" in labels,
          "the installation check labels carry codes", str(labels))

    # the catalog and the table of the screen say the same
    table = _i18n_table()
    bad = []
    for code, template in messages.MESSAGES.items():
        row = table.get("msg." + code)
        if not row or len(row) != 9 or not all(isinstance(item, str) and item for item in row):
            bad.append(code + " [no nine translations]")
            continue
        if row[0] != template:
            bad.append(code + " [english differs]")
        holders = set(re.findall(r"\{(\w+)\}", template))
        if any(set(re.findall(r"\{(\w+)\}", item)) != holders for item in row):
            bad.append(code + " [placeholders]")
    check(not bad, "every message code has nine translations in i18n.js, with this English", str(bad[:8]))
    stray = sorted(key for key in table if key.startswith("msg.") and key[4:] not in messages.MESSAGES)
    check(not stray, "i18n.js has no msg.* key without a code", str(stray[:8]))

    # the code that makes messages only uses codes of the catalog, and the catalog has no dead code
    used: set[str] = set()
    unknown: list[str] = []
    for folder in ("uetl", os.path.join("uetl", "gui"), os.path.join("uetl", "gui", "api")):
        for name in sorted(os.listdir(os.path.join(ROOT, folder))):
            if not name.endswith(".py") or name == "messages.py":
                continue
            with open(os.path.join(ROOT, folder, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "msg" and node.args
                        and isinstance(node.args[0], ast.Constant)):
                    used.add(node.args[0].value)
                    if node.args[0].value not in messages.MESSAGES:
                        unknown.append(f"{name}:{node.lineno} {node.args[0].value}")
    check(not unknown, "every msg('code') of the code is in the catalog", str(unknown[:6]))
    check(not (set(messages.MESSAGES) - used), "every code of the catalog is used somewhere",
          str(sorted(set(messages.MESSAGES) - used)[:8]))

    # the screen: no answer text shown raw, and the helpers do what they say
    app_js = _read_web("app.js")
    raw_uses = sorted(set(re.findall(r"(?:toast\(|esc\()(?:r|saved|probe)\.(?:error|warning)\b", app_js)))
    check(not raw_uses, "app.js shows an Api error/warning only through errText()/warnText()", str(raw_uses))
    helpers = "\n".join(_js_source(app_js, name) for name in ("msgText", "errText", "warnText"))
    out = _run_node("msg_text", [
        "const rows = { 'msg.game_not_found': 'jogo nao achado', 'msg.path_missing': 'nao existe: {path}' };",
        "const UETL_I18N = { has: (k) => k in rows };",
        "const window = { UETL_I18N };",
        "const tpl = (key, vars) => rows[key].replace(/\\{(\\w+)\\}/g, (_m, name) => vars[name]);",
        helpers,
        "process.stdout.write(JSON.stringify({",
        "  coded: errText({ error: 'game not found', error_code: 'game_not_found' }),",
        "  params: errText({ error: 'x', error_code: 'path_missing', error_params: { path: 'D:/x' } }),",
        "  unknown: errText({ error: 'English only', error_code: 'new_code_of_a_newer_python' }),",
        "  plain: errText({ error: 'boom' }),",
        "  none: errText({ ok: true }),",
        "  warn: warnText({ warning: 'w', warning_code: 'game_not_found' }),",
        "}) + '\\n');",
    ])
    if out is not None:
        check(out == {"coded": "jogo nao achado", "params": "nao existe: D:/x", "unknown": "English only",
                      "plain": "boom", "none": "", "warn": "jogo nao achado"},
              "errText()/warnText() translate by code and fall back to the English text", str(out))


def check_log_lines() -> None:
    """Fase 8: a log line carries its code to the screen (shown in the window's language); files stay English."""
    from uetl import messages  # noqa: PLC0415

    api, cfg_path = _mygame_api("f8log")
    api._log(messages.msg("log_bridge_started", mod_dir="D:/Game/Mods/uetl_translator"))
    api._log("a line of text from outside")
    api._log(messages.msg("unload_failed", model="m:1", error=ValueError("boom")), tag="[ollama]")
    status = api.status("mygame")
    entries = status.get("log_entries") or []
    coded = entries[-3] if len(entries) >= 3 else {}
    check(coded.get("code") == "log_bridge_started" and coded.get("params") == {"mod_dir": "D:/Game/Mods/uetl_translator"}
          and re.fullmatch(r"\d\d:\d\d:\d\d", coded.get("time", "")) is not None
          and coded.get("text") == "bridge started (translating) in D:/Game/Mods/uetl_translator",
          "a _log(msg(...)) reaches status()['log_entries'] with its code, params and time", str(entries[-3:]))
    check(entries[-2:-1] and entries[-2].get("code") == "" and entries[-2].get("text") == "a line of text from outside",
          "...and a plain line stays plain text", str(entries[-2:-1]))
    check(entries[-1:] and entries[-1].get("tag") == "[ollama]" and entries[-1].get("code") == "unload_failed"
          and entries[-1].get("params") == {"model": "m:1", "error": "boom"},
          "...a warning of the Api logged with a [tag] keeps its own code, and an exception param is its text",
          str(entries[-1:]))
    check(status.get("log", [])[-3].endswith(" bridge started (translating) in D:/Game/Mods/uetl_translator"),
          "status()['log'] keeps the plain lines (the --dev mode and older pages)", str(status.get("log", [])[-3:]))
    try:
        json.dumps(status)
        dumped = True
    except TypeError as exc:
        dumped = str(exc)
    check(dumped is True, "status() with an exception param still goes through json.dumps", str(dumped))
    warned = messages.with_codes({"ok": True, "warning": messages.msg("recent_use_not_saved", error=OSError("disk"))})
    check(warned.get("warning_params") == {"error": "disk"}, "an answer with an exception param is JSON-safe too",
          str(warned))
    with open(os.path.join(os.path.dirname(cfg_path), "uetl-ui.log"), encoding="utf-8") as fh:
        file_text = fh.read()
    check("bridge started (translating) in D:/Game/Mods/uetl_translator" in file_text
          and "[ollama] could not unload 'm:1': boom" in file_text,
          "uetl-ui.log gets the English text", file_text[-300:])

    # the play process writes English text only: status() reads its lines back into codes
    play_log = os.path.join(os.path.dirname(cfg_path), "uetl-play.log")
    with open(play_log, "w", encoding="utf-8") as fh:
        fh.write("\n===== 2026-11-28 10:00:00 =====\n[bridge] +12 translated in 3.4s\nTraceback (most recent call last):\n")
    with patch.object(api, "_external_bridges", lambda: {"mygame": {"mode": "translating", "log": play_log}}):
        status = api.status("mygame")
    tail = status.get("log_entries") or []
    check([e.get("code") for e in tail[-5:]] == ["", "log_play_header", "", "log_bridge_translated", ""]
          and tail[-2].get("params") == {"count": "12", "seconds": "3.4"}
          and tail[-1].get("text") == "Traceback (most recent call last):",
          "the play log is read back: its log lines get their code, the rest stays text",
          json.dumps(tail[-5:], ensure_ascii=False))

    # the installer: each line keeps its code; a stray print and what stopped it are plain lines
    from uetl import installer  # noqa: PLC0415

    def failing_step():
        installer.log(messages.msg("log_install_game", path="D:/Game (EU)/Game.exe"))
        print("a print of a library")
        raise RuntimeError("offline")

    def refused_step():
        installer.log(messages.msg("log_install_game_open"))
        return 2

    answer = api._run_installer(failing_step)
    got = answer.get("log_entries") or []
    check([(e.get("code"), e.get("tag"), e.get("text")) for e in got] == [
        ("log_install_game", "", "[i] game: D:/Game (EU)/Game.exe"), ("", "", "a print of a library"),
        ("", "[error]", "[error] offline")],
        "an install answer has log_entries: the installer's lines with their code, then the plain ones in order",
        json.dumps(got, ensure_ascii=False))
    check(answer.get("log") == "[i] game: D:/Game (EU)/Game.exe\na print of a library\n[error] offline\n"
          and answer.get("error") == "[error] offline",
          "...and keeps its English text and the [error] line that says why", str(answer))
    entries = api.status("mygame").get("log_entries") or []
    check([e.get("code") for e in entries[-3:]] == ["log_install_game", "", ""],
          "...the same lines reach the Overview log", json.dumps(entries[-3:], ensure_ascii=False))
    answer = messages.with_codes(api._run_installer(refused_step))
    check(answer.get("error_code") == "log_install_game_open"
          and answer.get("error") == "[error] the game is open: close it before installing UE4SS",
          "an install the installer refused answers with the code of its [error] line", str(answer))
    print("text after the capture")  # the capture gave stdout back

    # the answer of Add game (install_game) carries the entries too
    from uetl.gui import api as api_mod  # noqa: PLC0415
    game_exe =make_game(os.path.join(TMP, "f8install"), "HollowTale", "HollowTale-Win64-Shipping.exe")

    def fake_install(exe, *_args, **_kwargs):
        installer.log(messages.msg("log_install_game", path=exe))
        return 0

    with patch.object(api_mod, "list_processes", return_value=[]),             patch.object(api_mod.installer, "install", side_effect=fake_install),             patch.object(api, "ollama_status", return_value={"ok": True, "running": False}):
        added = api.install_game(game_exe, "f8install")
    check(added.get("ok") is True and [e.get("code") for e in added.get("log_entries") or []] == ["log_install_game"],
          "install_game answers with log_entries (the Add game box)", str(added))
    check(installer._output is None, "the installer prints again after a capture")

    # 8.3: the templates the screen fills and the log files are read back with
    import string  # noqa: PLC0415
    fancy = sorted(code for code, template in messages.MESSAGES.items()
                   if any(spec or conv or (name is not None and not name.isidentifier())
                          for _lit, name, spec, conv in string.Formatter().parse(template)))
    check(not fancy, "every template uses plain {name} only (the screen's tpl() does no formatting)", str(fancy[:8]))
    table = _i18n_table()
    lead = re.compile(r"\s*(\[[\w-]+\])?")
    tags = sorted(code for code, template in messages.MESSAGES.items() if code.startswith("log_")
                  and any(lead.match(item).group(1) != lead.match(template).group(1)
                          for item in table.get("msg." + code, [])))
    check(not tags, "every translation of a log line keeps its leading [tag]", str(tags[:8]))
    # A path with spaces and parentheses (Windows allows no colon but the drive's); an error with colons and
    # parentheses; numbers for the numbers. The names
    # of one word in real use (a backend, a model, a file name) stay one word: "{backend}/{model}" has no other reading.
    awkward = {"error": "[Errno 2] No such file or directory: 'D:\\x (1).json'", "backend": "ollama",
               "translator": "ollama", "model": "hf.co/user/model:Q4_K_M", "name": "translations.json"}
    lost = []
    for code, template in messages.MESSAGES.items():
        if not code.startswith("log_"):
            continue
        names = {name for _lit, name, _spec, _conv in string.Formatter().parse(template) if name}
        params = {name: "3.4" if name in messages._NUMBERS and name in ("seconds", "load", "size")
                  else "12" if name in messages._NUMBERS
                  else awkward.get(name, f"D:\\Games\\My Game (EU)\\{name}-1.json") for name in names}
        line = str(messages.msg(code, **params))
        back = messages.parse_log(line)
        if back.get("code") != code or back.get("params") != params:
            lost.append(f"{code} -> {back.get('code')}")
    check(not lost, "every log line read back from a file gives its code and parameters again", str(lost[:8]))
    check(messages.parse_log("[bridge] something an older uetl wrote").get("code") == "",
          "...and a line of no template stays plain text")

    # no new log line with fixed English: they go through msg("log_...")
    import ast  # noqa: PLC0415
    loggers = {"log", "_log", "add_log", "logger", "say"}
    allowed = ("[dry-run]",)  # the CLI's dry runs: the window never runs one
    # what the play process prints goes to uetl-play.log, which the Overview shows (image_translate.main
    # and the other commands of the terminal are not the play process)
    play_modules = {"bridge.py", "image_worker.py", "ai.py", "google_web.py", "opus_mt.py", "translator_base.py",
                    "play_state.py", "profiles.py", "ocr.py", "image_pipeline.py", "single_instance.py",
                    "game_window.py"}
    fixed = []
    for folder in ("uetl", os.path.join("uetl", "gui"), os.path.join("uetl", "gui", "api")):
        for name in sorted(os.listdir(os.path.join(ROOT, folder))):
            if not name.endswith(".py") or name == "messages.py":
                continue
            with open(os.path.join(ROOT, folder, name), encoding="utf-8") as fh:
                tree = ast.parse(fh.read())
            play = {id(node) for fn in ast.walk(tree) if isinstance(fn, ast.FunctionDef)
                    and (fn.name in ("cmd_play", "wait_for_game") or (folder == "uetl" and name in play_modules))
                    for node in ast.walk(fn)}
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call) or not node.args:
                    continue
                func = node.func
                called = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                arg = node.args[0]
                start = (arg.value if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                         else arg.values[0].value if isinstance(arg, ast.JoinedStr) and arg.values
                         and isinstance(arg.values[0], ast.Constant) else None)
                text = start is not None or isinstance(arg, ast.JoinedStr) or (
                    isinstance(arg, ast.BinOp) and isinstance(arg.op, (ast.Add, ast.Mod)))
                where = f"{name}:{node.lineno}"
                if (called in loggers or (called == "print" and id(node) in play)) and text \
                        and start != "" and not (start or "").startswith(allowed):
                    fixed.append(where)
                if called == "append" and isinstance(getattr(func, "value", None), ast.Attribute) \
                        and func.value.attr == "log" and name != "images.py":
                    fixed.append(where + " .log.append")
    check(not fixed, "no log line is fixed English text (msg('log_...') instead)", str(fixed[:8]))


def check_frontend_structure() -> None:
    """5.5: the page is a script per area (classic scripts, in order), and the shared pieces exist once."""
    web = os.path.join(ROOT, "uetl", "gui", "web")
    index = _read_web("index.html")
    scripts = re.findall(r'<script src="([^"]+)"></script>', index)
    check(not os.path.exists(os.path.join(web, "app.js")), "app.js is gone: the page loads a script per area")
    check(scripts[:2] == ["i18n.js", "flags.js"] and scripts[2] == "js/core/api.js" and scripts[-1] == "js/boot.js",
          "the scripts load core first and boot last", str(scripts))
    missing = [name for name in scripts if not os.path.isfile(os.path.join(web, *name.split("/")))]
    check(not missing and len(scripts) >= 19, "every script of index.html exists", str(missing))
    on_disk = sorted(
        os.path.relpath(os.path.join(folder, name), web).replace(os.sep, "/")
        for folder, _dirs, names in os.walk(os.path.join(web, "js")) for name in names if name.endswith(".js"))
    check(on_disk == sorted(name for name in scripts if name.startswith("js/")),
          "no script of js/ is left out of index.html", str(set(on_disk) ^ set(name for name in scripts if name.startswith("js/"))))

    app_js = _read_web("app.js")
    check(app_js.count("const TIER_NAMES") == 1 and "SUGGEST_WEIGHT" not in app_js and "RT_TIER_NAMES" not in app_js,
          "the names of the model tiers are written once")
    timers = []
    for name in scripts:
        if not name.startswith("js/"):
            continue
        with open(os.path.join(web, *name.split("/")), encoding="utf-8") as fh:
            for number, line in enumerate(fh, 1):
                if "setInterval(" in line and name != "js/core/util.js":
                    timers.append(f"{name}:{number}")
    # the elapsed-seconds tickers of a running action are not pollers; only they may keep a setInterval
    check(all(t.startswith(("js/tabs/texts-wizard.js", "js/tabs/texts.js")) for t in timers),
          "the repeating reads start through startPoll(); only the seconds counters of an action use setInterval",
          str(timers))

    node = shutil.which("node")
    if not node:
        print("  [SKIP] node is not installed: the scripts were only checked statically")
        return
    proc = subprocess.run([node, os.path.join(ROOT, "tests", "web_load.js"), web], capture_output=True, text=True,
                          encoding="utf-8", timeout=60)
    try:
        loaded = json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        check(False, "the scripts load under node", (proc.stderr or proc.stdout)[:300])
        return
    check(not loaded["failures"], "the scripts load in the order of index.html without an error", str(loaded["failures"]))
    check(not loaded["dup"], "no top-level name is declared in two scripts", str(loaded["dup"]))
    check(loaded["pywebviewready"] == 1, "boot.js waits for pywebviewready once")

    sources = "\n".join(_js_source(app_js, name) for name in ("startPoll", "stopPoll"))
    out = _run_node("start_poll", [
        "const STATE = { tab: 'home' }; const ticks = []; const cleared = [];",
        "let nextId = 0; const timers = {};",
        "const setInterval = (fn, ms) => { timers[++nextId] = fn; return nextId; };",
        "const clearInterval = (id) => { cleared.push(id); delete timers[id]; };",
        "const pollers = {};",
        sources,
        "(async () => {",
        "  let release; let calls = 0;",
        "  startPoll('slow', () => { calls += 1; return new Promise((resolve) => { release = resolve; }); }, 1000);",
        "  const tick = timers[1]; tick(); tick(); tick();  // a read still on the way skips the next ticks",
        "  const duringRead = calls; release(); await new Promise((r) => setImmediate(r)); tick();",
        "  const afterRead = calls;",
        "  startPoll('tabbed', () => { ticks.push('tabbed'); }, 1000, 'images');",
        "  timers[2](); STATE.tab = 'images'; timers[2]();  // a poll of a tab only runs while that tab is open",
        "  startPoll('slow', () => {}, 1000);  // starting a name again replaces the old timer",
        "  stopPoll('tabbed');",
        "  process.stdout.write(JSON.stringify({ duringRead, afterRead, ticks, cleared, left: Object.keys(pollers) }) + '\\n');",
        "})();",
    ])
    if out is not None:
        check(out["duringRead"] == 1 and out["afterRead"] == 2, "a poll never overlaps itself", str(out))
        check(out["ticks"] == ["tabbed"], "a poll tied to a tab runs only while that tab is open", str(out))
        check(out["cleared"] == [1, 2] and out["left"] == ["slow"],
              "starting a name again or stopping it clears the old timer", str(out))


def check_frontend_failed_calls() -> None:
    """F18 review: a failed call comes back as {ok:false}; callers must not read it as a success."""
    app_js = _read_web("app.js")
    api_source = _js_source(app_js, "API")
    out = _run_node("api_call", [
        "const console = { error() {} };",
        "let mode = 'ready';",
        "const ensureBridge = async () => mode;",
        "const devToken = () => 't';",
        "const window = { pywebview: { api: { boom: async () => { throw new Error('python died'); }, fine: async () => ({ ok: true, n: 1 }) } } };",
        api_source,
        "(async () => {",
        "  const out = {};",
        "  out.fine = await API.call('fine');",
        "  out.boom = await API.call('boom');",
        "  mode = 'missing';",
        "  out.missing = await API.call('nothing');",
        "  console.log = console.log; process.stdout.write(JSON.stringify(out) + '\\n');",
        "})();",
    ])
    if out is not None:
        check(out["fine"] == {"ok": True, "n": 1}, "F18: a call that works is returned as it is", str(out))
        check(out["boom"] == {"ok": False, "error": "python died"},
              "F18: an exception of the call becomes {ok:false, error}, not a rejected promise", str(out))
        check(out["missing"]["ok"] is False and "does not expose" in out["missing"]["error"],
              "F18: a method this build does not expose is an {ok:false} answer too", str(out))

    poll = _js_source(app_js, "rtPollPull")
    out = _run_node("rt_poll_pull", [
        "const toasts = []; const timers = []; let loaded = 0;",
        "const STATE = { rt: { pullTimer: null, pulling: true } };",
        "const el = { style: {}, textContent: '', classList: { add() {}, remove() {} } };",
        "const $ = () => el;",
        "const answers = [{ ok: false, error: 'the app did not answer' }, { ok: true, running: false, status: 'success' }];",
        "const API = { call: async () => answers.shift() };",
        "const setTimeout = (fn) => { timers.push(fn); return timers.length; }; const clearTimeout = () => {};",
        "const t = (x) => x; const formatMb = (x) => String(x); const toast = (m, bad) => toasts.push(m);",
        "const rtLoadTiers = async () => { loaded += 1; }; const refreshModels = async () => {};",
        poll,
        "(async () => {",
        "  rtPollPull();",
        "  await timers.shift()();",
        "  const afterFailure = { toasts: toasts.slice(), rescheduled: timers.length, pulling: STATE.rt.pulling };",
        "  const next = timers.shift(); if (next) await next();",
        "  process.stdout.write(JSON.stringify({ afterFailure, toasts, loaded, pulling: STATE.rt.pulling }) + '\\n');",
        "})();",
    ])
    if out is not None:
        check(out["afterFailure"] == {"toasts": [], "rescheduled": 1, "pulling": True},
              "a failed read of the download state does not say 'Model downloaded' and is tried again",
              str(out))
        check(out["toasts"] == ["Model downloaded."] and out["loaded"] == 1 and out["pulling"] is False,
              "when the download really ends, it says so once", str(out))

    lang = re.search(r"document\.addEventListener\('uetl:language'.*?\n\}\);", app_js, re.S)
    check(lang is not None and "loadEntries(true)" in lang.group(0)
          and "saveDirtyRows()" in _js_source(app_js, "loadEntries")
          and "textarea.dirty" in _js_source(app_js, "dirtyRows"),
          "changing the language does not wipe a translation that was typed and not saved yet (W1: saved first)")


def check_paths_single_source() -> None:
    """5.3 / B13: one rule for the game folders, and the same toggle from the screen and the CLI."""
    from types import SimpleNamespace  # noqa: PLC0415

    from uetl import cli, installer, profiles  # noqa: PLC0415

    api, cfg_path = _mygame_api("singlepath")
    cfg = config.load(cfg_path)
    exe = cfg["games"]["mygame"]["game_exe"]
    base = os.path.dirname(exe)
    resolved = profiles.game("mygame", cfg["games"]["mygame"])

    # a ue4ss\ folder WITHOUT the .ini is not a UE4SS install: everything must look next to the .exe
    bare = os.path.join(base, "ue4ss")
    os.makedirs(os.path.join(bare, "Mods", "uetl_translator", "scripts"), exist_ok=True)
    with open(os.path.join(bare, "Mods", "uetl_translator", "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- mod\n")
    check(resolved.ue4ss_dir == base and api._mod_dir("mygame") == os.path.join(base, "Mods", "uetl_translator"),
          "a bare ue4ss folder is not the working directory",
          f"{resolved.ue4ss_dir} / {api._mod_dir('mygame')}")
    check(api.detect(exe).get("mod_installed") is False,
          "detect does not see the mod inside a ue4ss folder without the ini (B13)",
          str(api.detect(exe).get("mod_installed")))
    by_slug = {row["slug"]: row for row in api.list_games().get("games", [])}
    check(by_slug["mygame"]["installed"] is False,
          "and neither does the game list", str(by_slug["mygame"]["installed"]))
    shutil.move(os.path.join(bare, "Mods", "uetl_translator"), os.path.join(base, "Mods", "uetl_translator"))
    by_slug = {row["slug"]: row for row in api.list_games().get("games", [])}
    check(api.detect(exe).get("mod_installed") is True and by_slug["mygame"]["installed"],
          "the mod where the installer puts it is seen by detect and by the list",
          str(api.detect(exe).get("mod_installed")))
    check(api.home_state("mygame")["install"]["mod"], "and by the overview panel")

    # with the ini, ue4ss\ is the working directory for everybody
    with open(os.path.join(bare, "UE4SS-settings.ini"), "w", encoding="utf-8") as fh:
        fh.write("[General]\n")
    inside = os.path.join(bare, "Mods", "uetl_translator", "scripts")
    os.makedirs(inside, exist_ok=True)
    with open(os.path.join(inside, "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- mod\n")
    moved = profiles.game("mygame", cfg["games"]["mygame"])
    check(moved.ue4ss_dir == bare and api._mod_dir("mygame") == profiles.mod_dir_in(bare)
          and installer.working_dir(base) == bare,
          "with the ini the ue4ss folder is the working directory", moved.ue4ss_dir)
    check(moved.mod_installed() and api.check_install("mygame")["work_dir"] == bare,
          "the diagnostics check the same folder", str(api.check_install("mygame")["work_dir"]))
    with open(os.path.join(bare, "UE4SS.log"), "w", encoding="utf-8") as fh:
        fh.write("[ue4ss] log\n")
    with open(os.path.join(bare, "Mods", "uetl_translator", "uetl.log"), "w", encoding="utf-8") as fh:
        fh.write("[mod] log\n")
    tail_ue4ss, tail_mod = api.tail("mygame", "ue4ss"), api.tail("mygame", "mod")
    check(tail_ue4ss.get("path") == os.path.join(bare, "UE4SS.log") and tail_ue4ss["ok"],
          "the log viewer reads UE4SS.log from the same folder", str(tail_ue4ss.get("path")))
    check(tail_mod.get("path") == os.path.join(bare, "Mods", "uetl_translator", "uetl.log") and tail_mod["ok"],
          "and uetl.log from the mod folder", str(tail_mod.get("path")))

    # the toggle: the screen and the CLI call the same function
    with open(os.path.join(base, "dwmapi.dll"), "wb") as fh:
        fh.write(b"\0")
    r = api.toggle("ue4ss", "off")
    check(r["ok"] and r["active"] is False and os.path.isfile(os.path.join(base, "dwmapi.dll.uetl-off")),
          "the screen turns UE4SS off by renaming the dll", str(r))
    with contextlib.redirect_stdout(io.StringIO()):
        code = cli.cmd_ue4ss(SimpleNamespace(game=None, state="on"), config.load(cfg_path))
    check(code == 0 and os.path.isfile(os.path.join(base, "dwmapi.dll"))
          and not os.path.exists(os.path.join(base, "dwmapi.dll.uetl-off")),
          "the CLI turns it back on (same function)", str(code))
    with contextlib.redirect_stdout(io.StringIO()):
        cli.cmd_ue4ss(SimpleNamespace(game=None, state="status"), config.load(cfg_path))

    mods_txt = os.path.join(bare, "Mods", "mods.txt")
    with open(mods_txt, "w", encoding="utf-8") as fh:
        fh.write("other_mod : 1\nuetl_translator : 1\n")
    r = api.toggle("mod", "off")
    with open(mods_txt, encoding="utf-8") as fh:
        listed = fh.read()
    check(r["ok"] and r["active"] is False and "uetl_translator : 0" in listed and "other_mod : 1" in listed,
          "the screen turns the mod off in mods.txt and leaves the other mods alone", listed)
    check(not os.path.exists(os.path.join(bare, "Mods", "uetl_translator", "enabled.txt")),
          "and removes enabled.txt")
    with contextlib.redirect_stdout(io.StringIO()):
        code = cli.cmd_mod(SimpleNamespace(game=None, state="on"), config.load(cfg_path))
    check(code == 0 and installer.mod_enabled(moved.ue4ss_dir) is True
          and os.path.isfile(os.path.join(bare, "Mods", "uetl_translator", "enabled.txt")),
          "the CLI turns the mod back on (same function)", str(code))
    with contextlib.redirect_stdout(io.StringIO()):
        cli.cmd_mod(SimpleNamespace(game=None, state="off"), config.load(cfg_path))
    check(installer.mod_enabled(moved.ue4ss_dir) is False, "and off again")


def check_frontend_i18n() -> None:
    """F8: every text of app.js goes through t()/tpl() and has nine translations."""
    app_js = _read_web("app.js")
    table = _i18n_table()
    keys = set()
    for match in re.finditer(r"\b(?:t|tpl)\(\s*'((?:[^'\\]|\\.)*)'", app_js):
        keys.add(match.group(1).replace("\\'", "'").replace('\\"', '"'))
    check(len(keys) >= 180, "app.js passes its texts through t()/tpl()", str(len(keys)))
    missing = sorted(key for key in keys if key not in table)
    check(not missing, "every text passed to t()/tpl() has an i18n key", str(missing[:12]))
    bad = []
    for key in sorted(keys):
        row = table.get(key)
        if not row or len(row) != 9 or not all(isinstance(item, str) and item for item in row):
            bad.append(key)
            continue
        holders = set(re.findall(r"\{(\w+)\}", key))
        if any(set(re.findall(r"\{(\w+)\}", item)) != holders for item in row):
            bad.append(f"{key} [placeholders]")
    check(not bad, "every key app.js uses has nine translations with the same placeholders", str(bad[:12]))
    leftovers = sorted(
        key for key in table
        if key.count(" ") >= 2 and re.search(r"[a-z]{2,}", key)
        and any(
            f"{sink}'{key}'" in app_js
            for sink in ("toast(", "toast(r.error || ", "confirm(", "textContent = ",
                         "textContent = r.error || ", ".title = ", "placeholder = ", "|| ")
        )
    )
    check(not leftovers, "no message of the i18n table is left as a plain literal", str(leftovers[:8]))
    # Q4 (W12, W17). Every key once: a second copy silently wins over the first.
    keys_in_order = []
    for line in _read_web("i18n.js").splitlines():
        found = re.match(r'\s*"((?:[^"\\]|\\.)*)": \[', line)
        if found:
            keys_in_order.append(json.loads('"' + found.group(1) + '"'))
    seen: set[str] = set()
    repeated = sorted({key for key in keys_in_order if key in seen or seen.add(key)})
    check(not repeated, "no i18n key is written twice", str(repeated))
    # Every data-i18n* of index.html has its key (the HTML holds &#39; and &#10; for ' and a line break).
    index = _read_web("index.html")
    html_keys = {html.unescape(value)
                 for value in re.findall(r'data-i18n(?:-title|-ph|-html|-aria)?="([^"]*)"', index)}
    check(not sorted(key for key in html_keys if key not in table),
          "every data-i18n, -title, -ph, -html and -aria of index.html has a key",
          str(sorted(key for key in html_keys if key not in table)[:8]))
    # A key nobody reads is dead weight in nine languages. A use is a whole string: a literal of the
    # page scripts (tables like EMPTY_TEXTS count) or a data-i18n* value; a piece of a longer text is not.
    literals = {text.replace("\\'", "'") for text in re.findall(r"'((?:[^'\\\n]|\\.)*)'", app_js)}
    literals |= set(re.findall(r'"((?:[^"\\\n]|\\.)*)"', app_js))
    literals |= set(re.findall(r"`((?:[^`\\]|\\.)*)`", app_js))
    unused = sorted(
        key for key in table
        if not key.startswith("msg.")  # the messages of the Api are read by code (check_messages)
        and key not in html_keys and key not in literals
    )
    check(not unused, "every i18n key is used by app.js or index.html (the whole string)", str(unused[:8]))


def check_gguf_download() -> None:
    """B3: the GGUF download checks the size, resumes from the .part and drops a stale .gguf."""
    import hashlib  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415
    from uetl import model_catalog  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _cfg_path = _mygame_api("gguf")
    origin = "http://127.0.0.1:11434"
    with config.edit(api.config_path) as cfg:
        cfg["api"]["url"] = origin + "/api/generate"
    models = os.path.join(TMP, "gguf", "models")
    folder = os.path.join(models, "downloads")
    target = os.path.join(folder, "m.gguf")
    part = target + ".part"
    full = bytes(range(256)) * 4
    digest = hashlib.sha256(full).hexdigest()
    spec = {"repo": "owner/repo", "file": "m.gguf"}
    hf_url = "https://huggingface.co/owner/repo/resolve/main/m.gguf"

    server = {}
    seen: list[tuple[str, str, str | None]] = []
    created: list[dict] = []
    responses: list = []

    class FakeResp:
        def __init__(self, body: bytes, status: int, headers: dict, cut: int | None = None, reset: bool = False):
            self._body = body
            self.status = status
            self.headers = headers
            self._cut = len(body) if cut is None else min(cut, len(body))
            self._reset = reset
            self._pos = 0
            self.reads = 0
            self.closed = False

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.closed = True
            return False

        def read(self, amount=-1):
            self.reads += 1
            end = self._cut if amount is None or amount < 0 else min(self._pos + amount, self._cut)
            chunk = self._body[self._pos:end]
            self._pos = end
            if not chunk and self._reset and self._cut < len(self._body):
                raise ConnectionResetError("connection reset by peer")
            return chunk

    def fake_urlopen(req, timeout=None):
        method, url, wanted = req.get_method(), req.full_url, req.headers.get("Range")
        seen.append((method, url, wanted))
        if url == hf_url and method == "GET":
            if server["offline"]:
                raise urllib.error.URLError("refused")
            start = 0
            if wanted and server["ranges"]:
                start = int(wanted.split("=")[1].rstrip("-"))
                if start >= len(full):
                    raise urllib.error.HTTPError(url, 416, "Range Not Satisfiable", {}, None)
            body = full[start:]
            headers = {}
            if server["length"]:  # True: the length of the body; a number: what a misleading server says
                headers["Content-Length"] = str(len(body) if server["length"] is True else server["length"])
            if start and server["content_range"]:
                headers["Content-Range"] = f"bytes {start}-{len(full) - 1}/{len(full)}"
            resp = FakeResp(body, 206 if start else 200, headers, server["cut"], server["reset"])
            responses.append(resp)
            return resp
        if method == "GET" and url == origin + "/api/version":
            return FakeResp(json.dumps({"version": "0.9.9"}).encode("utf-8"), 200, {})  # AP13: asked first
        if method == "HEAD" and url.startswith(origin + "/api/blobs/"):
            return FakeResp(b"", 200, {})  # the blob is already in Ollama: nothing to upload
        if method == "POST" and url == origin + "/api/create":
            created.append(json.loads(req.data.decode("utf-8")))
            return FakeResp(json.dumps({"status": "success"}).encode("utf-8"), 200, {})
        raise AssertionError(f"unexpected request {method} {url}")

    def reset(**state) -> None:
        server.clear()
        server.update(cut=None, reset=False, ranges=True, content_range=True, length=True, offline=False)
        server.update(state)
        seen.clear()
        created.clear()
        responses.clear()
        os.makedirs(folder, exist_ok=True)
        for path in (target, part):
            if os.path.exists(path):
                os.remove(path)

    def size(path: str) -> int:
        return os.path.getsize(path) if os.path.exists(path) else -1

    def write(path: str, data: bytes) -> None:
        with open(path, "wb") as fh:
            fh.write(data)

    def run() -> str:
        try:
            api._install_gguf("m:1", spec, lambda **_fields: None)
            return ""
        except Exception as exc:  # noqa: BLE001
            return f"{type(exc).__name__}: {exc}"

    def hf_requests() -> list[tuple[str, str, str | None]]:
        return [item for item in seen if item[1] == hf_url]

    def registered() -> str:
        return str(((created[0].get("files") or {}).get("m.gguf")) if created else "")

    def logs() -> str:
        return " | ".join(api._logs)

    with patch.dict(os.environ, {"UETL_MODELS": models}), \
            patch.object(api_mod.urllib.request, "urlopen", fake_urlopen):
        # a connection that drops early: error, the .part is kept, nothing is registered
        reset(cut=400)
        err = run()
        check(err.startswith("RuntimeError") and "download incomplete: got 400 of 1024 bytes" in err
              and len(err) < 160,
              "a cut download raises 'download incomplete' (under 160 chars)", err)
        check(size(part) == 400 and size(target) == -1, ".part keeps the 400 bytes and no .gguf appears",
              f"part={size(part)} gguf={size(target)}")
        check(not any("/api/blobs/" in url or "/api/create" in url for _m, url, _r in seen),
              "a truncated file is never sent to Ollama", str(seen))

        # the next try resumes with Range and joins the bytes
        server["cut"] = None
        seen.clear()
        err = run()
        got = hf_requests()
        check(not err and len(got) == 1 and got[0][2] == "bytes=400-",
              "the next try resumes with Range: bytes=400-", f"{err} {got}")
        check(registered() == "sha256:" + digest, "the resumed file is whole (.part + the new bytes)",
              f"{registered()} {err}")
        check(created and created[0].get("files") == {"m.gguf": "sha256:" + digest}
              and size(part) == -1 and size(target) == -1,
              "registered in Ollama and cleaned up afterwards", str(created))

        # a 206 that only has Content-Length (no Content-Range): the total is the .part plus the length
        reset(content_range=False)
        write(part, full[:400])
        err = run()
        check(not err and registered() == "sha256:" + digest,
              "a 206 with only Content-Length still completes (have + length)", f"{err} {registered()}")
        reset(content_range=False, cut=300)
        write(part, full[:400])
        err = run()
        check(err.startswith("RuntimeError") and "got 700 of 1024 bytes" in err and size(part) == 700,
              "a resume that is cut again is also an error and keeps the longer .part", f"{err} {size(part)}")

        # a 206 with a Content-Range: the total is the number after the slash, whatever Content-Length says
        # (a server may send the WHOLE size there). Without that branch the total would be 400 + 1024.
        reset(length=len(full))
        write(part, full[:400])
        err = run()
        got = hf_requests()
        check(not err and [r for _m, _u, r in got] == ["bytes=400-"] and registered() == "sha256:" + digest,
              "a 206 with Content-Range and a misleading Content-Length: the total is Content-Range's",
              f"{err} {got} {registered()}")
        reset(length=False, cut=300)  # only Content-Range: the total is still known, so a short body is an error
        write(part, full[:400])
        err = run()
        check(err.startswith("RuntimeError") and "got 700 of 1024 bytes" in err and size(part) == 700 and not created,
              "a 206 with only a Content-Range: a cut resume is an error and keeps the .part",
              f"{err} {size(part)} {created}")
        # cut, then resumed: the second resume joins the .part and the total still comes from Content-Range
        reset(length=len(full), cut=300)
        write(part, full[:400])
        err = run()
        check(err.startswith("RuntimeError") and "got 700 of 1024 bytes" in err and size(part) == 700,
              "cut again with a misleading Content-Length: the total is still 1024", f"{err} {size(part)}")
        server.update(cut=None)
        seen.clear()
        err = run()
        got = hf_requests()
        check(not err and [r for _m, _u, r in got] == ["bytes=700-"] and registered() == "sha256:" + digest
              and size(part) == -1,
              "the next try resumes from the 700 bytes and ends with the whole file", f"{err} {got} {size(part)}")

        # an existing .gguf of the wrong size is deleted and downloaded again
        reset()
        write(target, b"0123456789")
        err = run()
        check(not err and len(hf_requests()) == 1 and registered() == "sha256:" + digest,
              "a stale .gguf (wrong size) is replaced by a fresh download", f"{err} {registered()}")
        check("stale" in logs() or "wrong size" in logs(), "the stale file is logged", logs())
        # ... and it is deleted BEFORE the download starts, not just overwritten at the end: when that download
        # is cut, the stale file is already gone (and a later offline try cannot register it)
        reset(cut=400)
        write(target, b"0123456789")
        err = run()
        check(err.startswith("RuntimeError") and "download incomplete" in err and size(target) == -1
              and size(part) == 400,
              "a cut re-download leaves no stale .gguf behind, only the .part", f"{err} gguf={size(target)} part={size(part)}")
        server.update(cut=None, offline=True)
        seen.clear()
        err = run()
        check(err != "" and not created and size(target) == -1,
              "offline after that: the wrong-size file is not registered in Ollama", f"{err} {created} {size(target)}")

        # an existing .gguf of the right size skips the download: the body is never read
        reset()
        write(target, full)
        err = run()
        got = responses[0] if responses else None
        check(not err and got is not None and got.reads == 0 and got.closed
              and registered() == "sha256:" + digest,
              "a .gguf of the right size is kept: the connection is closed without reading the body",
              f"{err} reads={getattr(got, 'reads', None)} closed={getattr(got, 'closed', None)}")

        # the server ignores Range: start over
        reset(ranges=False)
        write(part, b"j" * 30)
        err = run()
        check(not err and registered() == "sha256:" + digest,
              "a server that ignores Range is read from the start", f"{err} {registered()}")

        # 416: the .part is not smaller than the file, delete it and retry once from zero
        reset()
        write(part, b"x" * 2048)
        err = run()
        got = hf_requests()
        check(not err and [r for _m, _u, r in got] == ["bytes=2048-", None] and registered() == "sha256:" + digest,
              "HTTP 416 on resume: .part removed and one retry from zero", f"{err} {got}")

        # no usable Content-Length: download anyway, say so
        reset(length=False)
        api._logs.clear()
        err = run()
        check(not err and registered() == "sha256:" + digest and "Content-Length" in logs(),
              "no Content-Length: the download runs without a size check and a warning is logged",
              f"{err} {logs()}")

        # no Content-Length and a .gguf already there: it cannot be verified, so it is kept
        reset(length=False)
        write(target, b"0123456789")
        api._logs.clear()
        err = run()
        got = responses[0] if responses else None
        check(not err and got is not None and got.reads == 0 and registered() == "sha256:" + hashlib.sha256(
            b"0123456789").hexdigest() and "could not be verified" in logs(),
            "no Content-Length with a .gguf: kept as it is, the log says it was not verified", f"{err} {logs()}")

        # offline with a .gguf already there: keep it, say it could not be checked
        reset(offline=True)
        write(target, full)
        api._logs.clear()
        err = run()
        check(not err and registered() == "sha256:" + digest and "could not be verified" in logs(),
              "offline with a .gguf: it is kept and registered, the log says it was not verified",
              f"{err} {logs()}")
        reset(offline=True)
        err = run()
        check(err != "" and not created, "offline without a .gguf: the error reaches the caller", err)

        # the connection resets mid-way: the .part keeps what arrived and the next try resumes
        reset(cut=400, reset=True)
        err = run()
        check(err.startswith("ConnectionResetError") and size(part) == 400,
              "a reset connection keeps the 400 bytes in the .part", f"{err} {size(part)}")
        server.update(cut=None, reset=False)
        seen.clear()
        err = run()
        check(not err and [r for _m, _u, r in hf_requests()] == ["bytes=400-"]
              and registered() == "sha256:" + digest,
              "after a reset the next try resumes from the .part", f"{err} {seen}")

        # the pull worker turns the error into the 'error' state
        reset(cut=400)
        api._logs.clear()
        tiers = [{"model": "m:1", "gguf": spec}]
        with patch.object(model_catalog, "MODEL_TIERS", tiers):
            api._pull = {"running": True, "model": "m:1", "status": "starting", "completed": 0,
                         "total": 0, "error": ""}
            api._pull_worker("m:1")
        state = api.ollama_pull_state()
        check(state.get("running") is False and state.get("status") == "error"
              and "download incomplete" in str(state.get("error")),
              "the pull worker ends in the error state with the message", str(state))
        check("failed to download" in logs(), "the failed download is logged", logs())


def check_deferred_unload() -> None:
    """D23: a model whose unload was deferred is retried by a 30 s timer after the last use of the translator."""
    import time  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _cfg_path = _mygame_api("deferred")
    origin = "http://127.0.0.1:11434"
    native = origin + "/api/generate"
    with config.edit(api.config_path) as cfg:
        cfg["api"].update(backend="ollama", url=native, model="old:latest")

    loaded = {"name": "old:latest"}
    unload_calls: list[tuple[str, dict | None]] = []
    broken = {"generate": False}
    game = {"open": True}
    timers: list = []

    def fake_ollama(url: str, path: str, payload: dict | None = None, timeout: float = 6.0):
        unload_calls.append((path, payload))
        if path == "/api/ps":
            return {"models": [dict(loaded)] if loaded["name"] else []}
        if path == "/api/generate":
            if broken["generate"]:
                raise RuntimeError("boom")
            return {"done": True}
        raise AssertionError(path)

    def fake_processes():
        return [type("P", (), {"name": "MyGame-Win64-Shipping.exe"})()] if game["open"] else []

    class _FakeTimer:
        def __init__(self, interval, function, args=None, kwargs=None):
            self.interval = interval
            self.function = function
            self.args = tuple(args or ())
            self.kwargs = dict(kwargs or {})
            self.daemon = False
            self.started = False
            self.cancelled = False
            self.fired = False
            timers.append(self)

        def start(self):
            self.started = True

        def cancel(self):
            self.cancelled = True

        def is_alive(self):
            return self.started and not self.cancelled and not self.fired

        def fire(self):
            self.fired = True
            return self.function(*self.args, **self.kwargs)

    class _Translator:
        uses_ollama = True
        url = native
        model = "new:latest"

    def live() -> list:
        return [item for item in timers if item.is_alive()]

    def use() -> None:
        with api._using_translator(_Translator()):
            pass

    def fire_live() -> None:
        """The 30 s elapse for the live timer (nothing happens when there is none)."""
        items = live()
        if items:
            items[0].fire()

    def logs() -> str:
        return " | ".join(api._logs)

    def pend(model: str) -> None:
        """Queue an unload of ``model`` the way set_settings does when the game is open."""
        api._pending_ollama_unloads.append((native, model))

    api._ollama = fake_ollama
    try:
        with patch.object(api_mod, "list_processes", fake_processes), \
                patch.object(api_mod.threading, "Timer", _FakeTimer):
            changed = api.set_settings({"model": "new:latest"})
            check(changed.get("unload_state") == "pending", "the unload of the old model is deferred (game open)",
                  str(changed))
            timers.clear()
            unload_calls.clear()

            # after the last use: exactly one 30 s daemon timer; it retries once the game is closed
            use()
            running = live()
            check(len(running) == 1 and running[0].interval == 30
                  and getattr(api, "UNLOAD_RETRY_SECONDS", None) == 30 and running[0].daemon is True,
                  "the last use ends with the unload still pending: one 30 s daemon timer",
                  f"{[(t.interval, t.daemon) for t in running]}")
            check(not any(path == "/api/generate" for path, _p in unload_calls),
                  "nothing is unloaded while the game is open", str(unload_calls))
            game["open"] = False
            if running:
                running[0].fire()
            check(("/api/generate", {"model": "old:latest", "keep_alive": 0}) in unload_calls
                  and api._pending_ollama_unloads == [],
                  "the timer unloads the old model once the game is closed", str(unload_calls))
            check(live() == [], "the pending list is empty: the timer does not run again", str(live()))

            # game still open: the timer arms itself again, without repeating the same warning
            game["open"] = True
            loaded["name"] = "new:latest"
            api.set_settings({"model": "third:latest"})
            timers.clear()
            use()
            for _round in range(3):
                fire_live()
            check(len(live()) == 1 and live()[0].interval == 30 and api._pending_ollama_unloads,
                  "game still open: the timer re-arms itself (one live timer, still pending)",
                  f"{len(live())} {api._pending_ollama_unloads}")
            before = logs().count("will be unloaded after the running game closes")
            for _round in range(3):
                fire_live()
            after = logs().count("will be unloaded after the running game closes")
            check(after == before, "the game-open warning is not repeated by the retries",
                  f"{before} -> {after}")
            game["open"] = False
            fire_live()
            check(api._pending_ollama_unloads == [] and live() == [],
                  "the retry that finds the game closed unloads and stops", str(api._pending_ollama_unloads))

            # the game-open warning is said once: not again when the same use ends, not by the retries
            said = "will be unloaded after the running game closes"
            api._pending_ollama_unloads.clear()
            timers.clear()
            use()  # nothing pending: the warnings of earlier situations are forgotten
            game["open"] = True
            loaded["name"] = "old:latest"
            pend("old:latest")
            base = logs().count(said)
            use()
            check(logs().count(said) - base == 1,
                  "one use of the translator with the game open says the warning once (not at entry and exit)",
                  f"{logs().count(said) - base}: {logs()}")
            fire_live()
            check(logs().count(said) - base == 1, "the first retry does not say it again",
                  f"{logs().count(said) - base}")
            for _round in range(3):
                fire_live()
            check(logs().count(said) - base == 1 and len(live()) == 1,
                  "the retry chain adds no line and stays armed", f"{logs().count(said) - base} {len(live())}")
            use()
            check(logs().count(said) - base == 1, "a second use while the same warning stands adds no line",
                  f"{logs().count(said) - base}")
            game["open"] = False
            fire_live()
            check(api._pending_ollama_unloads == [] and live() == [], "the game closed: the retry unloads and stops",
                  str(api._pending_ollama_unloads))
            game["open"] = True
            loaded["name"] = "old:latest"
            pend("old:latest")
            use()
            check(logs().count(said) - base == 2, "a later, separate situation says the warning again",
                  f"{logs().count(said) - base}")

            # a use that starts while another one runs says "after the active translation finishes": the flush
            # does not log that one, so _using_translator does (once per entry)
            active = "will be unloaded after the active translation finishes"
            before = logs().count(active)
            with api._using_translator(_Translator()):
                with api._using_translator(_Translator()):
                    pass
            check(logs().count(active) - before == 1, "a nested use says the 'active translation' warning once",
                  f"{logs().count(active) - before}")

            # the timer that fires while a translation is running does not re-arm: the end of the use does
            api._pending_ollama_unloads.clear()
            timers.clear()
            use()
            pend("old:latest")
            use()
            check(len(live()) == 1, "setup: a timer is armed with the unload pending", str(live()))
            with api._using_translator(_Translator()):
                fire_live()
                check(live() == [] and api._unload_timer is None,
                      "the timer that fires during a translation does not arm another one",
                      f"{len(live())} {api._unload_timer}")
                check(api._pending_ollama_unloads == [(native, "old:latest")],
                      "... and nothing was unloaded under the running translation", str(api._pending_ollama_unloads))
            check(len(live()) == 1, "when that translation ends the timer is armed again", str(live()))

            # only the LAST use arms the timer
            game["open"] = True
            loaded["name"] = "old:latest"
            pend("old:latest")
            timers.clear()
            with api._using_translator(_Translator()):
                with api._using_translator(_Translator()):
                    pass
                check(api._active_ollama_calls == 1 and timers == [],
                      "no timer while another use is still running", f"{api._active_ollama_calls} {timers}")
            check(len(live()) == 1, "one timer after the outer use ends", str(live()))

            # nothing pending: no timer; pending twice: the second arm replaces the first
            api._pending_ollama_unloads.clear()
            timers.clear()
            use()
            check(timers == [], "nothing pending: no timer", str(timers))
            pend("old:latest")
            use()
            use()
            check(len(live()) == 1 and len(timers) == 2 and timers[0].cancelled,
                  "a second use that ends pending replaces the timer instead of stacking another",
                  f"{len(live())} {len(timers)}")

            # a late callback of a replaced timer does not clear the newer one
            api._pending_ollama_unloads.clear()
            pend("old:latest")
            timers.clear()
            use()
            first = timers[0] if timers else None
            use()
            second = timers[1] if len(timers) > 1 else None
            flush_calls = []
            real_flush = api._flush_pending_ollama_unloads

            def spy_flush(*a, **kw):
                flush_calls.append(1)
                return real_flush(*a, **kw)

            with patch.object(api, "_flush_pending_ollama_unloads", spy_flush):
                if first is not None:
                    first.function(*first.args, **first.kwargs)  # it was blocked on the lock while a newer one was armed
            check(second is not None and getattr(api, "_unload_timer", None) is second and live() == [second]
                  and flush_calls == [],
                  "a late callback of a replaced timer leaves the newer timer alone", f"{live()} {flush_calls}")

            # a retry that fails keeps the item, logs it and tries again later
            api._pending_ollama_unloads.clear()
            timers.clear()
            game["open"] = False
            loaded["name"] = "old:latest"
            broken["generate"] = True
            pend("old:latest")
            use()
            running = live()
            err = ""
            try:
                if running:
                    running[0].fire()
            except Exception as exc:  # noqa: BLE001
                err = f"{type(exc).__name__}: {exc}"
            check(err == "" and running and api._pending_ollama_unloads == [(native, "old:latest")]
                  and "[ollama] could not unload 'old:latest': boom" in logs(),
                  "an unload that fails does not kill the callback and stays pending", f"{err} {logs()}")
            check(len(live()) == 1, "after a failed retry the timer is armed again", str(live()))
            broken["generate"] = False

            # a bug in the flush itself is logged, never raised out of the timer thread
            def exploding_flush(*_a, **_kw):
                raise RuntimeError("flush bug")

            err = ""
            with patch.object(api, "_flush_pending_ollama_unloads", exploding_flush):
                try:
                    fire_live()
                except Exception as exc:  # noqa: BLE001
                    err = f"{type(exc).__name__}: {exc}"
            check(err == "" and "flush bug" in logs(), "an unexpected error is logged, not raised from the timer",
                  f"{err} {logs()}")

        # the real threading.Timer: the callback runs on its own thread after the delay
        api._pending_ollama_unloads.clear()
        api._unload_timer = None
        game["open"] = True
        loaded["name"] = "old:latest"
        unload_calls.clear()
        pend("old:latest")
        api.UNLOAD_RETRY_SECONDS = 0.05
        with patch.object(api_mod, "list_processes", fake_processes):
            use()
            game["open"] = False
            deadline = time.time() + 5
            while api._pending_ollama_unloads and time.time() < deadline:
                time.sleep(0.05)
            check(api._pending_ollama_unloads == []
                  and ("/api/generate", {"model": "old:latest", "keep_alive": 0}) in unload_calls,
                  "a real timer unloads the model by itself after the game closes", str(unload_calls))
            time.sleep(0.2)
            check(api._unload_timer is None, "the real timer chain ends with the pending list", str(api._unload_timer))
    finally:
        stray = getattr(api, "_unload_timer", None)
        if stray is not None:
            stray.cancel()


def check_bridge_stop_play() -> None:
    """B20: bridge_stop says so when the translation belongs to the play shortcut, instead of answering ok."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    class FakePlayProcess:
        def poll(self):
            return None

    def own_bridge(api, slug: str = "mygame"):
        """The GUI's own bridge as the real job: a thread that runs until it is asked to stop."""
        api._bridge_job.start(lambda stop: stop.wait(60), info={"slug": slug, "mode": "translating"})
        return api._bridge_job

    def own_bridge_is_gone(api) -> bool:
        return not api._bridge_job.running

    @contextlib.contextmanager
    def liveness(alive):
        """Every pid the markers name is alive (or gone): the play process and the game."""
        from uetl import play_state  # noqa: PLC0415

        with patch.object(play_state, "is_running", lambda pid: alive), \
                patch.object(api_mod, "is_running", lambda pid: alive):
            yield

    api, cfg_path = _mygame_api("bridgestop")
    marker = paths.play_status_path(9001, cfg_path)
    stop_calls: list[float] = []  # how often bridge_stop asked the GUI's own job to stop
    real_job_stop = api._bridge_job.stop
    api._bridge_job.stop = lambda timeout=0.0: stop_calls.append(timeout) or real_job_stop(timeout)
    with liveness(True):
        # nothing runs: stopping is idempotent
        r = api.bridge_stop()
        check(r == {"ok": True, "stopped": False}, "bridge_stop with nothing running is ok (as before)", str(r))

        # the GUI's own bridge: stopped and joined
        fake = own_bridge(api)
        r = api.bridge_stop()
        check(r == {"ok": True, "stopped": True} and own_bridge_is_gone(api),
              "bridge_stop stops the GUI's own bridge", f"{r} running={fake.running}")

        # a bridge of the play shortcut (marker of a live play process and a live game): cannot be stopped from here
        api._logs.clear()
        with open(marker, "w", encoding="utf-8") as fh:
            json.dump({"slug": "mygame", "game_pid": 4242, "mode": "translating"}, fh)
        try:
            asked = len(stop_calls)
            r = api.bridge_stop()
            check(r.get("ok") is False and "close the game" in r.get("error", "") and "play shortcut" in r.get("error", ""),
                  "bridge_stop refuses a play-shortcut bridge and says to close the game", str(r))
            check(os.path.isfile(marker), "bridge_stop leaves the marker of the play shortcut alone")
            check(len(stop_calls) == asked, "bridge_stop does not stop anything for a play-shortcut bridge")
            check("bridge stopped" not in " | ".join(api._logs), "bridge_stop logs no 'bridge stopped' for a play bridge",
                  str(list(api._logs)))

            # the GUI's own bridge wins: it is stopped even if a play bridge of another game exists
            fake = own_bridge(api, "other")
            r = api.bridge_stop()
            check(r == {"ok": True, "stopped": True} and own_bridge_is_gone(api),
                  "bridge_stop stops the GUI's own bridge even when a play bridge exists", f"{r} running={fake.running}")
        finally:
            with contextlib.suppress(OSError):
                os.remove(marker)

        # a play process launched by this window, before its marker exists
        api._play_processes["mygame"] = FakePlayProcess()
        asked = len(stop_calls)
        r = api.bridge_stop()
        check(r.get("ok") is False and "close the game" in r.get("error", "") and len(stop_calls) == asked,
              "bridge_stop refuses a play process this window launched", str(r))
        api._play_processes.clear()

        # a marker whose game is gone does not count
        with open(marker, "w", encoding="utf-8") as fh:
            json.dump({"slug": "mygame", "game_pid": 4242, "mode": "translating"}, fh)
        try:
            with liveness(False):
                r = api.bridge_stop()
            check(r == {"ok": True, "stopped": False}, "a stale play marker (no live play process) does not block bridge_stop", str(r))
        finally:
            with contextlib.suppress(OSError):
                os.remove(marker)


def _web_dialog_api(result):
    """An Api whose window is a fake: it records the dialog calls and answers ``result`` (or raises it)."""

    class FakeWindow:
        def __init__(self) -> None:
            self.calls: list[dict] = []

        def create_file_dialog(self, dialog_type=10, directory="", allow_multiple=False, save_filename="",
                               file_types=()):
            self.calls.append({"dialog_type": dialog_type, "save_filename": save_filename,
                               "file_types": tuple(file_types)})
            if isinstance(result, Exception):
                raise result
            return result

    api = Api(os.path.join(TMP, "dialogs", "uetl.config.json"))
    api._window = FakeWindow()
    return api


def check_dialogs() -> None:
    """B20 + B27: pick_path and ask_save_path share one pywebview dialog helper and one cancel answer; no tkinter."""
    import types  # noqa: PLC0415

    os.makedirs(os.path.join(TMP, "dialogs"), exist_ok=True)
    stub = types.ModuleType("webview")
    stub.OPEN_DIALOG, stub.FOLDER_DIALOG, stub.SAVE_DIALOG = 10, 20, 30
    exe = r"C:\games\mygame\MyGame-Win64-Shipping.exe"
    folder = r"C:\games\mygame"

    # tkinter must not be importable: pick_path may not need it
    with patch.dict(sys.modules, {"webview": stub, "tkinter": None, "tkinter.filedialog": None}):
        api = _web_dialog_api((exe,))
        r = api.pick_path("file")
        call = api._window.calls[0] if api._window.calls else {}
        check(r.get("ok") is True and r.get("supported") is True and r.get("path") == exe,
              "pick_path('file') answers the path chosen in the window dialog", str(r))
        check(call.get("dialog_type") == 10 and "Executable (*.exe)" in call.get("file_types", ()),
              "pick_path('file') opens the OPEN dialog for executables", str(call))
        r = api.pick_path()
        check(r.get("path") == exe and api._window.calls[-1]["dialog_type"] == 10,
              "pick_path() defaults to the executable dialog", str(r))

        api = _web_dialog_api((folder,))
        r = api.pick_path("folder")
        check(r.get("ok") is True and r.get("path") == folder and api._window.calls[0]["dialog_type"] == 20,
              "pick_path('folder') opens the FOLDER dialog", f"{r} {api._window.calls}")

        api = _web_dialog_api((r"C:\out\mygame.csv",))
        r = api.ask_save_path("x.csv")
        call = api._window.calls[0]
        check(r.get("ok") is True and r.get("supported") is True and r.get("path") == r"C:\out\mygame.csv",
              "ask_save_path answers the chosen path", str(r))
        check(call["dialog_type"] == 30 and call["save_filename"] == "x.csv"
              and call["file_types"] == ("CSV files (*.csv)",),
              "ask_save_path opens the SAVE dialog with the file name and the CSV type", str(call))
        api = _web_dialog_api(r"C:\out\a.csv")
        r = api.ask_save_path("x.csv")
        check(r.get("path") == r"C:\out\a.csv", "a dialog answering a plain string is accepted", str(r))

        # cancel: the same answer from both methods, whatever the backend returns for "nothing chosen"
        for label, nothing in (("None", None), ("an empty tuple", ()), ("an empty string", ""), ("an empty list", [])):
            for name, args in (("pick_path", ("file",)), ("pick_path", ("folder",)), ("ask_save_path", ("x.csv",))):
                api = _web_dialog_api(nothing)
                r = getattr(api, name)(*args)
                check(r == {"ok": True, "cancelled": True},
                      f"{name}{args} cancelled ({label}) answers {{ok: True, cancelled: True}}", str(r))

        # a failing dialog is an error, not a cancel
        for name, args in (("pick_path", ("file",)), ("pick_path", ("folder",)), ("ask_save_path", ("x.csv",))):
            api = _web_dialog_api(RuntimeError("boom"))
            r = getattr(api, name)(*args)
            check(r.get("ok") is False and "boom" in r.get("error", ""), f"{name}{args} reports a dialog failure", str(r))
        api = _web_dialog_api(RuntimeError(""))
        r = api.pick_path("file")
        check(r.get("ok") is False and bool(r.get("error")), "a dialog failure with an empty message still has an error",
              str(r))

        # no window (--dev, plain browser): nothing is opened and the answer says so
        api = Api(os.path.join(TMP, "dialogs", "uetl.config.json"))
        api._window = None
        for args in (("file",), ("folder",), ()):
            r = api.pick_path(*args)
            check(r == {"ok": True, "supported": False, "path": ""},
                  f"pick_path{args} without a window answers supported False", str(r))
        r = api.ask_save_path("x.csv")
        check(r == {"ok": True, "supported": False, "path": ""}, "ask_save_path without a window is unchanged", str(r))

    api_source = _gui_api_source()
    check("tkinter" not in api_source, "the Api does not mention tkinter any more")

    # the web side reads the cancel answer, and says what to do when there is no dialog (dev mode)
    app_js, i18n = _read_web("app.js"), _i18n_table()
    export_js, pick_js = _js_source(app_js, "exportTranslations"), _js_source(app_js, "pickPath")
    check("probe.cancelled" in export_js and "probe.supported && !target" not in export_js,
          "exportTranslations stops on a cancelled dialog (probe.cancelled)")
    check("r.cancelled" in pick_js and "supported === false" in pick_js and "r.path" in pick_js,
          "pickPath stops on a cancelled dialog and explains a window-less dev server")
    hint = "Choosing a file only works in the app window, not in the browser. Pick the game in the Open right now list, or start UETranslator without --dev."
    row = i18n.get(hint)
    check(row is not None and len(row) == 9 and row[0] == hint and all(isinstance(item, str) and item for item in row),
          "the dev-mode hint has nine translations", str(None if row is None else len(row)))
    check(f"t('{hint}')" in app_js and "the browser does not expose the path of a dropped file" not in app_js,
          "app.js shows the new hint instead of the wrong 'use Browse .exe' toast of the dev browser")
    drop_js = _js_source(app_js, "setupDrop")
    check("pickPath('file')" in drop_js and "devPickHint" not in drop_js,
          "a file dropped on the page in a browser, which hides its path, opens the file dialog")


def check_dev_server() -> None:
    """B28: the --dev server hands a per-run token to its own page and refuses POSTs without it or from another origin."""
    import http.client  # noqa: PLC0415

    from uetl.gui import app as app_mod  # noqa: PLC0415

    class FakeApi:
        def __init__(self) -> None:
            self.calls: list[tuple] = []

        def dispatch(self, name, args):
            self.calls.append((name, args))
            return {"ok": True, "echo": name, "args": args}

    make_server = getattr(app_mod, "make_server", None)
    header = getattr(app_mod, "TOKEN_HEADER", "")
    check(callable(make_server) and header == "X-Uetl-Token", "app.py has make_server and TOKEN_HEADER")
    if not callable(make_server):
        return
    app_js = _read_web("app.js")
    check(header in app_js and "uetl-dev-token" in app_js,
          "app.js sends the token header that app.py expects, read from the meta tag app.py writes")

    fake = FakeApi()
    httpd = make_server(fake, 0)
    other = make_server(FakeApi(), 0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    port = httpd.server_address[1]
    token = httpd.dev_token
    origin = f"http://127.0.0.1:{port}"

    def request(method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            return resp.status, resp.read().decode("utf-8", errors="replace"), dict(resp.getheaders())
        finally:
            conn.close()

    def post(headers=None, name="list_games", body='{"args": []}'):
        merged = {"Content-Type": "application/json"}
        merged.update(headers or {})
        return request("POST", f"/api/{name}", body, merged)

    def refused(status, body):
        try:
            parsed = json.loads(body)
        except ValueError:
            return False
        return status == 403 and parsed.get("ok") is False and bool(parsed.get("error"))

    try:
        check(len(token) >= 32 and token != other.dev_token, "the token is long and different on every server",
              f"{len(token)} {token == other.dev_token}")

        # the page carries the token; no other file does
        for page in ("/index.html", "/", "/index.html?x=1"):
            status, body, headers = request("GET", page)
            check(status == 200 and f'<meta name="uetl-dev-token" content="{token}">' in body and "</html>" in body
                  and "text/html" in headers.get("Content-Type", ""),
                  f"GET {page} serves index.html with the token in a meta tag", f"{status} {body[:80]!r}")
        status, body, _h = request("GET", "/js/core/api.js")
        check(status == 200 and token not in body and "uetl-dev-token" in body, "the scripts do not carry the token")
        status, body, _h = request("GET", "/i18n.js")
        check(status == 200 and token not in body, "no other static file carries the token")

        # POST without the token, with a wrong one, with a foreign origin
        status, body, _h = post()
        check(refused(status, body) and fake.calls == [], "a POST without the token is a 403 and calls nothing",
              f"{status} {body} {fake.calls}")
        status, body, _h = post({header: "x" * 43})
        check(refused(status, body) and fake.calls == [], "a POST with a wrong token is a 403", f"{status} {body}")
        status, body, _h = post({header: token, "Origin": "http://evil.example"})
        check(refused(status, body) and fake.calls == [], "the right token from another origin is a 403", f"{status} {body}")
        status, body, _h = post({header: token, "Origin": f"http://evil.example:{port}"})
        check(refused(status, body) and fake.calls == [], "the right token from another host on our port is a 403",
              f"{status} {body}")
        status, body, _h = post({header: token, "Origin": "null"})
        check(refused(status, body) and fake.calls == [], "the right token with Origin: null is a 403", f"{status} {body}")
        status, body, _h = post({header: token, "Origin": "http://127.0.0.1:1"})
        check(refused(status, body) and fake.calls == [], "the right token from another port is a 403", f"{status} {body}")
        status, body, _h = post({header: token, "Origin": f"http://localhost:{port}"})
        check(refused(status, body) and fake.calls == [], "localhost is not our origin (the server prints 127.0.0.1)",
              f"{status} {body}")
        status, body, _h = post({"Origin": "http://evil.example"})
        check(refused(status, body) and fake.calls == [], "no token and a foreign origin is a 403", f"{status} {body}")
        # the Host header is not trusted to build the expected origin
        status, body, _h = post({header: token, "Origin": "http://evil.example", "Host": "evil.example"})
        check(refused(status, body) and fake.calls == [], "a spoofed Host header does not make a foreign origin ours",
              f"{status} {body}")

        # the page's own request works
        status, body, _h = post({header: token, "Origin": origin}, body='{"args": ["mygame", 2]}')
        parsed = json.loads(body) if status == 200 else {}
        check(status == 200 and parsed.get("ok") is True and parsed.get("echo") == "list_games"
              and fake.calls == [("list_games", ["mygame", 2])],
              "the right token from our own origin reaches the API", f"{status} {body} {fake.calls}")
        # no Origin header (curl, other non-browser clients): the token is the proof
        status, body, _h = post({header: token})
        check(status == 200 and len(fake.calls) == 2, "the right token without an Origin header is accepted",
              f"{status} {body}")

        # a big body is drained, so the client still reads the 403
        big = json.dumps({"args": ["x" * (900 * 1024)]})
        lost = 0
        for _ in range(25):  # without the drain a few of these never see the 403 (Windows resets the socket)
            try:
                status, body, _h = post(body=big)
                lost += 0 if refused(status, body) else 1
            except OSError:
                lost += 1
        check(lost == 0, "a 403 answer reaches a client that posted a large body, every time", f"lost {lost} of 25")
        check(len(fake.calls) == 2, "a refused POST never calls dispatch")

        # routes and methods
        lost = 0
        for _ in range(100):  # its body has to be read too, or Windows resets the socket now and then
            try:
                status, _body, _h = request("POST", "/elsewhere", "{}", {header: token, "Origin": origin})
                lost += 0 if status == 404 else 1
            except OSError:
                lost += 1
        check(lost == 0, "a POST outside /api/ is still a 404, every time", f"lost {lost} of 100")
        status, _body, _h = request("OPTIONS", "/api/list_games", None,
                                    {"Origin": "http://evil.example", "Access-Control-Request-Method": "POST",
                                     "Access-Control-Request-Headers": header.lower()})
        check(status != 200, "no CORS preflight is answered, so a foreign page cannot send the custom header", str(status))
    finally:
        httpd.shutdown()
        httpd.server_close()
        other.server_close()


def _wait_until(predicate, seconds: float = 5.0) -> bool:
    import time  # noqa: PLC0415

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


class _SlowTranslator:
    """A translator whose call to the AI takes as long as the test wants (until ``release`` is set)."""

    uses_ollama = False
    backend = "google"
    batch = 2
    label = "slow"
    model = ""
    url = ""

    def __init__(self, release_at_once: bool = False) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()
        if release_at_once:
            self.release.set()
        self.calls = 0

    def translate_all(self, entries, on_progress=None, ignore_limit=False, rejected=None, **_kw):
        self.calls += 1
        self.entered.set()
        self.release.wait(20)
        return {e.id: "EN:" + e.source for e in entries}


def _write_pending(mod_dir: str, *texts: str) -> None:
    import base64  # noqa: PLC0415

    with open(os.path.join(mod_dir, "pending.txt"), "a", encoding="ascii", newline="\n") as fh:
        for text in texts:
            fh.write(base64.b64encode(text.encode("utf-8")).decode("ascii") + "\n")


def check_bridge_stop_then_start() -> None:
    """B2 / B21: a stopped bridge stuck in a slow call never comes back next to the new one."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _cfg_path = _mygame_api("b2")
    mod_dir = api._mod_dir("mygame")
    os.makedirs(mod_dir, exist_ok=True)
    _write_pending(mod_dir, "a")
    first = _SlowTranslator()
    api._make_translator = lambda cfg, slug, **_kw: first
    api.BRIDGE_STOP_WAIT = 0.3
    api.GAME_WATCH_SECONDS = 60
    with patch.object(api_mod, "list_processes", lambda: []):
        r = api.bridge_start("mygame")
        check(r.get("ok") is True, "the bridge starts", str(r))
        check(first.entered.wait(10), "the bridge is inside the slow call of the AI")
        r = api.bridge_stop()
        check(r == {"ok": True, "stopping": True}, "bridge_stop answers 'stopping' when a slow call holds the bridge", str(r))
        check(api.bridge_running and api.bridge_state()["ok"], "the bridge counts as running until the call returns")
        r = api.bridge_start("mygame")
        check(r.get("ok") is False and "still stopping" in r.get("error", ""),
              "bridge_start refuses while the old bridge is still stopping", str(r))
        first.release.set()
        check(_wait_until(lambda: not api.bridge_running), "the old bridge ends once its call returns")

        _write_pending(mod_dir, "b")
        second = _SlowTranslator(release_at_once=True)
        api._make_translator = lambda cfg, slug, **_kw: second
        r = api.bridge_start("mygame")
        check(r.get("ok") is True, "after it ended the bridge starts again", str(r))
        check(_wait_until(lambda: second.calls >= 1), "the new bridge translates")
        alive = [t for t in threading.enumerate() if t.name == "uetl-bridge" and t.is_alive()]
        check(len(alive) == 1, "only one bridge thread is alive", str(alive))
        check(first.calls == 1, "the old bridge did not translate again after it was stopped", str(first.calls))
        api.bridge_stop()


def check_game_closes_stops_bridge() -> None:
    """B24: the bridge started from the interface ends by itself once the game was open and then closed."""
    from uetl.gui import api as api_mod  # noqa: PLC0415
    from uetl.processes import ProcessInfo  # noqa: PLC0415

    api, _cfg_path = _mygame_api("b24")
    os.makedirs(api._mod_dir("mygame"), exist_ok=True)
    api.GAME_WATCH_SECONDS = 0.05
    state = {"processes": [], "raise": False, "polls": 0}

    def listing():
        state["polls"] += 1
        if state["raise"]:
            raise OSError("cannot list processes")
        return list(state["processes"])

    def after_polls(count: int) -> None:
        """Let the watcher look at the process list ``count`` more times (not a fixed sleep: CPU may be busy)."""
        target = state["polls"] + count
        _wait_until(lambda: state["polls"] >= target, 10)

    with patch.object(api_mod, "list_processes", listing):
        r = api.bridge_start("mygame", collect_only=True)
        check(r.get("ok") is True, "bridge starts with the game closed", str(r))
        after_polls(4)
        check(api.bridge_running, "a bridge started before the game was opened keeps waiting for it")

        def window_watch():
            return [t for t in threading.enumerate() if t.name == "uetl-bridge-window"]

        check(len(window_watch()) == 1, "it also keeps the window of the game taking clicks", str(window_watch()))
        state["processes"] = [ProcessInfo(5, "MyGame-Win64-Shipping.exe")]
        after_polls(4)
        check(api.bridge_running, "it keeps running while the game is open")
        state["raise"] = True
        after_polls(4)
        check(api.bridge_running, "a failed look at the process list is not 'the game closed'")
        state["raise"] = False
        state["processes"] = []
        check(_wait_until(lambda: not api.bridge_running, 5), "the bridge stops by itself when the game closes")
        check(any("the game was closed" in line for line in api._logs), "the log says why", str(list(api._logs)))
        check(_wait_until(lambda: not window_watch(), 5), "...and the watch over its window ends with it")
        r = api.bridge_start("mygame", collect_only=True)
        check(r.get("ok") is True, "and it can be started again", str(r))
        api.bridge_stop()


def check_launch_opening() -> None:
    """B5: a second click on 'Play' while the first game is opening is refused, for at most 30 s."""
    import subprocess as sp  # noqa: PLC0415

    from uetl import play_state  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, cfg_path = _mygame_api("b5")
    started: list[list[str]] = []

    class FakePlay:
        pid = 777

        def poll(self):
            return None

    def fake_popen(command, **_kw):
        started.append(list(command))
        return FakePlay()

    with patch.object(sp, "Popen", fake_popen), patch.object(api_mod, "list_processes", lambda: []):
        r1 = api.launch_game("mygame")
        r2 = api.launch_game("mygame")
        check(r1.get("ok") is True and len(started) == 1, "the first click starts the game", str(r1))
        check(r2.get("ok") is False and "already opening" in r2.get("error", "") and len(started) == 1,
              "the second click is refused and starts nothing", str(r2))
        home = api.home_state("mygame")
        check(home.get("starting") is True, "the panel says the game is opening", str(home.get("starting")))

        # the marker of the play process ends the 'opening' state
        with patch.object(play_state, "is_running", lambda pid: True), \
                patch.object(api_mod, "is_running", lambda pid: True):
            marker = play_state.write("mygame", 4321, 777, "translating", config_file=cfg_path)
            check(api._is_opening("mygame") is False, "the marker of the play process ends it")
            os.remove(marker)

        # ... and so does time
        api._opening.clear()
        api._play_processes.clear()
        api.OPENING_SECONDS = 0.05
        api.launch_game("mygame")
        import time  # noqa: PLC0415

        time.sleep(0.15)
        check(api._is_opening("mygame") is False, "after OPENING_SECONDS it is over even without a marker")

        # ... a play process that died ends it at once; a Popen that failed leaves nothing behind
        api.OPENING_SECONDS = 30.0
        api._opening.clear()

        def failing_popen(command, **_kw):
            raise OSError("no such file")

        with patch.object(sp, "Popen", failing_popen):
            r = api.launch_game("mygame")
        check(r.get("ok") is False and "mygame" not in api._opening, "a Popen that fails does not leave the game 'opening'", str(r))
        api._play_processes.clear()


def check_lock_not_held_during_slow_work() -> None:
    """B15: self._lock guards memory only; the polls (progress, log, bridge_state) answer during slow work."""
    import subprocess as sp  # noqa: PLC0415
    import time  # noqa: PLC0415

    from uetl.gui import api as api_mod  # noqa: PLC0415

    def probe(api) -> tuple:
        started = time.monotonic()
        got = api._lock.acquire(timeout=2.0)
        if got:
            api._lock.release()
        api.progress("mygame")
        api.bridge_state()
        api._log("probe")
        return got, time.monotonic() - started

    def during(call, entered: threading.Event, release: threading.Event, api, label: str):
        results: list = []
        thread = threading.Thread(target=lambda: results.append(call()), daemon=True)
        thread.start()
        entered.wait(10)
        got, elapsed = probe(api)
        release.set()
        thread.join(15)
        # reported after the call ended: an uninstall in progress has the process's stdout captured
        check(got and elapsed < 1.5, f"{label}: the lock and the polls answer while the slow call runs", f"{got} {elapsed:.2f}s")
        return results[0] if results else None

    # translate_pending: the translator check (network) and nvidia-smi
    api, _ = _mygame_api("b15a")
    entered, release = threading.Event(), threading.Event()

    def slow_problem(_translator):
        entered.set()
        release.wait(10)
        return ""

    api._make_translator = lambda cfg, slug, **_kw: _SlowTranslator(release_at_once=True)
    api._translator_problem = slow_problem
    api._game_is_running = lambda game: False
    api._bulk_workers = lambda model: 1
    during(lambda: api.translate_pending("mygame", force=True), entered, release, api, "translate_pending")
    api._translate_job.join(timeout=20)

    # bridge_start: building the translator
    api, _ = _mygame_api("b15b")
    os.makedirs(api._mod_dir("mygame"), exist_ok=True)
    entered, release = threading.Event(), threading.Event()

    def slow_make(cfg, slug, **_kw):
        entered.set()
        release.wait(10)
        return _SlowTranslator(release_at_once=True)

    api._make_translator = slow_make
    api.GAME_WATCH_SECONDS = 60
    with patch.object(api_mod, "list_processes", lambda: []):
        during(lambda: api.bridge_start("mygame"), entered, release, api, "bridge_start")
        api.bridge_stop()

    # launch_game: the process scan
    api, _ = _mygame_api("b15c")
    entered, release = threading.Event(), threading.Event()

    def slow_list():
        entered.set()
        release.wait(10)
        return []

    class FakePlay:
        pid = 1

        def poll(self):
            return None

    with patch.object(api_mod, "list_processes", slow_list), patch.object(sp, "Popen", lambda *a, **k: FakePlay()):
        during(lambda: api.launch_game("mygame"), entered, release, api, "launch_game")

    # remove_game_mod and delete_game_profile: the uninstall
    for name, call in (("remove_game_mod", lambda api: api.remove_game_mod("mygame", True)),
                       ("delete_game_profile", lambda api: api.delete_game_profile("mygame", "mygame"))):
        api, _ = _mygame_api("b15-" + name)
        entered, release = threading.Event(), threading.Event()

        def slow_uninstall(_exe):
            entered.set()
            release.wait(10)
            return {"removed_dirs": [], "updated_mod_lists": []}

        with patch.object(api_mod, "list_processes", lambda: []), \
                patch.object(api_mod.installer, "uninstall_mod", slow_uninstall):
            result = during(lambda call=call, api=api: call(api), entered, release, api, name)
            check(result is not None, f"{name} finishes", str(result))

    # while a profile is being removed, the bridge refuses to start on it (and the other way round)
    api, _ = _mygame_api("b15d")
    os.makedirs(api._mod_dir("mygame"), exist_ok=True)
    entered, release = threading.Event(), threading.Event()

    def slow_uninstall_2(_exe):
        entered.set()
        release.wait(10)
        return {"removed_dirs": [], "updated_mod_lists": []}

    with patch.object(api_mod, "list_processes", lambda: []), patch.object(api_mod.installer, "uninstall_mod", slow_uninstall_2):
        thread = threading.Thread(target=lambda: api.remove_game_mod("mygame", True), daemon=True)
        thread.start()
        entered.wait(10)
        start_answer = api.bridge_start("mygame", collect_only=True)
        second_removal = api.remove_game_mod("mygame", True)
        release.set()
        thread.join(15)
        check(start_answer.get("ok") is False and "being changed" in start_answer.get("error", ""),
              "bridge_start refuses a profile whose mod is being removed", str(start_answer))
        check(second_removal.get("ok") is False and "already being changed" in second_removal.get("error", ""),
              "a second removal of the same profile is refused", str(second_removal))
        check(not api._profile_ops, "the profile is released when the removal ends", str(api._profile_ops))

    # the log has a lock of its own
    api, _ = _mygame_api("b15e")
    holding, letgo = threading.Event(), threading.Event()

    def hold_lock():
        with api._lock:
            holding.set()
            letgo.wait(10)

    holder = threading.Thread(target=hold_lock, daemon=True)
    holder.start()
    holding.wait(5)
    logged: list[int] = []
    logger = threading.Thread(target=lambda: (api._log("x"), logged.append(1)), daemon=True)
    logger.start()
    logger.join(2)
    check(bool(logged), "_log does not wait for self._lock")
    letgo.set()
    holder.join(5)


def check_bridge_follows_settings() -> None:
    """B16 / D7: the bridge of the interface gets a factory and a change signal for its own game."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, cfg_path = _mygame_api("b16")
    os.makedirs(api._mod_dir("mygame"), exist_ok=True)
    seen: dict = {}
    done = threading.Event()

    def fake_run(store_path, mod_dir, **kwargs):
        seen.update(kwargs)
        done.set()
        return 0

    built: list[str] = []
    api._make_translator = lambda cfg, slug, **_kw: built.append(slug) or _SlowTranslator(release_at_once=True)
    with patch.object(bridge_mod, "run", fake_run), patch.object(api_mod, "list_processes", lambda: []):
        r = api.bridge_start("mygame")
        done.wait(10)
        check(r.get("ok") is True and callable(seen.get("make_translator")) and callable(seen.get("config_changed")),
              "bridge_start hands the bridge a translator factory and a change signal", str(sorted(seen)))
        check(seen.get("use_translator") == api._using_translator,
              "and the context that counts the Ollama calls")
        api._bridge_job.join(timeout=5)

        # the factory builds for the game of this bridge, whatever is current by then
        with config.edit(cfg_path) as cfg:
            cfg["games"]["other"] = dict(cfg["games"]["mygame"])
            cfg["current"] = "other"
        built.clear()
        seen["make_translator"]()
        check(built == ["mygame"], "the factory is pinned to the game of the bridge", str(built))

        changed = seen["config_changed"]
        check(changed() is False, "no change at first")
        with config.edit(cfg_path) as cfg:
            cfg["games"]["other"]["last_used"] = 5
            cfg["current"] = "mygame"
        check(changed() is False, "choosing another game is not a change of translator")
        api.set_settings({"model": "another-model"})
        check(changed() is True, "a new model is")
        check(changed() is False, "and is only reported once")
        api.set_settings({"slug": "mygame", "style": "short and plain"})
        check(changed() is True, "a new style is a change too")

        # a bridge that only collects follows nothing
        seen.clear()
        done.clear()
        r = api.bridge_start("mygame", collect_only=True)
        done.wait(10)
        check(seen.get("make_translator") is None and seen.get("config_changed") is None,
              "a collect-only bridge gets no factory", str(sorted(seen)))
        api._bridge_job.join(timeout=5)


def check_ollama_owner() -> None:
    """B22: 'Stop Ollama' only ends the Ollama this app started; the double click and the window close."""
    import time  # noqa: PLC0415

    from uetl import play_state  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    class FakeProc:
        pid = 31337

        def __init__(self) -> None:
            self.alive = True

        def poll(self):
            return None if self.alive else 0

        def wait(self, timeout=None):
            self.alive = False

    def fake_server(models):
        calls: list[tuple] = []

        def ollama(url, path, payload=None, timeout=6):
            calls.append((url, path, payload))
            if path == "/api/ps":
                return {"models": [{"name": m} for m in models]}
            if path == "/api/version":
                return {"version": "0.9"}
            return {}

        return ollama, calls

    # an Ollama that was running before the app: unload, never kill
    api, _ = _mygame_api("b22a")
    ollama, calls = fake_server(["m1", "m2"])
    killed: list[int] = []
    api._ollama = ollama
    api._kill_pid = lambda pid: killed.append(pid) or [pid]
    r = api.ollama_stop("http://127.0.0.1:11434/api/generate")
    check(r.get("ok") is True and r.get("external") is True and r["unloaded"] == ["m1", "m2"] and r["stopped"] == [],
          "an Ollama the app did not start is only emptied of models", str(r))
    check(killed == [], "and no process is killed", str(killed))
    check(r.get("running") is True, "and the answer says it is still running", str(r))

    # an Ollama on another machine is not touched at all
    ollama, calls = fake_server(["m1"])
    api._ollama = ollama
    r = api.ollama_stop("http://192.168.1.50:11434/api/generate")
    check(r.get("ok") is False and "another machine" in r.get("error", "") and calls == [] and killed == [],
          "a remote server is neither unloaded nor stopped", f"{r} {calls}")

    # the one the app started: unload, then end that process only
    ollama, calls = fake_server(["m1"])
    api._ollama = ollama
    proc = FakeProc()
    api._ollama_proc = proc

    def gone_after_kill(url, path, payload=None, timeout=6):
        if path == "/api/version" and not proc.alive:
            raise RuntimeError("Connection refused")
        return ollama(url, path, payload, timeout)

    api._ollama = gone_after_kill
    api._kill_pid = lambda pid: (killed.append(pid), setattr(proc, "alive", False), [pid])[2]
    r = api.ollama_stop("http://127.0.0.1:11434/api/generate")
    check(r.get("ok") is True and r["stopped"] == [31337] and killed == [31337],
          "the Ollama the app started is ended, by its own pid", f"{r} {killed}")
    check(api._ollama_proc is None, "and forgotten")

    # the double click on 'Start'
    api, _ = _mygame_api("b22b")
    api._ollama_exe = lambda: r"C:\fake\ollama.exe"
    api._ollama_app = lambda: ""
    entered, release = threading.Event(), threading.Event()
    launched: list[list[str]] = []
    real_status = api.ollama_status

    def slow_status(url=None):
        entered.set()
        release.wait(10)
        return {"ok": True, "running": False, "installed": True, "pid": 0}

    api.ollama_status = slow_status

    class Launched:
        pid = 99

        def poll(self):
            return None

    with patch.object(api_mod.subprocess, "Popen", lambda cmd, **_kw: launched.append(list(cmd)) or Launched()):
        first: list = []
        thread = threading.Thread(target=lambda: first.append(api.ollama_start()), daemon=True)
        thread.start()
        entered.wait(10)
        second = api.ollama_start()
        check(second.get("starting") is True and launched == [], "a second click while the first is starting starts nothing", str(second))
        release.set()
        thread.join(10)
    check(len(launched) == 1, "the first click started Ollama once", str(launched))
    api.ollama_status = real_status
    check(api._ollama_starting is False, "and the guard is released")

    # closing the window
    api, cfg_path = _mygame_api("b22c")
    killed.clear()
    api._kill_pid = lambda pid: killed.append(pid) or [pid]
    api._ollama_proc = FakeProc()
    timer = threading.Timer(60, lambda: None)
    timer.daemon = True
    timer.start()
    api._unload_timer = timer
    generation = api._unload_generation
    api._bridge_job.start(lambda stop: stop.wait(30), info={"slug": "mygame", "mode": "translating"})
    api._shutdown()
    check(killed == [31337], "closing the window ends the Ollama the app started", str(killed))
    check(api._unload_timer is None and timer.finished.is_set(), "the retry timer of the unloads is cancelled")
    check(api._unload_generation > generation, "a callback already waiting for the lock does nothing")
    check(not api._bridge_job.running, "and the bridge job is stopped")

    # ... unless a game opened by the shortcut is still using it
    api, cfg_path = _mygame_api("b22d")
    killed.clear()
    api._kill_pid = lambda pid: killed.append(pid) or [pid]
    api._ollama_proc = FakeProc()
    with patch.object(play_state, "is_running", lambda pid: True):
        marker = play_state.write("mygame", 4321, 8888, "translating", config_file=cfg_path)
        api._shutdown()
        os.remove(marker)
    check(killed == [], "with a play process alive, the Ollama is left running", str(killed))

    # ... or a play process this window just launched, whose marker is not there yet
    api, cfg_path = _mygame_api("b22e")
    killed.clear()
    api._kill_pid = lambda pid: killed.append(pid) or [pid]
    api._ollama_proc = FakeProc()
    api._play_processes["mygame"] = FakeProc()
    api._shutdown()
    check(killed == [], "a play process launched by this window counts as playing even before its marker", str(killed))

    # the app's own Ollama on a URL that now points to another machine: its models are not unloaded there
    api, cfg_path = _mygame_api("b22f")
    ollama, calls = fake_server(["m1"])
    api._ollama = ollama
    api._kill_pid = lambda pid: [pid]
    api._ollama_proc = FakeProc()
    api.ollama_stop("http://192.168.1.50:11434/api/generate")
    check(not any(path == "/api/generate" for _url, path, _payload in calls),
          "nothing is unloaded on a remote server even when the app has a local process", str(calls))


def check_scan_follows_more_and_deep_timeout() -> None:
    """IM5: the mod runs the batches; more=1 is "scanning", more=0 its last batch. Deep scans wait longer.

    IM21: the trigger the game never took is deleted on the timeout."""
    import time  # noqa: PLC0415

    api, _cfg_path = _mygame_api("i18")
    images = api._images_dir("mygame")
    os.makedirs(images, exist_ok=True)
    scan_now = os.path.join(images, "scan.now")

    def write_status(number: int, count: int, deep: int = 0, more: int = 0) -> None:
        with open(os.path.join(images, "scan.status"), "w", encoding="utf-8") as fh:
            fh.write("\n".join([f"id={number}", f"count={count}", f"deep={deep}", f"more={more}", ""]))

    def start(deep: bool = False, age: float = 0.0, last_id: int | None = None) -> None:
        with api._lock:
            api._game_images("mygame").scan.update({
                "state": "waiting", "deep": deep, "total": 0, "last_id": last_id,
                "changed": time.time() - age,
            })

    start()
    write_status(1, 0, more=1)
    scan = api._images_track_scan(images, "mygame")
    check(scan["state"] == "scanning" and not os.path.isfile(scan_now),
          "0 captured but more left: still scanning, and the next batch is the mod's job", str(scan))
    write_status(2, 5, more=1)
    scan = api._images_track_scan(images, "mygame")
    check(scan["total"] == 5 and scan["state"] == "scanning" and not os.path.isfile(scan_now),
          "a batch with textures counts and goes on", str(scan))
    write_status(3, 2, more=0)
    scan = api._images_track_scan(images, "mygame")
    check(scan["state"] == "done" and scan["total"] == 7 and not os.path.isfile(scan_now),
          "the last batch (more=0) counts and ends the scan", str(scan))

    start(age=api.SCAN_TIMEOUT_S + 1, last_id=3)
    with open(scan_now, "w", encoding="utf-8") as fh:
        fh.write("1\n")
    check(api._images_track_scan(images, "mygame")["state"] == "timeout", "a normal scan times out after 30 s")
    check(not os.path.isfile(scan_now), "the trigger the game never took is deleted")
    start(deep=True, age=api.SCAN_TIMEOUT_S + 1, last_id=3)
    check(api._images_track_scan(images, "mygame")["state"] == "waiting", "a deep scan is still waiting at 31 s")
    start(deep=True, age=api.DEEP_SCAN_TIMEOUT_S + 1, last_id=3)
    check(api._images_track_scan(images, "mygame")["state"] == "timeout", "a deep scan times out after 120 s")


def check_images_per_game() -> None:
    """I8 / D10: every game has its own image worker, scan state and log; whoever runs the bridge runs the worker."""
    from uetl import image_translate, play_state  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, cfg_path = _mygame_api("i8")
    other_root = os.path.join(TMP, "i8", "other")
    other_exe = make_game(other_root, "OtherGame", "Other-Win64-Shipping.exe")
    with config.edit(cfg_path) as cfg:
        config.add_game(cfg, "other", {
            "game_exe": other_exe, "process": "Other-Win64-Shipping.exe", "engine": "5.2",
            "store": os.path.join(other_root, "profiles", "other", "translations.json"),
            "lang": "en",
        }, make_current=False)
    for slug in ("mygame", "other"):
        mod = api._mod_dir(slug)
        os.makedirs(os.path.join(mod, "scripts"), exist_ok=True)
        with open(os.path.join(mod, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
            fh.write("-- mod")

    running: dict[str, threading.Event] = {}
    started: list[str] = []

    def fake_watch(mod_dir, store_path, translator, source_lang, target_lang, stop, **kwargs):
        slug = "other" if "OtherGame" in mod_dir else "mygame"
        started.append(slug)
        running[slug] = stop
        stop.wait(30)
        return "stop"

    with patch.object(image_translate, "watch", fake_watch), patch.object(api_mod, "list_processes", lambda: []):
        a = api.images_enable(True, "mygame")
        b = api.images_enable(True, "other")
        check(a.get("ok") is True and b.get("ok") is True, "images turn on for two games", f"{a.get('error')} {b.get('error')}")
        check(_wait_until(lambda: sorted(started) == ["mygame", "other"]),
              "each game has its own worker running", str(started))
        check(api.images_state("mygame")["running"] and api.images_state("other")["running"],
              "both report running")
        check(api._game_images("mygame") is not api._game_images("other")
              and api._game_images("mygame").scan is not api._game_images("other").scan
              and api._game_images("mygame").log is not api._game_images("other").log,
              "scan state and log are per game")
        api._game_images("mygame").log.append("only in mygame")
        check(all("only in mygame" not in line for line in api.images_state("other")["log"]),
              "the log of one game does not show in the other")

        r = api.images_scan("other")
        check(r.get("ok") is True and api._game_images("mygame").scan["state"] == "idle"
              and api._game_images("other").scan["state"] in ("waiting", "scanning", "idle"),
              "scanning one game does not touch the other's scan", str(r.get("scan")))
        check(api._game_images("mygame").scan["seq"] == 0 and api._game_images("other").scan["seq"] == 1,
              "the scan counters are separate")

        # turning one off leaves the other alone
        api.images_enable(False, "mygame")
        check(_wait_until(lambda: not api.images_state("mygame")["running"]), "one game's worker stops")
        check(api.images_state("other")["running"], "the other one keeps running")

        # a retranslation of one game does not stop the other game's scan
        entered, release = threading.Event(), threading.Event()

        def slow_process(*args, **kwargs):
            entered.set()
            release.wait(10)
            return {}

        api.images_enable(True, "mygame")
        with patch.object(image_translate, "process_requests", slow_process):
            r = api.images_retranslate("mygame")
            check(r.get("ok") is True and entered.wait(10), "a retranslation of one game starts", str(r))
            check(api.images_state("mygame")["retranslating"] and not api.images_state("other")["retranslating"],
                  "only that game is retranslating")
            r = api.images_scan("other")
            check(r.get("ok") is True, "the other game can still be scanned", str(r))
            r = api.images_scan("mygame")
            check(r.get("ok") is False and "re-translation" in r.get("error", ""),
                  "while the same game cannot", str(r))
            release.set()
            api._game_images("mygame").retranslate.join(timeout=10)

        # D10: whoever runs a game's bridge also runs its image worker
        api.images_enable(False, "other")
        _wait_until(lambda: not api.images_state("other")["running"])
        started.clear()
        with open(os.path.join(api._mod_dir("other"), "images", "enabled"), "w", encoding="utf-8") as fh:
            fh.write("1\n")
        api.GAME_WATCH_SECONDS = 60
        api._make_translator = lambda cfg, slug, **_kw: _SlowTranslator(release_at_once=True)
        r = api.bridge_start("other", collect_only=True)
        check(r.get("ok") is True and not _wait_until(lambda: "other" in started, 0.5),
              "an 'only collect' bridge does not start the image worker (it would use the AI)", str(r))
        api.bridge_stop()
        r = api.bridge_start("other")
        check(r.get("ok") is True and _wait_until(lambda: "other" in started),
              "bridge_start also starts the image worker of its game when images are on", str(r))
        api.bridge_stop()
        api._game_images("other").worker.stop(timeout=5)

        # changing the image backend leaves the worker running (it follows the setting by itself)
        started.clear()
        api._images_start_worker("other")
        _wait_until(lambda: "other" in started)
        r = api.images_set_backend("google", "", "other")
        check(r.get("ok") is True and api.images_state("other")["running"],
              "images_set_backend does not stop the worker", str(r.get("error")))
        api._game_images("other").worker.stop(timeout=5)

        # "off, then on" while a slow batch still runs: the new worker starts when the old one ends
        gate = threading.Event()
        slow_started: list[int] = []

        def slow_watch(mod_dir, store_path, translator, source_lang, target_lang, stop, **kwargs):
            slow_started.append(1)
            gate.wait(20)  # a batch that does not look at the stop signal until it is done
            return "stop"

        with patch.object(image_translate, "watch", slow_watch):
            api._images_start_worker("other")
            _wait_until(lambda: len(slow_started) == 1)
            api._game_images("other").worker.stop(timeout=0)  # "off": asked, the batch is still running
            threading.Timer(0.3, gate.set).start()
            came_back = api._images_start_worker("other")  # "on"
            check(came_back is True and _wait_until(lambda: len(slow_started) == 2),
                  "a worker asked to start while the old one finishes its batch starts after it", str(slow_started))
            api._game_images("other").worker.stop(timeout=5)

        # a profile that is being removed gets no image work and no translation
        api._profile_ops.add("other")
        refused = [api.images_enable(True, "other"), api.images_scan("other"), api.images_retranslate("other"),
                   api.translate_pending("other")]
        api._profile_ops.discard("other")
        check(all(r.get("ok") is False and "being changed" in r.get("error", "") for r in refused),
              "images and translations refuse a profile that is being removed", str(refused))
        check(api._images_start_worker("other") is True, "and it is free again afterwards")
        api._game_images("other").worker.stop(timeout=5)

        # the interface's own worker steps aside when the play process of its game appears
        stepped: list[str] = []

        def cycling_watch(mod_dir, store_path, translator, source_lang, target_lang, stop, **kwargs):
            while not stop.is_set():
                kwargs["on_cycle"](os.path.join(mod_dir, "images"))
                stop.wait(0.02)
            stepped.append("stopped")
            return "stop"

        with patch.object(image_translate, "watch", cycling_watch), \
                patch.object(play_state, "is_running", lambda pid: True), \
                patch.object(api_mod, "is_running", lambda pid: True):
            api._images_start_worker("other")
            _wait_until(lambda: api.images_state("other")["running"])
            marker = play_state.write("other", 4321, 9998, "translating", config_file=cfg_path)
            check(_wait_until(lambda: stepped == ["stopped"]),
                  "the worker of the interface stops by itself when a play process serves its game", str(stepped))
            os.remove(marker)

        # ... and launching the game from the interface stops it before the play process starts
        started.clear()
        import subprocess as sp  # noqa: PLC0415

        class FakePlay:
            pid = 55

            def poll(self):
                return None

        api._images_start_worker("other")
        _wait_until(lambda: "other" in started)
        with patch.object(sp, "Popen", lambda *a, **k: FakePlay()):
            r = api.launch_game("other")
        check(r.get("ok") is True and not api.images_state("other")["running"],
              "launch_game stops this window's image worker of the game", f"{r}")

        # ... but not when the play process of that game already runs it
        started.clear()
        with patch.object(play_state, "is_running", lambda pid: True), patch.object(api_mod, "is_running", lambda pid: True):
            marker = play_state.write("other", 4321, 9999, "translating", config_file=cfg_path)
            check(api._images_start_worker("other") is False and started == [],
                  "the interface starts no second image worker for a game the play process serves")
            os.remove(marker)
        for state in list(api._images.values()):
            state.worker.stop(timeout=5)
            state.retranslate.stop(timeout=5)


def check_external_marker_liveness() -> None:
    """B26: a marker whose play process Windows will not describe stays; one whose process is gone is removed."""
    from uetl import play_state  # noqa: PLC0415
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, cfg_path = _mygame_api("b26")
    unknown = play_state.write("mygame", 11, 22, "translating", config_file=cfg_path)
    with patch.object(play_state, "is_running", lambda pid: None), patch.object(api_mod, "is_running", lambda pid: None):
        found = api._external_bridges()
    check("mygame" in found and os.path.isfile(unknown),
          "a play process Windows will not describe still counts, and its marker stays", str(found))
    with patch.object(play_state, "is_running", lambda pid: False), patch.object(api_mod, "is_running", lambda pid: False):
        found = api._external_bridges()
    check(found == {} and not os.path.isfile(unknown), "a play process that is gone does not, and its marker is removed", str(found))
    alive = play_state.write("mygame", 11, 22, "collect only", config_file=cfg_path)
    with patch.object(play_state, "is_running", lambda pid: pid == 22), patch.object(api_mod, "is_running", lambda pid: pid == 22):
        found = api._external_bridges()
    check(found == {} and os.path.isfile(alive), "a game that already closed is not served any more, its play removes the marker")
    os.remove(alive)


def check_opus_download_job() -> None:
    """The Opus-MT download is a job: a cancelled run does not leave its event set for the next one."""
    from uetl.gui import api as api_mod  # noqa: PLC0415

    api, _ = _mygame_api("opusjob")
    with config.edit(api.config_path) as cfg:
        cfg["games"]["mygame"]["source_lang"] = "ja"
    api._opus_model_dir = lambda source_lang="ja", target_lang="en": os.path.join(TMP, "opusjob", "model")
    seen: list[threading.Event] = []
    entered = threading.Event()

    def fake_download(directory, progress=None, cancel_event=None, source_lang="ja", target_lang="en"):
        seen.append(cancel_event)
        entered.set()
        cancel_event.wait(10)
        if cancel_event.is_set():
            raise api_mod.opus_model.ModelDownloadCancelled("cancelled")

    with patch.object(api_mod.opus_model, "download_model", fake_download), \
            patch.object(api_mod.opus_model, "is_model_installed", lambda *a, **k: False):
        r = api.opus_download_model("mygame")
        check(r.get("ok") is True and entered.wait(10), "the download starts", str(r))
        r = api.opus_download_model("mygame")
        check(r.get("ok") is False and "already running" in r.get("error", ""), "a second one is refused", str(r))
        r = api.opus_cancel_download()
        check(r.get("ok") is True, "cancel is accepted", str(r))
        check(_wait_until(lambda: not api._opus_job.running), "the cancelled run ends")
        check(api.opus_model_status("mygame").get("status") in ("cancelled", "not_installed"),
              "and is reported as cancelled", str(api.opus_model_status("mygame").get("status")))
        entered.clear()
        r = api.opus_download_model("mygame")
        check(r.get("ok") is True and entered.wait(10), "the next download starts", str(r))
        check(len(seen) == 2 and seen[0] is not seen[1] and seen[0].is_set() and not seen[1].is_set(),
              "with an event of its own: the old (set) one is not reused", str([e.is_set() for e in seen]))
        api.opus_cancel_download()
        api._opus_job.join(timeout=10)


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(TMP, exist_ok=True)
    # AP1: the Api probes a local Ollama port before asking it. These checks fake the HTTP answers
    # (urlopen) with no server listening, so the probe says every local address answers;
    # tests/test_gui_api.py covers the real probe.
    ollama_admin.listening_address = _fake_listening_address

    exe = make_game(os.path.join(TMP, "Sakura"), "SakuraGame", "Sakura-Win64-Shipping.exe")
    cfg_path = os.path.join(TMP, "uetl.config.json")
    store_abs = os.path.join(TMP, "profiles", "sakura", "translations.json")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(cfg, "sakura", {
        "game_exe": exe,
        "process": "Sakura-Win64-Shipping.exe",
        "engine": "5.2",
        "store": store_abs,
        "lang": "en",
    })
    config.save(cfg_path, cfg)
    api = Api(cfg_path)

    print("== 1. list_games ==")
    r = api.list_games()
    check(r["ok"], "ok", str(r.get("error")))
    check(len(r["games"]) == 1 and r["games"][0]["slug"] == "sakura", "profile listed", str(r["games"]))
    check(r["games"][0]["current"] is True, "marked as current")
    check(r["native_names"]["ja"] == "日本語" and r["native_names"]["zh-CN"] == "简体中文",
          "native language names are exposed for the picker", str(r.get("native_names")))
    pair_codes = {(pair["source"], pair["target"]) for pair in r["offline_pairs"]}
    check(pair_codes == {("ja", "en"), ("zh-CN", "en"), ("ko", "en"), ("en", "zh-CN"), ("en", "ja")},
          "offline pairs list every pinned model", str(sorted(pair_codes)))
    check(all(pair["size_bytes"] > 0 for pair in r["offline_pairs"]),
          "every offline pair reports its download size", str(r["offline_pairs"]))
    check(r["games"][0]["source_lang"] == "ja" and r["games"][0]["lang"] == "en",
          "new profiles default to Japanese -> English")
    check(api.set_game_source_language("sakura", "zh-CN")["ok"], "source language can be changed")
    check(api.set_game_language("sakura", "ja")["ok"], "Japanese is available as a target language")
    configured_game = api.list_games()["games"][0]
    check(configured_game["source_lang"] == "zh-CN" and configured_game["lang"] == "ja",
          "source and target languages persist per profile")
    check(not api.set_game_source_language("sakura", "pt-BR")["ok"],
          "unsupported source language is rejected")
    api.set_game_source_language("sakura", "ja")
    api.set_game_language("sakura", "en")

    print("== 2. detect (exe and folder) ==")
    r = api.detect(exe)
    check(r["ok"] and r["project"] == "SakuraGame", "detect by .exe", str(r))
    r2 = api.detect(os.path.join(TMP, "Sakura"))
    check(r2["ok"] and os.path.normcase(r2["exe"]) == os.path.normcase(exe), "detect by folder", str(r2))
    check(r2["known"] == "sakura", "recognizes an already registered game", r2.get("known"))
    check(api.detect(os.path.join(TMP, "does-not-exist"))["ok"] is False, "an invalid path fails")

    print("== 3. settings round-trip ==")
    check(api.get_settings().get("backend") == "ollama",
          "an existing config keeps its translator (Ollama here); only a new one starts with Google")
    api.set_settings({"url": "http://127.0.0.1:9999", "model": "test:1b", "batch": 2,
                      "glossary": {"桜": "Blossom"}, "style": "epoca", "backend": "opus_mt"})
    s = api.get_settings()
    check(s["model"] == "test:1b" and s["batch"] == 2, "model and batch saved", str(s["batch"]))
    check(s["backend"] == "opus_mt", "offline backend saved")
    check(s["glossary"].get("桜") == "Blossom", "glossary saved", str(s["glossary"]))
    check("suggested" in s and any("HauhauCS" in m for m in s["suggested"]), "suggests the models of the 4 tiers")
    check(s["style"] == "epoca" and s["style_game"] == "sakura", "style saved on the current game", str(s.get("style")))
    raw = json.load(open(api.config_path, encoding="utf-8"))
    check(raw["games"]["sakura"].get("style") == "epoca", "style stays in the game's profile",
          str(raw["games"]["sakura"]))
    tiers = api.model_tiers()
    check(tiers["ok"] and [t["id"] for t in tiers["tiers"]] == ["extra_light", "light", "medium", "full"],
          "model_tiers lists the 4 tiers", str(tiers.get("tiers")))
    check(all("gguf" not in t for t in tiers["tiers"]), "model_tiers does not expose internal details")
    api.set_settings({"batch": "6", "num_ctx": "8192.0", "num_predict": 2048.0, "timeout": "300", "temperature": "0.5"})
    typed = json.load(open(api.config_path, encoding="utf-8"))["api"]
    check(all(type(typed[k]) is int for k in ("batch", "num_ctx", "num_predict")) and typed["batch"] == 6
          and typed["num_ctx"] == 8192 and typed["num_predict"] == 2048,
          "batch, num_ctx and num_predict stay integers in the config", str({k: typed[k] for k in ("batch", "num_ctx", "num_predict")}))
    check(all(type(typed[k]) is float for k in ("timeout", "temperature")) and typed["timeout"] == 300.0
          and typed["temperature"] == 0.5, "timeout and temperature stay floats",
          str({k: typed[k] for k in ("timeout", "temperature")}))
    api.set_settings({"batch": "abc", "temperature": ""})
    kept = json.load(open(api.config_path, encoding="utf-8"))["api"]
    check(kept["batch"] == 6 and kept["temperature"] == 0.5, "a value that is not a number keeps the previous one", str(kept))
    api.set_settings({"batch": 2})
    check(api.set_settings({"backend": "invalid"})["ok"] is False, "unknown backend rejected")
    check(api.set_settings({"backend": "google"})["ok"], "Google web backend accepted")
    check(api.get_settings()["backend"] == "google", "Google backend saved")
    api.set_settings({"backend": "ollama"})

    print("== 3a. a setter does not erase what another writer saved in the config ==")
    real_load = config.load
    race = {"fired": False, "thread": None}

    def racy_load(path):
        loaded = real_load(path)
        if not race["fired"]:
            race["fired"] = True

            def outside():  # the play process / CLI saving while the GUI is between read and write
                with config.edit(api.config_path) as other:
                    other["saved_by_someone_else"] = "kept"

            race["thread"] = threading.Thread(target=outside)
            race["thread"].start()
            race["thread"].join(timeout=0.5)
        return loaded

    with patch.object(config, "load", racy_load):
        r = api.set_game_language("sakura", "ja")
    race["thread"].join(timeout=10)
    with open(api.config_path, encoding="utf-8") as fh:
        raw = json.load(fh)
    check(r["ok"] and raw["games"]["sakura"]["lang"] == "ja", "the setter saved its own change", str(r))
    check(raw.get("saved_by_someone_else") == "kept", "the key saved from outside is still in the config",
          str(sorted(raw)))
    check(os.path.isfile(api.config_path + ".lock"), "the lock sits next to the config")
    api.set_game_language("sakura", "en")
    with config.edit(api.config_path) as cleanup:
        cleanup.pop("saved_by_someone_else", None)

    print("== 3b. unloads the previous Ollama model ==")
    from uetl.gui import api as api_mod

    original_ollama = api._ollama
    original_process_list = api_mod.list_processes
    api_before_unload_test = dict(config.load(cfg_path).get("api") or {})
    loaded_model = {"name": "old:latest"}
    unload_calls: list[tuple[str, dict | None]] = []

    def fake_unload_ollama(url: str, path: str, payload: dict | None = None, timeout: float = 6.0):
        if not url.endswith("/api/generate"):
            raise AssertionError(url)
        if timeout <= 0:
            raise AssertionError(timeout)
        unload_calls.append((path, payload))
        if path == "/api/ps":
            return {"models": [loaded_model.copy()] if loaded_model["name"] else []}
        if path == "/api/generate":
            return {"done": True}
        raise AssertionError(path)

    api._ollama = fake_unload_ollama
    api_mod.list_processes = lambda: []
    try:
        cfg = config.load(cfg_path)
        cfg["api"].update({
            "backend": "ollama",
            "url": "http://127.0.0.1:11434/api/generate",
            "model": "old:latest",
        })
        config.save(cfg_path, cfg)
        changed = api.set_settings({"model": "new:latest"})
        check(changed["ok"] and changed["unload_state"] == "unloaded",
              "unloads the old model on switching", str(changed))
        check(unload_calls == [
            ("/api/ps", None),
            ("/api/generate", {"model": "old:latest", "keep_alive": 0}),
        ], "confirms it was loaded before asking for unload", str(unload_calls))

        unload_calls.clear()
        loaded_model["name"] = ""
        missing = api.set_settings({"model": "third:latest"})
        check(missing["ok"] and missing["unload_state"] == "not_loaded",
              "does not try to load a model that is no longer in memory", str(missing))
        check([path for path, _payload in unload_calls] == ["/api/ps"],
              "a model that is absent gets no unload request", str(unload_calls))

        # Server off: nothing is loaded, so there is nothing to unload
        # and no reason to warn the user.
        def dead_ollama(url: str, path: str, payload: dict | None = None, timeout: float = 6.0):
            raise RuntimeError(
                "<urlopen error [WinError 10061] Nenhuma conexao pode ser feita porque a "
                "maquina de destino as recusou ativamente>"
            )

        api._ollama = dead_ollama
        cfg = config.load(cfg_path)
        cfg["api"].update({"backend": "ollama", "url": "http://127.0.0.1:11434/api/generate",
                           "model": "offline:latest"})
        config.save(cfg_path, cfg)
        stopped = api.set_settings({"backend": "opus_mt"})
        check(stopped["ok"] and stopped.get("warning") == "",
              "server off raises no unload warning", str(stopped))
        check(stopped.get("unload_state") in ("not_loaded", "unchanged"),
              "server off treats the model as not loaded", str(stopped))
        again = api.set_settings({"batch": 6})
        check(again.get("warning") == "",
              "an unload request does not stay pending for the next action", str(again))
        api._ollama = fake_unload_ollama

        cfg = config.load(cfg_path)
        cfg["api"].update({
            "backend": "ollama",
            "url": "http://127.0.0.1:11434/v1",
            "model": "compatible:latest",
        })
        config.save(cfg_path, cfg)
        unload_calls.clear()
        compatible = api.set_settings({"model": "compatible-next:latest"})
        check(compatible["ok"] and compatible["unload_state"] == "unsupported",
              "does not send an Ollama unload to an OpenAI-compatible endpoint", str(compatible))
        check(unload_calls == [], "a compatible endpoint gets neither /api/ps nor /api/generate",
              str(unload_calls))

        cfg = config.load(cfg_path)
        cfg["api"].update({
            "url": "http://127.0.0.1:11434/api/generate",
            "model": "game-old:latest",
        })
        config.save(cfg_path, cfg)
        loaded_model["name"] = "game-old:latest"
        game_running = {"value": True}
        api_mod.list_processes = lambda: (
            [type("Process", (), {"name": "Sakura-Win64-Shipping.exe"})()]
            if game_running["value"] else []
        )
        unload_calls.clear()
        during_game = api.set_settings({"model": "game-new:latest"})
        check(during_game["ok"] and during_game["unload_state"] == "pending",
              "keeps the old model while the game is open", str(during_game))
        check(unload_calls == [], "does not unload a model the game is using", str(unload_calls))
        game_running["value"] = False

        class _NextGameTranslator:
            uses_ollama = True
            url = "http://127.0.0.1:11434/api/generate"
            model = "game-new:latest"

        with api._using_translator(_NextGameTranslator()):
            pass
        check(unload_calls == [
            ("/api/ps", None),
            ("/api/generate", {"model": "game-old:latest", "keep_alive": 0}),
        ], "rechecks and unloads on the next call after the game closes", str(unload_calls))

        cfg = config.load(cfg_path)
        cfg["api"]["model"] = "busy:latest"
        config.save(cfg_path, cfg)
        loaded_model["name"] = "busy:latest"
        unload_calls.clear()

        class _BusyTranslator:
            uses_ollama = True
            url = "http://127.0.0.1:11434/api/generate"
            model = "busy:latest"

        with api._using_translator(_BusyTranslator()):
            deferred = api.set_settings({"model": "next:latest"})
            check(deferred["ok"] and deferred["unload_state"] == "pending",
                  "defers the unload while a translation is active", str(deferred))
            check(unload_calls == [], "does not interrupt the active request", str(unload_calls))
        check(unload_calls == [
            ("/api/ps", None),
            ("/api/generate", {"model": "busy:latest", "keep_alive": 0}),
        ], "unloads the old model when the translation finishes", str(unload_calls))

        class _OfflineTranslator:  # Opus-MT used to inherit a url and so looked like an Ollama user
            uses_ollama = False
            url = "http://127.0.0.1:11434/api/generate"
            model = "opus-mt"

        with api._using_translator(_OfflineTranslator()):
            check(api._active_ollama_calls == 0, "an offline translator does not count as Ollama use",
                  str(api._active_ollama_calls))
        with api._using_translator(_BusyTranslator()):
            check(api._active_ollama_calls == 1, "an Ollama translator counts as use",
                  str(api._active_ollama_calls))
    finally:
        api._ollama = original_ollama
        api_mod.list_processes = original_process_list
        cfg = config.load(cfg_path)
        cfg["api"] = api_before_unload_test
        config.save(cfg_path, cfg)

    original_model_dir = api._opus_model_dir

    def fake_opus_model_dir(source_lang="ja", target_lang="en"):
        return os.path.join(TMP, f"offline-model-{source_lang}-{target_lang}")

    api._opus_model_dir = fake_opus_model_dir
    try:
        model_status = api.opus_model_status()
        check(model_status["ok"] and not model_status["installed"], "offline model status without download")
        api.set_game_source_language("sakura", "zh-CN")
        paired_status = api.opus_model_status()
        check(
            paired_status["ok"]
            and paired_status["source_lang"] == "zh-CN"
            and paired_status["target_lang"] == "en"
            and paired_status["model_dir"] == os.path.join(TMP, "offline-model-zh-CN-en"),
            "offline status uses the profile's language pair",
            str(paired_status),
        )
        api.set_game_source_language("sakura", "en")
        api.set_game_language("sakura", "ko")
        unsupported_status = api.opus_model_status()
        check(
            not unsupported_status["ok"] and "English -> Korean" in unsupported_status["error"],
            "offline status explains unsupported pairs",
            str(unsupported_status),
        )
    finally:
        api._opus_model_dir = original_model_dir
        api.set_game_source_language("sakura", "ja")
        api.set_game_language("sakura", "en")

    print("== 3c. UI language ==")
    sistema = languages.system_ui_language()
    check(sistema in languages.UI_LANGUAGES, "the system language falls on a supported language", sistema)
    primeira_vez = os.path.join(TMP, "first-run.json")
    primeira = config.load(primeira_vez)
    check(primeira.get("ui_lang") == sistema,
          "first run uses the system language", str(primeira.get("ui_lang")))
    primeira["ui_lang"] = "it"
    config.save(primeira_vez, primeira)
    check(config.load(primeira_vez).get("ui_lang") == "it",
          "the user's choice beats detection", str(config.load(primeira_vez).get("ui_lang")))
    check(api.set_settings({"ui_lang": "ja"})["ok"] is False,
          "a language without a UI translation is rejected")
    check(api.set_settings({"ui_lang": "pt-BR"})["ok"], "UI language saved")
    check(api.get_settings().get("ui_lang") == "pt-BR", "ui_lang comes back in get_settings")
    api.set_settings({"ui_lang": "en"})

    print("== 3c2. first run translates with Google; an existing config never changes translator ==")
    new_cfg = os.path.join(TMP, "first-run-backend.json")
    check(config.load(new_cfg)["api"]["backend"] == "google",
          "a config that does not exist yet starts with Google")
    with config.edit(new_cfg) as cfg_new:
        cfg_new["ui_lang"] = "en"
    with open(new_cfg, encoding="utf-8") as fh:
        saved_backend = json.load(fh)["api"]["backend"]
    check(saved_backend == "google", "the first save writes backend google to the file", saved_backend)
    check(Api(os.path.join(TMP, "first-run-api.json")).get_settings().get("backend") == "google",
          "the app on a new config reports Google")
    for name, data, expected in (
        ("no-backend.json", {"api": {"url": "http://127.0.0.1:11434/api/generate"}}, "ollama"),
        ("no-api.json", {"games": {}}, "ollama"),
        ("ollama.json", {"api": {"backend": "ollama"}}, "ollama"),
        ("opus.json", {"api": {"backend": "opus_mt"}}, "opus_mt"),
    ):
        path = os.path.join(TMP, name)
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        got = config.load(path)["api"]["backend"]
        check(got == expected, f"an existing {name} stays on {expected}", got)

    print("== 3c3. Simple / Advanced (easy mode 7.1): everyone starts in Simple, the choice is kept ==")
    first_mode = Api(os.path.join(TMP, "first-run-mode.json")).get_settings()
    check(first_mode.get("ui_mode") == "simple" and first_mode.get("ui_mode_saved") is True,
          "a new config is in Simple and has nothing to announce", str(first_mode.get("ui_mode")))
    new_mode_cfg = os.path.join(TMP, "first-run-mode-saved.json")
    with config.edit(new_mode_cfg) as cfg_new:
        cfg_new["ui_lang"] = "en"
    with open(new_mode_cfg, encoding="utf-8") as fh:
        saved_mode = json.load(fh).get("ui_mode")
    check(saved_mode == "simple", "the first save of a new config writes ui_mode simple", str(saved_mode))
    old_mode_cfg = os.path.join(TMP, "mode-old.json")
    with open(old_mode_cfg, "w", encoding="utf-8") as fh:
        json.dump({"games": {"g": {"game_exe": "C:/g/G.exe", "store": "profiles/g/translations.json"}},
                   "current": "g", "api": {"backend": "google"}}, fh)
    old_api = Api(old_mode_cfg)
    before_mode = old_api.get_settings()
    check(before_mode.get("ui_mode") == "simple" and before_mode.get("ui_mode_saved") is False,
          "a config from before the modes (no key) opens in Simple and says it was not saved",
          str((before_mode.get("ui_mode"), before_mode.get("ui_mode_saved"))))
    # Another save of that config must not write the key for it (the notice would never show).
    check(old_api.set_settings({"ui_lang": "de"})["ok"], "an unrelated setting is saved")
    with config.edit(old_mode_cfg) as cfg_old:
        cfg_old["games"]["g"]["last_used"] = 1
    check(old_api.get_settings().get("ui_mode_saved") is False and "ui_mode" not in json.load(
        open(old_mode_cfg, encoding="utf-8")), "other saves leave the key out until the window saves the mode")
    with open(old_mode_cfg, encoding="utf-8") as fh:
        before_bad = fh.read()
    bad_mode = old_api.set_settings({"ui_mode": "expert", "ui_lang": "fr"})
    with open(old_mode_cfg, encoding="utf-8") as fh:
        after_bad = fh.read()
    check(bad_mode["ok"] is False and before_bad == after_bad,
          "an unknown mode is refused and nothing of the call is saved", str(bad_mode))
    check(old_api.set_settings({"ui_mode": "advanced"})["ok"], "the Advanced mode is saved")
    again_mode = Api(old_mode_cfg).get_settings()
    check(again_mode.get("ui_mode") == "advanced" and again_mode.get("ui_mode_saved") is True
          and config.load(old_mode_cfg)["ui_mode"] == "advanced",
          "a new load gives Advanced back (the next opening keeps it)", str(again_mode.get("ui_mode")))
    with config.edit(old_mode_cfg) as cfg_old:
        cfg_old["ui_mode"] = "weird"
    check(Api(old_mode_cfg).get_settings().get("ui_mode") == "simple", "a mode written by hand that is unknown reads as Simple")

    print("== 3d. Google backend (no network) ==")
    from uetl import google_web

    original_fetch = google_web.GoogleWebTranslator._http_fetch
    google_web.GoogleWebTranslator._http_fetch = lambda self, text: json.dumps(
        [[["T:" + text, text, None, None, 10]], None, "ja"]
    )
    try:
        cfg_google = config.load(cfg_path)
        cfg_google["api"]["backend"] = "google"
        config.save(cfg_path, cfg_google)
        frase = api.test_phrase("ゲームを開始する")
        check(frase["ok"], "test_phrase answers with the Google backend", str(frase.get("error")))
        check(frase.get("translation") == "T:ゲームを開始する",
              "test_phrase uses the endpoint's answer", str(frase.get("translation")))
        check(frase.get("lang") == "English",
              "test_phrase gives the target language spelled out", str(frase.get("lang")))
        check(api.set_settings({"backend": "google"})["ok"], "Google backend accepted by the API")
        check(api.status("sakura").get("vram", {}).get("ok") is False,
              "the Google backend does not query the VRAM")
    finally:
        google_web.GoogleWebTranslator._http_fetch = original_fetch
        cfg_google = config.load(cfg_path)
        cfg_google["api"]["backend"] = "ollama"
        config.save(cfg_path, cfg_google)

    print("== 4. translations (entries / update_entry) ==")
    store_path = api._store_path("sakura")
    os.makedirs(os.path.dirname(store_path), exist_ok=True)
    # cache.lua is written only into a mod folder that already exists (the installer creates it)
    os.makedirs(api._mod_dir("sakura"), exist_ok=True)
    from uetl.store import Store

    st = Store.load(store_path)
    st.ensure("ゲームを開始する")
    st.ensure("設定")
    st.save()
    e = api.entries("sakura")
    check(e["ok"] and e["total"] == 2, "lists 2 entries", str(e.get("total")))
    pend = api.entries("sakura", "pending")
    check(pend["total"] == 2, "pending filter")
    alvo = e["rows"][0]
    u = api.update_entry("sakura", alvo["id"], "Start Game")
    check(u["ok"], "update_entry ok", str(u.get("error")))
    e2 = api.entries("sakura", "translated")
    check(e2["total"] == 1, "translated filter after editing", str(e2["total"]))
    check(os.path.isfile(os.path.join(api._mod_dir("sakura"), "cache.lua")), "cache.lua exported on edit")

    print("== 4b. translate_entry (retranslate one line, without saving) ==")

    class _FakeTranslator:
        model = "fake"
        target_lang = "English"

        def translate_batch(self, items):
            return {items[0]["id"]: "FAKE: " + items[0]["source"]}

    original_make = api._make_translator
    api._make_translator = lambda *a, **kw: _FakeTranslator()
    try:
        pendente = api.entries("sakura", "pending")["rows"][0]
        t = api.translate_entry("sakura", pendente["id"])
        check(t["ok"], "translate_entry ok", str(t.get("error")))
        check((t.get("translation") or "").startswith("FAKE:"), "returned the translation", str(t.get("translation")))
        check("seconds" in t and "lang" in t, "includes time and language")
        depois = {e["id"]: e for e in api.entries("sakura", "all")["rows"]}
        check(depois[pendente["id"]]["target"] == "", "did NOT save automatically",
              repr(depois[pendente["id"]]["target"]))
        check(api.translate_entry("sakura", "does-not-exist")["ok"] is False, "an invalid id fails")
    finally:
        api._make_translator = original_make

    print("== 4c. suggest_style / retranslate with force ==")

    class _FakeStyleTranslator:
        model = "fake"
        target_lang = "English"
        style = "old style"

        def __init__(self):
            self.lines = []

        def suggest_style(self, lines):
            self.lines = list(lines)
            return "Short period drama, polite heroine."

        def translate_all(self, entries, on_progress=None, ignore_limit=False, context="",
                          workers=1, should_stop=None, rejected=None):
            return {e.id: "RT: " + e.source for e in entries}

    fake = _FakeStyleTranslator()
    api._make_translator = lambda *a, **kw: fake
    try:
        pouco = api.suggest_style("sakura")
        check(pouco["ok"] is False and "not enough" in pouco.get("error", ""),
              "not much text yet: asks to collect more", str(pouco.get("error")))

        st2 = Store.load(store_path)
        for txt in ("こんにちは", "ありがとう", "さようなら", "はい"):
            st2.ensure(txt)
        st2.save()

        sugest = api.suggest_style("sakura")
        check(sugest["ok"], "suggest_style ok", str(sugest.get("error")))
        check(sugest.get("style") == "Short period drama, polite heroine.", "returned the guide",
              str(sugest.get("style")))
        check(sugest.get("samples", 0) >= 5, "used a sample of the text", str(sugest.get("samples")))
        check(fake.style == "", "the old guide was ignored in the prompt")

        # 1 translated and 5 waiting; every block below starts from here
        with open(store_path, "rb") as fh:
            snapshot = fh.read()
        before_stats = api.progress("sakura")["stats"]
        check((before_stats["translated"], before_stats["pending"]) == (1, 5),
              "before: 1 translated and 5 waiting", str(before_stats))

        # "Retranslate everything" takes every text: the translated and the waiting ones
        r = api.translate_pending("sakura", 0, True)
        check(r["ok"] and r.get("label") == "retranslating", "started the retranslate", str(r))
        api._translate_job.join(timeout=20)
        rows = api.entries("sakura", "all")["rows"]
        check(len(rows) == 6 and all(e["target"].startswith("RT:") for e in rows),
              "Retranslate redoes the translated ones and translates the ones that were waiting", str([e["target"] for e in rows]))
        with open(os.path.join(api._mod_dir("sakura"), "cache.lua"), encoding="utf-8") as fh:
            cache = fh.read()
        check("RT: " in cache, "cache.lua re-exported with the new translation")
        prog = api.progress("sakura")
        check(prog["ok"] and prog["progress"]["running"] is False, "progress stopped at the end", str(prog))
        check(prog.get("stats", {}).get("translated") == 6 and prog["stats"]["pending"] == 0,
              "stats in the progress", str(prog.get("stats")))
        with open(store_path, "wb") as fh:
            fh.write(snapshot)

        # ... and the failed ones get one more chance; one the AI refuses again stays failed
        with open(store_path, encoding="utf-8") as fh:
            marked = json.load(fh)
        waiting = [e for e in marked["entries"] if not e.get("target")]
        for entry in waiting[:2]:
            entry.update(status="failed", attempts=3)
        given_up, refused_again = waiting[0]["id"], waiting[1]["id"]
        with open(store_path, "w", encoding="utf-8") as fh:
            json.dump(marked, fh)
        check(api.progress("sakura")["stats"]["failed"] == 2, "2 texts marked as failed",
              str(api.progress("sakura")["stats"]))

        class _RefusesOne(_FakeStyleTranslator):
            def translate_all(self, entries, on_progress=None, ignore_limit=False, context="",
                              workers=1, should_stop=None, rejected=None):
                entries = list(entries)
                if rejected is not None:
                    rejected.update(e.id for e in entries if e.id == refused_again)
                return {e.id: "RT: " + e.source for e in entries if e.id != refused_again}

        api._make_translator = lambda *a, **kw: _RefusesOne()
        api.translate_pending("sakura", 0, True)
        api._translate_job.join(timeout=20)
        rows = {e["id"]: e for e in api.entries("sakura", "all")["rows"]}
        check(rows[given_up]["status"] == "translated" and rows[given_up]["target"].startswith("RT:"),
              "Retranslate also translates what had failed", str(rows[given_up]))
        check(rows[refused_again]["status"] == "failed" and not rows[refused_again]["target"],
              "what the AI refuses again stays failed", str(rows[refused_again]))
        check(sum(1 for e in rows.values() if e["status"] == "translated") == 5,
              "the other 5 ended up translated", str([e["status"] for e in rows.values()]))
        api._make_translator = lambda *a, **kw: fake
        with open(store_path, "wb") as fh:
            fh.write(snapshot)

        # a cache.lua that cannot be written (the game holds it open) is logged and the work goes on
        api._logs.clear()
        with patch.object(bridge_mod, "export_cache", side_effect=PermissionError("held open")):
            r = api.translate_pending("sakura", 0, True)
            api._translate_job.join(timeout=20)
        rows = api.entries("sakura", "all")["rows"]
        check(rows and all(e["target"].startswith("RT:") for e in rows),
              "a cache.lua that cannot be written does not lose the translations", str([e["target"] for e in rows]))
        logs = " | ".join(api._logs)
        check("translation failed" not in logs and "cache.lua not written" in logs,
              "a cache.lua failure becomes a log line, not a job failure", logs)
        with open(store_path, "wb") as fh:
            fh.write(snapshot)

        # Stop: what was done before the stop is kept
        class _SlowTranslator(_FakeStyleTranslator):
            batch = 1

            def translate_all(self, entries, on_progress=None, ignore_limit=False, workers=1,
                              should_stop=None, rejected=None):
                out = {}
                for e in entries:
                    if should_stop and should_stop():
                        break
                    out[e.id] = "STOP: " + e.source
                    api.translate_stop()  # the player clicks Stop after the first line
                return out

        api._make_translator = lambda *a, **kw: _SlowTranslator()
        r = api.translate_pending("sakura", 0, True)
        api._translate_job.join(timeout=20)
        rows = api.entries("sakura", "all")["rows"]
        stopped = [e for e in rows if e["target"].startswith("STOP:")]
        prog = api.progress("sakura")["progress"]
        check(len(stopped) == 1 and prog.get("stopped") is True, "stop keeps what was already translated",
              f"{len(stopped)} {prog}")
        with open(store_path, "wb") as fh:
            fh.write(snapshot)

        # a text the AI refuses (no error) three times is marked "failed" and leaves the queue
        refused_source = [e for e in api.entries("sakura", "pending")["rows"]][0]["source"]

        class _RefusingTranslator(_FakeStyleTranslator):
            batch = 8
            asked = 0

            def translate_all(self, entries, on_progress=None, ignore_limit=False, workers=1,
                              should_stop=None, rejected=None):
                entries = list(entries)
                type(self).asked += len(entries)
                if rejected is not None:
                    rejected.update(e.id for e in entries if e.source == refused_source)
                return {e.id: "OK: " + e.source for e in entries if e.source != refused_source}

        api._make_translator = lambda *a, **kw: _RefusingTranslator()
        for _lap in range(3):
            api.translate_pending("sakura", 0, False)
            api._translate_job.join(timeout=20)
        refused_row = next(e for e in api.entries("sakura", "all")["rows"] if e["source"] == refused_source)
        others = [e for e in api.entries("sakura", "all")["rows"] if e["source"] != refused_source and e["target"]]
        stats_now = api.progress("sakura").get("stats", {})
        check(refused_row["status"] == "failed" and not refused_row["target"],
              "3 refusals with no error: the text becomes failed", str(refused_row))
        check(len(others) == 5 and stats_now.get("failed") == 1 and stats_now.get("pending") == 0,
              "the others were translated; failed leaves the pending ones", f"{len(others)} {stats_now}")
        asked_before = _RefusingTranslator.asked
        api.translate_pending("sakura", 0, False)
        api._translate_job.join(timeout=20)
        check(_RefusingTranslator.asked == asked_before, "what failed does not go back to the queue")

        failed_rows = api.entries("sakura", "failed")
        check(failed_rows["ok"] and failed_rows["total"] == 1
              and failed_rows["rows"][0]["source"] == refused_source,
              "the 'failed' filter lists only what failed", str(failed_rows))
        check(all(row["status"] != "failed" for row in api.entries("sakura", "pending")["rows"])
              and api.entries("sakura", "pending")["total"] == 0,
              "the 'pending' filter does not list what failed", str(api.entries("sakura", "pending")))
        retry = api.retry_failed("sakura")
        check(retry == {"ok": True, "count": 1}, "retry_failed returns the count", str(retry))
        check(api.entries("sakura", "failed")["total"] == 0 and api.entries("sakura", "pending")["total"] == 1,
              "Try again puts the text back in the queue")
        check(api.progress("sakura")["stats"]["failed"] == 0, "the failed counter went to zero")

        class _GoneTranslator(_FakeStyleTranslator):
            batch = 8

            def translate_all(self, *args, **kwargs):
                from uetl.translator_base import TranslatorUnavailable  # noqa: PLC0415

                raise TranslatorUnavailable("could not talk to the AI server: refused")

        api._make_translator = lambda *a, **kw: _GoneTranslator()
        api._logs.clear()
        api.translate_pending("sakura", 0, False)
        api._translate_job.join(timeout=20)
        gone_logs = " | ".join(api._logs)
        gone_progress = api.progress("sakura")
        check("translation failed" in gone_logs and "could not talk" in gone_logs
              and gone_progress["progress"]["running"] is False and gone_progress["stats"]["failed"] == 0,
              "server off: the job ends with a warning and nothing becomes 'failed'", f"{gone_logs} {gone_progress}")
        api._make_translator = lambda *a, **kw: _RefusingTranslator()
        check(api.retry_failed("sakura") == {"ok": True, "count": 0}, "no failed: count 0")
        check(api.retry_failed("does-not-exist")["ok"] is False, "a missing profile fails with an error")

        # a store written when the character limit existed: the "too_long" text waits again, target kept
        with open(store_path, encoding="utf-8") as fh:
            legacy = json.load(fh)
        legacy["entries"][0].update(status="too_long", target="Legacy long rendering", max_chars=3)
        with open(store_path, "w", encoding="utf-8") as fh:
            json.dump(legacy, fh)
        legacy_id = legacy["entries"][0]["id"]
        pending_rows = {row["id"]: row for row in api.entries("sakura", "pending")["rows"]}
        stats_legacy = api.progress("sakura")["stats"]
        check(legacy_id in pending_rows and pending_rows[legacy_id]["target"] == "Legacy long rendering"
              and pending_rows[legacy_id]["status"] == "new",
              "an old 'too_long' text goes back to pending with its target", str(pending_rows.get(legacy_id)))
        check(api.entries("sakura", "pending")["total"] == stats_legacy["pending"]
              and api.entries("sakura", "translated")["total"] == stats_legacy["translated"]
              and "too_long" not in stats_legacy,
              "filters and counters agree and there is no more too_long", str(stats_legacy))
        with open(store_path, "wb") as fh:
            fh.write(snapshot)
    finally:
        api._make_translator = original_make

    print("== 4c0. uetl.py translate works with any backend (Google has no url) ==")
    import argparse  # noqa: PLC0415

    from uetl import cli as cli_mod  # noqa: PLC0415
    from uetl.store import Store as CliStore  # noqa: PLC0415

    cli_store = os.path.join(TMP, "cli_translate", "translations.json")
    with CliStore.edit(cli_store) as seeded:
        seeded.ensure("こんにちは")
        seeded.ensure("ありがとう")
    cli_cfg = json.loads(json.dumps(config.DEFAULTS))
    cli_cfg["api"]["backend"] = "google"
    cli_args = argparse.Namespace(store=cli_store, game=None, limit=0, dry_run=True,
                                  api_url=None, model=None, batch=None)
    try:
        cli_rc, cli_err = cli_mod.cmd_translate(cli_args, cli_cfg), ""
    except Exception as exc:  # noqa: BLE001
        cli_rc, cli_err = None, repr(exc)
    check(cli_rc == 0, "translate with Google in dry-run ends without error", cli_err)
    cli_done = CliStore.load(cli_store).translations()
    check(cli_done == {"こんにちは": "EN:こんにちは", "ありがとう": "EN:ありがとう"},
          "the Google translations were saved", str(cli_done))

    class _CliRefusing:
        label, model = "fake", "fake"

        def translate_all(self, entries, on_progress=None, ignore_limit=False, context="", workers=1,
                          should_stop=None, rejected=None):
            entries = list(entries)
            if rejected is not None:
                rejected.update(e.id for e in entries if e.source == "ありがとう")
            return {e.id: "EN:" + e.source for e in entries if e.source != "ありがとう"}

    class _CliGone:
        label, model = "fake", "fake"

        def translate_all(self, *args, **kwargs):
            from uetl.translator_base import TranslatorUnavailable  # noqa: PLC0415

            raise TranslatorUnavailable("could not talk to the AI server: refused")

    original_cli_make = cli_mod.make_translator
    cli_mod.make_translator = lambda *a, **kw: _CliGone()
    try:
        with CliStore.edit(cli_store) as reset:
            reset.ensure("もう一つ")
        with patch("builtins.print") as shown:
            try:
                gone_rc, gone_err = cli_mod.cmd_translate(cli_args, cli_cfg), ""
            except Exception as exc:  # noqa: BLE001
                gone_rc, gone_err = None, repr(exc)
        gone_text = " ".join(str(call.args[0]) for call in shown.call_args_list if call.args)
    finally:
        cli_mod.make_translator = original_cli_make
    check(gone_rc == 1 and "could not talk" in gone_text,
          "translate with the server off: message and exit code 1, no traceback", f"{gone_rc} {gone_err} {gone_text[:120]}")

    cli_mod.make_translator = lambda *a, **kw: _CliRefusing()
    try:
        with CliStore.edit(cli_store) as reset:
            reset.entries.clear()
            reset.ensure("こんにちは")
            reset.ensure("ありがとう")
        for _lap in range(3):
            cli_mod.cmd_translate(cli_args, cli_cfg)
    finally:
        cli_mod.make_translator = original_cli_make
    from uetl.store import make_id as cli_make_id  # noqa: PLC0415

    cli_after = CliStore.load(cli_store)
    refused_entry = cli_after.entries[cli_make_id("ありがとう")]
    check(refused_entry.status == "failed" and refused_entry.attempts == 3,
          "translate: 3 refusals with no error become failed", f"{refused_entry.status} {refused_entry.attempts}")
    check(cli_after.translations() == {"こんにちは": "EN:こんにちは"} and cli_after.pending() == [],
          "translate: the rest was translated and the queue emptied", str(cli_after.translations()))

    # N16: the translation also reaches the game (cache.lua) when the mod is installed, in bulk mode
    from uetl import profiles as profiles_mod  # noqa: PLC0415

    cli_game_exe = make_game(os.path.join(TMP, "CliGame"), "CliGame", "Cli-Win64-Shipping.exe")
    cli_game_store = os.path.join(TMP, "cli_game", "translations.json")
    with CliStore.edit(cli_game_store) as seeded_game:
        seeded_game.ensure("こんにちは")
    cli_game_cfg = json.loads(json.dumps(config.DEFAULTS))
    cli_game_cfg["api"]["backend"] = "google"
    config.add_game(cli_game_cfg, "cligame", {"game_exe": cli_game_exe, "process": "Cli-Win64-Shipping.exe",
                                              "store": cli_game_store})
    cli_game_args = argparse.Namespace(store=None, game="cligame", limit=0, dry_run=True,
                                       api_url=None, model=None, batch=None)
    cli_mod_dir = profiles_mod.mod_dir(cli_game_cfg["games"]["cligame"])
    cli_mod.cmd_translate(cli_game_args, cli_game_cfg)
    check(not os.path.exists(os.path.join(cli_mod_dir, "cache.lua")) and not os.path.isdir(cli_mod_dir),
          "translate: without the mod installed it creates no folder or cache.lua")
    os.makedirs(os.path.join(cli_mod_dir, "scripts"), exist_ok=True)
    with open(os.path.join(cli_mod_dir, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- mod\n")
    with CliStore.edit(cli_game_store) as seeded_game:
        seeded_game.ensure("ありがとう")
    seen_bulk: list = []
    real_make = profiles_mod.make_translator

    def spying_make(*args, **kwargs):
        seen_bulk.append(kwargs.get("bulk"))
        return real_make(*args, **kwargs)

    with patch.object(profiles_mod, "make_translator", spying_make):
        cli_mod.cmd_translate(cli_game_args, cli_game_cfg)
    try:
        with open(os.path.join(cli_mod_dir, "cache.lua"), encoding="utf-8") as fh:
            cli_cache = fh.read()
    except OSError:
        cli_cache = ""
    check("EN:ありがとう" in cli_cache, "translate: with the mod installed cache.lua is written", cli_cache[:200])
    check(seen_bulk == [True], "translate: the translator is created in bulk mode", str(seen_bulk))

    print("== 4c1. image scan key ==")
    st_img = api.images_state("sakura")
    check(st_img.get("scan_key") == "F8", "F8 is the default key", str(st_img.get("scan_key")))
    r = api.set_image_key("sakura", "F10")
    check(r["ok"] and api.images_state("sakura").get("scan_key") == "F10", "key saved in the profile", str(r))
    settings_lua = os.path.join(api._mod_dir("sakura"), "settings.lua")
    if os.path.isdir(api._mod_dir("sakura")):
        with open(settings_lua, encoding="utf-8") as fh:
            check('image_scan_key = "F10"' in fh.read(), "settings.lua tells the open game")
    check(api.set_image_key("sakura", "F9")["ok"] is False, "F9 (reapply) cannot be chosen")
    check(api.set_image_key("sakura", "A")["ok"] is False, "a key outside the list is rejected")
    check(api.home_state("sakura")["images"]["scan_key"] == "F10", "the Overview shows the chosen key")
    api.set_image_key("sakura", "F8")
    check(api.images_state("sakura").get("translate_combos") is True, "combos: translated by default")
    r = api.set_translate_combos("sakura", False)
    check(r.get("ok") is True and api.images_state("sakura").get("translate_combos") is False,
          "combos: the switch is saved in the profile", str(r))
    if os.path.isdir(api._mod_dir("sakura")):
        with open(settings_lua, encoding="utf-8") as fh:
            body = fh.read()
        check("translate_combos = false" in body and 'image_scan_key = "F8"' in body,
              "combos: settings.lua tells the open game without losing the key", body)
    api.set_translate_combos("sakura", True)
    check(api.images_state("sakura").get("translate_combos") is True, "combos: on again")
    check(api.images_state("sakura").get("font_fallback") is False, "fallback font: off by default")
    r = api.set_font_fallback("sakura", True)
    check(r.get("ok") is True and api.images_state("sakura").get("font_fallback") is True,
          "fallback font: the switch is saved in the profile", str(r))
    if os.path.isdir(api._mod_dir("sakura")):
        with open(settings_lua, encoding="utf-8") as fh:
            body = fh.read()
        check("font_fallback = true" in body and "translate_combos = true" in body,
              "fallback font: settings.lua tells the open game without losing the other values", body)
    api.set_font_fallback("sakura", False)
    check(api.images_state("sakura").get("font_fallback") is False, "fallback font: off again")
    # Easy mode 6.1: the Overview answer has both switches (the Tools tab and "Something wrong?" read it)
    hs = api.home_state("sakura")
    check(hs.get("translate_combos") is True and hs.get("font_fallback") is False,
          "home_state gives both game text fixes", str({k: hs.get(k) for k in ("translate_combos", "font_fallback")}))
    api.set_translate_combos("sakura", False)
    api.set_font_fallback("sakura", True)
    hs = api.home_state("sakura")
    check(hs.get("translate_combos") is False and hs.get("font_fallback") is True,
          "home_state follows the switches")
    api.set_translate_combos("sakura", True)
    api.set_font_fallback("sakura", False)

    print("== 4c2. does the model fit the card? ==")
    original_vram, original_gb = api.vram, api._model_gb
    try:
        api.vram = lambda fresh=False: {"total": 8192}  # 8 GiB: the rule counts in GiB
        cases = {2.0: "fits", 5.5: "closed_only", 7.6: "no"}
        for need, level in cases.items():
            api._model_gb = lambda _m, need=need: need
            fit = api.model_fit("any")
            check(fit.get("level") == level, f"{need} GB on an 8 GB card -> {level}", str(fit))
        api._model_gb = lambda _m: 2.0
        check(api._bulk_workers("m") == 4, "roomy card: 4 requests at once")
        api._model_gb = lambda _m: 0.0
        check(api.model_fit("m").get("level") == "unknown", "unknown model: no warning")
        check(api.open_url("https://example.com")["ok"] is False, "open_url only opens known pages")
    finally:
        api.vram, api._model_gb = original_vram, original_gb

    print("== 4d. import/export CSV ==")
    from uetl.store import make_id  # noqa: PLC0415

    csv_store = Store.load(store_path)
    keep_entry = next(entry for entry in csv_store.entries.values() if entry.id != alvo["id"])
    api.update_entry("sakura", keep_entry.id, "Keep this translation")
    mismatch_source = "閉じる"
    csv_store = Store.load(store_path)
    csv_store.ensure(mismatch_source)
    csv_store.save()
    mismatch_id = make_id(mismatch_source)
    exported = api.export_translations("sakura")
    exported_rows = list(csv.DictReader(io.StringIO(exported.get("content", ""))))
    check(
        exported["ok"] and exported["count"] == len(csv_store.entries)
        and len(exported_rows) == len(csv_store.entries)
        and exported_rows and list(exported_rows[0]) == ["id", "original", "translation"],
        "exports all entries with stable IDs and original text",
        str(exported.get("error") or exported_rows[:1]),
    )

    import_csv = io.StringIO(newline="")
    writer = csv.writer(import_csv, lineterminator="\r\n")
    writer.writerow(("id", "original", "translation"))
    writer.writerow((alvo["id"], alvo["source"], "Updated, with comma"))
    writer.writerow((keep_entry.id, keep_entry.source, ""))
    writer.writerow((mismatch_id, "not the original text", "must be skipped"))
    writer.writerow((make_id("unknown CSV source"), "unknown CSV source", "must be skipped"))
    writer.writerow((alvo["id"], alvo["source"], "duplicate must not win"))
    imported = api.import_translations("sakura", "\ufeff" + import_csv.getvalue())
    check(
        imported["ok"] and imported["updated"] == 1 and imported["empty"] == 1
        and imported["source_mismatch"] == 1 and imported["unknown"] == 1
        and imported["duplicates"] == 1 and imported["skipped"] == 3,
        "imports matching non-empty rows and reports skipped rows",
        str(imported),
    )
    after_import = Store.load(store_path)
    check(
        after_import.entries[alvo["id"]].target == "Updated, with comma"
        and after_import.entries[keep_entry.id].target == "Keep this translation"
        and after_import.entries[mismatch_id].target == "",
        "overwrites matching translations, ignores blanks and rejects mismatched originals",
    )
    with open(os.path.join(api._mod_dir("sakura"), "cache.lua"), "r", encoding="utf-8") as fh:
        imported_cache = fh.read()
    check("Updated, with comma" in imported_cache, "re-exports cache after CSV import")
    bad_csv = api.import_translations("sakura", "id,original\n")
    check(bad_csv["ok"] is False, "rejects CSV without the required columns", str(bad_csv))

    print("== 5. status / vram ==")
    s = api.status("sakura")
    check(s["ok"] and "stats" in s and "vram" in s, "status with stats and vram", str(s.get("error")))
    check(s["running"] is False, "bridge stopped by default")
    v = api.vram()
    check("total" in v and "free" in v, "vram answers")

    print("== 5a. vram without a console window and with a cache ==")
    import subprocess as _sp  # noqa: PLC0415

    chamadas: list[dict] = []

    class _FakeProc:
        returncode = 0
        stdout = "16000, 3000, 13000\n"

    real_run = _sp.run

    def fake_run(cmd, **kw):
        chamadas.append({"cmd": list(cmd), **kw})
        return _FakeProc()

    api._ollama = lambda *a, **kw: {"models": [{"name": "m", "size_vram": 2 * 1024 ** 3}]}
    _sp.run = fake_run
    api._vram_cache = None
    try:
        v1 = api.vram()
        check(v1["ok"] and v1["total"] == 16000 and v1["free"] == 13000, "read nvidia-smi", str(v1))
        check(v1["models"] and v1["models"][0]["vram_mb"] == 2048, "lists the models in VRAM", str(v1["models"]))
        if os.name == "nt":
            kw = chamadas[0]
            check(kw.get("creationflags") == getattr(_sp, "CREATE_NO_WINDOW", 0x08000000),
                  "runs with CREATE_NO_WINDOW (no console flash)", str(kw.get("creationflags")))
            si = kw.get("startupinfo")
            check(si is not None and (si.dwFlags & _sp.STARTF_USESHOWWINDOW), "startupinfo with SW_HIDE")
        n = len(chamadas)
        api.vram()
        check(len(chamadas) == n, "second call uses the cache (does not run nvidia-smi again)")
        api.vram(fresh=True)
        check(len(chamadas) == n + 1, "fresh=True ignores the cache")
    finally:
        _sp.run = real_run

    print("== 5b. list_models ==")
    original_ollama = api._ollama

    def fake_ollama(url, path, payload=None, timeout=6):
        if path == "/api/tags":
            return {"models": [
                {"name": "qwen3:8b", "size": 5 * 1000 ** 3,
                 "details": {"family": "qwen3", "parameter_size": "8B", "quantization_level": "Q4_K_M"}},
                {"name": "hf.co/bartowski/Model-GGUF:Q4_K_M", "size": 4 * 1000 ** 3,
                 "details": {"parameter_size": "7B"}},
            ]}
        if path == "/api/ps":
            return {"models": [{"name": "qwen3:8b", "size_vram": 5 * 1024 ** 3}]}
        raise AssertionError(path)

    api._ollama = fake_ollama
    try:
        m = api.list_models("http://127.0.0.1:11434")
        check(m["ok"] and m["count"] == 2, "listed 2 models", str(m))
        check([x["name"] for x in m["models"]] == ["hf.co/bartowski/Model-GGUF:Q4_K_M", "qwen3:8b"],
              "sorted by name", str([x["name"] for x in m["models"]]))
        qwen = [x for x in m["models"] if x["name"] == "qwen3:8b"][0]
        check(qwen["loaded"] is True, "marked what is in VRAM")
        check(qwen["size_gb"] == 5.0 and qwen["params"] == "8B", "size and parameters", str(qwen))
        check(qwen["quant"] == "Q4_K_M", "quantization", str(qwen.get("quant")))
    finally:
        api._ollama = original_ollama

    print("== 5b2. list_models: need_gb, fit and tier of every model (easy mode 2.2) ==")
    from uetl.model_catalog import MODEL_TIERS  # noqa: PLC0415

    extra_light = MODEL_TIERS[0]

    def fake_ollama_tiers(url, path, payload=None, timeout=6):
        if path == "/api/tags":
            return {"models": [
                {"name": extra_light["model"], "size": 3 * 1000 ** 3, "details": {}},
                {"name": "qwen3:8b", "size": 5 * 1000 ** 3, "details": {}},
            ]}
        if path == "/api/ps":
            return {"models": []}
        raise AssertionError(path)

    vram_calls: list[int] = []
    original_vram = api.vram

    def fake_vram(fresh=False):
        vram_calls.append(1)
        return {"total": 8192}

    api._ollama, api.vram = fake_ollama_tiers, fake_vram
    try:
        m = api.list_models("http://127.0.0.1:11434")
        by_name = {x["name"]: x for x in m.get("models", [])}
        tiered, other = by_name.get(extra_light["model"], {}), by_name.get("qwen3:8b", {})
        check(tiered.get("tier") == extra_light["id"] and tiered.get("need_gb") == float(extra_light["vram_gb"])
              and tiered.get("fit") == "fits",
              "a catalog model: its tier id, the catalog vram_gb and its fit on the card", str(tiered))
        # 5 GB on disk = 4.66 GiB x 1.1 = 5.1 GiB: with the 1.5 GiB of Windows it fits an 8 GiB card, not with a game
        check(other.get("tier") == "" and other.get("need_gb") == 5.1 and other.get("fit") == "closed_only",
              "another model: no tier, size x 1.1 in GiB and its fit", str(other))
        check(len(vram_calls) == 1, "the card is read once per listing", str(len(vram_calls)))
        api.vram = lambda fresh=False: {"total": 0}
        m = api.list_models("http://127.0.0.1:11434")
        check({x.get("fit") for x in m.get("models", [])} == {"unknown"}, "no card read: every fit is unknown",
              str(m.get("models")))
    finally:
        api._ollama, api.vram = original_ollama, original_vram

    print("== 5c. ollama_status / ollama_start ==")
    import subprocess  # noqa: PLC0415

    started: list[list[str]] = []

    class FakeProc:
        def __init__(self, cmd, **_kw):
            self.cmd = cmd
            self.pid = 4242

        def poll(self):
            return None

    def fake_popen(cmd, **kw):
        started.append(list(cmd))
        return FakeProc(cmd, **kw)

    def refuse(*_a, **_kw):
        raise RuntimeError("Connection refused")

    real_popen = subprocess.Popen
    real_exe = api._ollama_exe
    real_app = api._ollama_app
    api._ollama_exe = lambda: r"C:\fake\ollama.exe"
    api._ollama_app = lambda: ""
    api._ollama = refuse
    subprocess.Popen = fake_popen
    try:
        st = api.ollama_status()
        check(st["ok"] and st["running"] is False, "offline detected", str(st))
        check(st["installed"] is True, "found the executable", str(st))

        r1 = api.ollama_start()
        check(r1["ok"] and r1.get("starting") and r1["pid"] == 4242, "started serve", str(r1))
        check(started == [[r"C:\fake\ollama.exe", "serve"]], "right command", str(started))

        r2 = api.ollama_start()
        check(r2["ok"] and r2.get("starting") and len(started) == 1, "did not start twice", str(r2))

        api._ollama = lambda url, path, payload=None, timeout=6: {"version": "0.9.9"}
        r3 = api.ollama_start()
        check(r3["ok"] and r3.get("already") is True and len(started) == 1,
              "did not start if it was already running", str(r3))
        st2 = api.ollama_status()
        check(st2["running"] is True and st2["version"] == "0.9.9", "status running", str(st2))

        # the tray app has priority: it applies the user's models folder
        api._ollama = refuse
        api._ollama_proc = None
        api._ollama_app = lambda: r"C:\fake\ollama app.exe"
        r5 = api.ollama_start()
        check(r5["ok"] and r5.get("starting"), "started through the tray app", str(r5))
        check(started[-1] == [r"C:\fake\ollama app.exe"], "no argument for the app", str(started[-1]))

        api._ollama_proc = None
        api._ollama = refuse
        api._ollama_app = lambda: ""
        api._ollama_exe = lambda: ""
        r4 = api.ollama_start()
        check(r4["ok"] is False and r4.get("installed") is False, "without Ollama installed it gives a clear error", str(r4))
    finally:
        subprocess.Popen = real_popen
        api._ollama = original_ollama
        api._ollama_exe = real_exe
        api._ollama_app = real_app
        api._ollama_proc = None

    print("== 6. check_install ==")
    c = api.check_install("sakura")
    check(c["ok"] and len(c["items"]) >= 8, "checklist generated", str(len(c.get("items", []))))
    check(all("label" in i and "ok" in i for i in c["items"]), "well-formed items")

    print("== 7. toggle ue4ss / mod ==")
    base = os.path.dirname(exe)
    proxy = os.path.join(base, "dwmapi.dll")
    with open(proxy, "wb") as fh:
        fh.write(b"\0" * 32)
    r = api.toggle("ue4ss", "off", "sakura")
    check(r["ok"] and not os.path.exists(proxy), "ue4ss off renames", str(r))
    r = api.toggle("ue4ss", "on", "sakura")
    check(r["ok"] and os.path.exists(proxy), "ue4ss on restores", str(r))

    # "off" has to clear enabled.txt as well as mods.txt: UE4SS loads the mod if either one says on (N4)
    mod7 = api._mod_dir("sakura")
    flag7 = os.path.join(mod7, "enabled.txt")
    mods7 = os.path.join(base, "Mods", "mods.txt")
    os.makedirs(os.path.join(mod7, "scripts"), exist_ok=True)
    os.makedirs(os.path.dirname(mods7), exist_ok=True)
    with open(os.path.join(mod7, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- mod\n")
    open(flag7, "w", encoding="utf-8").close()
    with open(mods7, "w", encoding="utf-8") as fh:
        fh.write("uetl_translator : 1\n")
    r = api.toggle("mod", "off", "sakura")
    with open(mods7, encoding="utf-8") as fh:
        mods7_text = fh.read()
    check(r["ok"] and r["active"] is False and not os.path.exists(flag7) and "uetl_translator : 0" in mods7_text,
          "mod off deletes enabled.txt and writes 0 in mods.txt", f"{r} {mods7_text!r}")
    r = api.toggle("mod", "on", "sakura")
    check(r["ok"] and r["active"] is True and os.path.exists(flag7), "mod on recreates enabled.txt", str(r))
    checks7 = {item["label"]: item for item in api.check_install("sakura")["items"]}
    check(checks7["enabled.txt in the mod folder"]["ok"] and checks7["mod listed in mods.txt"]["ok"],
          "the diagnostics show enabled.txt", str(checks7))

    import argparse as _argparse  # noqa: PLC0415
    from uetl import cli as _cli  # noqa: PLC0415

    cli_mod_args = _argparse.Namespace(state="off", game="sakura")
    _cli.cmd_mod(cli_mod_args, api._cfg())
    check(not os.path.exists(flag7) and "uetl_translator : 0" in open(mods7, encoding="utf-8").read(),
          "uetl.py mod off deletes enabled.txt and writes 0")
    cli_mod_args.state = "on"
    _cli.cmd_mod(cli_mod_args, api._cfg())
    check(os.path.exists(flag7) and "uetl_translator : 1" in open(mods7, encoding="utf-8").read(),
          "uetl.py mod on recreates enabled.txt and writes 1")

    print("== 8. dispatch and errors ==")
    ui_methods = set(re.findall(r"API\.call\(\s*['\"]([^'\"]+)['\"]", _read_web("app.js")))
    missing_methods = ui_methods - api_mod._DISPATCH_METHODS
    check(not missing_methods, "dispatch registers every method the UI uses",
          str(sorted(missing_methods)))
    check(api.dispatch("does_not_exist", [])["ok"] is False, "an unknown method does not blow up")
    check(api.dispatch("_cfg", [])["ok"] is False, "dispatch does not expose internal helpers")
    check(api.dispatch("dispatch", ["does_not_exist", []])["ok"] is False,
          "dispatch cannot be called recursively")
    with patch.object(api, "list_games", return_value=[]):
        invalid_response = api.dispatch("list_games", [])
    check(
        not invalid_response["ok"] and "invalid response" in invalid_response["error"],
        "dispatch rejects a non-dictionary API response",
        str(invalid_response),
    )
    check(api.dispatch("entries", ["sakura", "all", "", 0, 1])["ok"] is True, "dispatch works")

    print("== 8b. file drop (path coming from pywebview) ==")
    from uetl.gui.app import dropped_paths  # noqa: PLC0415

    ev = {"dataTransfer": {"files": [
        {"name": "MyGame-Win64-Shipping.exe", "pywebviewFullPath": r"D:\Games\MyGame\Binaries\Win64\MyGame-Win64-Shipping.exe"},
        {"name": "outro.txt"},
    ]}}
    check(dropped_paths(ev) == [r"D:\Games\MyGame\Binaries\Win64\MyGame-Win64-Shipping.exe"],
          "takes the pywebviewFullPath", str(dropped_paths(ev)))
    check(dropped_paths({"dataTransfer": {"files": []}}) == [], "an empty list returns []")
    check(dropped_paths({}) == [], "an event without dataTransfer returns []")
    check(dropped_paths(None) == [], "None returns []")
    check(dropped_paths({"dataTransfer": {"files": ["not-a-dict"]}}) == [], "ignores an invalid item")

    print("== 9. install_game creates a profile and captures the log ==")
    from uetl.gui import api as api_mod

    original = api_mod.installer.install
    registro = {}

    def fake_install(game_exe, mod_source, dry_run=False, engine=None, **_kw):
        registro["exe"] = game_exe
        registro["engine"] = engine  # C9: a new game whose .exe gives no version: none
        print("[fake] installing mod")
        return 0

    api_mod.installer.install = fake_install
    try:
        novo = make_game(os.path.join(TMP, "Outro"), "OutroProjeto", "Outro-Win64-Shipping.exe")
        r = api.install_game(novo)
        check(r["ok"], "install_game ok", str(r.get("error")))
        check(registro.get("exe") == novo, "called the installer with the right exe")
        check("[fake] installing mod" in (r.get("log") or ""), "log captured", (r.get("log") or "")[:80])
        games = api.list_games()["games"]
        check(any(g["slug"] == "outroprojeto" for g in games), "new profile created", str([g["slug"] for g in games]))
        check(games[0]["slug"] == "outroprojeto", "the installed profile shows at the top by recent use",
              str([g["slug"] for g in games]))
    finally:
        api_mod.installer.install = original

    print("== 9b. current, recent ordering and Play ==")
    selected = api.use_game("sakura")
    games = api.list_games()["games"]
    check(selected.get("ok") is True and games[0]["slug"] == "sakura" and games[0]["current"] is True,
          "selecting Current moves the profile to the top", str([(g["slug"], g["current"]) for g in games]))

    import subprocess as _play_subprocess  # noqa: PLC0415

    original_play_popen = _play_subprocess.Popen
    original_process_list = api_mod.list_processes
    original_exe_path = api_mod.exe_path
    original_play_processes = api._play_processes.copy()
    original_model_dir = api._opus_model_dir
    original_is_model_installed = api_mod.opus_model.is_model_installed
    profile_before_opus_play = config.load(cfg_path)
    original_backend = profile_before_opus_play["api"].get("backend", "ollama")
    original_source_lang = profile_before_opus_play["games"]["outroprojeto"].get("source_lang")
    original_target_lang = profile_before_opus_play["games"]["outroprojeto"].get("lang")
    profile_before_opus_play["api"]["backend"] = "opus_mt"
    profile_before_opus_play["games"]["outroprojeto"]["source_lang"] = "zh-CN"
    profile_before_opus_play["games"]["outroprojeto"]["lang"] = "en"
    config.save(cfg_path, profile_before_opus_play)
    model_checks: list[tuple[str | None, str, str]] = []
    model_installed = {"value": False}

    def fake_pair_model_dir(source_lang="ja", target_lang="en"):
        return os.path.join(TMP, f"offline-model-{source_lang}-{target_lang}")

    def fake_pair_is_model_installed(directory=None, source_lang="ja", target_lang="en"):
        model_checks.append((directory, source_lang, target_lang))
        return model_installed["value"]

    api._opus_model_dir = fake_pair_model_dir
    api_mod.opus_model.is_model_installed = fake_pair_is_model_installed
    external_play_marker = paths.play_status_path(9001, cfg_path)
    stale_play_marker = paths.play_status_path(9002, cfg_path)
    play_commands: list[list[str]] = []

    class _PlayProcess:
        pid = 5150

        def poll(self):
            return None

    def fake_play_popen(command, **_kwargs):
        play_commands.append(list(command))
        return _PlayProcess()

    _play_subprocess.Popen = fake_play_popen
    api_mod.list_processes = lambda: []
    try:
        missing_pair_model = api.launch_game("outroprojeto")
        check(
            not missing_pair_model["ok"]
            and "Simplified Chinese -> English" in missing_pair_model["error"],
            "Play requires the selected profile's offline model",
            str(missing_pair_model),
        )
        check(not play_commands, "Play does not launch before the offline model is installed")
        model_installed["value"] = True
        launched = api.launch_game("outroprojeto")
        games = api.list_games()["games"]
        expected_model_check = (
            os.path.join(TMP, "offline-model-zh-CN-en"),
            "zh-CN",
            "en",
        )
        check(
            model_checks[:2] == [expected_model_check, expected_model_check],
            "Play checks the profile's source and target model",
            str(model_checks),
        )
        check(launched.get("ok") is True and launched.get("pid") == 5150, "Play starts the uetl CLI",
              str(launched))
        check(play_commands != [] and play_commands[0][-5:] == ["play", "--game", "outroprojeto", "--no-ui", "--log-file"],
              "Play uses the play subcommand with the profile's slug, without opening another UI", str(play_commands))
        check(games[0]["slug"] == "outroprojeto" and games[0]["current"] is True,
              "Play updates the current profile and the top of the list",
              str([(g["slug"], g["current"]) for g in games]))

        class _RunningProcess:
            def __init__(self, pid, name):
                self.pid = pid
                self.name = name

        api_mod.list_processes = lambda: [
            _RunningProcess(101, os.path.basename(exe)),
            _RunningProcess(102, os.path.basename(novo)),
        ]
        api_mod.exe_path = lambda pid: {101: exe, 102: novo}[pid]
        api._bridge_job.start(lambda stop: stop.wait(60), info={"slug": "sakura", "mode": "translating"})
        process_state = api.list_processes()
        using_by_profile = {row["profile_slug"]: row["using"] for row in process_state["processes"]}
        check(
            process_state["ok"] and using_by_profile.get("sakura") is True
            and using_by_profile.get("outroprojeto") is True,
            "marks bridge and GUI-launched Play profiles as using",
            str(process_state),
        )
        api._bridge_job.stop(timeout=5)
        api._play_processes.clear()
        with open(external_play_marker, "w", encoding="utf-8") as fh:
            json.dump({"slug": "outroprojeto", "game_pid": 102}, fh)
        # the play process of a marker is the pid in its file name: 9001 is alive, 9002 is gone
        from uetl import play_state as play_state_mod  # noqa: PLC0415

        play_alive = patch.object(play_state_mod, "is_running", lambda pid: pid == 9001)
        play_alive.start()
        shortcut_state = api.list_processes()
        shortcut_using = {row["profile_slug"]: row["using"] for row in shortcut_state["processes"]}
        check(
            shortcut_state["ok"] and shortcut_using.get("outroprojeto") is True
            and shortcut_using.get("sakura") is False,
            "marks shortcut-launched Play profile as using",
            str(shortcut_state),
        )
        with open(stale_play_marker, "w", encoding="utf-8") as fh:
            json.dump({"slug": "outroprojeto", "game_pid": 9999}, fh)
        api.list_processes()
        play_alive.stop()
        check(not os.path.exists(stale_play_marker), "removes the Play state of a play process that is gone")
    finally:
        for marker_path in (external_play_marker, stale_play_marker):
            try:
                os.remove(marker_path)
            except FileNotFoundError:
                pass
        _play_subprocess.Popen = original_play_popen
        api_mod.list_processes = original_process_list
        api_mod.exe_path = original_exe_path
        api._bridge_job.stop(timeout=5)
        api._play_processes = original_play_processes
        api._opus_model_dir = original_model_dir
        api_mod.opus_model.is_model_installed = original_is_model_installed
        cfg = config.load(cfg_path)
        cfg["api"]["backend"] = original_backend
        if original_source_lang is None:
            cfg["games"]["outroprojeto"].pop("source_lang", None)
        else:
            cfg["games"]["outroprojeto"]["source_lang"] = original_source_lang
        if original_target_lang is None:
            cfg["games"]["outroprojeto"].pop("lang", None)
        else:
            cfg["games"]["outroprojeto"]["lang"] = original_target_lang
        config.save(cfg_path, cfg)

    print("== 9c. play through the shortcut records recent use ==")
    from types import SimpleNamespace  # noqa: PLC0415
    from uetl import bridge as bridge_for_cli  # noqa: PLC0415
    from uetl import cli, play_state as cli_play_state, processes as cli_processes  # noqa: PLC0415
    from uetl import single_instance as cli_single_instance  # noqa: PLC0415

    original_cli_path = cli.CONFIG_PATH
    original_cli_thread = cli.threading.Thread
    original_cli_popen = _play_subprocess.Popen
    cli_play_marker = paths.play_status_path(os.getpid(), cfg_path)
    observed_play_state = {}

    play_threads: dict[str, tuple] = {}

    class _NoopThread:
        def __init__(self, target, daemon=False, args=(), kwargs=None):
            self.target = target
            self.daemon = daemon
            play_threads[target.__name__] = args

        def start(self):
            pass

        def join(self, timeout=None):
            pass

    class _FinishedGame:
        pid = 6161

        def wait(self):
            try:
                with open(cli_play_marker, "r", encoding="utf-8") as fh:
                    observed_play_state.update(json.load(fh))
            except OSError as exc:
                observed_play_state["error"] = str(exc)
            return 0

    cli.CONFIG_PATH = cfg_path
    cli.threading.Thread = _NoopThread
    _play_subprocess.Popen = lambda *_args, **_kwargs: _FinishedGame()
    original_quick_exit = cli.QUICK_EXIT_SECONDS
    cli.QUICK_EXIT_SECONDS = 0.0  # this fake game ends at once, and that is its normal end
    original_grace = cli.LONG_RUN_GRACE_SECONDS
    cli.LONG_RUN_GRACE_SECONDS = 0.0  # look once for a relaunched game, without waiting
    try:
        before_use = config.load(cfg_path)["games"]["sakura"].get("last_used", 0)
        cli_cfg = config.load(cfg_path)
        code = cli.cmd_play(SimpleNamespace(game="sakura", store=None, no_ai=True, no_ui=True), cli_cfg)
        after_use = config.load(cfg_path)
        check(code == 0, "CLI play ends without error", str(code))
        watched = play_threads.get("keep_clickable") or ("", None)
        check(watched[0] == cli_cfg["games"]["sakura"]["game_exe"] and watched[1] is not None and watched[1].is_set(),
              "play keeps the window of its game taking clicks, until the game ends", str(watched))
        check(
            after_use["current"] == "sakura"
            and after_use["games"]["sakura"]["last_used"] >= before_use,
            "shortcut/CLI updates Current and the timestamp",
            str(after_use["games"]["sakura"].get("last_used")),
        )
        check(
            observed_play_state is not None
            and {k: observed_play_state.get(k) for k in ("slug", "game_pid", "play_pid", "mode")}
            == {"slug": "sakura", "game_pid": 6161, "play_pid": os.getpid(), "mode": "collect only"}
            and "log" in observed_play_state,
            "CLI Play publishes profile and game PID while running",
            str(observed_play_state),
        )
        check(not os.path.exists(cli_play_marker), "CLI Play removes its state when the game exits")

        # The interface opens first (a window that shows up later takes the front from the game that loads)
        # and already finds the game as the current one.
        opened: list[str] = []

        def recording_ui(log=print, wait=0.0):
            opened.append(f"interface on {config.load(cfg_path)['current']}, waited for: {wait > 0}")
            return True

        def recording_popen(*_args, **_kwargs):
            opened.append("game")
            return _FinishedGame()

        with config.edit(cfg_path) as another:
            another["current"] = "outroprojeto"
        _play_subprocess.Popen, quiet_popen = recording_popen, _play_subprocess.Popen
        with patch.object(cli_single_instance, "open_ui", recording_ui):
            code = cli.cmd_play(SimpleNamespace(game="sakura", store=None, no_ai=True, no_ui=False), cli_cfg)
        _play_subprocess.Popen = quiet_popen
        check(code == 0 and opened == ["interface on sakura, waited for: True", "game"],
              "play opens the interface on the game, and then the game", str(opened))

        # N20: the process play started ends at once (a launcher): play follows the real game
        cli.QUICK_EXIT_SECONDS = original_quick_exit
        updates: list[dict] = []
        real_update = cli_play_state.update

        def recording_update(path, **fields):
            updates.append(fields)
            real_update(path, **fields)

        original_find = cli.find_game_pids
        looks: list[str] = []

        def relaunched(name):
            looks.append(name)
            return [] if len(looks) == 1 else [7777]  # not open before play; the relaunched one after

        cli.find_game_pids = relaunched
        cli_play_state.update = recording_update
        with patch.object(cli_processes, "is_running", lambda pid: False):  # the real game is gone by then
            code = cli.cmd_play(SimpleNamespace(game="sakura", store=None, no_ai=True, no_ui=True), cli_cfg)
        cli.find_game_pids = original_find
        cli_play_state.update = real_update
        check(code == 0 and updates == [{"game_pid": 7777}],
              "play that is relaunched by the game tells the interface the new pid", str(updates))
        check(not os.path.exists(cli_play_marker), "the relaunched play removes its state too")

        # N13: another bridge already serves the game: play only opens the game and writes no marker
        original_serving = bridge_for_cli.serving
        bridge_for_cli.serving = lambda mod_dir: True
        cli.QUICK_EXIT_SECONDS = 0.0
        observed_play_state.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.cmd_play(SimpleNamespace(game="sakura", store=None, no_ai=True, no_ui=True), cli_cfg)
        check(code == 0 and "another bridge already serves this game" in out.getvalue(),
              "play says that another bridge serves the game", out.getvalue()[:200])
        check(observed_play_state.get("error") is not None and not os.path.exists(cli_play_marker),
              "play writes no marker when it runs no bridge", str(observed_play_state))

        # reviewed: no translator is built for a play that runs no bridge, and one that was built is closed
        class _Translator:
            closed = False

            def close(self):
                self.closed = True

        built: list[_Translator] = []
        original_make = cli.make_translator
        cli.make_translator = lambda a, c, dry_run: built.append(_Translator()) or built[-1]
        bridge_for_cli.serving = lambda mod_dir: True
        with contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_play(SimpleNamespace(game="sakura", store=None, no_ai=False, no_ui=True), cli_cfg)
        check(built == [], "play builds no translator when another bridge serves the game", str(built))
        bridge_for_cli.serving = lambda mod_dir: False
        cli.QUICK_EXIT_SECONDS = 0.0
        with contextlib.redirect_stdout(io.StringIO()):
            cli.cmd_play(SimpleNamespace(game="sakura", store=None, no_ai=False, no_ui=True), cli_cfg)
        check(len(built) == 1 and built[0].closed, "and closes the translator it built when the game ends",
              str([t.closed for t in built]))
        cli.make_translator = original_make
        bridge_for_cli.serving = original_serving
    finally:
        try:
            os.remove(cli_play_marker)
        except FileNotFoundError:
            pass
        cli.QUICK_EXIT_SECONDS = original_quick_exit
        cli.LONG_RUN_GRACE_SECONDS = original_grace
        cli.CONFIG_PATH = original_cli_path
        cli.threading.Thread = original_cli_thread
        _play_subprocess.Popen = original_cli_popen

    print("== 10. remove the mod and delete the profile ==")
    cfg = config.load(cfg_path)
    outro_game = cfg["games"]["outroprojeto"]
    outro_store = os.path.join(TMP, "profiles", "outroprojeto", "translations.json")
    outro_game["store"] = outro_store
    config.save(cfg_path, cfg)

    game_dir = os.path.dirname(novo)
    ue4ss_dir = os.path.join(game_dir, "ue4ss")
    ue4ss_mods = os.path.join(ue4ss_dir, "Mods")
    mod_dir = os.path.join(ue4ss_mods, "uetl_translator")
    other_mod_dir = os.path.join(ue4ss_mods, "OtherMod")
    root_mods = os.path.join(game_dir, "Mods")
    root_mod_dir = os.path.join(root_mods, "uetl_translator")
    os.makedirs(os.path.join(mod_dir, "scripts"), exist_ok=True)
    os.makedirs(other_mod_dir, exist_ok=True)
    os.makedirs(os.path.join(root_mod_dir, "scripts"), exist_ok=True)
    with open(os.path.join(ue4ss_dir, "UE4SS-settings.ini"), "w", encoding="utf-8") as fh:
        fh.write("[General]\n")
    with open(os.path.join(mod_dir, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- uetl")
    with open(os.path.join(root_mod_dir, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- stale uetl copy")
    with open(os.path.join(other_mod_dir, "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- other mod")
    nested_mods_txt = os.path.join(ue4ss_mods, "mods.txt")
    root_mods_txt = os.path.join(root_mods, "mods.txt")
    with open(nested_mods_txt, "w", encoding="utf-8") as fh:
        fh.write("; keep this comment\nOtherMod : 1\nuetl_translator : 1\nKeybinds : 0\n")
    with open(root_mods_txt, "w", encoding="utf-8") as fh:
        fh.write("OtherRootMod : 1\nuetl_translator : 0\n")
    os.makedirs(os.path.dirname(outro_store), exist_ok=True)
    with open(outro_store, "w", encoding="utf-8") as fh:
        json.dump({"entries": [{"source": "keep this translation"}]}, fh)

    off = api.toggle("mod", "off", "outroprojeto")
    on = api.toggle("mod", "on", "outroprojeto")
    check(off["ok"] and not off["active"] and on["ok"] and on["active"],
          "Diagnostics still lets you disable and re-enable the mod temporarily", str((off, on)))
    check(api.remove_game_mod("outroprojeto")["ok"] is False, "removing the mod requires confirmation")
    check(os.path.isdir(mod_dir), "without confirmation no files are removed")
    r = api.remove_game_mod("outroprojeto", True)
    check(r["ok"] and r["removed"], "removes the profile's mod", str(r))
    removal_codes = [entry.get("code") for entry in r.get("log_entries") or []]
    check("log_uninstall_folder" in removal_codes and "log_uninstall_mods_txt" in removal_codes,
          "the removal answer has the installer's lines with their codes (Fase 8)", str(removal_codes))
    check(not os.path.exists(mod_dir) and not os.path.exists(root_mod_dir), "removes the active folder and the old copy")
    check(os.path.isdir(other_mod_dir), "keeps other mods")
    check(os.path.isfile(os.path.join(ue4ss_dir, "UE4SS-settings.ini")), "keeps the UE4SS settings")
    check(os.path.isfile(os.path.join(game_dir, "UE4SS.dll")), "keeps the UE4SS files")
    with open(nested_mods_txt, "r", encoding="utf-8") as fh:
        nested_listing = fh.read()
    with open(root_mods_txt, "r", encoding="utf-8") as fh:
        root_listing = fh.read()
    check("OtherMod : 1" in nested_listing and "Keybinds : 0" in nested_listing,
          "keeps other mods' lines", nested_listing)
    check("uetl_translator" not in nested_listing and "uetl_translator" not in root_listing,
          "removes only the uetl entries", nested_listing + root_listing)
    check(os.path.isfile(outro_store), "removing the mod keeps the profile and translations")
    # the mod is gone: editing a line must not bring Mods\uetl_translator back
    outro_entry_id = next(iter(Store.load(outro_store).entries))
    edited = api.update_entry("outroprojeto", outro_entry_id, "kept")
    check(edited["ok"], "editing a line after removing the mod works", str(edited))
    check(not os.path.exists(mod_dir) and not os.path.exists(root_mod_dir),
          "editing a line does not recreate Mods\\uetl_translator", f"{os.path.exists(mod_dir)} {os.path.exists(root_mod_dir)}")

    print("== 10b. confirmation and safe profile deletion ==")
    cfg = config.load(cfg_path)
    shared_exe = make_game(os.path.join(TMP, "Shared"), "SharedProject", "Shared-Win64-Shipping.exe")
    config.add_game(cfg, "shared", {
        "game_exe": shared_exe,
        "process": "Shared-Win64-Shipping.exe",
        "engine": "5.2",
        "store": outro_store,
        "lang": "en",
    }, make_current=False)
    config.save(cfg_path, cfg)
    os.makedirs(os.path.join(mod_dir, "scripts"), exist_ok=True)
    with open(os.path.join(mod_dir, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
        fh.write("-- uetl reinstall")
    with open(nested_mods_txt, "w", encoding="utf-8") as fh:
        fh.write("; keep this comment\nOtherMod : 1\nuetl_translator : 1\nKeybinds : 0\n")
    shortcut = api._shortcut_path(outro_game)
    os.makedirs(os.path.dirname(shortcut), exist_ok=True)
    with open(shortcut, "wb") as fh:
        fh.write(b"test shortcut")

    original_process_list = api_mod.list_processes
    api_mod.list_processes = lambda: [type("Process", (), {"name": "Outro-Win64-Shipping.exe", "pid": 7})()]
    try:
        running = api.remove_game_mod("outroprojeto", True)
    finally:
        api_mod.list_processes = original_process_list
    check(not running["ok"] and "close the game" in running["error"],
          "blocks removal while the game is open", str(running))
    check(os.path.isdir(mod_dir), "an open game keeps the mod on disk")

    wrong = api.delete_game_profile("outroprojeto", "wrong")
    check(wrong["ok"] is False and os.path.isfile(outro_store), "a wrong name cancels without deleting data")
    check(os.path.isdir(other_mod_dir), "a wrong name keeps the mods")

    original_remove_shortcut = api._remove_uetl_shortcut

    def fake_remove_shortcut(slug, game):
        path = api._shortcut_path(game)
        if os.path.isfile(path):
            os.remove(path)
            return "removed"
        return "missing"

    api._remove_uetl_shortcut = fake_remove_shortcut
    try:
        deleted = api.delete_game_profile("outroprojeto", "outroprojeto")
        check(deleted["ok"], "deletes a confirmed profile", str(deleted))
        check("outroprojeto" not in config.load(cfg_path)["games"], "removes the profile's record")
        check(deleted["removed"]["mod"] and deleted["removed"]["shortcut"], "removes the uetl mod and shortcut")
        check(not os.path.exists(shortcut), "deletes the shortcut created by uetl")
        check(os.path.isfile(outro_store), "keeps a store that is still shared")
        check(any("translation store was kept" in w for w in deleted["warnings"]),
              "reports that the shared store was kept", str(deleted["warnings"]))
        check(os.path.isdir(other_mod_dir) and os.path.isfile(os.path.join(game_dir, "UE4SS.dll")),
              "deleting a profile keeps UE4SS and other mods")
        check(config.load(cfg_path)["current"] == "sakura", "selects another profile as current")

        # Every Store.edit leaves '<store>.lock' next to the store; it must not keep the folder alive.
        from uetl.store import store_lock  # noqa: PLC0415

        with store_lock(outro_store):
            pass
        check(os.path.isfile(outro_store + ".lock"), "the store was edited once: its .lock file exists")

        deleted_shared = api.delete_game_profile("shared", "shared")
        check(deleted_shared["ok"], "deletes the profile that became the store's owner", str(deleted_shared))
        check(not os.path.exists(outro_store), "deletes the store when it is no longer shared")
        check(not os.path.isdir(os.path.dirname(outro_store)), "removes the empty data folder")
        check(not any("non-empty profile data folder" in w for w in deleted_shared.get("warnings", [])),
              "a folder holding only a .lock file does not warn about preserved data",
              str(deleted_shared.get("warnings")))
    finally:
        api._remove_uetl_shortcut = original_remove_shortcut

    print("== 13. home_state: what is missing to play translated ==")
    check_home_state()

    print("== 14. add a game: open game and languages at install time ==")
    check_add_wizard()

    print("== 14t. the name typed in Add game is the title of the game (easy mode 4.2) ==")
    check_game_title()

    print("== 14a. experimental languages: the Tools switch, Google and Ollama only ==")
    check_experimental_languages()

    print("== 14b. delete the translated images ==")
    check_images_clear()

    print("== 14c. Retranslate includes the waiting ones and the failed ones ==")
    check_retranslate_everything()

    print("== 15. @api_method: no public method raises an exception ==")
    check_api_method()

    print("== 16. Ollama addresses: one normalizer (ai.ollama_base) ==")
    check_ollama_url()

    print("== 17. images_state without the OCR packages ==")
    check_images_state_without_ocr()

    print("== 18. images_state: cache.lua version via read_version ==")
    check_images_state_version()

    print("== 19. delete a profile: the *.lock files in the data folder ==")
    check_remove_profile_store_locks()

    print("== 20. list_games: a broken store does not hide the other games ==")
    check_list_games_broken_store()

    print("== 21. set_settings: an unknown slug does not save the global style ==")
    check_set_settings_unknown_slug()

    print("== 22. add a game: a repeated slug never overwrites another profile ==")
    check_duplicate_slugs()

    print("== 23. install_game: the profile is saved only if the install succeeded ==")
    check_install_failure()

    print("== 24. _capture in series, and remove/delete refused during an install ==")
    check_capture_lock()

    print("== 25. removing the translation copies the translated images to images_backup ==")
    check_remove_mod_images_backup()
    check_remove_mod_messages()

    print("== 26. Retranslate: checks Ollama and the model first; the job's error reaches the screen ==")
    check_retranslate_precheck()

    print("== 27. cache.lua only goes into a mod folder that exists (B8) ==")
    check_export_cache_without_mod()

    print("== 28. cache.lua is written inside Store.edit and only when the translations changed (B19) ==")
    check_cache_export_in_lock()

    print("== 29. VRAM rule: fits / try / closed_only / no, in GiB (B10/D27/F19) ==")
    check_vram_rule()

    print("== 29b. ai_setup_test: where the model ran, the verdict, nothing saved (easy mode 2.3) ==")
    check_ai_setup_test()

    print("== 30. VRAM rule in the UI: 4 states, recommended, Heavy and texts in the 9 languages ==")
    check_vram_web()
    check_vram_confirm_runtime()

    print("== 30a. style: text owner, temperature 0 and saving without a model (F1/F2/F3/F14) ==")
    check_frontend_style_owner()

    print("== 30b. texts table: Load more, Stop, per-game progress and ids (F4/F5/F6/F17) ==")
    check_frontend_entries()

    print("== 30c. overview, model and wizard (F7/F10/F11/F12/F13/F20/D3/D4) ==")
    check_frontend_home()

    print("== 46a. Api messages with a code, translated by the UI (F9) ==")
    check_messages()
    check_log_lines()

    print("== 46c. the page is one script per area, with the base only once (5.5) ==")
    check_frontend_structure()

    print("== 46b. block 8 review: a call that fails does not count as success (F18) ==")
    check_frontend_failed_calls()

    print("== 30d. UI texts: t()/tpl() with the 9 languages (F8) ==")
    check_frontend_i18n()

    print("== 30e. game folders and switching UE4SS and the mod on/off (5.3/B13) ==")
    check_paths_single_source()

    print("== 31. GGUF download: checks the size, resumes from the .part and replaces the old .gguf (B3) ==")
    check_gguf_download()

    print("== 32. deferred model unload: a 30 s Timer retries after the last use (D23) ==")
    check_deferred_unload()

    print("== 33. bridge_stop: the bridge of the play shortcut is not stopped from here (B20) ==")
    check_bridge_stop_play()

    print("== 34. pick_path / ask_save_path: pywebview dialog, cancelling returns {ok, cancelled}, no tkinter (B20/B27) ==")
    check_dialogs()

    print("== 35. --dev server: a token per run and Origin (B28) ==")
    check_dev_server()

    print("== 36. stopping and starting the bridge with a slow call: never two bridges (B2/B21) ==")
    check_bridge_stop_then_start()

    print("== 37. the UI's bridge stops by itself when the game closes (B24) ==")
    check_game_closes_stops_bridge()

    print("== 38. 'Play' twice in a row opens only one game (B5) ==")
    check_launch_opening()

    print("== 39. self._lock is not held during slow work (B15) ==")
    check_lock_not_held_during_slow_work()

    print("== 40. the bridge follows the settings (B16/D7) ==")
    check_bridge_follows_settings()

    print("== 41. Ollama: only what the app started, double click and closing the window (B22) ==")
    check_ollama_owner()

    print("== 42. images per game: one worker, one scan and one log for each (I8/D10) ==")
    check_images_per_game()

    print("== 42b. the scan continues while textures remain and the deep one waits longer (I18) ==")
    check_scan_follows_more_and_deep_timeout()

    print("== 43. play marker: a process Windows does not describe is not deleted (B26) ==")
    check_external_marker_liveness()

    print("== 44. Opus-MT download is a job: a new event on each run ==")
    check_opus_download_job()

    print()
    if failures:
        print(f"FAILURES ({len(failures)}): " + ", ".join(failures))
        return 1
    import shutil as _sh  # remove temporary files
    _sh.rmtree(TMP, ignore_errors=True)
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
