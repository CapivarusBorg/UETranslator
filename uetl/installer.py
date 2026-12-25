"""Installs UE4SS into the game and copies the uetl_translator mod.

From UE4SS v4 on, the zip creates the ``ue4ss\\`` folder next to the executable and that
folder becomes the *working directory*: ``ue4ss\\Mods``, ``ue4ss\\UE4SS-settings.ini``
and ``ue4ss\\UE4SS.log``. Older versions used the executable's own directory.
Which of the two applies is decided only in ``profiles.ue4ss_dir_for_dir`` (the one that has
the ``.ini``); here :func:`working_dir` is used, which is the same rule. Turning the
injector (:func:`set_ue4ss_enabled`) and the mod (:func:`set_mod_enabled`) on and off also
lives here, so the CLI and the UI do not have copies.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import time
import urllib.request
import zipfile

from . import profiles
from .messages import msg

# Only with "latest" asked for explicitly (``uetl.py install --latest-ue4ss``); the default is the pinned one.
RELEASE_API = "https://api.github.com/repos/UE4SS-RE/RE-UE4SS/releases/latest"

# C5 (a), C22: the UE4SS version uetl installs, the one the mod was tested with. A new UE4SS
# release can break the mod of everybody on the same day, so it is not followed on its own.
# The SHA-256 was computed on the zip downloaded on 26/11/2026 (it matches GitHub's digest);
# "commit" is what that build's UE4SS.dll says in its ProductVersion.
UE4SS_PINNED = {
    "tag": "v4.0.0",
    "commit": "30afe5ff",
    "name": "UE4SS_v4.0.0.zip",
    "size": 8758673,
    "sha256": "251ad0d1381a241750e036f5918cbf2b5d7ec58ebc608cb2dd09d459d0c81e45",
}
UE4SS_DOWNLOADS = "https://github.com/UE4SS-RE/RE-UE4SS/releases/download"
# Written next to the .exe by an install of UE4SS made by uetl: the tag and the SHA-256 of the proxy
# and of UE4SS.dll. No manifest, or files that no longer match it: UE4SS is not uetl's (C22).
UE4SS_MANIFEST = ".uetl-ue4ss.json"
UE4SS_BACKUP_PREFIX = "uetl-backup-ue4ss-"
UE4SS_BACKUP_RECORD = "uetl-backup.json"


# Fase 8: while the interface captures an install it takes each line here, with its code; the CLI prints.
_output = None


def log(message) -> None:
    """One line of the installer (a ``msg("log_...")`` or plain text)."""
    if _output is not None:
        _output(message)
        return
    print(message, flush=True)


@contextlib.contextmanager
def output_to(handler):
    """Send the installer's lines to ``handler`` instead of printing them (one capture at a time)."""
    global _output
    previous = _output
    _output = handler
    try:
        yield
    finally:
        _output = previous


def working_dir(exe_dir: str) -> str:
    """UE4SS working directory (where Mods/ and UE4SS-settings.ini live)."""
    return profiles.ue4ss_dir_for_dir(exe_dir)


def ue4ss_state(exe_dir: str) -> str:
    """The injector is on, turned off by us, or does not exist: ``"on"``, ``"off"`` or ``"missing"``."""
    if os.path.exists(os.path.join(exe_dir, profiles.UE4SS_DLL)):
        return "on"
    if os.path.exists(os.path.join(exe_dir, profiles.UE4SS_DLL_OFF)):
        return "off"
    return "missing"


def ue4ss_present(exe_dir: str) -> bool:
    """UE4SS is in this game folder: the injector (on or off) and the ``UE4SS.dll`` it loads."""
    return ue4ss_state(exe_dir) != "missing" and os.path.isfile(
        os.path.join(working_dir(exe_dir), "UE4SS.dll")
    )


def set_ue4ss_enabled(exe_dir: str, enabled: bool) -> bool:
    """Turns the injector on/off by renaming ``dwmapi.dll``. True if it changed anything.

    Turning it off is just a file name: the game opens with no injection at all and nothing
    is deleted. Without ``dwmapi.dll`` (UE4SS not installed), it does nothing.
    """
    on = os.path.join(exe_dir, profiles.UE4SS_DLL)
    off = os.path.join(exe_dir, profiles.UE4SS_DLL_OFF)
    if enabled:
        if not os.path.exists(off):
            return False
        os.replace(off, on)
        return True
    if not os.path.exists(on):
        return False
    os.replace(on, off)
    return True


def game_running(game_exe: str) -> bool:
    """A process with the name of this game's .exe is running (Windows only; False when unknown)."""
    name = os.path.basename(game_exe or "").casefold()
    if not name:
        return False
    try:
        from .processes import list_processes  # noqa: PLC0415 - ctypes, Windows only
    except Exception:  # noqa: BLE001
        return False
    try:
        return any(proc.name.casefold() == name for proc in list_processes())
    except Exception:  # noqa: BLE001
        return False


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "uetl-installer"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "uetl-installer"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        return resp.read()


def pick_asset(release: dict) -> dict:
    """The main UE4SS zip of a release (``UE4SS_v<version>.zip``), never some other zip (C5 c).

    A release whose main zip changed its name, or that has no assets list or no size
    for it, is refused with the names it has: installing an unknown zip would put
    who-knows-what next to the game's .exe.
    """
    assets = release.get("assets") if isinstance(release, dict) else None
    if not isinstance(assets, list):
        raise RuntimeError("the release has no list of files (assets)")
    names = [str(a.get("name", "")) for a in assets if isinstance(a, dict)]
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        low = str(asset.get("name", "")).lower()
        if low.endswith(".zip") and low.startswith("ue4ss_v"):
            if not isinstance(asset.get("size"), int) or not asset.get("browser_download_url"):
                raise RuntimeError(f"the release does not give the size or the address of {asset.get('name')}")
            return asset
    raise RuntimeError("the release has no UE4SS_v*.zip (files: " + (", ".join(names) or "none") + ")")


def pinned_release() -> dict:
    """The pinned UE4SS (:data:`UE4SS_PINNED`) in the shape of a GitHub release, with its SHA-256 as digest."""
    pin = UE4SS_PINNED
    return {"tag_name": pin["tag"], "assets": [{
        "name": pin["name"],
        "size": pin["size"],
        "browser_download_url": f"{UE4SS_DOWNLOADS}/{pin['tag']}/{pin['name']}",
        "digest": "sha256:" + pin["sha256"],
    }]}


def product_version_of(path: str) -> str:
    """The ``ProductVersion`` text of a DLL, or "" when it has none or cannot be read.

    UE4SS puts the commit of its build there (``30afe5ff`` for v4.0.0); its FileVersion is
    empty or garbage, so it is not used.
    """
    try:
        import ctypes  # noqa: PLC0415
        import struct  # noqa: PLC0415
        from ctypes import wintypes  # noqa: PLC0415

        ver = ctypes.WinDLL("version")
        size = ver.GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(path, 0, size, buf):
            return ""
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(ptr), ctypes.byref(length)):
            return ""
        raw = ctypes.string_at(ptr, length.value)
        for at in range(0, len(raw) - 3, 4):
            language, codepage = struct.unpack("<HH", raw[at:at + 4])
            text = ctypes.c_wchar_p()
            count = wintypes.UINT()
            key = f"\\StringFileInfo\\{language:04x}{codepage:04x}\\ProductVersion"
            if ver.VerQueryValueW(buf, key, ctypes.byref(text), ctypes.byref(count)) and text.value:
                value = text.value.strip()
                if value.isprintable():
                    return value
        return ""
    except Exception:  # noqa: BLE001 - not Windows, not a PE file: no version
        return ""


def engine_version_of(exe: str) -> tuple[int, int]:
    """Reads the FileVersion of the .exe (5.2.1.0 -> (5, 2))."""
    try:
        import ctypes
        from ctypes import wintypes

        ver = ctypes.WinDLL("version")
        size = ver.GetFileVersionInfoSizeW(exe, None)
        if not size:
            return (0, 0)
        buf = ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(exe, 0, size, buf):
            return (0, 0)
        ptr = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)):
            return (0, 0)

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD),
                ("dwProductVersionLS", wintypes.DWORD),
                ("dwFileFlagsMask", wintypes.DWORD),
                ("dwFileFlags", wintypes.DWORD),
                ("dwFileOS", wintypes.DWORD),
                ("dwFileType", wintypes.DWORD),
                ("dwFileSubtype", wintypes.DWORD),
                ("dwFileDateMS", wintypes.DWORD),
                ("dwFileDateLS", wintypes.DWORD),
            ]

        info = ctypes.cast(ptr, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        return (info.dwFileVersionMS >> 16, info.dwFileVersionMS & 0xFFFF)
    except Exception:  # noqa: BLE001
        return (0, 0)


BOM = b"\xef\xbb\xbf"


def set_ini_value(path: str, section: str, key: str, value: str) -> bool:
    """Sets a key in UE4SS-settings.ini without destroying the rest. True if it changed.

    Q5: the file's BOM and line ending (CRLF or LF) stay as they were, and a key
    repeated in the section gets the value in every copy (the reader ends up with the last one).
    """
    with open(path, "rb") as fh:
        raw = fh.read()
    bom = raw.startswith(BOM)
    text = raw[len(BOM):].decode("utf-8", errors="replace") if bom else raw.decode("utf-8", errors="replace")
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.replace("\r\n", "\n").split("\n")
    if text.endswith("\n"):
        lines.pop()  # the "" after the last line break
    new_line = f"{key} = {value}"

    def section_of(line: str) -> str | None:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            return stripped[1:-1].strip()
        return None

    current = None
    found = False
    changed = False
    for i, line in enumerate(lines):
        name = section_of(line)
        if name is not None:
            current = name
            continue
        stripped = line.strip()
        if current == section and "=" in stripped and stripped.split("=", 1)[0].strip().lower() == key.lower():
            found = True
            if line != new_line:
                lines[i] = new_line
                changed = True

    if not found:
        at = next((i + 1 for i, line in enumerate(lines) if section_of(line) == section), None)
        if at is None:
            lines += ["", f"[{section}]", new_line]
        else:
            lines.insert(at, new_line)
        changed = True
    if not changed:
        return False
    body = eol.join(lines) + eol
    with open(path, "wb") as fh:
        fh.write((BOM if bom else b"") + body.encode("utf-8"))
    return True


def _set_listing(mods_txt: str, enabled: bool, name: str = profiles.MOD_NAME) -> bool:
    """Writes ``<name> : 1/0`` in mods.txt (if the line exists). True if it changed anything."""
    if not os.path.exists(mods_txt):
        return False
    with open(mods_txt, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    want = f"{name} : {1 if enabled else 0}\n"
    for i, line in enumerate(lines):
        if line.split(":")[0].strip().lower() == name:
            if lines[i] == want:
                return False
            lines[i] = want
            with open(mods_txt, "w", encoding="utf-8", newline="\n") as fh:
                fh.writelines(lines)
            return True
    return False


def _listing_state(mods_txt: str, name: str = profiles.MOD_NAME) -> bool | None:
    """What mods.txt says about the mod: True (1), False (0) or None (no line)."""
    if not os.path.exists(mods_txt):
        return None
    with open(mods_txt, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.split(":")
            if parts[0].strip().lower() == name:
                return len(parts) > 1 and parts[1].strip() not in ("0", "")
    return None


def mod_listing(work_dir: str, name: str = profiles.MOD_NAME) -> bool | None:
    """Only mods.txt: True/False if the mod is listed as on/off, None if it is not listed."""
    return _listing_state(profiles.mods_txt_in(work_dir), name)


def mod_enabled(work_dir: str, name: str = profiles.MOD_NAME) -> bool | None:
    """Does the mod load in the game? None if it is not installed (no ``scripts/main.lua``).

    UE4SS loads the mod when ``Mods/<name>/enabled.txt`` exists **or** ``mods.txt``
    says ``<name> : 1``: either one is enough.
    """
    mod_dir = profiles.mod_dir_in(work_dir, name)
    if not os.path.isfile(os.path.join(mod_dir, "scripts", "main.lua")):
        return None
    return os.path.exists(os.path.join(mod_dir, "enabled.txt")) or bool(mod_listing(work_dir, name))


def set_mod_enabled(work_dir: str, enabled: bool, name: str = profiles.MOD_NAME) -> bool:
    """Turns the mod on or off in the game. True if it changed anything.

    Turning it off deletes ``enabled.txt`` and writes ``<name> : 0`` in mods.txt (if the line
    exists); turning it on creates an empty ``enabled.txt`` and writes ``: 1``. Touching only
    one of the two does not turn it off: the other still loads the mod. Mod not installed: does nothing.
    """
    if mod_enabled(work_dir, name) is None:
        return False
    flag = os.path.join(profiles.mod_dir_in(work_dir, name), "enabled.txt")
    changed = _set_listing(profiles.mods_txt_in(work_dir), enabled, name)
    if enabled and not os.path.exists(flag):
        open(flag, "w", encoding="utf-8").close()
        changed = True
    elif not enabled and os.path.exists(flag):
        os.remove(flag)
        changed = True
    return changed


def check_download(blob: bytes, asset: dict) -> None:
    """Refuse a download that is not what GitHub says the asset is (size, and SHA-256 when it gives one)."""
    if len(blob) != asset.get("size"):
        raise RuntimeError(f"the download has {len(blob)} bytes, the release says {asset['size']}")
    algorithm, _sep, expected = (asset.get("digest") or "").partition(":")
    if algorithm == "sha256" and expected:
        actual = hashlib.sha256(blob).hexdigest()
        if actual.lower() != expected.strip().lower():
            raise RuntimeError(f"the download's SHA-256 is {actual}, the release says {expected}")


def _zip_targets(zf: zipfile.ZipFile, exe_dir: str) -> list[tuple[zipfile.ZipInfo, str]]:
    """Where each zip member would land; raises if any one would leave the game folder."""
    root = os.path.abspath(exe_dir)
    out = []
    for member in zf.infolist():
        name = member.filename
        if os.path.isabs(name) or name.startswith(("/", "\\")) or os.path.splitdrive(name)[0]:
            raise RuntimeError(f"the zip has an absolute path: {name!r}")
        target = os.path.normpath(os.path.join(root, name))
        if os.path.commonpath([root, target]) != root:
            raise RuntimeError(f"the zip has a path outside the game folder: {name!r}")
        out.append((member, target))
    return out


def _merge_mods_txt(existing: str, bundled: str) -> bool:
    """Add to ``existing`` the mod lines of ``bundled`` it does not have; the user's lines stay as they are."""
    with open(existing, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    have = {line.split(":")[0].strip().lower() for line in lines if ":" in line and not line.lstrip().startswith(";")}
    missing = []
    for line in bundled.splitlines():
        name = line.split(":")[0].strip().lower()
        if ":" in line and not line.lstrip().startswith(";") and name not in have:
            missing.append(line.rstrip() + "\n")
            have.add(name)
    if not missing:
        return False
    # UE4SS wants "Keybinds" last: the new lines go before it.
    insert_at = len(lines)
    for i, line in enumerate(lines):
        if line.split(":")[0].strip().lower() == "keybinds":
            insert_at = i
            break
    if insert_at == len(lines) and lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    lines[insert_at:insert_at] = missing
    with open(existing, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(lines)
    return True


def _zip_layout_problem(zf: zipfile.ZipFile) -> str:
    """Why this zip is not a UE4SS the game would load, or "" (C5 b).

    The proxy (``dwmapi.dll``) must land next to the game's ``.exe`` and ``UE4SS.dll``
    with its ``UE4SS-settings.ini`` next to the ``.exe`` or in ``ue4ss\\``: a zip with
    everything inside one more folder would install a UE4SS that never starts.
    """
    names = {m.filename.replace("\\", "/").lower() for m in zf.infolist() if not m.is_dir()}
    if profiles.UE4SS_DLL.lower() not in names:
        return f"{profiles.UE4SS_DLL} is not at the top of the zip"
    for folder in ("", "ue4ss/"):
        if folder + "ue4ss.dll" in names:
            if folder + profiles.UE4SS_SETTINGS.lower() not in names:
                return f"{profiles.UE4SS_SETTINGS} is not next to UE4SS.dll in the zip"
            return ""
    return "UE4SS.dll is neither at the top of the zip nor in ue4ss\\"


def _final_targets(targets: list[tuple[zipfile.ZipInfo, str]], exe_dir: str) -> list[tuple[zipfile.ZipInfo, str]]:
    """The files of the zip (no folders) and where each one is written.

    C8: when the player turned the injector off, the new proxy is put in place still off.
    """
    proxy = os.path.normcase(os.path.join(os.path.abspath(exe_dir), profiles.UE4SS_DLL))
    stay_off = ue4ss_state(exe_dir) == "off"
    out = []
    for member, target in targets:
        if member.is_dir():
            continue
        if stay_off and os.path.normcase(target) == proxy:
            target = os.path.join(exe_dir, profiles.UE4SS_DLL_OFF)
        out.append((member, target))
    return out


def extract_ue4ss(blob: bytes, exe_dir: str) -> None:
    """Unpack the UE4SS zip into the game folder, all of it or nothing (C5 b, C6).

    Every path is checked first, and the zip must have the layout UE4SS needs. The
    files that are already there must be writable (a DLL held by the open game is
    not), then each file is written next to its place with a temporary name and only
    at the end put in place: a failure on the way leaves the old files as they were.

    The player's own ``UE4SS-settings.ini`` is kept (install_mod still sets the
    engine version in it) and an existing ``Mods/mods.txt`` only gets the lines it
    lacks: reinstalling UE4SS must not undo what they configured.
    """
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        targets = _zip_targets(zf, exe_dir)  # nothing is written until every path passed
        problem = _zip_layout_problem(zf)
        if problem:
            raise RuntimeError(f"this zip is not a UE4SS the game can load: {problem}")
        plan: list[tuple[zipfile.ZipInfo, str]] = []
        merges: list[tuple[str, str]] = []
        if ue4ss_state(exe_dir) == "off":
            log(msg("log_install_ue4ss_off", file=profiles.UE4SS_DLL_OFF))
        for member, target in _final_targets(targets, exe_dir):
            base = os.path.basename(target).lower()
            parent = os.path.basename(os.path.dirname(target)).lower()
            if os.path.exists(target) and base == "ue4ss-settings.ini":
                log(msg("log_install_kept_file", file=os.path.relpath(target, exe_dir)))
                continue
            if os.path.exists(target) and base == "mods.txt" and parent == "mods":
                merges.append((target, zf.read(member).decode("utf-8", errors="replace")))
                continue
            plan.append((member, target))
        busy = []
        for _member, target in plan + [(None, t) for t, _ in merges]:
            if os.path.exists(target):
                try:
                    with open(target, "r+b"):
                        pass
                except OSError:
                    busy.append(os.path.relpath(target, exe_dir))
        if busy:
            raise RuntimeError("these files cannot be written (is the game open?): " + ", ".join(busy[:5]))
        staged: list[tuple[str, str]] = []
        try:
            for member, target in plan:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                temp = target + ".uetl-new"
                with zf.open(member) as src, open(temp, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                staged.append((temp, target))
        except BaseException:
            for temp, _target in staged:
                with contextlib.suppress(OSError):
                    os.remove(temp)
            raise
        for temp, target in staged:
            os.replace(temp, target)
        for target, bundled in merges:
            if _merge_mods_txt(target, bundled):
                log(msg("log_install_mods_added", file=os.path.relpath(target, exe_dir)))
    missing = [] if ue4ss_state(exe_dir) != "missing" else [profiles.UE4SS_DLL]
    if not os.path.isfile(os.path.join(working_dir(exe_dir), "UE4SS.dll")):
        missing.append("UE4SS.dll")
    if missing:
        raise RuntimeError("after extracting, these files are not where UE4SS needs them: " + ", ".join(missing))


# ------------------------------------------------------------ whose UE4SS is it (C22)
def _proxy_file(exe_dir: str) -> str:
    """The injector as it is on disk now: ``dwmapi.dll``, or the renamed one when turned off."""
    off = os.path.join(exe_dir, profiles.UE4SS_DLL_OFF)
    return off if ue4ss_state(exe_dir) == "off" else os.path.join(exe_dir, profiles.UE4SS_DLL)


def _core_digests(exe_dir: str) -> dict[str, str | None]:
    """SHA-256 of the two files that make a UE4SS what it is: the injector and ``UE4SS.dll``."""
    return {
        profiles.UE4SS_DLL: _sha256_of(_proxy_file(exe_dir)),
        "UE4SS.dll": _sha256_of(os.path.join(working_dir(exe_dir), "UE4SS.dll")),
    }


def _write_ue4ss_manifest(exe_dir: str, tag: str) -> None:
    data = {"tag": tag, "files": _core_digests(exe_dir)}
    with open(os.path.join(exe_dir, UE4SS_MANIFEST), "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")


def _read_ue4ss_manifest(exe_dir: str) -> dict | None:
    try:
        with open(os.path.join(exe_dir, UE4SS_MANIFEST), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
        return None
    return data


def ue4ss_backups(exe_dir: str) -> list[str]:
    """The backup folders of a replaced UE4SS next to the .exe (names), oldest first."""
    try:
        names = os.listdir(exe_dir)
    except OSError:
        return []
    return sorted(name for name in names if name.startswith(UE4SS_BACKUP_PREFIX)
                  and os.path.isfile(os.path.join(exe_dir, name, UE4SS_BACKUP_RECORD)))


def ue4ss_info(exe_dir: str) -> dict:
    """What UE4SS this game folder has, and who put it there (C22).

    * ``origin``: ``"missing"``; ``"uetl"`` (a manifest whose files still match); ``"changed"``
      (a manifest, but the injector or ``UE4SS.dll`` changed since: another mod replaced it);
      ``"unknown"`` (no manifest: another mod, or uetl before the manifest existed). Only
      ``"uetl"`` is ever replaced without the player asking.
    * ``version``: the manifest's tag for uetl's own; else the ProductVersion of ``UE4SS.dll``
      (a commit, like ``30afe5ff``), "" when the DLL has none.
    * ``pinned``: the version uetl installs; ``same``: the game has that build (also when
      someone else installed it).
    * ``layout``: ``"v4"`` (``ue4ss\\`` next to the .exe) or ``"old"`` (UE4SS before v4, working
      from the .exe folder, with its mods in ``<exe>\\Mods``).
    * ``backup``: the newest backup folder of a UE4SS uetl replaced ("" when there is none), and
      ``backup_version`` the version that UE4SS had.
    """
    pin = UE4SS_PINNED
    backups = ue4ss_backups(exe_dir)
    info = {"origin": "missing", "version": "", "pinned": pin["tag"], "same": False,
            "layout": "", "backup": backups[-1] if backups else "", "backup_version": ""}
    if backups:
        try:
            with open(os.path.join(exe_dir, backups[-1], UE4SS_BACKUP_RECORD), encoding="utf-8") as fh:
                info["backup_version"] = str(json.load(fh).get("version") or "")
        except (OSError, ValueError, AttributeError):
            pass
    if not ue4ss_present(exe_dir):
        return info
    info["layout"] = "old" if os.path.normcase(working_dir(exe_dir)) == os.path.normcase(exe_dir) else "v4"
    manifest = _read_ue4ss_manifest(exe_dir)
    if manifest is not None and manifest["files"] == _core_digests(exe_dir):
        info["origin"], info["version"] = "uetl", str(manifest.get("tag") or "")
        info["same"] = info["version"] == pin["tag"]
        return info
    info["origin"] = "changed" if manifest is not None else "unknown"
    version = product_version_of(os.path.join(working_dir(exe_dir), "UE4SS.dll"))
    info["version"] = version
    info["same"] = bool(version) and (version == pin["tag"] or version.lower().startswith(pin["commit"]))
    return info


def _backup_ue4ss(blob: bytes, exe_dir: str, version: str) -> str:
    """Copy aside every file the zip would overwrite, before a UE4SS that is not uetl's is replaced.

    The copy keeps the paths (relative to the .exe folder) in ``uetl-backup-ue4ss-<date>\\``,
    with a record of what was copied and of which files the swap creates, so that
    :func:`restore_ue4ss` can put the old UE4SS back as it was. The player's other mods
    are not copied: the zip does not touch them.
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    folder = os.path.join(exe_dir, UE4SS_BACKUP_PREFIX + stamp)
    n = 1
    while os.path.exists(folder):
        n += 1
        folder = os.path.join(exe_dir, f"{UE4SS_BACKUP_PREFIX}{stamp}-{n}")
    with zipfile.ZipFile(io.BytesIO(blob)) as zf:
        targets = [target for _member, target in _final_targets(_zip_targets(zf, exe_dir), exe_dir)]
    targets.append(os.path.join(exe_dir, UE4SS_MANIFEST))
    saved, created = [], []
    try:
        for target in targets:
            rel = os.path.relpath(target, exe_dir).replace(os.sep, "/")
            if os.path.isfile(target):
                copy = os.path.join(folder, *rel.split("/"))
                os.makedirs(os.path.dirname(copy), exist_ok=True)
                shutil.copy2(target, copy)
                saved.append(rel)
            elif not os.path.exists(target):
                created.append(rel)
        record = {"made": stamp, "version": version, "saved": saved, "created": created}
        with open(os.path.join(folder, UE4SS_BACKUP_RECORD), "w", encoding="utf-8", newline="\n") as fh:
            json.dump(record, fh, indent=1)
            fh.write("\n")
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return folder


def restore_ue4ss(game_exe: str) -> int:
    """Put back the UE4SS that uetl replaced (the newest backup), as it was before (C22).

    The files the swap created are removed and the copied ones go back to their places;
    the translation mod stays installed and listed. The backup folder goes away at the end.
    """
    exe_dir = os.path.dirname(os.path.abspath(game_exe))
    backups = ue4ss_backups(exe_dir)
    if not backups:
        log(msg("log_restore_no_backup"))
        return 2
    if game_running(game_exe):
        log(msg("log_restore_game_open"))
        return 2
    folder = os.path.join(exe_dir, backups[-1])
    try:
        with open(os.path.join(folder, UE4SS_BACKUP_RECORD), encoding="utf-8") as fh:
            record = json.load(fh)
        saved = [str(rel) for rel in record.get("saved", [])]
        created = [str(rel) for rel in record.get("created", [])]
    except (OSError, ValueError, AttributeError) as exc:
        log(msg("log_restore_backup_unreadable", backup=backups[-1], error=exc))
        return 2
    root = os.path.abspath(exe_dir)

    def place(rel: str) -> str:
        target = os.path.normpath(os.path.join(root, *rel.split("/")))
        if os.path.commonpath([root, target]) != root:
            raise RuntimeError(f"the backup has a path outside the game folder: {rel!r}")
        return target

    try:
        pairs = [(os.path.join(folder, *rel.split("/")), place(rel)) for rel in saved]
        doomed = [place(rel) for rel in created]
        missing = [os.path.relpath(src, folder) for src, _target in pairs if not os.path.isfile(src)]
        if missing:
            raise RuntimeError("files are missing from the backup: " + ", ".join(missing[:5]))
        busy = []
        for path in [target for _src, target in pairs] + doomed:
            if os.path.isfile(path):
                try:
                    with open(path, "r+b"):
                        pass
                except OSError:
                    busy.append(os.path.relpath(path, exe_dir))
        if busy:
            raise RuntimeError("these files cannot be written (is the game open?): " + ", ".join(busy[:5]))
        staged = []
        try:
            for src, target in pairs:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(src, target + ".uetl-new")
                staged.append(target)
        except BaseException:
            for target in staged:
                with contextlib.suppress(OSError):
                    os.remove(target + ".uetl-new")
            raise
    except (RuntimeError, OSError) as exc:
        log(msg("log_restore_failed", error=exc))
        return 2
    for path in doomed:
        with contextlib.suppress(OSError):
            os.remove(path)
        parent = os.path.dirname(path)
        while os.path.normcase(parent) != os.path.normcase(root):  # folders the swap made and left empty
            try:
                os.rmdir(parent)
            except OSError:
                break
            parent = os.path.dirname(parent)
    for target in staged:
        os.replace(target + ".uetl-new", target)
    work = working_dir(exe_dir)
    if os.path.isdir(profiles.mod_dir_in(work)):
        ensure_mod_listed(os.path.join(work, "Mods", "mods.txt"))  # the restored mods.txt may predate it
    shutil.rmtree(folder, ignore_errors=True)
    version = record.get("version") or "?"
    log(msg("log_restore_done", version=version, folder=exe_dir))
    return 0


def ensure_mod_listed(mods_txt: str) -> bool:
    if not os.path.exists(mods_txt):
        os.makedirs(os.path.dirname(mods_txt), exist_ok=True)
        with open(mods_txt, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("; Mods sorted by load order\n")
            fh.write(f"{profiles.MOD_NAME} : 1\n")
        return True
    with open(mods_txt, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    for line in lines:
        if line.split(":")[0].strip().lower() == profiles.MOD_NAME:
            return False

    # UE4SS requires "Keybinds" to come last: we insert before it.
    insert_at = len(lines)
    for i, line in enumerate(lines):
        if line.split(":")[0].strip().lower() == "keybinds":
            insert_at = i
            while insert_at > 0 and (not lines[insert_at - 1].strip() or lines[insert_at - 1].lstrip().startswith(";")):
                insert_at -= 1
            break
    if insert_at == len(lines) and lines and not lines[-1].endswith("\n"):
        lines[-1] = lines[-1] + "\n"
    lines.insert(insert_at, f"{profiles.MOD_NAME} : 1\n")
    with open(mods_txt, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(lines)
    return True


def remove_mod_listing(mods_txt: str, name: str = profiles.MOD_NAME) -> bool:
    """Remove only this mod's entries from mods.txt, preserving every other line."""
    if not os.path.isfile(mods_txt):
        return False
    with open(mods_txt, "r", encoding="utf-8", errors="replace") as fh:
        lines = fh.readlines()
    remaining = [line for line in lines if line.split(":", 1)[0].strip().lower() != name.lower()]
    if len(remaining) == len(lines):
        return False
    with open(mods_txt, "w", encoding="utf-8", newline="\n") as fh:
        fh.writelines(remaining)
    return True


def uninstall_mod(exe: str) -> dict[str, list[str]]:
    """Remove the uetl mod from the game's UE4SS folder, leaving UE4SS and other mods intact."""
    from .games import resolve_game_exe  # late import: games imports from here

    resolved, note = resolve_game_exe(exe)
    if note:
        log(msg("log_install_launcher", launcher=os.path.basename(exe), exe=os.path.basename(resolved)))
    exe = resolved
    exe_dir = os.path.dirname(os.path.abspath(exe))
    work = working_dir(exe_dir)
    exe_dir_real = os.path.realpath(exe_dir)
    work_real = os.path.realpath(work)
    if os.path.commonpath([exe_dir_real, work_real]) != exe_dir_real:
        raise RuntimeError(f"refusing to remove mod outside the game folder: {work}")

    work_dirs = [work]
    if os.path.normcase(os.path.abspath(work)) != os.path.normcase(os.path.abspath(exe_dir)):
        work_dirs.append(exe_dir)

    targets: list[tuple[str, str, str]] = []
    for folder in work_dirs:
        folder_real = os.path.realpath(folder)
        if os.path.commonpath([exe_dir_real, folder_real]) != exe_dir_real:
            raise RuntimeError(f"refusing to remove mod outside the game folder: {folder}")
        mods_dir = os.path.join(folder, "Mods")
        mods_dir_real = os.path.realpath(mods_dir)
        if os.path.commonpath([folder_real, mods_dir_real]) != folder_real:
            raise RuntimeError(f"refusing to remove mod outside the UE4SS Mods folder: {mods_dir}")

        mod_dir = profiles.mod_dir_in(folder)
        mods_txt = os.path.join(mods_dir, "mods.txt")
        if os.path.islink(mods_txt):
            raise RuntimeError(f"refusing to edit a linked mods.txt: {mods_txt}")
        if os.path.islink(mod_dir):
            action = "link"
        elif os.path.isdir(mod_dir):
            mod_dir_real = os.path.realpath(mod_dir)
            if os.path.dirname(mod_dir_real) != mods_dir_real:
                raise RuntimeError(f"refusing to remove mod outside the UE4SS Mods folder: {mod_dir}")
            action = "folder"
        elif os.path.lexists(mod_dir):
            raise RuntimeError(f"expected a mod folder but found another file: {mod_dir}")
        else:
            action = ""
        targets.append((mod_dir, mods_txt, action))

    removed_dirs: list[str] = []
    updated_mod_lists: list[str] = []
    for mod_dir, mods_txt, action in targets:
        if action == "link":
            os.unlink(mod_dir)
            removed_dirs.append(mod_dir)
            log(msg("log_uninstall_link", path=mod_dir))
        elif action == "folder":
            shutil.rmtree(mod_dir)
            removed_dirs.append(mod_dir)
            log(msg("log_uninstall_folder", path=mod_dir))

        if remove_mod_listing(mods_txt):
            updated_mod_lists.append(mods_txt)
            log(msg("log_uninstall_mods_txt", path=mods_txt))

    if not removed_dirs and not updated_mod_lists:
        log(msg("log_uninstall_absent"))
    return {"removed_dirs": removed_dirs, "updated_mod_lists": updated_mod_lists}


MOD_MANIFEST = ".uetl-mod.json"


def _sha256_of(path: str) -> str | None:
    """SHA-256 of a file, or None when it cannot be read (missing, a folder, locked)."""
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 16), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _mod_source_files(mod_source: str) -> dict[str, str]:
    """The files the mod ships, as ``{"scripts/main.lua": absolute path}`` (``enabled.txt`` is the user's)."""
    out = {}
    for root, _dirs, files in os.walk(mod_source):
        rel = os.path.relpath(root, mod_source)
        for name in files:
            if rel == "." and (name == "enabled.txt" or name == MOD_MANIFEST):
                continue
            key = name if rel == "." else f"{rel}/{name}".replace(os.sep, "/")
            out[key] = os.path.join(root, name)
    return out


def _read_mod_manifest(mod_dir: str) -> dict[str, str] | None:
    """What the last copy wrote (``{rel: sha256}``), or None when there is no readable manifest."""
    try:
        with open(os.path.join(mod_dir, MOD_MANIFEST), encoding="utf-8") as fh:
            files = json.load(fh).get("files")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(files, dict):
        return None
    return {str(k): str(v) for k, v in files.items()}


def mod_check(mod_dir: str, mod_source: str) -> dict:
    """Compare the mod copy inside the game with the app's mod (C1).

    ``status`` is ``"missing"`` (no ``scripts/main.lua``), ``"current"`` (every file
    the app ships is there with the same content), ``"outdated"`` (some file differs
    and is what an earlier uetl copied, or there is no manifest to tell) or
    ``"edited"`` (some file differs from what uetl copied: changed by hand, e.g. the
    ``CONFIG`` of ``images.lua``). ``edited`` and ``outdated`` list the files.
    """
    result = {"status": "missing", "edited": [], "outdated": []}
    if not os.path.isfile(os.path.join(mod_dir, "scripts", "main.lua")):
        return result
    manifest = _read_mod_manifest(mod_dir)
    source = _mod_source_files(mod_source)
    for rel, src_path in sorted(source.items()):
        have = _sha256_of(os.path.join(mod_dir, *rel.split("/")))
        if have == _sha256_of(src_path):
            continue
        if have is not None and manifest is not None and manifest.get(rel) not in (None, have):
            result["edited"].append(rel)
        else:  # older copy, a file this version added, or no manifest to tell
            result["outdated"].append(rel)
    if manifest is not None:  # a file an earlier version shipped and this one dropped
        for rel in sorted(set(manifest) - set(source)):
            if os.path.isfile(os.path.join(mod_dir, *rel.split("/"))):
                result["outdated"].append(rel)
    if result["edited"]:
        result["status"] = "edited"
    elif result["outdated"]:
        result["status"] = "outdated"
    else:
        result["status"] = "current"
    return result


def mod_status(work_dir: str, mod_source: str, name: str = profiles.MOD_NAME) -> str:
    """:func:`mod_check` of the mod inside a UE4SS working directory: only the status word."""
    return mod_check(profiles.mod_dir_in(work_dir, name), mod_source)["status"]


def _write_mod_manifest(mod_source: str, dest: str) -> None:
    files = {rel: _sha256_of(path) for rel, path in sorted(_mod_source_files(mod_source).items())}
    path = os.path.join(dest, MOD_MANIFEST)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"version": 1, "files": files}, fh, indent=1, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)


def _sync_mod_files(mod_source: str, dest: str) -> None:
    """Copy mod_source over dest; drop code files the new version no longer has.

    Only folders that ship with the mod (e.g. scripts/) are pruned, so data the
    game or the bridge writes next to them is left alone. ``enabled.txt`` is the
    on/off switch (see :func:`set_mod_enabled`) and belongs to the user, so it is
    never copied: ``install_mod`` decides whether it should exist. The copy ends
    with ``.uetl-mod.json``: the SHA-256 of each file copied, which lets
    :func:`mod_check` tell an older copy from a file edited by hand.
    """
    os.makedirs(dest, exist_ok=True)
    for root, dirs, files in os.walk(mod_source):
        rel = os.path.relpath(root, mod_source)
        target = dest if rel == "." else os.path.join(dest, rel)
        os.makedirs(target, exist_ok=True)
        for name in files:
            if rel == "." and name in ("enabled.txt", MOD_MANIFEST):
                continue
            shutil.copy2(os.path.join(root, name), os.path.join(target, name))
        if rel != ".":
            for name in os.listdir(target):
                path = os.path.join(target, name)
                if os.path.isfile(path) and name not in files:
                    os.remove(path)
    _write_mod_manifest(mod_source, dest)


def update_mod(exe: str, mod_source: str, overwrite_edited: bool = False) -> bool:
    """Bring the mod copy inside the game up to the app's (C1.2). True if it copied.

    Only the mod's own files and the manifest: no network, and the ``.ini``, the
    ``mods.txt`` and the on/off switch stay as they are. A game without the mod
    (or without UE4SS) is left alone: that is a job for :func:`install`. A copy
    with a file edited by hand is only overwritten with ``overwrite_edited``.
    """
    exe_dir = os.path.dirname(os.path.abspath(exe))
    return update_mod_at(profiles.mod_dir_in(working_dir(exe_dir)), mod_source, overwrite_edited)


def update_mod_at(mod_dir: str, mod_source: str, overwrite_edited: bool = False) -> bool:
    """:func:`update_mod` for a mod folder given directly (``play --mod-dir``)."""
    status = mod_check(mod_dir, mod_source)["status"]
    if status in ("missing", "current") or (status == "edited" and not overwrite_edited):
        return False
    _sync_mod_files(mod_source, mod_dir)
    return True


#: What the player made in a mod folder (not part of the mod's source): it moves with the mod (C7).
MOD_DATA = ("images", "cache.lua", "settings.lua")


def _move_mod_data(old: str, new: str) -> list[str]:
    """Move the player's data from an old mod folder into the new one; returns what moved.

    ``images\\`` (the translated textures, ``overrides.json``) is merged: a file the new
    folder already has stays the new folder's. ``cache.lua`` and ``settings.lua`` move
    only when the new folder has none (the bridge writes them again anyway).
    """
    moved: list[str] = []
    for name in MOD_DATA:
        src = os.path.join(old, name)
        dst = os.path.join(new, name)
        if not os.path.exists(src):
            continue
        if os.path.isdir(src):
            count = 0
            for root, _dirs, files in os.walk(src):
                for file_name in files:
                    rel = os.path.relpath(os.path.join(root, file_name), src)
                    target = os.path.join(dst, rel)
                    if os.path.exists(target):
                        continue
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    shutil.move(os.path.join(root, file_name), target)
                    count += 1
            if count:
                moved.append(f"{name}\\ ({count} files)")
        elif not os.path.exists(dst):
            os.makedirs(new, exist_ok=True)
            shutil.move(src, dst)
            moved.append(name)
    return moved


def engine_for_ini(exe: str, engine: str | None = None) -> tuple[int, int]:
    """The engine version to write into ``UE4SS-settings.ini``, or (0, 0) for none (C9).

    The profile's ``engine`` ("4.27") wins when it is set; otherwise the
    ``FileVersion`` of the .exe. Only an Unreal version (4 to 6) is written: a game
    whose .exe says 1.7 (its own version, not the engine's) leaves the .ini alone.
    """
    major = minor = 0
    if engine:
        head, _sep, tail = str(engine).strip().partition(".")
        if head.isdigit():
            major, minor = int(head), int(tail) if tail.isdigit() else 0
    if not major:
        major, minor = engine_version_of(exe)
    if not 4 <= major <= 6:
        return (0, 0)
    return (major, minor)


def install_mod(exe: str, mod_source: str, dry_run: bool = False, engine: str | None = None) -> int:
    """Copies the mod to the right place and adjusts ini/mods.txt (without downgrading UE4SS)."""
    from .games import resolve_game_exe  # late import: games imports from here

    resolved, note = resolve_game_exe(exe)
    if note:
        log(msg("log_install_launcher", launcher=os.path.basename(exe), exe=os.path.basename(resolved)))
    exe = resolved
    exe_dir = os.path.dirname(os.path.abspath(exe))
    work = working_dir(exe_dir)
    major, minor = engine_for_ini(exe, engine)
    if engine and major:
        found = engine_version_of(exe)
        if 4 <= found[0] <= 6 and found != (major, minor):
            # the profile wins (C9); said, in case the game was updated to another engine since
            log(msg("log_install_engine_from_profile", profile=f"{major}.{minor}", exe=f"{found[0]}.{found[1]}"))

    dest = profiles.mod_dir_in(work)
    log(msg("log_install_work_dir", path=work))
    log(msg("log_install_dest", path=dest))

    stray = profiles.mod_dir_in(exe_dir)
    if os.path.abspath(stray) != os.path.abspath(dest) and os.path.isdir(stray):
        if dry_run:
            log(f"[dry-run] would move the data of the copy in the wrong place and remove it: {stray}")
        else:
            moved = _move_mod_data(stray, dest)
            if moved:
                log(msg("log_install_stray_moved", files=", ".join(moved), dest=dest))
            shutil.rmtree(stray)
            log(msg("log_install_stray_removed", path=stray))

    if dry_run:
        return 0

    # Update in place: overwrite the mod's own files and never delete the
    # folder.  Deleting it and copying back from memory lost cache.lua and
    # images/ when the game was open (pending.txt is locked, rmtree stopped
    # halfway).  Runtime data (cache.lua, pending.txt, uetl.log, settings.lua,
    # images/) is not part of mod_source, so it is never touched.
    kept = [
        name for name in ("cache.lua", "pending.txt", "uetl.log", "settings.lua", "images")
        if os.path.exists(os.path.join(dest, name))
    ]
    was_enabled = mod_enabled(work)  # None: first install; False: the user turned it off
    first_install = not os.path.isdir(dest)
    _sync_mod_files(mod_source, dest)
    if was_enabled is not False:
        set_mod_enabled(work, True)
    if kept:
        log(msg("log_install_kept", files=", ".join(kept)))
    log(msg("log_install_mod_done_off", path=dest) if was_enabled is False else msg("log_install_mod_done", path=dest))

    ini = os.path.join(work, profiles.UE4SS_SETTINGS)
    if os.path.exists(ini):
        changed = []
        if major:
            if set_ini_value(ini, "EngineVersionOverride", "MajorVersion", str(major)):
                changed.append(f"MajorVersion={major}")
            if set_ini_value(ini, "EngineVersionOverride", "MinorVersion", str(minor)):
                changed.append(f"MinorVersion={minor}")
        # The consoles are turned off once, on the first install: a player who turned one on
        # afterwards keeps it on (C9). Their windows open with the game and take the front from it,
        # which can leave its buttons dead (see game_window). UE4SS reads the three from [Debug].
        for key in ("ConsoleEnabled", "GuiConsoleEnabled", "GuiConsoleVisible"):
            if first_install and set_ini_value(ini, "Debug", key, "0"):
                changed.append(f"{key}=0")
        log(msg("log_install_settings_changed", file=profiles.UE4SS_SETTINGS, changes=", ".join(changed)) if changed
            else msg("log_install_settings_ok", file=profiles.UE4SS_SETTINGS))
    else:
        log(msg("log_install_settings_missing", file=profiles.UE4SS_SETTINGS, path=ini))

    if ensure_mod_listed(profiles.mods_txt_in(work)):
        log(msg("log_install_mods_txt_added"))
        if was_enabled is False:
            set_mod_enabled(work, False)  # the line was missing and was added as ": 1"
    else:
        log(msg("log_install_mods_txt_had"))

    log("")
    log(msg("log_install_next_step", dest=dest))
    return 0


def install(game_exe: str, mod_source: str, dry_run: bool = False, release: dict | None = None,
            engine: str | None = None, replace_ue4ss: bool = False, latest: bool = False) -> int:
    """Install UE4SS (when needed) and the mod.

    C22: the UE4SS that goes in is the pinned one (:data:`UE4SS_PINNED`); ``latest`` asks GitHub
    for its newest release instead, and ``release`` (tests) gives one. What is already there:

    * uetl's own UE4SS (manifest) of the same version: only the mod (C1.5, no download);
    * uetl's own UE4SS of another version: replaced, without asking;
    * a UE4SS uetl did not put there (no manifest, or one that no longer matches): never replaced
      on its own. The mod goes into it and the log says how to swap it; ``replace_ue4ss`` swaps
      it, after copying the files it overwrites to ``uetl-backup-ue4ss-<date>\``
      (:func:`restore_ue4ss` puts them back). A UE4SS from before v4 is not swapped: its mods live
      in ``<exe>\Mods`` and a v4 would not load them.
    """
    from .games import resolve_game_exe  # late import: games imports from here

    resolved, note = resolve_game_exe(game_exe)
    if note:
        log(msg("log_install_launcher", launcher=os.path.basename(game_exe), exe=os.path.basename(resolved)))
    game_exe = resolved
    if not os.path.isfile(game_exe):
        log(msg("log_exe_missing", path=game_exe))
        return 2
    exe_dir = os.path.dirname(os.path.abspath(game_exe))

    major, minor = engine_version_of(game_exe)
    log(msg("log_install_game", path=game_exe))
    log(msg("log_install_engine", version=f"{major}.{minor}") if major else msg("log_install_engine_unknown"))

    info = ue4ss_info(exe_dir)
    backup = False
    if info["origin"] in ("unknown", "changed"):
        found = info["version"] or "unknown version"
        if not replace_ue4ss:
            # C22: another mod's UE4SS. uetl puts its mod in it and leaves UE4SS alone.
            log(msg("log_install_foreign_ue4ss", version=found, pinned=info["pinned"]))
            if not info["same"]:
                log(msg("log_install_ue4ss_conflict"))
                log(msg("log_install_swap_hint"))
            log(msg("log_install_mod_only"))
            return install_mod(game_exe, mod_source, dry_run=dry_run, engine=engine)
        if info["layout"] == "old":
            log(msg("log_install_old_ue4ss", version=found, path=os.path.join(exe_dir, "Mods")))
            return 2
        backup = True
        log(msg("log_install_swapping", version=found))
    elif info["origin"] == "uetl":
        if release is None and latest:
            if dry_run:  # C15: a dry run asks nothing of the network
                log("[dry-run] would look up the latest UE4SS release and compare it with "
                    f"the installed {info['version']}")
                return install_mod(game_exe, mod_source, dry_run=True, engine=engine)
            log(msg("log_install_looking_up"))
            release = fetch_json(RELEASE_API)
        wanted = str((release or {}).get("tag_name") or "") if release is not None else UE4SS_PINNED["tag"]
        if wanted == info["version"]:
            # C1.5: the same UE4SS uetl installed: only the mod, no download.
            log(msg("log_install_ue4ss_present", version=info["version"]))
            return install_mod(game_exe, mod_source, dry_run=dry_run, engine=engine)
        log(msg("log_install_ue4ss_upgrade", version=info["version"] or "?", wanted=wanted))

    if game_running(game_exe):
        # C6: the open game holds UE4SS.dll and the proxy; extracting would mix two versions.
        log(msg("log_install_game_open"))
        return 2
    if release is None:
        if latest:
            if dry_run:  # C15: a dry run asks nothing of the network
                work = working_dir(exe_dir)
                log("[dry-run] would download the latest UE4SS release")
                log(f"[dry-run] would extract to {exe_dir}")
                log(f"[dry-run] would copy the mod to {profiles.mod_dir_in(work)}")
                return 0
            log(msg("log_install_looking_up"))
            release = fetch_json(RELEASE_API)
        else:
            release = pinned_release()
    try:
        asset = pick_asset(release)
    except RuntimeError as exc:
        log(msg("log_install_ue4ss_failed", error=exc))
        return 2
    tag = str(release.get("tag_name") or "")
    log(msg("log_install_ue4ss_asset", version=tag, name=asset["name"], size=f"{asset['size'] / 1e6:.1f}"))

    if dry_run:
        work = working_dir(exe_dir)
        if backup:
            log(f"[dry-run] would copy the files it overwrites to {UE4SS_BACKUP_PREFIX}<date>")
        log(f"[dry-run] would extract to {exe_dir}")
        log(f"[dry-run] would copy the mod to {profiles.mod_dir_in(work)}")
        return 0

    log(msg("log_install_downloading"))
    blob = download(asset["browser_download_url"])
    folder = ""
    try:
        check_download(blob, asset)
        if backup:
            folder = _backup_ue4ss(blob, exe_dir, info["version"])
            log(msg("log_install_backup_done", folder=folder))
        extract_ue4ss(blob, exe_dir)
        _write_ue4ss_manifest(exe_dir, tag)
    except (RuntimeError, zipfile.BadZipFile, OSError) as exc:
        if folder:  # nothing was swapped: a backup of a UE4SS that is still in place would only confuse
            shutil.rmtree(folder, ignore_errors=True)
        log(msg("log_install_ue4ss_failed", error=exc))
        return 2
    log(msg("log_install_ue4ss_done", version=tag, folder=exe_dir))
    if folder:
        log(msg("log_install_restore_hint"))

    return install_mod(game_exe, mod_source, engine=engine)
