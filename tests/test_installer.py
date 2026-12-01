"""Tests of the parts of the installer that touch game files (block 9, Q5).

``set_ini_value`` (UE4SS-settings.ini), ``pick_asset`` (which zip of the UE4SS release) and
``remove_mod_listing`` (mods.txt). No network: the release is a dict.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import installer  # noqa: E402


class IniTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="uetl_ini_")
        self.path = os.path.join(self.dir, "UE4SS-settings.ini")

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def write(self, data: bytes) -> None:
        with open(self.path, "wb") as fh:
            fh.write(data)

    def read(self) -> bytes:
        with open(self.path, "rb") as fh:
            return fh.read()

    def test_changes_the_key_in_its_section_only(self):
        self.write(b"[General]\nGraphicsAPI = dx11\n\n[Debug]\nGraphicsAPI = opengl\n")
        self.assertTrue(installer.set_ini_value(self.path, "Debug", "graphicsapi", "dx11"))
        self.assertEqual(self.read(), b"[General]\nGraphicsAPI = dx11\n\n[Debug]\ngraphicsapi = dx11\n")
        self.assertFalse(installer.set_ini_value(self.path, "Debug", "graphicsapi", "dx11"), "nothing to change")

    def test_missing_key_goes_into_its_section(self):
        self.write(b"[Debug]\nConsoleEnabled = 0\n\n[General]\nX = 1\n")
        self.assertTrue(installer.set_ini_value(self.path, "General", "UseCache", "1"))
        self.assertEqual(self.read(), b"[Debug]\nConsoleEnabled = 0\n\n[General]\nUseCache = 1\nX = 1\n")

    def test_missing_section_is_added_at_the_end(self):
        self.write(b"[General]\nX = 1\n")
        self.assertTrue(installer.set_ini_value(self.path, "Debug", "GuiConsoleEnabled", "0"))
        self.assertEqual(self.read(), b"[General]\nX = 1\n\n[Debug]\nGuiConsoleEnabled = 0\n")

    def test_a_key_written_twice_ends_with_the_new_value(self):
        # The last copy is the one a reader keeps: every copy in the section gets the value.
        self.write(b"[Debug]\nGuiConsoleEnabled = 1\nOther = 2\nGuiConsoleEnabled = 1\n")
        self.assertTrue(installer.set_ini_value(self.path, "Debug", "GuiConsoleEnabled", "0"))
        text = self.read().decode("utf-8")
        self.assertNotIn("GuiConsoleEnabled = 1", text)
        self.assertIn("Other = 2", text)

    def test_a_bom_does_not_hide_the_first_section(self):
        self.write(b"\xef\xbb\xbf[Debug]\nGuiConsoleEnabled = 1\n")
        self.assertTrue(installer.set_ini_value(self.path, "Debug", "GuiConsoleEnabled", "0"))
        data = self.read()
        self.assertEqual(data.count(b"[Debug]"), 1, data)
        self.assertEqual(data, b"\xef\xbb\xbf[Debug]\nGuiConsoleEnabled = 0\n", "the BOM is kept")

    def test_crlf_lines_stay_crlf(self):
        self.write(b"[General]\r\nX = 1\r\n[Debug]\r\nGuiConsoleEnabled = 1\r\n")
        self.assertTrue(installer.set_ini_value(self.path, "Debug", "GuiConsoleEnabled", "0"))
        self.assertEqual(self.read(), b"[General]\r\nX = 1\r\n[Debug]\r\nGuiConsoleEnabled = 0\r\n")
        self.assertTrue(installer.set_ini_value(self.path, "Extra", "A", "1"))
        self.assertNotIn(b"\n\n", self.read().replace(b"\r\n", b"#"), "added lines are CRLF too")


class AssetTests(unittest.TestCase):
    @staticmethod
    def asset(name: str, size=1000, url="https://example.invalid/x.zip") -> dict:
        return {"name": name, "size": size, "browser_download_url": url}

    def test_the_main_zip_is_chosen(self):
        release = {"assets": [self.asset("zDEV-UE4SS_v3.0.1.zip"), self.asset("UE4SS_v3.0.1.zip"),
                              self.asset("UE4SS_v3.0.1.pdb")]}
        self.assertEqual(installer.pick_asset(release)["name"], "UE4SS_v3.0.1.zip")

    def test_no_main_zip_names_what_there_is(self):
        with self.assertRaises(RuntimeError) as caught:
            installer.pick_asset({"assets": [self.asset("zDEV-UE4SS_v3.0.1.zip")]})
        self.assertIn("zDEV-UE4SS_v3.0.1.zip", str(caught.exception))

    def test_no_size_or_address_is_refused(self):
        for broken in (self.asset("UE4SS_v3.zip", size=None), self.asset("UE4SS_v3.zip", url="")):
            with self.assertRaises(RuntimeError):
                installer.pick_asset({"assets": [broken]})

    def test_no_assets_list_is_refused(self):
        for release in ({}, {"assets": None}, [], "x"):
            with self.assertRaises(RuntimeError):
                installer.pick_asset(release)


class ModsTxtTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="uetl_mods_")
        self.path = os.path.join(self.dir, "mods.txt")

    def tearDown(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_only_this_mod_leaves(self):
        with open(self.path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write("CheatManagerEnablerMod : 1\nuetl_translator : 1\n; uetl_translator note\nKeybinds : 1\n"
                     "UETL_Translator : 0\n")
        self.assertTrue(installer.remove_mod_listing(self.path))
        with open(self.path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertEqual(text, "CheatManagerEnablerMod : 1\n; uetl_translator note\nKeybinds : 1\n")
        self.assertFalse(installer.remove_mod_listing(self.path), "nothing left to remove")

    def test_missing_file_is_nothing(self):
        self.assertFalse(installer.remove_mod_listing(os.path.join(self.dir, "none.txt")))


if __name__ == "__main__":
    unittest.main()
