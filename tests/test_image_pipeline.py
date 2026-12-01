"""Focused tests for the image translation pipeline (no OCR models required)."""
from __future__ import annotations

import base64
import json
import inspect
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import ocr_models
from uetl.image_pipeline import (
    ImageProcessor,
    ImageResult,
    OcrResult,
    TextBlock,
    _apply_decorations,
    _glossary_lookup,
    downscale_for_ocr,
    fix_ocr_text,
    group_lines,
    load_image,
    make_white_border_transparent,
    merge_lines,
    white_border_recommended,
)
from uetl import image_translate as image_translate_mod
from uetl.image_translate import (
    MAX_SKIP_RETRIES,
    _alpha_mode,
    parse_requests,
    process_requests,
    read_scan_status,
    trigger_scan,
    watch,
    write_cache,
)
from uetl.ocr import OcrLine
from uetl.store import store_lock


def line(text: str, bbox: tuple[float, float, float, float], score: float = 0.9) -> OcrLine:
    return OcrLine(text=text, score=score, box=[], bbox=bbox)


class GroupingTests(unittest.TestCase):
    def test_title_and_subtitle_do_not_merge(self):
        blocks = group_lines([
            line("星空", (0, 0, 500, 180)),
            line("ゆうきと、", (20, 190, 150, 210)),
            line("まほうと、", (160, 190, 300, 210)),
            line("ふしぎな冒険。", (310, 190, 500, 210)),
        ])
        self.assertEqual(len(blocks), 2)
        self.assertEqual(blocks[0].text, "星空")
        self.assertIn("ゆうきと、", blocks[1].text)
        self.assertIn("ふしぎな冒険。", blocks[1].text)

    def test_merge_prefers_japanese_kana_over_katakana_ocr_confusion(self):
        cheap = line("画面モード", (10, 10, 300, 50), 0.99)
        final = line("画面モ一ド", (10, 10, 300, 50), 0.99)
        merged = merge_lines([cheap], [final])
        self.assertEqual(merged[0].text, "画面モード")

    def test_merge_keeps_final_when_it_is_clearly_more_confident(self):
        cheap = line("ふしぎな冐険。", (100, 10, 300, 30), 0.80)
        final = line("ふしぎな冒険。", (100, 10, 300, 30), 0.99)
        merged = merge_lines([cheap], [final])
        self.assertEqual(merged[0].text, "ふしぎな冒険。")

    def test_merge_adds_regions_the_cheap_model_missed(self):
        cheap = line("右側", (100, 10, 200, 30), 0.99)
        final = line("右側", (100, 10, 200, 30), 0.80)
        extra = line("左側", (10, 10, 90, 30), 0.99)
        merged = merge_lines([cheap], [final, extra])
        self.assertEqual([item.text for item in merged], ["左側", "右側"])

    def test_paragraph_continuation_merges_after_multiline_block(self):
        blocks = group_lines([
            line("一定の時間になると、", (0, 0, 500, 30)),
            line("ハナコが帰宅します。", (0, 40, 500, 70)),
            line("様々なダンジョンで自由に遊べます。", (0, 80, 500, 110)),
        ])
        self.assertEqual(len(blocks), 1)
        self.assertIn("様々な", blocks[0].text)


class TextStyleTests(unittest.TestCase):
    def test_decorations_are_preserved(self):
        self.assertEqual(_apply_decorations("-効果音", "Sound Effects"), "- Sound Effects")
        self.assertEqual(_apply_decorations("画面サイズ-", "Screen Size"), "Screen Size -")
        self.assertEqual(_apply_decorations("-画面モード", "- Screen Mode"), "- Screen Mode")

    GLOSSARY = {"効果音": "Sound Effects", "フレームレートの固定": "Frame Rate Lock",
                "画質設定": "Graphics Settings", "描画": "Graphics"}

    def test_profile_glossary_and_fuzzy_match(self):
        self.assertEqual(_glossary_lookup("-効果音", self.GLOSSARY), "Sound Effects")
        self.assertEqual(_glossary_lookup("レームレートの固定", self.GLOSSARY), "Frame Rate Lock")
        self.assertEqual(_glossary_lookup("描画", self.GLOSSARY), "Graphics")
        self.assertEqual(_glossary_lookup("フレ一ムレートの固定", self.GLOSSARY), "Frame Rate Lock")
        self.assertEqual(_glossary_lookup("何か別の文章", self.GLOSSARY), "")
        self.assertEqual(_glossary_lookup("効果音"), "", "no glossary: nothing built in answers")

    def test_ocr_fixes_are_rules_of_the_script(self):
        self.assertEqual(fix_ocr_text("モ一ド"), "モード")
        self.assertEqual(fix_ocr_text("べッドで寝る"), "ベッドで寝る")
        self.assertEqual(fix_ocr_text("べル"), "ベル")
        self.assertEqual(fix_ocr_text("力ード"), "カード")
        self.assertEqual(fix_ocr_text("口ック"), "ロック")
        self.assertEqual(fix_ocr_text("メ二ュー"), "メニュー")
        self.assertEqual(fix_ocr_text("！ボタンの行動]"), "[ボタンの行動]")
        self.assertEqual(fix_ocr_text("|設定]"), "[設定]")
        # Real text with the same glyphs stays as it is.
        for text in ("サーバーへアクセス", "タイトルへ戻る", "チーム力アップ", "攻撃力", "食べる",
                     "入口", "一つ", "ゲーム一覧", "[ボタン]", "Inventory]"):
            self.assertEqual(fix_ocr_text(text), text)
        # A misreading of one game's font comes with its profile.
        self.assertEqual(fix_ocr_text("！はなこの行動]", {"はなこ": "ハナコ"}), "[ハナコの行動]")
        self.assertEqual(fix_ocr_text("冒険を始んヨ", {"冒険を始んヨ": "冒険を始める"}), "冒険を始める")

    def test_fuzzy_glossary_needs_three_characters_and_high_similarity(self):
        # I14: these used to be "fixed" into an unrelated label.
        glossary = {**self.GLOSSARY, "画像": "Picture"}
        self.assertEqual(_glossary_lookup("音質設定", glossary), "")
        self.assertEqual(_glossary_lookup("画面設定", glossary), "")
        self.assertEqual(_glossary_lookup("フレームレート", glossary), "")
        self.assertEqual(_glossary_lookup("画質", glossary), "")  # 2 chars: no fuzzy at all
        # One missing glyph is still the same label.
        self.assertEqual(_glossary_lookup("レームレートの固定", glossary), "Frame Rate Lock")


class ScanStatusTests(unittest.TestCase):
    def test_read_scan_status_and_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(read_scan_status(tmp))
            with open(os.path.join(tmp, "scan.status"), "w", encoding="utf-8") as fh:
                fh.write("id=7\ncount=12\n")
            self.assertEqual(read_scan_status(tmp), (7, 12))
            trigger_scan(tmp)
            self.assertTrue(os.path.isfile(os.path.join(tmp, "scan.now")))


class AlphaTests(unittest.TestCase):
    def test_white_border_becomes_transparent_but_text_stays_opaque(self):
        image = Image.new("RGB", (120, 60), (255, 255, 255))
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((10, 10, 110, 50), radius=10, fill=(150, 150, 150))
        draw.rectangle((45, 22, 75, 38), fill=(255, 255, 255))
        out = make_white_border_transparent(image)
        self.assertEqual(out.mode, "RGBA")
        self.assertEqual(out.getpixel((0, 0))[3], 0)
        self.assertEqual(out.getpixel((60, 30))[3], 255)

    def test_recover_alpha_keeps_black_text_inside_the_label(self):
        image = Image.new("RGB", (120, 60), (0, 0, 0))  # transparency exported as black
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle((10, 10, 110, 50), radius=10, fill=(150, 150, 150))
        draw.rectangle((45, 22, 75, 38), fill=(0, 0, 0))  # black glyph on the label
        rgba = image.convert("RGBA")
        rgba.putalpha(0)  # canvas render target: alpha dropped
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dump.png")
            rgba.save(path)
            out = load_image(path)
        self.assertEqual(out.mode, "RGBA")
        self.assertEqual(out.getpixel((0, 0))[3], 0, "black on the border must be transparent")
        self.assertGreaterEqual(out.getpixel((60, 12))[3], 250, "opaque label")
        self.assertGreaterEqual(out.getpixel((60, 30))[3], 250, "black text inside the label was erased")

    def test_recover_alpha_does_not_clear_black_away_from_the_border(self):
        image = Image.new("RGB", (100, 100), (0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 20, 80, 80), fill=(200, 200, 200))
        draw.rectangle((40, 40, 60, 60), fill=(0, 0, 0))
        rgba = image.convert("RGBA")
        rgba.putalpha(0)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dump.png")
            rgba.save(path)
            out = load_image(path)
        self.assertEqual(out.getpixel((0, 0))[3], 0)
        self.assertGreaterEqual(out.getpixel((50, 50))[3], 250, "isolated black became transparent")

    def test_existing_alpha_is_used_as_is(self):
        image = Image.new("RGBA", (40, 40), (200, 10, 10, 255))
        ImageDraw.Draw(image).rectangle((0, 0, 10, 10), fill=(200, 10, 10, 128))
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dump.png")
            image.save(path)
            out = load_image(path)
        self.assertEqual(out.getpixel((5, 5))[3], 128)
        self.assertEqual(out.getpixel((20, 20))[3], 255)


class RequestCacheTests(unittest.TestCase):
    def test_parse_requests_and_write_lua_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "requests.txt")
            ref = "Texture2D /Game/UI/T_Title.T_Title"
            png = r"D:\game\images\dump\0001.hdr"
            widget = "Image /Game/UI/WBP.WBP_C:WidgetTree.Image_1"
            def enc(value: str) -> str:
                return base64.b64encode(value.encode("utf-8")).decode("ascii")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"0001\t{enc(ref)}\t{enc(png)}\t873\t395\t{enc(widget)}\n")
            requests = parse_requests(path)
            self.assertEqual(len(requests), 1)
            self.assertEqual(requests[0].ref, ref)
            self.assertEqual(requests[0].png, png)
            self.assertEqual((requests[0].width, requests[0].height), (873, 395))

            cache_path = os.path.join(tmp, "cache.lua")
            write_cache(
                [{"ref": ref, "output": png, "width": 873, "height": 395, "id": "0001"}],
                cache_path,
            )
            with open(cache_path, "r", encoding="utf-8") as fh:
                payload = fh.read()
            self.assertIn("version", payload)
            self.assertIn(ref.replace("\\", "\\\\"), payload)
            self.assertIn(png.replace("\\", "\\\\"), payload)


class RenderingTests(unittest.TestCase):
    def test_process_renders_translation_without_touching_other_pixels(self):
        image = Image.new("RGB", (240, 80), (40, 40, 48))
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 20, 220, 60), fill=(30, 30, 36))
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "source.png")
            output = os.path.join(tmp, "output.png")
            image.save(source)
            result = OcrResult(
                lines=[line("設定", (20, 20, 220, 60), 0.99)],
                width=240,
                height=80,
            )

            class FakeTranslator:
                def translate_all(self, entries, on_progress=None, ignore_limit=False):
                    return {entry.id: "Settings" for entry in entries}

            processor = ImageProcessor("ja", "en", translator=FakeTranslator(), store=None)
            with patch.object(ImageProcessor, "triage", lambda self, img: (result, 1.0, 1.0)):
                rendered = processor.process(source, output, force_final=False)
            self.assertTrue(os.path.isfile(output))
            self.assertTrue(rendered.blocks[0].translation)
            out = Image.open(output).convert("RGB")
            # The border remains untouched; the text area changed.
            self.assertEqual(out.getpixel((2, 2)), (40, 40, 48))
            self.assertNotEqual(
                list(out.crop((20, 20, 220, 60)).getdata()),
                list(image.crop((20, 20, 220, 60)).getdata()),
            )

    def test_target_size_upscales_a_downscaled_dump(self):
        image = Image.new("RGB", (240, 80), (40, 40, 48))
        ImageDraw.Draw(image).rectangle((200, 60, 220, 76), fill=(90, 90, 96))
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "source.png")
            output = os.path.join(tmp, "output.png")
            image.save(source)
            result = OcrResult(
                lines=[line("設定", (20, 20, 220, 60), 0.99)],
                width=240,
                height=80,
            )

            class FakeTranslator:
                def translate_all(self, entries, on_progress=None, ignore_limit=False):
                    return {entry.id: "Settings" for entry in entries}

            processor = ImageProcessor("ja", "en", translator=FakeTranslator(), store=None)
            with patch.object(ImageProcessor, "triage", lambda self, img: (result, 1.0, 1.0)):
                rendered = processor.process(
                    source, output, force_final=False, target_size=(480, 160)
                )
            self.assertEqual((rendered.width, rendered.height), (480, 160))
            with Image.open(output) as out:
                self.assertEqual(out.size, (480, 160))

    def test_large_image_is_processed_at_work_size_and_upscaled_back(self):
        image = Image.new("RGB", (3000, 1200), (40, 40, 48))
        draw = ImageDraw.Draw(image)
        draw.rectangle((400, 300, 2600, 900), fill=(30, 30, 36))
        work, sx, sy = downscale_for_ocr(image, 2048)
        self.assertEqual(max(work.size), 2048)
        self.assertLess(sx, 1.0)
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "source.png")
            output = os.path.join(tmp, "output.png")
            image.save(source)
            result = OcrResult(
                lines=[line("設定", (100, 100, 600, 200), 0.99)],
                width=work.width,
                height=work.height,
            )

            class FakeTranslator:
                def translate_all(self, entries, on_progress=None, ignore_limit=False):
                    return {entry.id: "Settings" for entry in entries}

            processor = ImageProcessor(
                "ja", "en", translator=FakeTranslator(), store=None, max_work_side=2048
            )
            with patch.object(ImageProcessor, "triage", lambda self, img: (result, 1.0, 1.0)):
                rendered = processor.process(source, output, force_final=False)
            self.assertEqual((rendered.width, rendered.height), (3000, 1200))
            out = Image.open(output).convert("RGB")
            self.assertEqual(out.size, (3000, 1200))
            self.assertEqual(out.getpixel((2, 2)), (40, 40, 48))


class OcrCatalogTests(unittest.TestCase):
    def test_japanese_triage_and_final_models(self):
        det, rec, cls = ocr_models.triage_models("ja")
        self.assertEqual(det.key, "det_multi_mobile")
        self.assertEqual(rec.key, "rec_japan_v4_mobile")
        self.assertEqual(cls.key, "cls_v4_mobile")
        self.assertEqual(ocr_models.final_model("ja").key, "rec_v6_small")
        self.assertTrue(det.url.startswith("https://"))
        self.assertEqual(len(rec.sha256), 64)
        self.assertGreater(rec.size_bytes, 0)

    def test_korean_source_has_no_recognizer(self):
        self.assertFalse(ocr_models.supports_language("ko"))
        self.assertTrue(ocr_models.supports_language("ja"))
        self.assertTrue(ocr_models.supports_language("zh-CN"))
        self.assertTrue(ocr_models.supports_language("en"))


class WholeTextFixTests(unittest.TestCase):
    def test_button_label_fixed_only_as_whole_text(self):
        whole = {"はし": "はい"}
        self.assertEqual(fix_ocr_text("はし", None, whole), "はい")
        self.assertEqual(fix_ocr_text(" はし ", None, whole), "はい")
        self.assertEqual(fix_ocr_text("はしご", None, whole), "はしご")
        self.assertEqual(_glossary_lookup(fix_ocr_text("はし", None, whole), {"はい": "Yes"}), "Yes")
        self.assertEqual(fix_ocr_text("はし"), "はし", "without the profile's entry nothing changes")


class SmallLabelTests(unittest.TestCase):
    def test_latin_word_is_not_cut(self):
        from uetl.image_pipeline import _fit_text
        _font, lines, _size = _fit_text("Sword", 38, 38, "en")
        self.assertEqual(lines, ["Sword"])

    def test_box_widens_over_plain_background_only(self):
        from PIL import Image, ImageDraw
        from uetl.image_pipeline import TextBlock, _widen_for_text
        base = Image.new("RGB", (400, 100), (235, 235, 235))
        ImageDraw.Draw(base).rectangle((240, 20, 300, 80), outline=(90, 90, 90), width=2)
        block = TextBlock(lines=[], text="剣", bbox=(180.0, 30.0, 218.0, 68.0))
        x0, _y0, x1, _y1 = _widen_for_text(base, block, "Sword", "en", None)
        self.assertLess(x0, 180.0)
        self.assertLess(x1, 240.0)  # stops before the frame
        self.assertAlmostEqual(180.0 - x0, x1 - 218.0, places=3)  # stays centred

    def test_tile_lines_skip_fragments(self):
        from uetl.image_pipeline import add_missing_lines
        from uetl.ocr import OcrLine
        def line(text, box, score=0.99):
            return OcrLine(text=text, score=score, box=[], bbox=box)
        base = [line("山田はなこ", (250, 60, 620, 130))]
        extra = [line("はな", (450, 62, 520, 128)), line("スキル", (490, 958, 570, 981)),
                 line("ス", (490, 958, 515, 981)), line("剣", (502, 522, 540, 560), 0.5)]
        got = [item.text for item in add_missing_lines(base, extra)]
        self.assertEqual(got, ["山田はなこ", "スキル"])


class DeepScanTests(unittest.TestCase):
    def test_request_mode_and_latest_dump_wins(self):
        import base64
        import tempfile
        from uetl.image_translate import latest_requests, parse_requests

        def b64(text):
            return base64.b64encode(text.encode("utf-8")).decode("ascii")

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "requests.txt")
            with open(path, "w", encoding="utf-8") as fh:
                # old mod (6 columns), then a deep re-capture of the same texture
                fh.write("\t".join(["0001_a", b64("/Game/A.A"), b64("a1.png"), "64", "64", b64("w")]) + "\n")
                fh.write("\t".join(["0002_b", b64("/Game/B.B"), b64("b.png"), "64", "64", b64("w"), "normal"]) + "\n")
                fh.write("\t".join(["0003_a", b64("/Game/A.A"), b64("a2.png"), "64", "64", b64("w"), "deep"]) + "\n")
            requests = parse_requests(path)
            self.assertEqual([r.mode for r in requests], ["normal", "normal", "deep"])
            latest = {r.ref: r for r in latest_requests(requests)}
            self.assertEqual(latest["/Game/A.A"].id, "0003_a")
            self.assertTrue(latest["/Game/A.A"].deep)
            self.assertFalse(latest["/Game/B.B"].deep)


class ImageContextTests(unittest.TestCase):
    def _blocks(self):
        from uetl.image_pipeline import TextBlock
        return [TextBlock(lines=[], text=t, bbox=(0.0, 0.0, 10.0, 10.0)) for t in ("剣", "防具")]

    def test_ai_translator_gets_all_labels_as_context(self):
        from uetl.image_pipeline import translate_blocks
        seen = {}

        class AiLike:
            supports_context = True

            def translate_all(self, entries, on_progress=None, ignore_limit=False, context=""):
                seen["context"] = context
                seen["sources"] = [e.source for e in entries]
                return {e.id: "x" for e in entries}

        translate_blocks(self._blocks(), AiLike(), None, "ja", "en")
        self.assertEqual(seen["sources"], ["剣", "防具"])
        self.assertIn("SAME image", seen["context"])
        self.assertIn("剣 | 防具", seen["context"])

    def test_context_support_is_declared_by_the_translator(self):
        from uetl.ai import Translator
        from uetl.google_web import GoogleWebTranslator
        from uetl.image_pipeline import _accepts_context
        from uetl.opus_mt import OpusMTTranslator

        self.assertTrue(_accepts_context(Translator("http://127.0.0.1:1/api/generate", "m")))
        self.assertFalse(_accepts_context(OpusMTTranslator(model_path="unused", target_lang="English",
                                                           dry_run=True)))
        self.assertFalse(_accepts_context(GoogleWebTranslator(dry_run=True)))
        self.assertFalse(_accepts_context(object()))

    def test_line_translator_is_called_without_context(self):
        from uetl.image_pipeline import translate_blocks

        class LineByLine:
            def translate_all(self, entries, on_progress=None, ignore_limit=False):
                return {e.id: "x" for e in entries}

        out = translate_blocks(self._blocks(), LineByLine(), None, "ja", "en")
        self.assertEqual(set(out), {"剣", "防具"})

    def test_ai_batches_context_lines_together(self):
        from types import SimpleNamespace
        from uetl.ai import Translator
        calls = []
        tr = Translator("http://127.0.0.1:1/api/generate", "m", batch=4)
        tr.translate_batch = lambda items, context="": calls.append((len(items), context)) or {}
        entries = [SimpleNamespace(id=str(i), source="x", max_chars=0) for i in range(10)]
        tr.translate_all(entries, context="ctx")
        self.assertEqual(calls, [(10, "ctx")])
        calls.clear()
        tr.translate_all(entries)
        self.assertEqual([n for n, _ in calls], [4, 4, 2])


class DenseLayoutTests(unittest.TestCase):
    """Legends with many small labels close together (a screen of control hints)."""

    def _legend(self):
        return [
            line("右ボタン", (315, 373, 413, 405)),
            line("ン", (382, 379, 408, 399)),        # OCR read one glyph twice
            line("クリック", (203, 411, 279, 447)),  # read early, ends up inside
            line("(移動中)", (279, 415, 347, 443)),
            line(":決定", (355, 413, 409, 443)),
            line("ドラッグ:", (225, 447, 305, 481)),
            line("カメラを回転", (289, 455, 410, 476)),
            line("クリック(インタラクト中)", (202, 483, 404, 507)),
            line("追加インタラクト", (271, 501, 404, 525)),
        ]

    def test_ragged_rows_become_separate_labels(self):
        blocks = group_lines(self._legend())
        self.assertEqual([b.text for b in blocks], [
            "右ボタン", "クリック(移動中):決定", "ドラッグ:カメラを回転",
            "クリック(インタラクト中)", "追加インタラクト",
        ])
        # One legend, one font size.
        self.assertEqual(len({b.max_size for b in blocks}), 1)
        self.assertGreater(blocks[0].max_size, 0)

    def test_wrapped_paragraph_stays_one_block(self):
        blocks = group_lines([
            line("一定の時間になると、", (0, 0, 500, 30)),
            line("ハナコが帰宅します。", (0, 40, 498, 70)),
            line("様々なダンジョンで自由に", (0, 80, 502, 110)),
            line("遊べます。", (0, 120, 200, 150)),
        ])
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].max_size, 0)

    def test_no_word_list_for_one_target_language(self):
        """IM25: no rule of one target language (the old compact_english dropped "the", "please")."""
        from uetl import image_pipeline
        self.assertFalse(hasattr(image_pipeline, "compact_english"))
        source = inspect.getsource(image_pipeline)
        self.assertNotIn("(?:the|a|an", source)

    def _crowded(self):
        from uetl.image_pipeline import TextBlock
        # No room to widen: the right edge is close, so the text must shrink.
        base = Image.new("RGB", (210, 60), "white")
        block = TextBlock(lines=[line("回転", (150, 20, 200, 44))], text="回転",
                          bbox=(150.0, 20.0, 200.0, 44.0))
        block.translation = "Rotation of the interactive position while selecting"
        return base, block

    def test_ai_is_asked_for_a_shorter_version(self):
        from uetl.image_pipeline import shorten_crowded
        base, block = self._crowded()
        seen = {}

        class AiLike:
            supports_context = True

            def translate_all(self, entries, on_progress=None, ignore_limit=False, context=""):
                seen["max"] = [e.max_chars for e in entries]
                seen["context"] = context
                return {e.id: "Rotate" for e in entries}

        self.assertEqual(shorten_crowded(base, [block], AiLike(), "en"), 1)
        self.assertEqual(block.translation, "Rotate")
        self.assertTrue(seen["max"] and 0 < seen["max"][0] < 40)
        self.assertIn("crowded", seen["context"])

    def test_line_translator_is_not_asked_and_its_translation_stays(self):
        from uetl.image_pipeline import shorten_crowded
        base, block = self._crowded()

        class LineByLine:
            def translate_all(self, entries, on_progress=None, ignore_limit=False):
                raise AssertionError("cannot follow a length limit; must not be asked")

        # IM25: Google and Opus-MT cannot follow a limit; the font shrinks, no word is dropped
        self.assertEqual(shorten_crowded(base, [block], LineByLine(), "en"), 0)
        self.assertEqual(block.translation, "Rotation of the interactive position while selecting")

    def test_label_that_fits_is_left_alone(self):
        from uetl.image_pipeline import TextBlock, shorten_crowded
        base = Image.new("RGB", (400, 60), "white")
        block = TextBlock(lines=[line("閉じる", (150, 20, 250, 44))], text="閉じる",
                          bbox=(150.0, 20.0, 250.0, 44.0))
        block.translation = "Close"
        self.assertEqual(shorten_crowded(base, [block], None, "en"), 0)
        self.assertEqual(block.translation, "Close")

    def test_close_rows_do_not_erase_each_other(self):
        # OCR boxes of tight rows overlap; the lower row's erase reaches into
        # the upper row.  Drawing block by block wiped the bottom of "Upper".
        from uetl.image_pipeline import TextBlock, draw_blocks
        base = Image.new("RGB", (300, 80), "white")
        paint = ImageDraw.Draw(base)
        for y in (14, 34):  # dark "original glyphs", so the text color is dark
            paint.rectangle((60, y, 240, y + 16), fill="black")
        top = TextBlock(lines=[line("上", (50, 10, 250, 34))], text="上", bbox=(50.0, 10.0, 250.0, 34.0))
        low = TextBlock(lines=[line("下", (50, 28, 250, 52))], text="下", bbox=(50.0, 28.0, 250.0, 52.0))
        top.translation, low.translation = "Upper", "Lower"
        draw_blocks(base, [top, low], "en")
        band = base.convert("L").crop((50, 26, 250, 32))
        dark = sum(1 for value in band.tobytes() if value < 128)
        self.assertGreater(dark, 20, "bottom of the upper row was erased")


class DeepScanScaleTests(unittest.TestCase):
    """I3: the cheap pass reads a reduced copy; its boxes must be rescaled."""

    def test_deep_scan_merges_triage_and_final_on_the_same_scale(self):
        image = Image.new("RGB", (3000, 1200), (30, 30, 30))
        ImageDraw.Draw(image).rectangle((1400, 460, 1600, 540), fill=(200, 200, 200))

        class FractionOcr:
            """Same label, boxes as a fraction of whatever image it was given."""

            def __init__(self, score=0.99):
                self.score = score
                self.widths: list[int] = []

            def read(self, img):
                self.widths.append(img.width)
                width, height = img.size
                bbox = (0.48 * width, 0.40 * height, 0.53 * width, 0.44 * height)
                return OcrResult(
                    lines=[OcrLine(text="設定", score=self.score, box=[], bbox=bbox)],
                    width=width,
                    height=height,
                )

        class FakeTranslator:
            def translate_all(self, entries, on_progress=None, ignore_limit=False, **kwargs):
                return {entry.id: "Settings" for entry in entries}

        processor = ImageProcessor("ja", "en", translator=FakeTranslator(), store=None)
        processor._triage = FractionOcr()
        processor._final = FractionOcr()
        processor.tile_min_side = 0  # tiling has its own tests; keep this one focused
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "source.png")
            output = os.path.join(tmp, "output.png")
            image.save(source)
            result = processor.process(source, output, deep=True)

        # 3000 px <= deep_work_side, so the final pass and the drawing work in
        # the original scale while the cheap pass read a 2048 px copy.
        self.assertEqual(processor._triage.widths, [2048])
        self.assertEqual(processor._final.widths, [3000])
        self.assertEqual(result.final_lines, 1, "the same label became two lines")
        self.assertEqual(len(result.blocks), 1, "the same label became two blocks")


class SkipRetryTests(unittest.TestCase):
    """I4 + IM3: a texture without translation comes back, from its OCR lines, after a wait."""

    def _setup(self, tmp: str) -> str:
        mod_dir = os.path.join(tmp, "mod")
        dump = os.path.join(mod_dir, "images", "dump")
        os.makedirs(dump)
        png = os.path.join(dump, "0001_a.png")
        Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(png)

        def b64(text: str) -> str:
            return base64.b64encode(text.encode("utf-8")).decode("ascii")

        with open(os.path.join(mod_dir, "images", "requests.txt"), "w", encoding="utf-8") as fh:
            fh.write("\t".join(["0001_a", b64("/Game/A.A"), b64(png), "64", "64",
                                b64("/Game/W.W"), "normal"]) + "\n")
        return mod_dir

    def _lap(self, mod_dir: str, reason: str, clock: list, error: str = "") -> tuple[list, dict]:
        calls: list = []

        def fake_process(self, path, output, **kwargs):
            calls.append(kwargs.get("lines"))
            return ImageResult(path, "", 64, 64, [], 1, 1, skipped_reason=reason,
                               lines=[line("設定", (1, 1, 30, 20))], work_side=2048,
                               translation_error=error)

        with patch.object(ImageProcessor, "process", fake_process):
            payload = process_requests(
                mod_dir, os.path.join(mod_dir, "store.json"), None,
                use_store=False, clock=lambda: clock[0], log=lambda _m: None,
            )
        return calls, payload

    def test_no_translation_is_tried_again_three_times_after_growing_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._setup(tmp)
            clock = [1000.0]
            calls, payload = self._lap(mod_dir, "no translation", clock)
            self.assertEqual(calls, [None], "the first pass runs the OCR")
            self.assertEqual(payload["retry_at"], 1030.0)
            self.assertEqual(self._lap(mod_dir, "no translation", clock)[0], [], "not before the wait ends")
            total = 1
            for wait in (30.0, 120.0, 600.0, 600.0, 600.0):
                clock[0] += wait
                calls, payload = self._lap(mod_dir, "no translation", clock)
                total += len(calls)
                for lines in calls:
                    self.assertEqual([item.text for item in lines], ["設定"], "a retry reuses the OCR lines")
            self.assertEqual(total, 1 + MAX_SKIP_RETRIES)
            self.assertEqual(payload["retry_pending"], 0)

    def test_a_translator_that_is_down_is_tried_until_it_is_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._setup(tmp)
            clock = [0.0]
            total = 0
            for _ in range(8):
                calls, payload = self._lap(mod_dir, "translator unavailable", clock, error="connection refused")
                total += len(calls)
                clock[0] += 600.0
            self.assertEqual(total, 8)
            self.assertEqual(payload["retry_pending"], 1)

    def test_no_source_text_is_not_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._setup(tmp)
            clock = [0.0]
            total = 0
            for _ in range(3):
                calls, payload = self._lap(mod_dir, "no source text", clock)
                total += len(calls)
                clock[0] += 1000.0
                self.assertEqual(payload["retry_pending"], 0)
            self.assertEqual(total, 1)


class ReuseTests(unittest.TestCase):
    """I6: reusing a translated PNG must not drop the OCR blocks."""

    def test_results_keep_blocks_and_log_only_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = os.path.join(tmp, "mod")
            images = os.path.join(mod_dir, "images")
            os.makedirs(os.path.join(images, "dump"))
            os.makedirs(os.path.join(images, "dst"))
            png = os.path.join(images, "dump", "0001_a.png")
            output = os.path.join(images, "dst", "0001_a.png")
            Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(png)
            Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(output)

            def b64(text: str) -> str:
                return base64.b64encode(text.encode("utf-8")).decode("ascii")

            with open(os.path.join(images, "requests.txt"), "w", encoding="utf-8") as fh:
                fh.write("\t".join(["0001_a", b64("/Game/A.A"), b64(png), "64", "64",
                                    b64("/Game/W.W"), "normal"]) + "\n")
            with open(os.path.join(images, "results.json"), "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "entries": [{
                    "id": "0001_a", "ref": "/Game/A.A", "output": output,
                    "width": 64, "height": 64, "triage_lines": 1, "final_lines": 1,
                    "blocks": [{"text": "設定", "translation": "Settings", "bbox": [1, 2, 3, 4]}],
                }]}, fh)

            logs: list[str] = []
            with patch.object(ImageProcessor, "process",
                              lambda *a, **k: self.fail("OCR should not run")):
                first = process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                         use_store=False, log=logs.append)
                second = process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                          use_store=False, log=logs.append)

            entry = first["entries"][0]
            self.assertEqual(entry["blocks"][0]["text"], "設定")
            self.assertEqual(entry["triage_lines"], 1)
            self.assertTrue(entry["cached"])
            self.assertEqual(second["entries"][0]["blocks"][0]["text"], "設定")
            reused = [line for line in logs if "reusing" in line]
            self.assertEqual(len(reused), 1, logs)


class GameLockTests(unittest.TestCase):
    """I10: only one pass per game, and a failed pass is tried again."""

    def _request_dir(self, tmp: str) -> str:
        mod_dir = os.path.join(tmp, "mod")
        images = os.path.join(mod_dir, "images")
        os.makedirs(os.path.join(images, "dump"))
        png = os.path.join(images, "dump", "0001_a.png")
        Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(png)

        def b64(text: str) -> str:
            return base64.b64encode(text.encode("utf-8")).decode("ascii")

        with open(os.path.join(images, "requests.txt"), "w", encoding="utf-8") as fh:
            fh.write("\t".join(["0001_a", b64("/Game/A.A"), b64(png), "64", "64",
                                b64("/Game/W.W"), "normal"]) + "\n")
        return mod_dir

    def test_a_pass_waits_for_the_results_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._request_dir(tmp)
            results = os.path.join(mod_dir, "images", "results.json")
            held = threading.Event()
            release = threading.Event()

            def holder():
                with store_lock(results, reentrant=False):
                    held.set()
                    release.wait(10)

            thread = threading.Thread(target=holder, daemon=True)
            thread.start()
            self.assertTrue(held.wait(10), "the other pass did not hold the lock")
            threading.Timer(0.5, release.set).start()
            start = time.monotonic()
            with patch.object(ImageProcessor, "process",
                              lambda self, path, output, **kwargs: ImageResult(path, "", 64, 64)):
                process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                 use_store=False)
            elapsed = time.monotonic() - start
            thread.join(10)
            self.assertGreaterEqual(elapsed, 0.4, "the pass did not wait for the lock")

    def test_watch_tries_the_same_requests_again_after_a_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._request_dir(tmp)
            open(os.path.join(mod_dir, "images", "enabled"), "w", encoding="utf-8").close()
            stop = threading.Event()
            calls: list[int] = []
            logs: list[str] = []

            def fake(*args, **kwargs):
                calls.append(1)
                if len(calls) == 1:
                    raise PermissionError("results.json in use")
                stop.set()
                return {"retry_pending": 0}

            with patch.object(image_translate_mod, "process_requests", fake):
                outcome = watch(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                "ja", "en", stop, poll=0.01, log=logs.append)
            self.assertEqual(outcome, "stop")
            self.assertEqual(len(calls), 2, "the failed pass was not repeated")
            self.assertTrue(any("failed" in line for line in logs), logs)


class EmptyDumpTests(unittest.TestCase):
    """I11: a flat PNG is an empty render target, not a translated texture."""

    def test_uniform_image_is_skipped_without_ocr(self):
        engines = []

        class Boom:
            def read(self, image):
                engines.append(image)
                raise AssertionError("OCR must not run on an empty dump")

        processor = ImageProcessor("ja", "en")
        processor._triage = Boom()
        processor._final = Boom()
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "empty.png")
            Image.new("RGBA", (1920, 1080), (0, 0, 0, 255)).save(source)
            result = processor.process(source, os.path.join(tmp, "out.png"))
        self.assertEqual(result.skipped_reason, "render target empty")
        self.assertEqual(result.output, "")
        self.assertEqual(engines, [])

    def test_an_empty_dump_is_said_once_and_not_read_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = os.path.join(tmp, "mod")
            images = os.path.join(mod_dir, "images")
            os.makedirs(os.path.join(images, "dump"))
            png = os.path.join(images, "dump", "0001_a.png")
            Image.new("RGBA", (64, 64), (0, 0, 0, 255)).save(png)

            def b64(text: str) -> str:
                return base64.b64encode(text.encode("utf-8")).decode("ascii")

            with open(os.path.join(images, "requests.txt"), "w", encoding="utf-8") as fh:
                fh.write("\t".join(["0001_a", b64("/Game/A.A"), b64(png), "64", "64",
                                    b64("/Game/W.W"), "normal"]) + "\n")
            logs: list[str] = []
            payload = process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                       use_store=False, log=logs.append)
            self.assertTrue(any("render target empty: /Game/A.A" in line for line in logs), logs)
            # IM13: recorded for this dump (no PNG), so the next pass does not read it again.
            self.assertEqual([(e["skipped_reason"], e["output"]) for e in payload["entries"]],
                             [("render target empty", "")])
            logs.clear()
            payload = process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                       use_store=False, log=logs.append)
            self.assertFalse(any("render target empty" in line for line in logs), logs)
            # A dump of the same texture with content is a new dump and is read.
            img = Image.new("RGBA", (64, 64), (0, 0, 0, 255))
            ImageDraw.Draw(img).rectangle((10, 10, 30, 30), fill=(255, 255, 255, 255))
            img.save(png)
            with patch.object(ImageProcessor, "process",
                              lambda self, path, output, **k: ImageResult(path, "", 64, 64,
                                                                         skipped_reason="no source text")):
                payload = process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                           use_store=False, log=logs.append)
            self.assertEqual(payload["entries"][0]["skipped_reason"], "no source text")


class AlphaModeTests(unittest.TestCase):
    """I13: the white-background pass follows the image, with per-profile rules."""

    def test_white_border_is_chosen_by_the_border_not_by_the_path(self):
        white = Image.new("RGB", (80, 40), (255, 255, 255))
        ImageDraw.Draw(white).rectangle((20, 10, 60, 30), fill=(150, 150, 150))
        self.assertTrue(white_border_recommended(white))

        colored = Image.new("RGB", (80, 40), (30, 60, 120))
        self.assertFalse(white_border_recommended(colored))

        mixed = Image.new("RGB", (80, 40), (255, 255, 255))
        ImageDraw.Draw(mixed).rectangle((0, 0, 40, 40), fill=(0, 0, 0))
        self.assertFalse(white_border_recommended(mixed), "a half-black border is not uniform")

        self.assertEqual(_alpha_mode("/Game/Cfg/Settings/T.T", None), "auto")
        rules = {"/Game/UI/": "white_border"}
        self.assertEqual(_alpha_mode("/Game/UI/T.T", rules), "white_border")
        self.assertEqual(_alpha_mode("/Game/Cfg/T.T", rules), "auto")

    def test_white_border_pass_keeps_alpha_recovered_from_the_dump(self):
        image = Image.new("RGBA", (80, 40), (255, 255, 255, 255))
        draw = ImageDraw.Draw(image)
        draw.rectangle((20, 10, 60, 30), fill=(150, 150, 150, 255))
        draw.rectangle((35, 15, 45, 25), fill=(0, 0, 0, 0))  # already transparent
        out = make_white_border_transparent(image)
        self.assertEqual(out.getpixel((0, 0))[3], 0, "white background of the border")
        self.assertEqual(out.getpixel((40, 20))[3], 0, "alpha that was already transparent was erased")


class BackgroundVariantTests(unittest.TestCase):
    """I15: both background passes contribute their lines."""

    def _read_with(self, black_lines, white_lines):
        from uetl.ocr import OcrEngine, OcrResult

        engine = OcrEngine("triage", "ja")
        calls = []

        def fake_run(image, scale, source):
            calls.append(source)
            lines = black_lines if source == "black" else white_lines
            return OcrResult(lines=lines, scale=scale, source=source,
                             width=image.width, height=image.height)

        engine._run = fake_run
        image = Image.new("RGBA", (40, 40), (0, 0, 0, 128))
        result = engine.read(image)
        return calls, result

    def test_lines_from_both_backgrounds_are_merged(self):
        light = line("白い文字", (2, 2, 30, 12), 0.9)
        dark = line("暗い文字", (2, 20, 30, 30), 0.8)
        calls, result = self._read_with([light], [dark])
        self.assertEqual(calls, ["black", "white"])
        self.assertEqual([item.text for item in result.lines], ["白い文字", "暗い文字"])

    def test_overlapping_line_is_kept_once(self):
        weak = line("ポタン", (2, 2, 30, 12), 0.6)
        strong = line("ボタン", (2, 2, 30, 12), 0.95)
        _calls, result = self._read_with([weak], [strong])
        self.assertEqual([item.text for item in result.lines], ["ボタン"])
        _calls, result = self._read_with([strong], [weak])
        self.assertEqual([item.text for item in result.lines], ["ボタン"])


class NonAsciiPathTests(unittest.TestCase):
    """I16: a game installed under a non-ASCII folder (CV2 imread limitation)."""

    def test_hdr_in_a_kana_folder_is_read(self):
        import shutil
        import cv2
        import numpy as np

        with tempfile.TemporaryDirectory() as tmp:
            ascii_copy = os.path.join(tmp, "plain.hdr")
            array = np.zeros((12, 16, 3), dtype=np.float32)
            array[4:8, 4:12] = 0.5
            self.assertTrue(cv2.imwrite(ascii_copy, array))
            folder = os.path.join(tmp, "テスト")
            os.makedirs(folder)
            path = os.path.join(folder, "dump.hdr")
            shutil.move(ascii_copy, path)
            image = load_image(path)
        self.assertEqual(image.size, (16, 12))
        self.assertEqual(image.mode, "RGBA")


class PasteRectTests(unittest.TestCase):
    """I21: the pasted crop must cover the (possibly widened) draw box."""

    def test_paste_rect_covers_the_widened_box(self):
        from types import SimpleNamespace
        from uetl.image_pipeline import _draw_box, _paste_rect
        work = Image.new("RGB", (400, 100), (230, 230, 230))
        block = TextBlock(lines=[line("剣", (180, 30, 220, 70))], text="剣",
                          bbox=(180.0, 30.0, 220.0, 70.0))
        block.translation = "Extraordinarily Long Translation"
        left, top, right, bottom = _paste_rect(work, block, "en", None)
        draw = _draw_box(work, block, block.translation, "en", None)
        self.assertLessEqual(left, draw[0])
        self.assertLessEqual(top, draw[1])
        self.assertGreaterEqual(right, draw[2])
        self.assertGreaterEqual(bottom, draw[3])
        # The old formula (bbox + 12% pad) did not cover the widened box.
        pad = max(4, int(round(max(block.width, block.height) * 0.12)))
        self.assertLess(draw[0], int(block.bbox[0]) - pad)
        self.assertGreater(draw[2], int(block.bbox[2]) + pad)


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


class RelativePathTests(unittest.TestCase):
    """I7: requests.txt, results.json and cache.lua keep paths relative to the images folder."""

    def test_relative_dump_path_in_requests_is_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "requests.txt")
            absolute = os.path.join(tmp, "elsewhere", "old.hdr")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(f"0001\t{_b64('/Game/A.A')}\t{_b64('dump/0001_a.hdr')}\t64\t64\t\tnormal\n")
                fh.write(f"0002\t{_b64('/Game/B.B')}\t{_b64(absolute)}\t64\t64\t\tnormal\n")
            first, second = parse_requests(path)
            self.assertEqual(os.path.normpath(first.png), os.path.join(tmp, "dump", "0001_a.hdr"))
            self.assertEqual(second.png, absolute)

    def test_cache_lua_writes_the_png_relative_to_the_images_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "dst"))
            inside = os.path.join(tmp, "dst", "0001_a.png")
            outside = os.path.join(os.path.dirname(tmp), "other", "b.png")
            with open(inside, "wb") as fh:
                fh.write(b"png")
            cache_path = os.path.join(tmp, "cache.lua")
            write_cache([
                {"ref": "/Game/A.A", "output": inside, "width": 8, "height": 8, "id": "0001_a"},
                {"ref": "/Game/B.B", "output": outside, "width": 8, "height": 8, "id": "b"},
            ], cache_path)
            with open(cache_path, encoding="utf-8") as fh:
                payload = fh.read()
            self.assertIn('png = "dst/0001_a.png"', payload)
            self.assertIn(outside.replace("\\", "\\\\"), payload)
            stamp = re.search(r'dst/0001_a\.png".*?stamp = (\d+)', payload).group(1)
            self.assertEqual(int(stamp), os.stat(inside).st_mtime_ns)

    def _reuse_setup(self, tmp: str, stored_output: str):
        mod_dir = os.path.join(tmp, "mod")
        images = os.path.join(mod_dir, "images")
        os.makedirs(os.path.join(images, "dump"))
        os.makedirs(os.path.join(images, "dst"))
        png = os.path.join(images, "dump", "0001_a.png")
        output = os.path.join(images, "dst", "0001_a.png")
        Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(png)
        Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(output)
        with open(os.path.join(images, "requests.txt"), "w", encoding="utf-8") as fh:
            fh.write("\t".join(["0001_a", _b64("/Game/A.A"), _b64("dump/0001_a.png"), "64", "64",
                                _b64("/Game/W.W"), "normal"]) + "\n")
        with open(os.path.join(images, "results.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": 1, "entries": [{
                "id": "0001_a", "ref": "/Game/A.A", "output": stored_output.replace("<out>", output),
                "width": 64, "height": 64,
                "blocks": [{"text": "設定", "translation": "Settings", "bbox": [1, 2, 3, 4]}],
            }]}, fh)
        return mod_dir, images, output

    def test_results_json_is_rewritten_with_relative_outputs(self):
        for stored in ("<out>", "dst/0001_a.png"):  # the old absolute form and the new one
            with self.subTest(stored=stored), tempfile.TemporaryDirectory() as tmp:
                mod_dir, images, output = self._reuse_setup(tmp, stored)
                logs: list[str] = []
                with patch.object(ImageProcessor, "process",
                                  lambda *a, **k: self.fail("OCR should not run")):
                    payload = process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                               use_store=False, log=logs.append)
                    process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                     use_store=False, log=logs.append)
                self.assertEqual(payload["entries"][0]["output"], output)  # in memory: absolute
                with open(os.path.join(images, "results.json"), encoding="utf-8") as fh:
                    stored_entry = json.load(fh)["entries"][0]
                self.assertEqual(stored_entry["output"], "dst/0001_a.png")
                self.assertEqual(stored_entry["blocks"][0]["text"], "設定")
                with open(os.path.join(images, "cache.lua"), encoding="utf-8") as fh:
                    self.assertIn('png = "dst/0001_a.png"', fh.read())
                self.assertLessEqual(len([line for line in logs if "reusing" in line]), 1, logs)


class MovedFolderTests(unittest.TestCase):
    """I7: a results.json written with absolute paths survives a move of the game folder."""

    def test_absolute_output_of_a_moved_folder_is_found_in_dst(self):
        with tempfile.TemporaryDirectory() as tmp:
            helper = RelativePathTests()
            mod_dir, images, output = helper._reuse_setup(tmp, r"Z:\old\place\dst\0001_a.png")
            # A texture with no request this time (limit/filter): only the heal can find its PNG.
            other = os.path.join(images, "dst", "0002_b.png")
            Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(other)
            results_path = os.path.join(images, "results.json")
            with open(results_path, encoding="utf-8") as fh:
                stored = json.load(fh)
            stored["entries"].append({"id": "0002_b", "ref": "/Game/B.B", "width": 64, "height": 64,
                                      "output": r"Z:\old\place\dst\0002_b.png"})
            with open(results_path, "w", encoding="utf-8") as fh:
                json.dump(stored, fh)
            with patch.object(ImageProcessor, "process", lambda *a, **k: self.fail("OCR should not run")):
                payload = process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None,
                                           use_store=False, log=lambda _m: None)
            outputs = {entry["ref"]: entry["output"] for entry in payload["entries"]}
            self.assertEqual(outputs, {"/Game/A.A": output, "/Game/B.B": other})
            with open(os.path.join(images, "cache.lua"), encoding="utf-8") as fh:
                cache = fh.read()
            self.assertIn('png = "dst/0001_a.png"', cache)
            self.assertIn('png = "dst/0002_b.png"', cache)


class DumpIdentityTests(unittest.TestCase):
    """I5: the dump id comes from the ref, so a new dump of a texture that failed is told apart by the file."""

    def _setup(self, tmp: str) -> tuple[str, str]:
        mod_dir = os.path.join(tmp, "mod")
        images = os.path.join(mod_dir, "images")
        os.makedirs(os.path.join(images, "dump"))
        png = os.path.join(images, "dump", "e40c292c_a.png")
        Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(png)
        with open(os.path.join(images, "requests.txt"), "w", encoding="utf-8") as fh:
            fh.write("\t".join(["e40c292c_a", _b64("/Game/A.A"), _b64("dump/e40c292c_a.png"), "64", "64",
                                _b64("/Game/W.W"), "normal"]) + "\n")
        return mod_dir, png

    def _lap(self, mod_dir: str) -> int:
        calls: list[str] = []

        def failing(self, path, output, **kwargs):
            calls.append(path)
            raise RuntimeError("ocr failed")

        with patch.object(ImageProcessor, "process", failing):
            process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None, use_store=False,
                             log=lambda _m: None)
        return len(calls)

    def test_failed_dump_is_not_retried_until_the_dump_content_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir, png = self._setup(tmp)
            self.assertEqual(self._lap(mod_dir), 1)
            self.assertEqual(self._lap(mod_dir), 0)  # same dump, same failure: not again
            stat = os.stat(png)
            # IM14: the mod dumped the same picture again at the next boot: same content, no new OCR.
            os.utime(png, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))
            self.assertEqual(self._lap(mod_dir), 0)
            Image.new("RGBA", (64, 64), (9, 9, 9, 255)).save(png)  # a dump with other content
            self.assertEqual(self._lap(mod_dir), 1)
            self.assertEqual(self._lap(mod_dir), 0)

    def test_old_entry_without_a_stamp_still_skips_by_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir, _png = self._setup(tmp)
            with open(os.path.join(mod_dir, "images", "results.json"), "w", encoding="utf-8") as fh:
                json.dump({"version": 1, "entries": [{"id": "e40c292c_a", "ref": "/Game/A.A", "output": "",
                                                       "width": 64, "height": 64, "error": "x"}]}, fh)
            self.assertEqual(self._lap(mod_dir), 0)


class ScanMoreTests(unittest.TestCase):
    """I18: a batch cut at the per-callback limit says so, and the scan goes on."""

    def test_status_reads_more(self):
        from uetl.image_translate import read_scan_info
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "scan.status"), "w", encoding="utf-8") as fh:
                fh.write("id=7\ncount=0\ndeep=0\nmore=1\n")
            self.assertEqual(read_scan_info(tmp), {"id": 7, "count": 0, "deep": False, "more": True})
            with open(os.path.join(tmp, "scan.status"), "w", encoding="utf-8") as fh:
                fh.write("id=8\ncount=3\n")  # a status written by an older mod
            self.assertFalse(read_scan_info(tmp)["more"])

    def test_the_mod_runs_the_batches_and_the_trigger_has_the_time(self):
        """IM5: the next batch is the mod's job (follow_scan is gone); IM21: a trigger says when."""
        import time as _time

        from uetl import image_translate
        self.assertFalse(hasattr(image_translate, "follow_scan"))
        with tempfile.TemporaryDirectory() as tmp:
            before = int(_time.time())
            image_translate.trigger_scan(tmp, deep=True)
            with open(os.path.join(tmp, "deepscan.now"), encoding="utf-8") as fh:
                stamp = int(fh.read().strip())
            self.assertTrue(before <= stamp <= int(_time.time()) + 1, stamp)


class ClearTranslationsTests(unittest.TestCase):
    """"Delete translated images": the PNGs, the dumps and the requests go; the settings stay."""

    def _translated_game(self, tmp: str) -> str:
        """A game folder with one translated texture, as a pass leaves it."""
        mod_dir = GameLockTests()._request_dir(tmp)
        images = os.path.join(mod_dir, "images")
        os.makedirs(os.path.join(images, "dst"))
        out = os.path.join(images, "dst", "0001_a.png")
        Image.new("RGBA", (64, 64), (255, 0, 0, 255)).save(out)
        Image.new("RGBA", (64, 64), (255, 0, 0, 255)).save(os.path.join(images, "dst", "0001_a.preview.png"))
        entry = {"id": "0001_a", "ref": "/Game/A.A", "output": out, "width": 64, "height": 64}
        version = write_cache([entry], os.path.join(images, "cache.lua"))
        with open(os.path.join(images, "results.json"), "w", encoding="utf-8") as fh:
            json.dump({"version": version, "entries": [dict(entry, output="dst/0001_a.png")]}, fh)
        with open(os.path.join(images, "overrides.json"), "w", encoding="utf-8") as fh:
            json.dump({"ゲーム": "Game"}, fh)
        return mod_dir

    def test_everything_translated_goes_and_the_settings_stay(self):
        from uetl.bridge import read_version
        from uetl.image_translate import clear_translations
        with tempfile.TemporaryDirectory() as tmp:
            images = os.path.join(self._translated_game(tmp), "images")
            cache_path = os.path.join(images, "cache.lua")
            before = read_version(cache_path)
            self.assertEqual(clear_translations(images), 1, "the preview does not count")
            self.assertEqual(os.listdir(os.path.join(images, "dst")), [])
            self.assertEqual(os.listdir(os.path.join(images, "dump")), [])
            self.assertFalse(os.path.exists(os.path.join(images, "requests.txt")))
            self.assertTrue(os.path.isfile(os.path.join(images, "overrides.json")))
            # the running game reloads a cache with a new version and no textures
            self.assertGreater(read_version(cache_path), before)
            with open(cache_path, encoding="utf-8") as fh:
                self.assertNotIn("/Game/A.A", fh.read())
            with open(os.path.join(images, "results.json"), encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["entries"], [])
            # the next pass has nothing to translate and leaves the cache as it is
            version = read_version(cache_path)
            with patch.object(ImageProcessor, "process", lambda *a, **k: self.fail("OCR should not run")):
                payload = process_requests(os.path.dirname(images), os.path.join(tmp, "store.json"), None,
                                           use_store=False, log=lambda _m: None)
            self.assertEqual(payload["entries"], [])
            self.assertEqual(read_version(cache_path), version)

    def test_it_waits_for_a_pass_and_gives_up_without_touching_anything(self):
        from uetl.image_translate import clear_translations
        with tempfile.TemporaryDirectory() as tmp:
            images = os.path.join(self._translated_game(tmp), "images")
            held = threading.Event()
            release = threading.Event()

            def holder():
                with store_lock(os.path.join(images, "results.json"), reentrant=False):
                    held.set()
                    release.wait(10)

            thread = threading.Thread(target=holder, daemon=True)
            thread.start()
            self.assertTrue(held.wait(10))
            try:
                with self.assertRaises(TimeoutError):
                    clear_translations(images, timeout=0.3)
            finally:
                release.set()
                thread.join(10)
            self.assertTrue(os.path.isfile(os.path.join(images, "dst", "0001_a.png")))
            self.assertTrue(os.path.isfile(os.path.join(images, "requests.txt")))


class ProfileImageDataTests(unittest.TestCase):
    """5.6: data of one game lives in profiles/<slug>/images.json, not in the code."""

    def _game(self, tmp: str, **extra) -> dict:
        os.makedirs(os.path.join(tmp, "profiles", "g"))
        return {"store": os.path.join(tmp, "profiles", "g", "translations.json"), **extra}

    def _write(self, game: dict, data) -> None:
        folder = os.path.dirname(game["store"])
        with open(os.path.join(folder, "images.json"), "w", encoding="utf-8") as fh:
            fh.write(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))

    def test_the_code_holds_no_word_lists(self):
        # A list of labels, misread words or combo options only fits the game
        # (and the language) it came from: the code has rules, the profile has data.
        from uetl import image_pipeline as pipeline
        for name in ("BUILTIN_IMAGE_GLOSSARY", "OCR_TEXT_FIXES", "OCR_WHOLE_TEXT_FIXES"):
            self.assertFalse(hasattr(pipeline, name), name)
        with open(os.path.join(ROOT, "ue4ss", "uetl_translator", "scripts", "images.lua"), encoding="utf-8") as fh:
            lua = fh.read()
        # No asset path of one game ("/Game/<Folder>/..."): the general "/Game/" prefix is fine.
        self.assertNotRegex(lua, r"/Game/[A-Za-z0-9_]", "images.lua names no game's asset folder")
        self.assertNotIn("COMBO_TEXT", lua)
        self.assertNotRegex(lua, r"[぀-ヿ一-鿿]", "images.lua has no Japanese text")

    def test_image_data_reads_the_file_next_to_the_store(self):
        from uetl import profiles
        with tempfile.TemporaryDirectory() as tmp:
            game = self._game(tmp, images={"alpha_rules": {"/Game/Cfg/": "white_border"}})
            self.assertEqual(profiles.image_data(game), {
                "glossary": {}, "ocr_fixes": {}, "ocr_whole_fixes": {}, "combo_text": {},
                "alpha_rules": {"/Game/Cfg/": "white_border"},
            })
            self._write(game, {
                "glossary": {"レベルアップ": "Level Up"},
                "ocr_fixes": {"はなこ": "ハナコ"},
                "ocr_whole_fixes": {"はし": "はい"},
                "combo_text": {"ゲーム専用": "Game only"},
                "alpha_rules": {"/Game/UI/": "white_border"},
            })
            data = profiles.image_data(game)
            self.assertEqual(data["glossary"], {"レベルアップ": "Level Up"})
            self.assertEqual(data["ocr_fixes"], {"はなこ": "ハナコ"})
            self.assertEqual(data["ocr_whole_fixes"], {"はし": "はい"})
            self.assertEqual(data["combo_text"], {"ゲーム専用": "Game only"})
            self.assertEqual(data["alpha_rules"], {"/Game/UI/": "white_border", "/Game/Cfg/": "white_border"})

    def test_a_broken_file_gives_no_data_and_says_so(self):
        from uetl import profiles
        with tempfile.TemporaryDirectory() as tmp:
            game = self._game(tmp)
            logs: list[str] = []
            for broken in ("{not json", "[1, 2]", {"glossary": ["x"], "ocr_fixes": {"a": 1, "": "b"}}):
                self._write(game, broken)
                data = profiles.image_data(game, log=logs.append)
                self.assertEqual(data["glossary"], {})
                self.assertEqual(data["ocr_fixes"], {})
            self.assertTrue(logs, "a file that cannot be used is said, not silently ignored")

    def test_translation_uses_the_profile_data(self):
        from uetl.image_pipeline import translate_blocks
        block = TextBlock(lines=[], text="レベルアップ", bbox=(0, 0, 1, 1))
        self.assertEqual(translate_blocks([block], None, None, "ja", "en"), {})
        block = TextBlock(lines=[], text="レベルアップ", bbox=(0, 0, 1, 1))
        out = translate_blocks([block], None, None, "ja", "en",
                               image_data={"glossary": {"レベルアップ": "Level Up"}})
        self.assertEqual(out["レベルアップ"], "Level Up")
        fixed = TextBlock(lines=[], text="はなこ", bbox=(0, 0, 1, 1))
        out = translate_blocks([fixed], None, None, "ja", "en", image_data={
            "ocr_fixes": {"はなこ": "ハナコ"}, "glossary": {"ハナコ": "Hanako"}})
        self.assertEqual(out, {"ハナコ": "Hanako"})

    def test_glossary_counts_for_any_target_language(self):
        from uetl.image_pipeline import translate_blocks
        block = TextBlock(lines=[], text="効果音", bbox=(0, 0, 1, 1))
        out = translate_blocks([block], None, None, "ja", "pt-BR",
                               image_data={"glossary": {"効果音": "Efeitos sonoros"}})
        self.assertEqual(out, {"効果音": "Efeitos sonoros"})

    def test_game_text_matches_a_label_read_with_twins_or_decorations(self):
        from uetl.image_pipeline import translate_blocks

        class Known:
            def translations(self):
                return {"画面モード": "Modo de tela", "ゲーム終了": "Sair do jogo"}

        blocks = [TextBlock(lines=[], text="画面モ一ド", bbox=(0, 0, 1, 1)),
                  TextBlock(lines=[], text="-ゲーム 終了", bbox=(0, 0, 1, 1))]
        out = translate_blocks(blocks, None, Known(), "ja", "pt-BR")
        self.assertEqual(out, {"画面モード": "Modo de tela", "-ゲーム 終了": "- Sair do jogo"})

    def test_translator_is_told_the_lines_come_from_ocr(self):
        from uetl.image_pipeline import image_context
        context = image_context([TextBlock(lines=[], text="ポタン", bbox=(0, 0, 1, 1))])
        self.assertIn("OCR", context)
        self.assertIn("similar-looking", context)

    def test_a_pass_reads_the_data_again_each_time_and_writes_combo_lua(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = os.path.join(tmp, "mod")
            images = os.path.join(mod_dir, "images")
            os.makedirs(images)
            combos = {"ゲーム専用": "Game only"}
            calls = []

            def data():
                calls.append(1)
                return {"combo_text": dict(combos)}

            def run():
                process_requests(mod_dir, os.path.join(mod_dir, "store.json"), None, use_store=False,
                                 log=lambda _m: None, image_data=data)

            run()
            path = os.path.join(images, "combo.lua")
            with open(path, encoding="utf-8") as fh:
                first = fh.read()
            self.assertIn("-- version", first)
            self.assertIn('["ゲーム専用"] = "Game only"', first)
            run()
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(fh.read(), first, "same content: the version does not move")
            combos["ゲーム専用"] = "Game exclusive"
            run()
            with open(path, encoding="utf-8") as fh:
                changed = fh.read()
            self.assertIn("Game exclusive", changed)
            self.assertNotEqual(changed.splitlines()[0], first.splitlines()[0], "new content: new version")
            self.assertEqual(len(calls), 3)


class CrossFileTests(unittest.TestCase):
    """5.7: the constants repeated in the Lua module and in Python must agree."""

    def _lua(self) -> str:
        with open(os.path.join(ROOT, "ue4ss", "uetl_translator", "scripts", "images.lua"),
                  encoding="utf-8") as fh:
            return fh.read()

    def test_scan_keys_and_default(self):
        from uetl import bridge
        lua = self._lua()
        block = re.search(r"SCAN_KEY_CODES = \{(.*?)\}", lua, re.S).group(1)
        lua_keys = set(re.findall(r"([A-Za-z0-9_]+) = 0x", block))
        self.assertEqual(lua_keys, set(bridge.SCAN_KEYS))
        self.assertIn(f'local DEFAULT_SCAN_KEY = "{bridge.DEFAULT_SCAN_KEY}"', lua)

    def test_work_sides(self):
        lua = self._lua()
        self.assertIn("max_dump_side = 2048", lua)
        self.assertIn("deep_dump_side = 4096", lua)
        processor = ImageProcessor()
        self.assertEqual(processor.max_work_side, 2048)
        self.assertEqual(processor.deep_work_side, 4096)

    def test_request_columns_and_modes(self):
        from uetl.image_translate import TextureRequest
        lua = self._lua()
        write = re.search(r"local function write_request\(.*?\nend\n", lua, re.S).group(0)
        self.assertEqual(write.count('b64encode('), 3)
        self.assertEqual(write.count('"\\t"'), 6)
        self.assertIn('deep_scan() and "deep" or "normal"', write)
        self.assertTrue(TextureRequest("0001", "/Game/A.A", "a.png", 1, 1, "", "deep").deep)
        self.assertFalse(TextureRequest("0001", "/Game/A.A", "a.png", 1, 1, "", "normal").deep)

    def test_file_names_match(self):
        from uetl import image_translate as it
        lua = self._lua()
        names = [it.REQUEST_FILE, it.CACHE_FILE, it.SCAN_STATUS_FILE]
        for name in names:
            self.assertIn(f'"/{name}"', lua, f"{name} does not appear in images.lua")
        for trigger in (it.SCAN_TRIGGER_FILE, it.DEEP_SCAN_TRIGGER_FILE):
            self.assertIn(f'"{trigger}"', lua, f"{trigger} does not appear in images.lua")
        # results.json is written and read by Python only.
        self.assertEqual(it.RESULTS_FILE, "results.json")
        self.assertIn('"/enabled"', lua)


class BlurryDumpTests(unittest.TestCase):
    """C5: texture streaming its low mip dumps a soft picture; a sharp one is not flagged."""

    def _sharp(self):
        img = Image.new("RGB", (2048, 2048), (20, 20, 60))
        draw = ImageDraw.Draw(img)
        draw.rectangle((300, 800, 1700, 950), fill=(250, 240, 170))
        draw.rectangle((850, 1050, 1100, 1130), fill=(150, 210, 255))
        return img

    def test_sharp_dump_is_not_blurry(self):
        from uetl.image_pipeline import is_blurry_dump
        self.assertFalse(is_blurry_dump(self._sharp()))

    def test_low_mip_scaled_up_is_blurry(self):
        from uetl.image_pipeline import is_blurry_dump
        soft = self._sharp().resize((32, 32), Image.BILINEAR).resize((2048, 2048), Image.BICUBIC)
        self.assertTrue(is_blurry_dump(soft))

    def test_small_image_never_blurry(self):
        from uetl.image_pipeline import is_blurry_dump
        self.assertFalse(is_blurry_dump(Image.new("RGB", (256, 256), (0, 0, 0))))

    # Q5: CheckBox/Slider and the wait for the mips are tested in the Lua simulator (test_ue4ss.py,
    # cases 8c and 21), not by looking for words in images.lua.


class WatchLoopTests(unittest.TestCase):
    """Q5: the loop of ``uetl-images.py --watch`` (traduzir-imagens.bat)."""

    class Stop(Exception):
        pass

    def test_passes_run_on_new_requests_after_a_failure_and_when_a_retry_is_due(self):
        import contextlib
        import io
        import shutil

        mod_dir = tempfile.mkdtemp(prefix="uetl_watch_")
        self.addCleanup(shutil.rmtree, mod_dir, True)
        image_dir = os.path.join(mod_dir, "images")
        os.makedirs(image_dir)
        requests_path = os.path.join(image_dir, "requests.txt")
        with open(requests_path, "w", encoding="utf-8") as fh:
            fh.write("one\n")
        passes: list[int] = []
        answers = [{}, RuntimeError("OCR fell over"), {"retry_at": time.time() - 1}, {}]

        def process(*_args, **_kwargs):
            passes.append(len(passes) + 1)
            answer = answers[len(passes) - 1] if len(passes) <= len(answers) else {}
            if isinstance(answer, Exception):
                raise answer
            return answer

        sleeps = {"n": 0}

        def sleep(_seconds):
            sleeps["n"] += 1
            if sleeps["n"] == 2:  # the mod dumped something new
                with open(requests_path, "w", encoding="utf-8") as fh:
                    fh.write("one\ntwo and more\n")
            if sleeps["n"] >= 8:
                raise self.Stop

        game = {"source_lang": "ja", "lang": "en"}
        with patch.object(image_translate_mod, "_resolve", lambda _args: (mod_dir, "store.json", game, {})), \
                patch.object(image_translate_mod.profiles, "make_translator", lambda *a, **k: object()), \
                patch.object(image_translate_mod, "process_requests", process), \
                patch.object(image_translate_mod.time, "sleep", sleep), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            with self.assertRaises(self.Stop):
                image_translate_mod.main(["--watch"])
        # 1: start; (no change: no pass); 2: new requests (fails); 3: the same again, after the
        # failure; 4: the retry that pass 3 asked for; then nothing new, nothing more.
        self.assertEqual(passes, [1, 2, 3, 4], out.getvalue())
        self.assertIn("pass failed: OCR fell over", out.getvalue())

    def test_without_watch_one_pass(self):
        import contextlib
        import io
        import shutil

        mod_dir = tempfile.mkdtemp(prefix="uetl_watch_")
        self.addCleanup(shutil.rmtree, mod_dir, True)
        os.makedirs(os.path.join(mod_dir, "images"))
        passes: list[int] = []
        game = {"source_lang": "ja", "lang": "en"}
        with patch.object(image_translate_mod, "_resolve", lambda _args: (mod_dir, "store.json", game, {})), \
                patch.object(image_translate_mod.profiles, "make_translator", lambda *a, **k: object()), \
                patch.object(image_translate_mod, "process_requests", lambda *a, **k: passes.append(1) or {}), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(image_translate_mod.main([]), 0)
        self.assertEqual(passes, [1])

    def test_no_abbreviated_option(self):
        """``--retr`` / ``--deep-s`` are not taken as ``--retranslate`` / ``--deep-scan`` (as in uetl.py)."""
        import contextlib
        import io

        def resolve(_args):
            raise AssertionError("an abbreviated option was accepted")

        for argv in (["--retr"], ["--deep-s"], ["--triage"]):
            with self.subTest(argv=argv), patch.object(image_translate_mod, "_resolve", resolve), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as stop:
                image_translate_mod.main(argv)
            self.assertEqual(stop.exception.code, 2)


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- block 6 (improvements, audit 2)

def _cjk_font() -> str | None:
    from uetl.image_pipeline import font_for
    return font_for("ゲーム設定", "ja")


def _title(text: str = "ゲーム設定", size=(720, 220), font_px: int = 80, *, outline=False,
           shadow=False, glow=False):
    """A title like the ones in game menus, with real alpha; returns (RGBA, glyph box)."""
    from PIL import ImageFilter, ImageFont

    font = ImageFont.truetype(_cjk_font(), font_px)
    width, height = size
    probe = ImageDraw.Draw(Image.new("RGBA", size))
    box = probe.textbbox((0, 0), text, font=font)
    x = (width - (box[2] - box[0])) // 2 - box[0]
    y = (height - (box[3] - box[1])) // 2 - box[1]
    out = Image.new("RGBA", size, (0, 0, 0, 0))
    if glow:
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).text((x, y), text, font=font, fill=255, stroke_width=10)
        layer = Image.new("RGBA", size, (80, 160, 255, 0))
        layer.putalpha(mask.filter(ImageFilter.GaussianBlur(14)).point(lambda v: int(v * 0.7)))
        out.alpha_composite(layer)
    if shadow:
        mask = Image.new("L", size, 0)
        ImageDraw.Draw(mask).text((x + 8, y + 10), text, font=font, fill=255, stroke_width=4)
        layer = Image.new("RGBA", size, (40, 20, 60, 0))
        layer.putalpha(mask.filter(ImageFilter.GaussianBlur(4)).point(lambda v: int(v * 0.8)))
        out.alpha_composite(layer)
    text_layer = Image.new("RGBA", size, (0, 0, 0, 0))
    ImageDraw.Draw(text_layer).text((x, y), text, font=font, fill=(255, 255, 255, 255),
                                    stroke_width=6 if outline else 0, stroke_fill=(30, 40, 90, 255))
    out.alpha_composite(text_layer)
    glyphs = probe.textbbox((x, y), text, font=font)
    return out, tuple(float(v) for v in glyphs)


class _BoxOcr:
    """OCR that reads the given labels at the given boxes (as fractions of the image it gets)."""

    def __init__(self, labels):
        self.labels = labels  # [(text, (x0, y0, x1, y1) in pixels of the full image, full_size)]
        self.calls = 0

    def read(self, image):
        self.calls += 1
        lines = []
        for text, bbox, full in self.labels:
            fx, fy = image.width / full[0], image.height / full[1]
            box = (bbox[0] * fx, bbox[1] * fy, bbox[2] * fx, bbox[3] * fy)
            lines.append(OcrLine(text=text, score=0.99, box=[], bbox=box))
        return OcrResult(lines=lines, width=image.width, height=image.height)


@unittest.skipUnless(_cjk_font(), "no Japanese font on this machine")
class InkEraseTests(unittest.TestCase):
    """IM1: the erase follows the ink (outline, shadow, glow) and the outline comes back."""

    def _leftover(self, texture, bbox) -> int:
        import numpy as np
        from uetl.image_pipeline import _erase, plan_blocks

        base = texture.copy()
        block = TextBlock(lines=[line("ゲーム設定", bbox)], text="ゲーム設定", bbox=bbox,
                          translation="Game Settings")
        plans = plan_blocks(base, [block], "en")
        self.assertEqual(len(plans), 1)
        for plan in plans:
            _erase(base, plan)
        alpha = np.asarray(base.getchannel("A"))
        height = bbox[3] - bbox[1]
        x0, y0 = max(0, int(bbox[0] - height)), max(0, int(bbox[1] - height))
        x1, y1 = int(bbox[2] + height), int(bbox[3] + height)
        return int((alpha[y0:y1, x0:x1] > 32).sum())

    def test_nothing_of_the_original_is_left_around_the_box(self):
        for name, kwargs in (("plain", {}), ("outline", {"outline": True}),
                             ("shadow", {"outline": True, "shadow": True}),
                             ("glow", {"outline": True, "shadow": True, "glow": True})):
            with self.subTest(name):
                texture, bbox = _title(**kwargs)
                self.assertEqual(self._leftover(texture, bbox), 0)

    def test_the_same_after_the_canvas_dump_lost_its_alpha(self):
        import numpy as np

        texture, bbox = _title(outline=True, shadow=True, glow=True)
        black = Image.new("RGBA", texture.size, (0, 0, 0, 255))
        black.alpha_composite(texture)
        dump = np.dstack([np.asarray(black.convert("RGB")), np.zeros(texture.size[::-1], np.uint8)])
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "dump.png")
            Image.fromarray(dump, "RGBA").save(path)
            loaded = load_image(path).convert("RGBA")
        self.assertEqual(self._leftover(loaded, bbox), 0)

    def test_a_text_with_an_outline_is_drawn_with_one(self):
        import numpy as np

        texture, bbox = _title(outline=True)
        engine = _BoxOcr([("ゲーム設定", bbox, texture.size)])

        class Translator:
            def translate_all(self, entries, **_kwargs):
                return {entry.id: "Game Settings" for entry in entries}

        processor = ImageProcessor("ja", "en", translator=Translator(), store=None)
        processor._triage = processor._final = engine
        with tempfile.TemporaryDirectory() as tmp:
            source, output = os.path.join(tmp, "in.png"), os.path.join(tmp, "out.png")
            texture.save(source)
            result = processor.process(source, output)
            self.assertTrue(result.output)
            out = np.asarray(Image.open(output).convert("RGBA")).astype(int)
        solid = out[out[:, :, 3] > 200][:, :3]
        white = (solid.min(axis=1) > 220).sum()
        dark = (np.abs(solid - (30, 40, 90)).max(axis=1) < 40).sum()
        self.assertGreater(white, 200, "the fill")
        self.assertGreater(dark, 200, "the outline")

    def test_an_opaque_gradient_is_rebuilt_not_patched_with_one_colour(self):
        import numpy as np
        from uetl.image_pipeline import _erase, plan_blocks

        width, height = 720, 220
        gradient = np.zeros((height, width, 4), np.uint8)
        gradient[:, :, 0] = np.linspace(30, 220, width)[None, :]
        gradient[:, :, 1] = np.linspace(200, 40, height)[:, None]
        gradient[:, :, 2] = 90
        gradient[:, :, 3] = 255
        clean = Image.fromarray(gradient, "RGBA")
        texture, bbox = _title(outline=True)
        panel = clean.copy()
        panel.alpha_composite(texture)
        block = TextBlock(lines=[line("ゲーム設定", bbox)], text="ゲーム設定", bbox=bbox,
                          translation="Game Settings")
        for plan in plan_blocks(panel, [block], "en"):
            _erase(panel, plan)
        x0, y0, x1, y1 = (int(v) for v in bbox)
        error = np.abs(np.asarray(panel)[y0:y1, x0:x1, :3].astype(int)
                       - gradient[y0:y1, x0:x1, :3].astype(int)).mean()
        self.assertLess(error, 12.0)


class SmallLayoutTests(unittest.TestCase):
    """IM7, IM10, IM12, IM17, IM19."""

    def test_one_reading_whole_and_one_in_pieces_keep_one_segmentation(self):
        from uetl.ocr import _merge_backgrounds

        whole = line("第一章　はじまり", (10, 10, 300, 40), 0.90)
        pieces = [line("第一章", (10, 10, 120, 40), 0.95), line("はじまり", (150, 10, 300, 40), 0.93)]
        for black, white in (([whole], pieces), (pieces, [whole])):
            with self.subTest(black=[item.text for item in black]):
                merged = _merge_backgrounds(OcrResult(lines=black), OcrResult(lines=white))
                texts = [item.text for item in merged.lines]
                self.assertIn(texts, (["第一章　はじまり"], ["第一章", "はじまり"]))
        low = [line("第一章", (10, 10, 120, 40), 0.5), line("はじまり", (150, 10, 300, 40), 0.5)]
        merged = _merge_backgrounds(OcrResult(lines=low), OcrResult(lines=[whole]))
        self.assertEqual([item.text for item in merged.lines], ["第一章　はじまり"])

    def test_pieces_of_one_row_are_one_line_of_text(self):
        blocks = group_lines([line("音量", (10, 10, 60, 40)), line("小中大", (70, 10, 150, 40))])
        self.assertEqual([block.text for block in blocks], ["音量小中大"])
        blocks = group_lines([line("Sound", (10, 10, 80, 40)), line("Volume", (90, 10, 170, 40))])
        self.assertEqual([block.text for block in blocks], ["Sound Volume"])
        two_rows = group_lines([line("一定の時間になると、", (0, 0, 500, 30)),
                                line("ハナコが帰宅します。", (0, 40, 500, 70))])
        self.assertEqual(two_rows[0].text, "一定の時間になると、\nハナコが帰宅します。")

    def test_a_left_aligned_list_stays_left_aligned(self):
        import numpy as np
        from uetl.image_pipeline import draw_blocks

        base = Image.new("RGB", (480, 300), (40, 40, 48))
        draw = ImageDraw.Draw(base)
        blocks = []
        for index, (width, translation) in enumerate(((60, "Volume"), (140, "Brightness"),
                                                      (40, "On"), (220, "Subtitles"))):
            top = 20 + 70 * index
            box = (60.0, float(top), 60.0 + width, float(top + 30))
            draw.rectangle((62, top + 4, 58 + width, top + 26), fill=(235, 235, 235))
            blocks.append(TextBlock(lines=[line("x", box)], text="x", bbox=box, translation=translation))
        draw_blocks(base, blocks, "en")
        array = np.asarray(base.convert("L"))
        for block in blocks:
            self.assertEqual(block.align, "left")
            band = array[int(block.bbox[1]):int(block.bbox[3]), :]
            columns = np.nonzero((band > 150).any(axis=0))[0]
            self.assertTrue(columns.size, block.translation)
            self.assertLessEqual(abs(int(columns[0]) - 60), 3, block.translation)

    def test_a_centred_menu_stays_centred(self):
        from uetl.image_pipeline import infer_alignment

        base = Image.new("RGB", (400, 300), (40, 40, 48))
        blocks = [TextBlock(lines=[], text="x", bbox=(200 - w / 2, 20 + 60 * i, 200 + w / 2, 50 + 60 * i))
                  for i, w in enumerate((80, 160, 120))]
        infer_alignment(base, blocks)
        self.assertEqual([block.align for block in blocks], ["center"] * 3)

    def test_the_big_texture_has_no_original_left_under_the_translation(self):
        import numpy as np
        from uetl.image_pipeline import _paste_scaled_blocks

        original = Image.new("RGBA", (4096, 1024), (0, 0, 0, 0))
        ImageDraw.Draw(original).rectangle((1000, 400, 3000, 600), fill=(255, 255, 255, 255))
        work, _sx, _sy = downscale_for_ocr(original, 2048)
        rendered = work.copy()
        ImageDraw.Draw(rendered).rectangle((480, 180, 1520, 320), fill=(0, 0, 0, 0))  # erased
        block = TextBlock(lines=[line("x", (500, 200, 1500, 300))], text="x", bbox=(500, 200, 1500, 300),
                          translation="T")
        out = _paste_scaled_blocks(original, work, rendered, [block])
        alpha = np.asarray(out.getchannel("A"))[420:580, 1050:2950]
        self.assertLess(float(alpha.mean()), 5.0)

    def test_a_tall_box_gets_a_tall_font(self):
        from uetl.image_pipeline import _fit_text

        _font, _lines, size = _fit_text("Title", 1400, 400, "en")
        self.assertGreater(size, 200)


class FontCoverageTests(unittest.TestCase):
    """IM11: a translation no font here can draw keeps the original instead of boxes."""

    def test_a_font_is_picked_by_the_letters_it_has(self):
        from uetl.image_pipeline import font_for, needs_layout_engine

        self.assertIsNotNone(font_for("Settings", "en"))
        self.assertIsNone(font_for("\U000f0001\U000f0002", "en"))
        try:
            from PIL import features
            raqm = features.check("raqm")
        except Exception:  # noqa: BLE001
            raqm = False
        self.assertEqual(needs_layout_engine("مرحبا"), not raqm)
        self.assertFalse(needs_layout_engine("Hello"))

    def test_a_block_without_a_font_is_left_as_it_was(self):
        from uetl.image_pipeline import draw_blocks

        base = Image.new("RGB", (200, 60), (40, 40, 48))
        ImageDraw.Draw(base).rectangle((22, 22, 98, 38), fill=(235, 235, 235))
        before = base.copy()
        block = TextBlock(lines=[line("x", (20, 20, 100, 40))], text="設定", bbox=(20, 20, 100, 40),
                          translation="\U000f0001\U000f0002")
        undrawn = draw_blocks(base, [block], "en")
        self.assertEqual(undrawn, [block])
        self.assertEqual(list(base.getdata()), list(before.getdata()))


def _request_line(request_id: str, ref: str, dump: str, mode: str = "normal") -> str:
    return "\t".join([request_id, _b64(ref), _b64(dump), "200", "80", _b64("/Game/W.W"), mode]) + "\n"


def _labels_image(path: str, shade: int = 30) -> None:
    image = Image.new("RGB", (200, 80), (shade, shade, shade))
    draw = ImageDraw.Draw(image)
    draw.rectangle((22, 24, 78, 46), fill=(230, 230, 230))
    draw.rectangle((122, 24, 178, 46), fill=(230, 230, 230))
    image.save(path)


class TranslationRetryTests(unittest.TestCase):
    """IM3/IM4/IM20: a failed or partial translation is redone from the OCR lines, never by OCR."""

    LABELS = [("設定", (20, 20, 80, 50), (200, 80)), ("音量", (120, 20, 180, 50), (200, 80))]

    def _game(self, tmp: str) -> str:
        mod_dir = os.path.join(tmp, "mod")
        images = os.path.join(mod_dir, "images")
        os.makedirs(os.path.join(images, "dump"))
        _labels_image(os.path.join(images, "dump", "0000abcd_a.png"))
        with open(os.path.join(images, "requests.txt"), "w", encoding="utf-8") as fh:
            fh.write(_request_line("0000abcd_a", "/Game/A.A", "dump/0000abcd_a.png"))
        return mod_dir

    def _pass(self, mod_dir, engine, translator, clock, **kwargs):
        with patch.object(ImageProcessor, "_engines", lambda self: (engine, engine)):
            return process_requests(mod_dir, os.path.join(mod_dir, "store.json"), translator,
                                    use_store=False, clock=lambda: clock[0], log=lambda _m: None, **kwargs)

    def test_a_translator_down_twice_then_back(self):
        from uetl.translator_base import TranslatorUnavailable

        class Flaky:
            fails = 2

            def translate_all(self, entries, **_kwargs):
                if Flaky.fails:
                    Flaky.fails -= 1
                    raise TranslatorUnavailable("connection refused")
                return {entry.id: entry.source + "!" for entry in entries}

        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._game(tmp)
            engine, clock = _BoxOcr(self.LABELS), [100.0]
            payload = self._pass(mod_dir, engine, Flaky(), clock)
            entry = payload["entries"][0]
            self.assertEqual((entry["skipped_reason"], entry["output"]), ("translator unavailable", ""))
            self.assertEqual(payload["retry_at"], 130.0)
            ocr_calls = engine.calls
            clock[0] = 131.0
            payload = self._pass(mod_dir, engine, Flaky(), clock)
            self.assertEqual(payload["entries"][0]["skipped_reason"], "translator unavailable")
            self.assertEqual(payload["retry_at"], 131.0 + 120.0, "the wait grows")
            clock[0] = 400.0
            payload = self._pass(mod_dir, engine, Flaky(), clock)
            entry = payload["entries"][0]
            self.assertTrue(entry["output"] and os.path.isfile(entry["output"]))
            self.assertFalse(entry.get("retry_at"))
            self.assertEqual(engine.calls, ocr_calls, "the retries did not run the OCR")

    def test_a_partial_translation_draws_what_came_and_finishes_later(self):
        state = {"full": False}

        class Half:
            def translate_all(self, entries, **_kwargs):
                if state["full"]:
                    return {entry.id: entry.source + "!" for entry in entries}
                return {entries[0].id: entries[0].source + "!"}

        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._game(tmp)
            engine, clock = _BoxOcr(self.LABELS), [0.0]
            payload = self._pass(mod_dir, engine, Half(), clock)
            entry = payload["entries"][0]
            self.assertTrue(entry["output"])
            self.assertTrue(entry["incomplete"])
            self.assertEqual(entry["retry_at"], 30.0)
            calls = engine.calls
            state["full"] = True
            clock[0] = 31.0
            payload = self._pass(mod_dir, engine, Half(), clock)
            entry = payload["entries"][0]
            self.assertFalse(entry["incomplete"])
            self.assertFalse(entry.get("retry_at"))
            self.assertEqual(sorted(b["translation"] for b in entry["blocks"]), ["設定!", "音量!"])
            self.assertEqual(engine.calls, calls)

    def test_a_new_language_or_new_overrides_redraw_without_ocr(self):
        class Echo:
            def translate_all(self, entries, **_kwargs):
                return {entry.id: entry.source + "?" for entry in entries}

        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._game(tmp)
            engine, clock = _BoxOcr(self.LABELS), [0.0]
            self._pass(mod_dir, engine, Echo(), clock)
            calls = engine.calls
            payload = self._pass(mod_dir, engine, Echo(), clock)  # nothing changed: reused
            self.assertTrue(payload["entries"][0]["cached"])
            with open(os.path.join(mod_dir, "images", "overrides.json"), "w", encoding="utf-8") as fh:
                json.dump({"設定": "Options"}, fh)
            payload = self._pass(mod_dir, engine, Echo(), clock)
            self.assertIn("Options", [b["translation"] for b in payload["entries"][0]["blocks"]])
            payload = self._pass(mod_dir, engine, Echo(), clock, target_lang="pt-BR")
            self.assertEqual(payload["entries"][0]["lang"], "pt-BR")
            self.assertEqual(engine.calls, calls, "redrawn from the kept OCR lines")

    def test_retranslate_redraws_from_the_kept_lines(self):
        class Echo:
            def translate_all(self, entries, **_kwargs):
                return {entry.id: entry.source + "?" for entry in entries}

        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = self._game(tmp)
            engine, clock = _BoxOcr(self.LABELS), [0.0]
            self._pass(mod_dir, engine, Echo(), clock)
            calls = engine.calls
            self._pass(mod_dir, engine, Echo(), clock, force=True, only_existing=True)
            self.assertEqual(engine.calls, calls)

    def test_a_deep_scan_of_a_texture_without_text_is_answered_once(self):
        import numpy as np

        class Nothing:
            calls = 0

            def read(self, image):
                Nothing.calls += 1
                return OcrResult(lines=[], width=image.width, height=image.height)

        array = np.zeros((1080, 1920, 3), np.uint8)
        array[100:300, 100:300] = np.random.default_rng(1).integers(0, 255, (200, 200, 3))
        processor = ImageProcessor("ja", "en", translator=None, store=None)
        processor._triage = processor._final = Nothing()
        with tempfile.TemporaryDirectory() as tmp:
            source = os.path.join(tmp, "bg.png")
            Image.fromarray(array, "RGB").save(source)
            result = processor.process(source, os.path.join(tmp, "out.png"), deep=True)
        self.assertEqual(result.skipped_reason, "no source text")
        self.assertLess(Nothing.calls, 8, "flat tiles are not read")


class OnePngPerTextureTests(unittest.TestCase):
    """IM8 and IM24: one PNG per texture; a normal dump does not undo a deep result."""

    def test_normal_then_deep_then_normal(self):
        calls: list[str] = []

        def fake(self, path, output, **kwargs):
            calls.append(kwargs.get("deep"))
            Image.new("RGBA", (8, 8), (1, 2, 3, 255)).save(output)
            return ImageResult(path, output, 200, 80, [], 1, 1, lines=[line("設定", (1, 1, 9, 9))],
                               work_side=2048)

        with tempfile.TemporaryDirectory() as tmp:
            mod_dir = os.path.join(tmp, "mod")
            images = os.path.join(mod_dir, "images")
            os.makedirs(os.path.join(images, "dump"))
            requests = os.path.join(images, "requests.txt")

            def add(request_id, shade, mode="normal"):
                _labels_image(os.path.join(images, "dump", request_id + ".png"), shade)
                with open(requests, "a", encoding="utf-8") as fh:
                    fh.write(_request_line(request_id, "/Game/A.A", f"dump/{request_id}.png", mode))

            def lap():
                with patch.object(ImageProcessor, "process", fake):
                    return process_requests(mod_dir, os.path.join(mod_dir, "s.json"), None,
                                            use_store=False, log=lambda _m: None)

            add("0000abcd_a", 30)
            lap()
            add("0000abcd_deep_a", 31, "deep")
            payload = lap()
            self.assertEqual(payload["entries"][0]["mode"], "deep")
            add("0000abcd_a", 32)
            payload = lap()
            self.assertEqual(calls, [False, True], "the normal dump did not replace the deep result")
            self.assertEqual(payload["entries"][0]["mode"], "deep")
            pngs = sorted(name for name in os.listdir(os.path.join(images, "dst")) if name.endswith(".png"))
            self.assertEqual(pngs, ["0000abcd_a.png"])
            leftovers = [name for name in os.listdir(os.path.join(images, "dst")) if name.endswith(".tmp")]
            self.assertEqual(leftovers, [])

    def test_saving_is_atomic_and_there_is_no_preview(self):
        from uetl.image_pipeline import save_png

        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "out.png")
            save_png(Image.new("RGBA", (4, 4)), target)
            self.assertEqual(os.listdir(tmp), ["out.png"])

    def test_requests_txt_keeps_the_newest_line_of_each_texture(self):
        from uetl.image_translate import compact_requests

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "requests.txt")
            with open(path, "w", encoding="utf-8") as fh:
                for index in range(100):
                    ref = "/Game/A.A" if index % 2 else "/Game/B.B"
                    fh.write(_request_line(f"{index:08x}_x", ref, f"dump/{index}.png"))
            self.assertTrue(compact_requests(path))
            kept = parse_requests(path)
            self.assertEqual([(r.ref, r.id) for r in kept],
                             [("/Game/B.B", "00000062_x"), ("/Game/A.A", "00000063_x")])
            self.assertFalse(compact_requests(path), "nothing more to drop")
