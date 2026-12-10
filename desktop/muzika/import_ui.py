"""The "Import from Spotify" dialog.

Paste the link Spotify's Share button copies (or drop it on the window, or
paste it into Search), or choose an Exportify CSV for a playlist longer than
the 100 songs Spotify shows other apps. Every song is looked up on YouTube
Music; what was found, found loosely and not found is shown before anything is
saved.
"""

from __future__ import annotations

from pathlib import Path

from gi.repository import Adw, Gio, GLib, Gtk

from . import importer, tasks
from .widgets import escape


class ImportDialog(Adw.Dialog):
    def __init__(self, ctx, text: str = ""):
        super().__init__()
        self.ctx = ctx
        self._source: dict | None = None
        self._results: list[dict] | None = None
        self._cancelled = False
        self.set_title("Import from Spotify")
        self.set_content_width(560)
        self.set_content_height(620)

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self._body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        for side in ("top", "bottom", "start", "end"):
            getattr(self._body, f"set_margin_{side}")(18)
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scrolled.set_child(self._body)
        view.set_content(scrolled)
        self.set_child(view)
        self.connect("closed", lambda *_: setattr(self, "_cancelled", True))

        source = Adw.PreferencesGroup()
        source.set_title("Playlist")
        source.set_description("In Spotify: ⋯ → Share → Copy link to playlist. "
                               "Spotify shows other apps the first 100 songs; for a "
                               "longer playlist export a CSV at exportify.net.")
        self._link = Adw.EntryRow(title="Spotify link")
        self._link.set_text(text)
        self._link.set_show_apply_button(True)
        self._link.connect("apply", lambda _r: self._read_link())
        source.add(self._link)
        csv_row = Adw.ActionRow(title="Or an Exportify CSV file")
        choose = Gtk.Button(label="Choose…", valign=Gtk.Align.CENTER)
        choose.connect("clicked", lambda _b: self._choose_csv())
        csv_row.add_suffix(choose)
        source.add(csv_row)
        self._body.append(source)

        self._status = Adw.Bin()
        self._body.append(self._status)
        if importer.parse_link(text):
            GLib.idle_add(lambda: (self._read_link(), False)[1])

    # ------------------------------------------------------------- reading

    def _busy(self, message: str, fraction: float | None = None) -> None:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        label = Gtk.Label(label=message, xalign=0.0, wrap=True)
        box.append(label)
        bar = Gtk.ProgressBar()
        if fraction is None:
            bar.pulse()
        else:
            bar.set_fraction(fraction)
        box.append(bar)
        self._status.set_child(box)

    def _error(self, message: str) -> None:
        label = Gtk.Label(label=message, xalign=0.0, wrap=True)
        label.add_css_class("error")
        self._status.set_child(label)

    def _read_link(self) -> None:
        text = self._link.get_text().strip()
        if not importer.parse_link(text):
            self._error("That is not a Spotify playlist or album link.")
            return
        self._busy("Reading the playlist from Spotify…")
        tasks.run_async(lambda: importer.from_link(text), self._got_source,
                        lambda exc: self._error(f"Could not read it: {exc}"))

    def _choose_csv(self) -> None:
        dialog = Gtk.FileDialog(title="Choose an Exportify CSV")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        csv_filter = Gtk.FileFilter(name="CSV files")
        csv_filter.add_pattern("*.csv")
        filters.append(csv_filter)
        dialog.set_filters(filters)

        def chosen(source, result):
            try:
                file = source.open_finish(result)
            except GLib.Error:
                return
            path = Path(file.get_path())
            name = path.stem.replace("_", " ")
            tasks.run_async(lambda: importer.from_csv(path.read_text(encoding="utf-8"), name),
                            self._got_source,
                            lambda exc: self._error(f"Could not read the file: {exc}"))

        dialog.open(self.ctx, None, chosen)

    def _got_source(self, source: dict) -> None:
        if not source["rows"]:
            self._error("The playlist is empty, or Spotify did not list its songs.")
            return
        self._source = source
        group = Adw.PreferencesGroup()
        count = len(source["rows"])
        group.set_title(f"{count} song{'s' if count != 1 else ''} to look up")
        if source.get("capped"):
            group.set_description("Spotify listed only the first 100. For every song, "
                                  "export the playlist as CSV at exportify.net and choose it above.")
        self._name = Adw.EntryRow(title="Save as playlist")
        self._name.set_text(source["name"])
        group.add(self._name)
        find = Gtk.Button(label="Find the songs")
        find.add_css_class("suggested-action")
        find.add_css_class("pill")
        find.set_halign(Gtk.Align.START)
        find.set_margin_top(12)
        find.connect("clicked", lambda _b: self._match())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(group)
        box.append(find)
        self._status.set_child(box)

    # ------------------------------------------------------------ matching

    def _match(self) -> None:
        rows = self._source["rows"]
        name = self._name.get_text().strip() or self._source["name"]
        self._busy(f"Looking up 0 of {len(rows)}…", 0.0)

        def progress(done: int, total: int) -> None:
            GLib.idle_add(lambda: (not self._cancelled and self._busy(
                f"Looking up {done} of {total}…", done / max(1, total)), False)[1])

        def work():
            results = []
            for row in rows:
                if self._cancelled:
                    break
                results.extend(importer.match_all(self.ctx.api, [row]))
                progress(len(results), len(rows))
            # Repeats across the whole list, not just within one row.
            seen: set = set()
            for result in results:
                key = importer.song_key(result["row"]["title"], result["row"]["artist"])
                if key in seen and result["quality"] != importer.MISSING:
                    result.update(track=None, quality=importer.DUPLICATE)
                seen.add(key)
            return results

        tasks.run_async(work, lambda results: self._show_results(name, results),
                        lambda exc: self._error(f"Lookup failed: {exc}"))

    def _show_results(self, name: str, results: list[dict]) -> None:
        if self._cancelled:
            return
        self._results = results
        by = {q: [r for r in results if r["quality"] == q]
              for q in (importer.EXACT, importer.LOOSE, importer.MISSING, importer.DUPLICATE)}
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        group = Adw.PreferencesGroup()
        group.set_title(f"{len(by[importer.EXACT]) + len(by[importer.LOOSE])} of {len(results)} found")
        group.set_description("Found means the artist matches and the length is within 25 s of "
                              "Spotify's. Loose means within a minute: possibly another recording.")
        for quality, label in ((importer.LOOSE, "Loose matches"),
                               (importer.MISSING, "Not found - left out"),
                               (importer.DUPLICATE, "Repeats - kept once")):
            items = by[quality]
            if not items:
                continue
            expander = Adw.ExpanderRow(title=f"{label}: {len(items)}")
            for result in items:
                row = result["row"]
                child = Adw.ActionRow(title=escape(row["title"]), subtitle=escape(row["artist"]))
                if result.get("track"):
                    child.set_subtitle(escape(f"{row['artist']} → {result['track'].get('title', '')}"))
                expander.add_row(child)
            group.add(expander)
        self._loose = Adw.SwitchRow(title="Include loose matches", active=True)
        group.add(self._loose)
        box.append(group)
        save = Gtk.Button(label=f"Create “{name}”")
        save.add_css_class("suggested-action")
        save.add_css_class("pill")
        save.set_halign(Gtk.Align.START)
        save.set_sensitive(bool(by[importer.EXACT] or by[importer.LOOSE]))
        save.connect("clicked", lambda _b: self._save(name))
        box.append(save)
        self._status.set_child(box)

    def _save(self, name: str) -> None:
        tracks = importer.tracks_of(self._results or [], self._loose.get_active())
        store = self.ctx.store
        existing = next((p for p in store.playlists()
                         if p["title"].strip().lower() == name.strip().lower()), None)
        playlist_id = existing["playlist_id"] if existing else store.create_playlist(name)
        added = store.add_many_to_playlist(playlist_id, tracks)
        self.ctx.refresh_library()
        self.ctx.toast(f"{added} songs saved to “{name}”" if existing is None
                       else f"{added} new songs added to “{name}”")
        self.close()
        self.ctx.open_local_playlist(playlist_id)
