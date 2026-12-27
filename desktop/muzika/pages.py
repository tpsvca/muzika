"""Browse pages: Home, Explore, Moods, Search and the detail view."""

from __future__ import annotations

from gi.repository import Adw, GLib, GObject, Gtk

from . import api as api_mod
from . import sources as source_mod
from . import splits as splits_mod, tasks
from .widgets import (LoadingView, Shelf, SongRow, Thumb, Tile, error_view,
                      escape, format_duration)

SEARCH_FILTERS = [
    ("All", None),
    ("Songs", "songs"),
    ("Playlists", "playlists"),
    ("Albums", "albums"),
    ("Artists", "artists"),
    ("Videos", "videos"),
]


class BasePage(Adw.NavigationPage):
    """A page that swaps between loading, error and content states."""

    def __init__(self, ctx, title: str):
        super().__init__()
        self.ctx = ctx
        self.set_title(title)
        self._toolbar = Adw.ToolbarView()
        self._header = Adw.HeaderBar()
        ctx.add_sidebar_button(self._header)
        self._toolbar.add_top_bar(self._header)
        self._slot = Adw.Bin()
        self._slot.set_vexpand(True)
        self._toolbar.set_content(self._slot)
        self.set_child(self._toolbar)
        self._hooks: list[tuple[GObject.Object, int]] = []

    # A handler that refers to the page, connected to one of its own widgets
    # or to the player, is a reference cycle through GTK's C side. Python's
    # collector cannot see it, so a closed page and every row and cover on it
    # stayed in memory for good: 1.6 GB after 37 hours (measured 2026-12-16).
    # Pages that come and go connect through hook(); the window calls
    # release() when they leave the navigation stack, and redrawn content
    # drops the old widgets' handlers.

    def hook(self, obj: GObject.Object, signal: str, handler, *args) -> int:
        handler_id = obj.connect(signal, handler, *args)
        self._hooks.append((obj, handler_id))
        return handler_id

    def _unhook(self, drop) -> None:
        kept = []
        for obj, handler_id in self._hooks:
            if not drop(obj):
                kept.append((obj, handler_id))
            elif GObject.signal_handler_is_connected(obj, handler_id):
                obj.disconnect(handler_id)
        self._hooks = kept

    def release(self) -> None:
        """The page has left the navigation stack for good."""
        self._unhook(lambda _obj: True)

    def _replace_slot(self, widget: Gtk.Widget) -> None:
        def replaced(obj) -> bool:
            return (isinstance(obj, Gtk.Widget) and obj.is_ancestor(self._slot)
                    and obj is not widget and not obj.is_ancestor(widget))
        self._unhook(replaced)
        self._slot.set_child(widget)

    def show_loading(self, message: str = "Loading…") -> None:
        self._replace_slot(LoadingView(message))

    def show_error(self, message: str, retry=None) -> None:
        self._replace_slot(error_view(message, retry))

    def show_content(self, widget: Gtk.Widget) -> None:
        self._replace_slot(widget)

    @staticmethod
    def scrolled(child: Gtk.Widget, clamp: bool = True, maximum: int = 1100) -> Gtk.ScrolledWindow:
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        if clamp:
            clamped = Adw.Clamp()
            clamped.set_maximum_size(maximum)
            clamped.set_tightening_threshold(700)
            clamped.set_child(child)
            scroller.set_child(clamped)
        else:
            scroller.set_child(child)
        return scroller


class ShelvesPage(BasePage):
    """Shared implementation for Home and Explore."""

    def __init__(self, ctx, title: str):
        super().__init__(ctx, title)
        refresh = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        refresh.set_tooltip_text("Refresh")
        refresh.add_css_class("flat")
        refresh.connect("clicked", lambda _b: self.reload())
        self._header.pack_end(refresh)
        self._loaded = False
        self._shelves: list[dict] = []

    def fetch(self) -> list[dict]:
        raise NotImplementedError

    def reload(self) -> None:
        self._loaded = True
        self._error: Exception | None = None
        self.show_loading()
        tasks.run_async(self.fetch, self._render, self._on_failed)

    def _on_failed(self, exc: Exception) -> None:
        # Not straight to the error screen: a page with content of its own
        # renders that and reports the failure inline instead.
        self._error = exc
        self._render([])

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self.reload()

    def extra_widgets(self) -> list[Gtk.Widget]:
        return []

    def _render(self, shelves: list[dict]) -> None:
        if shelves:
            self._shelves = shelves
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        box.set_margin_top(12)
        box.set_margin_bottom(24)
        box.set_margin_start(12)
        box.set_margin_end(12)
        extras = self.extra_widgets()
        for widget in extras:
            box.append(widget)
        if not shelves:
            # Your own playlists and history do not come from YouTube Music, so
            # they must not disappear when it is down. Only a page with nothing
            # of its own to show falls back to the error screen.
            if not extras:
                self.show_error(
                    str(getattr(self, "_error", None)
                        or "YouTube Music returned nothing for this page."),
                    self.reload)
                return
            box.append(self._offline_notice())
        for shelf in shelves:
            box.append(Shelf(shelf["title"], shelf["items"], self.ctx.open_item))
        self.show_content(self.scrolled(box, clamp=False))

    def _offline_notice(self) -> Gtk.Widget:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("card")
        for margin in ("top", "bottom", "start", "end"):
            getattr(row, f"set_margin_{margin}")(12)
        icon = Gtk.Image.new_from_icon_name("network-offline-symbolic")
        icon.add_css_class("dim-label")
        row.append(icon)
        label = Gtk.Label(label="Recommendations are unavailable right now.", xalign=0.0)
        if getattr(self, "_error", None) is not None:
            label.set_tooltip_text(str(self._error))
        label.add_css_class("dim-label")
        label.set_hexpand(True)
        label.set_wrap(True)
        row.append(label)
        retry = Gtk.Button(label="Try again")
        retry.add_css_class("pill")
        retry.connect("clicked", lambda _b: self.reload())
        row.append(retry)
        return row


class HomePage(ShelvesPage):
    """YouTube Music's recommendations, under your own listening.

    What you already have loads from SQLite in a millisecond; the shelves
    below it are a network round trip. Rendering your own sections first
    means Home is useful the instant it opens, and stays useful when
    YouTube Music is unreachable.
    """

    RECENT_LIMIT = 12
    PLAYLIST_LIMIT = 12

    def __init__(self, ctx):
        super().__init__(ctx, "Home")
        self._recent: list[dict] = []
        self._mine_stale = False

    def fetch(self):
        return self.ctx.api.home()

    def show_loading(self, message: str = "Loading\u2026") -> None:
        """Your own sections first, a spinner only where the network is."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24)
        box.set_margin_top(12)
        box.set_margin_bottom(24)
        box.set_margin_start(12)
        box.set_margin_end(12)
        for widget in self.extra_widgets():
            box.append(widget)
        box.append(LoadingView("Loading recommendations\u2026"))
        self.show_content(self.scrolled(box, clamp=False))

    def refresh_mine(self, immediate: bool = True) -> None:
        """Pick up a playlist change or a new play, without the network.

        Re-fetching the recommendations to show one new tile would be waste,
        and re-rendering while someone is scrolling Home would throw them
        back to the top. So a track change only marks the page stale and is
        picked up the next time Home is opened; a deliberate change the user
        just made is shown at once.
        """
        if not self._loaded:
            return
        self._mine_stale = True
        if immediate and self.get_mapped():
            self._render_cached()

    def ensure_loaded(self) -> None:
        if not self._loaded:
            self.reload()
        elif self._mine_stale:
            self._render_cached()

    def _render_cached(self) -> None:
        self._mine_stale = False
        self._render(self._shelves)

    def extra_widgets(self):
        return [self._recent_shelf(), self._playlists_shelf()]

    # ------------------------------------------------------------- my stuff

    def _recent_shelf(self) -> Gtk.Widget:
        self._recent = self.ctx.store.history(limit=self.RECENT_LIMIT)
        action = None
        if self._recent:
            action = Gtk.Button(label="See all")
            action.add_css_class("flat")
            action.connect("clicked",
                           lambda _b: self.ctx.open_library_tab("history"))
        return Shelf("Recently played", self._recent, self._play_recent,
                     action=action,
                     empty="Songs you play show up here.")

    def _play_recent(self, item: dict) -> None:
        """Play the whole shelf from the tile you clicked, not just that song."""
        index = next((i for i, track in enumerate(self._recent)
                      if track.get("id") == item.get("id")), 0)
        self.ctx.play_tracks(self._recent, index, shuffle=False)

    def _playlists_shelf(self) -> Gtk.Widget:
        playlists = self.ctx.store.playlists()[:self.PLAYLIST_LIMIT]
        action = Gtk.Button.new_from_icon_name("document-new-symbolic")
        action.add_css_class("flat")
        action.set_tooltip_text("New playlist")
        action.connect("clicked", lambda _b: self.ctx.new_playlist())
        return Shelf("My playlists", playlists, self._open_playlist,
                     action=action,
                     empty="Make one, then add songs with \u201cAdd to playlist\u201d.")

    def _open_playlist(self, item: dict) -> None:
        self.ctx.open_local_playlist(item["playlist_id"])


class ExplorePage(ShelvesPage):
    def __init__(self, ctx):
        super().__init__(ctx, "Explore")
        self._moods: list[dict] = []

    def fetch(self):
        charts = self.ctx.api.charts()
        try:
            self._moods = self.ctx.api.mood_categories()
        except Exception:
            self._moods = []
        return charts

    def extra_widgets(self):
        if not self._moods:
            return []
        heading = Gtk.Label(label="Moods & genres", xalign=0.0)
        heading.add_css_class("title-4")
        heading.set_margin_start(4)

        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(6)
        flow.set_column_spacing(8)
        flow.set_row_spacing(8)
        flow.set_homogeneous(False)
        for mood in self._moods:
            button = Gtk.Button(label=mood["title"])
            button.add_css_class("pill")
            button.connect("clicked", lambda _b, m=mood: self.ctx.open_mood(m))
            flow.append(button)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.append(heading)
        box.append(flow)
        return [box]


class MoodPage(BasePage):
    def __init__(self, ctx, mood: dict):
        super().__init__(ctx, mood.get("title") or "Mood")
        self._mood = mood
        self.reload()

    def reload(self) -> None:
        self.show_loading()
        tasks.run_async(lambda: self.ctx.api.mood_playlists(self._mood["params"]),
                        self._render,
                        lambda exc: self.show_error(str(exc), self.reload))

    def _render(self, items: list[dict]) -> None:
        if not items:
            self.show_error("No playlists in this category.", self.reload)
            return
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(6)
        flow.set_column_spacing(12)
        flow.set_row_spacing(12)
        flow.set_margin_top(12)
        flow.set_margin_bottom(24)
        flow.set_margin_start(12)
        flow.set_margin_end(12)
        for item in items:
            tile = Tile(item)
            self.hook(tile, "clicked", lambda _b, it=item: self.ctx.open_item(it))
            flow.append(tile)
        self.show_content(self.scrolled(flow))


def _merge_label(count: int) -> str:
    return f"Merge {count} into a playlist" if count > 1 else "Pick at least two"


class _MergeMixin:
    """Search results: pick playlists and albums, merge them into one."""

    def _on_tile_clicked(self, tile, item: dict) -> None:
        if not self._merging or item.get("kind") not in (api_mod.PLAYLIST, api_mod.ALBUM):
            self.ctx.open_item(item)
            return
        if item in self._picked:
            self._picked.remove(item)
            tile.remove_css_class("picked")
        else:
            self._picked.append(item)
            tile.add_css_class("picked")
        self._sync_merge_buttons()

    def _on_merge_toggled(self, toggle) -> None:
        active = toggle.get_active()
        if active == self._merging:
            return
        self._merging = active
        for other in self._merge_toggles:
            if other is not toggle and other.get_active() != active:
                other.set_active(active)
        if not active:
            self._picked = []
            for tile in self._tiles:
                tile.remove_css_class("picked")
        else:
            self.ctx.toast("Click the playlists and albums to merge, then press Merge")
        self._sync_merge_buttons()

    def _sync_merge_buttons(self) -> None:
        for button in self._merge_buttons:
            button.set_visible(self._merging)
            button.set_label(_merge_label(len(self._picked)))
            button.set_sensitive(len(self._picked) > 1)
        for toggle in self._merge_toggles:
            toggle.set_label("Cancel" if self._merging else "Merge…")

    def _merge_picked(self) -> None:
        picked = list(self._picked)
        if len(picked) < 2:
            return
        for toggle in self._merge_toggles:
            toggle.set_active(False)
        self.ctx.merge_items(picked)


class SearchPage(_MergeMixin, BasePage):
    def __init__(self, ctx):
        super().__init__(ctx, "Search")
        self._latest = tasks.Latest()
        self._filter: str | None = None
        # Merging: playlists and albums picked from the results, in the
        # order they were picked.
        self._merging = False
        self._picked: list[dict] = []
        self._merge_buttons: list[Gtk.Button] = []
        self._merge_toggles: list[Gtk.ToggleButton] = []
        self._tiles: list = []

        self._entry = Gtk.SearchEntry()
        self._entry.set_placeholder_text("Songs, albums, artists, playlists…")
        self._entry.set_hexpand(True)
        self._entry.connect("activate", lambda _e: self.run_search())
        self._header.set_title_widget(self._entry)
        listen = Gtk.Button.new_from_icon_name("audio-input-microphone-symbolic")
        listen.set_tooltip_text("Recognise a song (Ctrl+I)")
        listen.connect("clicked", lambda _b: ctx.recognise_song())
        self._header.pack_end(listen)

        self._filter_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self._filter_bar.set_halign(Gtk.Align.CENTER)
        self._filter_bar.set_margin_top(8)
        self._filter_bar.set_margin_bottom(8)
        first: Gtk.ToggleButton | None = None
        for label, value in SEARCH_FILTERS:
            button = Gtk.ToggleButton(label=label)
            button.add_css_class("pill")
            if first is None:
                first = button
                button.set_active(True)
            else:
                button.set_group(first)
            button.connect("toggled", self._on_filter_toggled, value)
            self._filter_bar.append(button)
        self._toolbar.add_top_bar(self._filter_bar)
        self._filter_bar.set_visible(False)

        self.show_recent()

    def focus_entry(self) -> None:
        self._entry.grab_focus()

    def search_for(self, query: str) -> None:
        self._entry.set_text(query)
        self.run_search()

    def _on_filter_toggled(self, button: Gtk.ToggleButton, value: str | None) -> None:
        if not button.get_active():
            return
        self._filter = value
        if self._entry.get_text().strip():
            self.run_search()

    # ------------------------------------------------------------------ views

    def show_recent(self) -> None:
        self._filter_bar.set_visible(False)
        recent = self.ctx.store.recent_searches()
        heard = self.ctx.store.recognised()
        if not recent and not heard:
            page = Adw.StatusPage()
            page.set_icon_name("system-search-symbolic")
            page.set_title("Search YouTube Music")
            page.set_description("Find songs, albums, artists and playlists, or let "
                                 "Muzika listen with the microphone button.")
            self.show_content(page)
            return

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(12)
        box.set_margin_bottom(24)
        box.set_margin_start(12)
        box.set_margin_end(12)
        if heard:
            box.append(self._recognised_group(heard))
        if recent:
            box.append(self._searches_group(recent))
        self.show_content(self.scrolled(box))

    def refresh_recent(self) -> None:
        """A song was just recognised: show it, unless results are on screen."""
        if not self._entry.get_text().strip():
            self.show_recent()

    def _recognised_group(self, heard: list[dict]) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        group.set_title("Recognised")
        clear = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        clear.add_css_class("flat")
        clear.set_tooltip_text("Clear recognised songs")
        clear.connect("clicked", lambda _b: (self.ctx.store.clear_recognised(), self.show_recent()))
        group.set_header_suffix(clear)
        for index, track in enumerate(heard):
            group.add(self.ctx.make_song_row(track, heard, index, source="recognised"))
        return group

    def _searches_group(self, recent: list[str]) -> Adw.PreferencesGroup:
        group = Adw.PreferencesGroup()
        group.set_title("Recent searches")
        clear = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        clear.add_css_class("flat")
        clear.set_tooltip_text("Clear search history")
        clear.connect("clicked", lambda _b: (self.ctx.store.clear_searches(), self.show_recent()))
        group.set_header_suffix(clear)
        for query in recent:
            row = Adw.ActionRow()
            row.set_title(escape(query))
            row.add_prefix(Gtk.Image.new_from_icon_name("document-open-recent-symbolic"))
            row.set_activatable(True)
            row.connect("activated", lambda _r, q=query: self.search_for(q))
            group.add(row)
        return group

    def run_search(self) -> None:
        query = self._entry.get_text().strip()
        if not query:
            self.show_recent()
            return
        from . import importer
        if importer.parse_link(query):
            # A pasted Spotify link is a playlist to bring over, not a search.
            self.ctx.import_spotify(query)
            return
        self._filter_bar.set_visible(True)
        self.ctx.store.record_search(query)
        generation = self._latest.begin()
        self.show_loading(f"Searching for “{query}”…")
        filter_ = self._filter

        def work():
            # Other sources are searched alongside YouTube - genuinely
            # alongside, not after it. Each one is independently guarded, so a
            # dead provider costs results but never the whole search.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=2) as pool:
                youtube_job = pool.submit(
                    self.ctx.api.search, query, filter_, 20)
                sources_job = pool.submit(
                    self.ctx.api.search_sources, query,
                    [source_mod.SOUNDCLOUD, source_mod.BANDCAMP], 12)
                try:
                    youtube = youtube_job.result()
                except Exception:
                    youtube = []
                try:
                    extra = sources_job.result()
                except Exception:
                    extra = {}
            return {"youtube": youtube, "sources": extra}

        tasks.run_async(
            work,
            self._latest.guard(generation, self._render),
            self._latest.guard(generation, lambda exc: self.show_error(str(exc), self.run_search)))

    def _warm_up(self, songs: list[dict]) -> None:
        """Right after a search: long videos among the results get a quick
        look for their songs (metadata only, about 2 s, nothing downloaded),
        and the top songs' streams are looked up, so playing, saving or
        merging one is instant."""
        self.ctx.splits.peek(songs)
        _prepare_streams(self.ctx, [s for s in songs if not splits_mod.is_long(s)])

    def _render(self, payload: dict) -> None:
        results = payload.get("youtube") or []
        extra = payload.get("sources") or {}
        if not results and not extra:
            page = Adw.StatusPage()
            page.set_icon_name("system-search-symbolic")
            page.set_title("No results")
            page.set_description("Try a different search or filter.")
            self.show_content(page)
            return

        songs = [r for r in results if r["kind"] in (api_mod.SONG, api_mod.VIDEO)]
        self._warm_up(songs)
        others = [r for r in results if r["kind"] not in (api_mod.SONG, api_mod.VIDEO)]

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        box.set_margin_top(12)
        box.set_margin_bottom(24)
        box.set_margin_start(12)
        box.set_margin_end(12)

        if songs:
            group = Adw.PreferencesGroup()
            group.set_title("Songs")
            play_all = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
            play_all.add_css_class("flat")
            play_all.set_tooltip_text("Play all results")
            play_all.connect("clicked", lambda _b: self.ctx.play_tracks(
                songs, 0, shuffle=False, source="search"))
            group.set_header_suffix(play_all)
            # Marked as coming from a search: a song found here and heard out
            # is followed by a radio built from it (see radio.py).
            for index, track in enumerate(songs):
                group.add(self.ctx.make_song_row(track, songs, index, source="search"))
            box.append(group)

        by_kind: dict[str, list[dict]] = {}
        for item in others:
            by_kind.setdefault(item["kind"], []).append(item)
        labels = {api_mod.PLAYLIST: "Playlists", api_mod.ALBUM: "Albums", api_mod.ARTIST: "Artists"}
        self._merging, self._picked = False, []
        self._merge_buttons, self._merge_toggles, self._tiles = [], [], []
        for kind, label in labels.items():
            items = by_kind.get(kind)
            if not items:
                continue
            heading = Gtk.Label(label=label, xalign=0.0, hexpand=True)
            heading.add_css_class("title-4")
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            head.append(heading)
            if kind in (api_mod.PLAYLIST, api_mod.ALBUM):
                merge_go = Gtk.Button(label="Merge")
                merge_go.add_css_class("suggested-action")
                merge_go.add_css_class("pill")
                merge_go.set_visible(False)
                merge_go.connect("clicked", lambda _b: self._merge_picked())
                toggle = Gtk.ToggleButton(label="Merge…")
                toggle.add_css_class("pill")
                toggle.set_tooltip_text("Pick several playlists or albums and merge them "
                                        "into one of your playlists")
                toggle.connect("toggled", self._on_merge_toggled)
                head.append(merge_go)
                head.append(toggle)
                self._merge_buttons.append(merge_go)
                self._merge_toggles.append(toggle)
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_max_children_per_line(6)
            flow.set_column_spacing(12)
            flow.set_row_spacing(12)
            for item in items:
                tile = Tile(item)
                tile.connect("clicked", lambda b, it=item: self._on_tile_clicked(b, it))
                self._tiles.append(tile)
                flow.append(tile)
            section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            section.append(head)
            section.append(flow)
            box.append(section)

        for name, tracks in extra.items():
            group = Adw.PreferencesGroup()
            group.set_title(source_mod.LABELS.get(name, name.title()))
            group.set_description(f"{len(tracks)} result{'s' if len(tracks) != 1 else ''}")
            play_all = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
            play_all.add_css_class("flat")
            play_all.set_tooltip_text("Play all")
            play_all.connect("clicked", lambda _b, t=tracks, n=name: self.ctx.play_tracks(
                t, 0, shuffle=False, source=f"search:{n}"))
            group.set_header_suffix(play_all)
            for index, track in enumerate(tracks):
                group.add(self.ctx.make_song_row(track, tracks, index,
                                                 source=f"search:{name}"))
            box.append(group)

        self.show_content(self.scrolled(box))


def _prepare_streams(ctx, tracks: list[dict], count: int = 3) -> None:
    """Look up the stream addresses of the songs most likely played next, so
    a click starts the sound at once instead of after a 1.5 s lookup."""
    for track in [t for t in tracks if t.get("id")][:count]:
        tasks.run_async(lambda tr=track: ctx.api.prefetch(tr), None, lambda _e: None)


class DetailPage(BasePage):
    """A playlist, album or artist: artwork, Play/Shuffle, then the tracks."""

    def __init__(self, ctx, item: dict):
        super().__init__(ctx, item.get("title") or "Loading…")
        self._item = item
        self._detail: dict | None = None
        self._play_content: Adw.ButtonContent | None = None
        self._player_hooked = False
        self.show_loading()
        kind, item_id = item["kind"], item["id"]

        def fetch():
            if kind == api_mod.ALBUM:
                return self.ctx.api.album(item_id)
            if kind == api_mod.ARTIST:
                return self.ctx.api.artist(item_id)
            return self.ctx.api.playlist(item_id)

        self._fetch = fetch
        tasks.run_async(fetch, self._render,
                        lambda exc: self.show_error(str(exc), self._retry))

    def _retry(self) -> None:
        self.show_loading()
        tasks.run_async(self._fetch, self._render,
                        lambda exc: self.show_error(str(exc), self._retry))

    def refresh_songs(self) -> None:
        """A long video on this page was split: draw its songs."""
        from . import splits
        tracks = (self._detail or {}).get("tracks") or []
        if any(splits.is_long(t) for t in tracks):
            self._render(self._detail)

    def _render(self, detail: dict) -> None:
        self._detail = detail
        self.set_title(detail.get("title") or "")
        # Long videos appear as their songs, so Play and Shuffle work song by
        # song across the whole page.
        tracks = self.ctx.splits.expand(detail.get("tracks") or [])[0]
        _prepare_streams(self.ctx, tracks, 1)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        outer.set_margin_top(12)
        outer.set_margin_bottom(24)
        outer.set_margin_start(12)
        outer.set_margin_end(12)

        outer.append(self._build_header(detail, tracks))

        if tracks:
            group = Adw.PreferencesGroup()
            subtitle = f"{len(tracks)} song{'s' if len(tracks) != 1 else ''}"
            group.set_title("Tracks")
            group.set_description(subtitle)
            numbered = detail["kind"] == api_mod.ALBUM
            for index, track in enumerate(tracks):
                row = self.ctx.make_song_row(track, tracks, index,
                                             index=index + 1 if numbered else None,
                                             show_thumb=not numbered)
                group.add(row)
            outer.append(group)
        elif detail["kind"] != api_mod.ARTIST:
            outer.append(error_view("This item has no playable tracks."))

        for shelf in detail.get("shelves", []):
            outer.append(Shelf(shelf["title"], shelf["items"], self.ctx.open_item))

        self.show_content(self.scrolled(outer))

        if not self._player_hooked:
            self._player_hooked = True
            player = self.ctx.player
            self.hook(player, "state-changed", lambda *_: self._sync_play_button())
            self.hook(player, "track-changed", lambda *_: self._sync_play_button())
        self._sync_play_button()

    def _source_id(self) -> str:
        if not self._detail:
            return ""
        return f"{self._detail['kind']}:{self._detail['id']}"

    def _is_playing_this(self) -> bool:
        return bool(self._detail) and self.ctx.player.source == self._source_id()

    def _on_play_clicked(self, tracks: list[dict]) -> None:
        if self._is_playing_this():
            # Already playing this page - act as a pause/resume button.
            self.ctx.player.toggle()
            return
        self.ctx.play_tracks(tracks, 0, shuffle=False, source=self._source_id())

    def _sync_play_button(self) -> None:
        if self._play_content is None:
            return
        if self._is_playing_this() and self.ctx.player.playing:
            self._play_content.set_icon_name("media-playback-pause-symbolic")
            self._play_content.set_label("Pause")
        else:
            self._play_content.set_icon_name("media-playback-start-symbolic")
            self._play_content.set_label("Play")

    def _build_header(self, detail: dict, tracks: list[dict]) -> Gtk.Widget:
        header = Adw.WrapBox()
        header.set_child_spacing(20)
        header.set_line_spacing(16)
        header.set_margin_bottom(4)

        art = Thumb(180, detail["kind"], round_full=detail["kind"] == api_mod.ARTIST)
        art.set_url(detail.get("thumb"))
        art.add_css_class("hero-art")
        header.append(art)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        text.set_valign(Gtk.Align.CENTER)
        text.set_hexpand(True)
        text.set_size_request(240, -1)

        kind_label = Gtk.Label(label=detail["kind"].upper(), xalign=0.0)
        kind_label.add_css_class("caption-heading")
        kind_label.add_css_class("dim-label")
        text.append(kind_label)

        title = Gtk.Label(label=detail.get("title") or "", xalign=0.0)
        title.add_css_class("title-1")
        title.set_wrap(True)
        title.set_lines(2)
        title.set_ellipsize(3)
        text.append(title)

        if detail.get("subtitle"):
            subtitle = Gtk.Label(label=detail["subtitle"], xalign=0.0)
            subtitle.add_css_class("dim-label")
            subtitle.set_wrap(True)
            subtitle.set_lines(2)
            subtitle.set_ellipsize(3)
            text.append(subtitle)

        if tracks:
            total = sum(t.get("duration", 0) for t in tracks)
            meta = Gtk.Label(
                label=f"{len(tracks)} songs · {format_duration(total)}" if total
                else f"{len(tracks)} songs", xalign=0.0)
            meta.add_css_class("caption")
            meta.add_css_class("dim-label")
            text.append(meta)

        buttons = Adw.WrapBox()
        buttons.set_child_spacing(8)
        buttons.set_line_spacing(8)
        buttons.set_margin_top(8)
        # Without this the row reports its full single-line width as natural,
        # which pushes the whole header to stack vertically far too early.
        buttons.set_natural_line_length(320)

        self._play_content = Adw.ButtonContent(
            icon_name="media-playback-start-symbolic", label="Play")
        play = Gtk.Button()
        play.set_child(self._play_content)
        play.add_css_class("suggested-action")
        play.add_css_class("pill")
        play.set_sensitive(bool(tracks))
        self.hook(play, "clicked", lambda _b: self._on_play_clicked(tracks))
        buttons.append(play)

        is_artist = detail.get("kind") == api_mod.ARTIST
        shuffle = Gtk.Button()
        shuffle.set_child(Adw.ButtonContent(icon_name="media-playlist-shuffle-symbolic",
                                            label="Shuffle"))
        shuffle.add_css_class("pill")
        shuffle.set_sensitive(bool(tracks))
        if is_artist:
            # An artist page lists a handful of top songs, so shuffling those
            # replayed the same few. YouTube Music publishes a shuffle playlist
            # covering the whole catalogue; follow that instead.
            self.hook(shuffle, "clicked", lambda _b: self._shuffle_everything(detail, tracks))
        else:
            self.hook(shuffle, "clicked",
                            lambda _b: self.ctx.play_tracks(tracks, shuffle=True,
                                                            source=self._source_id()))
        buttons.append(shuffle)

        if is_artist and detail.get("radio_id"):
            # Labelled, like Play and Shuffle. It was an icon-only button in a
            # row of icon-only buttons, drawn with the repeat symbol - which
            # already means repeat on the player bar - and nobody could tell
            # what it did. Adwaita ships no radio-receiver icon (`radio-symbolic`
            # is the form control), so the label carries the meaning and the
            # wireless arcs stand in for broadcast.
            radio = Gtk.Button()
            radio.set_child(Adw.ButtonContent(icon_name="network-wireless-symbolic",
                                              label="Radio"))
            radio.add_css_class("pill")
            radio.set_tooltip_text(
                f"Endless mix based on {detail.get('title') or 'this artist'}")
            self.hook(radio, "clicked", lambda _b: self._start_artist_radio(detail))
            buttons.append(radio)

        queue = Gtk.Button.new_from_icon_name("list-add-symbolic")
        queue.add_css_class("pill")
        queue.set_tooltip_text("Add to queue")
        queue.set_sensitive(bool(tracks))
        self.hook(queue, "clicked", lambda _b: self.ctx.enqueue(tracks))
        buttons.append(queue)

        save = Gtk.Button.new_from_icon_name("view-list-bullet-symbolic")
        save.add_css_class("pill")
        save.set_tooltip_text("Save all to one of your playlists")
        save.set_sensitive(bool(tracks))
        self.hook(save, "clicked", lambda _b: self.ctx.add_to_playlist(tracks))
        buttons.append(save)

        saved = self.ctx.store.in_library(detail["kind"], detail["id"])
        library = Gtk.ToggleButton()
        library.set_icon_name("user-bookmarks-symbolic" if saved else "bookmark-new-symbolic")
        library.set_active(saved)
        library.add_css_class("pill")
        library.set_tooltip_text("Save to library")
        self.hook(library, "toggled", self._on_library_toggled, detail)
        buttons.append(library)

        text.append(buttons)
        header.append(text)
        return header

    def _shuffle_everything(self, detail: dict, fallback: list[dict]) -> None:
        """Shuffle the artist's whole catalogue, not the five on the page."""
        self.ctx.toast("Gathering every song…")

        def done(tracks):
            chosen = tracks or fallback
            if not chosen:
                self.ctx.toast("Nothing to shuffle")
                return
            self.ctx.play_tracks(chosen, shuffle=True, source=self._source_id())
            self.ctx.toast(f"Shuffling {len(chosen)} songs")

        tasks.run_async(lambda: self.ctx.api.artist_songs(detail["id"]), done,
                        lambda exc: self.ctx.toast(f"Could not gather songs: {exc}"))

    def _start_artist_radio(self, detail: dict) -> None:
        name = detail.get("title") or "this artist"
        self.ctx.toast(f"Starting {name} radio…")

        def done(tracks):
            if not tracks:
                self.ctx.toast("No radio for this artist")
                return
            self.ctx.play_tracks(tracks, 0, shuffle=False, source=f"radio:{detail['id']}")

        tasks.run_async(lambda: self.ctx.api.radio(playlist_id=detail["radio_id"]), done,
                        lambda exc: self.ctx.toast(f"Radio failed: {exc}"))

    def _on_library_toggled(self, button: Gtk.ToggleButton, detail: dict) -> None:
        entry = {"kind": detail["kind"], "id": detail["id"], "title": detail.get("title", ""),
                 "subtitle": detail.get("subtitle", ""), "thumb": detail.get("thumb")}
        now_saved = self.ctx.store.in_library(entry["kind"], entry["id"])
        if button.get_active() == now_saved:
            return
        state = self.ctx.store.toggle_library(entry)
        button.set_icon_name("user-bookmarks-symbolic" if state else "bookmark-new-symbolic")
        self.ctx.toast("Saved to library" if state else "Removed from library")
        self.ctx.refresh_library()
