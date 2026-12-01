"""Pieces of a typing animation that old stores still hold (T1).

Before the mod waited for a text to settle (M1), a game that shows a line letter by
letter sent every step: ``ゆ``, ``ゆっ``, ``ゆっく``... each one an entry. "Is a prefix of
another text" does not tell them apart from real labels (``設定`` is the start of
``設定を適用して再起動``). What gives the animation away is the **chain**:

* a text (without the spaces at its end, U+3000 included) is continued by another
  that has at most :data:`STEP` more letters;
* the chain up to the final text has at least :data:`MIN_CHAIN` links (the final
  one counted);
* every link was first seen within :data:`WINDOW` seconds of the final text.

The final text of each chain stays.
"""
from __future__ import annotations

import bisect
from datetime import datetime, timezone
from typing import Iterable

STEP = 3
MIN_CHAIN = 3
WINDOW = 30.0


def strip_end(text: str) -> str:
    """The text without the spaces at its end (``str.rstrip`` already drops U+3000)."""
    return text.rstrip()


def _seconds(stamp: str) -> float | None:
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def typing_pieces(entries: Iterable) -> list[tuple[str, str]]:
    """``(piece, final text)`` for every entry that is a step of a typing animation.

    ``entries`` are store entries (anything with ``source`` and ``first_seen``). The
    pairs come in the order of the final text, then of the piece. An entry without
    a readable ``first_seen`` is never a piece: there is no way to check the window.
    """
    by_key: dict[str, list] = {}
    for entry in entries:
        key = strip_end(entry.source)
        if key:
            by_key.setdefault(key, []).append(entry)
    seen: dict[str, float | None] = {}
    for key, group in by_key.items():
        stamps = [s for s in (_seconds(e.first_seen) for e in group) if s is not None]
        seen[key] = min(stamps) if stamps else None
    ordered = sorted(by_key)

    # next link: the shortest text that starts with this one and has at most STEP more letters
    nxt: dict[str, str] = {}
    for key in ordered:
        best = None
        i = bisect.bisect_right(ordered, key)
        while i < len(ordered) and ordered[i].startswith(key):
            other = ordered[i]
            if len(other) - len(key) <= STEP and (best is None or len(other) < len(best)):
                best = other
            i += 1
        if best is not None:
            nxt[key] = best

    final_of: dict[str, str] = {}

    def final(key: str) -> str:
        path = []
        while key in nxt and key not in final_of:
            path.append(key)
            key = nxt[key]
        end = final_of.get(key, key)
        for step in path:
            final_of[step] = end
        return end

    chains: dict[str, list[str]] = {}
    for key in nxt:
        chains.setdefault(final(key), []).append(key)

    out = []
    for end in sorted(chains):
        links = chains[end]
        if len(links) + 1 < MIN_CHAIN or seen[end] is None:
            continue
        for key in sorted(links, key=lambda k: (len(k), k)):
            if seen[key] is None or abs(seen[end] - seen[key]) > WINDOW:
                continue
            final_source = by_key[end][0].source
            out.extend((entry.source, final_source) for entry in by_key[key])
    return out
