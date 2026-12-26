"""Tests of the interface on a PC without WebView2 (``uetl/gui/webview2.py``).

Nothing is installed and nothing shows up on the screen: the loader, the installer and the window are fakes, and the
one test of the real small window draws it on a desktop of Windows that nobody sees.
"""
from __future__ import annotations

import ctypes
import os
import re
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.request
from ctypes import wintypes
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from uetl import messages, single_instance  # noqa: E402
from uetl.gui import app, webview2  # noqa: E402
from uetl.gui.api import Api  # noqa: E402
from uetl.languages import UI_LANGUAGES  # noqa: E402

HERE = os.name == "nt"


def loader(version: str | None, asked: list[str] | None = None):
    """A ``ctypes.WinDLL`` whose WebView2Loader.dll finds this version (None: there is no WebView2)."""
    def ask(_folder, answer) -> int:
        answer._obj.value = version
        return 0 if version else ctypes.c_long(0x80070002).value

    def load(path: str):
        if asked is not None:
            asked.append(path)
        return types.SimpleNamespace(GetAvailableCoreWebView2BrowserVersionString=ask)
    return load


@unittest.skipUnless(HERE, "WebView2 is Windows-only")
class FindAndInstallTests(unittest.TestCase):
    def installed(self, load, gui: str = "") -> bool:
        with mock.patch.object(webview2.ctypes, "WinDLL", load), mock.patch.dict(os.environ, {"PYWEBVIEW_GUI": gui}):
            return webview2.installed()

    def test_the_loader_of_microsoft_says_if_it_is_there(self):
        asked: list[str] = []
        self.assertTrue(self.installed(loader("159.0.4402.78", asked)))
        self.assertTrue(os.path.isfile(asked[0]), "pywebview still brings the loader there: " + asked[0])
        self.assertFalse(self.installed(loader(None)))

    def test_without_the_loader_there_is_no_window_either(self):
        self.assertFalse(self.installed(mock.Mock(side_effect=OSError("missing"))))

    def test_the_old_engine_asked_for_by_hand_shows_the_notice(self):
        self.assertFalse(self.installed(loader("159.0.4402.78"), gui="MSHTML"))
        self.assertTrue(self.installed(loader("159.0.4402.78"), gui="edgechromium"))

    def test_wine_has_only_the_browser(self):
        windows, wine = types.SimpleNamespace(), types.SimpleNamespace(wine_get_version=lambda: b"11.0")
        for ntdll, here, expected in ((windows, True, True), (wine, True, False), (windows, False, False)):
            with mock.patch.object(webview2.ctypes, "WinDLL", lambda _name, dll=ntdll: dll), \
                    mock.patch.object(webview2.os.path, "isfile", lambda _path, answer=here: answer):
                self.assertIs(webview2.can_install(), expected)

    def test_install_runs_the_installer_and_looks_again(self):
        for answers, expected, runs in (([False, True], True, 1), ([False, False], False, 1), ([True, True], True, 0)):
            with mock.patch.object(webview2, "installed", side_effect=answers), \
                    mock.patch.object(webview2.subprocess, "run") as run:
                self.assertIs(webview2.install(), expected)
            self.assertEqual(run.call_count, runs)
            if runs:
                self.assertEqual(run.call_args.args[0], [webview2.INSTALLER])

    def test_an_installer_that_cannot_run_is_a_plain_no(self):
        with mock.patch.object(webview2, "installed", return_value=False), \
                mock.patch.object(webview2.subprocess, "run", side_effect=PermissionError("blocked")):
            self.assertFalse(webview2.install())


class TextTests(unittest.TestCase):
    def test_every_language_gets_its_own_text(self):
        with open(webview2.I18N, encoding="utf-8") as fh:
            table = fh.read()
        self.assertEqual(tuple(re.findall(r'\{ code: "([\w-]+)"', table)), UI_LANGUAGES, "the order of the columns")
        text = messages.msg("browser_mode_how", url="http://127.0.0.1:5/")
        seen = {webview2.translated(text, lang) for lang in UI_LANGUAGES}
        self.assertEqual(len(seen), len(UI_LANGUAGES))
        self.assertTrue(all("http://127.0.0.1:5/" in item for item in seen), seen)
        self.assertIn(str(text), seen)
        self.assertIn("Fechar", webview2.translated(messages.msg("browser_mode_quit"), "pt-BR"))

    def test_an_unknown_language_is_english(self):
        self.assertEqual(webview2.translated(messages.msg("webview2_install"), "xx"), "Install WebView2")


class FakeWindow:
    """The small window without a window. ``clicks``: the buttons the player presses, by the code of their text
    (None: they wait for the installer); after the last one they close it with the X."""

    clicks: list = []

    def __init__(self, title: str) -> None:
        self.title, self.screens, self.clicks = title, [], list(type(self).clicks)
        self.changed, self.closed = threading.Event(), threading.Event()
        type(self).last = self

    def run(self, start) -> None:
        start()
        while self.clicks and not self.closed.is_set():
            click = self.clicks.pop(0)
            if click is None:
                if not self.changed.wait(10):
                    raise AssertionError("the installer ended and nothing changed")
                continue
            self.changed.clear()
            dict(self.screens[-1][2])[str(messages.msg(click))]()

    def show(self, heading: str, body: str, *buttons) -> None:
        self.screens.append((heading, body, buttons))
        if buttons:
            self.changed.set()

    def close(self) -> None:
        self.closed.set()
        self.changed.set()


class SmallWindowFlowTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.api = types.SimpleNamespace(config_path=os.path.join(self.folder.name, "uetl.config.json"), _window=None,
                                         dispatch=lambda name, args: {"ok": True, "name": name})
        with open(self.api.config_path, "w", encoding="utf-8") as fh:
            fh.write('{"ui_lang": "en"}')
        self.opened: list[str] = []
        self.servers: list = []

    def make_server(self, api, port: int):
        self.servers.append(app.make_server(api, port))
        self.addCleanup(self.servers[-1].server_close)
        self.addCleanup(self.servers[-1].shutdown)
        return self.servers[-1]

    def play(self, *clicks, installs=(), windows: bool = True):
        """The player clicks these buttons; the installer ends with these answers, one per run."""
        with mock.patch.object(webview2, "SmallWindow", type("Window", (FakeWindow,), {"clicks": list(clicks)})) as window, \
                mock.patch.object(webview2, "install", side_effect=list(installs)), \
                mock.patch.object(webview2, "can_install", return_value=windows), \
                mock.patch.object(webview2.webbrowser, "open", self.opened.append):
            answer = webview2.run(self.api, self.make_server)
        return answer, window.last

    def headings(self, window) -> list[str]:
        return [heading for heading, _body, _buttons in window.screens]

    def test_installed_means_open_the_real_window(self):
        answer, window = self.play("webview2_install", None, installs=[True])
        self.assertTrue(answer)
        self.assertTrue(window.closed.is_set())
        self.assertEqual(window.title, single_instance.WINDOW_TITLE, "so a second start brings it to the front")
        self.assertEqual(self.headings(window), ["WebView2 is missing on this PC", "Installing WebView2"])
        self.assertEqual((self.servers, self.opened), ([], []))

    def test_a_failed_install_says_so_and_can_be_tried_again(self):
        answer, window = self.play("webview2_install", None, "webview2_install", None, installs=[False, True])
        self.assertTrue(answer)
        self.assertEqual(window.screens[2][1], str(messages.msg("webview2_not_installed")))
        self.assertEqual(len(window.screens[2][2]), 2, "with both ways out")

    def test_closing_the_notice_opens_nothing(self):
        answer, _window = self.play()
        self.assertFalse(answer)
        self.assertEqual((self.servers, self.opened), ([], []))

    def test_the_browser_gets_the_same_interface(self):
        answer, window = self.play("webview2_browser", "browser_mode_open")
        self.assertFalse(answer, "nothing was installed: the app ends with the small window")
        url = f"http://127.0.0.1:{self.servers[0].server_address[1]}/"
        self.assertEqual(self.opened, [url, url], "opened, and opened again by the button")
        self.assertIn(url, window.screens[-1][1])
        with urllib.request.urlopen(url, timeout=10) as page:
            self.assertIn(self.servers[0].dev_token, page.read().decode("utf-8"))
        self.assertIs(self.api._window, window, "the Browse buttons of the page open its dialogs")

    def test_the_close_button_of_the_browser_mode_ends_it(self):
        _answer, window = self.play("webview2_browser", "browser_mode_quit")
        self.assertTrue(window.closed.is_set())

    def test_wine_goes_straight_to_the_browser(self):
        _answer, window = self.play(windows=False)
        self.assertEqual(self.headings(window), ["UETranslator is open in your browser"])
        self.assertEqual(len(self.opened), 1)


class AppRunTests(unittest.TestCase):
    def run_app(self, small_window) -> list[str]:
        """What ``app.run`` does, in order, on a PC without WebView2."""
        done: list[str] = []
        api = types.SimpleNamespace(_shutdown=lambda: done.append("shutdown"))
        with mock.patch.object(single_instance, "claim_ui", return_value=True), \
                mock.patch.object(single_instance, "release_ui", lambda: done.append("release")), \
                mock.patch.object(single_instance, "open_ui", lambda: done.append("open")), \
                mock.patch.object(app, "Api", return_value=api), \
                mock.patch.object(webview2, "installed", return_value=False), \
                mock.patch.object(webview2, "run", small_window), \
                mock.patch.dict(sys.modules, {"webview": None}):  # importing pywebview here is an error
            try:
                self.assertEqual(app.run(), 0)
            except RuntimeError as exc:
                done.append(str(exc))
        return done

    def test_the_app_starts_again_after_the_install(self):
        self.assertEqual(self.run_app(lambda api, server: True), ["shutdown", "release", "open"])

    def test_closing_the_small_window_ends_the_app(self):
        self.assertEqual(self.run_app(lambda api, server: False), ["shutdown"])
        self.assertEqual(self.run_app(mock.Mock(side_effect=RuntimeError("no .NET"))), ["shutdown", "no .NET"])


class FileDialogTests(unittest.TestCase):
    """The Browse and save buttons of the page, answered by the small window."""

    def setUp(self):
        self.dialogs: list = []
        self.answer = 1

        def dialog(kind: str):
            def make():
                self.dialogs.append(types.SimpleNamespace(kind=kind, FileName="", ShowDialog=self.shown))
                return self.dialogs[-1]
            return make

        self.window = webview2.SmallWindow("t")
        self.window._form = types.SimpleNamespace(InvokeRequired=False, TopMost=False, WindowState="minimized",
                                                  Activate=lambda: None)
        self.window._forms = types.SimpleNamespace(
            OpenFileDialog=dialog("open"), SaveFileDialog=dialog("save"), FolderBrowserDialog=dialog("folder"),
            DialogResult=types.SimpleNamespace(OK=1), FormWindowState=types.SimpleNamespace(Normal="normal"))
        self.api = Api(os.path.join(tempfile.gettempdir(), "uetl-no-such-folder", "uetl.config.json"))
        self.api._window = self.window
        self.during = lambda: None

    def shown(self, owner) -> int:
        self.assertTrue(owner.TopMost, "over the browser")
        self.assertEqual(owner.WindowState, "normal")
        self.during()
        self.dialogs[-1].FileName = self.dialogs[-1].SelectedPath = "D:\\Jogos\\Olá.exe"
        return self.answer

    def test_the_buttons_of_the_page_get_a_path(self):
        chosen = {"ok": True, "supported": True, "path": "D:\\Jogos\\Olá.exe"}
        self.assertEqual(self.api.pick_path("file"), chosen)
        self.assertEqual(self.api.pick_path("folder"), chosen)
        self.assertEqual(self.api.ask_save_path("textos.csv"), chosen)
        self.assertEqual([d.kind for d in self.dialogs], ["open", "folder", "save"])
        self.assertEqual(self.dialogs[0].Filter, "Executable (*.exe)|*.exe|All files (*.*)|*.*")
        self.assertEqual(self.dialogs[2].Filter, "CSV files (*.csv)|*.csv")
        self.assertFalse(self.window._form.TopMost, "only while the dialog is open")

    def test_a_closed_dialog_is_a_cancel(self):
        self.answer = 2
        self.assertEqual(self.api.pick_path("file"), {"ok": True, "cancelled": True})

    def test_a_second_click_does_not_open_a_second_dialog(self):
        second: list = []
        self.during = lambda: second.append(self.api.pick_path("folder"))
        self.assertEqual(self.api.pick_path("file")["path"], "D:\\Jogos\\Olá.exe")
        self.assertEqual(second, [{"ok": True, "cancelled": True}])
        self.assertEqual(len(self.dialogs), 1)


class Startup(ctypes.Structure):  # STARTUPINFOW, as far as the desktop
    _fields_ = [("size", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
                ("rest", ctypes.c_byte * 80)]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("ids", wintypes.DWORD * 2)]


def run_unseen(code: str) -> str:
    """What this Python code prints when its windows open on a desktop nobody sees (subprocess cannot ask for one)."""
    user32, kernel32 = ctypes.WinDLL("user32"), ctypes.WinDLL("kernel32")
    user32.CreateDesktopW.restype = wintypes.HANDLE
    user32.CloseDesktop.argtypes = [wintypes.HANDLE]
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    desktop = user32.CreateDesktopW("uetl_tests", None, None, 0, 0x10000000, None)  # GENERIC_ALL
    startup = Startup(size=ctypes.sizeof(Startup), desktop="winsta0\\uetl_tests")
    info = ProcessInfo()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        out = os.path.join(folder, "out.txt")
        head = "import sys; sys.stdout = sys.stderr = open(sys.argv[2], 'w', encoding='utf-8', buffering=1)\n"
        line = subprocess.list2cmdline([sys.executable, "-X", "utf8", "-c", head + code, ROOT, out])
        try:
            if not kernel32.CreateProcessW(None, ctypes.create_unicode_buffer(line), None, None, False,
                                           subprocess.CREATE_NO_WINDOW, None, None,
                                           ctypes.byref(startup), ctypes.byref(info)):
                raise ctypes.WinError()
            if kernel32.WaitForSingleObject(info.process, 20_000):
                kernel32.TerminateProcess(info.process, 1)
            kernel32.CloseHandle(info.process)
            kernel32.CloseHandle(info.thread)
        finally:
            user32.CloseDesktop(desktop)
        with open(out, encoding="utf-8") as fh:
            return fh.read()


REAL_WINDOW = """
import threading
sys.path.insert(0, sys.argv[1])
from uetl.gui import webview2

window = webview2.SmallWindow("The title")

def player():
    window._on_its_thread(lambda: print(window._form.Text, "|", window._heading.Text, "|", window._body.Text, "|",
                                        [button.Text for button in window._buttons.Controls], "|", window._form.Visible))
    window._on_its_thread(lambda: window._buttons.Controls[1].PerformClick())
    window._on_its_thread(lambda: print(window._heading.Text, "|", window._buttons.Controls.Count))
    window.close()

def start():
    window.show("Olá & 你好", "one", ("A", lambda: None), ("B", lambda: window.show("pressed", "two")))
    window._form.Shown += lambda _sender, _event: threading.Thread(target=player, daemon=True).start()

window.run(start)
print("closed")
try:
    webview2.SmallWindow("t").run(lambda: 1 / 0)
except ZeroDivisionError:
    print("an error is not swallowed")
"""


@unittest.skipUnless(HERE, "WinForms is Windows-only")
class RealWindowTests(unittest.TestCase):
    def test_the_window_shows_the_texts_and_its_buttons_work(self):
        self.assertEqual(run_unseen(REAL_WINDOW).splitlines(), [
            "The title | Olá & 你好 | one | ['A', 'B'] | True", "pressed | 0", "closed", "an error is not swallowed"])


if __name__ == "__main__":
    unittest.main()
