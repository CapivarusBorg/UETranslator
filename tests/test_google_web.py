"""Focused tests for the free Google Translate web backend.

The endpoint itself is never called: `fetch` is injected, so the tests only
cover the request discipline (dedupe, skipping, caps, failure handling) that
keeps the backend from hammering Google.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
import urllib.parse
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl.ai import create_translator
from uetl.google_web import GoogleHTTPError, GoogleWebTranslator, GoogleWebUnavailable
from uetl.translator_base import BaseTranslator


def reply(text: str) -> str:
    return json.dumps([[[f"T({text})", text, None, None, 10]], None, "ja"])


def entry(entry_id: str, source: str) -> SimpleNamespace:
    return SimpleNamespace(id=entry_id, source=source, max_chars=0)


class Recorder:
    """Stands in for the HTTP call and records every text it receives."""

    def __init__(self, fail_after: int | None = None):
        self.sent: list[str] = []
        self.fail_after = fail_after

    def __call__(self, text: str) -> str:
        if self.fail_after is not None and len(self.sent) >= self.fail_after:
            self.sent.append(text)
            raise ConnectionError("network down")  # the service, not the text
        self.sent.append(text)
        return reply(text)


def translate(translator, entries, **kwargs):
    """translate_all, with what came back before Google gave up (C4: giving up raises)."""
    try:
        return translator.translate_all(entries, **kwargs)
    except GoogleWebUnavailable as exc:
        return exc.partial


def make(fetch, **kwargs) -> GoogleWebTranslator:
    return GoogleWebTranslator(
        source_lang="ja",
        target_lang="en",
        fetch=fetch,
        delay=0,
        sleep=lambda _s: None,
        **kwargs,
    )


class GoogleWebTests(unittest.TestCase):
    def test_identical_lines_are_requested_once(self):
        recorder = Recorder()
        translator = make(recorder)
        entries = [
            entry("a", "こんにちは"),
            entry("b", "こんにちは"),
            entry("c", "さようなら"),
        ]
        out = translate(translator, entries)
        self.assertEqual(recorder.sent, ["こんにちは", "さようなら"])
        self.assertEqual(out["a"], out["b"])
        self.assertEqual(translator.requests, 2)

    def test_lines_without_source_script_never_hit_the_network(self):
        recorder = Recorder()
        translator = make(recorder)
        out = translate(translator, [
            entry("a", "HP"),
            entry("b", "1234"),
            entry("c", "  "),
            entry("d", "こんにちは"),
        ])
        self.assertEqual(recorder.sent, ["こんにちは"])
        self.assertEqual(out["a"], "HP")
        self.assertEqual(out["b"], "1234")
        self.assertNotIn("c", out)

    def test_stops_after_consecutive_failures(self):
        recorder = Recorder(fail_after=0)
        translator = make(recorder)
        entries = [entry(str(i), f"こんにちは{i}") for i in range(20)]
        out = translate(translator, entries)
        self.assertEqual(len(recorder.sent), GoogleWebTranslator.MAX_CONSECUTIVE_FAILURES)
        self.assertEqual(out, {})
        self.assertIn("failures in a row", translator.stopped_reason)

    def test_request_cap_is_respected(self):
        recorder = Recorder()
        translator = make(recorder)
        translator.MAX_REQUESTS = 3
        entries = [entry(str(i), f"こんにちは{i}") for i in range(10)]
        out = translate(translator, entries)
        self.assertEqual(len(recorder.sent), 3)
        self.assertEqual(len(out), 3)
        self.assertIn("request limit", translator.stopped_reason)

    def test_progress_reaches_the_total(self):
        recorder = Recorder()
        translator = make(recorder)
        seen: list[tuple[int, int]] = []
        translate(translator, 
            [entry(str(i), f"こんにちは{i}") for i in range(4)],
            on_progress=lambda done, total: seen.append((done, total)),
        )
        self.assertEqual(seen[-1], (4, 4))

    def test_empty_answer_counts_as_a_failure(self):
        translator = make(lambda _text: "not json")
        out = translate(translator, [entry("a", "こんにちは")])
        self.assertEqual(out, {})
        self.assertEqual(translator.failures, 1)

    def test_parse_joins_every_segment(self):
        payload = json.dumps([[["Hello", "こんにちは", None, None, 10],
                               [" world", " 世界", None, None, 3]], None, "ja"])
        self.assertEqual(GoogleWebTranslator.parse(payload), "Hello world")
        self.assertEqual(GoogleWebTranslator.parse("<!DOCTYPE html>"), "")

    def test_dry_run_does_not_touch_the_network(self):
        recorder = Recorder()
        translator = make(recorder, dry_run=True)
        out = translate(translator, [entry("a", "こんにちは")])
        self.assertEqual(out["a"], "EN:こんにちは")
        self.assertEqual(recorder.sent, [])

    def test_factory_builds_the_backend(self):
        translator = create_translator("google", source_lang="ja", target_lang="en")
        self.assertIsInstance(translator, GoogleWebTranslator)
        self.assertEqual((translator.source_code, translator.target_code), ("ja", "en"))

    def test_translate_all_takes_the_shared_contract_arguments(self):
        # The same call every caller makes on any backend: extra arguments are accepted and ignored.
        recorder = Recorder()
        translator = make(recorder)
        out = translate(translator, 
            [entry("a", "こんにちは")], on_progress=None, ignore_limit=True,
            context="labels of one screen", workers=2, should_stop=lambda: False,
        )
        self.assertEqual(out, {"a": "T(こんにちは)"})

    def test_should_stop_is_checked_before_every_line(self):
        recorder = Recorder()
        translator = make(recorder)
        asked = []

        def stop_after_two() -> bool:
            asked.append(1)
            return len(asked) > 2

        out = translate(translator, [entry(str(i), f"こんにちは{i}") for i in range(5)],
                                       should_stop=stop_after_two)
        self.assertEqual(len(out), 2)
        self.assertEqual(len(recorder.sent), 2)

    def test_split_lines_sends_each_line_apart_when_asked(self):
        recorder = Recorder()
        translator = make(recorder, split_lines=True)
        out = translate(translator, [entry("a", "はい\nいいえ")])
        self.assertEqual(sorted(recorder.sent), ["いいえ", "はい"])
        self.assertEqual(out["a"], "T(はい)\nT(いいえ)")
        whole = Recorder()
        self.assertEqual(translate(make(whole), [entry("a", "はい\nいいえ")])["a"], "T(はい\nいいえ)")

    def test_rejected_collects_lines_that_came_back_without_a_translation(self):
        translator = make(Recorder())
        too_long = "あ" * (GoogleWebTranslator.MAX_TEXT_CHARS + 1)
        refused: set[str] = set()
        out = translate(translator, [entry("a", "こんにちは"), entry("b", too_long)], rejected=refused)
        self.assertEqual(list(out), ["a"])
        self.assertEqual(refused, {"b"})

    def test_a_failing_endpoint_is_not_a_rejection(self):
        refused: set[str] = set()
        out = translate(make(Recorder(fail_after=0)), 
            [entry(str(i), f"こんにちは{i}") for i in range(3)], rejected=refused)
        self.assertEqual((out, refused), ({}, set()))
        refused = set()
        out = translate(make(lambda _text: "not json"), [entry("a", "こんにちは")], rejected=refused)
        self.assertEqual((out, refused), ({}, set()))

    def test_translate_all_keeps_the_connection_open_for_the_next_call(self):
        # The bridge calls translate_all once per block: closing here would reconnect every time.
        class Conn:
            closed = 0

            def close(self):
                Conn.closed += 1

        translator = make(Recorder())
        conn = Conn()
        translator._conn = conn
        translate(translator, [entry("a", "こんにちは")])
        translate(translator, [entry("b", "さようなら")])
        self.assertEqual(Conn.closed, 0)
        self.assertIs(translator._conn, conn)
        translator.close()
        self.assertEqual(Conn.closed, 1)
        self.assertIsNone(translator._conn)

    def test_line_breaks_at_the_ends_of_a_text_survive(self):
        # Google keeps the breaks in the middle by itself, but parse() strips the ends.
        hello = lambda text: json.dumps([[["Hello", text, None, None, 10]], None, "ja"])  # noqa: E731
        translator = make(hello)
        cases = {
            "こんにちは\r\n": "Hello\r\n",
            "\nこんにちは": "\nHello",
            "\r\n\r\nこんにちは\n\n": "\r\n\r\nHello\n\n",
            "こんにちは": "Hello",
            " こんにちは ": "Hello",
            "はい\nいいえ": "Hello",
            "\nこんにちは \n": "\nHello\n",
        }
        for index, (source, expected) in enumerate(cases.items()):
            with self.subTest(source=source):
                out = translator.translate_batch([{"id": str(index), "source": source, "max_chars": 0}])
                self.assertEqual(out[str(index)], expected)

    def test_the_cached_translation_keeps_the_breaks_too(self):
        hello = lambda text: json.dumps([[["Hello", text, None, None, 10]], None, "ja"])  # noqa: E731
        translator = make(hello)
        first = translator.translate_batch([{"id": "a", "source": "こんにちは\r\n", "max_chars": 0}])
        second = translator.translate_batch([{"id": "b", "source": "こんにちは\r\n", "max_chars": 0}])
        self.assertEqual((first["a"], second["b"]), ("Hello\r\n", "Hello\r\n"))
        self.assertEqual(translator.requests, 1)

    def test_it_has_the_shared_contract_attributes(self):
        translator = make(Recorder())
        self.assertIsInstance(translator, BaseTranslator)
        self.assertEqual(translator.label, "Google")
        self.assertFalse(translator.uses_ollama)
        self.assertFalse(translator.supports_context)
        self.assertFalse(translator.supports_glossary)

    def test_factory_hands_split_lines_to_google(self):
        translator = create_translator("google", source_lang="ja", target_lang="en", split_lines=True)
        self.assertTrue(translator.split_lines)

    def test_style_is_reported_as_unsupported(self):
        translator = make(Recorder())
        self.assertFalse(translator.supports_style)
        with self.assertRaises(RuntimeError):
            translator.suggest_style(["こんにちは"])


class GiveUpTests(unittest.TestCase):
    def test_giving_up_raises_with_what_came_back(self):
        # C4: the caller (uetl.py translate) must know Google gave up, and keep what was done.
        recorder = Recorder(fail_after=1)
        translator = make(recorder)
        with self.assertRaises(GoogleWebUnavailable) as caught:
            translator.translate_all([entry(str(i), f"こんにちは{i}") for i in range(10)])
        self.assertEqual(caught.exception.partial, {"0": "T(こんにちは0)"})


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class GoogleErrorsTests(unittest.TestCase):
    """T3: a text Google refuses is a refusal; "too many requests" rests the endpoint."""

    def fetch_with(self, status_for):
        sent: list[str] = []

        def fetch(text):
            sent.append(text)
            status = status_for(text)
            if status != 200:
                raise GoogleHTTPError(status)
            return reply(text)

        return fetch, sent

    def test_a_400_is_a_refusal_of_that_text_and_the_rest_goes_on(self):
        fetch, _sent = self.fetch_with(lambda text: 400 if text.startswith("悪") else 200)
        translator = make(fetch)
        refused: set[str] = set()
        entries = [entry(f"bad{i}", f"悪い{i}") for i in range(6)] + [entry("ok", "はい")]
        out = translate(translator, entries, rejected=refused)
        self.assertEqual(out, {"ok": "T(はい)"})
        self.assertEqual(refused, {f"bad{i}" for i in range(6)}, "six in a row and the breaker stays closed")
        self.assertEqual(translator.failures, 0)

    def test_a_429_rests_the_endpoint_across_calls_until_the_deadline(self):
        clock = Clock()
        state = {"status": 429}
        fetch, sent = self.fetch_with(lambda _text: state["status"])
        translator = make(fetch, clock=clock)
        self.assertEqual(translate(translator, [entry("a", "はい"), entry("b", "いいえ")]), {})
        self.assertEqual(len(sent), 1, "the run stops at the 429")
        state["status"] = 200
        clock.now += 30
        self.assertEqual(translate(translator, [entry("a", "はい")]), {})
        self.assertEqual(len(sent), 1, "still resting: no request")
        clock.now += 31
        self.assertEqual(translate(translator, [entry("a", "はい")]), {"a": "T(はい)"})
        self.assertEqual(len(sent), 2)

    def test_the_rest_grows_while_the_429s_go_on(self):
        clock = Clock()
        fetch, sent = self.fetch_with(lambda _text: 403)
        translator = make(fetch, clock=clock)
        waits = []
        for _ in range(3):
            translate(translator, [entry("a", "はい")])
            waits.append(translator._blocked_until - clock.now)
            clock.now = translator._blocked_until
        self.assertEqual(waits, [60.0, 300.0, 900.0])
        self.assertEqual(len(sent), 3)

    def test_failures_in_a_row_add_up_across_calls(self):
        recorder = Recorder(fail_after=0)
        translator = make(recorder, clock=Clock())
        for n in range(4):
            translate(translator, [entry(str(n), f"こんにちは{n}")])
        self.assertEqual(len(recorder.sent), 4)
        translate(translator, [entry("x", "こんにちは"), entry("y", "さようなら")])
        self.assertEqual(len(recorder.sent), 5, "the fifth failure in a row opens the breaker")
        self.assertIn("failures in a row", translator.stopped_reason)

    def test_the_request_cap_spans_calls_and_resets_with_the_window(self):
        clock = Clock()
        recorder = Recorder()
        translator = make(recorder, clock=clock)
        translator.MAX_REQUESTS = 3
        for n in range(5):
            translate(translator, [entry(str(n), f"こんにちは{n}")])
        self.assertEqual(len(recorder.sent), 3)
        clock.now += translator.REQUEST_WINDOW
        translate(translator, [entry("z", "さようなら")])
        self.assertEqual(len(recorder.sent), 4)

    def test_a_long_text_goes_in_sentences_that_fit_in_a_request(self):
        recorder = Recorder()
        translator = make(recorder)
        sentence = "あ" * 99 + "。"
        text = sentence * 10  # 1000 characters, ~9 KB in the URL
        out = translate(translator, [entry("a", text)])
        self.assertGreater(len(recorder.sent), 1)
        self.assertEqual("".join(recorder.sent), text, "cut at the end of a sentence, nothing lost")
        for piece in recorder.sent:
            self.assertTrue(piece.endswith("。"))
            self.assertLessEqual(len(urllib.parse.quote(piece, safe="")), translator.MAX_QUERY_BYTES)
        self.assertEqual(out["a"], " ".join(f"T({piece})" for piece in recorder.sent))

    def test_a_dropped_keep_alive_connection_is_tried_once_more(self):
        import http.client  # noqa: PLC0415

        class Response:
            status = 200

            def read(self):
                return reply("はい").encode()

        class Conn:
            made = []

            def __init__(self, drop):
                self.drop = drop
                Conn.made.append(self)

            def request(self, *_a, **_k):
                if self.drop:
                    raise http.client.RemoteDisconnected("closed")

            def getresponse(self):
                return Response()

            def close(self):
                pass

        translator = GoogleWebTranslator(delay=0)
        fresh = iter([Conn(True), Conn(False)])
        translator._connection = lambda: translator._conn or setattr(translator, "_conn", next(fresh)) or translator._conn
        self.assertEqual(translate(translator, [entry("a", "はい")]), {"a": "T(はい)"})
        self.assertEqual(len(Conn.made), 2)


if __name__ == "__main__":
    unittest.main()
