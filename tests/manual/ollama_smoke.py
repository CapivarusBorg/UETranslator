"""Smoke test against the real Ollama server of ``uetl.config.json``.

Not part of the suite: it needs a server and the model already downloaded. Run it by
hand when a model starts answering badly (it prints the raw answer before the parsed
one):

    .venv\\Scripts\\python.exe -X utf8 tests\\manual\\ollama_smoke.py

Without a server it says so and exits 0 (a skip, not a failure).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from uetl.ai import Translator, normalize_url  # noqa: E402


def main() -> int:
    config_path = os.path.join(ROOT, "uetl.config.json")
    if not os.path.isfile(config_path):
        print("[skip] no uetl.config.json to read the server and the model from")
        return 0
    with open(config_path, encoding="utf-8") as fh:
        api = (json.load(fh).get("api") or {})
    url = normalize_url(api.get("url") or "")
    model = (api.get("model") or "").strip()
    origin = url.split("/api/")[0]
    try:
        with urllib.request.urlopen(origin + "/api/tags", timeout=3) as resp:
            resp.read()
    except Exception as exc:  # noqa: BLE001 - no server is a skip, not a failure
        print(f"[skip] no server answering at {origin}: {exc}")
        return 0
    if not model:
        print("[skip] uetl.config.json has no model set")
        return 0

    print(f"[i] server {origin} | model {model}")
    tr = Translator(url=url, model=model, log=print)
    items = [
        {"id": "a1", "source": "設定", "max_chars": 2},
        {"id": "a2", "source": "ゲームを開始する", "max_chars": 38},
        {"id": "a3", "source": "音量", "max_chars": 14},
    ]
    payload = [{"id": it["id"], "ja": it["source"], **({"max": it["max_chars"]} if it["max_chars"] else {})}
               for it in items]
    prompt = "Translate these lines:\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    print("=== raw response ===")
    print(tr._complete(prompt))
    print("=== parsed ===")
    print(tr.translate_batch(items))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
