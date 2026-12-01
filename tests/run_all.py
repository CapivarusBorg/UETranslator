"""Run the whole suite, print the summary and exit with an error if any test fails.

Usage:
    .venv\\Scripts\\python.exe -X utf8 tests\\run_all.py
    .venv\\Scripts\\python.exe -X utf8 tests\\run_all.py test_gui test_bridge

With no names, runs every ``tests/test_*.py`` in alphabetical order. Each script prints
what it did (the output shows up right away); at the end comes one line per script with
the exit code and the time, and this program's exit code is 1 if any failed.

``tests/manual/`` is not included: those tests need a real server/model.
``test_ai_robust.py`` usually comes last because it is the slowest.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def suite(names: list[str]) -> list[str]:
    if names:
        paths = []
        for name in names:
            path = os.path.join(HERE, name if name.endswith(".py") else name + ".py")
            if not os.path.isfile(path):
                raise SystemExit(f"[error] test not found: {path}")
            paths.append(path)
        return paths
    return [
        os.path.join(HERE, name)
        for name in sorted(os.listdir(HERE))
        if name.startswith("test_") and name.endswith(".py")
    ]


def main(argv: list[str]) -> int:
    if argv and argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    paths = suite(argv)
    if not paths:
        print("[error] no test found in tests/")
        return 1
    results: list[tuple[str, int, float]] = []
    started_all = time.time()
    for path in paths:
        name = os.path.splitext(os.path.basename(path))[0]
        print(f"\n===== {name} " + "=" * max(0, 50 - len(name)), flush=True)
        started = time.time()
        code = subprocess.call([sys.executable, "-X", "utf8", "-W", "ignore", path], cwd=ROOT)
        results.append((name, code, time.time() - started))
    total = time.time() - started_all

    failed = [(name, code) for name, code, _seconds in results if code != 0]
    print("\n" + "=" * 64)
    for name, code, seconds in results:
        print(f"{'OK   ' if code == 0 else 'FAIL '} {name:<22} {seconds:6.1f}s" +
              ("" if code == 0 else f"  (code {code})"))
    print(f"{len(results) - len(failed)}/{len(results)} OK in {total:.1f}s")
    if failed:
        print("FAILED: " + ", ".join(name for name, _code in failed))
        return 1
    print("ALL TESTS PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
