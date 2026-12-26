"""Tests of what the build uses (block 9: Q1 and Q6).

``uetl/third_party.py`` (the pinned versions and the license notices) and the combination
``uetl-ui.spec`` × ``build-exe.bat`` × ``.gitignore`` (the name of the ``--onedir`` folder).
The build itself (PyInstaller) does not run here: it takes minutes. After a build, run
``UETranslator.exe selftest``.
"""
from __future__ import annotations

import glob
import importlib.metadata as metadata
import os
import re
import sys
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import paths, third_party  # noqa: E402


def pins(text: str) -> dict[str, str]:
    """Name -> version of a requirements-lock.txt."""
    return dict(line.split("==") for line in text.splitlines() if line and not line.startswith(("#", "--")))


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
        pinned = pins(text)
        for root in third_party.RUNTIME + third_party.DEV:
            dist = metadata.distribution(root)
            self.assertEqual(pinned.get(dist.metadata["Name"]), dist.version, root)
        self.assertNotIn("transformers", {third_party.canonical(n) for n in pinned},
                         "a package installed but not asked for stays out")

    def test_the_versioned_lock_is_this_environment(self):
        """requirements-lock.txt is what this .venv has: regenerate it after changing a package."""
        self.assertEqual(read("requirements-lock.txt"), third_party.lock_text(),
                         "run: .venv\\Scripts\\python.exe -m uetl.third_party lock requirements-lock.txt")

    def test_small_wheels_are_in_the_project(self):
        """pip finds the +uetl versions only in vendor\\: each one the lock asks for is there, and no other."""
        text = read("requirements-lock.txt")
        self.assertIn("--find-links vendor", text.splitlines())
        wanted = {f"{third_party.canonical(name)} {version}" for name, version in pins(text).items() if "+uetl" in version}
        self.assertEqual({name.split()[0] for name in wanted}, {"numpy", "opencv-python-headless", "ctranslate2"})
        wheels = {" ".join((third_party.canonical(name.split("-")[0]), name.split("-")[1]))
                  for name in os.listdir(os.path.join(ROOT, "vendor")) if name.endswith(".whl")}
        self.assertEqual(wheels, wanted)

    def test_small_wheels_do_not_name_the_pc_that_built_them(self):
        """A compiler writes the path of each source into its messages, and C:\\Users has the name of the person."""
        for wheel in glob.glob(os.path.join(ROOT, "vendor", "*.whl")):
            with zipfile.ZipFile(wheel) as files:
                for name in files.namelist():
                    data = files.read(name).replace(b"\0", b"")  # without them UTF-16 reads like the rest
                    people = set(re.findall(rb"(?i)[a-z]:[\\/]+users[\\/]+([^\\/\s]+)", data))
                    self.assertLessEqual(people, {b"david", b"username"}, f"{name} of {wheel}")  # from their authors
                    self.assertNotIn(ROOT.encode(), data, f"{name} of {wheel}")

    def test_notices_carry_the_license_files_and_python(self):
        text = third_party.notices_text(roots=["requests"])
        self.assertIn("==== Python ", text)
        self.assertRegex(text, r"==== requests \S+ \(Apache")
        self.assertIn("---- LICENSE", text)
        self.assertIn("Apache License", text)
        self.assertIn("==== MicrosoftEdgeWebview2Setup.exe", text)
        self.assertIn("---- LICENSE-oneDNN.txt", third_party.notices_text(roots=["ctranslate2"]),
                      "the engine inside the small ctranslate2")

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

    def test_the_webview2_installer_goes_along(self):
        """The .exe looks for it where the build puts it."""
        from uetl.gui import webview2

        path = os.path.relpath(webview2.INSTALLER, paths.bundle_dir())
        folder, name = os.path.split(path)
        self.assertIn(f"('{folder}/{name}', '{folder}')", read("uetl-ui.spec"))
        with open(os.path.join(ROOT, path), "rb") as fh:
            self.assertEqual(fh.read(2), b"MZ")

    def test_build_installs_the_lock(self):
        bat = read("build-exe.bat")
        self.assertIn("-r requirements-lock.txt", bat)
        self.assertIn("py -3.10 -m venv", bat, "the Python the wheels of vendor\\ are for")

    def test_bat_files_are_crlf(self):
        for name in ("build-exe.bat",):
            with open(os.path.join(ROOT, name), "rb") as fh:
                data = fh.read()
            self.assertEqual(data.count(b"\n"), data.count(b"\r\n"), f"{name}: cmd.exe needs CRLF")


if __name__ == "__main__":
    unittest.main()
