#!/usr/bin/env python
"""Entry point of uetl.

    python uetl-ui.py                 opens the GUI
    python uetl-ui.py --dev           local server + browser
    python uetl-ui.py play --game X   CLI mode (used by the "Play translated" shortcut)

When packaged as an .exe (no console), CLI mode writes its output to
``uetl-play.log`` next to the executable.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

CLI_COMMANDS = {
    "setup", "detect", "games", "use", "find", "install", "ue4ss", "mod",
    "bridge", "translate", "stats", "play", "selftest", "prune",
}


def main() -> int:
    from uetl import paths

    argv = sys.argv[1:]

    if argv and argv[0] in CLI_COMMANDS:
        if paths.is_frozen() or sys.stdout is None:
            log_path = os.path.join(paths.app_dir(), "uetl-play.log")
            from uetl.fileio import rotate_log

            rotate_log(log_path)  # C19: the log does not grow forever
            try:
                log = open(log_path, "a", encoding="utf-8", buffering=1)
                sys.stdout = log
                sys.stderr = log
                import datetime

                print(f"\n===== {datetime.datetime.now():%Y-%m-%d %H:%M:%S} =====")
            except OSError:
                pass
        from uetl.cli import main as cli_main

        return cli_main(argv)

    try:
        if sys.stdout is not None:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

    dev = "--dev" in argv
    from uetl.gui.app import parse_port, run

    try:
        port = parse_port(argv)
    except ValueError as exc:  # AP24: a clear line, not a traceback
        print(f"[error] {exc}", file=sys.stderr if sys.stderr is not None else sys.stdout)
        return 2

    return run(dev=dev, port=port, open_browser="--no-browser" not in argv)


if __name__ == "__main__":
    raise SystemExit(main())
