"""Is this text in the game's source language? One rule for the mod and for Python (M4).

The same rule is written in ``main.lua`` (``count_scripts``, ``SOURCE_RULES``,
``source_text_rule``), and ``tests/test_numbers.py`` runs a list of texts through both
and compares. Change one side, change the other.

Letters are counted by script:

* kana: U+3040-30FF and the half-width katakana U+FF66-FF9F (the half-width
  punctuation U+FF61-FF65, like ``｢`` and ``｣``, is not kana);
* ideograms: U+3400-4DBF, U+4E00-9FFF and the compatibility ideograms U+F900-FAFF;
* hangul: U+AC00-D7A3, U+1100-11FF, U+3130-318F;
* latin: A-Z and a-z.

A CJK or hangul character is worth about one word, a Latin word four or five
letters: a text with more than four Latin letters per source character is a
sentence in another language that only quotes a source term (an English caption
with 「開く」 in it) and is not source text.

In a Japanese game one ideogram alone (``戻``, ``円``) counts: a one-kanji menu label
is common, and widgets, combo options and the OCR share this one rule (M4.2). The
typing animation that shows ``設`` before ``設定`` is handled by the mod's wait for
the text to settle, not here.
"""
from __future__ import annotations

LATIN_PER_SOURCE_CHAR = 4


def count_scripts(text: str) -> dict[str, int]:
    counts = {"kana": 0, "cjk": 0, "hangul": 0, "latin": 0}
    for ch in text or "":
        cp = ord(ch)
        if 0x3040 <= cp <= 0x30FF or 0xFF66 <= cp <= 0xFF9F:
            counts["kana"] += 1
        elif 0x3400 <= cp <= 0x4DBF or 0x4E00 <= cp <= 0x9FFF or 0xF900 <= cp <= 0xFAFF:
            counts["cjk"] += 1
        elif 0xAC00 <= cp <= 0xD7A3 or 0x1100 <= cp <= 0x11FF or 0x3130 <= cp <= 0x318F:
            counts["hangul"] += 1
        elif 0x41 <= cp <= 0x5A or 0x61 <= cp <= 0x7A:
            counts["latin"] += 1
    return counts


def _rule(code: str):
    code = (code or "ja").lower()
    for prefix in ("ja", "zh", "ko", "en"):
        if code.startswith(prefix):
            return prefix
    return "ja"


def is_source_text(text: str, source_lang: str = "ja") -> bool:
    """True when *text* looks like it belongs to the game's source language."""
    if not text:
        return False
    c = count_scripts(text)
    rule = _rule(source_lang)
    if rule == "ja":
        return (c["kana"] >= 1 or c["cjk"] >= 1) and \
            (c["kana"] + c["cjk"]) * LATIN_PER_SOURCE_CHAR >= c["latin"]
    if rule == "zh":
        return c["cjk"] >= 1 and c["kana"] == 0 and c["cjk"] * LATIN_PER_SOURCE_CHAR >= c["latin"]
    if rule == "ko":
        return c["hangul"] >= 1 and c["hangul"] * LATIN_PER_SOURCE_CHAR >= c["latin"]
    return c["latin"] >= 2 and c["kana"] == 0 and c["cjk"] == 0 and c["hangul"] == 0
