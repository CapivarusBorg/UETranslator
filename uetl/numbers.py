"""Texts with numbers that change (gold, HP, timers, counters) share one translation.

The game shows ``所持金：1,280 G``, then ``所持金：1,281 G``, and so on. Each value
would be a new text for the AI, the queue and the store. Instead, the mod turns
every run of digits into a numbered placeholder and asks once for the template::

    所持金：1,280 G   ->   所持金：{0} G   ->   Gold: {0} G   ->   Gold: 1,280 G

The same rules live in ``main.lua`` (``number_template``); both sides must agree
on what a number is, or the template the mod asks for would not match the one
the store holds.

* A number is a run of ASCII or full-width digits, with ``.`` or ``,`` allowed
  between digits (``1,280``, ``3.5``, ``１２``).
* A text that already has ``{`` or ``}`` is never turned into a template: its
  braces may be the game's own and would mix with ours.

The translators never see a placeholder (``translator_base.translate_batch``):
each one is filled with a sample number, the text is translated like any
other, and the samples are turned back into placeholders. When the samples do
not come back intact (a month name for ``12月``, a number written out in words)
the template is refused, and after a few tries it is marked "failed"; the mod
then asks for the texts with their real numbers instead (see ``export_cache``).
"""
from __future__ import annotations

import re

DIGITS = "0-9０-９"
NUMBER_RE = re.compile(f"[{DIGITS}]+(?:[.,][{DIGITS}]+)*")
PLACEHOLDER_RE = re.compile(r"\{(\d+)\}")
# Distinct, plural (not 1) and without separators; more than these get 100 + n.
_SAMPLES = ("12", "34", "56", "78", "91", "23", "45", "67", "89")

_FULLWIDTH = str.maketrans("０１２３４５６７８９", "0123456789")


def split(text: str) -> tuple[str | None, list[str]]:
    """``(template, values)``; ``(None, [])`` when the text has no number or has braces."""
    if not text or "{" in text or "}" in text:
        return None, []
    values = NUMBER_RE.findall(text)
    if not values:
        return None, []
    counter = iter(range(len(values)))
    return NUMBER_RE.sub(lambda _m: "{%d}" % next(counter), text), values


def placeholders(text: str) -> list[int]:
    """Indexes of the ``{n}`` placeholders of a template made by :func:`split`, in order.

    Empty when ``text`` is not such a template: it has no placeholder, a digit
    outside one, or indexes that are not ``0..n-1`` in order (what ``split``
    writes). A text the game shows with its own ``{0}`` is not one either,
    unless it looks exactly like ours, and then treating it as one is harmless.
    """
    found = [int(m) for m in PLACEHOLDER_RE.findall(text or "")]
    if not found or found != list(range(len(found))):
        return []
    rest = PLACEHOLDER_RE.sub("", text)
    if NUMBER_RE.search(rest) or "{" in rest or "}" in rest:
        return []
    return found


def is_template(text: str) -> bool:
    return bool(placeholders(text))


def fill(template: str, values: list[str]) -> str:
    """Put ``values`` into the ``{n}`` placeholders (one that has no value stays as it is)."""

    def one(match: re.Match) -> str:
        index = int(match.group(1))
        return values[index] if index < len(values) else match.group(0)

    return PLACEHOLDER_RE.sub(one, template)


def samples(count: int) -> list[str]:
    return [_SAMPLES[n] if n < len(_SAMPLES) else str(100 + n) for n in range(count)]


def retemplate(translation: str, values: list[str]) -> str | None:
    """Turn the sample ``values`` found in a translation back into placeholders.

    Every value must come back exactly once and no other number may appear;
    otherwise ``None`` (the translation cannot serve other numbers).
    """
    if not translation:
        return None
    wanted = {value: n for n, value in enumerate(values)}
    seen: set[int] = set()
    ok = True

    def one(match: re.Match) -> str:
        nonlocal ok
        index = wanted.get(match.group(0).translate(_FULLWIDTH))
        if index is None or index in seen:
            ok = False
            return match.group(0)
        seen.add(index)
        return "{%d}" % index

    if "{" in translation or "}" in translation:
        return None
    result = NUMBER_RE.sub(one, translation)
    if not ok or len(seen) != len(values):
        return None
    return result


def valid_target(source: str, target: str) -> bool:
    """A translation of a template keeps every placeholder (in any order) and adds no number.

    For a text that is not a template, anything goes.
    """
    wanted = placeholders(source)
    if not wanted:
        return True
    found = sorted(int(m) for m in PLACEHOLDER_RE.findall(target or ""))
    if found != sorted(wanted):
        return False
    return not NUMBER_RE.search(PLACEHOLDER_RE.sub("", target))
