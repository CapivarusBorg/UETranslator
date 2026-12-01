"""Number templates: one translation for every value of a changing number.

No game, no AI. Covers uetl/numbers.py, the sample-number round trip every
translator goes through (translator_base), what export_cache writes for a
template the translator could not keep, and that main.lua and numbers.py agree
on what a number is (the template the mod asks for must be the one the store holds).
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import bridge, numbers  # noqa: E402
from uetl.store import STATUS_FAILED, STATUS_TRANSLATED, Store  # noqa: E402
from uetl.translator_base import BaseTranslator  # noqa: E402

MAIN_LUA = os.path.join(ROOT, "ue4ss", "uetl_translator", "scripts", "main.lua")


class Scripted(BaseTranslator):
    """Answers with a function of the text it receives; records what it was sent."""

    def __init__(self, answer, **kwargs):
        super().__init__(**kwargs)
        self.answer = answer
        self.sent: list[str] = []

    def _translate_items(self, items, context):
        self.sent.extend(it["source"] for it in items)
        return {it["id"]: self.answer(it["source"]) for it in items}


class SplitTests(unittest.TestCase):
    def test_every_run_of_digits_becomes_a_placeholder(self):
        self.assertEqual(numbers.split("所持金：1,280 G"), ("所持金：{0} G", ["1,280"]))
        self.assertEqual(numbers.split("HP 5/30"), ("HP {0}/{1}", ["5", "30"]))
        self.assertEqual(numbers.split("残り３.５秒"), ("残り{0}秒", ["３.５"]))

    def test_a_separator_belongs_to_the_number_only_between_digits(self):
        self.assertEqual(numbers.split("1, 2."), ("{0}, {1}.", ["1", "2"]))

    def test_no_number_or_braces_is_not_a_template(self):
        self.assertEqual(numbers.split("開く"), (None, []))
        self.assertEqual(numbers.split("{0}は1個"), (None, []))

    def test_placeholders_only_recognize_what_split_writes(self):
        self.assertEqual(numbers.placeholders("所持金：{0} G"), [0])
        self.assertEqual(numbers.placeholders("{0}/{1}"), [0, 1])
        self.assertEqual(numbers.placeholders("{1}/{0}"), [])  # split writes them in order
        self.assertEqual(numbers.placeholders("{0} of 3"), [])  # a digit outside a placeholder
        self.assertEqual(numbers.placeholders("plain"), [])

    def test_fill_and_retemplate(self):
        self.assertEqual(numbers.fill("Gold: {0} G", ["7"]), "Gold: 7 G")
        self.assertEqual(numbers.fill("{1} of {0}", ["3", "9"]), "9 of 3")
        self.assertEqual(numbers.retemplate("Gold: 12 G", ["12"]), "Gold: {0} G")
        self.assertEqual(numbers.retemplate("34 of 12", ["12", "34"]), "{1} of {0}")
        self.assertEqual(numbers.retemplate("１２ gold", ["12"]), "{0} gold")
        self.assertIsNone(numbers.retemplate("December", ["12"]))  # lost
        self.assertIsNone(numbers.retemplate("12 of 12", ["12"]))  # twice
        self.assertIsNone(numbers.retemplate("12 and 5", ["12"]))  # an extra number

    def test_valid_target(self):
        self.assertTrue(numbers.valid_target("所持金：{0} G", "Gold: {0} G"))
        self.assertFalse(numbers.valid_target("所持金：{0} G", "Gold"))
        self.assertFalse(numbers.valid_target("{0}/{1}", "{0}/{0}"))
        self.assertTrue(numbers.valid_target("開く", "Open"))


class TranslatorRoundTripTests(unittest.TestCase):
    def test_a_template_is_sent_with_sample_numbers_and_comes_back_as_a_template(self):
        tr = Scripted(lambda s: s.replace("所持金：", "Gold: "))
        got = tr.translate_batch([{"id": "a", "source": "所持金：{0} G"}, {"id": "b", "source": "開く"}])
        self.assertEqual(got["a"], "Gold: {0} G")
        self.assertNotIn("{", "".join(tr.sent))  # no backend ever sees a placeholder

    def test_a_template_whose_numbers_did_not_survive_gets_no_translation(self):
        tr = Scripted(lambda s: "December" if "月" in s else "Open")
        got = tr.translate_batch([{"id": "m", "source": "{0}月"}, {"id": "o", "source": "開く"}])
        self.assertNotIn("m", got)
        self.assertEqual(got["o"], "Open")

    def test_split_lines_and_templates_work_together(self):
        tr = Scripted(lambda s: s.replace("残り", "Left ").replace("秒", "s"), split_lines=True)
        got = tr.translate_batch([{"id": "t", "source": "残り{0}秒\n残り{1}秒"}])
        self.assertEqual(got["t"], "Left {0}s\nLeft {1}s")

    def test_a_refused_template_counts_as_a_rejection_in_translate_all(self):
        store = Store("unused.json")
        store.ensure("{0}月")
        refused: set[str] = set()
        Scripted(lambda s: "December").translate_all(store.pending(), rejected=refused)
        self.assertEqual(refused, set(store.entries))


class ExportTests(unittest.TestCase):
    def test_a_failed_template_goes_to_the_cache_as_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(os.path.join(tmp, "translations.json"))
            for text in ("所持金：{0} G", "{0}月", "壊れた"):
                store.ensure(text)
            ids = {e.source: e.id for e in store.entries.values()}
            store.set_translation(ids["所持金：{0} G"], "Gold: {0} G")
            store.entries[ids["{0}月"]].status = STATUS_FAILED
            store.entries[ids["壊れた"]].status = STATUS_FAILED
            before = bridge.cache_digest(store)
            bridge.export_cache(store, tmp)
            with open(os.path.join(tmp, "cache.lua"), encoding="utf-8") as fh:
                lua = fh.read()
            self.assertIn('["所持金：{0} G"] = "Gold: {0} G",', lua)
            self.assertIn('["{0}月"] = false,', lua)
            self.assertNotIn("壊れた", lua)  # a failed plain text is not a template: nothing to say
            store.entries[ids["{0}月"]].status = STATUS_TRANSLATED
            store.entries[ids["{0}月"]].target = "Month {0}"
            self.assertNotEqual(bridge.cache_digest(store), before)


class LuaAgreesWithPythonTests(unittest.TestCase):
    SAMPLES = [
        "所持金：1,280 G", "HP 5/30", "残り３.５秒", "1, 2.", "第12章", "Lv.99", "v1.2.3", "１，２３４",
        "12月25日 23:59", "開く", "{0}は1個", "-8", "3.", ".5", "ダメージ 1,2,3", "x2倍", "",
    ]

    def test_main_lua_builds_the_same_templates(self):
        try:
            from lupa import LuaRuntime  # noqa: PLC0415
        except ImportError:
            self.skipTest("lupa not installed")
        with open(MAIN_LUA, encoding="utf-8") as fh:
            src = fh.read()
        found = re.search(r"local function is_digit_cp.*?\nlocal function fill_template", src, re.S)
        self.assertIsNotNone(found, "number_template not found in main.lua")
        code = found.group(0)[: -len("local function fill_template")] + "return number_template"
        lua = LuaRuntime()
        number_template = lua.execute(code)
        for text in self.SAMPLES:
            template, values = numbers.split(text)
            got = lua.eval("function(f, s) local t, v = f(s); return t, v end")(number_template, text)
            lua_template = got[0] if isinstance(got, tuple) else got
            self.assertEqual(lua_template, template, text)
            if template:
                lua_values = list(got[1].values())
                # the mod shows ASCII digits; the template is what must match
                self.assertEqual(lua_values, [v.translate(numbers._FULLWIDTH) for v in values], text)


class MarkupTests(unittest.TestCase):
    """The game's markup (<tag>, {name}, %d) has to come back in the translation (T2)."""

    TEXT = '<Red>危険</>：<img id="ButtonA"/> 続ける {name}さん %d個'

    class Fake(BaseTranslator):
        def __init__(self, answer, whole_first=True):
            super().__init__()
            self.answer = answer
            self.markers_whole_first = whole_first
            self.calls = []

        def _translate_items(self, items, context):
            self.calls.append([it["source"] for it in items])
            return {it["id"]: self.answer(it["source"]) for it in items}

    def run_one(self, tr, text=None):
        rejected = set()
        entry = SimpleNamespace(id="a", source=text or self.TEXT)
        return tr.translate_all([entry], rejected=rejected), rejected, tr

    def test_what_counts_as_markup(self):
        from uetl.translator_base import markers  # noqa: PLC0415

        self.assertEqual(markers(self.TEXT), ["<Red>", "</>", '<img id="ButtonA"/>', "{name}", "%d"])
        self.assertEqual(markers("<重要>な話 {0} 50%で"), [], "<重要>, {0} and a lone % are not markup")
        self.assertEqual(markers("</Bold> %5.2f %s"), ["</Bold>", "%5.2f", "%s"])

    def test_a_translation_that_keeps_the_markup_is_kept(self):
        def keep(src):
            return src.replace("危険", "Danger").replace("続ける", "Continue").replace("さん", "").replace("個", " items")
        out, rejected, tr = self.run_one(self.Fake(keep))
        self.assertEqual(out["a"], '<Red>Danger</>：<img id="ButtonA"/> Continue {name} %d items')
        self.assertEqual(rejected, set())
        self.assertEqual(len(tr.calls), 1, "one request, the text whole")

    def test_lost_markup_goes_again_in_pieces(self):
        pieces = {"危険": "Danger", "：": "：", "続ける": "Continue", "さん": "san", "個": "items"}

        def drops_tags(src):
            return pieces.get(src, "Danger: Continue san items")  # the whole text loses every marker

        out, rejected, tr = self.run_one(self.Fake(drops_tags))
        self.assertEqual(out["a"], '<Red>Danger</>：<img id="ButtonA"/> Continue {name}san %ditems')
        self.assertEqual(rejected, set())
        self.assertEqual(len(tr.calls), 2, "the whole text, then its pieces")

    def test_markup_lost_twice_is_no_translation_and_counts_as_refused(self):
        out, rejected, _tr = self.run_one(self.Fake(lambda src: "%s broken " + src.replace("<", "")))
        self.assertNotIn("a", out)
        self.assertEqual(rejected, {"a"})

    def test_an_engine_that_garbles_markup_goes_straight_in_pieces(self):
        tr = self.Fake(lambda src: "T(" + src + ")", whole_first=False)
        out, _rejected, _tr = self.run_one(tr)
        self.assertEqual(len(tr.calls), 1)
        self.assertNotIn(self.TEXT, tr.calls[0], "the whole text is never sent")
        self.assertTrue(out["a"].startswith("<Red>T(危険)</>"), out)

    def test_text_without_markup_takes_the_usual_path(self):
        tr = self.Fake(lambda src: "EN " + src, whole_first=False)
        out, _rejected, _tr = self.run_one(tr, "<重要>な話")
        self.assertEqual(out["a"], "EN <重要>な話")
        self.assertEqual(tr.calls, [["<重要>な話"]])


class SourceRuleAgreesTests(unittest.TestCase):
    """'Is this source text?' is one rule in main.lua and in uetl/source_text.py (M4)."""

    SAMPLES = [
        "", "設定", "戻", "円", "高", "はい", "｢OK｣", "ｶﾀｶﾅ", "HP 回復", "Version 中", "Press A ボタン",
        "Press 「開く」 to open the door now", 'Both buttons use the same source word ("Open"/「開く」).',
        "开始游戏", "开", "開始する", "게임 시작", "실시간", "OK", "Start Game", "A", "Lv.99", "所持金：{0} G",
        "豈", "한", "ab 中文", "settings 設定", "ーー", "・", "x" * 9 + "設定",
    ]
    LANGS = ["ja", "zh-CN", "zh-TW", "ko", "en", "fr"]

    def lua_rule(self):
        try:
            from lupa import LuaRuntime  # noqa: PLC0415
        except ImportError:
            self.skipTest("lupa not installed")
        with open(MAIN_LUA, encoding="utf-8") as fh:
            src = fh.read()
        found = re.search(r"local function count_scripts.*?\n-- Some widgets", src, re.S)
        self.assertIsNotNone(found, "the source rule was not found in main.lua")
        code = found.group(0)[: -len("-- Some widgets")] + "return source_text_rule"
        lua = LuaRuntime()
        return lua.execute(code)

    def test_main_lua_and_python_agree(self):
        from uetl import source_text  # noqa: PLC0415

        rule = self.lua_rule()
        differ = []
        for lang in self.LANGS:
            for text in self.SAMPLES:
                py = source_text.is_source_text(text, lang)
                lua = bool(rule(text, lang))
                if py != lua:
                    differ.append((lang, text, py, lua))
        self.assertEqual(differ, [])

    def test_one_rule_for_widgets_combos_and_images(self):
        # M4.2: no second rule for a lone ideogram (the old single_ideogram / single switch)
        import inspect  # noqa: PLC0415

        from uetl import source_text  # noqa: PLC0415

        self.assertEqual(list(inspect.signature(source_text.is_source_text).parameters), ["text", "source_lang"])
        with open(MAIN_LUA, encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotRegex(src, r"is_source_text\([^)]*,\s*true\)", "combo_option_text has no exception")

    def test_the_cases_of_the_audit(self):
        from uetl import ocr, source_text  # noqa: PLC0415

        self.assertFalse(source_text.is_source_text("｢OK｣", "ja"), "half-width brackets are not kana")
        self.assertTrue(source_text.is_source_text("ｶﾀｶﾅ", "ja"), "half-width katakana is")
        self.assertFalse(ocr.is_source_text("Press 「開く」 to open the door now", "ja"),
                         "an English sentence that quotes a Japanese word is not Japanese (B5 on the Python side)")
        for text in ("戻", "円", "力", "高"):  # M4.2: a one-kanji label counts everywhere
            self.assertTrue(ocr.is_source_text(text, "ja"), text)
            self.assertTrue(source_text.is_source_text(text, "ja"), text)
        self.assertFalse(source_text.is_source_text("開始する", "zh-CN"), "kana is not Chinese")


if __name__ == "__main__":
    unittest.main(verbosity=1)
