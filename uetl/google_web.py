"""Free Google Translate web backend.

The endpoint is the one the translate.google.com page itself calls: no key, no
payment, no contract. It can change or start refusing traffic without notice,
so every request is treated as expensive and disposable.

The request discipline is the one made for exactly this endpoint:

* one request at a time, never concurrently;
* a pause between requests, and a reusable keep-alive connection;
* identical texts in the same run are sent once;
* a text with no character of the source language is not sent at all, so
  "HP", "1234" or a line that is already in the target language costs nothing;
* a hard cap of requests per hour, kept across calls;
* after a few consecutive failures, or a "too many requests" answer, the
  endpoint is left alone for a while (1, 5, 15, 60 minutes) instead of hammered;
* an answer that refuses one text (HTTP 400, say) counts against that text,
  not against the service, so it cannot hold the queue.
"""
from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.parse
from typing import Callable, Iterable

from .defaults import DEFAULT_BATCH
from .messages import msg
from .translator_base import BaseTranslator, TextRefused, TranslatorUnavailable, join_translated

ENDPOINT_HOST = "translate.googleapis.com"
ENDPOINT_PATH = "/translate_a/single"

# Google's own codes: Brazilian Portuguese is plain "pt" there, Norwegian is "no",
# Hebrew is still "iw" and Filipino is "tl". The experimental languages are here too.
GOOGLE_CODES = {
    "en": "en",
    "ja": "ja",
    "ko": "ko",
    "zh-CN": "zh-CN",
    "es": "es",
    "pt-BR": "pt",
    "fr": "fr",
    "de": "de",
    "it": "it",
    "ru": "ru",
    "zh-TW": "zh-TW",
    "pt-PT": "pt-PT",
    "pl": "pl",
    "tr": "tr",
    "th": "th",
    "vi": "vi",
    "id": "id",
    "uk": "uk",
    "nl": "nl",
    "cs": "cs",
    "hu": "hu",
    "ro": "ro",
    "sv": "sv",
    "da": "da",
    "fi": "fi",
    "nb": "no",
    "el": "el",
    "bg": "bg",
    "ar": "ar",
    "he": "iw",
    "hi": "hi",
    "ms": "ms",
    "fil": "tl",
}

# Ranges that prove a text is written in the source language. Text without any
# of them ("HP", "1234", "OK") needs no translation and costs no request.
_SCRIPT_RANGES = {
    "ja": ((0x3040, 0x30FF), (0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xFF66, 0xFF9D)),
    "ko": ((0xAC00, 0xD7A3), (0x1100, 0x11FF), (0x3130, 0x318F)),
    "zh-CN": ((0x4E00, 0x9FFF), (0x3400, 0x4DBF)),
}
_LATIN_RANGES = ((0x0041, 0x024F), (0x0400, 0x04FF))


def _edge_breaks(text: str) -> tuple[str, str]:
    """The line breaks a text starts and ends with (the endpoint's answer loses them)."""
    lead = text[: len(text) - len(text.lstrip("\r\n"))]
    trail = text[len(text.rstrip("\r\n")):]
    return lead, trail


class GoogleWebUnavailable(TranslatorUnavailable):
    """Raised when the free endpoint stops answering; the run gives up."""


class _RequestCapReached(GoogleWebUnavailable):
    """Raised when the request budget of this translator is spent."""


class GoogleHTTPError(RuntimeError):
    """The endpoint answered with a status other than 200."""

    def __init__(self, status: int):
        super().__init__(f"HTTP {status}")
        self.status = status


# A dropped keep-alive connection: one more try on a fresh connection (T3.3).
_DROPPED = (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError,
            ConnectionAbortedError, BrokenPipeError, http.client.CannotSendRequest,
            http.client.ResponseNotReady)

# Where a long text may be cut: after the punctuation that ends a sentence, or at a line break.
_SENTENCE_END = re.compile(r"(?<=[。！？!?．.])|(?=\n)")


class GoogleWebTranslator(BaseTranslator):
    """Translates with the unofficial Google Translate web endpoint."""

    label = "Google"

    #: A text over this many characters is not sent: it is far longer than any
    #: line of game UI or dialogue, and a huge payload is the easiest way to get
    #: rate limited.
    MAX_TEXT_CHARS = 2000
    #: The text of one request, URL-encoded, stays under this: a longer text goes in
    #: pieces cut at the end of a sentence (T3.4). One Japanese character is 9 bytes.
    MAX_QUERY_BYTES = 4000
    MIN_DELAY = 0.2
    #: At most this many requests in REQUEST_WINDOW seconds; then the translator waits
    #: for the window to end. The counters live in the instance: the bridge calls
    #: ``translate_all`` once per small block, so per-call counters never fired (T3.3).
    MAX_REQUESTS = 2000
    REQUEST_WINDOW = 3600.0
    MAX_CONSECUTIVE_FAILURES = 5
    #: How long the endpoint is left alone after it says "too many requests" (429/403)
    #: or fails MAX_CONSECUTIVE_FAILURES times: each new trip waits the next step.
    BREAKER_STEPS = (60.0, 300.0, 900.0, 3600.0)
    IDLE_CLOSE_SECONDS = 50.0

    def __init__(
        self,
        source_lang: str = "ja",
        target_lang: str = "en",
        batch: int = DEFAULT_BATCH,
        dry_run: bool = False,
        log: Callable[[str], None] | None = None,
        fetch: Callable[[str], str] | None = None,
        delay: float | None = None,
        sleep: Callable[[float], None] | None = None,
        split_lines: bool = False,
        clock: Callable[[], float] | None = None,
    ):
        super().__init__(model="Google Translate (web)", batch=batch, split_lines=split_lines,
                         dry_run=dry_run, log=log)
        self.source_lang = source_lang
        self.target_lang = target_lang
        self._fetch = fetch or self._http_fetch
        self.delay = self.MIN_DELAY if delay is None else max(0.0, delay)
        self._sleep = sleep or time.sleep
        self._lock = threading.Lock()
        self._conn: http.client.HTTPSConnection | None = None
        self._last_used = 0.0
        self._cache: dict[str, str] = {}
        self._clock = clock or time.monotonic
        self.requests = 0  # in the current window
        self._window_start = self._clock()
        self.failures = 0
        self._consecutive_failures = 0
        self._blocked_until = 0.0
        self._trips = 0  # how many times the breaker opened in a row (the step it waits)
        self.stopped_reason = ""

    # ------------------------------------------------------------- helpers
    @property
    def source_code(self) -> str:
        return GOOGLE_CODES.get(self.source_lang, self.source_lang.split("-")[0])

    @property
    def target_code(self) -> str:
        return GOOGLE_CODES.get(self.target_lang, self.target_lang.split("-")[0])

    def _ranges(self) -> tuple[tuple[int, int], ...]:
        if self.source_lang in _SCRIPT_RANGES:
            return _SCRIPT_RANGES[self.source_lang]
        return _LATIN_RANGES

    def needs_translation(self, text: str) -> bool:
        """False for text that has nothing in the source script to translate."""
        if not text.strip():
            return False
        ranges = self._ranges()
        return any(any(low <= ord(char) <= high for low, high in ranges) for char in text)

    # ---------------------------------------------------------------- HTTP
    def _connection(self) -> http.client.HTTPSConnection:
        if self._conn is None:
            self._conn = http.client.HTTPSConnection(ENDPOINT_HOST, timeout=15)
        return self._conn

    def _close_connection(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001 - closing must never raise
                pass
            self._conn = None

    def _http_fetch(self, text: str) -> str:
        query = urllib.parse.urlencode(
            {
                "client": "gtx",
                "sl": self.source_code,
                "tl": self.target_code,
                "dt": "t",
                "q": text,
            }
        )
        path = f"{ENDPOINT_PATH}?{query}"
        headers = {
            "User-Agent": "Mozilla/5.0 (compatible; uetl/1.0)",
            "Accept": "application/json,text/plain,*/*",
        }
        with self._lock:
            if time.time() - self._last_used > self.IDLE_CLOSE_SECONDS:
                self._close_connection()
            for attempt in (1, 2):
                conn = self._connection()
                try:
                    conn.request("GET", path, headers=headers)
                    response = conn.getresponse()
                    body = response.read().decode("utf-8", "replace")
                    if response.status != 200:
                        raise GoogleHTTPError(response.status)
                    break
                except _DROPPED:
                    # The server closed the keep-alive connection while it sat idle: one more
                    # try on a fresh one before it counts as a failure.
                    self._close_connection()
                    if attempt == 2:
                        raise
                except Exception:
                    self._close_connection()
                    raise
                finally:
                    self._last_used = time.time()
        return body

    @staticmethod
    def parse(payload: str) -> str:
        """Pull the translated text out of the nested array the endpoint returns."""
        try:
            data = json.loads(payload)
        except ValueError:
            return ""
        if not isinstance(data, list) or not data or not isinstance(data[0], list):
            return ""
        parts = []
        for segment in data[0]:
            if isinstance(segment, list) and segment and isinstance(segment[0], str):
                parts.append(segment[0])
        return "".join(parts).strip()

    # ----------------------------------------------------------- translate
    def _open_breaker(self, reason: str, seconds: float | None = None) -> None:
        """Leave the endpoint alone for a while; every call until then fails without a request."""
        if seconds is None:
            seconds = self.BREAKER_STEPS[min(self._trips, len(self.BREAKER_STEPS) - 1)]
            self._trips += 1
        self._blocked_until = self._clock() + seconds
        self.stopped_reason = f"{reason}; waiting {int(seconds)} s before asking Google again"

    def _check_open(self) -> None:
        """Raise when the breaker is open or the request budget of this window is spent."""
        now = self._clock()
        if now - self._window_start >= self.REQUEST_WINDOW:
            self._window_start, self.requests = now, 0
        if now < self._blocked_until:
            raise GoogleWebUnavailable(self.stopped_reason or "Google is resting")
        if self.requests >= self.MAX_REQUESTS:
            self._open_breaker(f"request limit reached ({self.MAX_REQUESTS} per hour)",
                               self._window_start + self.REQUEST_WINDOW - now)
            raise _RequestCapReached(self.stopped_reason)

    def _request(self, text: str) -> str:
        self._check_open()
        if self.requests and self.delay:
            self._sleep(self.delay)
        self.requests += 1
        try:
            payload = self._fetch(text)
        except GoogleHTTPError as exc:
            if exc.status in (403, 429):
                self._open_breaker(f"Google answered {exc}")  # too many requests: rest, then try again
                raise GoogleWebUnavailable(self.stopped_reason) from exc
            if 400 <= exc.status < 500 and exc.status != 408:
                raise TextRefused(f"Google refused this text ({exc})") from exc
            raise  # 5xx, 408: the service, not the text
        translated = self.parse(payload)
        if not translated:
            raise RuntimeError("empty answer")
        self._trips = 0  # a good answer: the next trip starts at the first step again
        return translated

    def _pieces(self, text: str) -> list[str]:
        """*text* cut at the end of sentences into pieces that fit in one request (T3.4)."""
        def size(piece: str) -> int:
            return len(urllib.parse.quote(piece, safe=""))

        if size(text) <= self.MAX_QUERY_BYTES:
            return [text]
        out: list[str] = []
        current = ""
        for sentence in (s for s in _SENTENCE_END.split(text) if s):
            while size(sentence) > self.MAX_QUERY_BYTES:  # one sentence too long by itself: cut by length
                cut = len(sentence) // 2
                while cut > 1 and size(sentence[:cut]) > self.MAX_QUERY_BYTES:
                    cut //= 2
                if current:
                    out.append(current)
                    current = ""
                out.append(sentence[:cut])
                sentence = sentence[cut:]
            if current and size(current + sentence) > self.MAX_QUERY_BYTES:
                out.append(current)
                current = ""
            current += sentence
        if current:
            out.append(current)
        return out

    def _request_text(self, source: str) -> str:
        parts = []
        for piece in self._pieces(source):
            if not piece.strip():
                parts.append(piece)
                continue
            lead, trail = _edge_breaks(piece)
            parts.append(lead + self._request(piece) + trail)  # parse() stripped the breaks
        return join_translated(parts)

    def _translate_items(self, items: list[dict], context: str = "") -> dict[str, str]:
        """items: [{"id", "source"}] -> {id: translation}. ``context`` is ignored."""
        out: dict[str, str] = {}
        for item in items:
            source = item.get("source") or ""
            if not source.strip():
                continue
            if source in self._cache:
                out[item["id"]] = self._cache[source]
                continue
            if not self.needs_translation(source):
                # No letter of the source language ("HP", "1234", a line already in the
                # target language): there is nothing to translate, so the text itself is
                # the translation. It costs no request and never counts as a refusal.
                out[item["id"]] = source
                self._cache[source] = source
                continue
            if len(source) > self.MAX_TEXT_CHARS:
                self.log(msg("log_google_skip_long", size=len(source), limit=self.MAX_TEXT_CHARS))
                continue
            if self.dry_run:
                out[item["id"]] = "EN:" + source
                continue
            translated = self._request_text(source)
            self._cache[source] = translated
            out[item["id"]] = translated
        return out

    def translate_all(
        self,
        entries: Iterable,
        on_progress=None,
        ignore_limit: bool = False,
        context: str = "",
        workers: int = 1,
        should_stop=None,
        rejected: set | None = None,
    ) -> dict[str, str]:
        """Translate every entry, reporting progress and giving up on trouble.

        One request at a time, whatever ``workers`` says; ``context`` and
        ``ignore_limit`` do not apply to this endpoint. ``should_stop()`` is
        checked before each line. ``rejected`` receives the id of every line that
        got no translation and no error (one over ``MAX_TEXT_CHARS``, for
        example); a failed request is not a rejection.
        """
        items = [{"id": e.id, "source": e.source} for e in entries]
        total = len(items)
        out: dict[str, str] = {}
        if not total:
            return out
        # The counters and the breaker are not reset here: they span every call (T3.3).
        start_requests = self.requests
        self.failures = 0
        distinct = len({item["source"] for item in items})
        self.log(msg("log_google_start", count=total, distinct=distinct))
        try:
            for index, item in enumerate(items, start=1):
                if should_stop and should_stop():
                    break
                try:
                    got = self.translate_batch([item])
                    out.update(got)
                    if rejected is not None and not got.get(item["id"]):
                        rejected.add(item["id"])
                    self._consecutive_failures = 0
                except GoogleWebUnavailable:
                    raise
                except TextRefused as exc:
                    # The service answered: this text is the problem. It counts as a refusal
                    # (three of them and it is "failed") and the queue goes on (T3.1).
                    self.log(msg("log_google_error", error=exc))
                    self._consecutive_failures = 0
                    if rejected is not None:
                        rejected.add(item["id"])
                except Exception as exc:  # noqa: BLE001
                    self.failures += 1
                    self._consecutive_failures += 1
                    self.log(msg("log_google_line_failed", error=exc, count=self._consecutive_failures,
                                 limit=self.MAX_CONSECUTIVE_FAILURES))
                    if self._consecutive_failures >= self.MAX_CONSECUTIVE_FAILURES:
                        self._consecutive_failures = 0
                        self._open_breaker(f"{self.MAX_CONSECUTIVE_FAILURES} failures in a row")
                        raise GoogleWebUnavailable(self.stopped_reason) from exc
                if on_progress:
                    on_progress(len(out), total)
                if index % 25 == 0:
                    self.log(msg("log_google_progress", done=len(out), count=total, requests=self.requests))
        except GoogleWebUnavailable as exc:
            # C4: giving up is said to the caller (the CLI exits with an error), with what was
            # already translated in ``partial`` so nothing done is lost.
            self.log(msg("log_google_stopped", error=exc))
            self._log_finished(start_requests)
            exc.partial = out
            raise
        # The connection stays open for the next call (the bridge asks once per block):
        # it closes by itself after IDLE_CLOSE_SECONDS without use, and in close().
        self._log_finished(start_requests)
        return out

    def _log_finished(self, start_requests: int) -> None:
        sent = self.requests - start_requests if self.requests >= start_requests else self.requests
        if sent:
            self.log(msg("log_google_done", requests=sent, failures=self.failures))

    def close(self) -> None:
        self._close_connection()
