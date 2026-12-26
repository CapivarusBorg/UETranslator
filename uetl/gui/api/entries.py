"""The texts table: read, edit, export and import CSV, and the file dialogs."""
from __future__ import annotations

import csv
import io
import os
import shutil
import time
from ... import bridge as bridge_mod, config
from ...messages import msg
from ...store import STATUS_FAILED, STATUS_TRANSLATED, Store, order_key
from .core import api_method


class EntriesMixin:

    def _native_dialog(self, kind: str, **options) -> dict:
        """One native dialog (``open``, ``folder`` or ``save``); what pick_path and ask_save_path answer.

        {"ok": True, "supported": True, "path": ...} when the player chose something,
        {"ok": True, "cancelled": True} when they closed the dialog, and
        {"ok": True, "supported": False, "path": ""} when there is no window (``--dev`` in a browser).
        The window is pywebview's or, without WebView2, the small one of ``gui/webview2.py``.
        """
        window = getattr(self, "_window", None)
        if window is None:
            return {"ok": True, "supported": False, "path": ""}
        try:
            import webview  # noqa: PLC0415 - optional at import time

            dialog = {
                "open": webview.OPEN_DIALOG,
                "folder": webview.FOLDER_DIALOG,
                "save": webview.SAVE_DIALOG,
            }[kind]
            chosen = window.create_file_dialog(dialog, **options)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "supported": True, "path": "", "error": str(exc) or type(exc).__name__}
        path = chosen if isinstance(chosen, str) else (chosen[0] if chosen else "")
        if not path:
            return {"ok": True, "cancelled": True}
        return {"ok": True, "supported": True, "path": str(path)}

    @api_method
    def pick_path(self, kind: str = "file") -> dict:
        """Native dialog for the game folder or executable (needs the app window; --dev has none)."""
        if kind == "folder":
            return self._native_dialog("folder")
        return self._native_dialog("open", file_types=("Executable (*.exe)", "All files (*.*)"))

    # ------------------------------------------------------- translations
    @api_method
    def entries(self, slug: str | None = None, filter_: str = "all", query: str = "",
                offset: int = 0, limit: int = 200, after: list | None = None) -> dict:
        """One page of the Texts table.

        W5: ``after`` is the ``cursor`` of the previous page (the arrival order of its last row,
        :func:`store.order_key`): the page starts right after that row whatever happened to the rows
        before it (saving rows of the "Waiting" filter takes them out of it, and an ``offset`` then
        skipped as many rows). Without ``after``, ``offset`` works as before.
        """
        store = self._load_store(slug)
        rows = store._sorted()
        if filter_ == "pending":
            rows = [e for e in rows if not e.done and e.status != STATUS_FAILED]
        elif filter_ == "translated":
            rows = [e for e in rows if e.done]
        elif filter_ == "failed":
            rows = [e for e in rows if e.status == STATUS_FAILED]
        if query:
            q = query.lower()
            rows = [e for e in rows if q in e.source.lower() or q in (e.target or "").lower()]
        total = len(rows)
        limit = max(1, int(limit or 200))
        if after:
            mark = (str(after[0]), int(after[1]), str(after[2]))
            later = [e for e in rows if order_key(e) > mark]
            page, more = later[:limit], len(later) > limit
        else:
            start = max(0, int(offset or 0))
            page, more = rows[start: start + limit], total > start + limit
        return {
            "ok": True,
            "total": total,
            "rows": [
                {"id": e.id, "source": e.source, "target": e.target, "status": e.status}
                for e in page
            ],
            "cursor": list(order_key(page[-1])) if page else (list(after) if after else None),
            "more": more,
        }

    @api_method
    def retry_failed(self, slug: str | None = None) -> dict:
        """Put every text marked "failed" back in the queue (the "Try again" button)."""
        with Store.edit(self._store_path(slug)) as store:
            count = store.retry_failed()
        return {"ok": True, "count": count}

    @api_method
    def prune_preview(self, slug: str | None = None) -> dict:
        """T1.3: the pieces of typing animations in the store, each with the text it became.

        Nothing is changed: the Tools tab shows this list and the player decides.
        """
        from ... import prune  # noqa: PLC0415

        store = self._load_store(slug)
        by_source = {}
        for entry in store.entries.values():
            by_source.setdefault(entry.source, entry.id)
        pieces = [{"id": by_source[piece], "source": piece, "final": final}
                  for piece, final in prune.typing_pieces(store.entries.values())]
        return {"ok": True, "count": len(pieces), "total": len(store.entries), "pieces": pieces}

    @api_method
    def prune_apply(self, slug: str | None, ids: list | None) -> dict:
        """T1.3: remove the pieces the player saw (``ids`` from ``prune_preview``), with a copy first.

        Only an id that is still a piece now is removed: a text that arrived after the list was
        shown, or one that stopped being a piece (the bridge added a longer text), stays.
        """
        from ... import prune  # noqa: PLC0415

        wanted = {str(i) for i in (ids or [])}
        if not wanted:
            return {"ok": True, "removed": 0, "backup": "", "cache_exported": False}
        store_path = self._store_path(slug)
        mod_dir = self._mod_dir(slug)  # resolved before the edit: a failure inside it would drop the removal
        backup = ""
        exported = False
        cache_error: OSError | None = None
        with Store.edit(store_path) as store:
            pieces = {piece for piece, _final in prune.typing_pieces(store.entries.values())}
            doomed = [e.id for e in store.entries.values() if e.id in wanted and e.source in pieces]
            if not doomed:
                return {"ok": True, "removed": 0, "backup": "", "cache_exported": False}
            # under the lock: the copy is the file as it is right before the removal
            backup = f"{store_path}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
            shutil.copy2(store_path, backup)
            removed = store.remove(doomed)
            try:
                exported = bool(bridge_mod.export_cache(store, mod_dir))
            except OSError as exc:
                cache_error = exc  # the removal is kept; cache.lua is written on the next export
        self._log(msg("log_entries_pruned", count=removed, backup=os.path.basename(backup)))
        if cache_error is not None:
            self._log(msg("log_cache_not_written", error=cache_error))
        return {"ok": True, "removed": removed, "backup": backup, "cache_exported": exported}

    @api_method
    def export_translations(self, slug: str | None = None, path: str | None = None) -> dict:
        """Build the CSV. With ``path`` the file is written there (native save dialog)."""
        real_slug, _game = self._game(slug)
        store = self._load_store(real_slug)
        output = io.StringIO(newline="")
        writer = csv.writer(output, lineterminator="\r\n")
        writer.writerow(("id", "original", "translation"))
        for entry in store._sorted():
            writer.writerow((entry.id, entry.source, entry.target))
        content = output.getvalue()
        filename = f"uetl-translations-{config.slugify(real_slug)}.csv"
        result = {
            "ok": True,
            "filename": filename,
            "content": content,
            "count": len(store.entries),
        }
        if path:
            if not path.lower().endswith(".csv"):
                path += ".csv"
            directory = os.path.dirname(path)
            if directory:
                os.makedirs(directory, exist_ok=True)
            # utf-8-sig so Excel opens the accents and CJK text correctly
            with open(path, "w", encoding="utf-8-sig", newline="") as stream:
                stream.write(content)
            result["path"] = path
            self._log(msg("log_csv_exported", path=path, count=result['count']))
        return result

    @api_method
    def ask_save_path(self, filename: str = "uetl-translations.csv") -> dict:
        """Native 'save as' dialog; answers {"ok": True, "cancelled": True} when the player cancels."""
        return self._native_dialog("save", save_filename=filename, file_types=("CSV files (*.csv)",))

    @api_method
    def import_translations(self, slug: str | None, content: str) -> dict:
        if not isinstance(content, str):
            return {"ok": False, "error": "CSV content must be text"}
        real_slug, _game = self._game(slug)
        if not real_slug:
            return {"ok": False, "error": msg("csv_no_profile")}

        reader = csv.DictReader(io.StringIO(content.lstrip("\ufeff"), newline=""))
        columns = {}
        for header in reader.fieldnames or []:
            if header is None:
                continue
            name = header.strip().casefold()
            if name in columns:
                return {"ok": False, "error": f"duplicate CSV column: {name}"}
            columns[name] = header
        required = ("id", "original", "translation")
        missing = [name for name in required if name not in columns]
        if missing:
            return {
                "ok": False,
                "error": msg("csv_columns"),
            }

        stats = {
            "rows": 0,
            "updated": 0,
            "unchanged": 0,
            "empty": 0,
            "unknown": 0,
            "source_mismatch": 0,
            "duplicates": 0,
            "invalid": 0,
        }
        rows = list(reader)
        store_path = self._store_path(real_slug)
        mod_dir = self._mod_dir(real_slug)  # resolved before the edit: a failure inside it would drop the import
        cache_exported = False
        cache_error: OSError | None = None
        with Store.edit(store_path) as store:
            self._merge_csv_rows(store, rows, columns, stats)
            if stats["updated"]:
                try:
                    # 0 when the mod folder is not there: the rows are saved, cache.lua is not written
                    cache_exported = bool(bridge_mod.export_cache(store, mod_dir))
                except OSError as exc:
                    # AP5: caught here, like update_entry: an exception leaving the block would drop
                    # the whole import because the game holds cache.lua
                    cache_error = exc
        if stats["updated"]:
            self._log(msg("log_csv_imported", count=stats['updated'], game=real_slug))
        if cache_error is not None:
            self._log(msg("log_cache_not_written", error=cache_error))

        stats["skipped"] = (
            stats["unknown"] + stats["source_mismatch"] + stats["duplicates"] + stats["invalid"]
        )
        return {"ok": True, **stats, "cache_exported": cache_exported}

    @staticmethod
    def _merge_csv_rows(store: Store, rows: list, columns: dict, stats: dict) -> None:
        """Apply validated CSV rows to ``store`` and count what happened in ``stats``."""
        seen_ids = set()
        for row in rows:
            stats["rows"] += 1
            entry_id = (row.get(columns["id"]) or "").strip().casefold()
            if entry_id.isdecimal() and len(entry_id) < 12:
                entry_id = entry_id.zfill(12)
            if len(entry_id) != 12 or any(char not in "0123456789abcdef" for char in entry_id):
                stats["invalid"] += 1
                continue
            if entry_id in seen_ids:
                stats["duplicates"] += 1
                continue
            seen_ids.add(entry_id)
            entry = store.entries.get(entry_id)
            if entry is None:
                stats["unknown"] += 1
                continue
            original = row.get(columns["original"]) or ""
            if original != entry.source:
                stats["source_mismatch"] += 1
                continue
            translation = row.get(columns["translation"]) or ""
            if not translation.strip():
                stats["empty"] += 1
                continue
            if translation == entry.target and entry.status == STATUS_TRANSLATED:
                stats["unchanged"] += 1
                continue
            store.set_translation(entry_id, translation, status=STATUS_TRANSLATED)
            stats["updated"] += 1

    @api_method
    def update_entry(self, slug: str | None, entry_id: str, target: str) -> dict:
        store_path = self._store_path(slug)
        mod_dir = self._mod_dir(slug)  # resolved before the edit: a failure inside it would drop the edit
        exported = False
        cache_error: OSError | None = None
        with Store.edit(store_path) as store:
            if entry_id not in store.entries:
                return {"ok": False, "error": msg("entry_not_found")}
            before = store.translations()
            store.set_translation(entry_id, target, status=STATUS_TRANSLATED if target else "new")
            if store.translations() != before:
                try:
                    # under the store lock and from the copy being saved; 0 = no mod folder, nothing written
                    exported = bool(bridge_mod.export_cache(store, mod_dir))
                except OSError as exc:
                    # Caught here: an exception leaving the block would drop the edit the player just made.
                    cache_error = exc
        if cache_error is not None:
            self._log(msg("log_cache_not_written", error=cache_error))
        return {"ok": True, "cache_exported": exported}
