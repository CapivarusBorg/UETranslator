"""Focused tests for the optional Opus-MT backend and verified downloads."""
from __future__ import annotations

import hashlib
import io
import os
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import opus_model
from uetl.ai import Translator, create_translator
from uetl.opus_mt import OpusMTTranslator
from uetl.translator_base import BaseTranslator


class FakeTokenizer:
    def encode(self, text):
        return [f"source-{len(text)}"]

    def decode(self, tokens):
        return " ".join(tokens)


class FakeCTranslate2:
    def translate_batch(self, sources, **_kwargs):
        return [
            SimpleNamespace(hypotheses=[[f"translated-{tokens[0]}"]])
            for tokens in sources
        ]


class OpusBackendTests(unittest.TestCase):
    def test_batch_uses_shared_translator_contract(self):
        with patch(
            "uetl.opus_mt._load_model",
            return_value=(FakeCTranslate2(), FakeTokenizer()),
        ):
            translator = OpusMTTranslator(model_path="unused", batch=2, target_lang="en")
            output = translator.translate_all(
                [
                    SimpleNamespace(id="a", source="設定", max_chars=0),
                    SimpleNamespace(id="b", source="開始", max_chars=0),
                ]
            )

        self.assertEqual(output, {"a": "translated-source-2", "b": "translated-source-2"})

    def test_rejects_unsupported_target_language(self):
        with patch("uetl.opus_mt._load_model") as load_model:
            with self.assertRaisesRegex(ValueError, "No offline Opus-MT model is available"):
                OpusMTTranslator(model_path="unused", target_lang="Portuguese")
        load_model.assert_not_called()

    def test_selects_an_offline_model_for_the_requested_pair(self):
        with patch(
            "uetl.opus_mt._load_model",
            return_value=(FakeCTranslate2(), FakeTokenizer()),
        ) as load_model:
            translator = OpusMTTranslator(
                model_path="unused", source_lang="en", target_lang="ja"
            )

        self.assertEqual(translator.model, "manancode/opus-mt-en-jap-ctranslate2-android")
        self.assertEqual((translator.source_lang_code, translator.target_lang_code), ("en", "ja"))
        self.assertEqual(load_model.call_args.args[1:], ("en", "ja"))

    def test_rejects_offline_pairs_without_a_pinned_model(self):
        with patch("uetl.opus_mt._load_model") as load_model:
            with self.assertRaisesRegex(ValueError, "English -> Korean"):
                OpusMTTranslator(model_path="unused", source_lang="en", target_lang="ko")
        load_model.assert_not_called()

    def test_ollama_prompt_uses_profile_source_and_target_languages(self):
        captured = {}

        def fake_complete(translator, prompt):
            captured["prompt"] = prompt
            return '{"a":{"translation":"Hello"}}'

        with patch.object(Translator, "_complete", fake_complete):
            translator = create_translator(
                backend="ollama",
                url="http://127.0.0.1:11434/api/generate",
                model="test",
                source_lang="ko",
                target_lang="en",
            )
            result = translator.translate_batch(
                [{"id": "a", "source": "안녕하세요", "max_chars": 0}]
            )

        self.assertEqual(result, {"a": "Hello"})
        self.assertIn("professional Korean-to-English", translator._system())
        self.assertIn("text in Korean", captured["prompt"])
        self.assertIn('"1": "안녕하세요"', captured["prompt"])

    def test_dry_run_does_not_load_optional_runtime_or_model(self):
        translator = OpusMTTranslator(model_path="unused", target_lang="English", dry_run=True)
        output = translator.translate_batch([{"id": "a", "source": "設定", "max_chars": 0}])
        self.assertEqual(output, {"a": "EN:設定"})

    def test_translate_all_runs_whole_batches_without_failing_over_to_one_by_one(self):
        # Used to log "takes 2 positional arguments but 3 were given; trying one by one"
        # for every batch and never reach the CTranslate2 batch path.
        logs = []
        calls = []
        translator = OpusMTTranslator(model_path="unused", target_lang="English", dry_run=True,
                                      batch=4, log=logs.append)
        real = OpusMTTranslator._translate_items

        def spy(self_, items, context):
            calls.append(len(items))
            return real(self_, items, context)

        entries = [SimpleNamespace(id=name, source=f"設定{name}", max_chars=0) for name in "abc"]
        with patch.object(OpusMTTranslator, "_translate_items", spy):
            output = translator.translate_all(entries)
        self.assertEqual(output, {name: f"EN:設定{name}" for name in "abc"})
        self.assertEqual(calls, [3])  # one call for the one batch
        self.assertFalse([line for line in logs if "failed" in line], logs)

    def test_it_is_not_an_ollama_translator(self):
        translator = OpusMTTranslator(model_path="unused", target_lang="English", dry_run=True)
        self.assertNotIsInstance(translator, Translator)
        self.assertIsInstance(translator, BaseTranslator)
        self.assertFalse(translator.uses_ollama)
        self.assertFalse(translator.supports_context)
        self.assertFalse(translator.supports_style)
        self.assertEqual(translator.label, "Opus-MT")
        self.assertEqual(translator.backend, "ctranslate2")
        for name in ("url", "timeout", "temperature", "ollama"):
            self.assertFalse(hasattr(translator, name), name)

    def test_split_lines_translates_each_line_and_puts_the_breaks_back(self):
        translator = OpusMTTranslator(model_path="unused", target_lang="English", dry_run=True,
                                      split_lines=True)
        output = translator.translate_batch([{"id": "a", "source": "はい\nいいえ", "max_chars": 0}])
        self.assertEqual(output, {"a": "EN:はい\nEN:いいえ"})
        whole = OpusMTTranslator(model_path="unused", target_lang="English", dry_run=True)
        self.assertEqual(whole.translate_batch([{"id": "a", "source": "はい\nいいえ", "max_chars": 0}]),
                         {"a": "EN:はい\nいいえ"})

    def test_a_long_text_goes_by_sentence_and_a_cut_answer_is_refused(self):
        # T9: a fake engine that, like the real one, stops at max_decoding_length tokens.
        from uetl import opus_mt  # noqa: PLC0415

        class CharTokenizer:
            def encode(self, text):
                return list(text)

            def decode(self, tokens):
                return "T[" + "".join(tokens) + "]"

        class CuttingEngine:
            def __init__(self):
                self.sent = []

            def translate_batch(self, sources, max_decoding_length=256, **_kwargs):
                self.sent.extend("".join(s) for s in sources)
                return [SimpleNamespace(hypotheses=[list(s)[:max_decoding_length]]) for s in sources]

        engine = CuttingEngine()
        with patch("uetl.opus_mt._load_model", return_value=(engine, CharTokenizer())):
            translator = OpusMTTranslator(model_path="unused", target_lang="en")
        sentence = "あ" * 59 + "。"
        long_text = (sentence * 11).rstrip("。") + "\n" + sentence  # 660 characters in two lines
        refused: set[str] = set()
        out = translator.translate_all([SimpleNamespace(id="a", source=long_text, max_chars=0)], rejected=refused)
        self.assertEqual(refused, set())
        self.assertEqual(len(engine.sent), 12, "one request piece per sentence")
        self.assertTrue(all(len(piece) <= 60 for piece in engine.sent))
        self.assertEqual(out["a"].count("\n"), 1, "the line break comes back")
        self.assertEqual(out["a"].replace("T[", "").replace("]", "").replace(" ", ""), long_text)

        run_on = "あ" * (opus_mt.MAX_DECODING_LENGTH + 40)  # no punctuation to cut at
        refused = set()
        out = translator.translate_all([SimpleNamespace(id="b", source=run_on, max_chars=0)], rejected=refused)
        self.assertEqual((out, refused), ({}, {"b"}), "an answer cut at the limit is a refusal")

    def test_factory_hands_split_lines_to_the_offline_backend(self):
        translator = create_translator("opus_mt", source_lang="ja", target_lang="en", dry_run=True,
                                       split_lines=True)
        self.assertIsInstance(translator, OpusMTTranslator)
        self.assertTrue(translator.split_lines)

    def test_catalog_lists_the_offline_language_pairs(self):
        self.assertEqual(
            set(opus_model.MODEL_SPECS),
            {("ja", "en"), ("zh-CN", "en"), ("ko", "en"), ("en", "ja"), ("en", "zh-CN")},
        )
        self.assertEqual(opus_model.get_model_spec("Japanese", "English").model_id, opus_model.MODEL_ID)


class ModelDownloadTests(unittest.TestCase):
    def test_download_verifies_files_and_writes_completion_marker(self):
        data = b"small model fixture"
        item = opus_model.ModelFile("model.bin", len(data), sha256=hashlib.sha256(data).hexdigest())
        progress = []

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(opus_model, "MODEL_FILES", (item,)),
                patch.object(opus_model.urllib.request, "urlopen", return_value=io.BytesIO(data)),
            ):
                opus_model.download_model(
                    directory,
                    progress=lambda *args: progress.append(args),
                )
                self.assertTrue(opus_model.is_model_installed(directory))
                self.assertEqual(progress[-1][1:3], (len(data), len(data)))

            with open(os.path.join(directory, "model.bin"), "rb") as stream:
                self.assertEqual(stream.read(), data)

    def test_pair_download_uses_its_pinned_repository_and_revision(self):
        data = b"small pair model fixture"
        item = opus_model.ModelFile("model.bin", len(data), sha256=hashlib.sha256(data).hexdigest())
        spec = opus_model.ModelSpec(
            "zh-CN", "en", "test/zh-en", "revision-test", "test-zh-en", (item,), "Apache-2.0"
        )
        requests = []

        def fake_urlopen(request, timeout=60):
            requests.append(request.full_url)
            return io.BytesIO(data)

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.dict(opus_model.MODEL_SPECS, {("zh-CN", "en"): spec}),
                patch.object(opus_model.urllib.request, "urlopen", side_effect=fake_urlopen),
            ):
                opus_model.download_model(
                    directory, source_lang="zh-CN", target_lang="en"
                )
                self.assertTrue(
                    opus_model.is_model_installed(directory, "zh-CN", "en")
                )

        self.assertEqual(
            requests,
            ["https://huggingface.co/test/zh-en/resolve/revision-test/model.bin"],
        )

    def test_failed_integrity_check_does_not_install_partial_file(self):
        data = b"bad model fixture"
        item = opus_model.ModelFile("model.bin", len(data), sha256="0" * 64)

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(opus_model, "MODEL_FILES", (item,)),
                patch.object(opus_model.urllib.request, "urlopen", return_value=io.BytesIO(data)),
            ):
                with self.assertRaisesRegex(RuntimeError, "SHA-256 verification failed"):
                    opus_model.download_model(directory)

            self.assertFalse(os.path.exists(os.path.join(directory, "model.bin")))
            self.assertFalse(os.path.exists(os.path.join(directory, "model.bin.part")))
            self.assertFalse(opus_model.is_model_installed(directory))

    def test_cancelled_download_does_not_start_network_request(self):
        cancel_event = threading.Event()
        cancel_event.set()

        with tempfile.TemporaryDirectory() as directory:
            with patch.object(opus_model.urllib.request, "urlopen") as urlopen:
                with self.assertRaises(opus_model.ModelDownloadCancelled):
                    opus_model.download_model(directory, cancel_event=cancel_event)
            urlopen.assert_not_called()


class SentencePieceTokenizerTests(unittest.TestCase):
    """Q5: the tokenizer that replaces MarianTokenizer, on a tiny model trained here."""

    @classmethod
    def setUpClass(cls):
        try:
            import sentencepiece as spm
        except ImportError:  # pragma: no cover - the venv has it (requirements-opus.txt)
            raise unittest.SkipTest("sentencepiece is not installed")
        import json

        cls.dir = tempfile.mkdtemp(prefix="uetl_spm_")
        corpus = os.path.join(cls.dir, "corpus.txt")
        with open(corpus, "w", encoding="utf-8") as fh:
            for n in range(200):
                fh.write(f"the sword of the village {n % 7}\nopen the door now\nsave the game\n")
        prefix = os.path.join(cls.dir, "m")
        spm.SentencePieceTrainer.train(input=corpus, model_prefix=prefix, vocab_size=30,
                                       character_coverage=1.0, model_type="unigram", minloglevel=2)
        for name in ("source.spm", "target.spm"):
            with open(prefix + ".model", "rb") as src, open(os.path.join(cls.dir, name), "wb") as dst:
                dst.write(src.read())
        proc = spm.SentencePieceProcessor(model_file=prefix + ".model")
        pieces = [proc.id_to_piece(i) for i in range(proc.get_piece_size())]
        cls.dropped = proc.encode("save the game", out_type=str)[-2]  # a piece of a real word
        vocab = [p for p in pieces if p != cls.dropped] + [">>por<<", "</s>", "<pad>"]
        with open(os.path.join(cls.dir, "vocab.json"), "w", encoding="utf-8") as fh:
            json.dump({p: i for i, p in enumerate(vocab)}, fh)

    @classmethod
    def tearDownClass(cls):
        import shutil

        shutil.rmtree(cls.dir, ignore_errors=True)

    def tokenizer(self):
        from uetl.opus_mt import SentencePieceTokenizer

        return SentencePieceTokenizer(self.dir)

    def test_encode_ends_with_eos_and_maps_unknown_pieces(self):
        tok = self.tokenizer()
        tokens = tok.encode("open the door")
        self.assertEqual(tokens[-1], "</s>")
        self.assertTrue(all(t in tok.vocab or t == "<unk>" for t in tokens), tokens)
        # a piece missing from vocab.json becomes <unk>, as in MarianTokenizer
        tokens = tok.encode("save the game")
        self.assertIn("<unk>", tokens, (self.dropped, tokens))
        self.assertNotIn(self.dropped, tokens)

    def test_language_code_stays_one_token(self):
        tok = self.tokenizer()
        self.assertEqual(tok.encode(">>por<< save the game")[0], ">>por<<")
        self.assertEqual(tok.encode(">>xyz<< save the game")[0], "<unk>", "a code the model does not know")
        self.assertNotIn(">>", "".join(tok.encode("save the game")))

    def test_decode_drops_specials_and_joins_the_pieces(self):
        tok = self.tokenizer()
        pieces = tok.source.encode("save the game", out_type=str)
        self.assertEqual(tok.decode([">>por<<", *pieces, "</s>", "<pad>"]), "save the game")


if __name__ == "__main__":
    unittest.main()
