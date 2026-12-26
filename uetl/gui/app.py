"""The pywebview window and the local server (the interface in the browser: ``--dev``, or no WebView2)."""
from __future__ import annotations

import hmac
import json
import os
import secrets
import threading
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from .api import Api

HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")
INDEX = os.path.join(WEB, "index.html")

# The --dev server writes a per-run token into index.html (<meta name="uetl-dev-token">) and app.js
# sends it back in this header; a POST without it, or from another origin, is refused. Keep both
# names in sync with API.call in web/app.js (a test reads them from there).
TOKEN_HEADER = "X-Uetl-Token"
TOKEN_META = "uetl-dev-token"
_MAX_DRAIN = 1 << 20  # a refused POST still gets its body read (up to this much) so the client sees the 403


def _handler(api: Api, token: str):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=WEB, **kw)

        def _send_json(self, status: int, result: dict) -> None:
            data = json.dumps(result, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _host_ok(self) -> bool:
            """AP24: the Host is this server's own address (a DNS-rebinding page sends its own name)."""
            port = self.server.server_address[1]
            return (self.headers.get("Host") or "") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def do_GET(self):  # noqa: N802
            if not self._host_ok():
                self.send_error(403, "forbidden: unexpected Host")
                return
            if self.path.split("?", 1)[0].split("#", 1)[0] not in ("/", "/index.html"):
                super().do_GET()
                return
            # the page itself carries the token: another site cannot read it, but could read a script or JSON
            with open(INDEX, "rb") as fh:
                page = fh.read().decode("utf-8")
            meta = f'<meta name="{TOKEN_META}" content="{token}">'
            page = page.replace("</head>", meta + "\n</head>", 1) if "</head>" in page else meta + page
            data = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _refusal(self) -> str:
            """Why this POST is not from our own page ('' when it is)."""
            # the expected origin comes from the socket, never from the Host header the request brings
            origin = self.headers.get("Origin")
            if origin is not None and origin != f"http://127.0.0.1:{self.server.server_address[1]}":
                return "forbidden: request from another origin"
            sent = (self.headers.get(TOKEN_HEADER) or "").encode("utf-8")
            if not hmac.compare_digest(sent, token.encode("utf-8")):
                return "forbidden: missing or wrong token, reload the page"
            return ""

        def do_POST(self):  # noqa: N802
            try:
                length = max(0, int(self.headers.get("Content-Length") or 0))
            except ValueError:
                length = 0
            if not self.path.startswith("/api/"):
                if length > 0:  # an unread body makes Windows drop the connection before the answer is read
                    self.rfile.read(min(length, _MAX_DRAIN))
                self.send_error(404)
                return
            refusal = self._refusal()
            if refusal:
                if length > 0:
                    self.rfile.read(min(length, _MAX_DRAIN))
                self._send_json(403, {"ok": False, "error": refusal})
                return
            name = self.path[len("/api/"):]
            try:
                payload = json.loads((self.rfile.read(length) or b"{}").decode("utf-8"))
            except (ValueError, TypeError):
                payload = {}
            if not isinstance(payload, dict):  # AP24: a list or a number has no "args"
                self._send_json(400, {"ok": False, "error": "invalid request: the body must be a JSON object"})
                return
            args = payload.get("args") or []
            self._send_json(200, api.dispatch(name, args))

        def log_message(self, *args):  # silent
            pass

    return Handler


def parse_port(argv: list[str], default: int = 8765) -> int:
    """The value of ``--port`` in ``argv`` (``default`` without one); ValueError when it is not 0..65535."""
    for index, arg in enumerate(argv):
        if arg == "--port":
            if index + 1 >= len(argv):
                raise ValueError("--port needs a number")
            value = argv[index + 1]
            try:
                port = int(value)
            except ValueError:
                raise ValueError(f"--port must be a number from 0 to 65535, not {value!r}") from None
            if not 0 <= port <= 65535:
                raise ValueError(f"--port must be a number from 0 to 65535, not {value!r}")
            return port
    return default


def make_server(api: Api, port: int = 8765) -> ThreadingHTTPServer:
    """The dev server, bound to 127.0.0.1 and not started yet; ``httpd.dev_token`` is this run's token."""
    token = secrets.token_urlsafe(32)
    httpd = ThreadingHTTPServer(("127.0.0.1", port), _handler(api, token))
    httpd.dev_token = token
    return httpd


def serve(api: Api, port: int = 8765, open_browser: bool = True) -> None:
    httpd = make_server(api, port)
    port = httpd.server_address[1]
    url = f"http://127.0.0.1:{port}/index.html"
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"[dev] interface at {url}")
    httpd.serve_forever()


def dropped_paths(event) -> list[str]:
    """Real paths of a pywebview drop event (Chromium does not expose them to JS)."""
    try:
        files = (event or {}).get("dataTransfer", {}).get("files") or []
    except AttributeError:
        return []
    paths = []
    for item in files:
        if isinstance(item, dict):
            path = item.get("pywebviewFullPath")
            if path:
                paths.append(str(path))
    return paths


def run(dev: bool = False, port: int = 8765, open_browser: bool = True) -> int:
    from .. import single_instance

    # Lets the "Play translated" shortcut know the UI is already open. A second window
    # would be a second Api (the locks are per process) and a second bridge on the same game:
    # bring the open one to the front and leave.
    if not single_instance.claim_ui():
        single_instance.focus_existing_window()
        print("[ui] uetl is already open")
        return 0
    api = Api()
    if dev:
        try:
            serve(api, port, open_browser=open_browser)
        finally:  # Ctrl+C in the console: the same cleanup as closing the window
            api._shutdown()
        return 0
    from . import webview2

    if not webview2.installed():  # nothing to draw the window with: a small one offers to install it or the browser
        try:
            ready = webview2.run(api, make_server)
        finally:
            api._shutdown()
        if ready:  # in a new process: pywebview sets WinForms up before the first window of a process
            single_instance.release_ui()
            single_instance.open_ui()
        return 0
    import webview
    from webview.dom import DOMEventHandler

    window = webview.create_window(
        single_instance.WINDOW_TITLE,
        INDEX,
        js_api=api,
        width=1200,
        height=820,
        min_size=(980, 640),
    )
    api._window = window

    def on_drop(event) -> None:
        """File dropped on the window: Chromium does not expose the path in the event, but
        pywebview fills in ``pywebviewFullPath`` when there is a 'drop' listener on the
        DOM. Without it, drag-and-drop would have no way to know the path."""
        paths = dropped_paths(event)
        if not paths:
            return
        try:
            window.evaluate_js(f"window.uetlDropPaths({json.dumps(paths)})")
        except Exception:  # noqa: BLE001 - the window may be closing
            pass

    def register_drop() -> None:
        try:
            window.dom.document.events.drop += DOMEventHandler(on_drop, prevent_default=True)
        except Exception:  # noqa: BLE001 - no DOM (another platform): the UI tells the user to use Browse
            pass

    window.events.loaded += register_drop
    # AP2: webview.start() returns on the main thread once the window is closed. The cleanup (stop the
    # jobs, end the Ollama this app started unless a game opened by the shortcut still uses it) runs
    # here and not on the window's "closed" event: pywebview fires that one on a daemon thread, which
    # the end of the process can cut off before the Ollama is ended.
    try:
        webview.start()
    finally:
        api._shutdown()
    return 0
