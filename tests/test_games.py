"""Tests of game discovery and multi-game profiles (without opening any game)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tests", "_tmp_games")
sys.path.insert(0, ROOT)

from uetl import config, games  # noqa: E402

failures: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}{'' if cond else '  ' + detail}")
    if not cond:
        failures.append(label)


def make_game(root: str, project: str, exe_name: str, size_mb: int = 3) -> str:
    win64 = os.path.join(root, project, "Binaries", "Win64")
    os.makedirs(win64, exist_ok=True)
    exe = os.path.join(win64, exe_name)
    with open(exe, "wb") as fh:
        fh.write(b"MZ" + b"\0" * (size_mb * 1024 * 1024))
    # noise that must not be picked
    for noise in ("UE4SS.dll", "CrashReportClient.exe", "EOSSDK-Win64-Shipping.dll"):
        with open(os.path.join(win64, noise), "wb") as fh:
            fh.write(b"\0" * 1024)
    return exe


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    if os.path.isdir(TMP):
        shutil.rmtree(TMP)
    os.makedirs(TMP, exist_ok=True)

    print("== 1. finds the right executable ==")
    exe = make_game(os.path.join(TMP, "Sakura"), "SakuraGame", "Sakura-Win64-Shipping.exe")
    candidatos = games.find_exe(os.path.join(TMP, "Sakura"))
    check(len(candidatos) >= 1, "found candidates", str(candidatos))
    check(os.path.normcase(candidatos[0]) == os.path.normcase(exe), "picked the *-Shipping.exe", str(candidatos[:2]))
    check(all("crashreport" not in c.lower() for c in candidatos), "ignored CrashReportClient")

    print("== 2. project and profile ==")
    check(games.project_of(exe) == "SakuraGame", "project name", games.project_of(exe))
    check(config.slugify("SakuraGame") == "sakuragame", "slug", config.slugify("SakuraGame"))

    print("== 3. detection ==")
    info = games.detect(os.path.join(TMP, "Sakura"))
    check(info["process"] == "Sakura-Win64-Shipping.exe", "process", info["process"])
    check(info["project"] == "SakuraGame", "project", info["project"])

    print("== 3b. a launcher in the root becomes the real binary ==")
    launcher_root = os.path.join(TMP, "MyGame_1.00")
    os.makedirs(launcher_root, exist_ok=True)
    launcher = os.path.join(launcher_root, "MyGame.exe")
    with open(launcher, "wb") as fh:
        fh.write(b"MZ" + b"\0" * (150 * 1024))  # small launcher
    real = make_game(launcher_root, "MyGame", "MyGame-Win64-Shipping.exe", size_mb=4)
    resolvido, aviso = games.resolve_game_exe(launcher)
    check(os.path.normcase(resolvido) == os.path.normcase(real), "swapped the launcher for the shipping exe",
          resolvido)
    check("launcher" in aviso and "MyGame-Win64-Shipping.exe" in aviso, "warned about the swap", aviso)

    mesmo, aviso2 = games.resolve_game_exe(real)
    check(os.path.normcase(mesmo) == os.path.normcase(real), "the game's binary stays the same", mesmo)
    check(aviso2 == "", "no warning when it already is the binary", aviso2)

    sozinho = os.path.join(TMP, "Loose", "Loose.exe")
    os.makedirs(os.path.dirname(sozinho), exist_ok=True)
    with open(sozinho, "wb") as fh:
        fh.write(b"MZ" + b"\0" * 1024)
    sem_par, aviso3 = games.resolve_game_exe(sozinho)
    check(os.path.normcase(sem_par) == os.path.normcase(sozinho), "no shipping nearby: keeps it", sem_par)
    check(aviso3 == "", "no false warning", aviso3)

    print("== 4. old config migration ==")
    antigo = {
        "process": "MyGame-Win64-Shipping.exe",
        "game_exe": r"D:\Games\MyGame\Binaries\Win64\MyGame-Win64-Shipping.exe",
        "store": "translations.json",
        "api": {"model": "m"},
    }
    migrado = config.migrate(json.loads(json.dumps(antigo)))
    check("games" in migrado and "mygame" in migrado["games"], "created a profile", str(list(migrado.get("games", {}))))
    check(migrado["current"] == "mygame", "set the current one", migrado.get("current"))
    check("game_exe" not in migrado, "removed the loose keys")

    print("== 4b. migration: the legacy game becomes the current one when there is none (N19) ==")
    com_outro = config._deep_merge(
        json.loads(json.dumps(config.DEFAULTS)),
        {"games": {"aaa": {"game_exe": "C:/a/a.exe"}}, "game_exe": "C:/zzz/Zzz-Win64-Shipping.exe"},
    )
    saida = config.migrate(com_outro)
    check(sorted(saida["games"]) == ["aaa", "zzz"], "the legacy one is added next to the profile that already existed", str(list(saida["games"])))
    check(saida["current"] == "zzz", "without 'current' the legacy one is the current (not the first of the list)", saida["current"])
    ja_escolhido = config._deep_merge(
        json.loads(json.dumps(config.DEFAULTS)),
        {"current": "aaa", "games": {"aaa": {"game_exe": "C:/a/a.exe"}}, "game_exe": "C:/zzz/Zzz-Win64-Shipping.exe"},
    )
    check(config.migrate(ja_escolhido)["current"] == "aaa", "a 'current' that was already chosen is not replaced")
    try:
        config.mark_game_used({"games": {"aaa": {}}}, "does-not-exist")
        erro = None
    except config.UnknownGameError as exc:
        erro = exc
    check(erro is not None and "does-not-exist" in str(erro), "mark_game_used raises UnknownGameError", str(erro))
    check(isinstance(erro, KeyError), "and it is still a KeyError for whoever already catches that")

    print("== 5. add_game / active ==")
    cfg = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(cfg, "sakura", {"game_exe": exe, "process": "Sakura-Win64-Shipping.exe", "store": "s/x.json"})
    slug, game = config.active(cfg)
    check(slug == "sakura", "active slug", slug)
    check(game["game_exe"] == exe, "profile's exe", game.get("game_exe"))
    slug2, _ = config.active(cfg, "sakura")
    check(slug2 == "sakura", "explicit choice by --game")

    print("== 6. setup --no-install creates the profile (isolated config) ==")
    cfg_path = os.path.join(TMP, "cli-config.json")
    env = dict(os.environ, UETL_CONFIG=cfg_path)
    res = subprocess.run(
        [sys.executable, os.path.join(ROOT, "uetl.py"), "setup",
         "--game-dir", os.path.join(TMP, "Sakura"), "--no-install"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, env=env,
    )
    print(res.stdout.strip()[-600:])
    check(res.returncode == 0, "setup ran", res.stderr[-300:])
    data = json.load(open(cfg_path, encoding="utf-8"))
    check("sakuragame" in (data.get("games") or {}), "profile created", str(list(data.get("games", {}))))
    check(data.get("current") == "sakuragame", "became the current one", data.get("current"))
    g = data["games"]["sakuragame"]
    check(g["store"].startswith("profiles/"), "store separated per game", g.get("store"))

    res = subprocess.run([sys.executable, os.path.join(ROOT, "uetl.py"), "games"],
                         cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", timeout=60, env=env)
    check("sakuragame" in res.stdout and "*" in res.stdout, "games lists the current one", res.stdout.strip())

    print("== 6b. a repeated setup does not erase what the profile already had (N7) ==")
    extra = {"style": "Polite period drama.", "image_key": "F10", "images": {"backend": "ollama"},
             "launcher_exe": os.path.join(TMP, "Sakura", "Sakura.exe"), "last_used": 1234.5,
             "source_lang": "ko", "lang": "pt-BR"}
    data = json.load(open(cfg_path, encoding="utf-8"))
    data["games"]["sakuragame"].update(extra)
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    res = subprocess.run(
        [sys.executable, os.path.join(ROOT, "uetl.py"), "setup",
         "--game-dir", os.path.join(TMP, "Sakura"), "--no-install"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120, env=env,
    )
    check(res.returncode == 0, "second setup ran", res.stderr[-300:])
    g = json.load(open(cfg_path, encoding="utf-8"))["games"]["sakuragame"]
    for key, value in extra.items():
        if key == "last_used":
            check(g.get(key, 0) >= value, "last_used does not go back", str(g.get(key)))
        else:
            check(g.get(key) == value, f"repeated setup keeps {key}", str(g.get(key)))
    check(g["game_exe"] and g["store"].startswith("profiles/"), "and it still has exe and store", str(g))
    merged = json.loads(json.dumps(config.DEFAULTS))
    config.add_game(merged, "x", {"game_exe": "a.exe", "lang": "fr", "style": "s"})
    config.add_game(merged, "x", {"game_exe": "b.exe"})
    check(merged["games"]["x"] == {"game_exe": "b.exe", "lang": "fr", "style": "s", "source_lang": "ja"},
          "add_game merges into the existing profile; language only gets the default if missing", str(merged["games"]["x"]))

    print()
    if failures:
        print(f"FAILURES ({len(failures)}): " + ", ".join(failures))
        return 1
    import shutil as _sh  # remove temporaries
    _sh.rmtree(TMP, ignore_errors=True)
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
