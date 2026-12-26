"""The third-party packages uetl uses: the version lock (Q1) and the license notices of the .exe (Q6).

Both come from what is installed in the environment that builds and tests uetl (the ``.venv``):

* :func:`lock_text` writes ``requirements-lock.txt``, the exact versions ``build-exe.bat`` installs;
* :func:`notices_text` writes ``THIRD-PARTY-NOTICES.txt``, the name, version, license and license
  files of every package the .exe carries (and of Python itself).

Only the packages uetl asks for (:data:`RUNTIME`, :data:`DEV`) and what they need count: other
packages that happen to be installed in the environment stay out.

    .venv\\Scripts\\python.exe -m uetl.third_party lock requirements-lock.txt
    .venv\\Scripts\\python.exe -m uetl.third_party notices build\\THIRD-PARTY-NOTICES.txt
"""
from __future__ import annotations

import importlib.metadata as metadata
import os
import re
import sys

# What requirements*.txt name (the interface, Opus-MT and images): all of them go into the .exe.
RUNTIME = ("pywebview", "ctranslate2", "sentencepiece", "rapidocr", "onnxruntime",
           "opencv-python-headless", "pillow", "numpy")
# What the tests and the build need besides (requirements-dev.txt).
DEV = ("lupa", "pyinstaller")

LICENSE_FILE = re.compile(r"(^|/)(licen[cs]e|copying|notice)[^/]*$", re.I)


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _requires(dist: metadata.Distribution) -> list[str]:
    """The packages ``dist`` needs on this machine (extras and other platforms left out)."""
    names = []
    for text in dist.requires or []:
        try:
            from packaging.requirements import Requirement  # noqa: PLC0415 - build and test time only
        except ImportError:  # pragma: no cover - pip and pyinstaller bring packaging
            name, _, marker = text.partition(";")
            if "extra" in marker:
                continue
            names.append(re.split(r"[\s<>=!~\[(]", name.strip(), maxsplit=1)[0])
            continue
        req = Requirement(text)
        if req.marker is not None and not req.marker.evaluate({"extra": ""}):
            continue
        names.append(req.name)
    return names


def closure(roots, exclude=()) -> list[metadata.Distribution]:
    """The installed distributions of ``roots`` and of everything they need, by name.

    A name of ``exclude`` (a module the build leaves out, like ``sympy``) is not followed. A
    requirement that is not installed is skipped: the lock and the notices list what is there.
    """
    skip = {canonical(name) for name in exclude}
    found: dict[str, metadata.Distribution] = {}
    todo = [canonical(name) for name in roots]
    while todo:
        name = todo.pop()
        if name in found or name in skip:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue
        found[name] = dist
        todo.extend(canonical(req) for req in _requires(dist))
    return sorted(found.values(), key=lambda d: canonical(d.metadata["Name"]))


def lock_text(roots=RUNTIME + DEV) -> str:
    lines = [
        "# Exact versions uetl was built and tested with (Q1). build-exe.bat installs these.",
        f"# Python {sys.version_info.major}.{sys.version_info.minor} 64-bit. Made with:",
        "#   .venv\\Scripts\\python.exe -m uetl.third_party lock requirements-lock.txt",
        "# after the test suite (tests\\run_all.py) and UETranslator.exe selftest passed.",
        "# The versions with +uetl are the small wheels of vendor\\ (see vendor\\README.md).",
        "--find-links vendor",
    ]
    lines += [f"{d.metadata['Name']}=={d.version}" for d in closure(roots)]
    return "\n".join(lines) + "\n"


def _license_of(dist: metadata.Distribution) -> str:
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return expression
    text = (meta.get("License") or "").strip()
    if text and "\n" not in text and len(text) < 120:
        return text
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or [] if c.startswith("License ::")]
    return "; ".join(classifiers) or (text.splitlines()[0][:120] if text else "see the files below")


def notices_text(roots=RUNTIME, exclude=()) -> str:
    """The license notice of every package in the .exe, with its license files, and Python's."""
    parts = [
        "UETranslator.exe carries the following third-party software. Each one keeps its own license,",
        "reproduced below as its package ships it. The models UETranslator downloads (Opus-MT, OCR, Ollama",
        "models) are not part of the .exe; their licenses are in the License section of the project's README.md.",
        "",
    ]
    python_license = os.path.join(sys.base_prefix, "LICENSE.txt")
    parts.append(f"==== Python {sys.version.split()[0]} (PSF License)")
    if os.path.isfile(python_license):
        with open(python_license, encoding="utf-8", errors="replace") as fh:
            parts.append(fh.read().strip())
    parts.append("")
    parts.append("==== MicrosoftEdgeWebview2Setup.exe (Microsoft Edge WebView2 Runtime)")
    parts.append("Copyright Microsoft Corporation, as Microsoft distributes it. It only runs when the PC has no WebView2 and")
    parts.append("the player asks for it: https://developer.microsoft.com/microsoft-edge/webview2/")
    parts.append("")
    for dist in closure(roots, exclude):
        parts.append(f"==== {dist.metadata['Name']} {dist.version} ({_license_of(dist)})")
        home = dist.metadata.get("Home-page") or ""
        if home:
            parts.append(home)
        for file in sorted(dist.files or [], key=str):
            if ".dist-info" not in str(file) or not LICENSE_FILE.search(str(file).replace("\\", "/")):
                continue
            try:
                text = file.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            parts.append(f"---- {os.path.basename(str(file))}")
            parts.append(text.strip())
        parts.append("")
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    makers = {"lock": lock_text, "notices": notices_text}
    if len(argv) == 2 and argv[0] in makers:
        with open(argv[1], "w", encoding="utf-8", newline="\n") as fh:  # LF, as the repository keeps it
            fh.write(makers[argv[0]]())
        return 0
    print("usage: python -m uetl.third_party lock|notices <file>", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
