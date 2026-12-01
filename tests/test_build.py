"""Tests of what the build uses (block 9: Q1 and Q6).

``uetl/third_party.py`` (the pinned versions and the license notices) and the combination
``uetl-ui.spec`` × ``build-exe.bat`` × ``.gitignore`` (the name of the ``--onedir`` folder).
The build itself (PyInstaller) does not run here: it takes minutes. After a build, run
``UETranslator.exe selftest``.
"""
from __future__ import annotations

import importlib.metadata as metadata
import os
import re
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import third_party  # noqa: E402


def read(name: str) -> str:
    with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
        return fh.read()


class ThirdPartyTests(unittest.TestCase):
    def test_closure_follows_what_a_package_needs(self):
        names = {third_party.canonical(d.metadata["Name"]) for d in third_party.closure(["requests"])}
        self.assertTrue({"requests", "urllib3", "idna", "certifi", "charset-normalizer"} <= names, names)

    def test_extras_and_excluded_names_stay_out(self):
        names = {third_party.canonical(d.metadata["Name"]) for d in third_party.closure(["onnxruntime"])}
        self.assertIn("sympy", names, "onnxruntime needs sympy")
        without = {third_party.canonical(d.metadata["Name"])
                   for d in third_party.closure(["onnxruntime"], exclude=["sympy"])}
        self.assertNotIn("sympy", without)
        self.assertNotIn("mpmath", without, "what only sympy needed goes too")
        # requests has extras (socks, use-chardet-on-py3); none of them is followed
        self.assertNotIn("pysocks", {third_party.canonical(d.metadata["Name"]) for d in third_party.closure(["requests"])})

    def test_lock_lists_the_installed_versions_of_the_roots(self):
        text = third_party.lock_text()
        pins = dict(line.split("==") for line in text.splitlines() if line and not line.startswith("#"))
        for root in third_party.RUNTIME + third_party.DEV:
            dist = metadata.distribution(root)
            self.assertEqual(pins.get(dist.metadata["Name"]), dist.version, root)
        self.assertNotIn("transformers", {third_party.canonical(n) for n in pins},
                         "a package installed but not asked for stays out")

    def test_the_versioned_lock_is_this_environment(self):
        """requirements-lock.txt is what this .venv has: regenerate it after changing a package."""
        self.assertEqual(read("requirements-lock.txt"), third_party.lock_text(),
                         "run: .venv\\Scripts\\python.exe -m uetl.third_party lock requirements-lock.txt")

    def test_notices_carry_the_license_files_and_python(self):
        text = third_party.notices_text(roots=["requests"])
        self.assertIn("==== Python ", text)
        self.assertRegex(text, r"==== requests \S+ \(Apache")
        self.assertIn("---- LICENSE", text)
        self.assertIn("Apache License", text)

    def test_requirements_name_every_runtime_root(self):
        declared = set()
        for name in ("requirements.txt", "requirements-opus.txt", "requirements-images.txt", "requirements-dev.txt"):
            for line in read(name).splitlines():
                line = line.split("#", 1)[0].strip()
                if line:
                    declared.add(third_party.canonical(re.split(r"[<>=!~\[ ]", line, maxsplit=1)[0]))
        wanted = {third_party.canonical(n) for n in third_party.RUNTIME + third_party.DEV}
        self.assertEqual(declared, wanted, "third_party.RUNTIME/DEV and the requirements*.txt agree")


class BuildFilesTests(unittest.TestCase):
    def test_onedir_folder_has_one_name(self):
        spec = read("uetl-ui.spec")
        found = re.search(r"^CONTENTS = '([^']+)'", spec, re.M)
        self.assertIsNotNone(found)
        name = found.group(1)
        exe = re.search(r"^NAME = '([^']+)'", spec, re.M)
        self.assertIsNotNone(exe)
        exe = exe.group(1)
        self.assertEqual(exe, "UETranslator", "the .exe is UETranslator.exe")
        self.assertIn("contents_directory=CONTENTS", spec)
        self.assertIn("COLLECT(", spec, "onedir (Q6)")
        self.assertEqual(spec.count("name=NAME,"), 2, "the .exe and its dist\\ folder (EXE and COLLECT)")
        bat = read("build-exe.bat")
        self.assertIn(f'"dist\\{exe}\\{name}" "release\\{name}"', bat,
                      "build-exe.bat copies that folder to release\\")
        self.assertIn(f'"dist\\{exe}\\{exe}.exe" "release\\{exe}.exe"', bat, "and the .exe next to it")
        self.assertIn("release/", read(".gitignore").splitlines(), "and git ignores release\\")

    def test_spec_options(self):
        spec = read("uetl-ui.spec")
        self.assertNotRegex(spec, r"upx=True")
        self.assertIn("'tkinter'", spec)
        self.assertIn("version=version_info", spec)
        self.assertIn("third_party.notices_text(exclude=excludes)", spec)

    def test_build_installs_the_lock(self):
        self.assertIn("-r requirements-lock.txt", read("build-exe.bat"))

    def test_bat_files_are_crlf(self):
        for name in ("build-exe.bat",):
            with open(os.path.join(ROOT, name), "rb") as fh:
                data = fh.read()
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), f"{name}: cmd.exe needs CRLF")


if __name__ == "__main__":
    unittest.main()
