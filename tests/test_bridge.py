"""Shared-state rules between the bridge, the GUI, the CLI and the image worker.

No game, no AI and no Lua runtime needed. Each test pins down a bug that used
to happen when several writers touched the same files:

* translations.json edited in the GUI while a bridge runs (edits were lost);
* cache.lua versions colliding when two writers export in the same second;
* images/cache.lua rewritten on every poll (the game re-imported every PNG);
* the image worker saving a stale copy of translations.json;
* settings.lua carrying the profile's source language to the mod.
"""
from __future__ import annotations

import base64
import collections
import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import bridge, config, fileio, profiles  # noqa: E402
from uetl.image_pipeline import TextBlock, translate_blocks  # noqa: E402
from uetl.store import STATUS_FAILED, STATUS_TRANSLATED, Store, StoreError, make_id, store_lock  # noqa: E402


def write_pending(mod_dir: str, *texts: str, mode: str = "a") -> None:
    with open(os.path.join(mod_dir, bridge.PENDING), mode, encoding="ascii", newline="\n") as fh:
        for text in texts:
            fh.write(base64.b64encode(text.encode("utf-8")).decode("ascii") + "\n")


def _gui_api_source() -> str:
    """The text of the whole ``uetl/gui/api`` package (the Api used to be one file, ``api.py``)."""
    folder = os.path.join(ROOT, "uetl", "gui", "api")
    parts = []
    for name in sorted(os.listdir(folder)):
        if name.endswith(".py"):
            with open(os.path.join(folder, name), encoding="utf-8") as fh:
                parts.append(fh.read())
    return "\n".join(parts)


class FakeTranslator:
    """Translates by prefixing; can run a hook while it 'thinks'."""

    def __init__(self, during=None):
        self.during = during
        self.calls = 0

    def translate_all(self, entries, on_progress=None, ignore_limit=False, rejected=None):
        entries = list(entries)
        self.calls += 1
        if self.during:
            self.during(entries)
        return {e.id: f"EN:{e.source}" for e in entries}


class RefusingTranslator(FakeTranslator):
    """Answers every text but "x", which it refuses without an error."""

    def translate_all(self, entries, on_progress=None, ignore_limit=False, rejected=None):
        entries = list(entries)
        self.calls += 1
        if rejected is not None:
            rejected.update(e.id for e in entries if e.source == "x")
        return {e.id: f"EN:{e.source}" for e in entries if e.source != "x"}


class OfflineTranslator(FakeTranslator):
    """The server is down: nothing comes back and nothing is a refusal."""

    def translate_all(self, entries, on_progress=None, ignore_limit=False, rejected=None):
        self.calls += 1
        return {}


class StoreLockingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "translations.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_edit_serializes_writers(self):
        with Store.edit(self.path) as store:
            store.ensure("seed")

        def add(prefix):
            for index in range(15):
                with Store.edit(self.path) as store:
                    store.ensure(f"{prefix}{index}")

        threads = [threading.Thread(target=add, args=(p,)) for p in "abc"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(Store.load(self.path).entries), 1 + 45)

    def test_lock_blocks_other_processes(self):
        code = (
            "import sys, time; sys.path.insert(0, sys.argv[1]);"
            "from uetl.store import store_lock\n"
            "with store_lock(sys.argv[2]):\n"
            "    print('locked', flush=True); time.sleep(1.5)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", code, ROOT, self.path],
            stdout=subprocess.PIPE, text=True, encoding="utf-8",
        )
        try:
            self.assertEqual(proc.stdout.readline().strip(), "locked")
            with self.assertRaises(TimeoutError):
                with store_lock(self.path, timeout=0.3):
                    pass
        finally:
            proc.wait(timeout=10)
            proc.stdout.close()
        with store_lock(self.path, timeout=2):
            pass

    def other_thread_can_lock(self, path, timeout=0.3) -> bool:
        result: list[bool] = []

        def attempt():
            try:
                with store_lock(path, timeout=timeout):
                    result.append(True)
            except TimeoutError:
                result.append(False)

        thread = threading.Thread(target=attempt)
        thread.start()
        thread.join(timeout=10)
        return result == [True]

    def test_the_lock_can_be_taken_again_by_the_thread_that_holds_it(self):
        started = time.time()
        with store_lock(self.path, timeout=1.0):
            with store_lock(self.path, timeout=1.0):
                with store_lock(self.path, timeout=1.0):
                    pass
        self.assertLess(time.time() - started, 0.9, "nested must not wait for a timeout")

    def test_a_nested_lock_does_not_release_the_outer_one(self):
        with store_lock(self.path):
            with store_lock(self.path):
                self.assertFalse(self.other_thread_can_lock(self.path), "held by the inner block")
            self.assertFalse(self.other_thread_can_lock(self.path), "still held by the outer block")
        self.assertTrue(self.other_thread_can_lock(self.path), "free once the outermost block ends")

    def test_a_non_reentrant_lock_refuses_the_thread_that_holds_it(self):
        with store_lock(self.path):
            with self.assertRaises(TimeoutError):
                with store_lock(self.path, timeout=0, reentrant=False):
                    pass
        with store_lock(self.path, timeout=0, reentrant=False):  # free again
            with self.assertRaises(TimeoutError):
                with store_lock(self.path, timeout=0, reentrant=False):
                    pass
            with store_lock(self.path):  # the default stays reentrant
                pass

    def test_the_same_file_written_two_ways_is_one_lock(self):
        other_spelling = os.path.join(self.tmp.name, "sub", "..", "translations.json")
        started = time.time()
        with store_lock(self.path, timeout=1.0):
            with store_lock(other_spelling, timeout=1.0):
                pass
        self.assertLess(time.time() - started, 0.9)

    def test_nested_locks_on_different_files_are_independent(self):
        other = os.path.join(self.tmp.name, "other.json")
        with store_lock(self.path):
            with store_lock(other):
                self.assertFalse(self.other_thread_can_lock(other))
            self.assertTrue(self.other_thread_can_lock(other))
            self.assertFalse(self.other_thread_can_lock(self.path))

    def test_an_error_inside_a_nested_block_still_releases_everything(self):
        with self.assertRaises(ValueError):
            with store_lock(self.path):
                with store_lock(self.path):
                    raise ValueError("boom")
        self.assertTrue(self.other_thread_can_lock(self.path))
        with store_lock(self.path, timeout=0.5):  # and this thread can take it again
            pass

    def test_nested_store_edit_shares_the_outer_copy_and_loses_nothing(self):
        with Store.edit(self.path) as outer:
            outer.ensure("外")
            with Store.edit(self.path) as inner:
                self.assertIs(inner, outer)
                inner.ensure("内")
            outer.ensure("外2")
        sources = {entry.source for entry in Store.load(self.path).entries.values()}
        self.assertEqual(sources, {"外", "内", "外2"})
        self.assertTrue(self.other_thread_can_lock(self.path))

    def test_an_error_in_a_nested_store_edit_saves_nothing(self):
        with Store.edit(self.path) as seed:
            seed.ensure("元")
        with self.assertRaises(ValueError):
            with Store.edit(self.path) as outer:
                outer.ensure("捨てる")
                with Store.edit(self.path):
                    raise ValueError("boom")
        self.assertEqual({e.source for e in Store.load(self.path).entries.values()}, {"元"})
        with Store.edit(self.path) as fresh:  # and the next edit starts from the file again
            self.assertEqual({e.source for e in fresh.entries.values()}, {"元"})

    def test_apply_results_keeps_newer_edits(self):
        with Store.edit(self.path) as store:
            store.ensure("一")
            store.ensure("二")
        one, two = make_id("一"), make_id("二")
        expected = {one: "", two: ""}
        with Store.edit(self.path) as store:  # someone edits "二" meanwhile
            store.set_translation(two, "Two (manual)")
        with Store.edit(self.path) as store:
            applied = store.apply_results({one: "One", two: "Two (AI)"}, expected)
        self.assertEqual(applied, 1)
        final = Store.load(self.path)
        self.assertEqual(final.entries[one].target, "One")
        self.assertEqual(final.entries[two].target, "Two (manual)")

    def test_changed_on_disk(self):
        with Store.edit(self.path) as store:
            store.ensure("x")
        snapshot = Store.load(self.path)
        self.assertFalse(snapshot.changed_on_disk())
        time.sleep(0.02)
        with Store.edit(self.path) as store:
            store.ensure("y")
        self.assertTrue(snapshot.changed_on_disk())


class FailedEntryTests(unittest.TestCase):
    """A text the AI keeps refusing becomes "failed" and leaves the queue (N3, N10)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "translations.json")
        with Store.edit(self.path) as store:
            store.ensure("x")
            store.ensure("y")
        self.x, self.y = make_id("x"), make_id("y")
        self.expected = {self.x: "", self.y: ""}

    def tearDown(self):
        self.tmp.cleanup()

    def reject(self, ids, expected=None, **kwargs) -> int:
        with Store.edit(self.path) as store:
            return store.record_rejected(ids, self.expected if expected is None else expected, **kwargs)

    def test_three_rejections_mark_the_entry_as_failed_and_take_it_out_of_the_queue(self):
        self.assertEqual([self.reject([self.x]) for _ in range(3)], [0, 0, 1])
        store = Store.load(self.path)
        entry = store.entries[self.x]
        self.assertEqual((entry.status, entry.attempts, entry.target), (STATUS_FAILED, 3, ""))
        self.assertIn("3", entry.note)
        self.assertEqual([e.id for e in store.pending()], [self.y])
        stats = store.stats()
        self.assertEqual((stats["failed"], stats["pending"]), (1, 1))

    def test_two_rejections_keep_the_entry_in_the_queue(self):
        self.reject([self.x])
        self.reject([self.x])
        store = Store.load(self.path)
        self.assertEqual(store.entries[self.x].attempts, 2)
        self.assertEqual(store.entries[self.x].status, "new")
        self.assertEqual({e.id for e in store.pending()}, {self.x, self.y})

    def test_max_attempts_is_a_parameter(self):
        self.assertEqual(self.reject([self.x], max_attempts=1), 1)
        self.assertEqual(Store.load(self.path).entries[self.x].status, STATUS_FAILED)

    def test_a_translation_written_by_hand_clears_the_failure(self):
        for _ in range(3):
            self.reject([self.x])
        with Store.edit(self.path) as store:
            store.set_translation(self.x, "Hello")
        store = Store.load(self.path)
        entry = store.entries[self.x]
        self.assertEqual((entry.status, entry.attempts, entry.target), (STATUS_TRANSLATED, 0, "Hello"))
        self.assertEqual(store.translations(), {"x": "Hello"})
        self.assertEqual(store.stats()["failed"], 0)

    def test_an_entry_translated_meanwhile_is_not_counted(self):
        with Store.edit(self.path) as store:
            store.set_translation(self.x, "manual")
        self.assertEqual([self.reject([self.x], max_attempts=1) for _ in range(2)], [0, 0])
        entry = Store.load(self.path).entries[self.x]
        self.assertEqual((entry.status, entry.attempts, entry.target), (STATUS_TRANSLATED, 0, "manual"))

    def test_an_unknown_id_or_one_outside_the_work_is_ignored(self):
        self.assertEqual(self.reject(["nope", self.y], expected={self.x: ""}, max_attempts=1), 0)
        self.assertEqual(Store.load(self.path).entries[self.y].attempts, 0)

    def test_retry_failed_puts_entries_back_in_the_queue(self):
        for _ in range(3):
            self.reject([self.x, self.y])
        with Store.edit(self.path) as store:
            self.assertEqual(store.retry_failed([self.x]), 1)
        store = Store.load(self.path)
        self.assertEqual((store.entries[self.x].status, store.entries[self.x].attempts), ("new", 0))
        self.assertEqual(store.entries[self.x].note, "")
        self.assertEqual([e.id for e in store.pending()], [self.x])
        with Store.edit(self.path) as store:
            self.assertEqual(store.retry_failed(), 1)  # no ids: every failed one
            self.assertEqual(store.retry_failed(), 0)
        self.assertEqual({e.id for e in Store.load(self.path).pending()}, {self.x, self.y})

    def test_a_store_written_before_attempts_existed_loads(self):
        old_id = make_id("あ")
        old = {"meta": {}, "entries": [{"id": old_id, "source": "あ", "target": "", "status": "new"}]}
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(old, fh)
        entry = Store.load(self.path).entries[old_id]
        self.assertEqual(entry.attempts, 0)
        with Store.edit(self.path) as store:
            store.record_rejected([old_id], {old_id: ""})
        self.assertEqual(Store.load(self.path).entries[old_id].attempts, 1)

    def test_an_id_that_is_not_hex12_is_recalculated(self):
        # The id goes into the page (data-id); a third-party file must not choose it.
        bad = {"meta": {}, "entries": [
            {"id": "\"><img src=x onerror=alert(1)>", "source": "あ", "target": "", "status": "new"},
            {"id": "a1", "source": "い", "target": "", "status": "new"},
        ]}
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(bad, fh)
        store = Store.load(self.path)
        self.assertEqual({e.id for e in store.entries.values()}, {make_id("あ"), make_id("い")})


class StoreOrderAndFormTests(unittest.TestCase):
    """T6: the order of arrival inside one second; T7: a spacing variant is the same text."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "translations.json")

    def test_texts_of_the_same_second_leave_pending_in_the_order_they_came(self):
        texts = ["設定", "続ける", "戻る", "はい", "いいえ"]
        with mock.patch("uetl.store.utcnow", return_value="2026-11-25T10:00:00Z"):
            with Store.edit(self.path) as store:
                for text in texts:
                    store.ensure(text)
        self.assertEqual([e.source for e in Store.load(self.path).pending()], texts)
        with Store.edit(self.path) as store:
            store.ensure("新しい")
        self.assertEqual(Store.load(self.path).entries[make_id("新しい")].seq, 6)

    def test_an_old_store_without_seq_and_with_occurrences_loads_and_saves(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump({"entries": [{"id": make_id("a"), "source": "a", "occurrences": 1, "first_seen": "x"}]}, fh)
        with Store.edit(self.path) as store:
            self.assertEqual(store.entries[make_id("a")].seq, 0)
            store.ensure("b")
        with open(self.path, encoding="utf-8") as fh:
            raw = json.load(fh)["entries"]
        self.assertNotIn("occurrences", raw[0])
        self.assertEqual(sorted(e["seq"] for e in raw), [0, 1])

    def test_the_same_text_with_other_spacing_is_one_entry(self):
        with Store.edit(self.path) as store:
            self.assertTrue(store.ensure("こんにちは"))
            self.assertFalse(store.ensure("こんにちは "))
            self.assertFalse(store.ensure(" こんにちは\r\n"))
            self.assertTrue(store.ensure("こんにちは。"))
        store = Store.load(self.path)
        self.assertEqual(len(store.entries), 2)
        self.assertFalse(store.ensure("​こんにちは"), "after a reload too")
        store.remove([make_id("こんにちは")])
        self.assertTrue(store.ensure("こんにちは "), "the form is free again once its entry is gone")

    def test_python_normalize_agrees_with_main_lua(self):
        try:
            from lupa import LuaRuntime  # noqa: PLC0415
        except ImportError:
            self.skipTest("lupa not installed")
        from uetl.store import normalize  # noqa: PLC0415

        with open(os.path.join(ROOT, "ue4ss", "uetl_translator", "scripts", "main.lua"), encoding="utf-8") as fh:
            src = fh.read()
        found = re.search(r"local ZWSP = .*?\nlocal function normalize.*?\nend\n", src, re.S)
        self.assertIsNotNone(found)
        lua = LuaRuntime()
        lua.execute("utf8 = utf8 or {}; if not utf8.char then utf8.char = function(c) "
                    "return string.char(0xE2, 0x80, 0x8B) end end")
        lua_normalize = lua.execute(found.group(0) + "return normalize")
        samples = ["  こんにちは  ", "a\r\nb\rc", "​はい​", "a \t  b", "\tx\n", "全角　空白", "", "  "]
        for text in samples:
            self.assertEqual(lua_normalize(text), normalize(text), repr(text))


class BrokenConfigTests(unittest.TestCase):
    """C3: a broken uetl.config.json is one line and code 2, and the file is never rewritten."""

    BROKEN = {
        "a comma missing": b'{"current": "a" "games": {}}',
        "empty (0 bytes)": b"",
        "valid JSON that is not an object": b"[]",
        "games is a list": json.dumps({"games": []}).encode(),
        "a game that is not an object": json.dumps({"current": "a", "games": {"a": "x"}}).encode(),
        "api is null": json.dumps({"api": None, "games": {}}).encode(),
        "not UTF-8": b'{"current": "\xff"}',
    }

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "uetl.config.json")
        from uetl import cli  # noqa: PLC0415

        patcher = mock.patch.object(cli, "CONFIG_PATH", self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_main(self, *argv):
        from uetl import cli  # noqa: PLC0415

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cli.main(list(argv))
        return code, out.getvalue()

    def test_each_broken_file_is_one_line_and_stays_as_it_was(self):
        for label, raw in self.BROKEN.items():
            with self.subTest(label):
                with open(self.path, "wb") as fh:
                    fh.write(raw)
                for argv in (["games"], ["use", "a"]):
                    code, text = self.run_main(*argv)
                    self.assertEqual(code, 2, text)
                    lines = [line for line in text.splitlines() if line.strip()]
                    self.assertEqual(len(lines), 1, text)
                    self.assertIn("uetl.config.json", lines[0])
                    with open(self.path, "rb") as fh:
                        self.assertEqual(fh.read(), raw, "the file is never rewritten")

    def test_the_place_of_a_json_error_is_given(self):
        with open(self.path, "wb") as fh:
            fh.write(b'{\n  "current": "a"\n  "games": {}\n}')
        with self.assertRaises(config.ConfigError) as caught:
            config.load(self.path)
        self.assertIn("line 3 column 3", str(caught.exception))

    def test_a_byte_order_mark_is_fine(self):
        with open(self.path, "wb") as fh:
            fh.write(b"\xef\xbb\xbf" + json.dumps({"current": "", "games": {}}).encode())
        code, _text = self.run_main("games")
        self.assertEqual(code, 0)

    def test_the_gui_answers_one_line_too(self):
        from uetl.gui.api import Api  # noqa: PLC0415

        with open(self.path, "wb") as fh:
            fh.write(b"[]")
        api = Api(config_path=self.path)
        answer = api.get_settings()
        self.assertFalse(answer["ok"])
        self.assertIn("uetl.config.json", answer["error"])


class SetupLikeAddGameTests(unittest.TestCase):
    """C10 / C13 / C15: ``uetl.py setup`` follows the rules of the interface's "Add game"."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_path = os.path.join(self.tmp.name, "uetl.config.json")
        from uetl import cli  # noqa: PLC0415

        self.cli = cli
        self.real_install = cli.installer.install
        for patcher in (mock.patch.object(cli, "CONFIG_PATH", self.cfg_path),
                        mock.patch.object(cli.installer, "install", return_value=0)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def game(self, root, project):
        win64 = os.path.join(self.tmp.name, root, project, "Binaries", "Win64")
        os.makedirs(win64, exist_ok=True)
        exe = os.path.join(win64, f"{project}-Win64-Shipping.exe")
        with open(exe, "wb") as fh:
            fh.write(b"MZ" + b"\0" * (3 * 1024 * 1024))
        return exe

    def setup(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = self.cli.main(["setup", *argv])
        return code, out.getvalue()

    def games(self):
        if not os.path.isfile(self.cfg_path):
            return {}
        return config.load(self.cfg_path).get("games") or {}

    def test_a_launcher_given_as_exe_becomes_the_game_binary(self):
        real = self.game("Lib", "Sakura")
        launcher = os.path.join(self.tmp.name, "Lib", "Sakura.exe")
        with open(launcher, "wb") as fh:
            fh.write(b"MZ" + b"\0" * 1024)
        code, text = self.setup("--game-dir", os.path.join(self.tmp.name, "Lib"), "--exe", launcher)
        self.assertEqual(code, 0, text)
        game = self.games()["sakura"]
        self.assertEqual(os.path.normcase(game["game_exe"]), os.path.normcase(real))
        self.assertEqual(game["process"], "Sakura-Win64-Shipping.exe")
        self.assertEqual(os.path.normcase(game["launcher_exe"]), os.path.normcase(launcher))

    def test_the_name_always_becomes_a_safe_slug(self):
        for n, (name, slug) in enumerate((("My Game", "my-game"), ("..\\..\\outside", "outside"), ("a/b", "a-b"))):
            with self.subTest(name=name):
                self.game(f"A{n}", f"Alpha{n}")  # one game per name: the same .exe keeps its profile
                code, text = self.setup("--game-dir", os.path.join(self.tmp.name, f"A{n}"), "--name", name)
                self.assertEqual(code, 0, text)
                self.assertIn(slug, self.games())
                self.assertEqual(self.games()[slug]["store"], f"profiles/{slug}/translations.json")
        self.game("A9", "Alpha9")
        code, text = self.setup("--game-dir", os.path.join(self.tmp.name, "A9"), "--name", "con")
        self.assertEqual(code, 2)
        self.assertIn("reserves", text)
        self.assertNotIn("con", self.games())

    def test_two_games_of_the_same_project_get_two_profiles(self):
        first = self.game("One", "Same")
        second = self.game("Two", "Same")
        self.assertEqual(self.setup("--game-dir", os.path.join(self.tmp.name, "One"))[0], 0)
        self.assertEqual(self.setup("--game-dir", os.path.join(self.tmp.name, "Two"))[0], 0)
        games = self.games()
        self.assertEqual(os.path.normcase(games["same"]["game_exe"]), os.path.normcase(first))
        self.assertEqual(os.path.normcase(games["same-2"]["game_exe"]), os.path.normcase(second))
        self.assertNotEqual(games["same"]["store"], games["same-2"]["store"])

    def test_nothing_is_saved_when_the_exe_is_missing_or_the_install_fails(self):
        code, _text = self.setup("--game-dir", self.tmp.name, "--exe", os.path.join(self.tmp.name, "nope.exe"))
        self.assertEqual(code, 2)
        self.assertEqual(self.games(), {})
        self.game("B", "Beta")
        with mock.patch.object(self.cli.installer, "install", return_value=2):
            code, text = self.setup("--game-dir", os.path.join(self.tmp.name, "B"))
        self.assertEqual(code, 2)
        self.assertEqual(self.games(), {}, text)

    def test_a_dry_run_saves_nothing(self):
        self.game("C", "Gamma")
        code, text = self.setup("--game-dir", os.path.join(self.tmp.name, "C"), "--dry-run")
        self.assertEqual(code, 0, text)
        self.assertFalse(os.path.exists(self.cfg_path))
        self.assertTrue(self.cli.installer.install.call_args.kwargs.get("dry_run"))

    def test_a_folder_without_unreal_or_with_two_games_is_refused(self):
        unity = os.path.join(self.tmp.name, "Unity")
        os.makedirs(unity)
        with open(os.path.join(unity, "Game.exe"), "wb") as fh:
            fh.write(b"MZ" + b"\0" * (3 * 1024 * 1024))
        open(os.path.join(unity, "UnityPlayer.dll"), "wb").close()
        code, text = self.setup("--game-dir", unity)
        self.assertEqual(code, 2)
        self.assertIn("no Unreal Engine game", text)
        self.game("Many", "First")
        self.game("Many", "Second")
        code, text = self.setup("--game-dir", os.path.join(self.tmp.name, "Many"))
        self.assertEqual(code, 2)
        self.assertIn("First-Win64-Shipping.exe", text)
        self.assertIn("Second-Win64-Shipping.exe", text)
        self.assertEqual(self.games(), {})

    def test_an_install_dry_run_asks_nothing_of_the_network(self):
        from uetl import installer  # noqa: PLC0415

        exe = self.game("D", "Delta")
        with mock.patch.object(installer, "fetch_json") as fetched, mock.patch.object(installer, "log"):
            self.assertEqual(self.real_install(exe, "src", dry_run=True), 0)
        fetched.assert_not_called()


class SettingRangesTests(unittest.TestCase):
    """C14: one table of ranges for the translator numbers, used when reading and before saving."""

    BAD = {"timeout": [-5, 0, "x"], "temperature": [99, -1], "num_ctx": [-1], "batch": [1e9, float("nan"), True, 2.5],
           "num_predict": [0]}

    def test_out_of_range_values_fall_back_to_the_default(self):
        from uetl.defaults import SETTING_DEFAULTS  # noqa: PLC0415

        for key, values in self.BAD.items():
            for value in values:
                with self.subTest(key=key, value=value), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(profiles.translate_options({"api": {key: value}})[key], SETTING_DEFAULTS[key])
        self.assertEqual(profiles.translate_options({"api": {"temperature": 0}})["temperature"], 0.0, "0 stays 0")
        self.assertEqual(profiles.translate_options({"api": {"batch": "8"}})["batch"], 8)

    def test_set_settings_refuses_before_saving_anything(self):
        from uetl.gui.api import Api  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "uetl.config.json")
            config.save(path, json.loads(json.dumps(config.DEFAULTS)))
            with open(path, "rb") as fh:
                before = fh.read()
            api = Api(config_path=path)
            cases = [{key: value} for key, values in self.BAD.items() for value in values]
            cases += [{"url": 123}, {"model": ["x"]}, {"glossary": {"a": 1}}, {"batch": 8, "url": 5}]
            for data in cases:
                with self.subTest(data=data):
                    self.assertFalse(api.set_settings(data)["ok"])
                    with open(path, "rb") as fh:
                        self.assertEqual(fh.read(), before, "the config is byte for byte the same")
            self.assertTrue(api.set_settings({"batch": 8, "temperature": 0})["ok"])
            self.assertEqual(config.load(path)["api"]["batch"], 8)


class SmallCliFixesTests(unittest.TestCase):
    """C16 (nested config.edit), C17 (no profile, no acting on the current folder), C19 (log rotation)."""

    def test_a_nested_config_edit_keeps_the_inner_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "uetl.config.json")
            config.save(path, json.loads(json.dumps(config.DEFAULTS)))
            with config.edit(path) as outer:
                outer["ui_lang"] = "de"
                with config.edit(path) as inner:
                    self.assertIs(inner, outer, "the inner edit gets the outer copy")
                    inner["experimental_languages"] = True
            saved = config.load(path)
            self.assertEqual((saved["ui_lang"], saved["experimental_languages"]), ("de", True))
            with self.assertRaises(RuntimeError), config.edit(path) as cfg:  # an exception saves nothing
                cfg["ui_lang"] = "fr"
                raise RuntimeError("boom")
            self.assertEqual(config.load(path)["ui_lang"], "de")
            with config.edit(path) as cfg:  # the registry is clean after the error
                cfg["ui_lang"] = "it"
            self.assertEqual(config.load(path)["ui_lang"], "it")

    def test_ue4ss_and_mod_off_without_a_game_touch_nothing(self):
        from types import SimpleNamespace  # noqa: PLC0415

        from uetl import cli  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            dll = os.path.join(tmp, "dwmapi.dll")
            with open(dll, "wb") as fh:
                fh.write(b"x")
            old = os.getcwd()
            os.chdir(tmp)
            try:
                cfg = {"current": "", "games": {}}
                for command, args in ((cli.cmd_ue4ss, SimpleNamespace(game=None, state="off")),
                                      (cli.cmd_mod, SimpleNamespace(game=None, state="off"))):
                    with self.subTest(command=command.__name__), contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(command(args, cfg), 2)
                    self.assertIn("no game configured", out.getvalue())
            finally:
                os.chdir(old)
            self.assertEqual(os.listdir(tmp), ["dwmapi.dll"], "nothing renamed or created")

    def test_the_play_log_is_rotated_by_size(self):
        from uetl.fileio import rotate_log  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            log = os.path.join(tmp, "uetl-play.log")
            with open(log, "w", encoding="utf-8") as fh:
                fh.write("a" * 50)
            self.assertFalse(rotate_log(log, max_bytes=100))
            with open(log, "a", encoding="utf-8") as fh:
                fh.write("b" * 100)
            self.assertTrue(rotate_log(log, max_bytes=100))
            self.assertFalse(os.path.exists(log))
            self.assertEqual(os.path.getsize(log + ".1"), 150)
            self.assertFalse(rotate_log(os.path.join(tmp, "missing.log")), "no file is no error")


class RelativeToConfigTests(unittest.TestCase):
    """C12: a relative store path is relative to the folder of the config in use."""

    def test_a_profile_store_follows_uetl_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = os.path.join(tmp, "uetl.config.json")
            with mock.patch.dict(os.environ, {"UETL_CONFIG": cfg_file}):
                store = profiles.store_path({"store": "profiles/x/translations.json"})
            self.assertEqual(os.path.normcase(os.path.dirname(os.path.dirname(os.path.dirname(store)))),
                             os.path.normcase(tmp))

    def test_without_uetl_config_it_is_the_app_folder(self):
        from uetl import paths  # noqa: PLC0415

        env = {k: v for k, v in os.environ.items() if k != "UETL_CONFIG"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(paths.abs_path("a.json"), os.path.join(paths.app_dir(), "a.json"))


class GoogleNoticeTests(unittest.TestCase):
    """Easy mode 1.4: Google is the translator of a new config, so the CLI says once that the
    game text is sent to Google (translate, bridge, play); not for another translator or a dry run."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "translations.json")
        with Store.edit(self.path) as store:
            store.ensure("テキスト")

    def translate(self, translator):
        from uetl import cli  # noqa: PLC0415

        args = SimpleNamespace(store=self.path, game=None, limit=0, dry_run=False, api_url=None,
                               model=None, batch=None, mod_dir=self.tmp.name)
        out = io.StringIO()
        with mock.patch.object(cli, "make_translator", lambda *_a, **_k: translator), \
                contextlib.redirect_stdout(out):
            code = cli.cmd_translate(args, json.loads(json.dumps(config.DEFAULTS)))
        return code, out.getvalue()

    @staticmethod
    def google(dry_run=False):
        from uetl.google_web import GoogleWebTranslator  # noqa: PLC0415

        tr = GoogleWebTranslator(dry_run=dry_run, fetch=lambda _url: "[]")
        tr.translate_all = lambda entries, **_k: {e.id: "EN" for e in entries}
        return tr

    def test_translate_with_google_says_the_text_goes_to_google_once(self):
        from uetl import cli  # noqa: PLC0415

        code, text = self.translate(self.google())
        self.assertEqual(code, 0, text)
        self.assertEqual(text.count(cli.GOOGLE_NOTICE), 1, text)

    def test_another_translator_or_a_dry_run_says_nothing_about_google(self):
        from uetl import cli  # noqa: PLC0415

        class Local:
            label, model, batch, dry_run = "fake", "fake", 4, False

            def translate_all(self, entries, **_k):
                return {e.id: "EN" for e in entries}

        self.assertNotIn(cli.GOOGLE_NOTICE, self.translate(Local())[1])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.say_if_google(self.google(dry_run=True))
            cli.say_if_google(None)
        self.assertEqual(out.getvalue(), "")

    def test_bridge_and_play_call_it(self):
        import inspect  # noqa: PLC0415

        from uetl import cli  # noqa: PLC0415

        for command in (cli.cmd_bridge, cli.cmd_play, cli.cmd_translate):
            self.assertIn("say_if_google(", inspect.getsource(command), command.__name__)


class TranslateBlockByBlockTests(unittest.TestCase):
    """C2 / C4: ``uetl.py translate`` saves each block; expected errors are one line, not a traceback."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "translations.json")
        with Store.edit(self.path) as store:
            for n in range(12):
                store.ensure(f"テキスト{n:02d}")

    def seed(self, count):
        with Store.edit(self.path) as store:
            for n in range(count):
                store.ensure(f"テキスト{n:03d}")

    def args(self, **extra):
        values = {"store": self.path, "game": None, "limit": 0, "dry_run": False, "api_url": None,
                  "model": None, "batch": None, "mod_dir": None}
        values.update(extra)
        return SimpleNamespace(**values)

    def run_cli(self, translator=None, error=None):
        from uetl import cli  # noqa: PLC0415

        def make(*_a, **_k):
            if error is not None:
                raise error
            return translator

        out = io.StringIO()
        with mock.patch.object(cli, "make_translator", make), contextlib.redirect_stdout(out):
            code = cli.cmd_translate(self.args(), json.loads(json.dumps(config.DEFAULTS)))
        return code, out.getvalue()

    class DiesOnThirdBlock:
        label, model, batch = "fake", "fake", 2

        def __init__(self, error):
            self.error = error
            self.calls = 0

        def translate_all(self, entries, on_progress=None, rejected=None, **_kwargs):
            self.calls += 1
            if self.calls == 3:
                raise self.error
            return {e.id: "EN:" + e.source for e in entries}

    def test_the_blocks_before_the_server_went_away_are_saved(self):
        from uetl import translate_run  # noqa: PLC0415
        from uetl.translator_base import TranslatorUnavailable  # noqa: PLC0415

        todo = Store.load(self.path).pending()
        report = translate_run.translate_and_save(
            self.DiesOnThirdBlock(TranslatorUnavailable("gone")), self.path, "", todo, step=4)
        self.assertIsInstance(report.error, TranslatorUnavailable)
        self.assertEqual(report.saved, 8)
        self.assertEqual(len(Store.load(self.path).translations()), 8, "two blocks of four in the file")

    def test_the_cli_keeps_what_came_back_and_exits_with_an_error(self):
        from uetl.translator_base import TranslatorUnavailable  # noqa: PLC0415

        self.seed(150)  # the CLI goes in blocks of 48
        code, text = self.run_cli(self.DiesOnThirdBlock(TranslatorUnavailable("could not talk")))
        self.assertEqual(code, 1)
        self.assertIn("could not talk", text)
        self.assertEqual(len(Store.load(self.path).translations()), 96)

    def test_ctrl_c_keeps_what_came_back(self):
        self.seed(150)
        code, text = self.run_cli(self.DiesOnThirdBlock(KeyboardInterrupt()))
        self.assertEqual(code, 130)
        self.assertNotIn("Traceback", text)
        self.assertEqual(len(Store.load(self.path).translations()), 96)

    def test_what_a_server_brought_before_going_away_inside_a_block_is_saved(self):
        from uetl import translate_run  # noqa: PLC0415
        from uetl.translator_base import TranslatorUnavailable  # noqa: PLC0415

        class HalfBlock:
            batch = 4

            def translate_all(self, entries, **_kwargs):
                entries = list(entries)
                exc = TranslatorUnavailable("gone")
                exc.partial = {entries[0].id: "EN:first"}
                raise exc

        report = translate_run.translate_and_save(HalfBlock(), self.path, "", Store.load(self.path).pending(), step=4)
        self.assertEqual(report.saved, 1)

    def test_a_translator_that_cannot_be_built_is_one_line_and_code_2(self):
        for error in (ValueError("unknown translation backend: nope"),
                      RuntimeError("The Opus-MT model is not installed")):
            with self.subTest(error=error):
                code, text = self.run_cli(error=error)
                self.assertEqual(code, 2)
                self.assertIn(str(error), text)
                self.assertNotIn("Traceback", text)

    def test_google_without_network_is_an_error_not_ok(self):
        from uetl.google_web import GoogleWebTranslator  # noqa: PLC0415

        def offline(_text):
            raise ConnectionError("no network")

        code, text = self.run_cli(GoogleWebTranslator(fetch=offline, delay=0))
        self.assertEqual(code, 1, text)
        self.assertEqual(Store.load(self.path).translations(), {})


class ModelCacheMoveTests(unittest.TestCase):
    """The first call moves the old models folder; a second thread must wait for it, not use a half-moved one."""

    def test_a_concurrent_caller_waits_for_the_move_to_finish(self):
        from uetl import paths

        state = {"calls": 0, "done": False}

        def slow_move(_old, _new):
            state["calls"] += 1
            time.sleep(0.3)
            state["done"] = True

        seen_done: list[bool] = []

        def ask():
            paths.model_cache_dir()
            seen_done.append(state["done"])

        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(paths, "_move_legacy_models", slow_move), \
                mock.patch.object(paths, "_models_moved", False):
            os.environ.pop("UETL_MODELS", None)
            threads = [threading.Thread(target=ask) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
        self.assertEqual(state["calls"], 1, "the move runs once")
        self.assertEqual(seen_done, [True] * 4, "nobody got the folder before the move ended")

    def test_the_override_never_moves_anything(self):
        from uetl import paths

        calls = []
        with mock.patch.dict(os.environ, {"UETL_MODELS": os.path.join(tempfile.gettempdir(), "uetl-models")}), \
                mock.patch.object(paths, "_move_legacy_models", lambda *a: calls.append(a)), \
                mock.patch.object(paths, "_models_moved", False):
            paths.model_cache_dir()
        self.assertEqual(calls, [])


class NoCharacterLimitTests(unittest.TestCase):
    """The per-text character limit is gone (4.1); stores written with it still load."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "translations.json")
        # Ids as the app writes them (hex-12): a third-party id is recalculated on load (F17).
        self.long_id = make_id("長い")
        self.new_id = make_id("新しい")
        old = {"meta": {}, "entries": [
            {"id": self.long_id, "source": "長い", "target": "A very long rendering", "status": "too_long",
             "max_chars": 6, "note": "21>6 chars"},
            {"id": make_id("短い"), "source": "短い", "target": "Short", "status": "translated", "max_chars": 10},
            {"id": self.new_id, "source": "新しい", "target": "", "status": "new", "max_chars": 0},
        ]}
        with open(self.path, "w", encoding="utf-8") as fh:
            json.dump(old, fh)

    def tearDown(self):
        self.tmp.cleanup()

    def test_an_old_store_loads_and_the_too_long_entry_waits_with_its_target_kept(self):
        store = Store.load(self.path)
        long_entry = store.entries[self.long_id]
        self.assertEqual((long_entry.status, long_entry.target), ("new", "A very long rendering"))
        self.assertFalse(hasattr(long_entry, "max_chars"))
        self.assertEqual(sorted(e.id for e in store.pending()), sorted([self.long_id, self.new_id]))
        self.assertEqual(store.translations(), {"短い": "Short"})
        stats = store.stats()
        self.assertEqual((stats["translated"], stats["pending"], stats["failed"]), (1, 2, 0))
        self.assertNotIn("too_long", stats)

    def test_saving_drops_max_chars(self):
        with Store.edit(self.path) as store:
            store.ensure("もう一つ")
        with open(self.path, encoding="utf-8") as fh:
            saved = json.load(fh)
        self.assertTrue(all("max_chars" not in row for row in saved["entries"]))
        self.assertTrue(all(row["status"] != "too_long" for row in saved["entries"]))

    def test_the_limit_api_is_gone(self):
        import uetl.store as store_mod

        self.assertFalse(hasattr(store_mod, "STATUS_TOO_LONG"))
        self.assertFalse(hasattr(Store, "merge"))
        store = Store.load(self.path)
        with self.assertRaises(TypeError):
            store.pending(include_too_long=True)
        with self.assertRaises(TypeError):
            store.ensure("x", 5)

    def test_translate_all_takes_store_entries_without_a_limit(self):
        from uetl.translator_base import BaseTranslator

        class Echo(BaseTranslator):
            seen: list = []

            def _translate_items(self, items, context):
                Echo.seen = [it["max_chars"] for it in items]
                return {it["id"]: "EN" + it["source"] for it in items}

        store = Store.load(self.path)
        out = Echo().translate_all(store.pending())  # no ignore_limit: entries have no max_chars
        self.assertEqual(out, {self.long_id: "EN長い", self.new_id: "EN新しい"})
        self.assertEqual(Echo.seen, [0, 0])

    def test_the_cli_has_no_fit_option(self):
        from uetl import cli

        parser = cli.build_parser()
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(open(os.devnull, "w")):
            parser.parse_args(["translate", "--fit"])
        self.assertTrue(parser.parse_args(["translate", "--dry-run"]).dry_run)

    def test_no_command_takes_an_abbreviated_option(self):
        """``setup --game X`` was read as ``--game-dir X`` (argparse abbreviations): no command abbreviates."""
        import argparse  # noqa: PLC0415

        from uetl import cli

        parser = cli.build_parser()
        devnull = open(os.devnull, "w")
        self.addCleanup(devnull.close)
        for argv in (["setup", "--game", "x"], ["bridge", "--mod", "x"], ["stats", "--show", "3"],
                     ["prune", "--app"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit), contextlib.redirect_stderr(devnull):
                parser.parse_args(argv)
        self.assertEqual(parser.parse_args(["setup", "--game-dir", "x"]).game_dir, "x")
        commands = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))  # noqa: SLF001
        self.assertFalse(parser.allow_abbrev)
        self.assertEqual([name for name, sp in commands.choices.items() if sp.allow_abbrev], [])


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = os.path.join(self.tmp.name, "mod")
        os.makedirs(self.mod)
        self.store_path = os.path.join(self.tmp.name, "translations.json")

    def tearDown(self):
        self.tmp.cleanup()

    def run_once(self, translator=None, **kwargs):
        return bridge.run(self.store_path, self.mod, translator=translator, once=True,
                          log=lambda _m: None, **kwargs)

    def test_once_ingests_translates_and_exports(self):
        write_pending(self.mod, "はい", "いいえ")
        self.run_once(FakeTranslator(), source_lang="ja")
        store = Store.load(self.store_path)
        self.assertEqual(store.translations(), {"はい": "EN:はい", "いいえ": "EN:いいえ"})
        with open(os.path.join(self.mod, bridge.CACHE), encoding="utf-8") as fh:
            cache = fh.read()
        self.assertIn('["はい"] = "EN:はい"', cache)

    def test_a_text_the_ai_keeps_refusing_becomes_failed_after_three_laps(self):
        write_pending(self.mod, "x", "はい")
        logs: list[str] = []
        translator = RefusingTranslator()
        for lap in range(3):
            bridge.run(self.store_path, self.mod, translator=translator, once=True, log=logs.append)
            entry = Store.load(self.store_path).entries[make_id("x")]
            self.assertEqual((entry.attempts, entry.status), (lap + 1, STATUS_FAILED if lap == 2 else "new"))
        store = Store.load(self.store_path)
        self.assertEqual(store.translations(), {"はい": "EN:はい"})
        self.assertEqual(store.pending(), [])
        marked = [line for line in logs if 'marked as "failed"' in line]
        self.assertEqual(len(marked), 1)
        self.assertIn("1 text(s)", marked[0])
        calls = translator.calls
        bridge.run(self.store_path, self.mod, translator=translator, once=True, log=logs.append)
        self.assertEqual(translator.calls, calls)  # out of the queue: nobody asks for it again

    def test_texts_google_refuses_do_not_hold_the_queue(self):
        # T3 (e4 case D): four texts that always get HTTP 400, newest first, and four normal ones.
        from uetl.google_web import GoogleHTTPError, GoogleWebTranslator  # noqa: PLC0415

        def fetch(text):
            if text.startswith("悪"):
                raise GoogleHTTPError(400)
            return json.dumps([[["EN " + text, text, None, None, 1]], None, "ja"])

        # Whatever block the refused ones fall in, every block of the lap runs.
        write_pending(self.mod, "はい", "いいえ", "続ける", "戻る", "悪い1", "悪い2", "悪い3", "悪い4")
        translator = GoogleWebTranslator(fetch=fetch, delay=0, batch=4)
        self.run_once(translator)
        store = Store.load(self.store_path)
        self.assertEqual(len(store.translations()), 4, "the normal ones in the first lap")
        for _lap in range(2):
            self.run_once(translator)
        store = Store.load(self.store_path)
        bad = [e for e in store.entries.values() if e.source.startswith("悪")]
        self.assertEqual({(e.attempts, e.status) for e in bad}, {(3, STATUS_FAILED)})
        self.assertEqual(store.pending(), [])

    def test_a_service_that_goes_away_ends_the_lap_after_saving_the_refusals(self):
        class HalfGone(FakeTranslator):
            batch = 1

            def translate_all(self, entries, on_progress=None, ignore_limit=False, rejected=None):
                self.calls += 1
                if rejected is not None:
                    rejected.update(e.id for e in entries)
                raise RuntimeError("server went away")

        write_pending(self.mod, "a1", "a2", "a3")
        translator = HalfGone()
        self.run_once(translator)
        self.assertEqual(translator.calls, 1)
        self.assertEqual(sum(e.attempts for e in Store.load(self.store_path).entries.values()), 1)

    def test_idle_laps_do_not_rebuild_the_translation_digest(self):
        # Hashing every translation on every 0.4 s lap is wasted work when nothing changed.
        write_pending(self.mod, "はい")
        calls = {"n": 0}
        real = Store.translations

        def counting(store):
            calls["n"] += 1
            return real(store)

        stop = threading.Event()
        with mock.patch.object(Store, "translations", counting):
            thread = threading.Thread(
                target=bridge.run, args=(self.store_path, self.mod),
                kwargs={"translator": FakeTranslator(), "poll": 0.005, "stop": stop, "log": lambda _m: None},
                daemon=True)
            thread.start()
            deadline = time.time() + 5
            while time.time() < deadline and not Store.load(self.store_path).translations():
                time.sleep(0.01)
            time.sleep(0.1)
            settled = calls["n"]
            time.sleep(0.5)  # ~100 idle laps
            idle_calls = calls["n"] - settled
            stop.set()
            thread.join(timeout=5)
        self.assertLessEqual(idle_calls, 2, f"{idle_calls} digests during idle laps")

    def test_a_cache_that_failed_to_write_is_tried_again_on_the_next_lap(self):
        write_pending(self.mod, "はい")
        real_export = bridge.export_cache
        attempts = {"n": 0}

        def flaky(store, mod_dir):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise PermissionError("held open")
            return real_export(store, mod_dir)

        stop = threading.Event()
        with mock.patch.object(bridge, "export_cache", flaky):
            thread = threading.Thread(
                target=bridge.run, args=(self.store_path, self.mod),
                kwargs={"translator": FakeTranslator(), "poll": 0.01, "stop": stop, "log": lambda _m: None},
                daemon=True)
            thread.start()
            cache = os.path.join(self.mod, bridge.CACHE)
            deadline = time.time() + 8
            while time.time() < deadline and not os.path.exists(cache):
                time.sleep(0.02)
            stop.set()
            thread.join(timeout=5)
        self.assertTrue(os.path.exists(cache), "the cache was written once the file stopped being held")
        self.assertGreaterEqual(attempts["n"], 3)

    def test_translate_all_raising_unavailable_is_logged_and_never_marks_a_failure(self):
        from uetl.translator_base import TranslatorUnavailable

        class Gone(FakeTranslator):
            def translate_all(self, entries, on_progress=None, ignore_limit=False, rejected=None):
                self.calls += 1
                raise TranslatorUnavailable("could not talk to the AI server: refused")

        write_pending(self.mod, "x")
        logs: list[str] = []
        for _ in range(4):
            bridge.run(self.store_path, self.mod, translator=Gone(), once=True, log=logs.append)
        entry = Store.load(self.store_path).entries[make_id("x")]
        self.assertEqual((entry.attempts, entry.status), (0, "new"))
        self.assertTrue(any("AI failed" in line and "could not talk" in line for line in logs))

    def test_a_server_that_is_down_never_marks_anything_as_failed(self):
        write_pending(self.mod, "x")
        translator = OfflineTranslator()
        for _ in range(4):
            bridge.run(self.store_path, self.mod, translator=translator, once=True, log=lambda _m: None)
        entry = Store.load(self.store_path).entries[make_id("x")]
        self.assertEqual((entry.attempts, entry.status), (0, "new"))
        self.assertEqual(translator.calls, 4)

    def test_manual_edit_during_translation_survives(self):
        write_pending(self.mod, "開始")
        eid = make_id("開始")

        def gui_edit(_entries):
            # The GUI saves a correction while the AI is still working.
            with Store.edit(self.store_path) as store:
                store.set_translation(eid, "Start (manual)")

        self.run_once(FakeTranslator(during=gui_edit))
        self.assertEqual(Store.load(self.store_path).entries[eid].target, "Start (manual)")
        with open(os.path.join(self.mod, bridge.CACHE), encoding="utf-8") as fh:
            self.assertIn("Start (manual)", fh.read())

    def test_bridge_does_not_overwrite_edits_made_between_polls(self):
        stop = threading.Event()
        write_pending(self.mod, "設定")
        thread = threading.Thread(
            target=bridge.run,
            args=(self.store_path, self.mod),
            kwargs={"translator": None, "poll": 0.05, "stop": stop, "log": lambda _m: None},
        )
        thread.start()
        try:
            deadline = time.time() + 5
            while time.time() < deadline and not os.path.exists(self.store_path):
                time.sleep(0.02)
            eid = make_id("設定")
            with Store.edit(self.store_path) as store:  # GUI edit
                store.set_translation(eid, "Settings")
            time.sleep(0.2)
            write_pending(self.mod, "終了")  # the game finds a new string
            deadline = time.time() + 5
            while time.time() < deadline and make_id("終了") not in Store.load(self.store_path).entries:
                time.sleep(0.02)
        finally:
            stop.set()
            thread.join(timeout=5)
        store = Store.load(self.store_path)
        self.assertEqual(store.entries[eid].target, "Settings")
        self.assertIn(make_id("終了"), store.entries)
        with open(os.path.join(self.mod, bridge.CACHE), encoding="utf-8") as fh:
            self.assertIn('"Settings"', fh.read())

    def test_cache_versions_always_increase(self):
        store = Store(self.store_path)
        versions = [bridge.export_cache(store, self.mod) for _ in range(5)]
        self.assertEqual(versions, sorted(set(versions)))

    def test_read_pending_restarts_after_truncation(self):
        write_pending(self.mod, "あ", "い")
        offset, texts = bridge.read_pending(self.mod, 0)
        self.assertEqual(texts, ["あ", "い"])
        write_pending(self.mod, "う", mode="w")  # the game truncates on boot
        offset, texts = bridge.read_pending(self.mod, offset)
        self.assertEqual(texts, ["う"])

    def test_read_pending_notices_a_file_the_game_recreated_bigger_than_the_old_offset(self):
        write_pending(self.mod, "あ", "い")
        offset, texts = bridge.read_pending(self.mod, 0)
        self.assertEqual(texts, ["あ", "い"])
        # The game boots again: the file starts over and, by the time we look, is already longer.
        write_pending(self.mod, "一つ目の長い文章です", "二つ目の長い文章です", "三つ目の長い文章です", mode="w")
        self.assertGreater(os.path.getsize(os.path.join(self.mod, bridge.PENDING)), offset)
        offset, texts = bridge.read_pending(self.mod, offset)
        self.assertEqual(texts, ["一つ目の長い文章です", "二つ目の長い文章です", "三つ目の長い文章です"])

    def test_read_pending_notices_a_recreated_file_of_the_same_size(self):
        write_pending(self.mod, "あ", "い")
        offset, _texts = bridge.read_pending(self.mod, 0)
        write_pending(self.mod, "う", "え", mode="w")
        self.assertEqual(os.path.getsize(os.path.join(self.mod, bridge.PENDING)), offset)
        offset, texts = bridge.read_pending(self.mod, offset)
        self.assertEqual(texts, ["う", "え"])

    def test_read_pending_keeps_reading_only_what_was_appended(self):
        write_pending(self.mod, "あ")
        offset, texts = bridge.read_pending(self.mod, 0)
        write_pending(self.mod, "い")
        offset, texts = bridge.read_pending(self.mod, offset)
        self.assertEqual(texts, ["い"])
        self.assertEqual(bridge.read_pending(self.mod, offset)[1], [])
        write_pending(self.mod, "う", "え")
        self.assertEqual(bridge.read_pending(self.mod, offset)[1], ["う", "え"])

    def test_a_plain_integer_offset_still_works(self):
        write_pending(self.mod, "あ", "い")
        offset, _texts = bridge.read_pending(self.mod, 0)
        write_pending(self.mod, "う")
        self.assertEqual(bridge.read_pending(self.mod, int(offset))[1], ["う"])
        self.assertEqual(bridge.read_pending(self.mod)[1], ["あ", "い", "う"])

    def test_the_bridge_follows_a_file_recreated_between_laps(self):
        write_pending(self.mod, "あ", "い")
        stop = threading.Event()
        thread = threading.Thread(
            target=bridge.run, args=(self.store_path, self.mod),
            kwargs={"translator": None, "poll": 0.02, "stop": stop, "log": lambda _m: None}, daemon=True)
        thread.start()
        try:
            deadline = time.time() + 5
            while time.time() < deadline and make_id("い") not in Store.load(self.store_path).entries:
                time.sleep(0.02)
            write_pending(self.mod, "一つ目の長い文章です", "二つ目の長い文章です", "三つ目の長い文章です", mode="w")
            while time.time() < deadline and make_id("三つ目の長い文章です") not in Store.load(self.store_path).entries:
                time.sleep(0.02)
        finally:
            stop.set()
            thread.join(timeout=5)
        entries = Store.load(self.store_path).entries
        for text in ("一つ目の長い文章です", "二つ目の長い文章です", "三つ目の長い文章です"):
            self.assertIn(make_id(text), entries)

    def test_settings_written_once_per_language(self):
        self.assertTrue(bridge.write_settings(self.mod, "ko"))
        self.assertFalse(bridge.write_settings(self.mod, "ko"))
        self.assertTrue(bridge.write_settings(self.mod, "zh-CN"))
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            text = fh.read()
        self.assertTrue(text.startswith("-- version "))
        self.assertIn('source_lang = "zh-CN"', text)
        self.assertIn('image_scan_key = "F8"', text)

    def test_settings_keep_the_scan_key(self):
        self.assertTrue(bridge.write_settings(self.mod, "ja", "F10"))
        self.assertTrue(bridge.write_settings(self.mod, "ko"))  # only the language changes
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn('image_scan_key = "F10"', text)
        self.assertIn('source_lang = "ko"', text)
        self.assertTrue(bridge.write_settings(self.mod, "ko", "F9"))  # F9 reapplies: not allowed
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            self.assertIn('image_scan_key = "F8"', fh.read())

    def test_settings_translate_combos_default_on_and_kept(self):
        self.assertTrue(bridge.write_settings(self.mod, "ja"))
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            self.assertIn("translate_combos = true", fh.read())
        self.assertTrue(bridge.write_settings(self.mod, "ja", None, False))
        self.assertTrue(bridge.write_settings(self.mod, "ko"))  # only the language changes: the switch stays off
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("translate_combos = false", text)
        self.assertIn('source_lang = "ko"', text)
        self.assertFalse(bridge.write_settings(self.mod, "ko", None, False))  # same content: no new version
        self.assertTrue(bridge.write_settings(self.mod, "ko", None, True))

    def test_settings_font_fallback_default_off_and_kept(self):
        self.assertTrue(bridge.write_settings(self.mod, "ja"))
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            self.assertIn("font_fallback = false", fh.read())
        self.assertTrue(bridge.write_settings(self.mod, "ja", None, None, True))
        self.assertTrue(bridge.write_settings(self.mod, "ko"))  # only the language changes: the switch stays on
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("font_fallback = true", text)
        self.assertIn("translate_combos = true", text)
        self.assertFalse(bridge.write_settings(self.mod, "ko", None, None, True))
        self.assertTrue(bridge.write_settings(self.mod, "ko", None, None, False))

    def _settings_path(self):
        return os.path.join(self.mod, bridge.SETTINGS)

    def test_settings_version_comes_from_next_version(self):
        with mock.patch.object(bridge, "next_version", return_value=4242) as next_version:
            self.assertTrue(bridge.write_settings(self.mod, "ko"))
        with open(self._settings_path(), encoding="utf-8") as fh:
            self.assertEqual(fh.readline().strip(), "-- version 4242")
        next_version.assert_called_once_with(self._settings_path())

    def test_settings_version_grows_inside_the_same_second(self):
        # Two writers in the same second used to depend on the clock; the number must still go up.
        with mock.patch.object(bridge.time, "time", return_value=1000.0):
            seen = []
            for lang in ("ja", "ko", "zh-CN"):
                self.assertTrue(bridge.write_settings(self.mod, lang))
                seen.append(bridge.read_version(self._settings_path()))
        self.assertEqual(seen, [1000, 1001, 1002])

    def test_settings_version_grows_over_an_old_stamp(self):
        with open(self._settings_path(), "w", encoding="utf-8") as fh:
            fh.write('-- version 4102444800\nreturn { source_lang = "ja", image_scan_key = "F8" }\n')
        self.assertTrue(bridge.write_settings(self.mod, "ko"))
        self.assertEqual(bridge.read_version(self._settings_path()), 4102444801)

    def test_settings_with_a_legacy_nanosecond_header_still_go_up(self):
        legacy = 1700000000000000000  # what the mod folders written by older versions carry
        with open(self._settings_path(), "w", encoding="utf-8") as fh:
            fh.write(f'-- version {legacy}\nreturn {{ source_lang = "ja", image_scan_key = "F8" }}\n')
        self.assertTrue(bridge.write_settings(self.mod, "ko"))
        self.assertEqual(bridge.read_version(self._settings_path()), legacy + 1)
        with open(self._settings_path(), encoding="utf-8") as fh:
            self.assertIn('source_lang = "ko"', fh.read())

    def test_settings_unchanged_keeps_the_version(self):
        self.assertTrue(bridge.write_settings(self.mod, "ko"))
        before = bridge.read_version(self._settings_path())
        self.assertFalse(bridge.write_settings(self.mod, "ko"))
        self.assertEqual(bridge.read_version(self._settings_path()), before)


class ConfigEditTests(unittest.TestCase):
    """The config is read-modify-written by the GUI, the CLI and ``play``: edits must not be lost."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "uetl.config.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_threads_editing_different_keys_keep_both(self):
        config.save(self.path, config.load(self.path))
        errors = []

        def bump(key):
            try:
                for _ in range(50):
                    with config.edit(self.path) as cfg:
                        cfg[key] = int(cfg.get(key) or 0) + 1
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=bump, args=(key,)) for key in ("alpha", "beta")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        final = config.load(self.path)
        self.assertEqual((final["alpha"], final["beta"]), (50, 50))

    def test_edit_rereads_the_file_under_the_lock(self):
        config.save(self.path, config.load(self.path))
        with config.edit(self.path) as cfg:
            cfg["from_gui"] = 1
        # someone else saved meanwhile (another process, same protocol)
        with config.edit(self.path) as other:
            other["from_cli"] = 1
        with config.edit(self.path) as cfg:
            self.assertEqual((cfg["from_gui"], cfg["from_cli"]), (1, 1))

    def test_nothing_is_written_when_the_body_changes_nothing(self):
        config.save(self.path, config.load(self.path))
        before = os.stat(self.path).st_mtime_ns
        time.sleep(0.02)
        with config.edit(self.path) as cfg:
            cfg.get("current")
        self.assertEqual(os.stat(self.path).st_mtime_ns, before)

    def test_nothing_is_written_when_the_body_raises(self):
        config.save(self.path, config.load(self.path))
        with self.assertRaises(RuntimeError):
            with config.edit(self.path) as cfg:
                cfg["half_done"] = 1
                raise RuntimeError("boom")
        self.assertNotIn("half_done", config.load(self.path))

    def test_lock_file_sits_next_to_the_config(self):
        with config.edit(self.path):
            self.assertTrue(os.path.exists(self.path + ".lock"))


class BridgeWriteFailureTests(unittest.TestCase):
    """A write that fails (file held open) is logged and retried, the bridge keeps going."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = os.path.join(self.tmp.name, "mod")
        os.makedirs(self.mod)
        self.store_path = os.path.join(self.tmp.name, "translations.json")
        self.logs: list[str] = []

    def tearDown(self):
        self.tmp.cleanup()

    def cache_text(self) -> str:
        try:
            with open(os.path.join(self.mod, bridge.CACHE), encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return ""

    def run_loop(self, until, translator=None, timeout=5.0, **kwargs):
        """Run the bridge in a thread until ``until()``; returns what it raised, if anything."""
        stop = threading.Event()
        outcome = {}

        def target():
            try:
                outcome["code"] = bridge.run(self.store_path, self.mod, translator=translator, poll=0.05,
                                             stop=stop, log=self.logs.append, **kwargs)
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc

        thread = threading.Thread(target=target)
        thread.start()
        try:
            deadline = time.time() + timeout
            while time.time() < deadline and thread.is_alive() and not until():
                time.sleep(0.02)
        finally:
            stop.set()
            thread.join(timeout=5)
        return outcome

    def test_cache_export_failure_is_logged_and_retried_in_the_same_lap(self):
        write_pending(self.mod, "はい")
        real = bridge.export_cache
        calls = []

        def flaky(store, mod_dir, version=None):
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError("cache.lua is held open")
            return real(store, mod_dir, version)

        with mock.patch.object(bridge, "export_cache", flaky):
            code = bridge.run(self.store_path, self.mod, translator=FakeTranslator(), once=True,
                              log=self.logs.append)
        self.assertEqual(code, 0)
        self.assertTrue(any("cache.lua" in line and "will try again" in line for line in self.logs), self.logs)
        self.assertIn('"EN:はい"', self.cache_text())  # last_digest was not updated: the end of the lap wrote it

    def test_cache_export_keeps_failing_then_works_on_a_later_lap(self):
        write_pending(self.mod, "はい")
        real = bridge.export_cache
        calls = []

        def flaky(store, mod_dir, version=None):
            calls.append(1)
            if len(calls) <= 4:
                raise PermissionError("cache.lua is held open")
            return real(store, mod_dir, version)

        with mock.patch.object(bridge, "export_cache", flaky):
            outcome = self.run_loop(lambda: '"EN:はい"' in self.cache_text(), translator=FakeTranslator())
        self.assertNotIn("error", outcome)
        self.assertIn('"EN:はい"', self.cache_text())

    def test_settings_failure_is_logged_and_retried_every_lap(self):
        real = bridge.write_settings
        calls = []

        def flaky(mod_dir, source_lang, *rest):
            calls.append(1)
            if len(calls) <= 2:
                raise PermissionError("settings.lua is held open")
            return real(mod_dir, source_lang, *rest)

        with mock.patch.object(bridge, "write_settings", flaky):
            outcome = self.run_loop(lambda: os.path.isfile(os.path.join(self.mod, bridge.SETTINGS)),
                                    source_lang="ko")
        self.assertNotIn("error", outcome)
        self.assertTrue(any("settings.lua" in line and "will try again" in line for line in self.logs), self.logs)
        with open(os.path.join(self.mod, bridge.SETTINGS), encoding="utf-8") as fh:
            self.assertIn('source_lang = "ko"', fh.read())

    def test_store_save_failure_while_ingesting_does_not_lose_the_texts(self):
        write_pending(self.mod, "はい")
        real_save = Store.save
        calls = []

        def flaky(self_):
            calls.append(1)
            if len(calls) == 1:
                raise PermissionError("translations.json is held open")
            return real_save(self_)

        with mock.patch.object(Store, "save", flaky):
            outcome = self.run_loop(lambda: os.path.isfile(self.store_path))
        self.assertNotIn("error", outcome)
        self.assertTrue(any("translations.json" in line and "will try again" in line for line in self.logs),
                        self.logs)
        self.assertIn(make_id("はい"), Store.load(self.store_path).entries)  # read again from pending.txt

    def test_store_save_failure_after_translating_is_retried(self):
        write_pending(self.mod, "はい")
        real_save = Store.save
        calls = []

        def flaky(self_):
            calls.append(1)
            if len(calls) == 2:  # 1st = ingest, 2nd = the translation of the block
                raise TimeoutError("timed out waiting for the lock")
            return real_save(self_)

        with mock.patch.object(Store, "save", flaky):
            outcome = self.run_loop(lambda: '"EN:はい"' in self.cache_text(), translator=FakeTranslator())
        self.assertNotIn("error", outcome)
        self.assertEqual(Store.load(self.store_path).translations(), {"はい": "EN:はい"})
        self.assertIn('"EN:はい"', self.cache_text())


class StoreUnreadableTests(unittest.TestCase):
    """A translations.json that someone broke by hand is reported clearly and never overwritten."""

    GOOD = '{"meta": {}, "entries": [{"id": "953337db4926", "source": "a", "target": "b", "status": "translated"}]}'

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "translations.json")

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, text: str, encoding: str = "utf-8") -> None:
        with open(self.path, "w", encoding=encoding, newline="") as fh:
            fh.write(text)

    def test_broken_syntax_is_a_store_error_that_names_the_file_and_the_place(self):
        self.write(self.GOOD[:-3])
        with self.assertRaises(StoreError) as ctx:
            Store.load(self.path)
        self.assertIn(self.path, str(ctx.exception))
        self.assertIn("line 1", str(ctx.exception))
        # json.load raised a ValueError before: a handler written for that still matches
        self.assertIsInstance(ctx.exception, ValueError)

    def test_an_empty_file_is_an_error_not_an_empty_store(self):
        # an empty store would be saved over the player's translations by the next edit
        for text in ("", "   \n"):
            with self.subTest(text=text):
                self.write(text)
                with self.assertRaises(StoreError):
                    Store.load(self.path)

    def test_editing_a_broken_file_does_not_overwrite_it(self):
        broken = self.GOOD[:-3]
        self.write(broken)
        with self.assertRaises(StoreError):
            with Store.edit(self.path) as store:
                store.ensure("new text")
        with open(self.path, encoding="utf-8", newline="") as fh:
            self.assertEqual(fh.read(), broken)

    def test_valid_json_of_the_wrong_shape_is_reported_with_the_entry_number(self):
        cases = {
            "a list instead of an object": ("[1, 2]", "translations.json"),
            "entries is not a list": ('{"entries": {"a": 1}}', "entries"),
            "an entry that is not an object": ('{"entries": [{"source": "a"}, "x"]}', "entry 2"),
            "an entry without source": ('{"entries": [{"target": "b"}]}', "entry 1"),
            "a source that is not text": ('{"entries": [{"source": 5}]}', "entry 1"),
            "a source that is not text, with an id": ('{"entries": [{"id": "953337db4926", "source": 5}]}', "entry 1"),
            "a target that is not text": ('{"entries": [{"source": "a", "target": 5}]}', "entry 1"),
            "a count that is not a number": ('{"entries": [{"source": "a", "seq": "many"}]}', "entry 1"),
        }
        for label, (text, hint) in cases.items():
            with self.subTest(label):
                self.write(text)
                with self.assertRaises(StoreError) as ctx:
                    Store.load(self.path)
                self.assertIn(hint, str(ctx.exception))

    def test_a_file_saved_with_a_byte_order_mark_still_loads(self):
        # Notepad and some editors add a BOM when they save
        self.write(self.GOOD, encoding="utf-8-sig")
        self.assertEqual(Store.load(self.path).translations(), {"a": "b"})

    def test_the_command_line_prints_one_line_instead_of_a_traceback(self):
        from uetl import cli

        self.write(self.GOOD[:-3])
        out = io.StringIO()
        with mock.patch.object(cli, "load_config", return_value={}), contextlib.redirect_stdout(out):
            code = cli.main(["stats", "--store", self.path])
        self.assertEqual(code, 2)
        self.assertIn("[error]", out.getvalue())
        self.assertIn(self.path, out.getvalue())


class BridgeUnreadableStoreTests(unittest.TestCase):
    """translations.json is left broken (a typo, an editor half way through a save) while the bridge serves."""

    setUp = BridgeWriteFailureTests.setUp
    cache_text = BridgeWriteFailureTests.cache_text
    BROKEN = '{"meta": {}, "entries": [ {"id": "x", "source": "a", "target": "b" '

    def tearDown(self):
        if getattr(self, "thread", None) is not None:  # the bridge holds a lock file in the folder
            self.finish()
        BridgeWriteFailureTests.tearDown(self)

    def start(self, translator=None):
        self.stop = threading.Event()
        self.outcome: dict = {}
        self.ticks = 0

        def target():
            try:
                self.outcome["code"] = bridge.run(self.store_path, self.mod, translator=translator, poll=0.02,
                                                  stop=self.stop, log=self.logs.append)
            except BaseException as exc:  # noqa: BLE001
                self.outcome["error"] = exc

        self.thread = threading.Thread(target=target)
        self.thread.start()

    def finish(self):
        self.stop.set()
        self.thread.join(timeout=5)

    def wait_for(self, condition, timeout=5.0) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline and self.thread.is_alive():
            try:
                if condition():
                    return True
            except OSError:  # the bridge is replacing the file just now
                pass
            time.sleep(0.01)
        return False

    def write_store(self, text: str) -> None:
        """Write the file in place (as a text editor does), with a modification time that is surely new."""
        with open(self.store_path, "w", encoding="utf-8") as fh:
            fh.write(text)
        self.ticks += 1
        stamp = time.time_ns() + self.ticks * 10**9
        os.utime(self.store_path, ns=(stamp, stamp))

    def fix_store(self, pairs: dict) -> None:
        fixed = Store(self.store_path)
        for source, target in pairs.items():
            fixed.ensure(source)
            fixed.set_translation(make_id(source), target)
        fixed.save()
        self.ticks += 1
        stamp = time.time_ns() + self.ticks * 10**9
        os.utime(self.store_path, ns=(stamp, stamp))

    def said_unreadable(self) -> int:
        return sum("cannot be read" in line for line in self.logs)

    def test_a_broken_file_does_not_stop_the_bridge_and_a_fixed_one_is_picked_up(self):
        write_pending(self.mod, "はい")
        self.start(translator=FakeTranslator())
        self.assertTrue(self.wait_for(lambda: '"EN:はい"' in self.cache_text()), self.logs)
        before = self.cache_text()
        self.write_store(self.BROKEN)
        self.assertTrue(self.wait_for(lambda: self.said_unreadable()), self.logs)
        time.sleep(0.3)  # many laps with the file still broken
        self.assertTrue(self.thread.is_alive(), self.outcome)
        self.assertEqual(self.said_unreadable(), 1, self.logs)  # said once, not on every lap
        self.assertEqual(self.cache_text(), before)  # the game keeps the translations it had
        self.fix_store({"はい": "EN:はい", "いいえ": "no"})
        self.assertTrue(self.wait_for(lambda: '"no"' in self.cache_text()), self.logs)
        self.assertTrue(any("can be read again" in line for line in self.logs), self.logs)
        self.assertNotIn("error", self.outcome)

    def test_a_save_that_is_still_broken_is_said_again(self):
        write_pending(self.mod, "はい")
        self.start()
        self.assertTrue(self.wait_for(lambda: os.path.isfile(self.store_path)))
        self.write_store(self.BROKEN)
        self.assertTrue(self.wait_for(lambda: self.said_unreadable() == 1), self.logs)
        self.write_store(self.BROKEN + " oops")
        self.assertTrue(self.wait_for(lambda: self.said_unreadable() == 2), self.logs)
        self.assertTrue(self.thread.is_alive(), self.outcome)

    def test_texts_the_game_sends_while_the_file_is_broken_are_kept_for_later(self):
        write_pending(self.mod, "はい")
        self.start()
        self.assertTrue(self.wait_for(lambda: make_id("はい") in Store.load(self.store_path).entries))
        self.write_store(self.BROKEN)
        self.assertTrue(self.wait_for(lambda: self.said_unreadable()), self.logs)
        write_pending(self.mod, "いいえ")
        time.sleep(0.3)
        self.assertTrue(self.thread.is_alive(), self.outcome)
        self.assertEqual(self.said_unreadable(), 1, self.logs)  # a new line is not a reason to say it all again
        self.fix_store({"はい": ""})
        # pending.txt was not read while the file was broken, so the line is still there to be ingested
        self.assertTrue(self.wait_for(lambda: make_id("いいえ") in Store.load(self.store_path).entries), self.logs)

    def test_nothing_is_sent_to_the_ai_while_the_file_is_broken(self):
        translator = FakeTranslator()
        write_pending(self.mod, "はい")
        self.start(translator=translator)
        self.assertTrue(self.wait_for(lambda: '"EN:はい"' in self.cache_text()), self.logs)
        calls = translator.calls
        self.write_store(self.BROKEN)
        self.assertTrue(self.wait_for(lambda: self.said_unreadable()), self.logs)
        write_pending(self.mod, "いいえ")
        time.sleep(0.3)
        self.assertEqual(translator.calls, calls)  # a translation that cannot be saved is not worth the GPU

    def test_the_rest_of_the_queue_waits_when_the_file_breaks_between_two_blocks(self):
        translator = FakeTranslator()
        translator.batch = 1  # one line per block: the second block is still queued after the first
        write_pending(self.mod, "はい", "いいえ")
        real_export = bridge.export_cache
        broke = []

        def export_then_break(store, mod_dir, version=None):
            result = real_export(store, mod_dir, version)
            if not broke:  # right after the first block: the file breaks and a new line shows up on screen
                broke.append(1)
                self.write_store(self.BROKEN)
                write_pending(self.mod, "また")
            return result

        with mock.patch.object(bridge, "export_cache", export_then_break):
            self.start(translator=translator)
            self.assertTrue(self.wait_for(lambda: self.said_unreadable()), self.logs)
            time.sleep(0.3)
        self.assertTrue(self.thread.is_alive(), self.outcome)
        self.assertEqual(translator.calls, 1, "the second block must not be sent while its result cannot be saved")
        self.fix_store({"はい": "", "いいえ": ""})
        self.assertTrue(self.wait_for(lambda: '"EN:はい"' in self.cache_text() and '"EN:いいえ"' in self.cache_text()
                                      and '"EN:また"' in self.cache_text()), self.logs)

    def serve_with_one_failed_read(self, fail_at: int) -> None:
        """The ``fail_at``-th read of the file raises (1st = start, 2nd = ingesting the line, 3rd = saving the block)."""
        write_pending(self.mod, "はい")
        real_load = Store.load.__func__
        calls = []

        def flaky(cls, path):
            calls.append(1)
            if len(calls) == fail_at:
                raise StoreError("simulated: the editor was still writing the file")
            return real_load(cls, path)

        with mock.patch.object(Store, "load", classmethod(flaky)):
            self.start(translator=FakeTranslator())
            self.assertTrue(self.wait_for(lambda: '"EN:はい"' in self.cache_text()), self.logs)
        self.assertNotIn("error", self.outcome)
        self.assertTrue(any("can be read again" in line for line in self.logs), self.logs)
        self.assertIn(make_id("はい"), Store.load(self.store_path).entries)  # the line was read again, not lost

    def test_a_read_that_fails_while_ingesting_a_line_is_retried_on_the_next_lap(self):
        self.serve_with_one_failed_read(2)

    def test_a_read_that_fails_while_saving_a_translation_is_retried_on_the_next_lap(self):
        self.serve_with_one_failed_read(3)

    def test_a_file_that_is_already_broken_at_start_ends_the_bridge_with_the_clear_error(self):
        with open(self.store_path, "w", encoding="utf-8") as fh:
            fh.write(self.BROKEN)
        with self.assertRaises(StoreError):
            bridge.run(self.store_path, self.mod, once=True, log=self.logs.append)


class ImageWorkerTests(unittest.TestCase):
    def setUp(self):
        from uetl import image_translate

        self.it = image_translate
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = os.path.join(self.tmp.name, "mod")
        os.makedirs(os.path.join(self.mod, "images"))
        self.store_path = os.path.join(self.tmp.name, "translations.json")

    def tearDown(self):
        self.tmp.cleanup()

    def test_cache_not_rewritten_when_unchanged(self):
        path = os.path.join(self.mod, "images", "cache.lua")
        entries = [{"ref": "/Game/A.A", "output": "C:/a.png", "width": 4, "height": 4, "id": "0001_A"}]
        first = self.it.write_cache(entries, path)
        mtime = os.stat(path).st_mtime_ns
        time.sleep(0.02)
        self.assertEqual(self.it.write_cache(list(entries), path), first)
        self.assertEqual(os.stat(path).st_mtime_ns, mtime)
        entries.append({"ref": "/Game/B.B", "output": "C:/b.png", "width": 4, "height": 4, "id": "0002_B"})
        self.assertGreater(self.it.write_cache(entries, path), first)

    def test_rerendered_png_bumps_cache_version(self):
        path = os.path.join(self.mod, "images", "cache.lua")
        png = os.path.join(self.tmp.name, "a.png")
        with open(png, "wb") as fh:
            fh.write(b"v1")
        entries = [{"ref": "/Game/A.A", "output": png, "width": 4, "height": 4, "id": "0001_A"}]
        first = self.it.write_cache(entries, path)
        time.sleep(0.02)
        with open(png, "wb") as fh:  # same path, new pixels (e.g. OCR fix + --force)
            fh.write(b"v2")
        self.assertGreater(self.it.write_cache(entries, path), first)

    def test_process_requests_never_writes_text_store(self):
        with Store.edit(self.store_path) as store:
            store.ensure("x")
        mtime = os.stat(self.store_path).st_mtime_ns
        self.it.process_requests(self.mod, self.store_path, FakeTranslator(), log=lambda _m: None)
        self.assertEqual(os.stat(self.store_path).st_mtime_ns, mtime)

    def test_failed_dump_is_not_retried_every_poll(self):
        dump = os.path.join(self.mod, "images", "dump", "0001_A.png")
        os.makedirs(os.path.dirname(dump), exist_ok=True)
        with open(dump, "wb") as fh:
            fh.write(b"not a png")
        line = "\t".join([
            "0001_A",
            base64.b64encode(b"/Game/A.A").decode(),
            base64.b64encode(dump.encode()).decode(),
            "64", "64", "",
        ])
        with open(os.path.join(self.mod, "images", "requests.txt"), "w", encoding="utf-8") as fh:
            fh.write(line + "\n")
        logs: list[str] = []
        self.it.process_requests(self.mod, self.store_path, None, log=logs.append)
        attempts = sum("OCR /Game/A.A" in m for m in logs)
        self.it.process_requests(self.mod, self.store_path, None, log=logs.append)
        self.assertEqual(sum("OCR /Game/A.A" in m for m in logs), attempts)

    def test_overrides_win_over_text_store(self):
        with Store.edit(self.store_path) as store:
            store.ensure("終了")
            store.set_translation(make_id("終了"), "End", status=STATUS_TRANSLATED)
        block = TextBlock(lines=[], text="終了", bbox=(0, 0, 1, 1))
        out = translate_blocks([block], None, Store.load(self.store_path), "ja", "en",
                               overrides={"終了": "Quit Game"})
        self.assertEqual(out["終了"], "Quit Game")


class ImageWatchTests(unittest.TestCase):
    """I8 / D10: one loop turns the dumps of a game into images, for the interface and for ``play``."""

    def setUp(self):
        from uetl import image_translate

        self.it = image_translate
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mod = os.path.join(self.tmp.name, "mod")
        self.images = os.path.join(self.mod, "images")
        os.makedirs(self.images)
        self.store_path = os.path.join(self.tmp.name, "translations.json")
        self.enabled = os.path.join(self.images, "enabled")
        with open(self.enabled, "w", encoding="utf-8") as fh:
            fh.write("1\n")
        self.requests = os.path.join(self.images, "requests.txt")
        self.logs: list[str] = []
        self.calls: list[object] = []

    def touch_requests(self, text="x"):
        with open(self.requests, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")

    def watch_in_thread(self, translator="T", **kwargs):
        """Run the loop in a thread; returns (thread, stop). Fake process_requests records the translator."""
        stop = threading.Event()

        def fake_process(mod_dir, store_path, tr, *args, **kw):
            self.calls.append(tr)
            return {}

        patcher = mock.patch.object(self.it, "process_requests", fake_process)
        patcher.start()
        self.addCleanup(patcher.stop)
        thread = threading.Thread(
            target=self.it.watch,
            args=(self.mod, self.store_path, translator, "ja", "en", stop),
            kwargs={"log": self.logs.append, "poll": 0.02, **kwargs}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (stop.set(), thread.join(timeout=5)))
        return thread, stop

    def wait_for(self, predicate, seconds=5.0):
        deadline = time.monotonic() + seconds
        while not predicate() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(predicate(), self.logs)

    def test_a_batch_is_processed_once_per_change_of_requests(self):
        self.touch_requests()
        thread, stop = self.watch_in_thread()
        self.wait_for(lambda: len(self.calls) == 1)
        time.sleep(0.2)  # many laps with nothing new
        self.assertEqual(len(self.calls), 1)
        self.touch_requests("more")
        self.wait_for(lambda: len(self.calls) == 2)
        stop.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.logs[-1], "[images] worker stopped")

    def test_it_says_why_it_ended(self):
        args = (self.mod, self.store_path, "T", "ja", "en")
        stopped = threading.Event()
        stopped.set()
        self.assertEqual(self.it.watch(*args, stopped, log=self.logs.append), "stop")
        os.remove(self.enabled)
        self.assertEqual(self.it.watch(*args, threading.Event(), log=self.logs.append), "disabled")
        with open(self.enabled, "w", encoding="utf-8") as fh:
            fh.write("1\n")
        self.touch_requests()

        def missing(*a, **k):
            raise ImportError("No module named 'numpy'")

        with mock.patch.object(self.it, "process_requests", missing):
            self.assertEqual(self.it.watch(*args, threading.Event(), log=self.logs.append, poll=0.01), "packages")

    def test_the_loop_ends_when_images_are_turned_off(self):
        thread, stop = self.watch_in_thread()
        time.sleep(0.1)
        os.remove(self.enabled)
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())

    def test_it_waits_while_the_caller_says_it_is_not_ready(self):
        self.touch_requests()
        state = {"reason": "[images] download the OCR models first"}
        thread, stop = self.watch_in_thread(ready=lambda: state["reason"])
        time.sleep(0.2)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.logs.count("[images] download the OCR models first"), 1)  # said once
        state["reason"] = ""
        self.wait_for(lambda: len(self.calls) == 1)

    def test_on_cycle_sees_the_images_folder_every_lap(self):
        seen: list[str] = []
        thread, stop = self.watch_in_thread(on_cycle=seen.append)
        self.wait_for(lambda: len(seen) >= 3)
        self.assertEqual(set(seen), {self.images})

    def test_a_failure_is_logged_and_the_loop_goes_on(self):
        stop = threading.Event()
        attempts: list[int] = []

        def flaky(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise RuntimeError("disk full")
            return {}

        self.touch_requests()
        with mock.patch.object(self.it, "process_requests", flaky):
            thread = threading.Thread(target=self.it.watch, args=(self.mod, self.store_path, "T", "ja", "en", stop),
                                      kwargs={"log": self.logs.append, "poll": 0.02}, daemon=True)
            thread.start()
            self.wait_for(lambda: any("failed: disk full" in line for line in self.logs))
            self.touch_requests("again")
            self.wait_for(lambda: len(attempts) == 2)
            stop.set()
            thread.join(timeout=5)

    def test_missing_packages_end_the_loop_with_a_message(self):
        stop = threading.Event()
        self.touch_requests()

        def missing(*args, **kwargs):
            raise ImportError("No module named 'cv2'")

        with mock.patch.object(self.it, "process_requests", missing):
            thread = threading.Thread(target=self.it.watch, args=(self.mod, self.store_path, "T", "ja", "en", stop),
                                      kwargs={"log": self.logs.append, "poll": 0.02}, daemon=True)
            thread.start()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(any("missing packages" in line and "cv2" in line for line in self.logs), self.logs)

    def test_a_new_cache_version_is_announced(self):
        stop = threading.Event()
        self.touch_requests()
        cache = os.path.join(self.images, "cache.lua")

        def writes_cache(*args, **kwargs):
            self.it.write_cache([{"ref": "/Game/A.A", "output": "C:/a.png", "width": 4, "height": 4,
                                  "id": "0001_A"}], cache)
            return {}

        with mock.patch.object(self.it, "process_requests", writes_cache):
            thread = threading.Thread(target=self.it.watch, args=(self.mod, self.store_path, "T", "ja", "en", stop),
                                      kwargs={"log": self.logs.append, "poll": 0.02}, daemon=True)
            thread.start()
            self.wait_for(lambda: any("cache updated" in line for line in self.logs))
            stop.set()
            thread.join(timeout=5)

    def test_the_translator_follows_the_settings(self):
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        self.touch_requests()
        changed = {"now": False}
        thread, stop = self.watch_in_thread(old, make_translator=lambda: new,
                                            config_changed=lambda: changed["now"] and not changed.update(now=False))
        self.wait_for(lambda: self.calls == [old])
        changed["now"] = True
        self.touch_requests("more")
        self.wait_for(lambda: self.calls == [old, new])
        self.assertTrue(old.closed)
        self.assertTrue(any("translator updated" in line for line in self.logs), self.logs)
        stop.set()
        thread.join(timeout=5)
        self.assertTrue(new.closed)  # made by the loop, closed by the loop

    def test_a_failed_rebuild_is_tried_again_and_the_languages_follow(self):
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        attempts: list[int] = []
        seen: list[tuple] = []

        def factory():
            attempts.append(1)
            if len(attempts) < 2:
                raise ValueError("not yet")
            return new

        changes = iter([True])
        stop = threading.Event()

        def fake_process(mod_dir, store_path, tr, source, target, **kw):
            seen.append((tr, source, target))
            return {}

        self.touch_requests()
        with mock.patch.object(self.it, "process_requests", fake_process):
            thread = threading.Thread(
                target=self.it.watch, args=(self.mod, self.store_path, old, "ja", "en", stop),
                kwargs={"log": self.logs.append, "poll": 0.02, "make_translator": factory,
                        "config_changed": lambda: next(changes, False), "retry_seconds": 0.05,
                        "languages": lambda: ("ko", "pt-BR")}, daemon=True)
            thread.start()
            self.wait_for(lambda: len(attempts) >= 2)
            time.sleep(0.1)
            self.touch_requests("more")
            self.wait_for(lambda: len(seen) >= 2)
            stop.set()
            thread.join(timeout=5)
        self.assertEqual(seen[0], (old, "ja", "en"))  # the first batch ran before the rebuild worked
        self.assertEqual(seen[-1], (new, "ko", "pt-BR"))  # a language change reaches the OCR too
        self.assertEqual(len([line for line in self.logs if "could not update the translator" in line]), 1)

    def test_a_translator_that_cannot_be_rebuilt_stays_and_says_so(self):
        old = SizedTranslator("OLD")
        self.touch_requests()

        def broken():
            raise ValueError("no such model")

        thread, stop = self.watch_in_thread(old, make_translator=broken, config_changed=lambda: True)
        self.wait_for(lambda: self.calls and all(call is old for call in self.calls))
        self.assertTrue(any("could not update the translator" in line and "no such model" in line
                            for line in self.logs), self.logs)
        self.assertFalse(old.closed)


class ProfileTests(unittest.TestCase):
    def test_unknown_slug_is_an_error(self):
        cfg = {"games": {"a": {"game_exe": "a.exe"}}, "current": "a"}
        self.assertEqual(config.active(cfg, None)[0], "a")
        with self.assertRaises(config.UnknownGameError):
            config.active(cfg, "b")

    def test_mod_dir_is_always_under_the_ue4ss_mods_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "Binaries", "Win64", "Game.exe")
            game = {"game_exe": exe}
            expected = os.path.join(os.path.dirname(exe), "Mods", "uetl_translator")
            self.assertEqual(profiles.mod_dir(game), expected)
            # a mod_dir left in an old config is not a choice any more (see ProfilesSingleSourceTests)
            self.assertEqual(profiles.mod_dir(dict(game, mod_dir=os.path.join(tmp, "custom_mod"))), expected)

    def test_zero_temperature_is_kept(self):
        opts = profiles.translate_options({"api": {"temperature": 0}})
        self.assertEqual(opts["temperature"], 0.0)

    def test_image_backend_comes_from_profile(self):
        cfg = {"api": {"backend": "ollama", "model": "text-model"}}
        game = {"images": {"backend": "ollama", "model": "image-model"}}
        self.assertEqual(profiles.image_options(cfg, game)["model"], "image-model")
        self.assertEqual(profiles.image_options(cfg, {})["model"], "text-model")

    def test_style_is_per_game(self):
        cfg = {"translation": {"style": "old global"}}
        self.assertEqual(profiles.translate_options(cfg, {"style": "RPG"})["style"], "RPG")
        self.assertEqual(profiles.translate_options(cfg, {"style": ""})["style"], "")
        # profiles saved before the move keep the old global text
        self.assertEqual(profiles.translate_options(cfg, {})["style"], "old global")

    def test_global_style_moves_into_each_game(self):
        from uetl import config  # noqa: PLC0415

        cfg = config.migrate({"translation": {"style": "drama"}, "games": {"a": {}, "b": {"style": "x"}}})
        self.assertEqual(cfg["games"]["a"]["style"], "drama")
        self.assertEqual(cfg["games"]["b"]["style"], "x")
        self.assertEqual(cfg["translation"]["style"], "")
        # without games the global text is kept for the first one added later
        cfg = config.migrate({"translation": {"style": "drama"}, "games": {}})
        self.assertEqual(cfg["translation"]["style"], "drama")


class ProfilesSingleSourceTests(unittest.TestCase):
    """5.3 / B13: profiles.py is the only place that knows where a game keeps its files."""

    def test_the_ue4ss_folder_is_the_one_with_the_ini(self):
        from uetl import installer  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            nested = os.path.join(tmp, "nested")
            os.makedirs(os.path.join(nested, "ue4ss"))
            exe = os.path.join(nested, "Game.exe")
            # a bare ue4ss\ folder without the ini is not a UE4SS install: the exe folder is the one
            self.assertEqual(profiles.ue4ss_dir({"game_exe": exe}), nested)
            self.assertEqual(installer.working_dir(nested), nested)
            self.assertEqual(profiles.ue4ss_dir_for_exe(exe), nested)
            with open(os.path.join(nested, "ue4ss", "UE4SS-settings.ini"), "w", encoding="utf-8") as fh:
                fh.write("[General]\n")
            self.assertEqual(profiles.ue4ss_dir({"game_exe": exe}), os.path.join(nested, "ue4ss"))
            self.assertEqual(installer.working_dir(nested), os.path.join(nested, "ue4ss"))
            self.assertTrue(profiles.mod_dir({"game_exe": exe}).endswith(
                os.path.join("ue4ss", "Mods", "uetl_translator")))

    def test_one_object_resolves_every_path_of_a_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "Binaries", "Win64", "Game-Win64-Shipping.exe")
            os.makedirs(os.path.join(tmp, "Binaries", "Win64", "ue4ss"))
            with open(os.path.join(tmp, "Binaries", "Win64", "ue4ss", "UE4SS-settings.ini"), "w") as fh:
                fh.write("[General]\n")
            data = {"game_exe": exe, "store": os.path.join(tmp, "profiles", "g", "translations.json"),
                    "source_lang": "ko", "lang": "pt-BR"}
            resolved = profiles.game("g", data)
            win64 = os.path.dirname(exe)
            self.assertEqual(resolved.slug, "g")
            self.assertEqual(resolved.exe_dir, win64)
            self.assertEqual(resolved.ue4ss_dir, os.path.join(win64, "ue4ss"))
            self.assertEqual(resolved.mod_dir, os.path.join(win64, "ue4ss", "Mods", "uetl_translator"))
            self.assertEqual(resolved.store, data["store"])
            self.assertEqual(resolved.images, os.path.join(resolved.mod_dir, "images"))
            self.assertEqual(resolved.pair, ("ko", "pt-BR"))
            # the same answers as the old dict helpers, which are now thin wrappers
            self.assertEqual(profiles.mod_dir(data), resolved.mod_dir)
            self.assertEqual(profiles.store_path(data), resolved.store)
            self.assertEqual(profiles.images_dir(data), resolved.images)
            # the dot questions
            self.assertFalse(resolved.mod_installed() and resolved.ue4ss_installed())
            os.makedirs(os.path.join(resolved.mod_dir, "scripts"))
            open(os.path.join(resolved.mod_dir, "scripts", "main.lua"), "w").close()
            open(os.path.join(win64, "dwmapi.dll"), "w").close()
            open(os.path.join(win64, "dwmapi.dll.uetl-off"), "w").close()
            self.assertTrue(resolved.mod_installed())
            self.assertTrue(resolved.ue4ss_installed())
            self.assertTrue(resolved.ue4ss_disabled())
            self.assertEqual(resolved.mod_flag(), os.path.join(resolved.mod_dir, "enabled.txt"))

    def test_the_mod_folder_is_never_a_profile_choice(self):
        # The UE4SS loads the mod only from <ue4ss>/Mods/<name> and the Lua side finds its own folder
        # there, so a profile has no mod_dir: an old config that still carries one is read without it.
        from dataclasses import fields  # noqa: PLC0415

        self.assertNotIn("mod_dir", {item.name for item in fields(profiles.GameProfile)})
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "Binaries", "Win64", "Game.exe")
            elsewhere = os.path.join(tmp, "elsewhere", "mod")
            resolved = profiles.game("g", {"game_exe": exe, "mod_dir": elsewhere})
            expected = os.path.join(os.path.dirname(exe), "Mods", "uetl_translator")
            self.assertEqual(resolved.mod_dir, expected)
            self.assertEqual(profiles.mod_dir({"game_exe": exe, "mod_dir": elsewhere}), expected)
            self.assertEqual(resolved.mod_flag(), os.path.join(expected, "enabled.txt"))
            self.assertEqual(resolved.images, os.path.join(expected, "images"))

    def test_a_profile_keeps_an_empty_style_but_drops_the_other_empties(self):
        profile = profiles.GameProfile.from_dict(
            {"style": "", "lang": "", "launcher_exe": "", "images": None, "nonsense": 1, "source_lang": "ko"}
        )
        self.assertEqual(profile.style, "")  # an empty style is a choice; a missing one inherits
        self.assertEqual((profile.lang, profile.source_lang), ("en", "ko"))
        self.assertEqual(profile.launcher_exe, "")
        self.assertEqual(profiles.GameProfile.from_dict({}).style, None)
        written = profiles.GameProfile.from_dict({"style": ""}).to_dict()
        self.assertEqual(written.get("style"), "", "an empty style survives the round trip")
        self.assertNotIn("last_used", written, "an unset field stays absent")
        self.assertEqual((written["source_lang"], written["lang"]), ("ja", "en"))

    def test_the_mod_name_is_defined_only_in_profiles(self):
        offenders = []
        for folder in ("uetl", os.path.join("uetl", "gui"), os.path.join("uetl", "gui", "api")):
            for name in sorted(os.listdir(os.path.join(ROOT, folder))):
                if not name.endswith(".py"):
                    continue
                source = open(os.path.join(ROOT, folder, name), encoding="utf-8").read()
                if 'MOD_NAME = "' in source and name != "profiles.py":
                    offenders.append(os.path.join(folder, name))
                if "installer.MOD_NAME" in source:
                    offenders.append(os.path.join(folder, name) + " (uses installer.MOD_NAME)")
        self.assertEqual(offenders, [], "MOD_NAME belongs to profiles.py")

    def test_the_defaults_are_written_once(self):
        from uetl import ai, defaults, google_web, translator_base  # noqa: PLC0415

        api = config.DEFAULTS["api"]
        self.assertEqual(api["url"], defaults.DEFAULT_URL)
        self.assertEqual(api["batch"], defaults.DEFAULT_BATCH)
        self.assertEqual(api["keep_alive"], defaults.DEFAULT_KEEP_ALIVE)
        self.assertEqual(api["keep_alive"], "2m")
        live = ai.Translator(url="http://127.0.0.1:1/api/generate", model="x")
        self.assertEqual((live.batch, live.keep_alive), (defaults.DEFAULT_BATCH, defaults.DEFAULT_KEEP_ALIVE))
        self.assertEqual(translator_base.BaseTranslator().batch, defaults.DEFAULT_BATCH)
        self.assertEqual(google_web.GoogleWebTranslator(fetch=lambda _url: "").batch, defaults.DEFAULT_BATCH)
        self.assertEqual(profiles.translate_options({})["url"], defaults.DEFAULT_URL)
        self.assertEqual(profiles.translate_options({})["keep_alive"], "2m")
        url_owners, number_owners = [], []
        for folder in ("uetl", os.path.join("uetl", "gui"), os.path.join("uetl", "gui", "api")):
            for name in sorted(os.listdir(os.path.join(ROOT, folder))):
                if not name.endswith(".py"):
                    continue
                source = open(os.path.join(ROOT, folder, name), encoding="utf-8").read()
                if "127.0.0.1:11434" in source and name != "defaults.py":
                    url_owners.append(name)
                if re.search(r"batch: int = \d", source) or '"30m"' in source:
                    number_owners.append(name)
        self.assertEqual(url_owners, [], "the Ollama URL is written only in defaults.py")
        self.assertEqual(number_owners, [], "batch/keep_alive defaults come from defaults.py")

    def test_the_example_config_and_the_docstring_match_the_dataclass(self):
        from dataclasses import fields  # noqa: PLC0415

        wanted = {item.name for item in fields(profiles.GameProfile)}
        example = json.load(open(os.path.join(ROOT, "uetl.config.example.json"), encoding="utf-8"))
        self.assertEqual(set(example["games"]["mygame"]), wanted, "uetl.config.example.json")
        block = config.__doc__.split('"mygame": {', 1)[1].split("}", 1)[0]
        self.assertEqual(set(re.findall(r'"([a-z_]+)":', block)), wanted, "the config.py docstring")
        known = [key for key in example["games"]["mygame"] if key]  # every example key is read by the code
        self.assertEqual([key for key in known if key not in wanted], [])

    def test_turning_ue4ss_and_the_mod_on_and_off_lives_in_one_place(self):
        from uetl import installer  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "Binaries", "Win64", "Game.exe")
            game_dir = os.path.dirname(exe)
            os.makedirs(game_dir)
            self.assertEqual(installer.ue4ss_state(game_dir), "missing")
            self.assertFalse(installer.set_ue4ss_enabled(game_dir, True), "nothing to turn on")
            open(os.path.join(game_dir, "dwmapi.dll"), "w").close()
            self.assertEqual(installer.ue4ss_state(game_dir), "on")
            self.assertTrue(installer.set_ue4ss_enabled(game_dir, False))
            self.assertEqual(installer.ue4ss_state(game_dir), "off")
            self.assertFalse(installer.set_ue4ss_enabled(game_dir, False), "already off")
            self.assertTrue(installer.set_ue4ss_enabled(game_dir, True))
            self.assertEqual(installer.ue4ss_state(game_dir), "on")

            resolved = profiles.game("g", {"game_exe": exe})
            os.makedirs(os.path.join(resolved.mod_dir, "scripts"))
            open(os.path.join(resolved.mod_dir, "scripts", "main.lua"), "w").close()
            os.makedirs(os.path.join(resolved.ue4ss_dir, "Mods"), exist_ok=True)
            with open(os.path.join(resolved.ue4ss_dir, "Mods", "mods.txt"), "w", encoding="utf-8") as fh:
                fh.write("uetl_translator : 1\n")
            self.assertIs(installer.mod_enabled(resolved.ue4ss_dir), True)
            self.assertTrue(installer.set_mod_enabled(resolved.ue4ss_dir, False))
            self.assertIs(installer.mod_enabled(resolved.ue4ss_dir), False)
            self.assertFalse(os.path.exists(resolved.mod_flag()), "enabled.txt is gone")
            self.assertTrue(installer.set_mod_enabled(resolved.ue4ss_dir, True))
            self.assertIs(installer.mod_enabled(resolved.ue4ss_dir), True)
            self.assertTrue(os.path.exists(resolved.mod_flag()))


class SingleInstanceTests(unittest.TestCase):
    """The shortcut opens the interface once, as an independent process."""

    def test_mutex_is_seen_by_other_processes(self):
        from uetl import single_instance

        if os.name != "nt":
            self.skipTest("named mutex is Windows-only")
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "from uetl import single_instance as s; print(s.ui_running())"
        )

        def other_process_sees() -> str:
            return subprocess.run([sys.executable, "-c", code, ROOT], capture_output=True,
                                  text=True, encoding="utf-8", timeout=60).stdout.strip()

        if single_instance.ui_running():
            self.skipTest("a real uetl interface is open on this machine")
        self.assertEqual(other_process_sees(), "False")
        single_instance.claim_ui()
        self.assertEqual(other_process_sees(), "True")

    def test_open_ui_starts_detached_independent_process(self):
        from unittest.mock import patch

        from uetl import single_instance

        with patch.object(single_instance, "ui_running", return_value=False),                 patch.object(single_instance.subprocess, "Popen") as popen:
            self.assertTrue(single_instance.open_ui(log=lambda _m: None))
        args, kwargs = popen.call_args
        self.assertTrue(args[0][-1].endswith("uetl-ui.py") or args[0] == [sys.executable])
        self.assertEqual(kwargs["env"].get("PYINSTALLER_RESET_ENVIRONMENT"), "1")

    def test_open_ui_goes_on_when_its_window_is_up(self):
        """The game opens next: a window that shows up after the one of the game takes the front from it."""
        from types import SimpleNamespace

        from uetl import single_instance

        def waited(wait: float, shown_after: float = 1e9, alive_until: float = 1e9, can_tell: bool = True) -> float:
            clock = [0.0]

            def sleep(seconds: float) -> None:
                clock[0] += seconds
                if clock[0] > 60:
                    raise AssertionError("it never goes on")

            process = SimpleNamespace(poll=lambda: None if clock[0] < alive_until else 1)
            with mock.patch.object(single_instance, "ui_running", return_value=False), \
                    mock.patch.object(single_instance.subprocess, "Popen", return_value=process), \
                    mock.patch.object(single_instance, "ui_window_shown",
                                      lambda: clock[0] >= shown_after if can_tell else None), \
                    mock.patch.object(single_instance, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)):
                self.assertTrue(single_instance.open_ui(log=lambda _m: None, wait=wait))
            return clock[0]

        self.assertAlmostEqual(waited(5, shown_after=1.0), 1.0, delta=0.1)  # its window is up
        self.assertAlmostEqual(waited(5), 5.0, delta=0.1)  # it takes too long: the game does not wait for ever
        self.assertAlmostEqual(waited(5, alive_until=0.5), 0.5, delta=0.1)  # it ended without a window
        self.assertEqual(waited(0), 0.0)
        self.assertEqual(waited(5, can_tell=False), 0.0)  # outside Windows
        with mock.patch.object(single_instance, "_user32", lambda: None):
            self.assertIsNone(single_instance.ui_window_shown())

    def test_open_ui_skips_when_already_open(self):
        from unittest.mock import patch

        from uetl import single_instance

        with patch.object(single_instance, "ui_running", return_value=True),                 patch.object(single_instance.subprocess, "Popen") as popen:
            self.assertFalse(single_instance.open_ui(log=lambda _m: None))
        popen.assert_not_called()

    def test_a_second_interface_process_does_not_get_the_claim(self):
        """B12: CreateMutex succeeds for a name that exists; only GetLastError() == 183 says so."""
        from uetl import single_instance

        if os.name != "nt":
            self.skipTest("named mutex is Windows-only")
        if single_instance.ui_running():
            self.skipTest("a real uetl interface is open on this machine")
        # two child processes, so this test process never holds the mutex itself
        first = (
            "import sys, time; sys.path.insert(0, sys.argv[1]);"
            "from uetl import single_instance as s; print(s.claim_ui(), s.claim_ui(), flush=True); time.sleep(30)"
        )
        second = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "from uetl import single_instance as s; print(s.claim_ui())"
        )
        holder = subprocess.Popen([sys.executable, "-c", first, ROOT], stdout=subprocess.PIPE,
                                  text=True, encoding="utf-8")
        try:
            self.assertEqual(holder.stdout.readline().strip(), "True True")  # the first is the interface
            answer = subprocess.run([sys.executable, "-c", second, ROOT], capture_output=True,
                                    text=True, encoding="utf-8", timeout=60).stdout.strip()
            self.assertEqual(answer, "False")
        finally:
            holder.kill()
            holder.wait(timeout=10)
            holder.stdout.close()
            deadline = time.monotonic() + 5  # Windows drops the dead process's mutex a moment later
            while single_instance.ui_running() and time.monotonic() < deadline:
                time.sleep(0.05)

    def test_a_released_claim_can_be_taken_by_the_next_interface(self):
        """After WebView2 is installed the app starts again: the new process must not find the old one's claim."""
        from uetl import single_instance

        if os.name != "nt":
            self.skipTest("named mutex is Windows-only")
        if single_instance.ui_running():
            self.skipTest("a real uetl interface is open on this machine")
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "from uetl import single_instance as s; s.release_ui();"  # without a claim it does nothing
            "print(s.claim_ui(), s.ui_running()); s.release_ui(); print(s.ui_running(), s.claim_ui())"
        )
        answer = subprocess.run([sys.executable, "-c", code, ROOT], capture_output=True,
                                text=True, encoding="utf-8", timeout=60).stdout.split()
        self.assertEqual(answer, ["True", "True", "False", "True"])

    class _Windows:
        """user32 with these windows, front to back, all with the title of the interface."""

        def __init__(self, *windows: tuple[int, str]) -> None:
            self.windows = windows
            self.asked = ""
            self.calls: list[tuple] = []

        def FindWindowExW(self, parent, after, cls, title):  # noqa: N802
            self.asked = title
            ids = [hwnd for hwnd, _name in self.windows]
            rest = ids[ids.index(after) + 1:] if after else ids
            return rest[0] if rest else None

        def GetClassNameW(self, hwnd, buffer, size):  # noqa: N802
            buffer.value = dict(self.windows)[hwnd]
            return len(buffer.value)

        def IsIconic(self, hwnd):  # noqa: N802
            return True

        def IsWindowVisible(self, hwnd):  # noqa: N802
            return True

        def ShowWindow(self, hwnd, how):  # noqa: N802
            self.calls.append(("show", hwnd, how))

        def SetForegroundWindow(self, hwnd):  # noqa: N802
            self.calls.append(("front", hwnd))
            return True

    def test_the_existing_window_is_brought_to_the_front(self):
        """Also behind the windows the taskbar of Windows 11 keeps with the same title (measured: 13 of them)."""
        from uetl import single_instance

        of_taskbar = "Windows.Internal.Shell.TabProxyWindow"
        windows = self._Windows((11, of_taskbar), (12, of_taskbar), (77, "WindowsForms10.Window.8.app.0.aec740_r12_ad1"))
        with mock.patch.object(single_instance, "_user32", lambda: windows):
            self.assertTrue(single_instance.focus_existing_window())
            self.assertTrue(single_instance.ui_window_shown())
        self.assertEqual(windows.asked, single_instance.WINDOW_TITLE)
        self.assertEqual(windows.calls, [("show", 77, 9), ("front", 77)])

    def test_no_window_to_focus_is_a_plain_false(self):
        from uetl import single_instance

        for windows in (self._Windows(), self._Windows((11, "Windows.Internal.Shell.TabProxyWindow"))):
            with mock.patch.object(single_instance, "_user32", lambda: windows):
                self.assertFalse(single_instance.focus_existing_window())
                self.assertFalse(single_instance.ui_window_shown())
            self.assertEqual(windows.calls, [])

    def test_the_window_title_is_the_one_the_app_creates(self):
        from uetl import single_instance

        source = open(os.path.join(ROOT, "uetl", "gui", "app.py"), encoding="utf-8").read()
        self.assertIn("single_instance.WINDOW_TITLE", source)
        self.assertNotIn("Unreal Game Translator", source)  # one place for the text

    def test_run_exits_when_another_interface_is_open(self):
        from uetl import single_instance
        from uetl.gui import app

        with mock.patch.object(single_instance, "claim_ui", return_value=False), \
                mock.patch.object(single_instance, "focus_existing_window", return_value=True) as focus, \
                mock.patch.object(app, "Api") as api:
            self.assertEqual(app.run(dev=True), 0)
        focus.assert_called_once()
        api.assert_not_called()  # no second Api, so no second bridge


class InstallerSyncTests(unittest.TestCase):
    def test_update_in_place_keeps_data_and_survives_locked_file(self):
        from uetl import installer
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "src")
            dest = os.path.join(tmp, "dest")
            os.makedirs(os.path.join(src, "scripts"))
            os.makedirs(os.path.join(dest, "scripts"))
            os.makedirs(os.path.join(dest, "images", "dst"))
            for path, body in {
                os.path.join(src, "enabled.txt"): "",
                os.path.join(src, "scripts", "main.lua"): "new",
                os.path.join(dest, "scripts", "main.lua"): "old",
                os.path.join(dest, "scripts", "gone.lua"): "obsolete",
                os.path.join(dest, "cache.lua"): "-- version 1",
                os.path.join(dest, "images", "dst", "a.png"): "png",
                os.path.join(dest, "pending.txt"): "x",
            }.items():
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(body)
            # the game keeps pending.txt open while it runs
            with open(os.path.join(dest, "pending.txt"), "a", encoding="utf-8"):
                installer._sync_mod_files(src, dest)
            with open(os.path.join(dest, "scripts", "main.lua"), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), "new")
            self.assertFalse(os.path.exists(os.path.join(dest, "scripts", "gone.lua")))
            for kept in ("cache.lua", "pending.txt", os.path.join("images", "dst", "a.png")):
                self.assertTrue(os.path.exists(os.path.join(dest, kept)), kept)
            # the on/off switch belongs to the user: copying the mod never flips it
            self.assertFalse(os.path.exists(os.path.join(dest, "enabled.txt")))
            with open(os.path.join(dest, "enabled.txt"), "w", encoding="utf-8"):
                pass
            installer._sync_mod_files(src, dest)
            self.assertTrue(os.path.exists(os.path.join(dest, "enabled.txt")), "an enabled.txt already there stays")


class ModStatusTests(unittest.TestCase):
    """The game runs a copy of the mod: after uetl is updated, the copy has to follow (C1)."""

    def setUp(self):
        from uetl import installer

        self.installer = installer
        self.tmp = tempfile.TemporaryDirectory()
        self.source = os.path.join(self.tmp.name, "source")
        os.makedirs(os.path.join(self.source, "scripts"))
        self.write(self.source, "scripts/main.lua", "-- v1 main\n")
        self.write(self.source, "scripts/images.lua", "local CONFIG = { debug = false }\n")
        self.write(self.source, "enabled.txt", "")
        self.game = os.path.join(self.tmp.name, "game")
        self.exe = os.path.join(self.game, "Test-Win64-Shipping.exe")
        self.work = os.path.join(self.game, "ue4ss")
        os.makedirs(self.work)
        open(self.exe, "wb").close()
        open(os.path.join(self.work, "UE4SS-settings.ini"), "w", encoding="utf-8").close()
        self.mod = os.path.join(self.work, "Mods", "uetl_translator")

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def write(base, rel, text):
        path = os.path.join(base, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)

    @staticmethod
    def read(base, rel):
        with open(os.path.join(base, *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def install(self):
        with mock.patch.object(self.installer, "log", lambda _m: None):
            self.installer.install_mod(self.exe, self.source)

    def status(self):
        return self.installer.mod_status(self.work, self.source)

    def test_missing_then_current_after_install(self):
        self.assertEqual(self.status(), "missing")
        self.install()
        self.assertEqual(self.status(), "current")
        self.assertTrue(os.path.isfile(os.path.join(self.mod, ".uetl-mod.json")), "the copy writes its manifest")

    def test_a_new_app_version_makes_the_copy_outdated_and_update_brings_it_back(self):
        self.install()
        self.write(self.mod, "cache.lua", "-- version 7\n")
        self.write(self.mod, "images/dst/a.png", "png")
        self.installer.set_mod_enabled(self.work, False)  # the player turned it off
        with open(os.path.join(self.work, "Mods", "mods.txt"), encoding="utf-8") as fh:
            listing = fh.read()
        self.write(self.source, "scripts/main.lua", "-- v2 main\n")
        check = self.installer.mod_check(self.mod, self.source)
        self.assertEqual((check["status"], check["outdated"]), ("outdated", ["scripts/main.lua"]))
        self.assertTrue(self.installer.update_mod(self.exe, self.source))
        self.assertEqual(self.status(), "current")
        self.assertEqual(self.read(self.mod, "scripts/main.lua"), "-- v2 main\n")
        self.assertEqual(self.read(self.mod, "cache.lua"), "-- version 7\n")
        self.assertTrue(os.path.isfile(os.path.join(self.mod, "images", "dst", "a.png")))
        self.assertIs(self.installer.mod_enabled(self.work), False, "the switch stays as the player left it")
        with open(os.path.join(self.work, "Mods", "mods.txt"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), listing, "mods.txt is not touched")
        self.assertFalse(self.installer.update_mod(self.exe, self.source), "nothing left to copy")

    def test_a_file_edited_by_hand_is_edited_and_not_overwritten(self):
        self.install()
        self.write(self.mod, "scripts/images.lua", "local CONFIG = { debug = true }\n")
        self.write(self.source, "scripts/main.lua", "-- v2 main\n")
        check = self.installer.mod_check(self.mod, self.source)
        self.assertEqual((check["status"], check["edited"]), ("edited", ["scripts/images.lua"]))
        self.assertFalse(self.installer.update_mod(self.exe, self.source))
        self.assertEqual(self.read(self.mod, "scripts/images.lua"), "local CONFIG = { debug = true }\n")
        self.assertEqual(self.read(self.mod, "scripts/main.lua"), "-- v1 main\n")
        self.assertTrue(self.installer.update_mod(self.exe, self.source, overwrite_edited=True))
        self.assertEqual(self.status(), "current")

    def test_an_install_from_before_the_manifest_counts_as_outdated(self):
        self.write(self.mod, "scripts/main.lua", "-- old main\n")
        self.write(self.mod, "scripts/images.lua", "local CONFIG = { debug = false }\n")
        self.assertEqual(self.status(), "outdated")
        self.write(self.mod, "scripts/main.lua", "-- v1 main\n")
        self.assertEqual(self.status(), "current", "same content, manifest or not")

    def test_a_file_the_new_version_dropped_or_added(self):
        self.install()
        os.remove(os.path.join(self.source, "scripts", "images.lua"))
        self.assertEqual(self.installer.mod_check(self.mod, self.source)["outdated"], ["scripts/images.lua"])
        self.assertTrue(self.installer.update_mod(self.exe, self.source))
        self.assertFalse(os.path.exists(os.path.join(self.mod, "scripts", "images.lua")))
        self.assertEqual(self.status(), "current")
        self.write(self.source, "scripts/new.lua", "-- added\n")
        self.assertEqual(self.installer.mod_check(self.mod, self.source)["outdated"], ["scripts/new.lua"])

    def test_play_updates_an_outdated_copy_and_leaves_an_edited_one(self):
        from uetl import cli

        self.install()
        self.write(self.source, "scripts/main.lua", "-- v2 main\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.sync_installed_mod(self.mod, self.source), "outdated")
        self.assertIn("[play] mod updated (scripts/main.lua)", out.getvalue())
        self.assertEqual(self.status(), "current")
        self.write(self.mod, "scripts/images.lua", "-- mine\n")
        self.write(self.source, "scripts/main.lua", "-- v3 main\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(cli.sync_installed_mod(self.mod, self.source), "edited")
        self.assertIn("scripts/images.lua", out.getvalue())
        self.assertEqual(self.read(self.mod, "scripts/main.lua"), "-- v2 main\n")

    def test_reinstall_with_ue4ss_in_place_does_not_download(self):
        open(os.path.join(self.game, "dwmapi.dll"), "wb").close()
        self.write(self.work, "UE4SS.dll", "someone's ue4ss")
        with mock.patch.object(self.installer, "fetch_json", side_effect=AssertionError("no network")), \
                mock.patch.object(self.installer, "download", side_effect=AssertionError("no network")), \
                mock.patch.object(self.installer, "log", lambda _m: None):
            self.assertEqual(self.installer.install(self.exe, self.source), 0)
        self.assertEqual(self.status(), "current")
        self.assertEqual(self.read(self.work, "UE4SS.dll"), "someone's ue4ss", "UE4SS itself is not touched")


class PruneTypingPiecesTests(unittest.TestCase):
    """Old stores keep the steps of typing animations; prune finds them by the chain (T1)."""

    @staticmethod
    def entry(source, second):
        return SimpleNamespace(source=source, first_seen=f"2026-11-20T10:{second // 60:02d}:{second % 60:02d}Z")

    def pieces(self, entries):
        from uetl import prune
        return prune.typing_pieces(entries)

    def test_a_typing_chain_goes_and_its_final_text_stays(self):
        line = "ゆっくり休んでいってね"
        entries = [self.entry(line[:n], n) for n in range(1, len(line) + 1)]
        pairs = self.pieces(entries)
        self.assertEqual([p for p, _f in pairs], [line[:n] for n in range(1, len(line))])
        self.assertTrue(all(f == line for _p, f in pairs))

    def test_a_label_and_a_longer_label_stay(self):
        entries = [self.entry("設定", 0), self.entry("設定画面", 1), self.entry("設定を適用して再起動", 2)]
        self.assertEqual(self.pieces(entries), [], "two links, or a jump of more than 3 letters, is no animation")

    def test_a_chain_padded_with_full_width_spaces(self):
        line = "まだまだ"
        entries = [self.entry(line[:n] + "　" * (len(line) - n), n) for n in range(1, len(line) + 1)]
        pairs = self.pieces(entries)
        self.assertEqual(sorted(p for p, _f in pairs), sorted(e.source for e in entries[:-1]))
        self.assertTrue(all(f == line for _p, f in pairs))

    def test_a_chain_seen_minutes_apart_stays(self):
        entries = [self.entry("はじ", 0), self.entry("はじめ", 300), self.entry("はじめか", 600),
                   self.entry("はじめから", 601)]
        pairs = self.pieces(entries)
        self.assertEqual([p for p, _f in pairs], ["はじめか"], "only the link within 30 s of the final text")

    def test_prune_shows_by_default_and_applies_with_a_backup(self):
        from uetl import cli
        from uetl.store import Store

        line = "ゆっくり休んでいってね"
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "translations.json")
            mod_dir = os.path.join(tmp, "mod")
            os.makedirs(mod_dir)
            with Store.edit(path) as store:
                for n in range(1, len(line) + 1):
                    store.ensure(line[:n])
                store.ensure("設定")
                for e in store.entries.values():
                    e.first_seen = "2026-11-20T10:00:00Z"
                    store.set_translation(e.id, "EN " + e.source)
            argv = ["prune", "--store", path, "--mod-dir", mod_dir]

            def run(extra=()):  # the parser and the command, without the real uetl.config.json
                args = cli.build_parser().parse_args(argv + list(extra))
                return args.func(args, {})

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(run(), 0)
            self.assertIn("10 of 12", out.getvalue())
            self.assertEqual(len(Store.load(path).entries), 12, "without --apply nothing changes")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(run(["--apply"]), 0)
            left = sorted(e.source for e in Store.load(path).entries.values())
            self.assertEqual(left, sorted([line, "設定"]))
            backups = [n for n in os.listdir(tmp) if n.startswith("translations.json.bak-")]
            self.assertEqual(len(backups), 1)
            self.assertEqual(len(Store.load(os.path.join(tmp, backups[0])).entries), 12)
            with open(os.path.join(mod_dir, "cache.lua"), encoding="utf-8") as fh:
                cache = fh.read()
            self.assertIn("EN " + line, cache)
            self.assertNotIn("EN " + line[:3] + '"', cache)


class ModSwitchTests(unittest.TestCase):
    """Turning the mod off really turns it off (N4): UE4SS loads it when enabled.txt exists OR mods.txt says 1."""

    def setUp(self):
        from uetl import installer

        self.installer = installer
        self.tmp = tempfile.TemporaryDirectory()
        self.work = os.path.join(self.tmp.name, "ue4ss")
        self.mod = os.path.join(self.work, "Mods", "uetl_translator")
        self.mods_txt = os.path.join(self.work, "Mods", "mods.txt")
        os.makedirs(os.path.join(self.mod, "scripts"))

    def tearDown(self):
        self.tmp.cleanup()

    def install_files(self, *, flag: bool, listed: str | None):
        with open(os.path.join(self.mod, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
            fh.write("-- mod\n")
        if flag:
            open(os.path.join(self.mod, "enabled.txt"), "w", encoding="utf-8").close()
        if listed is not None:
            with open(self.mods_txt, "w", encoding="utf-8") as fh:
                fh.write(f"Other : 1\nuetl_translator : {listed}\nKeybinds : 1\n")

    def flag_exists(self) -> bool:
        return os.path.exists(os.path.join(self.mod, "enabled.txt"))

    def listed(self) -> str:
        with open(self.mods_txt, encoding="utf-8") as fh:
            return next(line.split(":")[1].strip() for line in fh if line.startswith("uetl_translator"))

    def test_off_removes_enabled_txt_and_writes_zero_in_mods_txt(self):
        self.install_files(flag=True, listed="1")
        self.assertIs(self.installer.mod_enabled(self.work), True)
        self.assertTrue(self.installer.set_mod_enabled(self.work, False))
        self.assertFalse(self.flag_exists())
        self.assertEqual(self.listed(), "0")
        self.assertIs(self.installer.mod_enabled(self.work), False)
        self.assertFalse(self.installer.set_mod_enabled(self.work, False), "nothing left to change")
        with open(self.mods_txt, encoding="utf-8") as fh:
            self.assertIn("Other : 1", fh.read())  # the other mods are untouched

    def test_on_recreates_enabled_txt_and_writes_one(self):
        self.install_files(flag=False, listed="0")
        self.assertIs(self.installer.mod_enabled(self.work), False)
        self.assertTrue(self.installer.set_mod_enabled(self.work, True))
        self.assertTrue(self.flag_exists())
        self.assertEqual(self.listed(), "1")
        self.assertIs(self.installer.mod_enabled(self.work), True)

    def test_either_switch_alone_counts_as_enabled(self):
        self.install_files(flag=True, listed="0")  # what the old "off" left behind
        self.assertIs(self.installer.mod_enabled(self.work), True)
        os.remove(os.path.join(self.mod, "enabled.txt"))
        self.assertIs(self.installer.mod_enabled(self.work), False)
        with open(self.mods_txt, "w", encoding="utf-8") as fh:
            fh.write("uetl_translator : 1\n")
        self.assertIs(self.installer.mod_enabled(self.work), True)
        os.remove(self.mods_txt)
        self.assertIs(self.installer.mod_enabled(self.work), False)
        open(os.path.join(self.mod, "enabled.txt"), "w", encoding="utf-8").close()
        self.assertIs(self.installer.mod_enabled(self.work), True, "enabled.txt alone, no mods.txt")

    def test_off_works_when_mods_txt_does_not_list_the_mod(self):
        self.install_files(flag=True, listed=None)
        self.assertTrue(self.installer.set_mod_enabled(self.work, False))
        self.assertIs(self.installer.mod_enabled(self.work), False)

    def test_a_mod_that_is_not_installed_has_no_state(self):
        os.rmdir(os.path.join(self.mod, "scripts"))  # the mod folder is there but empty
        self.assertIsNone(self.installer.mod_enabled(self.work))
        self.assertFalse(self.installer.set_mod_enabled(self.work, False))
        self.assertFalse(self.installer.set_mod_enabled(self.work, True))
        self.assertFalse(os.path.exists(os.path.join(self.mod, "enabled.txt")))

    def test_the_old_mod_state_functions_are_gone(self):
        self.assertFalse(hasattr(self.installer, "set_mod_state"))
        self.assertFalse(hasattr(self.installer, "mod_state"))

    # ---- reinstalling must not flip the switch
    def run_install(self, mod_source, *, off: bool | None = None, listed: bool = True):
        exe_dir = os.path.join(self.tmp.name, "game")
        exe = os.path.join(exe_dir, "Test-Win64-Shipping.exe")
        os.makedirs(os.path.join(exe_dir, "ue4ss"), exist_ok=True)
        open(exe, "wb").close()
        open(os.path.join(exe_dir, "ue4ss", "UE4SS-settings.ini"), "w", encoding="utf-8").close()
        work = os.path.join(exe_dir, "ue4ss")
        if off is not None:  # an existing install, switched on or off
            mod = os.path.join(work, "Mods", "uetl_translator")
            os.makedirs(os.path.join(mod, "scripts"), exist_ok=True)
            open(os.path.join(mod, "scripts", "main.lua"), "w", encoding="utf-8").close()
            if listed:
                with open(os.path.join(work, "Mods", "mods.txt"), "w", encoding="utf-8") as fh:
                    fh.write(f"uetl_translator : {0 if off else 1}\n")
            if not off:
                open(os.path.join(mod, "enabled.txt"), "w", encoding="utf-8").close()
        with mock.patch.object(self.installer, "log", lambda _m: None):
            self.installer.install_mod(exe, mod_source)
        return work

    def make_source(self):
        source = os.path.join(self.tmp.name, "source")
        os.makedirs(os.path.join(source, "scripts"))
        for name in (os.path.join("scripts", "main.lua"), "enabled.txt"):
            with open(os.path.join(source, name), "w", encoding="utf-8") as fh:
                fh.write("x")
        return source

    def test_a_fresh_install_is_enabled(self):
        work = self.run_install(self.make_source())
        self.assertIs(self.installer.mod_enabled(work), True)
        self.assertTrue(os.path.exists(os.path.join(work, "Mods", "uetl_translator", "enabled.txt")))

    def test_reinstalling_a_disabled_mod_keeps_it_disabled(self):
        work = self.run_install(self.make_source(), off=True)
        self.assertIs(self.installer.mod_enabled(work), False)
        self.assertFalse(os.path.exists(os.path.join(work, "Mods", "uetl_translator", "enabled.txt")))

    def test_reinstalling_a_disabled_mod_that_mods_txt_does_not_list_keeps_it_disabled(self):
        work = self.run_install(self.make_source(), off=True, listed=False)
        self.assertIs(self.installer.mod_enabled(work), False)
        self.assertIs(self.installer.mod_listing(work), False, "the line ensure_mod_listed adds is turned back to 0")

    def test_reinstalling_an_enabled_mod_keeps_it_enabled(self):
        work = self.run_install(self.make_source(), off=False)
        self.assertIs(self.installer.mod_enabled(work), True)


def make_zip(members: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return buf.getvalue()


class Ue4ssInstallTests(unittest.TestCase):
    """installer.install checks what it downloaded and never overwrites the user's UE4SS files (N8)."""

    ZIP = {
        "dwmapi.dll": "proxy",
        "ue4ss/UE4SS.dll": "core",
        "ue4ss/UE4SS-settings.ini": "[General]\nbUseUObjectArrayCache = true\n",
        "ue4ss/Mods/mods.txt": "; Mods sorted by load order\nBPModLoaderMod : 1\nCheatManagerEnablerMod : 0\nKeybinds : 1\n",
    }

    def setUp(self):
        from uetl import installer

        self.installer = installer
        self.tmp = tempfile.TemporaryDirectory()
        self.game = os.path.join(self.tmp.name, "game")
        os.makedirs(self.game)
        self.exe = os.path.join(self.game, "Test-Win64-Shipping.exe")
        open(self.exe, "wb").close()
        self.source = os.path.join(self.tmp.name, "source")
        os.makedirs(os.path.join(self.source, "scripts"))
        with open(os.path.join(self.source, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
            fh.write("-- mod\n")

    def tearDown(self):
        self.tmp.cleanup()

    def release(self, blob: bytes, **asset) -> dict:
        return {"tag_name": "v9", "assets": [dict(
            {"name": "UE4SS_v9.zip", "size": len(blob), "browser_download_url": "https://example.invalid/x.zip"},
            **asset)]}

    def run_install(self, blob: bytes, **asset) -> int:
        with mock.patch.object(self.installer, "download", return_value=blob), \
                mock.patch.object(self.installer, "log", lambda _m: None):
            return self.installer.install(self.exe, self.source, release=self.release(blob, **asset))

    def extracted(self) -> list[str]:
        found = []
        for root, _dirs, files in os.walk(self.game):
            found += [os.path.relpath(os.path.join(root, name), self.game) for name in files]
        return sorted(found)

    def read(self, *parts) -> str:
        with open(os.path.join(self.game, *parts), encoding="utf-8") as fh:
            return fh.read()

    def test_a_clean_install_extracts_everything(self):
        digest = "sha256:" + hashlib.sha256(make_zip(self.ZIP)).hexdigest()
        self.assertEqual(self.run_install(make_zip(self.ZIP), digest=digest), 0)
        self.assertEqual(self.read("dwmapi.dll"), "proxy")
        self.assertIn("BPModLoaderMod : 1", self.read("ue4ss", "Mods", "mods.txt"))
        self.assertTrue(os.path.isfile(os.path.join(self.game, "ue4ss", "Mods", "uetl_translator", "scripts", "main.lua")))

    def test_a_download_of_the_wrong_size_is_refused_before_anything_is_extracted(self):
        self.assertEqual(self.run_install(make_zip(self.ZIP), size=12345), 2)
        self.assertEqual(self.extracted(), ["Test-Win64-Shipping.exe"])

    def test_a_download_with_the_wrong_digest_is_refused_before_anything_is_extracted(self):
        self.assertEqual(self.run_install(make_zip(self.ZIP), digest="sha256:" + "0" * 64), 2)
        self.assertEqual(self.extracted(), ["Test-Win64-Shipping.exe"])

    def test_a_release_without_a_digest_still_installs(self):
        self.assertEqual(self.run_install(make_zip(self.ZIP)), 0)

    def test_a_zip_member_outside_the_game_folder_refuses_the_whole_zip(self):
        for bad in ("../evil.txt", "/evil.txt", "ue4ss/../../evil.txt", "C:/evil.txt", "..\\evil.txt"):
            with self.subTest(member=bad):
                blob = make_zip({"dwmapi.dll": "proxy", bad: "x"})
                self.assertEqual(self.run_install(blob), 2)
                self.assertEqual(self.extracted(), ["Test-Win64-Shipping.exe"])
                self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "evil.txt")))

    def test_an_existing_settings_ini_is_left_alone_and_mods_txt_only_gets_the_missing_lines(self):
        os.makedirs(os.path.join(self.game, "ue4ss", "Mods"))
        with open(os.path.join(self.game, "ue4ss", "UE4SS-settings.ini"), "w", encoding="utf-8") as fh:
            fh.write("[General]\nbUseUObjectArrayCache = false\nMyOwnSetting = 1\n")
        with open(os.path.join(self.game, "ue4ss", "Mods", "mods.txt"), "w", encoding="utf-8") as fh:
            fh.write("Other : 1\nBPModLoaderMod : 0\nKeybinds : 1\n")
        self.assertEqual(self.run_install(make_zip(self.ZIP)), 0)
        ini = self.read("ue4ss", "UE4SS-settings.ini")
        self.assertIn("MyOwnSetting = 1", ini)
        self.assertIn("bUseUObjectArrayCache = false", ini)
        listing = self.read("ue4ss", "Mods", "mods.txt").splitlines()
        self.assertIn("Other : 1", listing)
        self.assertIn("BPModLoaderMod : 0", listing, "a line the user changed stays as they left it")
        self.assertIn("CheatManagerEnablerMod : 0", listing, "a line that was missing is added")
        self.assertEqual(listing.count("Keybinds : 1"), 1)
        self.assertEqual([line for line in listing if line.startswith(("Keybinds", "uetl_translator"))][-1],
                         "Keybinds : 1", "Keybinds stays last")
        self.assertEqual(self.read("dwmapi.dll"), "proxy", "the injector itself is still updated")

    def test_a_zip_with_everything_in_one_more_folder_is_refused(self):
        # C5 b (e8): the proxy would not be next to the .exe and UE4SS would never start.
        nested = {f"UE4SS_v9/{name}": text for name, text in self.ZIP.items()}
        self.assertEqual(self.run_install(make_zip(nested)), 2)
        self.assertEqual(self.extracted(), ["Test-Win64-Shipping.exe"])

    def test_a_release_without_the_main_zip_or_its_size_is_refused(self):
        # C5 c: no falling back to the first zip found; no traceback on a release with fields missing.
        blob = make_zip(self.ZIP)
        for release in ({"tag_name": "v9", "assets": [{"name": "zCustomGameConfigs.zip", "size": len(blob),
                                                       "browser_download_url": "https://example.invalid/c.zip"}]},
                        {"tag_name": "v9"},
                        {"tag_name": "v9", "assets": [{"name": "UE4SS_v9.zip"}]}):
            with self.subTest(release=release):
                with mock.patch.object(self.installer, "download", return_value=blob), \
                        mock.patch.object(self.installer, "log", lambda _m: None):
                    code = self.installer.install(self.exe, self.source, release=release)
                self.assertEqual(code, 2)
                self.assertEqual(self.extracted(), ["Test-Win64-Shipping.exe"])

    def test_a_file_that_cannot_be_written_leaves_every_file_as_it_was(self):
        # C6: the open game holds the proxy; nothing is half installed.
        proxy = os.path.join(self.game, "dwmapi.dll")
        with open(proxy, "w", encoding="utf-8") as fh:
            fh.write("old proxy")
        os.chmod(proxy, 0o444)
        try:
            self.assertEqual(self.run_install(make_zip(self.ZIP)), 2)
        finally:
            os.chmod(proxy, 0o666)
        self.assertEqual(self.extracted(), ["Test-Win64-Shipping.exe", "dwmapi.dll"])
        self.assertEqual(self.read("dwmapi.dll"), "old proxy")

    def test_reinstalling_moves_the_images_of_the_copy_in_the_old_place(self):
        # C7 (e7-A): UE4SS now works from ue4ss\, the old copy sits in <exe>\Mods\uetl_translator.
        old = os.path.join(self.game, "Mods", "uetl_translator")
        os.makedirs(os.path.join(old, "images", "dst"))
        with open(os.path.join(old, "images", "dst", "T_Title.png"), "wb") as fh:
            fh.write(b"png")
        with open(os.path.join(old, "images", "overrides.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        with open(os.path.join(old, "cache.lua"), "w", encoding="utf-8") as fh:
            fh.write("return {}\n")
        os.makedirs(os.path.join(self.game, "ue4ss", "Mods"))
        with open(os.path.join(self.game, "ue4ss", "UE4SS-settings.ini"), "w", encoding="utf-8") as fh:
            fh.write("[General]\n")
        with mock.patch.object(self.installer, "log", lambda _m: None):
            self.assertEqual(self.installer.install_mod(self.exe, self.source), 0)
        new = os.path.join(self.game, "ue4ss", "Mods", "uetl_translator")
        self.assertEqual(self.read("ue4ss", "Mods", "uetl_translator", "images", "overrides.json"), "{}")
        self.assertTrue(os.path.isfile(os.path.join(new, "images", "dst", "T_Title.png")))
        self.assertTrue(os.path.isfile(os.path.join(new, "cache.lua")))
        self.assertFalse(os.path.exists(old))

    def test_a_reinstall_keeps_the_injector_off_when_the_player_turned_it_off(self):
        # C8: only the renamed proxy was left (UE4SS.dll gone, so it is a full install).
        with open(os.path.join(self.game, "dwmapi.dll.uetl-off"), "w", encoding="utf-8") as fh:
            fh.write("old proxy")
        self.assertEqual(self.run_install(make_zip(self.ZIP)), 0)
        self.assertFalse(os.path.exists(os.path.join(self.game, "dwmapi.dll")))
        self.assertEqual(self.read("dwmapi.dll.uetl-off"), "proxy")

    def test_the_engine_version_goes_into_the_ini_only_when_it_is_unreal(self):
        # C9: an .exe whose FileVersion is the game's own (1.7) leaves the .ini alone.
        os.makedirs(os.path.join(self.game, "ue4ss", "Mods"))
        ini = os.path.join(self.game, "ue4ss", "UE4SS-settings.ini")
        with open(ini, "w", encoding="utf-8") as fh:
            fh.write("[General]\nX = 1\n[EngineVersionOverride]\nMajorVersion =\nMinorVersion =\n"
                     "[Debug]\nConsoleEnabled = 1\nGuiConsoleEnabled = 1\nGuiConsoleVisible = 1\n")
        with mock.patch.object(self.installer, "engine_version_of", return_value=(1, 7)), \
                mock.patch.object(self.installer, "log", lambda _m: None):
            self.installer.install_mod(self.exe, self.source)
            text = self.read("ue4ss", "UE4SS-settings.ini")
            self.assertNotIn("MajorVersion = 1", text)
            # in [Debug], where UE4SS reads them; its windows would take the front from the game
            self.assertIn("[Debug]\nConsoleEnabled = 0\nGuiConsoleEnabled = 0\nGuiConsoleVisible = 0\n", text,
                          "the first install turns the consoles off")
            self.assertIn("[General]\nX = 1\n[", text, "and leaves the other sections alone")
            with open(ini, "w", encoding="utf-8") as fh:
                fh.write(text.replace("GuiConsoleEnabled = 0", "GuiConsoleEnabled = 1"))
            self.installer.install_mod(self.exe, self.source, engine="4.27")
        text = self.read("ue4ss", "UE4SS-settings.ini")
        self.assertIn("MajorVersion = 4", text)
        self.assertIn("MinorVersion = 27", text)
        self.assertIn("GuiConsoleEnabled = 1", text, "a console the player turned on stays on")

    def test_the_open_game_is_refused_before_downloading(self):
        with mock.patch.object(self.installer, "game_running", return_value=True), \
                mock.patch.object(self.installer, "download") as downloaded:
            self.assertEqual(self.run_install(make_zip(self.ZIP)), 2)
        downloaded.assert_not_called()
        self.assertEqual(self.extracted(), ["Test-Win64-Shipping.exe"])

    def test_the_log_says_when_the_profile_engine_is_not_the_exe_s(self):
        os.makedirs(os.path.join(self.game, "ue4ss", "Mods"))
        with open(os.path.join(self.game, "ue4ss", "UE4SS-settings.ini"), "w", encoding="utf-8") as fh:
            fh.write("[EngineVersionOverride]\nMajorVersion =\nMinorVersion =\n")
        logs: list[str] = []
        with mock.patch.object(self.installer, "engine_version_of", return_value=(5, 1)), \
                mock.patch.object(self.installer, "log", logs.append):
            self.installer.install_mod(self.exe, self.source, engine="4.27")
            said = [line for line in logs if "4.27" in line and "5.1" in line]
            self.assertEqual(len(said), 1, logs)
            self.assertIn("uetl.config.json", said[0], "it says where to change it")
            logs.clear()
            self.installer.install_mod(self.exe, self.source, engine="5.1")
        self.assertEqual([line for line in logs if "uetl.config.json" in line], [], "the same version: nothing said")
        self.assertIn("MinorVersion = 1", self.read("ue4ss", "UE4SS-settings.ini"))


class EngineOfAProfileTests(unittest.TestCase):
    """The profile's ``engine`` wins when it is set (C9), also when the game is registered again.

    Registering again (the interface's Reinstall, ``uetl.py setup``) read the .exe again, installed with it
    and wrote it over the version the player had fixed by hand.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg_path = os.path.join(self.tmp.name, "uetl.config.json")
        self.exe = os.path.join(self.tmp.name, "Game", "Binaries", "Win64", "Game-Win64-Shipping.exe")
        cfg = json.loads(json.dumps(config.DEFAULTS))
        config.add_game(cfg, "game", {"game_exe": self.exe, "process": os.path.basename(self.exe),
                                      "engine": "4.27", "store": "profiles/game/translations.json", "lang": "pt-BR"})
        config.save(self.cfg_path, cfg)
        self.info = {"exe": self.exe, "launcher": "", "project": "Game", "engine": "5.1", "note": ""}

    def engine(self) -> str:
        return config.load(self.cfg_path)["games"]["game"]["engine"]

    def test_registering_again_keeps_the_engine_of_the_profile(self):
        from uetl import register  # noqa: PLC0415

        games = config.load(self.cfg_path)["games"]
        self.assertEqual(register.engine_for(games, self.info, "game"), "4.27")
        self.assertEqual(register.save_profile(self.cfg_path, self.info, "game"), "game")
        self.assertEqual(self.engine(), "4.27")

    def test_a_profile_without_engine_and_a_new_game_get_the_exe_s(self):
        from uetl import register  # noqa: PLC0415

        with config.edit(self.cfg_path) as cfg:
            cfg["games"]["game"]["engine"] = ""
        games = config.load(self.cfg_path)["games"]
        self.assertEqual(register.engine_for(games, self.info, "game"), "5.1")
        register.save_profile(self.cfg_path, self.info, "game")
        self.assertEqual(self.engine(), "5.1")
        other = dict(self.info, exe=os.path.join(self.tmp.name, "Other", "Other-Win64-Shipping.exe"), project="Other")
        self.assertEqual(register.engine_for(games, other, "other"), "5.1")

    def test_setup_installs_with_the_engine_of_the_profile(self):
        from types import SimpleNamespace  # noqa: PLC0415

        from uetl import cli, installer, register  # noqa: PLC0415

        args = SimpleNamespace(game_dir=None, exe=self.exe, name="game", dry_run=False, no_install=False)
        with mock.patch.object(register, "resolve", return_value=dict(self.info)), \
                mock.patch.object(cli, "CONFIG_PATH", self.cfg_path), \
                mock.patch.object(installer, "install", return_value=0) as installed, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.cmd_setup(args, config.load(self.cfg_path)), 0)
        self.assertEqual(installed.call_args.kwargs.get("engine"), "4.27")
        self.assertEqual(self.engine(), "4.27")


class Ue4ssOriginTests(unittest.TestCase):
    """C22 + C5 (a): a pinned UE4SS version, and a UE4SS uetl did not put there is never replaced on its own."""

    ZIP = dict(Ue4ssInstallTests.ZIP, **{"ue4ss/LICENSE": "license", "ue4ss/Mods/Keybinds/Scripts/main.lua": "keys v4"})

    def setUp(self):
        from uetl import installer

        self.installer = installer
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.game = os.path.join(self.tmp.name, "game")
        os.makedirs(self.game)
        self.exe = os.path.join(self.game, "Test-Win64-Shipping.exe")
        open(self.exe, "wb").close()
        self.source = os.path.join(self.tmp.name, "source")
        os.makedirs(os.path.join(self.source, "scripts"))
        with open(os.path.join(self.source, "scripts", "main.lua"), "w", encoding="utf-8") as fh:
            fh.write("-- mod\n")
        self.blob = make_zip(self.ZIP)
        self.logs: list[str] = []
        pinned = {"tag": "v4.0.0", "commit": "30afe5ff", "name": "UE4SS_v4.0.0.zip", "size": len(self.blob),
                  "sha256": hashlib.sha256(self.blob).hexdigest()}
        for patcher in (mock.patch.object(installer, "UE4SS_PINNED", pinned),
                        mock.patch.object(installer, "log", self.logs.append),
                        mock.patch.object(installer, "fetch_json", side_effect=AssertionError("no network lookup"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.game, *rel.split("/"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def read(self, rel: str) -> str:
        with open(os.path.join(self.game, *rel.split("/")), encoding="utf-8") as fh:
            return fh.read()

    def install(self, blob: bytes | None = None, **kwargs) -> tuple[int, mock.MagicMock]:
        with mock.patch.object(self.installer, "download", return_value=blob or self.blob) as downloaded:
            code = self.installer.install(self.exe, self.source, **kwargs)
        return code, downloaded

    def foreign_ue4ss(self) -> None:
        """A UE4SS another mod put there (no manifest), with that mod and its line in mods.txt."""
        self.write("dwmapi.dll", "their proxy")
        self.write("ue4ss/UE4SS.dll", "their core")
        self.write("ue4ss/UE4SS-settings.ini", "[General]\nTheirSetting = 1\n")
        self.write("ue4ss/Mods/mods.txt", "OtherMod : 1\nKeybinds : 1\n")
        self.write("ue4ss/Mods/OtherMod/Scripts/main.lua", "other mod")
        self.write("ue4ss/Mods/Keybinds/Scripts/main.lua", "keys v3")

    def backups(self) -> list[str]:
        return sorted(name for name in os.listdir(self.game) if name.startswith("uetl-backup-ue4ss-"))

    def test_the_pinned_version_is_downloaded_and_checked(self):
        code, downloaded = self.install()
        self.assertEqual(code, 0)
        downloaded.assert_called_once_with(
            "https://github.com/UE4SS-RE/RE-UE4SS/releases/download/v4.0.0/UE4SS_v4.0.0.zip")
        info = self.installer.ue4ss_info(self.game)
        self.assertEqual((info["origin"], info["version"], info["pinned"], info["same"]), ("uetl", "v4.0.0", "v4.0.0", True))
        self.assertTrue(os.path.isfile(os.path.join(self.game, ".uetl-ue4ss.json")))

    def test_a_pinned_download_with_another_digest_is_refused(self):
        code, _ = self.install(blob=make_zip(dict(self.ZIP, **{"ue4ss/UE4SS.dll": "tampered"})))
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(os.path.join(self.game, "dwmapi.dll")))

    def test_the_code_pins_a_real_release(self):
        pinned = self.installer.UE4SS_PINNED  # patched here; the real one is checked on the class attribute
        self.assertEqual(pinned["tag"], "v4.0.0")
        with open(self.installer.__file__, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn('"sha256": "251ad0d1381a241750e036f5918cbf2b5d7ec58ebc608cb2dd09d459d0c81e45"', src)
        self.assertIn('"size": 8758673', src)

    def test_latest_only_when_asked(self):
        release = {"tag_name": "v9", "assets": [{"name": "UE4SS_v9.zip", "size": len(self.blob),
                                                  "browser_download_url": "https://example.invalid/v9.zip"}]}
        with mock.patch.object(self.installer, "fetch_json", return_value=release) as fetched:
            code, _ = self.install(latest=True)
        self.assertEqual(code, 0)
        fetched.assert_called_once_with(self.installer.RELEASE_API)
        info = self.installer.ue4ss_info(self.game)
        self.assertEqual((info["origin"], info["version"], info["same"]), ("uetl", "v9", False))

    def test_uetl_s_own_ue4ss_of_the_same_version_is_left_alone(self):
        self.install()
        code, downloaded = self.install()
        self.assertEqual(code, 0)
        downloaded.assert_not_called()

    def test_uetl_s_own_ue4ss_of_another_version_is_reinstalled_without_asking(self):
        old = {"tag_name": "v3.0.1", "assets": [{"name": "UE4SS_v3.0.1.zip", "size": len(self.blob),
                                                  "browser_download_url": "https://example.invalid/v3.zip"}]}
        self.assertEqual(self.install(release=old)[0], 0)
        self.assertEqual(self.installer.ue4ss_info(self.game)["version"], "v3.0.1")
        code, downloaded = self.install()
        self.assertEqual(code, 0)
        downloaded.assert_called_once()
        self.assertEqual(self.installer.ue4ss_info(self.game)["version"], "v4.0.0")
        self.assertEqual(self.backups(), [], "uetl's own UE4SS needs no backup")

    def test_a_ue4ss_without_manifest_is_not_touched(self):
        self.foreign_ue4ss()
        with mock.patch.object(self.installer, "product_version_of", return_value="1a2b3c4d"):
            code, downloaded = self.install()
            info = self.installer.ue4ss_info(self.game)
        self.assertEqual(code, 0, "the mod is still installed in it")
        downloaded.assert_not_called()
        self.assertEqual((self.read("dwmapi.dll"), self.read("ue4ss/UE4SS.dll")), ("their proxy", "their core"))
        self.assertTrue(os.path.isfile(os.path.join(self.game, "ue4ss", "Mods", "uetl_translator", "scripts", "main.lua")))
        self.assertEqual((info["origin"], info["version"], info["pinned"], info["same"]),
                         ("unknown", "1a2b3c4d", "v4.0.0", False))
        self.assertTrue(any("--replace-ue4ss" in line for line in self.logs), self.logs)

    def test_a_foreign_ue4ss_of_the_pinned_build_counts_as_the_same_version(self):
        self.foreign_ue4ss()
        with mock.patch.object(self.installer, "product_version_of", return_value="30afe5ff"):
            info = self.installer.ue4ss_info(self.game)
        self.assertEqual((info["origin"], info["same"]), ("unknown", True))

    def test_a_manifest_whose_files_changed_is_not_uetl_s_any_more(self):
        self.install()
        self.write("ue4ss/UE4SS.dll", "replaced by another mod")
        info = self.installer.ue4ss_info(self.game)
        self.assertEqual(info["origin"], "changed")
        _code, downloaded = self.install()
        downloaded.assert_not_called()
        self.assertEqual(self.read("ue4ss/UE4SS.dll"), "replaced by another mod")

    def test_replace_keeps_a_backup_and_the_other_mods(self):
        self.foreign_ue4ss()
        with mock.patch.object(self.installer, "product_version_of", return_value="1a2b3c4d"):
            code, _ = self.install(replace_ue4ss=True)
        self.assertEqual(code, 0)
        self.assertEqual(self.read("ue4ss/UE4SS.dll"), "core")
        backups = self.backups()
        self.assertEqual(len(backups), 1)
        saved = os.path.join(self.game, backups[0])
        for rel, text in (("dwmapi.dll", "their proxy"), ("ue4ss/UE4SS.dll", "their core"),
                          ("ue4ss/Mods/mods.txt", "OtherMod : 1\nKeybinds : 1\n"),
                          ("ue4ss/Mods/Keybinds/Scripts/main.lua", "keys v3"),
                          ("ue4ss/UE4SS-settings.ini", "[General]\nTheirSetting = 1\n")):
            with open(os.path.join(saved, *rel.split("/")), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), text, rel)
        self.assertEqual(self.read("ue4ss/Mods/OtherMod/Scripts/main.lua"), "other mod")
        listing = self.read("ue4ss/Mods/mods.txt").splitlines()
        self.assertIn("OtherMod : 1", listing)
        self.assertIn("uetl_translator : 1", listing)
        info = self.installer.ue4ss_info(self.game)
        self.assertEqual((info["origin"], info["version"], info["backup"], info["backup_version"]),
                         ("uetl", "v4.0.0", backups[0], "1a2b3c4d"))

    def test_restore_puts_the_old_ue4ss_back(self):
        self.foreign_ue4ss()
        self.install(replace_ue4ss=True)
        self.assertEqual(self.installer.restore_ue4ss(self.exe), 0)
        self.assertEqual((self.read("dwmapi.dll"), self.read("ue4ss/UE4SS.dll")), ("their proxy", "their core"))
        self.assertEqual(self.read("ue4ss/Mods/Keybinds/Scripts/main.lua"), "keys v3")
        self.assertFalse(os.path.exists(os.path.join(self.game, "ue4ss", "LICENSE")), "a file the swap added is gone")
        self.assertFalse(os.path.exists(os.path.join(self.game, ".uetl-ue4ss.json")))
        self.assertEqual(self.backups(), [])
        self.assertEqual(self.read("ue4ss/Mods/OtherMod/Scripts/main.lua"), "other mod")
        self.assertIn("uetl_translator : 1", self.read("ue4ss/Mods/mods.txt").splitlines(),
                      "the translation mod stays listed in the restored mods.txt")
        self.assertEqual(self.installer.ue4ss_info(self.game)["origin"], "unknown")

    def test_restore_without_a_backup_or_with_the_game_open_changes_nothing(self):
        self.assertEqual(self.installer.restore_ue4ss(self.exe), 2)
        self.foreign_ue4ss()
        self.install(replace_ue4ss=True)
        with mock.patch.object(self.installer, "game_running", return_value=True):
            self.assertEqual(self.installer.restore_ue4ss(self.exe), 2)
        self.assertEqual(self.read("ue4ss/UE4SS.dll"), "core")

    def test_replace_refuses_the_old_layout_and_the_open_game(self):
        # before v4 UE4SS worked from the .exe folder, with the other mods in <exe>\Mods: v4 would not load them
        self.write("dwmapi.dll", "old proxy")
        self.write("UE4SS.dll", "old core")
        self.write("UE4SS-settings.ini", "[General]\n")
        self.write("Mods/OtherMod/Scripts/main.lua", "other mod")
        code, downloaded = self.install(replace_ue4ss=True)
        self.assertEqual(code, 2)
        downloaded.assert_not_called()
        self.assertEqual(self.installer.ue4ss_info(self.game)["layout"], "old")
        self.assertFalse(os.path.exists(os.path.join(self.game, "ue4ss")))
        shutil.rmtree(self.game)
        os.makedirs(self.game)
        open(self.exe, "wb").close()
        self.foreign_ue4ss()
        with mock.patch.object(self.installer, "game_running", return_value=True):
            code, downloaded = self.install(replace_ue4ss=True)
        self.assertEqual(code, 2)
        downloaded.assert_not_called()
        self.assertEqual(self.backups(), [])

    def test_the_cli_options(self):
        from types import SimpleNamespace  # noqa: PLC0415

        from uetl import cli  # noqa: PLC0415

        parser = cli.build_parser()
        args = parser.parse_args(["install", "--exe", self.exe, "--replace-ue4ss", "--latest-ue4ss"])
        with mock.patch.object(self.installer, "install", return_value=0) as called:
            self.assertEqual(cli.cmd_install(args, {"current": "", "games": {}}), 0)
        self.assertEqual(called.call_args.kwargs.get("replace_ue4ss"), True)
        self.assertEqual(called.call_args.kwargs.get("latest"), True)
        args = parser.parse_args(["install", "--exe", self.exe])
        with mock.patch.object(self.installer, "install", return_value=0) as called:
            cli.cmd_install(args, {"current": "", "games": {}})
        self.assertEqual((called.call_args.kwargs.get("replace_ue4ss"), called.call_args.kwargs.get("latest")),
                         (False, False), "the pinned version and no swap, unless asked")

        self.foreign_ue4ss()
        self.install(replace_ue4ss=True)
        cfg = {"current": "g", "games": {"g": {"game_exe": self.exe}}}
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli.cmd_ue4ss(SimpleNamespace(game="g", state="status"), cfg), 0)
        self.assertIn("v4.0.0", out.getvalue())
        self.assertIn("uetl-backup-ue4ss-", out.getvalue(), "status says there is an old UE4SS to put back")
        self.assertEqual(parser.parse_args(["ue4ss", "restore"]).state, "restore")
        self.assertEqual(cli.cmd_ue4ss(SimpleNamespace(game="g", state="restore"), cfg), 0)
        self.assertEqual(self.read("ue4ss/UE4SS.dll"), "their core")

    def test_a_missing_ue4ss_reads_as_missing(self):
        info = self.installer.ue4ss_info(self.game)
        self.assertEqual((info["origin"], info["version"], info["backup"]), ("missing", "", ""))

    def test_product_version_of_a_file_without_version(self):
        self.write("ue4ss/UE4SS.dll", "not a dll")
        self.assertEqual(self.installer.product_version_of(os.path.join(self.game, "ue4ss", "UE4SS.dll")), "")
        self.assertEqual(self.installer.product_version_of(os.path.join(self.game, "nothing.dll")), "")


class ScanProgressTests(unittest.TestCase):
    """The Images tab says when a scan ended, also when it found nothing."""

    def setUp(self):
        from uetl.gui.api import Api
        self.tmp = tempfile.TemporaryDirectory()
        self.images = self.tmp.name
        self.api = Api.__new__(Api)
        self.api._lock = threading.RLock()
        self.api._images = {}
        self.game = self.api._game_images("mygame")  # one scan state and one log per game

    def tearDown(self):
        self.tmp.cleanup()

    def status(self, sid, count, deep=0, more=0):
        with open(os.path.join(self.images, "scan.status"), "w", encoding="utf-8") as fh:
            fh.write(f"id={sid}\ncount={count}\ndeep={deep}\nmore={more}\n")

    def ask(self, deep=False):
        from uetl import image_translate
        info = image_translate.read_scan_info(self.images)
        self.game.scan.update({"state": "waiting", "deep": deep, "total": 0,
                               "seq": self.game.scan["seq"] + 1,
                               "last_id": info["id"] if info else None,
                               "changed": time.time()})

    def track(self):
        return self.api._images_track_scan(self.images, "mygame")

    def test_scan_right_after_another_says_nothing_new(self):
        self.status(1, 0)
        self.track()  # status left from before: remembered, no action
        self.assertEqual(self.game.scan["state"], "idle")
        self.ask()
        self.assertEqual(self.track()["state"], "waiting")  # game has not answered yet
        self.status(2, 0)
        scan = self.track()
        self.assertEqual((scan["state"], scan["total"]), ("done", 0))
        self.assertIn("nothing new", self.game.log[-1])

    def test_batches_add_up_and_the_mod_runs_the_next_one(self):
        """IM5: the mod continues the scan; uetl only counts, and more=0 ends it."""
        self.ask()
        self.status(10, 5, more=1)
        scan = self.track()
        self.assertEqual((scan["state"], scan["total"]), ("scanning", 5))
        self.assertFalse(os.path.isfile(os.path.join(self.images, "scan.now")))
        self.status(11, 2)
        scan = self.track()
        self.assertEqual((scan["state"], scan["total"]), ("done", 7))
        self.assertIn("7 texture(s)", self.game.log[-1])

    def test_deep_scan_is_not_continued_by_python(self):
        self.ask(deep=True)
        self.status(20, 3, deep=1, more=1)
        self.track()
        self.assertFalse(os.path.isfile(os.path.join(self.images, "scan.now")))
        self.status(21, 0, deep=1)
        self.assertEqual(self.track()["state"], "done")
        self.assertIn("deep scan finished", self.game.log[-1])

    def test_no_answer_times_out(self):
        self.ask()
        self.game.scan["changed"] = time.time() - 60
        self.assertEqual(self.track()["state"], "timeout")


@contextlib.contextmanager
def reader_holding(path: str, seconds: float):
    """Keep a read handle on ``path`` for ``seconds`` (antivirus, GUI stats, the game).

    On Windows an open handle makes ``os.replace`` onto that file fail with
    PermissionError until it is closed.
    """
    handle = open(path, "r", encoding="utf-8")
    timer = threading.Timer(seconds, handle.close)
    timer.start()
    try:
        yield
    finally:
        timer.cancel()
        handle.close()


def leftover_tmp(folder: str) -> list[str]:
    return [name for name in os.listdir(folder) if name.endswith(".tmp")]


class WriteAtomicTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = self.tmp.name
        self.path = os.path.join(self.folder, "out.txt")

    def tearDown(self):
        self.tmp.cleanup()

    def read(self) -> str:
        with open(self.path, encoding="utf-8", newline="") as fh:
            return fh.read()

    def test_writes_and_creates_the_folder(self):
        nested = os.path.join(self.folder, "a", "b", "out.txt")
        fileio.write_atomic(nested, "olá\nmundo")
        with open(nested, "rb") as fh:
            self.assertEqual(fh.read(), "olá\nmundo".encode("utf-8"))  # LF, not CRLF
        self.assertEqual(leftover_tmp(os.path.dirname(nested)), [])

    def test_newline_none_uses_the_platform_line_ending(self):
        fileio.write_atomic(self.path, "a\nb", newline=None)
        self.assertEqual(self.read(), "a" + os.linesep + "b")

    @unittest.skipUnless(os.name == "nt", "an open handle only blocks os.replace on Windows")
    def test_waits_for_a_reader_that_lets_go(self):
        fileio.write_atomic(self.path, "old")
        with reader_holding(self.path, 0.2):
            fileio.write_atomic(self.path, "new")
        self.assertEqual(self.read(), "new")
        self.assertEqual(leftover_tmp(self.folder), [])

    @unittest.skipUnless(os.name == "nt", "an open handle only blocks os.replace on Windows")
    def test_gives_up_after_the_attempts_and_leaves_no_tmp(self):
        fileio.write_atomic(self.path, "old")
        with reader_holding(self.path, 30):
            with self.assertRaises(PermissionError):
                fileio.write_atomic(self.path, "new", attempts=3, delay=0.01)
        self.assertEqual(self.read(), "old")  # the reader still sees the old file whole
        self.assertEqual(leftover_tmp(self.folder), [])

    def test_two_threads_never_share_a_temporary_file(self):
        names = []
        real = tempfile.mkstemp

        def spy(*args, **kwargs):
            fd, name = real(*args, **kwargs)
            names.append(name)
            return fd, name

        errors = []

        def write(label):
            try:
                for index in range(15):
                    fileio.write_atomic(self.path, f"{label}{index}" * 200)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(fileio.tempfile, "mkstemp", spy):
            threads = [threading.Thread(target=write, args=(label,)) for label in "ab"]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(errors, [])
        self.assertEqual(len(names), 30)
        self.assertEqual(len(set(names)), 30)
        self.assertNotIn(self.path + ".tmp", names)
        self.assertRegex(self.read(), r"^([ab]\d{1,2})\1{199}$")  # one whole payload, never a mix
        self.assertEqual(leftover_tmp(self.folder), [])

    def test_store_save_keeps_dirty_flag_and_mtime(self):
        path = os.path.join(self.folder, "translations.json")
        store = Store(path)
        store.ensure("はい")
        self.assertTrue(store._dirty)
        store.save()
        self.assertFalse(store._dirty)
        self.assertFalse(store.changed_on_disk())
        self.assertIn("はい", Store.load(path).entries[make_id("はい")].source)


@unittest.skipUnless(os.name == "nt", "an open handle only blocks os.replace on Windows")
class AtomicWriteCallerTests(unittest.TestCase):
    """The files the game and the GUI also read must survive a reader holding them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_cache_waits_for_a_reader(self):
        store = Store(os.path.join(self.folder, "t.json"))
        store.ensure("はい")
        store.set_translation(make_id("はい"), "Yes")
        path = os.path.join(self.folder, bridge.CACHE)
        bridge.export_cache(store, self.folder)  # the file now exists
        with reader_holding(path, 0.2):
            version = bridge.export_cache(store, self.folder)
        self.assertEqual(bridge.read_version(path), version)
        self.assertEqual(leftover_tmp(self.folder), [])

    def test_write_settings_waits_for_a_reader(self):
        bridge.write_settings(self.folder, "ja")
        path = os.path.join(self.folder, bridge.SETTINGS)
        with reader_holding(path, 0.2):
            self.assertTrue(bridge.write_settings(self.folder, "ko"))
        with open(path, encoding="utf-8") as fh:
            self.assertIn('source_lang = "ko"', fh.read())
        self.assertEqual(leftover_tmp(self.folder), [])

    def test_config_save_waits_for_a_reader(self):
        path = os.path.join(self.folder, "uetl.config.json")
        config.save(path, {"current": "a"})
        with reader_holding(path, 0.2):
            config.save(path, {"current": "b"})
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(json.load(fh), {"current": "b"})
        self.assertEqual(leftover_tmp(self.folder), [])

    def test_two_threads_saving_the_same_config(self):
        path = os.path.join(self.folder, "uetl.config.json")
        config.save(path, {"n": 0})
        errors = []

        def save(label):
            try:
                for index in range(25):
                    config.save(path, {"who": label, "n": index})
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=save, args=(label,)) for label in "ab"]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        with open(path, encoding="utf-8") as fh:
            self.assertIn(json.load(fh)["who"], ("a", "b"))
        self.assertEqual(leftover_tmp(self.folder), [])


class ExportCacheGuardTests(unittest.TestCase):
    """cache.lua is written only into a mod folder that already exists.

    write_atomic creates missing folders, so removing the translation from a game
    and then editing a line used to bring back Mods\\uetl_translator\\ with a lone
    cache.lua, and a profile without game_exe wrote it into the working folder.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store_path = os.path.join(self.tmp.name, "t.json")
        self.store = Store(self.store_path)
        self.store.ensure("はい")
        self.store.set_translation(make_id("はい"), "Yes")

    def test_missing_absolute_folder_is_not_created(self):
        folder = os.path.join(self.tmp.name, "Mods", "uetl_translator")
        self.assertEqual(bridge.export_cache(self.store, folder), 0)
        self.assertFalse(os.path.exists(folder))
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "Mods")))

    def test_relative_or_empty_folder_writes_nothing(self):
        cwd = os.getcwd()
        os.chdir(self.tmp.name)
        try:
            relative = os.path.join("Mods", "uetl_translator")
            self.assertEqual(bridge.export_cache(self.store, relative), 0)
            self.assertEqual(bridge.export_cache(self.store, ""), 0)
            # even when the relative folder exists in the working folder
            os.makedirs(relative)
            self.assertEqual(bridge.export_cache(self.store, relative), 0)
            self.assertFalse(os.path.exists(os.path.join(relative, bridge.CACHE)))
            self.assertFalse(os.path.exists(bridge.CACHE))
        finally:
            os.chdir(cwd)
        self.assertEqual(os.listdir(os.path.join(self.tmp.name, "Mods", "uetl_translator")), [])

    def test_a_file_is_not_a_mod_folder(self):
        not_a_folder = os.path.join(self.tmp.name, "file.txt")
        with open(not_a_folder, "w", encoding="utf-8") as fh:
            fh.write("x")
        self.assertEqual(bridge.export_cache(self.store, not_a_folder), 0)

    def test_existing_folder_still_gets_the_cache(self):
        folder = os.path.join(self.tmp.name, "mod")
        os.makedirs(folder)
        version = bridge.export_cache(self.store, folder)
        path = os.path.join(folder, bridge.CACHE)
        self.assertGreaterEqual(version, 1)
        self.assertEqual(bridge.read_version(path), version)
        with open(path, encoding="utf-8") as fh:
            self.assertIn('["はい"] = "Yes"', fh.read())

    def test_run_does_not_recreate_a_missing_mod_folder(self):
        folder = os.path.join(self.tmp.name, "Mods", "uetl_translator")
        self.store.save()
        logs: list[str] = []
        bridge.run(self.store_path, folder, translator=None, once=True, log=logs.append)
        self.assertFalse(os.path.exists(folder))
        self.assertFalse([line for line in logs if "cache.lua v" in line], logs)

    def test_run_with_a_translator_and_no_folder_stays_quiet_and_retries(self):
        folder = os.path.join(self.tmp.name, "Mods", "uetl_translator")
        pending = Store(self.store_path)
        pending.ensure("いいえ")
        pending.save()
        logs: list[str] = []
        calls: list[int] = []
        real = bridge.export_cache

        def counting(store, mod_dir, version=None):
            calls.append(real(store, mod_dir, version))
            return calls[-1]

        with mock.patch.object(bridge, "export_cache", counting):
            bridge.run(self.store_path, folder, translator=FakeTranslator(), once=True, log=logs.append)
        self.assertFalse(os.path.exists(folder))
        self.assertEqual(calls, [0, 0])  # after the block and again at the end: last_digest was not set
        self.assertFalse([line for line in logs if "cache.lua v" in line], logs)
        self.assertEqual(Store.load(self.store_path).translations().get("いいえ"), "EN:いいえ")


class ConfigWatchTests(unittest.TestCase):
    """B16: "did the settings the translator uses change?", without rebuilding it for unrelated saves."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "uetl.config.json")
        self.cfg = {
            "current": "mygame",
            "api": {"backend": "ollama", "model": "m1"},
            "translation": {"glossary": {}},
            "games": {"mygame": {"source_lang": "ja", "lang": "en", "style": "plain", "last_used": 1}},
        }
        config.save(self.path, self.cfg)

    def save(self, mutate):
        time.sleep(0.02)  # a new modification time, whatever the clock's granularity
        cfg = config.load(self.path)
        mutate(cfg)
        config.save(self.path, cfg)

    def signature(self, cfg):
        _slug, game = config.active(cfg, "mygame")
        return profiles.translator_signature(cfg, game)

    def test_without_a_signature_any_save_counts(self):
        watch = config.ConfigWatch(self.path)
        self.assertFalse(watch.changed())
        self.save(lambda cfg: cfg.update(current="mygame"))  # rewritten, same content
        self.assertTrue(watch.changed())
        self.assertFalse(watch.changed())  # asked again: nothing new

    def test_an_unrelated_save_does_not_count(self):
        watch = config.ConfigWatch(self.path, self.signature)
        self.save(lambda cfg: cfg["games"]["mygame"].update(last_used=99))
        self.assertFalse(watch.changed())

    def test_every_setting_the_translator_reads_counts(self):
        def model(cfg): cfg["api"]["model"] = "m2"
        def style(cfg): cfg["games"]["mygame"]["style"] = "formal"
        def glossary(cfg): cfg["translation"]["glossary"] = {"a": "b"}
        def target(cfg): cfg["games"]["mygame"]["lang"] = "pt-BR"
        def source(cfg): cfg["games"]["mygame"]["source_lang"] = "ko"
        def split(cfg): cfg["api"]["split_lines"] = "on"
        def backend(cfg): cfg["api"]["backend"] = "google"
        for change in (model, style, glossary, target, source, split, backend):
            with self.subTest(change.__name__):
                watch = config.ConfigWatch(self.path, self.signature)
                self.save(change)
                self.assertTrue(watch.changed())
                self.assertFalse(watch.changed())

    def test_an_unreadable_config_is_no_change_and_the_fix_is(self):
        watch = config.ConfigWatch(self.path, self.signature)
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{broken")
        self.assertFalse(watch.changed())
        self.save_text = json.dumps({**self.cfg, "api": {"backend": "ollama", "model": "m3"}})
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write(self.save_text)
        self.assertTrue(watch.changed())

    def test_a_failed_read_does_not_use_up_the_change(self):
        """Reviewed: a transient PermissionError once made the change invisible for ever."""
        watch = config.ConfigWatch(self.path, self.signature)
        self.save(lambda cfg: cfg["api"].update(model="m9"))
        real_load = config.load
        failures = [1]

        def flaky(path):
            if failures:
                failures.pop()
                raise PermissionError("held by another process")
            return real_load(path)

        with mock.patch.object(config, "load", flaky):
            self.assertFalse(watch.changed())  # could not read it this time
        self.assertTrue(watch.changed())  # still pending: the next look finds it
        self.assertFalse(watch.changed())

    def test_a_missing_file_is_no_change(self):
        watch = config.ConfigWatch(self.path, self.signature)
        os.remove(self.path)
        self.assertFalse(watch.changed())

    def test_the_signature_ignores_the_game_state_around_it(self):
        cfg = config.load(self.path)
        _slug, game = config.active(cfg, "mygame")
        first = profiles.translator_signature(cfg, game)
        cfg["current"] = "other"
        game["last_used"] = 5
        self.assertEqual(first, profiles.translator_signature(cfg, game))
        game["images"] = {"backend": "google"}  # the image translator is another one
        self.assertNotEqual(first, profiles.translator_signature(cfg, game, images=True))
        self.assertEqual(first, profiles.translator_signature(cfg, game))


class SizedTranslator(FakeTranslator):
    """A translator with a batch size and a name, to tell which one answered."""

    def __init__(self, name, batch=2):
        super().__init__()
        self.name = name
        self.batch = batch
        self.closed = False

    def translate_all(self, entries, on_progress=None, ignore_limit=False, rejected=None):
        entries = list(entries)
        self.calls += 1
        return {e.id: f"{self.name}:{e.source}" for e in entries}

    def close(self):
        self.closed = True


class LiveTranslatorTests(unittest.TestCase):
    """B16 / D7: the running bridge rebuilds its translator when the settings change."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mod = os.path.join(self.tmp.name, "mod")
        os.makedirs(self.mod)
        self.store_path = os.path.join(self.tmp.name, "translations.json")
        self.logs: list[str] = []

    def run_once(self, translator, **kwargs):
        return bridge.run(self.store_path, self.mod, translator=translator, once=True,
                          log=self.logs.append, **kwargs)

    def translated_by(self):
        return {e.source: e.target.split(":", 1)[0] for e in Store.load(self.store_path).entries.values()}

    def test_the_new_translator_takes_over_between_two_blocks(self):
        write_pending(self.mod, "a", "b", "c", "d", "e", "f")
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        answers = iter([False, True, False, False])  # the first look (top of the lap) says no, the first gap yes
        self.run_once(old, make_translator=lambda: new, config_changed=lambda: next(answers))
        by = self.translated_by()
        self.assertEqual(sorted(by.values()).count("OLD"), 2)  # one block of two
        self.assertEqual(sorted(by.values()).count("NEW"), 4)
        self.assertEqual(len([line for line in self.logs if "translator updated" in line]), 1, self.logs)
        self.assertTrue(old.closed)

    def test_the_translator_is_also_checked_at_the_top_of_the_lap(self):
        write_pending(self.mod, "a", "b")
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        self.run_once(old, make_translator=lambda: new, config_changed=lambda: True)
        self.assertEqual(set(self.translated_by().values()), {"NEW"})
        self.assertEqual(old.calls, 0)

    def test_the_pause_after_failures_ends_when_the_translator_is_fixed(self):
        # T5: the bridge waits in slices and looks at the settings between them.
        class FakeStop:
            def __init__(self):
                self.flag = False
                self.waits: list[float] = []

            def wait(self, seconds):
                self.waits.append(seconds)
                return self.flag

            def is_set(self):
                return self.flag

        stop = FakeStop()

        class Fixed(SizedTranslator):
            def translate_all(self, entries, **kwargs):
                stop.flag = True  # the test ends after this block
                return super().translate_all(entries)

        write_pending(self.mod, "a")
        new = Fixed("NEW")
        answers = iter([False, False, True])
        bridge.run(self.store_path, self.mod, translator=OfflineTranslator(), stop=stop, log=self.logs.append,
                   make_translator=lambda: new, config_changed=lambda: next(answers, False))
        self.assertEqual(stop.waits[:2], [bridge.REST_SLICE, bridge.REST_SLICE], "slices, not the 5 s pause")
        self.assertEqual(stop.waits[2:], [0.4], "then the usual lap")
        self.assertEqual(self.translated_by(), {"a": "NEW"})

    def _store_with_a_failed_text(self) -> str:
        store = Store.load(self.store_path)
        store.ensure("x")
        entry = store.entries[make_id("x")]
        entry.status, entry.attempts, entry.note = STATUS_FAILED, 3, "gave up"
        store.save()
        return entry.id

    def test_a_new_model_gives_the_failed_texts_one_more_chance(self):
        # T11: the failed ones were refused by the old model; a new model (or backend) tries them again.
        failed = self._store_with_a_failed_text()
        write_pending(self.mod, "a")
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        old.model, new.model = "small", "big"
        self.run_once(old, make_translator=lambda: new, config_changed=lambda: True)
        entry = Store.load(self.store_path).entries[failed]
        self.assertEqual((entry.status, entry.target), (STATUS_TRANSLATED, "NEW:x"))
        self.assertEqual(len([line for line in self.logs if "go back to the queue" in line]), 1, self.logs)

    def test_another_backend_also_gives_them_a_chance(self):
        class OtherBackend(SizedTranslator):
            pass

        failed = self._store_with_a_failed_text()
        old, new = SizedTranslator("OLD"), OtherBackend("NEW")
        old.model = new.model = "same name"
        self.run_once(old, make_translator=lambda: new, config_changed=lambda: True)
        self.assertEqual(Store.load(self.store_path).entries[failed].target, "NEW:x")

    def test_the_same_model_with_other_settings_keeps_them_failed(self):
        failed = self._store_with_a_failed_text()
        write_pending(self.mod, "a")
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        old.model = new.model = "small"  # only the temperature (say) changed
        self.run_once(old, make_translator=lambda: new, config_changed=lambda: True)
        entry = Store.load(self.store_path).entries[failed]
        self.assertEqual((entry.status, entry.attempts), (STATUS_FAILED, 3))
        self.assertEqual([line for line in self.logs if "go back to the queue" in line], [])

    def test_collecting_only_before_is_not_a_model_change(self):
        # No translator before ("only collect"): nothing says the failed ones came from another model.
        failed = self._store_with_a_failed_text()
        new = SizedTranslator("NEW")
        new.model = "big"
        self.run_once(None, make_translator=lambda: new, config_changed=lambda: True)
        self.assertEqual(Store.load(self.store_path).entries[failed].status, STATUS_FAILED)

    def test_no_change_no_rebuild(self):
        write_pending(self.mod, "a", "b", "c")
        old = SizedTranslator("OLD")
        built: list[int] = []
        self.run_once(old, make_translator=lambda: built.append(1) or SizedTranslator("NEW"),
                      config_changed=lambda: False)
        self.assertEqual(built, [])
        self.assertFalse(old.closed)

    def test_a_factory_that_fails_keeps_the_old_translator(self):
        write_pending(self.mod, "a", "b", "c")

        def broken():
            raise ValueError("no such language pair")

        old = SizedTranslator("OLD")
        self.run_once(old, make_translator=broken, config_changed=lambda: True)
        self.assertEqual(set(self.translated_by().values()), {"OLD"})
        self.assertTrue(any("could not update the translator" in line and "no such language pair" in line
                            for line in self.logs), self.logs)
        self.assertFalse(old.closed)

    def test_a_bridge_that_only_collects_starts_translating_after_the_change(self):
        write_pending(self.mod, "a", "b")
        new = SizedTranslator("NEW")
        self.run_once(None, make_translator=lambda: new, config_changed=lambda: True)
        self.assertEqual(set(self.translated_by().values()), {"NEW"})

    def test_a_factory_that_answers_none_goes_back_to_collecting(self):
        write_pending(self.mod, "a", "b")
        old = SizedTranslator("OLD")
        self.run_once(old, make_translator=lambda: None, config_changed=lambda: True)
        self.assertEqual(old.calls, 0)
        self.assertEqual(Store.load(self.store_path).pending().__len__(), 2)

    def test_a_failed_rebuild_is_tried_again_without_another_change(self):
        """Reviewed: switching to Opus-MT before the model was installed kept the old translator for ever."""
        write_pending(self.mod, "a", "b", "c", "d")
        attempts: list[int] = []
        new = SizedTranslator("NEW", batch=1)

        def factory():
            attempts.append(1)
            if len(attempts) < 3:
                raise ValueError("the model is not installed yet")
            return new

        changes = iter([True])  # the settings changed once; nothing else changes after that
        stop = threading.Event()
        thread = threading.Thread(
            target=bridge.run, args=(self.store_path, self.mod, SizedTranslator("OLD", batch=1)),
            kwargs={"poll": 0.02, "stop": stop, "log": self.logs.append, "make_translator": factory,
                    "config_changed": lambda: next(changes, False)}, daemon=True)
        with mock.patch.object(bridge, "RETRY_SECONDS", 0.05):
            thread.start()
            deadline = time.monotonic() + 10
            while not any("translator updated" in line for line in self.logs) and time.monotonic() < deadline:
                time.sleep(0.02)
            stop.set()
            thread.join(timeout=10)
        self.assertTrue(any("translator updated" in line for line in self.logs), self.logs)
        self.assertGreaterEqual(len(attempts), 3)
        failures = [line for line in self.logs if "could not update the translator" in line]
        self.assertEqual(len(failures), 1, failures)  # said once for the change, not at every retry

    def test_without_a_factory_nothing_is_asked(self):
        write_pending(self.mod, "a")
        asked: list[int] = []
        self.run_once(SizedTranslator("OLD"), config_changed=lambda: asked.append(1) or True)
        self.assertEqual(asked, [])

    def test_the_scope_of_the_translator_follows_the_swap(self):
        events: list[str] = []

        @contextlib.contextmanager
        def scope(translator):
            events.append(f"enter {getattr(translator, 'name', None)}")
            try:
                yield
            finally:
                events.append(f"exit {getattr(translator, 'name', None)}")

        write_pending(self.mod, "a", "b", "c", "d")
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        answers = iter([False, True, False])
        self.run_once(old, make_translator=lambda: new, config_changed=lambda: next(answers),
                      use_translator=scope)
        self.assertEqual(events, ["enter OLD", "exit OLD", "enter NEW", "exit NEW"])

    def test_the_scope_ends_when_the_bridge_stops_early(self):
        events: list[str] = []

        @contextlib.contextmanager
        def scope(translator):
            events.append("enter")
            try:
                yield
            finally:
                events.append("exit")

        stop = threading.Event()
        stop.set()
        bridge.run(self.store_path, self.mod, translator=SizedTranslator("OLD"), poll=0.01, stop=stop,
                   log=self.logs.append, use_translator=scope)
        self.assertEqual(events, ["enter", "exit"])

    def test_a_translator_built_by_the_bridge_is_closed_when_it_ends(self):
        write_pending(self.mod, "a")
        old, new = SizedTranslator("OLD"), SizedTranslator("NEW")
        self.run_once(old, make_translator=lambda: new, config_changed=lambda: True)
        self.assertTrue(new.closed)  # the bridge made it, the bridge closes it
        self.assertTrue(old.closed)  # and the one it replaced


class OneBridgePerGameTests(unittest.TestCase):
    """N13: a lock inside the mod folder lets one bridge at a time serve a game, whoever starts it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mod = os.path.join(self.tmp.name, "mod")
        os.makedirs(self.mod)
        self.store_path = os.path.join(self.tmp.name, "translations.json")

    def start_background_bridge(self):
        """A bridge in a thread; returns (thread, stop event, log lines) once it is watching."""
        stop = threading.Event()
        logs: list[str] = []
        thread = threading.Thread(
            target=bridge.run, args=(self.store_path, self.mod),
            kwargs={"poll": 0.05, "stop": stop, "log": logs.append}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not any("watching" in line for line in logs) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(any("watching" in line for line in logs), logs)
        return thread, stop, logs

    def test_a_second_bridge_on_the_same_game_returns_3(self):
        thread, stop, _logs = self.start_background_bridge()
        try:
            second: list[str] = []
            code = bridge.run(self.store_path, self.mod, once=True, log=second.append)
            self.assertEqual(code, 3)
            self.assertTrue(any("another bridge already serves this game" in line for line in second), second)
            self.assertFalse(any("watching" in line for line in second), second)  # it never started
        finally:
            stop.set()
            thread.join(timeout=10)
        # the first one ended: the game is free again
        self.assertEqual(bridge.run(self.store_path, self.mod, once=True, log=lambda _m: None), 0)

    def test_a_bridge_in_another_process_holds_the_game(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1])\n"
            "from uetl import bridge\n"
            "bridge.run(sys.argv[2], sys.argv[3], poll=0.05, log=lambda m: print(m, flush=True))\n"
        )
        child = subprocess.Popen([sys.executable, "-c", code, ROOT, self.store_path, self.mod],
                                 stdout=subprocess.PIPE, text=True, encoding="utf-8")
        try:
            seen = []
            while not any("watching" in line for line in seen):
                line = child.stdout.readline()
                if not line:  # the child ended before it was watching
                    self.fail(f"the bridge process died: {seen}")
                seen.append(line)
            self.assertEqual(bridge.run(self.store_path, self.mod, once=True, log=lambda _m: None), 3)
        finally:
            child.kill()
            child.wait(timeout=10)
            child.stdout.close()
        # Windows lets go of the dead process's file lock a moment after it exits
        deadline = time.monotonic() + 5
        code = 3
        while code == 3 and time.monotonic() < deadline:
            code = bridge.run(self.store_path, self.mod, once=True, log=lambda _m: None)
            time.sleep(0.05)
        self.assertEqual(code, 0)

    def test_the_same_thread_cannot_run_a_second_bridge_on_the_game_either(self):
        nested: list[int] = []

        class Nesting(FakeTranslator):
            def translate_all(inner, entries, **kwargs):  # noqa: N805
                nested.append(bridge.run(self.store_path, self.mod, once=True, log=lambda _m: None))
                return FakeTranslator.translate_all(inner, entries, **kwargs)

        write_pending(self.mod, "a")
        self.assertEqual(bridge.run(self.store_path, self.mod, translator=Nesting(), once=True,
                                    log=lambda _m: None), 0)
        self.assertEqual(nested, [3])  # a lock that means "the only one" is not reentrant

    def test_two_games_do_not_block_each_other(self):
        other_mod = os.path.join(self.tmp.name, "other mod")
        os.makedirs(other_mod)
        thread, stop, _logs = self.start_background_bridge()
        try:
            code = bridge.run(os.path.join(self.tmp.name, "other.json"), other_mod, once=True,
                              log=lambda _m: None)
            self.assertEqual(code, 0)
        finally:
            stop.set()
            thread.join(timeout=10)

    def test_the_lock_is_inside_the_mod_folder_and_a_missing_folder_is_not_created(self):
        self.assertEqual(bridge.run(self.store_path, self.mod, once=True, log=lambda _m: None), 0)
        self.assertTrue(os.path.isfile(os.path.join(self.mod, ".uetl-bridge.lock")))
        missing = os.path.join(self.tmp.name, "Mods", "uetl_translator")
        self.assertEqual(bridge.run(self.store_path, missing, once=True, log=lambda _m: None), 0)
        self.assertFalse(os.path.exists(missing))  # B8: the mod folder is the installer's to create

    def test_a_lock_file_that_cannot_be_made_does_not_stop_the_bridge(self):
        logs: list[str] = []
        with mock.patch.object(bridge, "store_lock", side_effect=PermissionError("denied")):
            code = bridge.run(self.store_path, self.mod, once=True, log=logs.append)
        self.assertEqual(code, 0)
        self.assertTrue(any("going on without it" in line for line in logs), logs)
        with mock.patch.object(bridge, "store_lock", side_effect=PermissionError("denied")):
            self.assertFalse(bridge.serving(self.mod))  # the probe says "nobody", run() says why it cannot lock

    def test_a_probe_in_flight_does_not_make_a_real_bridge_give_up(self):
        """Reviewed: with a zero wait, a serving() probe that held the lock at that instant made run() answer 3."""
        stop = threading.Event()
        probing = threading.Thread(target=lambda: [bridge.serving(self.mod) for _ in range(400)], daemon=True)
        codes: list[int] = []
        probing.start()
        for _ in range(40):
            codes.append(bridge.run(self.store_path, self.mod, once=True, log=lambda _m: None))
        probing.join(timeout=30)
        stop.set()
        self.assertEqual(set(codes), {0}, codes)

    def test_the_old_per_app_lock_is_gone(self):
        self.assertFalse(hasattr(bridge, "acquire_lock") or hasattr(bridge, "release_lock"))
        source = open(os.path.join(ROOT, "uetl", "cli.py"), encoding="utf-8").read()
        self.assertNotIn(".uetl-bridge.lock", source)

    def test_cli_bridge_command_answers_3_when_the_game_is_taken(self):
        from uetl import cli

        thread, stop, _logs = self.start_background_bridge()
        args = SimpleNamespace(game=None, name=None, store=self.store_path, api_url=None, model=None,
                               mod_dir=self.mod, poll=0.05, batch=0, no_ai=True, fake_ai=False,
                               limit=0, once=True)
        cfg = {"games": {}, "current": "", "api": {}, "translation": {}}
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                code = cli.cmd_bridge(args, cfg)
        finally:
            stop.set()
            thread.join(timeout=10)
        self.assertEqual(code, 3, out.getvalue())

    def test_the_bridge_command_watches_the_window_of_the_game_too(self):
        from uetl import cli, game_window

        exe = os.path.join(self.mod, "Moon-Win64-Shipping.exe")
        cfg = {"games": {"moon": {"game_exe": exe}}, "current": "moon", "api": {}, "translation": {}}
        for once in (False, True):
            watched: list = []
            started = threading.Event()

            def keep(game_exe, stop, **_kw):
                watched.append((game_exe, stop))
                started.set()

            def run(*_args, **_kw):
                started.wait(0.2 if once else 10)
                watched.append("the bridge ends")
                return 0

            args = SimpleNamespace(game=None, name=None, store=self.store_path, api_url=None, model=None,
                                   mod_dir=self.mod, poll=0.05, batch=0, no_ai=True, fake_ai=False,
                                   limit=0, once=once)
            with mock.patch.object(game_window, "keep_clickable", keep), mock.patch.object(bridge, "run", run), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(cli.cmd_bridge(args, cfg), 0)
            if once:  # one pass over the files, with no game to look after
                self.assertEqual(watched, ["the bridge ends"])
            else:
                self.assertEqual(watched[0][0], exe)
                self.assertTrue(watched[0][1].is_set(), "it ends with the bridge")


class BackgroundJobTests(unittest.TestCase):
    """B2 / I9 / B21: one thread with a stop signal of its own per run, and a state that is read in one place."""

    def setUp(self):
        from uetl.gui.jobs import BackgroundJob

        self.job = BackgroundJob("test-job")
        self.addCleanup(self.release_all)
        self.gates: list[threading.Event] = []

    def release_all(self):
        for gate in self.gates:
            gate.set()
        self.job.stop(timeout=5)

    def blocker(self, ignore_stop=False):
        """A target that runs until its gate opens (and, unless told to ignore it, until it is asked to stop)."""
        gate = threading.Event()
        self.gates.append(gate)
        seen: dict = {}

        def target(stop, *args, **kwargs):
            seen["stop"] = stop
            seen["args"], seen["kwargs"] = args, kwargs
            while not gate.is_set() and (ignore_stop or not stop.is_set()):
                time.sleep(0.005)
            seen["ended"] = True

        return target, gate, seen

    def test_start_runs_the_target_with_its_own_stop_event(self):
        target, gate, seen = self.blocker()
        self.assertEqual(self.job.start(target, 1, key="v", info={"slug": "a"}), "")
        self.assertTrue(self.job.running)
        deadline = time.monotonic() + 5
        while "stop" not in seen and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertEqual((seen["args"], seen["kwargs"]), ((1,), {"key": "v"}))
        self.assertTrue(self.job.stop(timeout=5))
        self.assertTrue(seen["stop"].is_set())
        self.assertFalse(self.job.running)
        self.assertTrue(seen["ended"])

    def test_a_running_job_refuses_a_second_start(self):
        target, gate, _seen = self.blocker()
        self.assertEqual(self.job.start(target), "")
        again, _gate2, _seen2 = self.blocker()
        self.assertEqual(self.job.start(again), "running")

    def test_a_job_that_was_asked_to_stop_but_is_still_alive_says_stopping(self):
        target, gate, seen = self.blocker(ignore_stop=True)  # stuck in a slow call
        self.assertEqual(self.job.start(target), "")
        self.assertFalse(self.job.stop(timeout=0.05))  # not finished within the time given
        self.assertTrue(self.job.running and self.job.stopping)
        again, _gate2, _seen2 = self.blocker()
        self.assertEqual(self.job.start(again), "stopping")
        gate.set()
        self.assertTrue(self.job.join(timeout=5))
        self.assertEqual(self.job.start(again), "")  # now it can start

    def test_a_stale_thread_never_sees_the_stop_event_of_the_next_run(self):
        """I9 / B2: the old design cleared one shared Event at the next start, and the old thread went on."""
        first, gate1, seen1 = self.blocker(ignore_stop=True)
        self.job.start(first)
        deadline = time.monotonic() + 5
        while "stop" not in seen1 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.job.stop(timeout=0.05)
        gate1.set()
        self.job.join(timeout=5)
        second, _gate2, seen2 = self.blocker()
        self.job.start(second)
        deadline = time.monotonic() + 5
        while "stop" not in seen2 and time.monotonic() < deadline:
            time.sleep(0.005)
        self.assertIsNot(seen1["stop"], seen2["stop"])
        self.assertTrue(seen1["stop"].is_set())  # still set: nothing cleared it
        self.assertFalse(seen2["stop"].is_set())

    def test_state_reports_running_stopping_and_the_info_of_the_run(self):
        self.assertEqual(self.job.state(), {"running": False, "stopping": False})
        target, gate, _seen = self.blocker(ignore_stop=True)
        self.job.start(target, info={"slug": "a", "mode": "translating"})
        self.assertEqual(self.job.state(), {"running": True, "stopping": False, "slug": "a", "mode": "translating"})
        self.job.stop(timeout=0.01)
        self.assertEqual(self.job.state()["stopping"], True)
        gate.set()
        self.job.join(timeout=5)
        self.assertEqual(self.job.state(), {"running": False, "stopping": False, "slug": "a", "mode": "translating"})

    def test_stop_and_join_on_a_job_that_never_ran_are_quiet(self):
        self.assertTrue(self.job.stop())
        self.assertTrue(self.job.join())
        self.assertFalse(self.job.running)

    def test_a_target_that_ends_by_itself_frees_the_job(self):
        self.assertEqual(self.job.start(lambda stop: None), "")
        self.assertTrue(self.job.join(timeout=5))
        self.assertEqual(self.job.start(lambda stop: None), "")

    def test_a_target_that_raises_does_not_leave_the_job_running(self):
        def boom(stop):
            raise RuntimeError("boom")

        with mock.patch.object(threading, "excepthook", lambda args: None):
            self.assertEqual(self.job.start(boom), "")
            self.assertTrue(self.job.join(timeout=5))
        self.assertFalse(self.job.running)

    def test_the_state_is_never_read_as_two_separate_attributes(self):
        """B21: `x is not None and x.is_alive()` read the attribute twice; a poll in between raised."""
        import re

        source = _gui_api_source()
        self.assertEqual(re.findall(r"self\._\w+\.is_alive\(\)", source), [])
        self.assertEqual(re.findall(r"self\._\w+ is not None and self\._\w+\.is_alive", source), [])


class BridgeProbeTests(unittest.TestCase):
    def test_serving_tells_whether_a_bridge_holds_the_game(self):
        with tempfile.TemporaryDirectory() as tmp:
            mod = os.path.join(tmp, "mod")
            os.makedirs(mod)
            store = os.path.join(tmp, "t.json")
            self.assertFalse(bridge.serving(mod))
            stop = threading.Event()
            logs: list[str] = []
            thread = threading.Thread(target=bridge.run, args=(store, mod),
                                      kwargs={"poll": 0.05, "stop": stop, "log": logs.append}, daemon=True)
            thread.start()
            try:
                deadline = time.monotonic() + 10
                while not bridge.serving(mod) and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(bridge.serving(mod), logs)
                self.assertFalse(bridge.serving(os.path.join(tmp, "nowhere")))  # no folder, nobody serves it
            finally:
                stop.set()
                thread.join(timeout=10)
            self.assertFalse(bridge.serving(mod))


class PlayFollowTests(unittest.TestCase):
    """N20: a game that hands over to another process is followed, not abandoned."""

    def clock(self):
        now = [0.0]
        return now, (lambda: now[0]), (lambda seconds: now.__setitem__(0, now[0] + seconds))

    def proc(self, now, lifetime):
        class Proc:
            def wait(self_inner):  # noqa: N805
                now[0] += lifetime

        return Proc()

    def test_a_game_that_lived_a_while_ends_the_play_at_once(self):
        from uetl import cli

        now, clock, sleep = self.clock()
        found: list[str] = []
        logs: list[str] = []
        cli.wait_for_game(self.proc(now, 600), "MyGame-Win64-Shipping.exe", log=logs.append,
                          find=lambda name: found.append(name) or [], alive=lambda pid: False,
                          sleep=sleep, now=clock)
        # C11: no other process: it ends after the short grace, without a word
        self.assertLessEqual(now[0], 600 + cli.LONG_RUN_GRACE_SECONDS + 1)
        self.assertEqual(logs, [])

    def test_a_launcher_that_lived_twenty_seconds_hands_over_to_the_game(self):
        # C11 (e6-A): the launcher/DRM exits at 20 s; the game is another pid, already running.
        from uetl import cli

        now, clock, sleep = self.clock()
        launcher = self.proc(now, 20)
        launcher.pid = 100
        adopted: list[int] = []
        alive_answers = iter([True, True, False])
        cli.wait_for_game(launcher, "MyGame-Win64-Shipping.exe", on_new_pid=adopted.append, log=lambda _m: None,
                          find=lambda name: [100, 777], alive=lambda pid: next(alive_answers), sleep=sleep, now=clock)
        self.assertEqual(adopted, [777], "the other pid, not the launcher's own")
        self.assertEqual(list(alive_answers), [])

    def test_a_game_that_shows_up_late_is_still_followed(self):
        from uetl import cli

        now, clock, sleep = self.clock()
        adopted: list[int] = []
        appears_at = 2 + 60  # a minute after the quick exit: past the old 30 s
        cli.wait_for_game(self.proc(now, 2), "MyGame-Win64-Shipping.exe", on_new_pid=adopted.append,
                          log=lambda _m: None, find=lambda name: [9] if now[0] >= appears_at else [],
                          alive=lambda pid: False, sleep=sleep, now=clock)
        self.assertEqual(adopted, [9])

    def test_a_game_already_open_is_attached_to(self):
        from uetl import cli

        answers = iter([True, None, False])
        naps: list[float] = []
        cli.AttachedGame(5, alive=lambda pid: next(answers), sleep=naps.append).wait()
        self.assertEqual(naps, [1.0, 1.0])

    def test_a_quick_exit_makes_play_follow_the_process_the_game_became(self):
        from uetl import cli

        now, clock, sleep = self.clock()
        searches = iter([[], [], [555]])
        alive_answers = iter([True, True, None, False])  # None: Windows would not say, so it is still there
        adopted: list[int] = []
        logs: list[str] = []
        cli.wait_for_game(self.proc(now, 3), "MyGame-Win64-Shipping.exe", on_new_pid=adopted.append,
                          log=logs.append, find=lambda name: next(searches),
                          alive=lambda pid: next(alive_answers), sleep=sleep, now=clock)
        self.assertEqual(adopted, [555])
        self.assertTrue(any("555" in line and "MyGame-Win64-Shipping.exe" in line for line in logs), logs)
        self.assertEqual(list(alive_answers), [])  # waited until the answer was a definite "gone"

    def test_nothing_to_follow_ends_after_the_search_time(self):
        from uetl import cli

        now, clock, sleep = self.clock()
        logs: list[str] = []
        cli.wait_for_game(self.proc(now, 2), "MyGame-Win64-Shipping.exe", log=logs.append,
                          find=lambda name: [], alive=lambda pid: False, sleep=sleep, now=clock)
        self.assertGreaterEqual(now[0], 2 + cli.FIND_GAME_SECONDS)
        self.assertLess(now[0], 2 + cli.FIND_GAME_SECONDS + 5)
        self.assertTrue(any("could not find" in line for line in logs), logs)

    def test_the_default_search_matches_the_process_name_without_case(self):
        from uetl import cli
        from uetl.processes import ProcessInfo

        listing = [ProcessInfo(1, "explorer.exe"), ProcessInfo(2, "mygame-win64-shipping.EXE")]
        with mock.patch.object(cli, "list_processes", lambda: listing):
            self.assertEqual(cli.find_game_pids("MyGame-Win64-Shipping.exe"), [2])
            self.assertEqual(cli.find_game_pids(""), [])


class KeepClickableTests(unittest.TestCase):
    """uetl/game_window.py: a game that lost the front while it was loading keeps taking clicks."""

    GAME = r"C:\Games\Moon\Moon\Binaries\Win64\Moon-Win64-Shipping.exe"

    def keep(self, front, seconds, *, exe=GAME, programs=None, answer=lambda at: True, told=None):
        """Run the keeper over a made-up timeline: ``front(at)`` is (window, process) at that second.

        Returns what it told the game, [(second, window, active)], its log lines and when it ended.
        """
        from uetl import game_window

        clock = [0.0]
        sent: list[tuple[float, int, bool]] = []
        logs: list = []

        class Stop:
            def wait(self, pause):
                clock[0] += pause
                return clock[0] > seconds

        class Desktop:
            def front(self):
                return front(clock[0])

            def program(self, pid):
                return (programs or {50: KeepClickableTests.GAME}).get(pid, "")

            def tell(self, hwnd, active):
                sent.append((round(clock[0], 1), hwnd, active))
                if told is not None:
                    told(clock[0], active)
                return answer(clock[0])

        game_window.keep_clickable(exe, Stop(), log=logs.append, desktop=Desktop(), now=lambda: clock[0])
        return sent, logs, clock[0]

    def test_the_flag_the_loading_left_wrong_is_put_right(self):
        # What the engine does: the "inactive" of the loss is put off and handled after the "active" of
        # the return, so its flag ends up off with the window in front.
        flag = {"active": True, "fixed_at": None}

        def front(at):
            if at < 1:
                return 0, 0
            if 2 <= at < 2.6:
                return 0, 0  # a console took the front
            if at >= 2.8 and flag["active"] and flag["fixed_at"] is None:
                flag["active"] = False
            return 7, 50

        def told(at, active):
            if active and not flag["active"]:
                flag.update(active=True, fixed_at=at)

        _sent, logs, _end = self.keep(front, 20, told=told)
        self.assertTrue(flag["active"], "the game knows it is active again")
        self.assertLess(flag["fixed_at"], 4.2, "about a second after it came back")
        self.assertEqual([getattr(line, "code", "") for line in logs], ["log_play_window_back"], "said once")

    def test_only_the_game_and_only_while_it_is_in_front(self):
        other = {50: self.GAME, 60: r"C:\Games\Moonlight\Moonlight-Win64-Shipping.exe", 61: ""}
        for pid in (60, 61):  # another Unreal game (its folder starts alike), and one Windows says nothing of
            sent, logs, _end = self.keep(lambda at, pid=pid: (9, pid), 30, programs=other, exe=r"C:\Games\Moon\Moon.exe")
            self.assertEqual((sent, logs), ([], []))
        sent, _logs, _end = self.keep(lambda at: (7, 50) if at < 5 else (0, 0), 60)
        self.assertTrue(sent and max(at for at, _hwnd, _active in sent) < 5.3, str(sent[-3:]))

    def test_a_look_at_the_program_that_failed_is_tried_again(self):
        class Slow(dict):
            asked = 0

            def get(self, pid, default=None):
                Slow.asked += 1
                return super().get(pid, default) if Slow.asked > 5 else default

        sent, _logs, _end = self.keep(lambda at: (7, 50), 5, programs=Slow({50: self.GAME}))
        self.assertTrue(sent, "a process Windows would not name at first is still recognized")
        self.assertEqual(Slow.asked, 6, "and not asked about again after that")

    def test_the_process_a_launcher_hands_over_to_is_the_game_too(self):
        # the profile points to the small .exe of the game's folder: the window is of the one it starts
        launcher = r"C:\Games\Moon\Moon.exe"
        sent, _logs, _end = self.keep(lambda at: (7, 50), 3, exe=launcher)
        self.assertTrue(sent)
        # the first process gave way to another one: it opens too, with all the reminders
        sent, logs, _end = self.keep(lambda at: (7, 50) if at < 30 else (8, 51), 130,
                                     programs={50: self.GAME, 51: self.GAME})
        self.assertGreaterEqual(sum(1 for _at, hwnd, _active in sent if hwnd == 8), 60)
        self.assertEqual(logs, [])

    def test_a_healthy_game_is_left_alone_after_it_opened(self):
        # a repeated reminder is not free: a Shift pressed in that same frame can go unnoticed
        sent, logs, _end = self.keep(lambda at: (7, 50), 3 * 3600)
        self.assertTrue(all(active for _at, _hwnd, active in sent))
        late = [at for at, _hwnd, _active in sent if at > 70]
        self.assertLessEqual(len(late), 15, "rarer and rarer")
        self.assertLess(max(late), 1200, "and then none")
        self.assertEqual(logs, [])

    def test_a_loading_of_minutes_is_covered(self):
        # the engine handles the old "inactive" only when the loading ends, long after the first minute
        for loading in (90, 150, 400):
            flag = {"active": True, "fixed_at": None}

            def front(at, loading=loading, flag=flag):
                if at >= loading and flag["fixed_at"] is None:
                    flag["active"] = False
                return 7, 50

            def told(at, active, loading=loading, flag=flag):
                if active and at >= loading and flag["fixed_at"] is None:
                    flag.update(active=True, fixed_at=at)

            self.keep(front, 900, told=told)
            self.assertIsNotNone(flag["fixed_at"], loading)
            self.assertLess(flag["fixed_at"] - loading, loading / 2, "sooner the shorter the loading")

    def test_a_return_to_the_front_later_on_is_covered_too(self):
        for later in (200, 7200):  # with the reminders of the opening still coming, and long after the last one
            sent, logs, _end = self.keep(lambda at, later=later: (0, 0) if later <= at < later + 1 else (7, 50), later + 6)
            self.assertGreaterEqual(sum(1 for at, _hwnd, _active in sent if at > later + 1), 3)
            self.assertEqual(logs, [], "the game was not opening: nothing to say")

    def test_a_reminder_the_game_did_not_handle_does_not_count(self):
        # ten minutes building shaders with no look at the messages, and then the game goes on
        sent, _logs, _end = self.keep(lambda at: (7, 50), 700, answer=lambda at: at > 600)
        self.assertGreaterEqual(sum(1 for at, _hwnd, _active in sent if 600 < at < 670), 55)

    def test_a_window_that_left_the_front_meanwhile_is_told_so(self):
        now = [0.0]
        looks = []

        def front(at):
            now[0] = at
            looks.append(at)
            return (7, 50) if len(looks) == 1 else (0, 0)  # gone right after the first look

        sent, _logs, _end = self.keep(front, 3)
        self.assertEqual([active for _at, _hwnd, active in sent], [True, False])

    def test_a_game_run_as_administrator_ends_the_watch(self):
        sent, _logs, end = self.keep(lambda at: (7, 50), 60, answer=lambda at: None)
        self.assertEqual(len(sent), 1)
        self.assertLess(end, 1)

    def test_with_no_game_there_is_nothing_to_watch(self):
        sent, _logs, end = self.keep(lambda at: (7, 50), 60, exe="")
        self.assertEqual((sent, end), ([], 0.0))

    def test_outside_windows_there_is_nothing_to_watch(self):
        from uetl import game_window

        stop = threading.Event()  # never set: the watch has to end by itself
        with mock.patch.object(game_window.os, "name", "posix"), \
                mock.patch.object(game_window, "Desktop", side_effect=AssertionError("asked Windows")):
            game_window.keep_clickable(self.GAME, stop)

    def test_the_real_message_reaches_a_real_window(self):
        if os.name != "nt":
            self.skipTest("Windows messages")
        import ctypes
        from ctypes import wintypes

        from uetl import game_window

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                           ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                           wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        seen: list[tuple[int, int, int]] = []

        def on_message(hwnd, message, wparam, lparam):
            if message == 0x001C:  # WM_ACTIVATEAPP
                seen.append((message, wparam, lparam))
            return user32.DefWindowProcW(hwnd, message, wparam, lparam)

        class WindowClass(ctypes.Structure):
            _fields_ = [("style", wintypes.UINT), ("proc", proc_type), ("cls_extra", ctypes.c_int),
                        ("wnd_extra", ctypes.c_int), ("instance", wintypes.HINSTANCE), ("icon", wintypes.HANDLE),
                        ("cursor", wintypes.HANDLE), ("background", wintypes.HANDLE), ("menu", wintypes.LPCWSTR),
                        ("name", wintypes.LPCWSTR)]

        callback = proc_type(on_message)
        made: list[int] = []
        ready, quiet, quit_now = threading.Event(), threading.Event(), threading.Event()

        def window_thread():
            cls = WindowClass(proc=callback, instance=kernel32.GetModuleHandleW(None), name="uetl-test-window")
            user32.RegisterClassW(ctypes.byref(cls))
            made.append(user32.CreateWindowExW(0, "uetl-test-window", "uetl test", 0, 0, 0, 10, 10, None, None,
                                               cls.instance, None) or 0)  # never shown
            ready.set()
            message = wintypes.MSG()
            while not quit_now.is_set():
                if not quiet.is_set():  # "quiet" is a game that does not look at its messages
                    while user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 1):
                        user32.DispatchMessageW(ctypes.byref(message))
                time.sleep(0.005)
            user32.DestroyWindow(wintypes.HWND(made[0]))
            user32.UnregisterClassW("uetl-test-window", cls.instance)

        thread = threading.Thread(target=window_thread, daemon=True)
        thread.start()
        try:
            self.assertTrue(ready.wait(5) and made[0], "the test window")
            desktop = game_window.Desktop()
            self.assertIs(desktop.tell(made[0], True), True)
            self.assertIs(desktop.tell(made[0], False), True)
            self.assertEqual(seen, [(0x001C, 1, 0), (0x001C, 0, 0)])
            quiet.set()
            time.sleep(0.05)
            started = time.monotonic()
            self.assertIs(desktop.tell(made[0], True), False, "no answer in time")
            self.assertLess(time.monotonic() - started, 3)
        finally:
            quit_now.set()
            thread.join(5)
        self.assertIs(desktop.tell(made[0], True), False, "a window that is gone")
        # asked of Windows: with the Python of the Microsoft Store, sys only knows the alias
        own = ctypes.create_unicode_buffer(32768)
        kernel32.GetModuleFileNameW(None, own, len(own))
        self.assertEqual(os.path.normcase(desktop.program(os.getpid())), os.path.normcase(os.path.realpath(own.value)))
        hwnd, pid = desktop.front()
        self.assertEqual(bool(hwnd), bool(pid))


class PlayImagesTests(unittest.TestCase):
    """D10: the shortcut's play process also runs the image loop of its game."""

    def setUp(self):
        from uetl import cli

        self.cli = cli
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        exe = os.path.join(self.tmp.name, "Game", "Binaries", "Win64", "MyGame-Win64-Shipping.exe")
        os.makedirs(os.path.dirname(exe))
        self.mod = os.path.join(self.tmp.name, "Game", "Mods", "uetl_translator")
        self.images = os.path.join(self.mod, "images")
        os.makedirs(self.images)
        self.cfg_path = os.path.join(self.tmp.name, "uetl.config.json")
        config.save(self.cfg_path, {
            "current": "mygame",
            "api": {"backend": "google"},
            "games": {"mygame": {"game_exe": exe, "source_lang": "ja", "lang": "en",
                                 "mod_dir": self.mod, "store": os.path.join(self.tmp.name, "t.json")}},
        })
        patcher = mock.patch.object(cli, "CONFIG_PATH", self.cfg_path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stop = threading.Event()
        self.logs: list[str] = []

    def run_thread(self, fake_watch, models_ready=True):
        from uetl import image_translate, ocr_models

        patches = [
            mock.patch.object(image_translate, "watch", fake_watch),
            mock.patch.object(ocr_models, "models_ready", lambda source: models_ready),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        thread = threading.Thread(
            target=self.cli.play_images,
            args=("mygame", self.mod, os.path.join(self.tmp.name, "t.json"), self.stop),
            kwargs={"log": self.logs.append, "poll": 0.02}, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.stop.set(), thread.join(timeout=5)))
        return thread

    def test_it_waits_until_images_are_enabled_and_then_watches_this_game(self):
        calls: list[tuple] = []

        def fake_watch(mod_dir, store_path, translator, source, target, stop, **kwargs):
            calls.append((mod_dir, store_path, source, target, sorted(kwargs)))
            return "stop"

        thread = self.run_thread(fake_watch)
        time.sleep(0.2)
        self.assertEqual(calls, [])  # not enabled: nothing imported, nothing started
        with open(os.path.join(self.images, "enabled"), "w", encoding="utf-8") as fh:
            fh.write("1\n")
        thread.join(timeout=5)
        self.assertEqual(len(calls), 1)
        mod_dir, store_path, source, target, keys = calls[0]
        self.assertEqual((mod_dir, source, target), (self.mod, "ja", "en"))
        self.assertTrue({"log", "ready", "make_translator", "config_changed", "overrides"} <= set(keys))
        self.assertNotIn("on_cycle", keys)  # IM5: the mod runs the scan batches by itself

    def test_it_watches_again_when_images_are_turned_off_and_on(self):
        calls: list[int] = []
        enabled = os.path.join(self.images, "enabled")
        with open(enabled, "w", encoding="utf-8") as fh:
            fh.write("1\n")

        def fake_watch(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                os.remove(enabled)
                return "disabled"
            return "stop"

        thread = self.run_thread(fake_watch)
        time.sleep(0.2)
        self.assertEqual(calls, [1])
        with open(enabled, "w", encoding="utf-8") as fh:
            fh.write("1\n")
        thread.join(timeout=5)
        self.assertEqual(calls, [1, 1])

    def test_missing_packages_end_the_thread_quietly(self):
        with open(os.path.join(self.images, "enabled"), "w", encoding="utf-8") as fh:
            fh.write("1\n")
        thread = self.run_thread(lambda *a, **k: "packages")
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())  # no loop of "missing packages" every two seconds

    def test_the_wait_for_the_models_is_the_loops_reason(self):
        seen: list[str] = []
        with open(os.path.join(self.images, "enabled"), "w", encoding="utf-8") as fh:
            fh.write("1\n")

        def fake_watch(*args, ready=None, **kwargs):
            seen.append(ready())
            return "stop"

        thread = self.run_thread(fake_watch, models_ready=False)
        thread.join(timeout=5)
        self.assertEqual(len(seen), 1)
        self.assertIn("OCR models", seen[0])

    def test_a_translator_that_cannot_be_built_is_logged_and_ends_the_thread(self):
        from uetl import profiles as profiles_mod

        with open(os.path.join(self.images, "enabled"), "w", encoding="utf-8") as fh:
            fh.write("1\n")

        def broken(*args, **kwargs):
            raise ValueError("no such pair")

        with mock.patch.object(profiles_mod, "make_translator", broken):
            thread = self.run_thread(lambda *a, **k: "stop")
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(any("no such pair" in line for line in self.logs), self.logs)


class ProcessLivenessTests(unittest.TestCase):
    """B26: "gone" and "Windows will not tell" are different answers."""

    def setUp(self):
        if os.name != "nt":
            self.skipTest("Windows only")

    def test_this_process_is_running(self):
        from uetl import processes

        self.assertIs(processes.is_running(os.getpid()), True)

    def test_a_finished_process_is_gone(self):
        from uetl import processes

        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait(timeout=60)
        self.assertIs(processes.is_running(child.pid), False)

    def test_pid_zero_is_gone(self):
        from uetl import processes

        self.assertIs(processes.is_running(0), False)

    def test_access_denied_is_unknown_not_gone(self):
        from uetl import processes

        fake = mock.Mock()
        fake.OpenProcess.return_value = 0
        with mock.patch.object(processes, "k32", fake), \
                mock.patch.object(processes.ctypes, "get_last_error", return_value=5):
            self.assertIsNone(processes.is_running(1234))
        with mock.patch.object(processes, "k32", fake), \
                mock.patch.object(processes.ctypes, "get_last_error", return_value=87):
            self.assertIs(processes.is_running(1234), False)


class PlayStateTests(unittest.TestCase):
    """B26: the .uetl-play-<pid>.json marker is written and read in one module."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cfg = os.path.join(self.tmp.name, "uetl.config.json")

    def test_write_then_read_back(self):
        from uetl import play_state

        path = play_state.write("mygame", game_pid=11, play_pid=22, mode="translating",
                                log="play.log", config_file=self.cfg)
        self.assertEqual(os.path.basename(path), ".uetl-play-22.json")
        self.assertEqual(path, play_state.marker_path(22, self.cfg))
        found = play_state.markers(self.cfg)
        self.assertEqual(
            [(m.slug, m.game_pid, m.play_pid, m.mode, m.log, m.path) for m in found],
            [("mygame", 11, 22, "translating", "play.log", path)],
        )

    def test_update_changes_only_the_given_fields(self):
        from uetl import play_state

        path = play_state.write("mygame", game_pid=11, play_pid=22, mode="collect only",
                                log="play.log", config_file=self.cfg)
        play_state.update(path, game_pid=99)
        marker = play_state.markers(self.cfg)[0]
        self.assertEqual((marker.slug, marker.game_pid, marker.play_pid, marker.mode, marker.log),
                         ("mygame", 99, 22, "collect only", "play.log"))

    def test_remove_is_quiet_when_the_file_is_gone(self):
        from uetl import play_state

        path = play_state.write("mygame", 11, 22, "translating", config_file=self.cfg)
        play_state.remove(path)
        play_state.remove(path)  # nothing to do, no error
        self.assertEqual(play_state.markers(self.cfg), [])

    def test_invalid_files_are_skipped_and_reported(self):
        from uetl import play_state

        folder = self.tmp.name
        with open(os.path.join(folder, ".uetl-play-1.json"), "w", encoding="utf-8") as fh:
            fh.write("{not json")
        with open(os.path.join(folder, ".uetl-play-2.json"), "w", encoding="utf-8") as fh:
            json.dump({"slug": "mygame", "game_pid": "7"}, fh)  # game_pid is not an int
        with open(os.path.join(folder, ".uetl-play-3.json"), "w", encoding="utf-8") as fh:
            json.dump(["not", "a", "dict"], fh)
        play_state.write("good", 5, 6, "translating", config_file=self.cfg)
        logs: list[str] = []
        found = play_state.markers(self.cfg, log=logs.append)
        self.assertEqual([m.slug for m in found], ["good"])
        self.assertEqual(len(logs), 3, logs)

    def test_a_marker_without_play_pid_takes_it_from_the_file_name(self):
        from uetl import play_state

        with open(os.path.join(self.tmp.name, ".uetl-play-4321.json"), "w", encoding="utf-8") as fh:
            json.dump({"slug": "mygame", "game_pid": 11}, fh)
        marker = play_state.markers(self.cfg)[0]
        self.assertEqual((marker.play_pid, marker.mode), (4321, "translating"))

    def test_active_deletes_the_marker_of_a_dead_play_process_only(self):
        from uetl import play_state

        dead = play_state.write("a", 11, 100, "translating", config_file=self.cfg)
        unknown = play_state.write("b", 12, 200, "translating", config_file=self.cfg)
        alive = play_state.write("c", 13, 300, "translating", config_file=self.cfg)
        states = {100: False, 200: None, 300: True}
        with mock.patch.object(play_state, "is_running", lambda pid: states[pid]):
            slugs = sorted(m.slug for m in play_state.active(self.cfg))
        # B26: "Windows would not tell" (access denied) is not "dead": that marker stays
        self.assertEqual(slugs, ["b", "c"])
        self.assertFalse(os.path.exists(dead))
        self.assertTrue(os.path.exists(unknown) and os.path.exists(alive))

    def test_a_marker_whose_game_is_gone_stays_while_play_is_alive(self):
        from uetl import play_state

        path = play_state.write("a", 11, 100, "translating", config_file=self.cfg)
        with mock.patch.object(play_state, "is_running", lambda pid: pid == 100):
            self.assertEqual([m.slug for m in play_state.active(self.cfg)], ["a"])
        self.assertTrue(os.path.exists(path))  # `play` removes it itself when it ends


if __name__ == "__main__":
    unittest.main()
