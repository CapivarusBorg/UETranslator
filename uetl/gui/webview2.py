"""The interface on a PC without the WebView2 Runtime, the Microsoft component that draws its window.

Windows 11 comes with WebView2 and nearly every Windows 10 has it. Without it pywebview falls back to the engine of
the old Internet Explorer, which cannot run the page: the window opened dead, with nothing to say why. So ``app.run``
asks :func:`installed` first and, without WebView2, :func:`run` opens a small window of Windows itself (WinForms, which
pywebview brings along) with two ways out: Microsoft's installer, which comes with the app, or the same interface in
the browser. Under Wine/Proton there is only the browser.

To see it on a PC that has WebView2, open the app with ``PYWEBVIEW_GUI=mshtml`` in the environment.
"""
from __future__ import annotations

import ctypes
import importlib.util
import json
import os
import re
import subprocess
import sys
import threading
import webbrowser

from .. import config, paths, single_instance
from ..languages import UI_LANGUAGES
from ..messages import Message, msg

INSTALLER = os.path.join(paths.bundle_dir(), "vendor", "MicrosoftEdgeWebview2Setup.exe")
I18N = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", "i18n.js")


# ---------------------------------------------------------------- is it there, and how to get it
def installed() -> bool:
    """Can WebView2 draw the window here?

    Microsoft's own loader answers, the one the window uses. The registry is not enough: it still says yes after
    a script that "cleans" Windows deletes the files.
    """
    if os.name != "nt":
        return True  # pywebview uses the engine of that system
    if os.environ.get("PYWEBVIEW_GUI", "").lower() == "mshtml":
        return False  # pywebview obeys it and would use the old engine
    spec = importlib.util.find_spec("webview")
    if spec is None:
        return True  # no pywebview at all: importing it gives the clear error
    loader = os.path.join(spec.submodule_search_locations[0],
                          "lib", "runtimes", "win-x64", "native", "WebView2Loader.dll")
    try:
        ask = ctypes.WinDLL(loader).GetAvailableCoreWebView2BrowserVersionString
    except OSError:
        return False
    ask.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_wchar_p)]
    ask.restype = ctypes.c_long
    version = ctypes.c_wchar_p()
    return ask(None, ctypes.byref(version)) == 0 and bool(version.value)


def can_install() -> bool:
    """Microsoft's installer is here, and so is a real Windows to run it on."""
    return os.path.isfile(INSTALLER) and not hasattr(ctypes.WinDLL("ntdll"), "wine_get_version")


def install() -> bool:
    """Run Microsoft's installer, which shows its own progress, until it ends. True when WebView2 is there."""
    if not installed():  # the player may have installed it by hand meanwhile
        try:
            subprocess.run([INSTALLER], check=False)
        except OSError:  # an antivirus or a policy of the PC refused it
            return False
    return installed()


# ---------------------------------------------------------------- the small window
def translated(message: Message, lang: str) -> str:
    """``message`` in the language of the interface, from the table the page uses (``web/i18n.js``)."""
    start = f'"msg.{message.code}": '
    with open(I18N, encoding="utf-8") as fh:
        row = next((line.strip() for line in fh if line.lstrip().startswith(start)), "")
    if not row or lang not in UI_LANGUAGES:
        return str(message)
    return json.loads(row[len(start):].rstrip(","))[UI_LANGUAGES.index(lang)].format(**message.params)


class SmallWindow:
    """A window with a heading, a text and buttons, drawn by Windows with the colours of the app.

    Its title and class are the ones of the real window, so ``single_instance`` finds it too. ``show``, ``close``
    and ``create_file_dialog`` can be called from any thread.
    """

    WIDTH = 460  # of the text, in pixels at 100% scale

    def __init__(self, title: str) -> None:
        self._title = title
        self._error: Exception | None = None

    def run(self, start) -> None:
        """Open the window, let ``start()`` fill it in, and return when it is closed."""
        import clr  # noqa: PLC0415 - pythonnet, only on Windows

        clr.AddReference("System.Drawing")
        clr.AddReference("System.Windows.Forms")
        from System.Threading import ApartmentState, Thread, ThreadStart  # noqa: PLC0415

        def loop() -> None:
            try:
                self._build()
                start()
                self._forms.Application.Run(self._form)
            except Exception as exc:  # noqa: BLE001 - raised again below, in the main thread
                self._error = exc

        thread = Thread(ThreadStart(loop))
        thread.SetApartmentState(ApartmentState.STA)  # the file dialogs ask for it
        thread.Start()
        while thread.IsAlive:
            thread.Join(500)  # a Join without a limit would ignore Ctrl+C
        if self._error is not None:
            raise self._error

    def _build(self) -> None:
        import System.Drawing as drawing  # noqa: PLC0415
        import System.Windows.Forms as forms  # noqa: PLC0415

        self._drawing, self._forms = drawing, forms
        ctypes.windll.user32.SetProcessDPIAware()
        forms.Application.EnableVisualStyles()
        form = self._form = forms.Form()
        scale = form.CreateGraphics().DpiX / 96
        form.Text = self._title
        form.Icon = drawing.Icon.ExtractAssociatedIcon(sys.executable)
        form.BackColor = drawing.ColorTranslator.FromHtml("#0e1015")
        form.ForeColor = drawing.ColorTranslator.FromHtml("#e7eaf0")
        form.Font = drawing.Font("Segoe UI", 10)
        form.FormBorderStyle = forms.FormBorderStyle.FixedSingle
        form.MaximizeBox = False
        form.StartPosition = forms.FormStartPosition.CenterScreen
        width = int(self.WIDTH * scale)
        rows = forms.FlowLayoutPanel()
        rows.FlowDirection = forms.FlowDirection.TopDown
        rows.WrapContents = False
        rows.Padding = forms.Padding(int(22 * scale))
        self._heading, self._body = forms.Label(), forms.Label()
        self._heading.Font = drawing.Font("Segoe UI Semibold", 15)
        for label in (self._heading, self._body):
            label.AutoSize = True
            label.MinimumSize = drawing.Size(width, 0)
            label.MaximumSize = drawing.Size(width, 0)
            label.Margin = forms.Padding(0, 0, 0, int(14 * scale))
            label.UseMnemonic = False
        self._buttons = forms.FlowLayoutPanel()
        self._buttons.MaximumSize = drawing.Size(width, 0)
        self._button_padding = forms.Padding(int(10 * scale), int(3 * scale), int(10 * scale), int(3 * scale))
        self._button_margin = forms.Padding(0, 0, int(10 * scale), int(4 * scale))
        for panel in (form, rows, self._buttons):
            panel.AutoSize = True
            panel.AutoSizeMode = forms.AutoSizeMode.GrowAndShrink
        for control in (self._heading, self._body, self._buttons):
            rows.Controls.Add(control)
        form.Controls.Add(rows)

    def _on_its_thread(self, action) -> None:
        """Whatever touches a control goes through here: from another thread even reading a text waits for the window,
        and pythonnet waits with Python's lock in hand, which the window needs to answer."""
        if self._form.InvokeRequired:
            from System import Action  # noqa: PLC0415

            self._form.Invoke(Action(action))
        else:
            action()

    def show(self, heading: str, body: str, *buttons) -> None:
        """Change what it says; ``buttons`` are ``(label, action)``, the main one first."""
        def change() -> None:
            forms, color = self._forms, self._drawing.ColorTranslator.FromHtml
            self._heading.Text, self._body.Text = heading, body
            self._buttons.Controls.Clear()
            for index, (label, action) in enumerate(buttons):
                button = forms.Button()
                button.Text = label
                button.AutoSize = True
                button.UseMnemonic = False
                button.Padding, button.Margin = self._button_padding, self._button_margin
                button.FlatStyle = forms.FlatStyle.Flat
                button.BackColor = color("#3f7cf7" if index == 0 else "#1d222c")
                button.FlatAppearance.BorderColor = color("#6ea8fe" if index == 0 else "#262c38")
                button.Click += lambda _sender, _event, action=action: action()
                self._buttons.Controls.Add(button)
                if index == 0:
                    self._form.AcceptButton = button
                    button.Select()

        self._on_its_thread(change)

    def close(self) -> None:
        self._on_its_thread(self._form.Close)

    def create_file_dialog(self, dialog_type, save_filename: str = "", file_types=()) -> str:
        """The same call as in a pywebview window, for the Browse and save buttons of the page in the browser."""
        import webview  # noqa: PLC0415

        folder = dialog_type == webview.FOLDER_DIALOG
        chosen: list[str] = []

        def ask() -> None:
            forms, form = self._forms, self._form
            if form.TopMost:
                return  # a second click on the page while the dialog of the first is open
            if folder:
                dialog = forms.FolderBrowserDialog()
            else:
                dialog = forms.SaveFileDialog() if dialog_type == webview.SAVE_DIALOG else forms.OpenFileDialog()
                dialog.FileName = save_filename
                dialog.Filter = "|".join(f"{text}|{re.sub(r'.*[(]|[)]$', '', text)}" for text in file_types)
                dialog.RestoreDirectory = True
            # the browser is in front: a dialog of a window that stays on top is seen over it
            form.WindowState = forms.FormWindowState.Normal
            form.TopMost = True
            form.Activate()
            try:
                if dialog.ShowDialog(form) == forms.DialogResult.OK:
                    chosen.append(str(dialog.SelectedPath if folder else dialog.FileName))
            finally:
                form.TopMost = False

        self._on_its_thread(ask)
        return chosen[0] if chosen else ""


# ---------------------------------------------------------------- what app.run calls
def run(api, make_server) -> bool:
    """The small window, until it is closed. True when WebView2 is there now: the app can open its real window.

    ``make_server`` is ``app.make_server`` (the page and the Api on 127.0.0.1, for the page of this run only).
    """
    lang = config.load(api.config_path)["ui_lang"]
    window = SmallWindow(single_instance.WINDOW_TITLE)
    ready: list[bool] = []

    def show(heading: Message, body: Message, *buttons) -> None:
        window.show(translated(heading, lang), translated(body, lang),
                    *((translated(label, lang), action) for label, action in buttons))

    def offer(why: Message) -> None:
        show(msg("webview2_missing"), why,
             (msg("webview2_install"), start_installer), (msg("webview2_browser"), use_browser))

    def start_installer() -> None:
        show(msg("webview2_installing"), msg("webview2_installing_wait"))
        threading.Thread(target=wait_installer, name="uetl-webview2", daemon=True).start()

    def wait_installer() -> None:
        if install():
            ready.append(True)
            window.close()
        else:
            offer(msg("webview2_not_installed"))

    def use_browser() -> None:
        server = make_server(api, 0)
        threading.Thread(target=server.serve_forever, name="uetl-browser", daemon=True).start()
        api._window = window  # its file dialogs answer the Browse and save buttons of the page
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        show(msg("browser_mode"), msg("browser_mode_how", url=url),
             (msg("browser_mode_open"), lambda: webbrowser.open(url)), (msg("browser_mode_quit"), window.close))
        webbrowser.open(url)

    window.run(lambda: offer(msg("webview2_missing_why")) if can_install() else use_browser())
    return bool(ready)
