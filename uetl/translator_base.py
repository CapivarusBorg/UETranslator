"""The contract every translation backend follows.

Three backends translate text: an LLM server (Ollama or OpenAI-compatible,
``ai.Translator``), the offline Opus-MT models (``opus_mt``) and the free
Google web endpoint (``google_web``). The bridge, the GUI, the CLI and the image
pipeline call all of them the same way, so what they share lives here:

* ``translate_batch(items, context)`` and ``translate_all(entries, ...)`` with
  the same arguments on every backend (an argument a backend cannot use is
  accepted and ignored);
* the ``supports_*`` / ``uses_ollama`` flags, so callers ask the translator
  what it can do instead of inspecting its signature or its class;
* ``split_lines``: a multi-line text goes line by line and the breaks are put
  back, for any backend.

A backend implements ``_translate_items`` (one batch, already split) and sets
the flags it supports.
"""
from __future__ import annotations

import re
import threading
from typing import Iterable

from . import numbers
from .defaults import DEFAULT_BATCH
from .messages import msg


class TranslatorUnavailable(RuntimeError):
    """The translation server cannot be reached at all (nothing accepts a connection).

    ``translate_all`` stops and raises it instead of retrying item by item: every
    retry would only wait for the same refusal again. ``partial`` holds what was
    translated before it ({id: translation}), so the caller can still save it.
    """

    partial: dict = {}


class TranslatorTimeout(RuntimeError):
    """The server took the request and did not answer in time, twice (T4).

    The server is there but stuck or overloaded: ``translate_all`` does not go on
    item by item with the rest of that batch, each item would wait as long again.
    """


class TextRefused(RuntimeError):
    """The service answered, but refuses *this* text (an HTTP 400 for it, say).

    Unlike a failed request, the text counts as a refusal (``rejected``): three of
    them and it is marked "failed", so it does not hold the queue forever (T3).
    """


# --------------------------------------------------------- the game's markup (T2)
# What is markup is decided by its form, never by a list: a tag whose name starts
# with an ASCII letter (<Red>, </Red>, </>, <img id="A"/>), a named placeholder
# ({name}; {0} belongs to the number templates) and a printf code (%s, %5d, %.2f).
# Text between "<" and ">" that does not start with an ASCII letter or "/" (<重要>)
# is not markup.
MARKER_RE = re.compile(
    r"</>"
    r"|</[A-Za-z][\w.:-]*\s*>"
    r"|<[A-Za-z][\w.:-]*(?:\s[^<>]*)?/?>"
    r"|\{[A-Za-z_]\w*\}"
    r"|%[-+ 0#]*\d*(?:\.\d+)?[sdf]"
)


def is_unspaced_char(char: str) -> bool:
    """A character of a script written without spaces between words (kana, CJK, full width)."""
    code = ord(char)
    return (0x3000 <= code <= 0x30FF or 0x3400 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF
            or 0xFF00 <= code <= 0xFFEF)


def join_translated(parts: list[str]) -> str:
    """Translated pieces of one text back together (a long text cut by sentence).

    A space goes between two pieces, unless one side already has a space or a line
    break, or the left one ends in a script written without spaces.
    """
    text = ""
    for part in parts:
        if text and part and not text[-1].isspace() and not part[0].isspace() and not is_unspaced_char(text[-1]):
            text += " "
        text += part
    return text


_SENTENCE_CUT = re.compile(r"(?<=[。！？!?])|(?<=\.)(?=\s)")


def split_sentences(text: str) -> list[str]:
    """*text* in pieces: each line break is a piece, and a line is cut after the
    punctuation that ends a sentence (。！？!? and a "." followed by a space)."""
    out: list[str] = []
    for part in re.split(r"(\r\n|\n|\r)", text):
        if part in ("\r\n", "\n", "\r"):
            out.append(part)
        elif part:
            out.extend(piece for piece in _SENTENCE_CUT.split(part) if piece)
    return out


def markers(text: str) -> list[str]:
    """The markup in *text*, in order."""
    return MARKER_RE.findall(text or "")


def markers_match(source: str, translation: str) -> bool:
    """The translation has the same markers as the source, each the same number of times."""
    return sorted(markers(source)) == sorted(markers(translation))


class BaseTranslator:
    #: Short name for logs ("Ollama", "Opus-MT", "Google").
    label = ""
    #: Takes ``context`` (what the lines are, e.g. the labels of one image).
    supports_context = False
    #: Follows a per-line character limit (``max_chars``).
    supports_limits = False
    #: Takes a style guide and can write one (``suggest_style``).
    supports_style = False
    #: Takes a glossary of fixed renderings.
    supports_glossary = False
    #: Talks to an Ollama server (it holds a model in VRAM).
    uses_ollama = False
    #: A text with markup goes whole first; only when the markup does not come back it
    #: goes again in pieces (the text between the markers). False: straight in pieces,
    #: for an engine that is known to garble markup (T2.3).
    markers_whole_first = True

    def __init__(
        self,
        *,
        model: str = "",
        batch: int = DEFAULT_BATCH,
        split_lines: bool = False,
        dry_run: bool = False,
        log=None,
    ):
        self.model = model
        self.batch = max(1, batch)
        # Each line of a multi-line text goes as its own item and the breaks
        # are put back by uetl (models and engines that drop or merge them).
        self.split_lines = split_lines
        self.dry_run = dry_run
        self.log = log or (lambda _m: None)

    # ---------------------------------------------------------- one batch
    def translate_batch(self, items: list[dict], context: str = "") -> dict[str, str]:
        """items: [{"id", "source", "max_chars"}] -> {id: translation}

        ``context`` tells the model where the lines come from; backends that do
        not use it ignore it.
        """
        if not items:
            return {}
        # T2: the game's markup has to come back, each marker as many times as in the source.
        marked = {it["id"] for it in items if markers(it["source"])}
        direct = [it for it in items if it["id"] in marked and not self.markers_whole_first]
        whole = [it for it in items if not (it["id"] in marked and not self.markers_whole_first)]
        result = self._translate_plain(whole, context) if whole else {}
        retry = list(direct)
        for it in whole:
            if it["id"] in marked and it["id"] in result and not markers_match(it["source"], result[it["id"]]):
                result.pop(it["id"])
                retry.append(it)
        if retry:
            result.update(self._translate_between_markers(retry, context))
        return result

    def _translate_between_markers(self, items: list[dict], context: str) -> dict[str, str]:
        """Translate the text between the markers and put the markers back where they were.

        A piece with no letter (spaces, punctuation) stays as it is. An item with a piece
        that did not come back, or whose answer brings markers of its own, gets no
        translation: the caller counts it as refused.
        """
        parts: list[dict] = []
        plans: list[tuple[dict, list]] = []
        for it in items:
            plan: list = []  # ("keep", text) or ("part", id, lead, trail)
            pieces = MARKER_RE.split(it["source"])
            found = MARKER_RE.findall(it["source"])
            for n, piece in enumerate(pieces):
                if re.search(r"[^\W\d_]", piece):
                    core = piece.strip()
                    lead = piece[: len(piece) - len(piece.lstrip())]
                    trail = piece[len(piece.rstrip()):]
                    part_id = f"{it['id']}~{n}"
                    parts.append({"id": part_id, "source": core, "max_chars": 0})
                    plan.append(("part", part_id, lead, trail))
                else:
                    plan.append(("keep", piece))
                if n < len(found):
                    plan.append(("keep", found[n]))
            plans.append((it, plan))
        got = self._translate_plain(parts, context) if parts else {}
        out: dict[str, str] = {}
        for it, plan in plans:
            text = ""
            for step in plan:
                if step[0] == "keep":
                    text += step[1]
                    continue
                piece = (got.get(step[1]) or "").strip()
                if not piece or markers(piece):
                    text = None
                    break
                text += step[2] + piece + step[3]
            if text is not None and markers_match(it["source"], text):
                out[it["id"]] = text
        return out

    def _translate_plain(self, items: list[dict], context: str = "") -> dict[str, str]:
        """One batch with the number templates filled and the line breaks kept (no markup check)."""
        if not items:
            return {}
        # A number template ("所持金：{0} G", see numbers.py) goes with sample
        # numbers in its placeholders: no backend has to keep "{0}" intact.
        filled: dict[str, list[str]] = {}
        work = []
        for it in items:
            count = len(numbers.placeholders(it["source"]))
            if count:
                filled[it["id"]] = numbers.samples(count)
                it = {**it, "source": numbers.fill(it["source"], filled[it["id"]])}
            work.append(it)
        if self.split_lines and any(("\n" in it["source"] or "\r" in it["source"]) for it in work):
            result = self._translate_split(work, context)
        else:
            result = self._translate_items(work, context)
        for eid, values in filled.items():
            back = numbers.retemplate(result.get(eid, ""), values)
            if back is None:
                result.pop(eid, None)  # the numbers did not survive: no translation for the template
            else:
                result[eid] = back
        return result

    def _translate_items(self, items: list[dict], context: str) -> dict[str, str]:
        """Translate one batch. The only thing a backend must write."""
        raise NotImplementedError

    def _translate_split(self, items: list[dict], context: str) -> dict[str, str]:
        """Each line of a multi-line text is its own item; the breaks come back as they were."""
        parts: list[dict] = []
        plans: list[tuple[dict, list, list[str]]] = []
        for it in items:
            pieces = re.split(r"(\r\n|\n|\r)", it["source"])
            if len(pieces) == 1:
                parts.append(it)
                continue
            lines, seps = pieces[0::2], pieces[1::2]
            slots = []
            for n, line in enumerate(lines):
                if line.strip():
                    part_id = f"{it['id']}#{n}"
                    parts.append({"id": part_id, "source": line, "max_chars": 0})
                    slots.append(part_id)
                else:
                    slots.append(None)  # empty line stays empty
            plans.append((it, slots, seps))
        got = self._translate_items(parts, context)
        result = {it["id"]: got[it["id"]] for it in items if it["id"] in got}
        for it, slots, seps in plans:
            if any(slot and not got.get(slot) for slot in slots):
                continue  # a line is missing: the item counts as not translated
            text = ""
            for n, slot in enumerate(slots):
                line = got[slot].strip() if slot else ""
                text += line + (seps[n] if n < len(seps) else "")
            result[it["id"]] = text
        return result

    @staticmethod
    def _fake(it: dict) -> str:
        """What ``dry_run`` answers: no model, no network, same shape as a real answer."""
        limit = it.get("max_chars") or 0
        text = "EN:" + it["source"]
        if limit and len(text) > limit:
            text = text[: max(1, limit)]
        return text

    # ------------------------------------------------------------ the queue
    def translate_all(self, entries: Iterable, on_progress=None, ignore_limit: bool = False,
                      context: str = "", workers: int = 1, should_stop=None,
                      rejected: set | None = None) -> dict[str, str]:
        """Translate everything in batches.

        ``workers`` > 1 sends that many batches at once (only faster when the
        Ollama server runs with OLLAMA_NUM_PARALLEL > 1; otherwise they queue).
        ``should_stop()`` is checked before each batch; what was done is returned.
        ``rejected``, when given, receives the id of every text the backend
        answered for without an error but without a usable translation. A
        failed request (server offline, network down) is not a rejection: that
        text may translate fine next time.
        """
        items = [
            {"id": e.id, "source": e.source, "max_chars": 0 if ignore_limit else getattr(e, "max_chars", 0)}
            for e in entries
        ]
        out: dict[str, str] = {}
        total = len(items)
        lock = threading.Lock()
        unavailable: list[TranslatorUnavailable] = []  # set by whichever worker finds the server gone
        # Lines that share a context (the labels of one image) go together, so
        # the model sees them side by side; only a very long list is split.
        size = max(self.batch, 40) if context else self.batch
        chunks = [items[i : i + size] for i in range(0, total, size)]

        def one(chunk):
            if unavailable or (should_stop and should_stop()):
                return
            part: dict[str, str] = {}
            declined: list[str] = []  # answered without an error, but no translation
            try:
                part = self.translate_batch(chunk, context)
                declined = [it["id"] for it in chunk if not part.get(it["id"])]
            except TranslatorUnavailable as exc:
                unavailable.append(exc)
                return
            except TranslatorTimeout as exc:
                # One by one, each item would wait the whole timeout again: the batch waits for the
                # next call (the bridge's next lap), and nothing in it counts as refused.
                self.log(msg("log_tr_batch_failed_stop", count=len(chunk), error=exc))
                return
            except Exception as exc:  # noqa: BLE001 - one bad batch does not take down the rest
                self.log(msg("log_tr_batch_failed", count=len(chunk), error=exc))
                for it in chunk:
                    if unavailable or (should_stop and should_stop()):
                        break
                    try:
                        got = self.translate_batch([it])
                    except TranslatorUnavailable as exc2:
                        unavailable.append(exc2)
                        break
                    except TranslatorTimeout as exc2:
                        self.log(msg("log_tr_item_failed_stop", id=it["id"], error=exc2))
                        break
                    except TextRefused as exc2:  # the service refuses this text: a refusal, not a failure
                        self.log(msg("log_tr_item_refused", id=it["id"], error=exc2))
                        declined.append(it["id"])
                        continue
                    except Exception as exc2:  # noqa: BLE001
                        self.log(msg("log_tr_item_failed", id=it["id"], error=exc2))
                        continue
                    part.update(got)
                    if not got.get(it["id"]):
                        declined.append(it["id"])
            with lock:
                out.update(part)
                if rejected is not None:
                    rejected.update(declined)
                done = min(len(out), total)
            if on_progress:
                on_progress(done, total)

        if workers > 1 and len(chunks) > 1:
            from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

            with ThreadPoolExecutor(max_workers=workers) as pool:
                list(pool.map(one, chunks))
        else:
            for chunk in chunks:
                one(chunk)
        if unavailable:
            unavailable[0].partial = out  # what the batches before it brought (C2/C4)
            raise unavailable[0]
        return out

    # --------------------------------------------------------------- extras
    def suggest_style(self, lines: list[str]) -> str:
        raise RuntimeError("Style generation is available only with the Ollama backend.")

    def close(self) -> None:
        """Release what the backend holds open (connections, models). Nothing by default."""
