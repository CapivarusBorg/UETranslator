"""Process the texture dumps produced by the Lua image module.

The Lua side writes one tab-separated request per texture::

    id <TAB> base64(ref) <TAB> base64(png) <TAB> width <TAB> height <TAB> base64(widget)

This module OCRs the dump, translates the lines, renders a replacement PNG and
writes ``images/cache.lua`` (read by the Lua module) plus ``images/results.json``
(for the GUI/diagnostics).
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import sys
import time
from dataclasses import asdict, dataclass
from typing import Callable, Iterable

from . import config as config_mod
from . import paths, profiles
from .bridge import lua_quote, next_version, read_version
from .fileio import write_atomic
from .messages import msg
from .image_pipeline import ImageProcessor, downscale_for_ocr, lines_from_data, load_image, summarize
from .ocr import OcrEngine
from .store import Store, store_lock

REQUEST_FILE = "requests.txt"
CACHE_FILE = "cache.lua"
RESULTS_FILE = "results.json"
SCAN_STATUS_FILE = "scan.status"
COMBO_FILE = "combo.lua"
SCAN_TRIGGER_FILE = "scan.now"
DEEP_SCAN_TRIGGER_FILE = "deepscan.now"
# How many times a texture the translator answered nothing for is tried again
# (only the translation: the OCR lines are kept). A translator that is down is
# tried until it is back. The waits between tries (IM3):
MAX_SKIP_RETRIES = 3
RETRY_STEPS = (30.0, 120.0, 600.0)
RETRYABLE = frozenset({"no translation", "translator unavailable"})
# Seconds to wait for another process to finish its pass over the same game.
IMAGE_LOCK_WAIT = 300.0


@dataclass
class TextureRequest:
    id: str
    ref: str
    png: str
    width: int
    height: int
    widget: str = ""
    # "deep": captured by a deep scan (up to 4K) -> OCR in tiles as well.
    mode: str = "normal"

    @property
    def deep(self) -> bool:
        return self.mode == "deep"


def to_relative(image_dir: str, path: str) -> str:
    """``path`` relative to the images folder (forward slashes) when it lies inside it, else unchanged.

    ``requests.txt``, ``results.json`` and ``cache.lua`` keep paths this way, so the
    game folder can be moved without breaking them.
    """
    if not path:
        return path
    try:
        relative = os.path.relpath(path, image_dir)
    except ValueError:  # another drive
        return path
    if relative == ".." or relative.startswith(".." + os.sep) or os.path.isabs(relative):
        return path
    return relative.replace(os.sep, "/")


def to_absolute(image_dir: str, path: str) -> str:
    """Inverse of :func:`to_relative`; absolute paths (older files) are returned as they are."""
    if not path or os.path.isabs(path) or re.match(r"^[A-Za-z]:[\\/]", path):
        return path
    return os.path.normpath(os.path.join(image_dir, *path.replace("\\", "/").split("/")))


def _dump_stamp(path: str) -> int:
    """When the dump file was written: a texture dumped again has a new stamp."""
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def _decode(value: str) -> str:
    try:
        return base64.b64decode(value.encode("ascii"), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return ""


def parse_requests(path: str) -> list[TextureRequest]:
    if not os.path.isfile(path):
        return []
    image_dir = os.path.dirname(os.path.abspath(path))
    out: list[TextureRequest] = []
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            parts = line.rstrip("\r\n").split("\t")
            if len(parts) < 5:
                continue
            try:
                width = int(parts[3])
                height = int(parts[4])
            except ValueError:
                continue
            ref = _decode(parts[1])
            png = to_absolute(image_dir, _decode(parts[2]))
            if not ref or not png:
                continue
            widget = _decode(parts[5]) if len(parts) > 5 else ""
            mode = parts[6].strip() if len(parts) > 6 and parts[6].strip() else "normal"
            out.append(TextureRequest(parts[0], ref, png, width, height, widget, mode))
    return out


def read_scan_status(image_dir: str) -> tuple[int, int] | None:
    """Return ``(scan_id, new_textures)`` written by the Lua scanner."""
    info = read_scan_info(image_dir)
    return (info["id"], info["count"]) if info else None


def read_scan_info(image_dir: str) -> dict | None:
    """``{"id", "count", "deep", "more"}`` from images/scan.status (one per scan callback).

    ``more``: the callback stopped at its limit with textures left, so ``count`` 0 does not mean the scan ended.
    """
    path = os.path.join(image_dir, SCAN_STATUS_FILE)
    if not os.path.isfile(path):
        return None
    values: dict[str, int] = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                key, _, raw = line.strip().partition("=")
                try:
                    values[key] = int(raw)
                except ValueError:
                    continue
    except OSError:
        return None
    if "id" not in values or "count" not in values:
        return None
    return {"id": values["id"], "count": values["count"], "deep": bool(values.get("deep", 0)),
            "more": bool(values.get("more", 0))}


def write_trigger(image_dir: str, name: str) -> None:
    """Leave a request for the mod (scan.now, deepscan.now, apply.now) with the time.

    The mod drops a scan trigger older than two minutes: one left while the game
    was closed would scan the title screen at the next boot (IM21).
    """
    os.makedirs(image_dir, exist_ok=True)
    with open(os.path.join(image_dir, name), "w", encoding="utf-8") as fh:
        fh.write(f"{int(time.time())}\n")


def trigger_scan(image_dir: str, deep: bool = False) -> None:
    write_trigger(image_dir, DEEP_SCAN_TRIGGER_FILE if deep else SCAN_TRIGGER_FILE)


def latest_requests(requests: list[TextureRequest]) -> list[TextureRequest]:
    """One request per texture: the most recent dump wins.

    A deep scan captures a texture again (bigger, new id); the older normal
    dump earlier in requests.txt must not shadow it.
    """
    latest: dict[str, TextureRequest] = {}
    for request in requests:
        latest.pop(request.ref, None)
        latest[request.ref] = request
    return list(latest.values())


def _alpha_mode(ref: str, rules: dict | None) -> str:
    """``white_border`` when a profile rule matches ``ref``, else ``auto``."""
    for pattern, mode in (rules or {}).items():
        if pattern and pattern in ref:
            value = str(mode).strip().lower()
            return "white_border" if value in ("white_border", "white", "1", "true", "yes") else "auto"
    return "auto"


def write_cache(entries: Iterable[dict], path: str) -> int:
    """Write images/cache.lua; returns its version.

    The file is only rewritten when the texture map changed. The mod drops every
    imported texture and imports them again whenever the version changes, so a
    new version on every poll made the game re-import all PNGs every few seconds.
    """
    image_dir = os.path.dirname(os.path.abspath(path))
    body_lines = []
    for entry in entries:
        ref = entry.get("ref") or ""
        png = to_absolute(image_dir, entry.get("output") or "")
        if not ref or not png:
            continue
        # A re-rendered PNG keeps its path; the stamp makes that count as a
        # change, so the mod re-imports just that texture.
        stamp = _dump_stamp(png)
        body_lines.append(
            f"    [{lua_quote(ref)}] = {{ png = {lua_quote(to_relative(image_dir, png))}, "
            f"w = {int(entry.get('width') or 0)}, h = {int(entry.get('height') or 0)}, "
            f"id = {lua_quote(str(entry.get('id') or ''))}, stamp = {stamp} }},"
        )
    body_lines.sort()
    body = "\n".join(["  textures = {", *body_lines, "  },", "}", ""])
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                current = fh.read()
            if current.endswith(body) and read_version(path):
                return read_version(path)
        except OSError:
            pass
    version = next_version(path)
    payload = "\n".join([f"-- version {version}", "return {", f"  version = {version},", body])
    write_atomic(path, payload)
    return version


def write_combos(path: str, combos: dict[str, str]) -> int:
    """Write images/combo.lua (the profile's ``combo_text``) for the mod; returns its version.

    Same rule as :func:`write_cache`: the file only changes (and the version only moves) when its
    content does, and it is removed when the profile has no combos left.
    """
    if not combos:
        if os.path.isfile(path):
            os.remove(path)
        return 0
    lines = [f"  [{lua_quote(text)}] = {lua_quote(value)}," for text, value in sorted(combos.items())]
    body = "\n".join(["return {", *lines, "}", ""])
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                if fh.read().endswith(body) and read_version(path):
                    return read_version(path)
        except OSError:
            pass
    version = next_version(path)
    write_atomic(path, f"-- version {version}\n{body}")
    return version


def _log(message: str) -> None:
    print(message, flush=True)


def triage_requests(requests: list[TextureRequest], source_lang: str, threads: int = 2,
                    limit: int = 0, filter_text: str = "") -> list[dict]:
    engine = OcrEngine("triage", source_lang, threads, logger=_log)
    selected = [request for request in requests
                if not filter_text or filter_text in request.ref]
    out = []
    for request in selected[: limit or None]:
        if not os.path.isfile(request.png):
            out.append({"request": asdict(request), "error": "dump missing"})
            continue
        try:
            with load_image(request.png) as image:
                image.load()
                probe, _sx, _sy = downscale_for_ocr(image)
                result = engine.read(probe)
            out.append({
                "request": asdict(request),
                "lines": [
                    {"text": line.text, "score": round(line.score, 3),
                     "bbox": [round(value, 1) for value in line.bbox]}
                    for line in result.lines
                ],
            })
        except Exception as exc:  # noqa: BLE001
            out.append({"request": asdict(request), "error": str(exc)})
    return out


def _same_dump(previous: dict, request: TextureRequest, digest: str, stamp: int = 0) -> bool:
    """Is ``previous`` the answer for this very dump? By its content (IM14), else as older entries did."""
    if previous.get("dump_hash"):
        return previous["dump_hash"] == digest
    if "dump_stamp" in previous:
        return previous["dump_stamp"] == stamp
    return previous.get("id") == request.id  # entries written before the stamp existed


def output_name(request_id: str) -> str:
    """File name of a texture's translated PNG: one per texture (IM8).

    The mod gives a deep-scan dump an id with ``_deep``; the PNG drops it, so a deep
    result and a normal one are the same file instead of two that take turns.
    """
    return re.sub(r"^([0-9A-Fa-f]{8})_deep_", r"\1_", request_id) + ".png"


def dump_hash(path: str, previous: dict | None = None) -> tuple[str, int, int]:
    """(sha1 of the dump, its mtime, its size); the hash of ``previous`` when the file did not change."""
    stat = os.stat(path)
    if (previous and previous.get("dump_hash") and previous.get("dump_stamp") == stat.st_mtime_ns
            and previous.get("dump_size") == stat.st_size):
        return previous["dump_hash"], stat.st_mtime_ns, stat.st_size
    digest = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest(), stat.st_mtime_ns, stat.st_size


def data_signature(target_lang: str, overrides: dict | None, data: dict | None) -> str:
    """What decides how a texture is translated besides its dump (IM20): language, overrides, profile data."""
    data = data or {}
    payload = [target_lang or "", overrides or {}, data.get("glossary") or {},
               data.get("ocr_fixes") or {}, data.get("ocr_whole_fixes") or {}]
    return hashlib.sha1(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def _skipped_line(reason: str, ref: str):
    """Fase 8: the log line of a skipped texture; each known reason (ImageResult.skipped_reason) has its code."""
    if reason == "no source text":
        return msg("log_img_skipped_no_text", ref=ref)
    if reason == "blurry dump (mips not loaded)":
        return msg("log_img_skipped_blurry", ref=ref)
    if reason == "translator unavailable":
        return msg("log_img_skipped_unavailable", ref=ref)
    if reason == "no translation":
        return msg("log_img_skipped_no_translation", ref=ref)
    return msg("log_img_skipped", reason=reason, ref=ref)


def read_overrides(image_dir: str, log: Callable[[str], None] = _log) -> dict[str, str]:
    """``images/overrides.json``, read at every pass (IM20): editing it needs no restart."""
    path = os.path.join(image_dir, "overrides.json")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        log(msg("log_images_overrides_ignored", error=exc))
        return {}
    if not isinstance(data, dict):
        log(msg("log_images_overrides_not_object"))
        return {}
    return {str(key): str(value) for key, value in data.items()}


def compact_requests(path: str) -> bool:
    """Keep only the newest request of each texture in ``requests.txt`` (IM24). True when it shrank.

    The mod appends to the file; the rewrite only happens when the file did not change
    while it was read, and a file the game holds open is left for the next pass.
    """
    try:
        before = os.stat(path)
        with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
            lines = fh.readlines()
    except OSError:
        return False
    newest: dict[str, str] = {}
    for line in lines:
        parts = line.rstrip("\r\n").split("\t")
        if len(parts) < 5:
            continue
        newest.pop(parts[1], None)
        newest[parts[1]] = line if line.endswith("\n") else line + "\n"
    if len(lines) < 64 or len(newest) * 2 > len(lines):
        return False
    try:
        after = os.stat(path)
        if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
            return False
        write_atomic(path, "".join(newest.values()))
    except OSError:
        return False
    return True


def _retry_delay(attempts: int) -> float:
    return RETRY_STEPS[min(max(1, attempts), len(RETRY_STEPS)) - 1]


def _process_requests(
    mod_dir: str,
    store_path: str,
    translator,
    source_lang: str = "ja",
    target_lang: str = "en",
    *,
    force: bool = False,
    limit: int = 0,
    font_path: str | None = None,
    threads: int = 2,
    filter_text: str = "",
    overrides: dict[str, str] | None = None,
    use_store: bool = True,
    only_existing: bool = False,
    deep: bool = False,
    log: Callable[[str], None] = _log,
    retry_state: dict | None = None,  # noqa: ARG001 - kept for callers; retries live in results.json now
    image_data: dict | Callable[[], dict] | None = None,
    clock: Callable[[], float] = time.time,
) -> dict:
    image_dir = os.path.join(mod_dir, "images")
    dump_dir = os.path.join(image_dir, "dump")
    dst_dir = os.path.join(image_dir, "dst")
    os.makedirs(dump_dir, exist_ok=True)
    os.makedirs(dst_dir, exist_ok=True)
    requests_path = os.path.join(image_dir, REQUEST_FILE)
    requests = latest_requests(parse_requests(requests_path))
    # Read-only: image text reuses existing text translations but never writes
    # translations.json (the bridge owns it while the game runs).
    store = Store.load(store_path) if use_store else None
    # The profile's data and the overrides are read at each pass: editing them needs no restart.
    data = (image_data() if callable(image_data) else image_data) or {}
    if overrides is None:
        overrides = read_overrides(image_dir, log)
    signature = data_signature(target_lang, overrides, data)
    alpha_rules = data.get("alpha_rules")
    write_combos(os.path.join(image_dir, COMBO_FILE), data.get("combo_text") or {})
    processor = ImageProcessor(
        source_lang=source_lang,
        target_lang=target_lang,
        translator=translator,
        store=store,
        threads=threads,
        font_path=font_path,
        overrides=overrides,
        logger=log,
        image_data=data,
    )

    results_path = os.path.join(image_dir, RESULTS_FILE)
    entries_by_ref: dict[str, dict] = {}
    if os.path.isfile(results_path):
        try:
            with open(results_path, "r", encoding="utf-8") as fh:
                for entry in json.load(fh).get("entries", []):
                    if isinstance(entry, dict) and entry.get("ref"):
                        # In memory the paths are absolute; the file keeps them
                        # relative to the images folder (older ones are absolute).
                        output = to_absolute(image_dir, entry.get("output") or "")
                        if output and not os.path.isfile(output):
                            # An absolute path from before the game folder was moved.
                            moved = os.path.join(dst_dir, os.path.basename(output))
                            if os.path.isfile(moved):
                                output = moved
                        entry["output"] = output
                        if entry.get("source"):
                            entry["source"] = to_absolute(image_dir, entry["source"])
                        entries_by_ref[entry["ref"]] = entry
        except (OSError, ValueError):
            entries_by_ref = {}

    def upsert(entry: dict) -> None:
        ref = entry.get("ref") or ""
        if not ref:
            return
        previous = entries_by_ref.get(ref)
        # A failed/skipped attempt never replaces a working translation.
        if entry.get("output") or previous is None or not previous.get("output"):
            entries_by_ref[ref] = entry
            old = (previous or {}).get("output") or ""
            new = entry.get("output") or ""
            if old and new and os.path.normcase(old) != os.path.normcase(new) and os.path.isfile(old):
                try:  # IM24: the PNG of the old name (a deep id) goes, the interface counts dst
                    os.remove(old)
                except OSError:
                    pass

    def schedule(entry: dict, previous: dict | None, same: bool) -> None:
        """Mark a texture whose translation should be tried again (IM3): when, and how many tries."""
        attempts = int((previous or {}).get("attempts") or 0) + 1 if same else 1
        entry["attempts"] = attempts
        entry.pop("retry_at", None)
        retry = entry.get("skipped_reason") in RETRYABLE or entry.get("incomplete")
        if not retry or not entry.get("lines"):
            return
        # The translator answering nothing is tried MAX_SKIP_RETRIES times; one that is down, until it is back.
        if entry.get("translation_error") or attempts <= MAX_SKIP_RETRIES:
            entry["retry_at"] = clock() + _retry_delay(attempts)

    def run(request: TextureRequest, output: str, mode: str, *, lines=None, work_side: int = 0,
            dump: str | None = None):
        return processor.process(
            dump or request.png, output, force_final=True, save_preview=False,
            alpha_mode=_alpha_mode(request.ref, alpha_rules),
            target_size=(request.width, request.height),
            deep=mode == "deep", lines=lines, work_side=work_side,
        )

    def record(request: TextureRequest, result, previous: dict | None, same: bool,
               digest: str, stamp: int, size: int, mode: str, output: str) -> dict:
        summary = summarize(result)
        summary.update({"id": request.id, "ref": request.ref, "dump_hash": digest,
                        "dump_stamp": stamp, "dump_size": size, "mode": mode,
                        "lang": target_lang, "data_sig": signature})
        if result.output:
            summary["output"] = output
        schedule(summary, previous, same)
        upsert(summary)
        return summary

    processed = 0
    now = clock()
    for request in requests:
        if filter_text and filter_text not in request.ref:
            continue
        if limit and processed >= limit:
            break
        if not os.path.isfile(request.png):
            log(msg("log_img_dump_missing", path=request.png))
            continue
        previous = entries_by_ref.get(request.ref)
        try:
            digest, stamp, size = dump_hash(request.png, previous)
        except OSError as exc:
            log(msg("log_img_dump_unreadable", path=request.png, error=exc))
            continue
        mode = "deep" if (deep or request.deep) else "normal"
        prev_output = (previous or {}).get("output") or ""
        output = prev_output if prev_output else os.path.join(dst_dir, output_name(request.id))
        if only_existing and not os.path.isfile(output):
            continue
        same = previous is not None and _same_dump(previous, request, digest, stamp)
        lines = lines_from_data((previous or {}).get("lines"))
        source = (previous or {}).get("source") or request.png

        if previous and prev_output and os.path.isfile(prev_output):
            same_texture = (not previous.get("dump_hash")) or same
            deep_kept = previous.get("mode") == "deep" and mode == "normal"  # IM8
            if same_texture or deep_kept:
                changed = bool(previous.get("data_sig")) and previous.get("data_sig") != signature
                due = bool(previous.get("retry_at")) and float(previous["retry_at"]) <= now
                redo = (force or changed or due) and lines and os.path.isfile(source)
                if redo:
                    if changed:
                        log(msg("log_img_redraw_data", ref=request.ref))
                    elif force:
                        log(msg("log_img_redraw_retranslate", ref=request.ref))
                    else:
                        log(msg("log_img_redraw_retry", ref=request.ref))
                    result = run(request, prev_output, previous.get("mode") or mode, lines=lines,
                                 work_side=int(previous.get("work_side") or 0), dump=source)
                    entry = record(request, result, previous, not changed and not force, previous.get("dump_hash") or digest,
                                   int(previous.get("dump_stamp") or stamp), int(previous.get("dump_size") or size),
                                   previous.get("mode") or mode, prev_output)
                    entry["source"] = source
                    if not result.output:  # nothing drawn this time: the working PNG stays
                        entries_by_ref[request.ref] = dict(previous, **{k: entry[k] for k in ("attempts",) if k in entry})
                        if "retry_at" in entry:
                            entries_by_ref[request.ref]["retry_at"] = entry["retry_at"]
                        else:
                            entries_by_ref[request.ref].pop("retry_at", None)
                    processed += 1
                    continue
                if not force:
                    if not previous.get("cached"):
                        log(msg("log_img_reusing", name=os.path.basename(prev_output)))
                    merged = dict(previous)
                    merged.update({"ref": request.ref, "output": prev_output, "cached": True})
                    if not deep_kept:
                        merged.update({"id": request.id, "width": request.width, "height": request.height})
                    entries_by_ref[request.ref] = merged
                    continue
        elif previous and not prev_output and not force and same:
            reason = previous.get("skipped_reason") or ("error" if previous.get("error") else "")
            if reason not in RETRYABLE or not lines:
                continue  # already answered for this very dump (no text, empty, an OCR error)
            if not previous.get("retry_at") or float(previous["retry_at"]) > now:
                continue  # not yet (or no tries left)
            log(msg("log_img_retry", ref=request.ref))
            result = run(request, output, previous.get("mode") or mode, lines=lines,
                         work_side=int(previous.get("work_side") or 0))
            record(request, result, previous, True, digest, stamp, size, previous.get("mode") or mode, output)
            processed += 1
            continue
        elif force and previous and lines and os.path.isfile(source) and same:
            log(msg("log_img_redraw_retranslate", ref=request.ref))
            result = run(request, output, previous.get("mode") or mode, lines=lines,
                         work_side=int(previous.get("work_side") or 0), dump=source)
            record(request, result, previous, False, digest, stamp, size, previous.get("mode") or mode, output)
            processed += 1
            continue

        if mode == "deep":
            log(msg("log_img_ocr_deep", ref=request.ref, width=request.width, height=request.height))
        else:
            log(msg("log_img_ocr", ref=request.ref, width=request.width, height=request.height))
        try:
            result = run(request, output, mode)
        except Exception as exc:  # noqa: BLE001
            log(msg("log_img_failed", ref=request.ref, error=exc))
            upsert({
                "id": request.id,
                "ref": request.ref,
                "output": "",
                "width": request.width,
                "height": request.height,
                "error": str(exc),
                "dump_hash": digest,
                "dump_stamp": stamp,
                "dump_size": size,
                "mode": mode,
            })
            continue
        if result.skipped_reason == "render target empty":
            # IM13: said once for this dump; a dump with content (a new hash) is read again.
            log(msg("log_img_empty", ref=request.ref))
        processed += 1
        entry = record(request, result, previous, same, digest, stamp, size, mode, output)
        entry["source"] = request.png
        if result.skipped_reason and result.skipped_reason != "render target empty":
            log(_skipped_line(result.skipped_reason, request.ref))
        elif result.output:
            if result.incomplete:
                log(msg("log_img_translated_incomplete", ref=request.ref, output=output))
            else:
                log(msg("log_img_translated", ref=request.ref, output=output))

    entries = list(entries_by_ref.values())
    pending = [float(entry["retry_at"]) for entry in entries if entry.get("retry_at")]
    previous_version = read_version(os.path.join(image_dir, CACHE_FILE))
    version = write_cache(entries, os.path.join(image_dir, CACHE_FILE))
    payload = {"version": version, "entries": entries, "retry_pending": len(pending),
               "retry_at": min(pending) if pending else 0.0}

    def stored(entry: dict) -> dict:
        out = dict(entry)
        if out.get("output"):
            out["output"] = to_relative(image_dir, out["output"])
        if out.get("source"):
            out["source"] = to_relative(image_dir, out["source"])
        return out

    text = json.dumps({"version": version, "entries": [stored(entry) for entry in entries]},
                      ensure_ascii=False, indent=2)
    try:
        with open(results_path, "r", encoding="utf-8") as fh:
            unchanged = fh.read() == text
    except OSError:
        unchanged = False
    if not unchanged:
        write_atomic(results_path, text)
    compact_requests(requests_path)
    if version != previous_version:
        log(msg("log_img_cache", version=version, count=len([e for e in entries if e.get("output")])))
    return payload


def process_requests(
    mod_dir: str,
    store_path: str,
    translator,
    source_lang: str = "ja",
    target_lang: str = "en",
    *,
    force: bool = False,
    limit: int = 0,
    font_path: str | None = None,
    threads: int = 2,
    filter_text: str = "",
    overrides: dict[str, str] | None = None,
    use_store: bool = True,
    only_existing: bool = False,
    deep: bool = False,
    log: Callable[[str], None] = _log,
    retry_state: dict | None = None,
    image_data: dict | Callable[[], dict] | None = None,
    clock: Callable[[], float] = time.time,
) -> dict:
    """OCR + translate the dumped textures listed in images/requests.txt.

    ``deep=True`` treats every request as a deep-scan one (CLI ``--deep``).
    A texture whose translation failed (the translator down, nothing answered, or
    only some labels) keeps its OCR lines in ``results.json`` and is translated
    again from them after ``RETRY_STEPS``; ``payload["retry_at"]`` says when the
    next one is due. ``retry_state`` is accepted and not used any more.
    ``overrides`` ``None`` reads ``images/overrides.json`` at each pass.
    ``image_data`` is the game's data (:func:`uetl.profiles.image_data`), or a function that
    gives it: a watcher passes a function so each pass reads the profile's file again.

    The whole pass runs under the ``results.json`` lock: the interface worker,
    the ``play`` loop, the CLI and "_re-translate_" all write ``results.json``
    and the PNGs, so only one of them may work on a game at a time.
    """
    image_dir = os.path.join(mod_dir, "images")
    os.makedirs(image_dir, exist_ok=True)  # the lock file lives in this folder
    with store_lock(os.path.join(image_dir, RESULTS_FILE), timeout=IMAGE_LOCK_WAIT,
                    reentrant=False):
        return _process_requests(
            mod_dir, store_path, translator, source_lang, target_lang,
            force=force, limit=limit, font_path=font_path, threads=threads,
            filter_text=filter_text, overrides=overrides, use_store=use_store,
            only_existing=only_existing, deep=deep, log=log, retry_state=retry_state,
            image_data=image_data, clock=clock,
        )


def clear_translations(image_dir: str, timeout: float = 5.0) -> int:
    """Delete every translated image of a game; returns how many translated PNGs were deleted.

    Goes: the translated PNGs (``dst``), the dumps they came from (``dump``) and ``requests.txt``
    (otherwise the next pass would translate every dump again). ``results.json`` is left empty and
    ``cache.lua`` gets a new version with no textures, so the running game stops putting translated
    images on widgets. The ones already on screen stay until the game restarts: the mod does not keep
    the original textures. ``overrides.json`` and the profile's ``images.json`` (OCR fixes, combos)
    are settings, not images, and stay.

    In the same game session a normal scan skips the textures it already captured; after a restart,
    scanning a screen translates it again.

    Runs under the ``results.json`` lock like every pass (:func:`process_requests`): ``TimeoutError``
    when a pass holds it for longer than ``timeout`` seconds.
    """
    with store_lock(os.path.join(image_dir, RESULTS_FILE), timeout=timeout, reentrant=False):
        removed = 0
        for folder in ("dst", "dump"):
            path = os.path.join(image_dir, folder)
            if not os.path.isdir(path):
                continue
            for name in os.listdir(path):
                file_path = os.path.join(path, name)
                if not os.path.isfile(file_path):
                    continue
                try:
                    os.remove(file_path)
                except OSError:
                    continue  # held by another program: the rest still goes
                if folder == "dst" and name.endswith(".png") and not name.endswith(".preview.png"):
                    removed += 1
        try:
            os.remove(os.path.join(image_dir, REQUEST_FILE))
        except OSError:
            pass  # missing, or held by the game: its dumps are gone, so nothing is translated again
        version = write_cache([], os.path.join(image_dir, CACHE_FILE))
        write_atomic(
            os.path.join(image_dir, RESULTS_FILE),
            json.dumps({"version": version, "entries": []}, ensure_ascii=False, indent=2),
        )
    return removed


def watch(
    mod_dir: str,
    store_path: str,
    translator,
    source_lang: str,
    target_lang: str,
    stop,
    *,
    log: Callable[[str], None] = _log,
    overrides: dict[str, str] | None = None,
    poll: float = 2.0,
    make_translator: Callable[[], object] | None = None,
    config_changed: Callable[[], bool] | None = None,
    ready: Callable[[], str] | None = None,
    on_cycle: Callable[[str], None] | None = None,
    languages: Callable[[], tuple[str, str]] | None = None,
    retry_seconds: float = 30.0,
    image_data: dict | Callable[[], dict] | None = None,
) -> str:
    """Translate the textures the mod dumps, as they come, until ``stop`` is set or images are turned off.

    One lap: look at ``images/requests.txt`` and, when it changed since the last
    lap, OCR and translate the new dumps (:func:`process_requests`). Both the
    interface (one loop per game) and ``play`` run this, so the scan key in the
    game works however the game was opened. It returns why it ended: ``"stop"``
    (``stop`` was set), ``"disabled"`` (``images/enabled`` is gone) or
    ``"packages"`` (the OCR packages are not installed).

    ``ready()`` returns "" when the loop may work, or the reason to wait (logged
    once). ``on_cycle(images_dir)`` runs at the top of each lap. ``make_translator``
    and ``config_changed`` replace the translator when the settings change (the old
    one is closed; a translator made here is closed when the loop ends). When a new translator cannot be
    built it is tried again every ``retry_seconds``, not only when the settings change once more.
    ``languages()`` gives the (source, target) pair to use from then on, called when the translator is
    replaced, because a language change is one of the settings that rebuild it.
    """
    images = os.path.join(mod_dir, "images")
    requests_path = os.path.join(images, REQUEST_FILE)
    cache_path = os.path.join(images, CACHE_FILE)
    enabled = os.path.join(images, "enabled")
    made_here: list = []
    last = None  # what the last lap looked at: the signature of requests.txt, or the reason it waited
    last_error = ""
    outcome = "stop"
    retry_at = 0.0  # when a translator that could not be built is tried again (0: nothing to retry)
    retry_due = 0.0  # when a texture's translation is due to be tried again (IM3; 0: none)
    try:
        while not stop.is_set():
            if not os.path.isfile(enabled):
                outcome = "disabled"
                break
            try:
                if on_cycle is not None:
                    on_cycle(images)
                reason = ready() if ready is not None else ""
            except Exception as exc:  # noqa: BLE001 - the loop must outlive a helper that fails
                message = msg("log_images_error", error=exc)
                if message != last_error:
                    last_error = message
                    log(message)
                stop.wait(poll)
                continue
            if reason:
                if last != reason:
                    last = reason
                    log(reason)
                stop.wait(poll)
                continue
            if make_translator is not None and config_changed is not None:
                changed = config_changed()
                if changed or (retry_at and time.monotonic() >= retry_at):
                    try:
                        fresh = make_translator()
                        pair = languages() if languages is not None else None
                    except Exception as exc:  # noqa: BLE001 - keep working with the old one
                        retry_at = time.monotonic() + retry_seconds
                        if changed:  # said once per change, not at every retry
                            log(msg("log_images_translator_not_updated", error=exc))
                    else:
                        retry_at = 0.0
                        if pair is not None:
                            source_lang, target_lang = pair
                        previous, translator = translator, fresh
                        made_here.append(fresh)
                        _close_quietly(previous)
                        if previous in made_here:
                            made_here.remove(previous)
                        log(msg("log_images_translator_updated"))
            try:
                stat = os.stat(requests_path)
                signature = (stat.st_mtime_ns, stat.st_size)
            except OSError:
                signature = (0, 0)
            if signature == last and not (retry_due and time.time() >= retry_due):
                stop.wait(poll)
                continue
            last = signature
            try:
                before = read_version(cache_path)
                payload = process_requests(
                    mod_dir, store_path, translator, source_lang, target_lang,
                    overrides=overrides, log=log, image_data=image_data,
                )
                # Textures whose translation failed come back when their wait ends,
                # without a new dump (only the translation is redone).
                retry_due = float(payload.get("retry_at") or 0.0)
                # The mod reloads images/cache.lua by itself when its version changes;
                # apply.now would also re-import every texture.
                if read_version(cache_path) != before:
                    log(msg("log_images_cache_updated"))
            except ImportError as exc:
                log(msg("log_images_missing_packages", error=exc))
                outcome = "packages"
                break
            except Exception as exc:  # noqa: BLE001
                # Do not remember this signature: a locked/denied results.json
                # must be tried again on the next lap.
                last = None
                log(msg("log_images_failed", error=exc))
            stop.wait(poll)
    finally:
        for item in made_here:
            _close_quietly(item)
        log(msg("log_images_worker_stopped"))
    return outcome


def _close_quietly(translator) -> None:
    close = getattr(translator, "close", None)
    if callable(close):
        try:
            close()
        except Exception:  # noqa: BLE001
            pass


def _resolve(args) -> tuple[str, str, dict, dict]:
    cfg = config_mod.load(paths.config_path())
    try:
        _slug, game = config_mod.active(cfg, args.game)
    except config_mod.UnknownGameError as exc:
        raise SystemExit(f"[img] {exc}") from None
    mod_dir = paths.abs_path(args.mod_dir) if args.mod_dir else profiles.mod_dir(game)
    store_path = paths.abs_path(args.store) if args.store else profiles.store_path(game)
    return mod_dir, store_path, game, cfg


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Translate textures dumped by the uetl Lua image module",
                                     allow_abbrev=False)  # "--retr" is not --retranslate (as in uetl.py)
    parser.add_argument("--game", default=None, help="profile slug (default: current game)")
    parser.add_argument("--mod-dir", default=None, help="override the mod directory")
    parser.add_argument("--store", default=None, help="override translations.json")
    parser.add_argument("--source", default=None, help="source language (default: profile)")
    parser.add_argument("--target", default=None, help="target language (default: profile)")
    parser.add_argument("--backend", default=None, help="ollama, opus_mt or google")
    parser.add_argument("--url", default=None, help="Ollama/OpenAI-compatible URL")
    parser.add_argument("--model", default=None, help="model name")
    parser.add_argument("--font", default=None, help="TTF/OTF used to render the translation")
    parser.add_argument("--filter", default="", help="only process texture refs containing this text")
    parser.add_argument("--overrides", default=None, help="JSON file mapping OCR text to a manual translation")
    parser.add_argument("--threads", type=int, default=2, help="ONNX Runtime CPU threads")
    parser.add_argument("--limit", type=int, default=0, help="process at most N new textures")
    parser.add_argument("--force", action="store_true", help="re-render even if the output exists")
    parser.add_argument("--retranslate", action="store_true",
                        help="re-render existing images with the selected backend, bypassing the text store")
    parser.add_argument("--triage-only", action="store_true", help="only report OCR candidates")
    parser.add_argument("--watch", action="store_true", help="keep watching requests.txt")
    parser.add_argument("--enable", action="store_true", help="turn image translation on for this profile")
    parser.add_argument("--scan", action="store_true", help="ask the running mod to scan textures now")
    parser.add_argument("--deep-scan", action="store_true",
                        help="ask the running mod for a deep scan: recapture the screen up to 4K")
    parser.add_argument("--deep", action="store_true",
                        help="OCR every selected dump in deep mode (up to 4K, tiled pass for small labels)")
    parser.add_argument("--apply", action="store_true", help="ask the running mod to reapply images/cache.lua")
    args = parser.parse_args(argv)

    mod_dir, store_path, game, cfg = _resolve(args)
    if not mod_dir or not os.path.isdir(mod_dir):
        print(f"[img] mod directory not found: {mod_dir}", file=sys.stderr)
        return 2
    source_lang = args.source or game.get("source_lang") or "ja"
    target_lang = args.target or game.get("lang") or "en"
    image_dir = os.path.join(mod_dir, "images")
    os.makedirs(os.path.join(image_dir, "dump"), exist_ok=True)
    os.makedirs(os.path.join(image_dir, "dst"), exist_ok=True)

    def trigger(name: str) -> None:
        write_trigger(image_dir, name)

    if args.enable:
        with open(os.path.join(image_dir, "enabled"), "w", encoding="utf-8") as fh:
            fh.write("1\n")
        print("[img] image translation turned on (images/enabled)")
    if args.scan:
        trigger("scan.now")
        print("[img] scan requested from the mod in the game")
    if args.deep_scan:
        trigger(DEEP_SCAN_TRIGGER_FILE)
        print("[img] deep scan requested from the mod in the game")
    if args.apply:
        trigger("apply.now")
        print("[img] apply requested from the mod in the game")

    if args.triage_only:
        while True:
            requests = parse_requests(os.path.join(image_dir, REQUEST_FILE))
            reports = triage_requests(requests, source_lang, args.threads, args.limit,
                                      filter_text=args.filter)
            for report in reports:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            if not args.watch:
                return 0
            time.sleep(2.0)

    # Same backend choice as the Images tab (per-profile, "Same as text" by default);
    # --backend/--url/--model override it.
    game = dict(game, source_lang=source_lang, lang=target_lang)
    translator = profiles.make_translator(
        cfg,
        game,
        images=True,
        log=print,
        overrides={"backend": args.backend, "url": args.url, "model": args.model},
    )
    # images/overrides.json is read at every pass (None); --overrides names another file.
    overrides: dict[str, str] | None = None
    if args.overrides:
        with open(args.overrides, "r", encoding="utf-8-sig") as fh:
            overrides = json.load(fh)
        print(f"[img] overrides: {args.overrides}")
    last_scan_id = None
    last_sig = None
    retry_due = 0.0
    requests_path = os.path.join(image_dir, REQUEST_FILE)
    while True:
        # Only work when the mod dumped something new (same rule as the GUI worker).
        try:
            stat = os.stat(requests_path)
            sig = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            sig = (0, 0)
        if args.watch and sig == last_sig and not (retry_due and time.time() >= retry_due):
            time.sleep(2.0)
            continue
        last_sig = sig
        try:
            payload = process_requests(
                mod_dir,
                store_path,
                translator,
                source_lang,
                target_lang,
                force=args.force or args.retranslate,
                limit=args.limit,
                font_path=args.font,
                threads=args.threads,
                filter_text=args.filter,
                overrides=overrides,
                use_store=not args.retranslate,
                only_existing=args.retranslate,
                deep=args.deep,
                log=print,
                image_data=lambda: profiles.image_data(game, log=print),
            )
        except Exception as exc:  # noqa: BLE001 - keep the watcher alive
            print(f"[img] pass failed: {exc}")
            last_sig = None  # the same requests must be tried again
            payload = {}
        retry_due = float(payload.get("retry_at") or 0.0)
        if not args.watch:
            return 0
        # The mod runs the whole scan by itself, batch after batch (IM5): only report it.
        status = read_scan_info(image_dir)
        if status and status["id"] != last_scan_id:
            if last_scan_id is not None:
                print(f"[img] scan batch: {status['count']} texture(s)"
                      + ("; the game goes on with the next one" if status["more"] else "; scan finished"))
            last_scan_id = status["id"]
        time.sleep(2.0)


if __name__ == "__main__":
    raise SystemExit(main())
