"""CTranslate2 backend for pinned Opus-MT language-pair models."""
from __future__ import annotations

import json
import os
import re
from functools import lru_cache
from typing import Any

from . import opus_model
from .defaults import DEFAULT_BATCH
from .languages import language_name
from .messages import msg
from .translator_base import BaseTranslator, join_translated, split_sentences

MAX_DECODING_LENGTH = 256
# A text longer than this many source tokens goes sentence by sentence (T9).
SPLIT_TOKENS = MAX_DECODING_LENGTH // 2

_LANG_CODE = re.compile(r">>.+?<<")
_SPECIAL = ("</s>", "<unk>", "<pad>")


class SentencePieceTokenizer:
    """What transformers' MarianTokenizer does for these models, without transformers.

    source.spm splits the text into pieces, pieces missing from vocab.json
    become <unk>, and </s> closes the sentence; target.spm joins the output
    pieces back.  A leading ">>xx<<" target-language code stays one token.
    Tested against MarianTokenizer on 200 game lines: identical tokens and
    translations.  Dropping transformers saves ~90 MB in UETranslator.exe.
    """

    def __init__(self, model_path: str):
        import sentencepiece as spm

        self.source = spm.SentencePieceProcessor(model_file=os.path.join(model_path, "source.spm"))
        self.target = spm.SentencePieceProcessor(model_file=os.path.join(model_path, "target.spm"))
        with open(os.path.join(model_path, "vocab.json"), encoding="utf-8") as fh:
            self.vocab = set(json.load(fh))

    def encode(self, text: str) -> list[str]:
        match = _LANG_CODE.match(text)
        # A code the model does not know becomes <unk>, as in MarianTokenizer.
        code = [match.group(0) if match.group(0) in self.vocab else "<unk>"] if match else []
        if match:
            text = text[match.end():]
        pieces = self.source.encode(text, out_type=str)
        return code + [piece if piece in self.vocab else "<unk>" for piece in pieces] + ["</s>"]

    def decode(self, tokens: list[str]) -> str:
        pieces = [token for token in tokens if token not in _SPECIAL and not _LANG_CODE.fullmatch(token)]
        return self.target.decode_pieces(pieces).strip()


@lru_cache(maxsize=1)
def _load_model(model_path: str, source_lang: str, target_lang: str):
    if not opus_model.is_model_installed(model_path, source_lang, target_lang):
        raise RuntimeError("The selected Opus-MT model is not installed. Download it from the AI tab first.")

    try:
        import ctranslate2
        import sentencepiece  # noqa: F401 - checked here for a clear error
    except ImportError as exc:
        raise RuntimeError(
            "The offline backend requires CTranslate2 and SentencePiece. "
            "Install requirements-opus.txt or use the bundled UETranslator.exe."
        ) from exc

    tokenizer = SentencePieceTokenizer(model_path)
    translator = ctranslate2.Translator(
        model_path,
        device="cpu",
        compute_type="int8",
        inter_threads=1,
        intra_threads=max(1, min(4, os.cpu_count() or 1)),
    )
    return translator, tokenizer


class OpusMTTranslator(BaseTranslator):
    """CPU/INT8 translator: one Opus-MT model per language pair, no server involved."""

    label = "Opus-MT"
    #: T2.3: SentencePiece turns "<", "{" and "%" into pieces the model has rarely seen and
    #: the markup comes back garbled: the text between the markers goes, not the whole.
    #: (Google keeps simple markup most of the time: it gets the whole text first.)
    markers_whole_first = False

    def __init__(
        self,
        model_path: str | None = None,
        batch: int = DEFAULT_BATCH,
        target_lang: str = "English",
        dry_run: bool = False,
        log=None,
        source_lang: str = "ja",
        split_lines: bool = False,
    ):
        spec = opus_model.get_model_spec(source_lang, target_lang)

        super().__init__(model=spec.model_id, batch=batch, split_lines=split_lines,
                         dry_run=dry_run, log=log)
        self.backend = "ctranslate2"
        self.source_lang = language_name(spec.source_lang)
        self.target_lang = language_name(spec.target_lang)
        self.source_lang_code = spec.source_lang
        self.target_lang_code = spec.target_lang
        self.model_path = os.path.abspath(
            model_path or opus_model.model_dir(spec.source_lang, spec.target_lang)
        )
        self._ct2: Any = None
        self._tokenizer: Any = None
        if not dry_run:
            self._ct2, self._tokenizer = _load_model(
                self.model_path, self.source_lang_code, self.target_lang_code
            )

    def _translate_items(self, items: list[dict], context: str = "") -> dict[str, str]:
        """Translate a batch of source-language lines into the selected target language.

        ``context`` is ignored: these models translate one line at a time.
        """
        if not items:
            return {}
        if self.dry_run:
            return {item["id"]: self._fake(item) for item in items}

        if self._ct2 is None or self._tokenizer is None:
            raise RuntimeError("The Opus-MT model is not loaded.")

        # T9: a long text goes sentence by sentence (the model was trained on sentences, and
        # its answer stops at MAX_DECODING_LENGTH tokens); the pieces are put back together.
        segments: list[list] = []  # tokens of each piece sent
        plans: list[tuple[dict, list]] = []  # item -> ("keep", text) | ("seg", index, lead, trail)
        for item in items:
            source = item["source"]
            tokens = self._tokenizer.encode(source)
            if len(tokens) <= SPLIT_TOKENS:
                plans.append((item, [("seg", len(segments), "", "")]))
                segments.append(tokens)
                continue
            plan: list = []
            for piece in split_sentences(source):
                core = piece.strip()
                if not core:
                    plan.append(("keep", piece))
                    continue
                lead = piece[: len(piece) - len(piece.lstrip())]
                trail = piece[len(piece.rstrip()):]
                plan.append(("seg", len(segments), lead, trail))
                segments.append(self._tokenizer.encode(core))
            plans.append((item, plan))

        results = self._ct2.translate_batch(
            segments,
            beam_size=4,
            max_decoding_length=MAX_DECODING_LENGTH,
        )
        if len(results) != len(segments):
            raise RuntimeError(
                f"CTranslate2 returned {len(results)} results for a batch of {len(segments)}"
            )
        texts: list[str | None] = []
        for result in results:
            if not result.hypotheses or len(result.hypotheses[0]) >= MAX_DECODING_LENGTH:
                texts.append(None)  # no answer, or one cut at the limit: not a translation
            else:
                texts.append(self._tokenizer.decode(result.hypotheses[0]))

        translated: dict[str, str] = {}
        for item, plan in plans:
            parts: list[str] = []
            for step in plan:
                if step[0] == "keep":
                    parts.append(step[1])
                    continue
                text = texts[step[1]]
                if not text:
                    self.log(msg("log_opus_answer_cut", id=item["id"], tokens=MAX_DECODING_LENGTH))
                    parts = []
                    break
                parts.append(step[2] + text.strip() + step[3])
            if parts:
                translated[item["id"]] = join_translated(parts)
        return translated
