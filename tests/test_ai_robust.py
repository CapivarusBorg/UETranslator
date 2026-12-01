"""Robustness tests of the AI layer (without depending on the game)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import uetl.ai as ai_mod  # noqa: E402
from uetl.ai import Translator  # noqa: E402

failures: list[str] = []


def check(cond: bool, label: str, detail: str = "") -> None:
    print(f"  [{'PASS' if cond else 'FAIL'}] {label} {detail if not cond else ''}".rstrip())
    if not cond:
        failures.append(label)


class FakeItem:
    def __init__(self, i, src, cap=0):
        self.id = i
        self.source = src
        self.max_chars = cap


class BadServer(BaseHTTPRequestHandler):
    """Returns 500 with a JSON body, like Ollama does."""

    body = b'{"error":"model requires more system memory (12.0 GiB) than is available"}'
    calls = 0

    def do_POST(self):
        BadServer.calls += 1
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    def log_message(self, *a):
        pass


class FlakyTranslator(Translator):
    """Fails on batches with more than 1 item (simulates a prompt that is too big)."""

    def translate_batch(self, items):
        if len(items) > 1:
            raise RuntimeError("HTTP 500: context length exceeded")
        return {items[0]["id"]: "EN:" + items[0]["source"]}


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    print("== 1. the HTTP error body shows up in the message ==")
    server = HTTPServer(("127.0.0.1", 0), BadServer)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logs: list[str] = []
    tr = Translator(url=f"http://127.0.0.1:{port}/api/generate", model="x", log=logs.append)
    try:
        # The 500 is retried (3 rounds x 2 addresses); the backoff is not what is checked here.
        with mock.patch.object(ai_mod.time, "sleep"):
            tr.translate_batch([{"id": "a", "source": "テスト", "max_chars": 0}])
        raised = False
    except RuntimeError as exc:
        raised = True
        msg = str(exc)
    server.shutdown()
    check(raised, "error propagated")
    joined = " | ".join(logs)
    check("model requires more system memory" in joined, "500 body logged", joined[:200])
    check("VRAM" in joined, "VRAM hint suggested", joined[:200])

    print("== 2. a bad batch does not take down the rest ==")
    entradas = [FakeItem(f"id{i}", f"テキスト{i}") for i in range(7)]
    flaky = FlakyTranslator(url="http://127.0.0.1:1/api/generate", model="x", batch=4, log=lambda _m: None)
    # The retry waits (1.5 s, 3 s, ...) are not what this test checks: record them instead of sleeping.
    with mock.patch.object(ai_mod.time, "sleep"):
        out = flaky.translate_all(entradas, ignore_limit=True)
    check(len(out) == 7, "all 7 translated via the one-by-one fallback", f"{len(out)}")

    print("== 3. server down: translate_all stops and says so (without trying one by one) ==")
    from uetl.translator_base import TranslatorUnavailable  # noqa: PLC0415

    dead = Translator(url="http://127.0.0.1:1/api/generate", model="x", batch=2, log=lambda _m: None)
    # A closed port costs seconds per attempt on Windows; the refusal is what this test is about.
    import urllib.error  # noqa: PLC0415

    try:
        with mock.patch.object(ai_mod.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError(ConnectionRefusedError(10061, "refused"))), \
                mock.patch.object(ai_mod.time, "sleep"):
            dead.translate_all([FakeItem("a", "あ"), FakeItem("b", "い")], ignore_limit=True)
        unavailable = None
    except TranslatorUnavailable as exc:
        unavailable = exc
    check(unavailable is not None, "raises TranslatorUnavailable instead of returning {}", str(unavailable))
    check(isinstance(unavailable, RuntimeError), "TranslatorUnavailable is a RuntimeError")

    print("== 4. consistent options in the payload ==")
    t2 = Translator(url="http://127.0.0.1:11434/api/generate", model="m", num_ctx=2048, num_predict=256, keep_alive="10m")
    check(t2.num_ctx == 2048 and t2.num_predict == 256, "num_ctx/num_predict applied")
    check(t2.keep_alive == "10m", "keep_alive applied")

    print("== 4b. thinking off in the payload (and resend without the field if the server refuses) ==")
    sent: list[dict] = []

    class ThinkProbe(Translator):
        def _post(self, payload):
            sent.append(dict(payload))
            if "think" in payload and len(sent) == 1 and self.model == "old":
                raise RuntimeError('HTTP 400: invalid field "think"')
            return {"response": '{"a": "Hello"}'}

    out = ThinkProbe(url="http://127.0.0.1:11434/api/generate", model="m").translate_batch(
        [{"id": "a", "source": "こんにちは", "max_chars": 0}])
    check(sent and sent[0].get("think") is False, "payload carries think=false", str(sent[:1]))
    check(out == {"a": "Hello"}, "translation read normally", str(out))
    sent.clear()
    out = ThinkProbe(url="http://127.0.0.1:11434/api/generate", model="old").translate_batch(
        [{"id": "a", "source": "こんにちは", "max_chars": 0}])
    check(len(sent) == 2 and "think" not in sent[1], "resends without think when refused", str(sent))
    check(out == {"a": "Hello"}, "fallback translates", str(out))

    print("== 5. a URL without an endpoint is completed (405 method not allowed) ==")
    from uetl.ai import normalize_url  # noqa: PLC0415

    check(normalize_url("http://127.0.0.1:11434") == "http://127.0.0.1:11434/api/generate",
          "bare host becomes /api/generate", normalize_url("http://127.0.0.1:11434"))
    check(normalize_url("http://127.0.0.1:11434/") == "http://127.0.0.1:11434/api/generate",
          "with a trailing slash too")
    check(normalize_url("127.0.0.1:11434") == "http://127.0.0.1:11434/api/generate",
          "without a scheme gets http://")
    check(normalize_url("") == "http://127.0.0.1:11434/api/generate", "empty uses the default")
    check(normalize_url("http://127.0.0.1:11434/api/generate") == "http://127.0.0.1:11434/api/generate",
          "ollama endpoint stays the same")
    check(normalize_url("http://127.0.0.1:1234/v1") == "http://127.0.0.1:1234/v1/chat/completions",
          "openai /v1 gets /chat/completions")
    check(normalize_url("http://127.0.0.1:1234/v1/chat/completions") == "http://127.0.0.1:1234/v1/chat/completions",
          "openai endpoint stays the same")
    check(normalize_url("http://127.0.0.1:11434/api/chat") == "http://127.0.0.1:11434/api/generate",
          "ollama's /api/chat becomes /api/generate (the request is a generate one)", normalize_url("http://127.0.0.1:11434/api/chat"))
    check(normalize_url("http://127.0.0.1:11434/api/chat/") == "http://127.0.0.1:11434/api/generate",
          "/api/chat/ with a trailing slash too")
    check(normalize_url("http://host:11434/prefix/api/chat") == "http://host:11434/prefix/api/generate",
          "the path prefix stays")
    check(normalize_url("http://127.0.0.1:11434/api/embeddings") == "http://127.0.0.1:11434/api/embeddings",
          "another /api/ endpoint is left alone")
    check(Translator(url="http://127.0.0.1:11434/api/chat", model="m").url == "http://127.0.0.1:11434/api/generate",
          "the translator created with /api/chat uses /api/generate")
    check(Translator(url="http://127.0.0.1:11434", model="m").ollama is True,
          "bare host gets ollama's native mode")
    check(Translator(url="http://127.0.0.1:1234/v1", model="m").ollama is False,
          "/v1 gets openai mode")

    print("== 5b. ollama_base: a single normalizer for Ollama's admin addresses ==")
    from uetl.ai import ollama_base  # noqa: PLC0415

    origin = "http://127.0.0.1:11434"
    for given in (origin, origin + "/", origin + "/api/generate", origin + "/api/chat",
                  origin + "/api/tags", origin + "/v1", origin + "/v1/", origin + "/v1/chat/completions",
                  "127.0.0.1:11434", "127.0.0.1:11434/v1", "  " + origin + "  ", "HTTP://127.0.0.1:11434/v1"):
        got = ollama_base(given)
        check(got == origin, f"ollama_base({given!r}) -> origin", got)
    check(ollama_base("") == origin and ollama_base(None) == origin, "ollama_base empty/None uses the default")
    check(ollama_base("localhost:11434/api/generate") == "http://localhost:11434", "localhost without a scheme")
    check(ollama_base("https://host:11434/api/generate") == "https://host:11434", "https stays")
    check(ollama_base("http://api/api/generate") == "http://api", "a host called api is not cut")
    check(ollama_base("http://v1:11434/v1") == "http://v1:11434", "a host called v1 is not cut")
    check(ollama_base("http://host:11434/prefix/api/generate") == "http://host:11434/prefix",
          "reverse proxy prefix stays")
    check(ollama_base("http://host:11434/prefix/v1") == "http://host:11434/prefix",
          "reverse proxy prefix stays with /v1")
    check(ollama_base("http://host:11434/api/ollama/api/generate") == "http://host:11434/api/ollama",
          "cuts at the LAST /api segment: a prefix that has /api stays")
    check(ollama_base("http://host:11434/prefix/") == "http://host:11434/prefix", "bare prefix with a slash")
    # /api or /v1 segments stuck to each other: the last one is the endpoint, the previous one is a proxy prefix
    for given, want in (
        ("http://host/api/api/generate", "http://host/api"),
        ("http://host/api", "http://host/api"),
        ("http://host/api/", "http://host/api"),
        ("http://host/v1/api/generate", "http://host/v1"),
        ("http://host/api/v1/chat/completions", "http://host/api"),
        ("http://host/api/v1", "http://host/api"),
        ("http://host/v1/v1", "http://host/v1"),
    ):
        got = ollama_base(given)
        check(got == want, f"ollama_base({given!r}) -> {want!r}", got)
    # only the whole segment counts: /apiary and /v1beta or /v10 are not endpoints
    for given, want in (
        ("http://host/apiary/api/generate", "http://host/apiary"),
        ("http://host/v1beta/api/generate", "http://host/v1beta"),
        ("http://host/apix/v1", "http://host/apix"),
        ("http://host/v10/api/tags", "http://host/v10"),
        ("http://host/api/v1beta/api/generate", "http://host/api/v1beta"),
        # after the real endpoint, a word that only starts with api/v1 does not become the cut
        ("http://host/api/v1beta", "http://host"),
        ("http://host/api/apiary", "http://host"),
    ):
        got = ollama_base(given)
        check(got == want, f"ollama_base({given!r}) respects the segment boundary -> {want!r}", got)
    # the path is compared case-insensitively
    check(ollama_base("http://host/API/generate") == "http://host", "an uppercase /API segment is cut",
          ollama_base("http://host/API/generate"))
    check(ollama_base("http://host/Prefix/V1/chat/completions") == "http://host/Prefix",
          "an uppercase /V1 segment is cut, the prefix stays", ollama_base("http://host/Prefix/V1/chat/completions"))
    # no trailing slash left at the end of the result
    check(ollama_base("http://h//api/generate") == "http://h", "double slashes in the path leave no trailing slash",
          ollama_base("http://h//api/generate"))
    check(not ollama_base("http://host/prefix//").endswith("/"), "the result never ends in a slash",
          ollama_base("http://host/prefix//"))
    check(Translator(url="http://127.0.0.1:11434/v1", model="m").url == origin + "/v1/chat/completions",
          "the translator still uses normalize_url (ollama_base does not touch it)")

    print("== 6. request with short ids, plain text, echo and context ==")
    prompts: list[str] = []

    class Short(Translator):
        def __init__(self, reply, **kw):
            super().__init__(url="http://127.0.0.1:11434/api/generate", model="m", **kw)
            self.reply = reply

        def _complete(self, prompt):
            prompts.append(prompt)
            if prompt.startswith("Translate from"):
                return '{"translation": "Single"}'
            return self.reply

    items = [{"id": "aaaaaaaaaaaa", "source": "設定", "max_chars": 0},
             {"id": "bbbbbbbbbbbb", "source": "音量", "max_chars": 6}]
    out = Short('{"1": "Settings", "2": "Volume"}').translate_batch(items)
    sent = json.loads(prompts[0][prompts[0].index("{\n"):])
    check(sent == {"1": "設定", "2": {"source": "音量", "max": 6}}, "short ids; object only with a limit", str(sent))
    check("aaaaaaaaaaaa" not in prompts[0], "real id is not in the request")
    check(out == {"aaaaaaaaaaaa": "Settings", "bbbbbbbbbbbb": "Volume"}, "goes back to the real ids", str(out))
    prompts.clear()
    out = Short('{"1": "設定", "2": "Volume"}').translate_batch(items)
    check(out == {"aaaaaaaaaaaa": "Single", "bbbbbbbbbbbb": "Volume"}, "echo of the original becomes an extra request", str(out))
    prompts.clear()
    live = Short('{"1": "Volume"}')
    live.history_size = 2
    live.translate_batch([items[0] | {"id": "x1"}])
    live.reply = '{"1": "Hi"}'
    live.translate_batch([{"id": "x2", "source": "こんにちは", "max_chars": 0}])
    check("Previous lines" not in prompts[0], "first request without context")
    check('"設定" => "Volume"' in prompts[1], "previous lines go as context", prompts[1][:200])
    live.translate_batch([{"id": "x3", "source": "またね", "max_chars": 0}])
    check(len(live.history) == 2, "context keeps only the last lines", str(live.history))

    print("== 7. translate_all in parallel and with a stop ==")
    from types import SimpleNamespace  # noqa: PLC0415

    class Echo(Translator):
        def translate_batch(self, chunk, context=""):
            return {it["id"]: "EN" + it["source"] for it in chunk}

    many = [SimpleNamespace(id=f"i{n}", source=str(n), max_chars=0) for n in range(50)]
    tr = Echo(url="http://127.0.0.1:11434/api/generate", model="m", batch=8)
    out = tr.translate_all(many, workers=4)
    check(len(out) == 50 and out["i7"] == "EN7", "4 batches at a time translate everything", str(len(out)))
    calls = {"n": 0}

    def stop_after_two():
        calls["n"] += 1
        return calls["n"] > 2

    out = tr.translate_all(many, should_stop=stop_after_two)
    check(len(out) == 16, "stopping returns what was already done", str(len(out)))

    print("== 8. multi-line texts: each line goes apart (Extra light) ==")
    prompts.clear()

    class Lines(Translator):
        def _complete(self, prompt):
            prompts.append(prompt)
            payload = json.loads(prompt[prompt.index("{\n"):])
            return json.dumps({k: "EN(" + v + ")" for k, v in payload.items()})

    two = [{"id": "m", "source": "一行目\r\n二行目", "max_chars": 0},
           {"id": "s", "source": "単独", "max_chars": 0},
           {"id": "e", "source": "上\n\n下", "max_chars": 0}]
    split = Lines(url="http://127.0.0.1:11434/api/generate", model="m", split_lines=True)
    out = split.translate_batch(two)
    check(out.get("m") == "EN(一行目)\r\nEN(二行目)", "the \\r\\n break goes back in place", repr(out.get("m")))
    check(out.get("s") == "EN(単独)", "single-line text the same", repr(out.get("s")))
    check(out.get("e") == "EN(上)\n\nEN(下)", "an empty line stays empty", repr(out.get("e")))
    check(len(prompts) == 1, "everything in one request", str(len(prompts)))
    prompts.clear()
    whole = Lines(url="http://127.0.0.1:11434/api/generate", model="m").translate_batch(two[:1])
    check(whole.get("m") == "EN(一行目\r\n二行目)", "without split_lines the text goes whole", repr(whole))

    from uetl import profiles  # noqa: PLC0415

    e2b = {"backend": "ollama", "model": "hauhau-gemma4-e2b-aggressive:Q6_K_P", "split_lines": "auto"}
    check(profiles.split_lines_for(e2b) is True, "auto: Extra light splits the lines")
    check(profiles.split_lines_for(
        {**e2b, "model": "hf.co/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive:Q4_K_M"}) is True,
        "auto: Light splits the lines")
    check(profiles.split_lines_for(
        {**e2b, "model": "igorls/gemma-4-12B-it-qat-q4_0-unquantized-heretic:Q8_0"}) is False,
        "auto: Heavy sends the whole text")
    check(profiles.split_lines_for({**e2b, "model": "my-model:latest"}) is False,
          "auto: a new model from the user stays as it is")
    check(profiles.split_lines_for({**e2b, "model": "my-model", "split_lines": "on"}) is True,
          "on: splits on any model")
    check(profiles.split_lines_for({**e2b, "split_lines": "off"}) is False, "off: never splits")
    check(profiles.split_lines_for({"backend": "opus_mt", "model": "", "split_lines": "auto"}) is True,
          "auto: Opus-MT splits (measured: it joins the lines into a single text)")
    check(profiles.split_lines_for({"backend": "google", "model": "", "split_lines": "auto"}) is False,
          "auto: Google does not split (measured: it keeps the breaks itself)")
    check(profiles.split_lines_for({"backend": "opus_mt", "model": "", "split_lines": "off"}) is False,
          "off also applies to Opus-MT")
    check(profiles.split_lines_for({"backend": "google", "model": "", "split_lines": "on"}) is True,
          "on also applies to Google")

    print("== 9. an invalid AI response never becomes a translation (N3, D24) ==")

    valid = ai_mod._valid_translation
    check(valid("Hello", "こんにちは"), "normal text is valid")
    check(not valid("", "こんにちは") and not valid("  ", "こんにちは"), "empty is not valid")
    check(not any(valid(junk, "こんにちは") for junk in ("{}", "[]", '""', "[ ]", "{ }")),
          "only {} / [] / \"\" is not valid")
    check(not valid('{"translation": ""}', "こんにちは"), "JSON with an empty field is not valid")
    check(not valid('{"translation": "Hel', "こんにちは"), "JSON cut in the middle is not valid")
    check(not valid('["Hello"]', "こんにちは"), "JSON list is not valid")
    check(not valid("こんにちは", "こんにちは") and not valid(" こんにちは ", "こんにちは"),
          "echo of the original is not valid")
    check(valid("OK", "OK") and valid("1234", "1234"), "equal to the original with no foreign letter is valid")
    check(valid("{0} pieces", "{0}個") and valid("[Start]", "[スタート]") and valid("{{name}} wins", "{{name}}の勝ち"),
          "text that starts with a {0} or [Tag] marker is valid")

    class Reply(Translator):
        """Answers the batch request with `batch` and the single-text request with `single`."""

        def __init__(self, batch, single):
            super().__init__(url="http://127.0.0.1:11434/api/generate", model="m", log=lambda _m: None)
            self.batch_reply = batch
            self.single_reply = single

        def _complete(self, prompt):
            return self.single_reply if prompt.startswith("Translate from") else self.batch_reply

    def one(batch, single, source="こんにちは"):
        return Reply(batch, single).translate_batch([{"id": "a", "source": source, "max_chars": 0}])

    check(one('{"1": "{}"}', "{}") == {}, "{} in the batch and in the single request: left out", str(one('{"1": "{}"}', "{}")))
    check(one("{}", "{}") == {}, "{} only in the single request: left out")
    check(one("{}", '{"translation": ""}') == {}, "JSON with an empty field in the single request: left out",
          str(one("{}", '{"translation": ""}')))
    check(one("{}", '{"translation": "こんにちは"}') == {}, "echo in the single request: left out",
          str(one("{}", '{"translation": "こんにちは"}')))
    check(one("{}", '{"translation": "Hel') == {}, "JSON cut in the single request: left out")
    check(one("{}", '{"translation": "Hello"}') == {"a": "Hello"}, "JSON with a translation in the single request is valid",
          str(one("{}", '{"translation": "Hello"}')))
    check(one("{}", "Hello") == {"a": "Hello"}, "raw response without JSON is valid", str(one("{}", "Hello")))
    check(one("{}", '```json\n{"translation": "Hello"}\n```') == {"a": "Hello"}, "JSON inside a fence is valid")
    # "{count}" is a game marker; "{0}個" would be a number template (numbers.py), which goes with
    # sample numbers to the AI (below).
    check(one('{"1": "{count} pieces"}', "{}", "{count}個") == {"a": "{count} pieces"},
          "{count} marker at the start is valid in the batch", str(one('{"1": "{count} pieces"}', "{}", "{count}個")))
    check(one("{}", '{"translation": "{count} pieces"}', "{count}個") == {"a": "{count} pieces"},
          "{count} marker at the start is valid in the single request")
    check(one('{"1": "12 pieces"}', "{}", "{0}個") == {"a": "{0} pieces"},
          "number template: the AI receives 12 and the {0} comes back", str(one('{"1": "12 pieces"}', "{}", "{0}個")))

    print("== 10. translate_all says who the AI refused (came back with no error and no translation) ==")
    from uetl.translator_base import BaseTranslator  # noqa: PLC0415

    class Backend(BaseTranslator):
        """"x" is refused without an error, "boom" raises, the rest is translated."""

        fail_batches = False

        def _translate_items(self, items, context):
            if self.fail_batches and len(items) > 1:
                raise RuntimeError("HTTP 500: context length exceeded")
            if any(it["source"] == "boom" for it in items):
                raise RuntimeError("server offline")
            return {it["id"]: "EN" + it["source"] for it in items if it["source"] != "x"}

    def run(entries, workers=1, batch=8, **flags):
        backend = Backend(batch=batch, log=lambda _m: None)
        for name, value in flags.items():
            setattr(backend, name, value)
        refused: set[str] = set()
        out = backend.translate_all([FakeItem(i, s) for i, s in entries], workers=workers,
                                    rejected=refused, **({"should_stop": flags["stop"]} if "stop" in flags else {}))
        return out, refused

    out, refused = run([("a", "1"), ("b", "x")])
    check(out == {"a": "EN1"} and refused == {"b"}, "batch that comes back without an id: it goes in rejected", f"{out} {refused}")
    out, refused = run([("a", "1"), ("b", "x")], fail_batches=True)
    check(out == {"a": "EN1"} and refused == {"b"}, "the one-by-one path also counts the refused one", f"{out} {refused}")
    out, refused = run([("p", "boom"), ("q", "1"), ("r", "x")])
    check(out == {"q": "EN1"} and refused == {"r"}, "an error (server down) does not count as refused", f"{out} {refused}")
    out, refused = run([("p", "boom"), ("q", "boom")])
    check(out == {} and refused == set(), "only errors: rejected empty", f"{out} {refused}")
    out, refused = run([(f"i{n}", "x" if n % 5 == 0 else str(n)) for n in range(40)], workers=4, batch=4)
    check(refused == {f"i{n}" for n in range(0, 40, 5)} and len(out) == 32, "several batches in parallel gather the refused",
          f"{len(out)} {sorted(refused)}")
    out, refused = run([("a", "1"), ("b", "x")], stop=lambda: True)
    check(out == {} and refused == set(), "what was never tried is not refused", f"{out} {refused}")
    plain = Backend(log=lambda _m: None).translate_all([FakeItem("a", "x")])
    check(plain == {}, "without passing rejected it still works", str(plain))

    class Half(Translator):
        def _complete(self, prompt):
            if prompt.startswith("Translate from"):
                return "{}"
            return '{"1": "Hello"}'

    refused = set()
    out = Half(url="http://127.0.0.1:11434/api/generate", model="m", log=lambda _m: None).translate_all(
        [FakeItem("a", "こんにちは"), FakeItem("b", "さようなら")], rejected=refused)
    check(out == {"a": "Hello"} and refused == {"b"}, "model answers 1 of 2: the other goes to rejected", f"{out} {refused}")

    class Dead(Translator):
        def _complete(self, prompt):
            raise RuntimeError("connection refused")

    refused = set()
    out = Dead(url="http://127.0.0.1:11434/api/generate", model="m", log=lambda _m: None).translate_all(
        [FakeItem("a", "こんにちは"), FakeItem("b", "さようなら")], rejected=refused)
    check(out == {} and refused == set(), "server that raises an error: rejected empty", f"{out} {refused}")

    print("== 11. _post: 4xx does not repeat, think remembered, server down (N11) ==")
    import io  # noqa: PLC0415
    import urllib.error  # noqa: PLC0415

    def http_error(code):
        return urllib.error.HTTPError("http://x", code, "msg", {}, io.BytesIO(b'{"error": "nope"}'))

    def post_with(effect):
        tr = Translator(url="http://127.0.0.1:11434/api/generate", model="m", log=lambda _m: None)
        with mock.patch.object(ai_mod.urllib.request, "urlopen", side_effect=effect) as opened, \
                mock.patch.object(ai_mod.time, "sleep"):
            try:
                tr._post({"a": 1})
                err = None
            except Exception as exc:  # noqa: BLE001
                err = exc
        return err, opened.call_count

    for code in (400, 401, 404, 422):
        err, calls = post_with(lambda *a, c=code, **k: (_ for _ in ()).throw(http_error(c)))
        check(isinstance(err, RuntimeError) and not isinstance(err, TranslatorUnavailable) and calls == 1,
              f"HTTP {code} does not repeat", f"{err!r} {calls}")
    for code in (408, 429, 500, 503):
        err, calls = post_with(lambda *a, c=code, **k: (_ for _ in ()).throw(http_error(c)))
        check(isinstance(err, RuntimeError) and not isinstance(err, TranslatorUnavailable) and calls == 6,
              f"HTTP {code} repeats (3 rounds x 2 addresses)", f"{err!r} {calls}")
    refused_conn = urllib.error.URLError(ConnectionRefusedError(10061, "refused"))
    err, calls = post_with(lambda *a, **k: (_ for _ in ()).throw(refused_conn))
    check(isinstance(err, TranslatorUnavailable) and calls == 6, "no address accepts a connection: TranslatorUnavailable",
          f"{err!r} {calls}")
    err, calls = post_with(lambda *a, **k: (_ for _ in ()).throw(TimeoutError("slow")))
    check(isinstance(err, RuntimeError) and not isinstance(err, TranslatorUnavailable),
          "timeout (the server accepted the connection) is not 'down'", repr(err))
    state = {"n": 0}

    def half_down(*a, **k):
        state["n"] += 1
        raise (refused_conn if state["n"] % 2 else http_error(500))

    err, calls = post_with(half_down)
    check(isinstance(err, RuntimeError) and not isinstance(err, TranslatorUnavailable),
          "one address answered HTTP 500: the server is there, it is not 'down'", repr(err))

    class _Ok:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"response": "ok"}'

    err, calls = post_with(lambda *a, **k: _Ok())
    check(err is None and calls == 1, "a good response comes back the first time", f"{err!r} {calls}")

    class ThinkMemory(Translator):
        posts: list = []

        def _post(self, payload):
            ThinkMemory.posts.append("think" in payload)
            if "think" in payload:
                raise RuntimeError('HTTP 400: invalid field "think"')
            return {"response": "{}"}

    memory = ThinkMemory(url="http://127.0.0.1:11434/api/generate", model="m", log=lambda _m: None)
    memory._complete("p")
    memory._complete("p")
    check(ThinkMemory.posts == [True, False, False], "the server that refuses 'think' is remembered", str(ThinkMemory.posts))

    class Down(BaseTranslator):
        calls = 0

        def _translate_items(self, items, context):
            Down.calls += 1
            raise TranslatorUnavailable("could not talk to the AI server")

    many_items = [FakeItem(f"i{n}", str(n)) for n in range(40)]
    try:
        Down(batch=4, log=lambda _m: None).translate_all(many_items)
        stopped = False
    except TranslatorUnavailable:
        stopped = True
    check(stopped and Down.calls == 1, "server down: stops at the first batch, without one by one", f"{stopped} {Down.calls}")
    Down.calls = 0
    try:
        Down(batch=4, log=lambda _m: None).translate_all(many_items, workers=4)
        stopped = False
    except TranslatorUnavailable:
        stopped = True
    check(stopped and Down.calls <= 4, "in parallel: the batches that are left are not even tried", f"{stopped} {Down.calls}")

    print("== 13. stuck server: timeout (T4) ==")
    from uetl.translator_base import TranslatorTimeout  # noqa: PLC0415

    tr = Translator(url="http://localhost:11434/api/generate", model="m", log=lambda _m: None)
    with mock.patch.object(ai_mod.urllib.request, "urlopen", side_effect=TimeoutError("timed out")) as opened, \
            mock.patch.object(ai_mod.time, "sleep") as slept:
        try:
            tr._post({"a": 1})
            err = None
        except Exception as exc:  # noqa: BLE001
            err = exc
    check(isinstance(err, TranslatorTimeout), "timeout twice: TranslatorTimeout", repr(err))
    check(opened.call_count == 2, "2 requests at most (without the other address)", str(opened.call_count))
    urls = [call.args[0].full_url for call in opened.call_args_list]
    check(all("localhost" in u for u in urls), "the other address is not tried after a timeout", str(urls))
    check(slept.call_count == 0, "no wait after a timeout", str(slept.call_args_list))

    refused_conn = urllib.error.URLError(ConnectionRefusedError(10061, "refused"))
    with mock.patch.object(ai_mod.urllib.request, "urlopen", side_effect=refused_conn), \
            mock.patch.object(ai_mod.time, "sleep") as slept:
        try:
            tr._post({"a": 1})
        except Exception:  # noqa: BLE001
            pass
    check(slept.call_count == 2, "3 attempts: a wait between them, not after the last", str(slept.call_args_list))

    class Stuck(Translator):
        calls = 0

        def _complete(self, prompt):
            Stuck.calls += 1
            raise TranslatorTimeout("stuck")

    refused = set()
    out = Stuck(url="http://127.0.0.1:11434/api/generate", model="m", batch=4, log=lambda _m: None).translate_all(
        [FakeItem(f"t{n}", f"テキスト{n}") for n in range(4)], rejected=refused)
    check(Stuck.calls == 1 and out == {} and refused == set(),
          "a batch that timed out does not go one by one nor count as a refusal", f"{Stuck.calls} {out} {refused}")

    from uetl import bridge as bridge_mod  # noqa: PLC0415

    live = Translator(url="http://127.0.0.1:1/api/generate", model="m", timeout=600, log=lambda _m: None)
    with tempfile.TemporaryDirectory() as tmp:
        bridge_mod.run(os.path.join(tmp, "t.json"), os.path.join(tmp, "nomod"), translator=live, once=True,
                       log=lambda _m: None)
    check(live.timeout == bridge_mod.LIVE_TIMEOUT, "live, the bridge limits the timeout", str(live.timeout))
    slow = Translator(url="http://127.0.0.1:1/api/generate", model="m", timeout=30, log=lambda _m: None)
    with tempfile.TemporaryDirectory() as tmp:
        bridge_mod.run(os.path.join(tmp, "t.json"), os.path.join(tmp, "nomod"), translator=slow, once=True,
                       log=lambda _m: None)
    check(slow.timeout == 30, "a smaller timeout stays", str(slow.timeout))

    print("== 14. glossary: only the terms that appear in the request (T8) ==")
    systems: list[str] = []

    class GlossaryProbe(Translator):
        def _complete(self, prompt):
            systems.append(self._system())
            return '{"1": "Hello", "2": "Bye"}'

    glossary = {f"用語{n:02d}": f"Term{n}" for n in range(50)}
    probe = GlossaryProbe(url="http://127.0.0.1:11434/api/generate", model="m", glossary=glossary)
    probe.translate_batch([{"id": "a", "source": "用語07を使う", "max_chars": 0},
                           {"id": "b", "source": "用語31 と ほか", "max_chars": 0}])
    lines = [line for line in systems[-1].splitlines() if " => " in line]
    check(lines == ["- 用語07 => Term7", "- 用語31 => Term31"], "2 glossary lines", str(lines))
    probe.translate_batch([{"id": "a", "source": "こんにちは", "max_chars": 0}])
    check("Glossary" not in systems[-1], "request without a term: without the block", systems[-1][-80:])
    check(probe._system().count(" => ") == 50, "outside a request: the whole glossary")

    print()
    if failures:
        print(f"FAILURES ({len(failures)}): " + ", ".join(failures))
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
