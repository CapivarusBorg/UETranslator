"""Translation backends: Ollama native API and OpenAI-compatible servers.

Local models are much better at returning a single JSON object than at
returning an array, so a batch is requested as ``{"<id>": "<translation>", ...}``
and every reply is validated / remapped defensively.
"""
from __future__ import annotations

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .defaults import (
    DEFAULT_BATCH,
    DEFAULT_KEEP_ALIVE,
    DEFAULT_NUM_CTX,
    DEFAULT_NUM_PREDICT,
    DEFAULT_TEMPERATURE,
    DEFAULT_TIMEOUT,
    DEFAULT_URL,
)
from .languages import language_name, normalize_language_code
from .messages import msg
from .store import normalize
from .translator_base import BaseTranslator, TranslatorTimeout, TranslatorUnavailable

BASE_RULES = """You are a professional {source_lang}-to-{lang} translator working on a video game.
Rules:
- Translate each {source_lang} line into natural {lang}, keeping tone and character voice.
- Keep honorifics and onomatopoeia that matter for the scene when relevant.
- Keep existing line breaks (\\n) and placeholders such as {0}, %s, <tag>.
- If a line has a character limit, the translation MUST fit it (prefer compact wording).
- Never add notes, thoughts or explanations. Reply with JSON only."""

_JSON_HINT = (
    'Reply ONLY with a JSON object mapping each id to its {lang} text, for example '
    '{"1": "Start Game", "2": "Volume"}'
)


def _has_foreign_letters(text: str) -> bool:
    """Letters outside the Latin alphabets (kana, kanji, hangul, cyrillic...)."""
    return any(ch.isalpha() and ord(ch) > 0x2FF for ch in text)


def _strip_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    return text


# What the start of a JSON leftover looks like: {"..., {}, ["..., [{..., []. A real
# translation may begin with a placeholder ({0}) or a tag ([Name]), so a bare
# "{" or "[" is not enough to throw it away.
_JSON_JUNK = re.compile(r'^\s*(\{\s*("|\})|\[\s*("|\{|\]))')


def _valid_translation(text: str, source: str) -> bool:
    """False for an answer that is not a translation and must never be stored.

    Models answer ``{}``, an empty string, a JSON wrapper with nothing inside
    (or cut in the middle) or the original text unchanged when they could not
    translate a line. Stored as it is, that text would be shown in the game.
    """
    text = (text or "").strip()
    if not text.strip("\"'").strip():
        return False
    if _JSON_JUNK.match(text):
        return False
    return not (text == source.strip() and _has_foreign_letters(text))  # an echo


def normalize_url(url: str) -> str:
    """Complete a partial server URL with the endpoint it should talk to.

    Accepts ``http://host:11434``, ``http://host:11434/api/generate`` and
    ``http://host:1234/v1``. A URL without an explicit endpoint is treated as
    Ollama native, which is the default backend of this tool - posting to a
    bare origin answers ``405 method not allowed``.
    """
    url = (url or "").strip().rstrip("/")
    if not url:
        return DEFAULT_URL
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    low = url.lower()
    if low.endswith("/api/chat"):
        # The request this tool sends is the "generate" one; /api/chat wants another body.
        return url[: -len("/api/chat")] + "/api/generate"
    if "/api/" in low or low.endswith("/chat/completions"):
        return url
    if low.endswith("/v1"):
        return url + "/chat/completions"
    return url + "/api/generate"


# The terminator is a lookahead: a match must not eat the slash that starts the next
# segment, or two adjacent ones (/api/api, /v1/api) would count as a single match.
_ENDPOINT_SEGMENT = re.compile(r"/(?:api|v1)(?=/|$)", re.IGNORECASE)


def ollama_base(url: str) -> str:
    """Server address the Ollama admin endpoints hang off.

    ``/api/tags``, ``/api/version``, ``/api/ps``, ``/api/pull``, ``/api/blobs``
    and ``/api/create`` are all relative to it: always with a scheme, no
    trailing slash, no ``/api/...`` or ``/v1/...`` tail. A path prefix (Ollama
    behind a reverse proxy) is kept, like ``normalize_url`` keeps it. It builds on
    ``normalize_url`` so the translator and the admin calls agree on the server.
    """
    url = (url or "").strip()
    scheme = re.match(r"https?://", url, re.IGNORECASE)
    if scheme:  # normalize_url only knows a lowercase scheme
        url = scheme.group(0).lower() + url[scheme.end():]
    parts = urllib.parse.urlsplit(normalize_url(url))
    path = parts.path
    # After normalize_url the endpoint is the tail of the path, so the LAST
    # api/v1 segment starts it; an earlier one belongs to a proxy prefix.
    found = list(_ENDPOINT_SEGMENT.finditer(path))
    if found:
        path = path[: found[-1].start()]
    return f"{parts.scheme}://{parts.netloc}{path}".rstrip("/")


def _extract_json(text: str):
    """Return the first complete JSON value found in `text` (object or array)."""
    text = _strip_fences(text)
    best = None
    best_pos = None
    for opener in "{[":
        pos = text.find(opener)
        if pos >= 0 and (best_pos is None or pos < best_pos):
            best_pos = pos
    if best_pos is None:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(best_pos, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[best_pos : i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def _english_of(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        for key in ("en", "english", "translation", "target", "text", "value"):
            v = value.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return ""


_NOISE_KEYS = {"thought", "thoughts", "notes", "note", "explanation", "reasoning", "comment", "comments"}


def _flatten(value) -> dict[str, str]:
    """Normalise any plausible model reply into {key: english}."""
    out: dict[str, str] = {}
    if value is None:
        return out
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                key = item.get("id") or item.get("key")
                if key is None:
                    continue
                en = _english_of(item)
                if en:
                    out[str(key).strip()] = en
        return out
    if isinstance(value, dict):
        for wrapper in ("translations", "items", "results", "data", "output"):
            inner = value.get(wrapper)
            if isinstance(inner, (dict, list)):
                return _flatten(inner)
        if "id" in value and _english_of(value):
            out[str(value["id"]).strip()] = _english_of(value)
            return out
        for key, item in value.items():
            if str(key).strip().lower() in _NOISE_KEYS:
                continue
            if isinstance(item, str) and item.strip()[:1] in "{[":
                nested = _extract_json(item)
                if nested is not None:
                    sub = _flatten(nested)
                    if sub:
                        out.update(sub)
                        continue
            en = _english_of(item)
            if en:
                out[str(key).strip()] = en
    return out


def _remap(flat: dict[str, str], items: list[dict]) -> dict[str, str]:
    ids = [it["id"] for it in items]
    sources = {it["source"]: it["id"] for it in items}
    out: dict[str, str] = {}
    for key, en in flat.items():
        if key in ids:
            out[key] = en
        elif key in sources:
            out[sources[key]] = en
    if len(out) == len(items):
        return out
    # models often invent ids ("1", "2"...) or drop them: fall back to order
    leftovers = [it for it in items if it["id"] not in out]
    unused = [en for key, en in flat.items() if key not in ids and key not in sources]
    if leftovers and len(unused) == len(leftovers):
        for it, en in zip(leftovers, unused):
            out[it["id"]] = en
    return out


class Translator(BaseTranslator):
    """Talks to a local LLM. The `url` decides the protocol."""

    supports_context = True
    supports_limits = True
    supports_style = True
    supports_glossary = True

    def __init__(
        self,
        url: str,
        model: str,
        timeout: float = DEFAULT_TIMEOUT,
        temperature: float = DEFAULT_TEMPERATURE,
        glossary: dict[str, str] | None = None,
        style: str = "",
        dry_run: bool = False,
        batch: int = DEFAULT_BATCH,
        num_ctx: int = DEFAULT_NUM_CTX,
        num_predict: int = DEFAULT_NUM_PREDICT,
        keep_alive: str = DEFAULT_KEEP_ALIVE,
        target_lang: str = "English",
        log=None,
        source_lang: str = "Japanese",
        split_lines: bool = False,
    ):
        # split_lines is for models that drop the line breaks (the E2B).
        super().__init__(model=model, batch=batch, split_lines=split_lines, dry_run=dry_run, log=log)
        self.url = normalize_url(url)
        self.timeout = timeout
        self.temperature = temperature
        self.glossary = glossary or {}
        self.style = style
        self.num_ctx = num_ctx
        self.num_predict = num_predict
        self.keep_alive = keep_alive
        self.target_lang = target_lang or "English"
        self.source_lang = source_lang or "Japanese"
        self.ollama = "/api/" in self.url or self.url.endswith("/api/generate")
        self.uses_ollama = self.ollama
        self.label = "Ollama" if self.ollama else "OpenAI-compatible"
        # Live mode (the bridge while the game runs): the last lines already
        # translated go along as context, so the dialogue stays coherent.
        self._no_think = False  # set once the server has refused the "think" field
        self.history_size = 0
        self.history: list[tuple[str, str]] = []
        self._history_lock = threading.Lock()
        # The texts of the request being built in this thread: the glossary sent with it has
        # only the terms that appear in them (T8). None: no request (the whole glossary).
        self._request_texts = threading.local()

    # ------------------------------------------------------------- helpers
    def _glossary_lines(self) -> list[str]:
        texts = getattr(self._request_texts, "texts", None)
        if texts is None:
            return [f"- {k} => {v}" for k, v in self.glossary.items()]
        haystack = "\n".join(normalize(text).casefold() for text in texts)
        return [f"- {k} => {v}" for k, v in self.glossary.items()
                if normalize(k) and normalize(k).casefold() in haystack]

    def _system(self) -> str:
        rules = BASE_RULES.replace("{source_lang}", self.source_lang)
        parts = [rules.replace("{lang}", self.target_lang)]
        if self.style:
            parts.append(f"Style guide: {self.style}")
        terms = self._glossary_lines() if self.glossary else []
        if terms:
            parts.append("Glossary (use these renderings):\n" + "\n".join(terms))
        return "\n\n".join(parts)

    def _complete_for(self, prompt: str, texts: list[str]) -> str:
        """``_complete`` with the glossary cut to the terms in *texts*."""
        self._request_texts.texts = texts
        try:
            return self._complete(prompt)
        finally:
            self._request_texts.texts = None

    def _endpoints(self) -> list[str]:
        """localhost often resolves to ::1 while the server listens on IPv4 only."""
        urls = [self.url]
        if "://localhost:" in self.url:
            urls.append(self.url.replace("://localhost:", "://127.0.0.1:"))
        elif "://127.0.0.1:" in self.url:
            urls.append(self.url.replace("://127.0.0.1:", "://localhost:"))
        return urls

    def _post(self, payload: dict) -> dict:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_err: Exception | None = None
        answered = False  # some address answered, even with an error: the server is there
        timeouts = 0  # a request that waited the whole timeout (T4)
        attempts = 3
        for attempt in range(attempts):
            timed_out = False
            for url in self._endpoints():
                req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                        return json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as exc:
                    answered = True
                    detail = ""
                    try:
                        detail = exc.read().decode("utf-8", "replace").strip()[:400]
                    except Exception:  # noqa: BLE001
                        pass
                    last_err = RuntimeError(f"HTTP {exc.code}: {detail or exc.reason}")
                    if 400 <= exc.code < 500 and exc.code not in (408, 429):
                        # The request itself is wrong (model not found, bad field...):
                        # asking again would get the same answer.
                        self.log(msg("log_ai_failed", error=last_err))
                        raise last_err from None
                except TimeoutError as exc:
                    # The server accepted the connection and is busy (or stuck): the other address
                    # reaches the same server, and a third wait of the whole timeout helps nobody.
                    answered = True
                    last_err = exc
                    timed_out = True
                    timeouts += 1
                    break
                except json.JSONDecodeError as exc:
                    answered = True  # it accepted the connection, it just answered badly
                    last_err = exc
                except (urllib.error.URLError, ConnectionError) as exc:
                    last_err = exc
            if timed_out and timeouts >= 2:
                self.log(msg("log_ai_timeout_twice", error=last_err, seconds=f"{self.timeout:g}"))
                raise TranslatorTimeout(f"the AI server did not answer in {self.timeout:g} s") from last_err
            line = msg("log_ai_failed_attempt", error=last_err, attempt=attempt + 1, attempts=attempts)
            if last_err is not None:
                text = str(last_err).lower()
                if any(k in text for k in ("memory", "vram", "out of", "cuda", "allocate")):
                    line = msg("log_ai_failed_attempt_vram", error=last_err, attempt=attempt + 1, attempts=attempts)
                elif "context" in text or "too long" in text:
                    line = msg("log_ai_failed_attempt_context", error=last_err, attempt=attempt + 1, attempts=attempts)
            self.log(line)
            if attempt + 1 < attempts and not timed_out:  # no wait after the last try, nor after a long one
                time.sleep(1.5 * (attempt + 1))
        if not answered:
            raise TranslatorUnavailable(f"could not talk to the AI server: {last_err}")
        raise RuntimeError(f"could not talk to the AI server: {last_err}")

    def _complete(self, prompt: str) -> str:
        if self.ollama:
            body = {
                "model": self.model,
                "prompt": prompt,
                "system": self._system(),
                "stream": False,
                "format": "json",
                "keep_alive": self.keep_alive,
                # Thinking models (gemma4, qwen3, igorls heretic) spend the whole
                # num_predict reasoning and return an empty response; translation
                # does not need it, and without it they are ~20x faster.
                "think": False,
                "options": {
                    "temperature": self.temperature,
                    "num_predict": self.num_predict,
                    "num_ctx": self.num_ctx,
                },
            }
            if self._no_think:
                body.pop("think")
            try:
                out = self._post(body)
            except RuntimeError as exc:
                if self._no_think or "think" not in str(exc).lower():
                    raise
                self._no_think = True  # server/model that rejects the field: do not ask again
                body.pop("think")
                out = self._post(body)
            return out.get("response", "")
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": self._system()},
                {"role": "user", "content": prompt},
            ],
            "temperature": self.temperature,
        }
        out = self._post(body)
        try:
            return out["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return ""

    # ---------------------------------------------------------- public API
    def translate_batch(self, items: list[dict], context: str = "") -> dict[str, str]:
        """items: [{"id", "source", "max_chars"}] -> {id: translation}

        ``context`` tells the model where the lines come from (e.g. "labels of
        one status screen"); short labels are ambiguous without it.
        """
        result = super().translate_batch(items, context)
        if self.history_size and not self.dry_run:
            self._remember(items, result)
        return result

    def _translate_items(self, items: list[dict], context: str) -> dict[str, str]:
        if self.dry_run:
            return {it["id"]: self._fake(it) for it in items}
        # Short ids ("1", "2"...) and the text as a plain string: the 12-character
        # ids cost almost half of the reply tokens, and the {"source": ...} wrapper
        # made small models echo the request back.
        keys = [str(n + 1) for n in range(len(items))]
        payload = {
            key: ({"source": it["source"], "max": it["max_chars"]} if it.get("max_chars") else it["source"])
            for key, it in zip(keys, items)
        }
        limits = any(it.get("max_chars") for it in items)
        history = self._history_block() if self.history_size else ""
        prompt = (
            (f"Context: {context}\n" if context else "")
            + history
            + f"{_JSON_HINT.replace('{lang}', self.target_lang)}\n"
            + f"Each value is text in {self.source_lang}"
            + ("; an object value has the text in 'source' and its character limit in 'max'" if limits else "")
            + ".\n"
            + json.dumps(payload, ensure_ascii=False, indent=1)
        )
        short_items = [{"id": key, "source": it["source"]} for key, it in zip(keys, items)]
        got = _remap(_flatten(_extract_json(self._complete_for(prompt, [it["source"] for it in items]))), short_items)
        result: dict[str, str] = {}
        for key, it in zip(keys, items):
            text = got.get(key)
            if text and _valid_translation(text, it["source"]):
                result[it["id"]] = text
        missing = [it for it in items if it["id"] not in result]
        for it in missing:
            one = self._translate_single(it)
            if one:
                result[it["id"]] = one
        return result

    def _history_block(self) -> str:
        with self._history_lock:
            pairs = list(self.history)
        if not pairs:
            return ""
        lines = "\n".join(
            f"- {json.dumps(src, ensure_ascii=False)} => {json.dumps(dst, ensure_ascii=False)}" for src, dst in pairs
        )
        return (
            "Previous lines of this scene, already translated (context only, do NOT translate "
            f"or repeat them):\n{lines}\n\nTranslate only the new lines below.\n"
        )

    def _remember(self, items: list[dict], result: dict[str, str]) -> None:
        with self._history_lock:
            for it in items:
                text = result.get(it["id"])
                if text:
                    self.history.append((it["source"], text))
            del self.history[: max(0, len(self.history) - self.history_size)]

    def _translate_single(self, item: dict) -> str:
        limit = item.get("max_chars") or 0
        prompt = f"Translate from {self.source_lang} to {self.target_lang}: {item['source']}\n"
        if limit:
            prompt += f"The translation must be at most {limit} characters.\n"
        prompt += 'Reply as {"translation": "<translation>"}'
        raw = self._complete_for(prompt, [item["source"]])
        parsed = _extract_json(raw)
        if parsed is not None:
            text = _english_of(parsed)
        else:
            # the raw text is only trusted when the reply has no JSON at all
            text = _strip_fences(raw).strip().strip('"').strip()
        if not _valid_translation(text, item["source"]):
            return ""
        if len(text.splitlines()) > item["source"].count("\n") + 2:
            text = " ".join(text.splitlines()).strip()
        return text

    def suggest_style(self, lines: list[str]) -> str:
        """Write a short style guide from a sample of the game text already collected."""
        sample = "\n".join(f"- {line}" for line in lines)
        prompt = (
            f"Below are lines in {self.source_lang}, collected from a video game.\n"
            f"Write a SHORT style guide (2 to 4 sentences, at most 400 characters) that another "
            f"translator must follow to translate this game into {self.target_lang}: the setting/genre, "
            "the register (formal/informal), and the voice of the main characters you can infer. "
            "Be concrete and practical, no examples.\n"
            'Reply as {"style": "<the style guide>"}\n'
            f"Lines:\n{sample}"
        )
        raw = self._complete(prompt)
        parsed = _extract_json(raw)
        if isinstance(parsed, dict):
            for key in ("style", "Style", "guide", "text", "en"):
                value = parsed.get(key)
                if isinstance(value, str) and value.strip():
                    return " ".join(value.split())
        return " ".join(_strip_fences(raw).strip().strip('"').split())

def create_translator(backend: str = "ollama", model_path: str | None = None, **kwargs) -> BaseTranslator:
    """Create the configured translation backend without importing optional runtimes eagerly."""
    source_code = normalize_language_code(kwargs.get("source_lang"), "ja")
    target_code = normalize_language_code(kwargs.get("target_lang"), "en")
    if backend == "opus_mt":
        from .opus_mt import OpusMTTranslator

        return OpusMTTranslator(
            model_path=model_path,
            batch=kwargs.get("batch", DEFAULT_BATCH),
            source_lang=source_code,
            target_lang=target_code,
            dry_run=kwargs.get("dry_run", False),
            log=kwargs.get("log"),
            split_lines=kwargs.get("split_lines", False),
        )
    if backend == "google":
        from .google_web import GoogleWebTranslator

        return GoogleWebTranslator(
            source_lang=source_code,
            target_lang=target_code,
            batch=kwargs.get("batch", DEFAULT_BATCH),
            dry_run=kwargs.get("dry_run", False),
            log=kwargs.get("log"),
            split_lines=kwargs.get("split_lines", False),
        )
    if backend != "ollama":
        raise ValueError(f"unknown translation backend: {backend}")
    translator_kwargs = dict(kwargs)
    translator_kwargs["source_lang"] = language_name(source_code)
    translator_kwargs["target_lang"] = language_name(target_code)
    return Translator(**translator_kwargs)
