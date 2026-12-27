"""The main window - also the context object every page talks to."""

from __future__ import annotations

import logging
import threading
import time


from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk

from . import api as api_mod
from . import sources as source_mod
from . import session as session_mod
from . import splits as splits_mod
from . import sync as sync_mod
from . import syncthing
from . import tasks
from .library import LibraryPage
from .pages import DetailPage, ExplorePage, HomePage, MoodPage, SearchPage
from .player_ui import NowPlayingPage, PlayerBar
from .playlists import LocalPlaylistPage, ask_for_name, choose_playlist
from .split_service import SplitService
from .widgets import SongRow, Thumb, escape

DESTINATIONS = [
    ("home", "Home", "go-home-symbolic"),
    ("explore", "Explore", "view-grid-symbolic"),
    ("search", "Search", "system-search-symbolic"),
    ("library", "Library", "audio-headphones-symbolic"),
]


log = logging.getLogger(__name__)

class MuzikaWindow(Adw.ApplicationWindow):
    def __init__(self, application, api, store, player):
        super().__init__(application=application)
        self.api = api
        self.store = store
        self.player = player
        self._now_playing: NowPlayingPage | None = None
        self._export_source = 0
        self._sync_monitor = None
        self._sync_reload_source = 0
        self._handoff_monitor = None
        self._handoff_source = 0
        self._own_write_at = 0.0
        # Songs inside long videos: found in the background, kept in step with
        # the other devices through muzika-splits.json.
        self.splits = SplitService()
        self.splits.connect("changed", lambda _s, vid: self._on_splits_changed(vid))
        self.splits.connect("working", lambda _s, vid: self._on_splits_working(vid))
        self.player.expand_tracks = lambda tracks: self.splits.expand(tracks)[0]
        self._split_refresh_source = 0
        self._finding_announced: set[str] = set()
        self._rewrite_lock = threading.Lock()

        self.set_title("Muzika")
        self.set_default_size(1120, 760)
        self.set_icon_name("lt.a777.Muzika")

        self._toasts = Adw.ToastOverlay()
        shell = Adw.ToolbarView()
        self._split = Adw.NavigationSplitView()
        self._split.set_min_sidebar_width(200)
        self._split.set_max_sidebar_width(260)
        self._split.set_sidebar(self._build_sidebar())

        self._nav = Adw.NavigationView()
        self._open_pages: list = []
        self._trim_source = 0
        self._nav.connect("popped", self._release_closed_pages)
        self._nav.connect("replaced", self._release_closed_pages)
        content = Adw.NavigationPage()
        content.set_title("Muzika")
        content.set_child(self._nav)
        self._split.set_content(content)

        shell.set_content(self._split)
        self._player_bar = PlayerBar(self)
        shell.add_bottom_bar(self._player_bar)
        self._toasts.set_child(shell)
        self.set_content(self._toasts)

        # Collapse the sidebar on narrow windows, the way GNOME apps do.
        self._pages: dict[str, object] = {}
        self._home = HomePage(self)
        self._explore = ExplorePage(self)
        self._search = SearchPage(self)
        self._library = LibraryPage(self)
        self._pages = {"home": self._home, "explore": self._explore,
                       "search": self._search, "library": self._library}

        self.player.connect("playback-error", lambda _p, message: self.toast(message))
        self.player.connect("notice", lambda _p, message: self.toast(message))
        # Back at the desk after listening on the phone: show what play will
        # continue, rather than what this machine last played.
        self.connect("notify::is-active", self._on_active_changed)
        self.player.connect("track-changed", lambda *_: self._sync_song_rows())
        self.player.connect("track-changed", lambda *_: self._on_track_changed())
        self.player.connect("queue-changed", lambda *_: self.refresh_sidebar())
        self._add_breakpoints()
        self._install_shortcuts()
        # A Spotify link dropped anywhere on the window opens the import.
        drop = Gtk.DropTarget.new(GObject.TYPE_STRING, Gdk.DragAction.COPY)
        drop.connect("drop", self._on_text_dropped)
        self.add_controller(drop)
        self.refresh_sidebar()
        if sync_mod.sync_folder() is not None:
            GLib.idle_add(lambda: (self.sync_library(quiet=True), False)[1])
        self.watch_sync_file()
        self.splits.scan(self.store)
        GLib.timeout_add_seconds(3, self._apply_all_splits)
        # Warm the SoundCloud client id so the first search does not pay for it.
        tasks.run_async(source_mod.warm_up, None, lambda _exc: None)
        self._repair_artwork()
        self.activate_destination("home")

    def _repair_artwork(self) -> None:
        """Give covers back to tracks that were saved without one.

        Radio tracks were stored with no artwork for a while, which left gaps
        in Recently played that would only close if you happened to play the
        same track again. This fills them in: first from playlists and
        favourites, where the cover is already known and nothing need be
        fetched, then by looking up whatever is left.

        Quiet and bounded - it touches only rows that are missing a cover, and
        a handful at a time, so it costs nothing on a healthy library.
        """
        def work():
            from_library = self.store.backfill_artwork_from_library()
            fetched = 0
            for video_id in self.store.tracks_without_artwork():
                url = self.api.artwork_for(video_id)
                if url:
                    self.store.apply_artwork(video_id, url)
                    fetched += 1
            return from_library + fetched

        def done(repaired):
            if repaired:
                log.info("restored artwork for %s played tracks", repaired)
                self.refresh_library()

        tasks.run_async(work, done, lambda _exc: None)

    # ----------------------------------------------------------------- sidebar

    def _build_sidebar(self) -> Adw.NavigationPage:
        page = Adw.NavigationPage()
        page.set_title("Muzika")

        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_show_title(True)

        menu = Gio.Menu()
        menu.append("Sync Library Now", "win.sync-now")
        menu.append("Settings", "win.settings")
        menu.append("Keyboard Shortcuts", "win.shortcuts")
        menu.append("About Muzika", "app.about")
        menu_button = Gtk.MenuButton()
        menu_button.set_icon_name("open-menu-symbolic")
        menu_button.set_menu_model(menu)
        menu_button.set_tooltip_text("Main menu")
        header.pack_end(menu_button)
        toolbar.add_top_bar(header)

        self._sidebar_list = Gtk.ListBox()
        self._sidebar_list.add_css_class("navigation-sidebar")
        self._sidebar_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        for name, label, icon in DESTINATIONS:
            row = Gtk.ListBoxRow()
            row.destination = name
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            box.set_margin_top(10)
            box.set_margin_bottom(10)
            box.set_margin_start(6)
            box.set_margin_end(6)
            box.append(Gtk.Image.new_from_icon_name(icon))
            box.append(Gtk.Label(label=label, xalign=0.0))
            row.set_child(box)
            self._sidebar_list.append(row)
        self._sidebar_list.connect("row-activated", self._on_sidebar_activated)

        # Below the destinations the sidebar would otherwise be a large empty
        # panel, so it carries live context: what is playing, what is next,
        # and a way into lyrics.
        self._sidebar_extra = Adw.Bin()
        self._sidebar_extra.set_margin_top(6)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        column.append(self._sidebar_list)
        column.append(self._sidebar_extra)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_vexpand(True)
        scroller.set_child(column)
        toolbar.set_content(scroller)
        page.set_child(toolbar)
        return page

    def _sidebar_row(self, track: dict, on_activate, thumb_size: int = 32) -> Adw.ActionRow:
        row = Adw.ActionRow()
        row.set_title(escape(track.get("title")))
        if track.get("subtitle"):
            row.set_subtitle(escape(track["subtitle"]))
        row.set_title_lines(1)
        row.set_subtitle_lines(1)
        thumb = Thumb(thumb_size, track.get("kind", "song"))
        thumb.set_url(track.get("thumb"))
        row.add_prefix(thumb)
        row.set_activatable(True)
        row.connect("activated", lambda _r: on_activate())
        return row

    def _on_track_changed(self) -> None:
        self.refresh_sidebar()
        # Home's "Recently played" is now out of date, but redrawing it under
        # someone who is reading the page is worse than a stale tile.
        self._home.refresh_mine(immediate=False)

    def refresh_sidebar(self) -> None:
        """Rebuild the context panel under the destination list."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_start(6)
        box.set_margin_end(6)
        box.set_margin_bottom(12)

        current = self.player.current
        if current is not None:
            group = Adw.PreferencesGroup()
            group.set_title("Now playing")
            group.add(self._sidebar_row(current, self.open_now_playing, 40))
            box.append(group)

            quick = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            quick.set_homogeneous(True)
            for label, icon, tab in (("Lyrics", "view-paged-symbolic", "lyrics"),
                                     ("Queue", "view-list-ordered-symbolic", "queue")):
                button = Gtk.Button()
                button.set_child(Adw.ButtonContent(icon_name=icon, label=label))
                button.add_css_class("flat")
                button.connect("clicked",
                               lambda _b, t=tab: self.open_now_playing(tab=t))
                quick.append(button)
            box.append(quick)

            queue = self.player.queue
            position = self.player.queue_position
            upcoming = list(enumerate(queue))[position + 1:position + 5]
            if upcoming:
                nxt = Adw.PreferencesGroup()
                nxt.set_title("Up next")
                for index, track in upcoming:
                    nxt.add(self._sidebar_row(
                        track, lambda i=index: self.player.jump_to(i)))
                box.append(nxt)
        else:
            playlists = self.store.playlists()[:5]
            if playlists:
                group = Adw.PreferencesGroup()
                group.set_title("Your playlists")
                for entry in playlists:
                    group.add(self._sidebar_row(
                        entry,
                        lambda e=entry: self.open_local_playlist(e["playlist_id"])))
                box.append(group)

            recent = self.store.history(limit=4)
            if recent:
                group = Adw.PreferencesGroup()
                group.set_title("Recently played")
                for track in recent:
                    group.add(self._sidebar_row(
                        track, lambda t=track: self.play_tracks([t], 0, shuffle=False)))
                box.append(group)

        self._sidebar_extra.set_child(box)

    def _on_sidebar_activated(self, _list, row) -> None:
        self.activate_destination(row.destination)

    def activate_destination(self, name: str) -> None:
        page = self._pages.get(name)
        if page is None:
            return
        if name == "home":
            page.ensure_loaded()
        elif name == "explore":
            page.ensure_loaded()
        elif name == "library":
            page.reload()
        self._nav.replace([page])
        for index, (dest, _label, _icon) in enumerate(DESTINATIONS):
            if dest == name:
                self._sidebar_list.select_row(self._sidebar_list.get_row_at_index(index))
                break
        if name == "search":
            GLib.idle_add(page.focus_entry)
        if self._split.get_collapsed():
            self._split.set_show_content(True)

    def _add_breakpoints(self) -> None:
        """Set up after the pages exist, since they own widgets we drive here.

        Adwaita applies only the last breakpoint that matches, so each narrower
        one has to repeat everything the wider ones do.
        """
        icons_only = Adw.InlineViewSwitcherDisplayMode.ICONS
        switcher = self._library.switcher

        # Six tabs with icons and labels want ~680px; add the sidebar, header
        # buttons and window controls and that needs a ~1200px window.
        wide = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 1200px"))
        wide.add_setter(switcher, "display-mode", icons_only)
        self.add_breakpoint(wide)

        # The full player bar needs ~710px on its own, well before the sidebar
        # has to collapse, so the thresholds are separate.
        medium = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 900px"))
        medium.add_setter(switcher, "display-mode", icons_only)
        medium.add_setter(self._player_bar, "compact", True)
        self.add_breakpoint(medium)

        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 720px"))
        narrow.add_setter(switcher, "display-mode", icons_only)
        narrow.add_setter(self._player_bar, "compact", True)
        narrow.add_setter(self._split, "collapsed", True)
        self.add_breakpoint(narrow)

        self._split.connect("notify::collapsed",
                            lambda *_: self._sync_now_playing_compact())

    def _sync_now_playing_compact(self) -> None:
        if self._now_playing is not None:
            self._now_playing.set_compact(self._split.get_collapsed())

    def add_sidebar_button(self, header: Adw.HeaderBar) -> None:
        """A way back to the sidebar once the split view has collapsed.

        The inner NavigationView's own back button pops inner pages, not the
        split view, so without this a narrow window is a dead end.
        """
        button = Gtk.Button.new_from_icon_name("sidebar-show-symbolic")
        button.add_css_class("flat")
        button.set_tooltip_text("Show sidebar")
        button.connect("clicked", lambda _b: self._split.set_show_content(False))
        self._split.bind_property("collapsed", button, "visible",
                                  GObject.BindingFlags.SYNC_CREATE)
        header.pack_start(button)

    # ------------------------------------------------------- context protocol

    def _on_active_changed(self, *_args) -> None:
        if self.is_active():
            self.player.follow_other_device(announce=True)

    def toast(self, message: str) -> None:
        # Plain text: a toast reads its title as markup, and a song or video
        # title with an "&" in it ("Felonies & Melodies") left it blank.
        toast = Adw.Toast.new(message)
        toast.set_use_markup(False)
        self._toasts.add_toast(toast)

    def _toast_finding(self, track: dict) -> None:
        """Say once per video that its songs are being looked for."""
        video_id = splits_mod.parent_id(track)
        if video_id in self._finding_announced:
            return
        self._finding_announced.add(video_id)
        self.toast(f"Finding the songs in “{track.get('title', '')}”…")

    def open_item(self, item: dict) -> None:
        if item.get("kind") in (api_mod.SONG, api_mod.VIDEO):
            self.play_tracks([item], 0, shuffle=False)
            return
        # An album or artist found on disk has no catalogue page to fetch.
        if item.get("source") == "local":
            from .library import LocalCollectionPage
            self._push_page(LocalCollectionPage(self, item))
            if self._split.get_collapsed():
                self._split.set_show_content(True)
            return
        if not item.get("id"):
            self.toast("This item cannot be opened.")
            return
        self._push_page(DetailPage(self, item))
        if self._split.get_collapsed():
            self._split.set_show_content(True)

    def open_mood(self, mood: dict) -> None:
        self._push_page(MoodPage(self, mood))

    def open_library_tab(self, name: str) -> None:
        """Jump to one of the Library tabs - Home's "See all" links here."""
        self.activate_destination("library")
        self._library.show_tab(name)

    def open_local_playlist(self, playlist_id: int) -> None:
        self._push_page(LocalPlaylistPage(self, playlist_id))
        if self._split.get_collapsed():
            self._split.set_show_content(True)

    def go_back(self) -> None:
        self._nav.pop()

    def _push_page(self, page) -> None:
        """Open a page that is built for this visit and thrown away after."""
        self._open_pages.append(page)
        self._nav.push(page)

    def _release_closed_pages(self, *_args) -> None:
        """Pages popped or replaced away drop their handlers, which is what
        lets GTK and Python free them (pages.BasePage.hook)."""
        closed = False
        stack = self._nav.get_navigation_stack()
        open_now = {id(stack.get_item(n)) for n in range(stack.get_n_items())}
        still = []
        for page in self._open_pages:
            if id(page) in open_now:
                still.append(page)
            else:
                page.release()
                closed = True
        self._open_pages = still
        if closed and not self._trim_source:
            self._trim_source = GLib.timeout_add_seconds(3, self._trim_memory)

    def _trim_memory(self) -> bool:
        """Hand a closed page's memory back to the system. Without this the C
        allocator keeps the high-water mark: one big playlist opened once
        left the process hundreds of MB larger for the rest of its life."""
        self._trim_source = 0
        import ctypes
        import gc
        gc.collect()
        try:
            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except (OSError, AttributeError):
            pass  # not glibc
        return False

    def add_to_playlist(self, tracks: list[dict], suggested_name: str = "",
                        heading: str = "Add to Playlist") -> None:
        # A long video is saved as its songs, once they are known.
        playable = [t for t in self.splits.expand(tracks)[0] if t.get("id")]
        if not playable:
            self.toast("Nothing here can be saved.")
            return
        choose_playlist(self, playable, self, suggested_name, heading)

    def merge_items(self, items: list[dict]) -> None:
        """Merge playlists or albums found in search into one of your own."""
        from . import merge as merge_mod
        names = [i.get("title") or "" for i in items]
        self.toast(f"Gathering the songs of {len(items)} lists…")

        def fetch(item):
            if item.get("kind") == api_mod.ALBUM:
                return self.api.album(item["id"]).get("tracks") or []
            # All of it: a merge that quietly stops at 200 songs loses songs.
            return self.api.playlist(item["id"], limit=None).get("tracks") or []

        def work():
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda i: _safe(fetch, i), items))
            failed = [names[n] for n, r in enumerate(results) if r is None]
            # Long videos as their songs first: a song inside a mix and the
            # same song in another list are then kept once, and the count
            # shown is the count saved (as on Android).
            tracks, dropped = merge_mod.combine([self.splits.expand(r or [])[0] for r in results])
            return tracks, dropped, failed

        def done(result):
            tracks, dropped, failed = result
            if failed:
                self.toast(f"Could not read: {', '.join(failed)}")
            if not tracks:
                return
            if dropped:
                self.toast(f"{len(tracks)} songs · {dropped} in more than one list, kept once")
            self.add_to_playlist(tracks, merge_mod.suggested_name(names),
                                 heading=f"Save {len(tracks)} merged songs")

        tasks.run_async(work, done, lambda exc: self.toast(f"Could not merge: {exc}"))

    def new_playlist(self) -> None:
        def create(name):
            playlist_id = self.store.create_playlist(name)
            self.toast(f"Created “{name}”")
            self.refresh_library()
            self.open_local_playlist(playlist_id)
        ask_for_name(self, "New Playlist", "", "Create", create)

    def open_now_playing(self, tab: str = "song") -> None:
        if self._now_playing is None:
            self._now_playing = NowPlayingPage(self)
            self._sync_now_playing_compact()
        if self._now_playing.get_parent() is None:
            self._nav.push(self._now_playing)
        self._now_playing.show_tab(tab)
        if self._split.get_collapsed():
            self._split.set_show_content(True)

    def play_tracks(self, tracks: list[dict], start: int | None = None,
                    shuffle: bool | None = None, source: str | None = None) -> None:
        if start is not None and 0 <= start < len(tracks):
            picked = tracks[start]
            if splits_mod.is_long(picked) and splits_mod.needs_detection(
                    self.splits.entry(picked["id"])):
                self._toast_finding(picked)
        tracks, start = self.splits.expand(tracks, start)
        kept = [(n, t) for n, t in enumerate(tracks) if t.get("id")]
        playable = [t for _, t in kept]
        if start is not None:
            start = next((k for k, (n, _) in enumerate(kept) if n >= start), None)
        if not playable:
            self.toast("Nothing here can be played.")
            return
        self.player.set_queue(playable, start, shuffle, source=source)
        if shuffle:
            self.toast(f"Shuffling {len(playable)} songs")

    def _play_next(self, track: dict) -> None:
        # A long video goes in as its songs, in order, right after this one.
        songs = [t for t in self.splits.expand([track])[0] if t.get("id")]
        for song in reversed(songs):
            self.player.play_next(song)
        self.toast("Playing next" if len(songs) < 2 else f"Playing {len(songs)} songs next")

    def enqueue(self, tracks: list[dict]) -> None:
        playable = [t for t in self.splits.expand(tracks)[0] if t.get("id")]
        if not playable:
            return
        self.player.append(playable)
        self.toast(f"Added {len(playable)} to queue")

    def refresh_library(self, export: bool = True) -> None:
        """Rebuild the views from the database, and push the change out.

        `export=False` is for the one case where the change came *from* the
        sync file: there is nothing of ours to send back, and writing anyway
        would have every incoming change bounce straight out again.
        """
        self._library.reload()
        self._home.refresh_mine()
        self.refresh_sidebar()
        if export:
            self._schedule_export()

    def _schedule_export(self) -> None:
        """Push the library to the sync folder shortly after it changes.

        Debounced: adding ten songs to a playlist should write the file once,
        not ten times, and a sync client would otherwise see every intermediate
        state.

        Two seconds rather than five. The wait here is the largest single delay
        between changing something on this machine and seeing it on the phone -
        the transfer and the phone noticing the new file are both quicker than
        this was - and a burst of edits still arrives well inside it.
        """
        if sync_mod.sync_folder() is None:
            return
        if self._export_source:
            GLib.source_remove(self._export_source)
        self._export_source = GLib.timeout_add_seconds(2, self._run_export)

    def _run_export(self) -> bool:
        self._export_source = 0
        folder = sync_mod.sync_folder()
        if folder is not None:
            self._own_write_at = time.time()
            # Nudge Syncthing the moment the file is on disk. Left alone it
            # waits out its filesystem-watcher delay, which is five seconds of
            # nothing for a file we have just deliberately written. Silent and
            # optional: the folder backend has to keep working with Nextcloud,
            # Dropbox or a plain network share, none of which we can poke.
            tasks.run_async(lambda: sync_mod.export_library(self.store, folder),
                            lambda _result: syncthing.rescan_async(folder),
                            lambda exc: self.toast(f"Could not write sync file: {exc}"))
        return False

    # ------------------------------------------------- live updates from sync

    def watch_sync_file(self) -> None:
        """Pick up changes made on another device without a restart.

        Syncthing (or whatever carries the folder) rewrites the library file
        when a phone changes something. Watching it means a playlist edited on
        the phone appears here a second later, instead of waiting for the next
        launch.
        """
        self.splits.watch()
        if getattr(self, "_sync_monitor", None) is not None:
            self._sync_monitor.cancel()
            self._sync_monitor = None
        if getattr(self, "_handoff_monitor", None) is not None:
            self._handoff_monitor.cancel()
            self._handoff_monitor = None
        syncthing.forget()      # the folder may have moved between Syncthing shares
        folder = sync_mod.sync_folder()
        if folder is None or sync_mod.backend() != sync_mod.BACKEND_FOLDER:
            return
        target = Gio.File.new_for_path(str(folder / sync_mod.FILENAME))
        self._sync_monitor = target.monitor_file(Gio.FileMonitorFlags.NONE, None)
        self._sync_monitor.connect("changed", self._on_sync_file_changed)

        # What the phone is playing. Taking it over used to wait for play or
        # for the window to be clicked, so a pause on the phone showed up here
        # as "Nothing playing" until you guessed to do one of those. Now it
        # appears the moment Syncthing delivers it - while this machine is not
        # playing; when it is, its own session is the newer one.
        handoff = Gio.File.new_for_path(str(folder / session_mod.HANDOFF_FILE))
        self._handoff_monitor = handoff.monitor_file(Gio.FileMonitorFlags.NONE, None)
        self._handoff_monitor.connect("changed", self._on_handoff_changed)

    def _on_handoff_changed(self, _monitor, _file, _other, event) -> None:
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT,
                         Gio.FileMonitorEvent.CREATED):
            return
        if self._handoff_source:
            GLib.source_remove(self._handoff_source)
        self._handoff_source = GLib.timeout_add(1000, self._follow_handoff)

    def _follow_handoff(self) -> bool:
        self._handoff_source = 0
        self.player.follow_other_device(announce=True)
        return False

    def _on_sync_file_changed(self, _monitor, _file, _other, event) -> None:
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT,
                         Gio.FileMonitorEvent.CREATED):
            return
        # Our own export rewrites this file; reacting to it would be a loop.
        if time.time() - getattr(self, "_own_write_at", 0.0) < 8:
            return
        if self._sync_reload_source:
            GLib.source_remove(self._sync_reload_source)
        # A sync client can touch the file several times as it lands.
        self._sync_reload_source = GLib.timeout_add(1500, self._reload_from_sync)

    def _reload_from_sync(self) -> bool:
        self._sync_reload_source = 0

        def work():
            return sync_mod.import_library(self.store)

        def done(result):
            refresh, announce = sync_mod.reload_actions(result)
            if not refresh:
                return
            self.refresh_library(export=False)
            self._rewrite_saved()
            if announce:
                self.toast("Library updated from another device")

        tasks.run_async(work, done, lambda _exc: None)
        return False

    def make_song_row(self, track: dict, siblings: list[dict], position: int,
                      index: int | None = None, show_thumb: bool = True,
                      source: str | None = None) -> SongRow:
        row = SongRow(track, index=index, show_thumb=show_thumb)
        row.set_favourite(self.store.is_favourite(track["id"]))
        current = self.player.current
        row.set_now_playing(bool(current and current["id"] == track["id"]))
        row.connect("play-requested",
                    lambda _r: self.play_tracks(siblings, position, source=source))
        row.connect("favourite-toggled", lambda r: self._on_favourite(r))
        row.connect("menu-requested", lambda r: self._show_song_menu(r))
        return row

    def _sync_song_rows(self) -> None:
        """Mark whichever rows are the track now playing.

        Found by walking the pages: a list of weakrefs went dead with the rows
        still on screen, because PyGObject drops and re-creates a widget's
        Python wrapper (and holding them strongly kept every row forever)."""
        current = self.player.current
        current_id = current["id"] if current else None
        todo: list = [*self._pages.values(), *self._open_pages]
        while todo:
            widget = todo.pop()
            if isinstance(widget, SongRow):
                widget.set_now_playing(widget.track["id"] == current_id)
                continue
            child = widget.get_first_child()
            while child is not None:
                todo.append(child)
                child = child.get_next_sibling()

    def _on_favourite(self, row: SongRow) -> None:
        desired = row.favourite_button.get_active()
        current = self.store.is_favourite(row.track["id"])
        if desired == current:
            return  # programmatic sync, not a user click
        state = self.store.toggle_favourite(row.track)
        row.set_favourite(state)
        self.toast("Added to favourites" if state else "Removed from favourites")
        self._library.reload()

    def _show_song_menu(self, row: SongRow) -> None:
        track = row.track
        popover = Gtk.Popover()
        popover.set_parent(row)
        popover.set_position(Gtk.PositionType.LEFT)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(6)
        box.set_margin_end(6)

        def entry(label: str, icon: str, callback) -> None:
            button = Gtk.Button()
            content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            content.append(Gtk.Image.new_from_icon_name(icon))
            content.append(Gtk.Label(label=label, xalign=0.0))
            button.set_child(content)
            button.add_css_class("flat")
            button.connect("clicked", lambda _b: (popover.popdown(), callback()))
            box.append(button)

        entry("Play next", "media-skip-forward-symbolic", lambda: self._play_next(track))
        entry("Add to queue", "list-add-symbolic", lambda: self.enqueue([track]))
        entry("Add to playlist…", "view-list-bullet-symbolic",
              lambda: self.add_to_playlist([track]))
        entry("Start radio", "media-playlist-shuffle-symbolic", lambda: self._start_radio(track))
        entry("Copy link", "edit-copy-symbolic", lambda: self._copy_link(track))
        parent = splits_mod.parent_id(track)
        entry_ = self.splits.entry(parent) if parent else None
        if splits_mod.segment_of(track) or (entry_ and entry_.get("status") == splits_mod.NONE):
            entry("Edit songs…", "document-edit-symbolic",
                  lambda: self.edit_songs(parent, track))

        popover.set_child(box)
        popover.connect("closed", lambda p: p.unparent())
        popover.popup()

    def _start_radio(self, track: dict) -> None:
        self.toast("Starting radio…")

        def done(tracks):
            if not tracks:
                self.toast("No radio available for this song.")
                return
            self.play_tracks(tracks, 0, shuffle=False)

        tasks.run_async(lambda: self.api.radio_for(track), done,
                        lambda exc: self.toast(f"Radio failed: {exc}"))

    def _copy_link(self, track: dict) -> None:
        clipboard = Gdk.Display.get_default().get_clipboard()
        clipboard.set(api_mod.watch_url(track))
        self.toast("Link copied")

    # -------------------------------------------------- songs inside videos

    def _on_splits_working(self, video_id: str) -> None:
        current = self.player.current
        if video_id and current and splits_mod.parent_id(current) == video_id:
            self._toast_finding(current)

    def _on_splits_changed(self, video_id: str) -> None:
        entry = self.splits.entry(video_id)
        if entry is None:
            return
        if self.player.apply_splits(video_id, entry):
            current = self.player.current
            if current and splits_mod.parent_id(current) == video_id:
                count = len(entry.get("songs") or [])
                # Announced once, when found - not again after every edit.
                if count > 1 and not entry.get("edited"):
                    self.toast(f"{count} songs in “{entry.get('title', '')}”")
        self._rewrite_saved([video_id])

    def _rewrite_saved(self, video_ids: list[str] | None = None) -> None:
        """Bring playlists and favourites in line with videos' songs.

        All videos (``None``) after a start or a library import - another
        device may have put a whole video back - or the ones that just
        changed. One worker does them in turn: two rewriting the same
        playlist at once would each undo the other.
        """
        store = self.store
        entries = {vid: dict(e) for vid, e in self.splits.entries.items()
                   if (video_ids is None or vid in video_ids)
                   and e.get("status") in (splits_mod.DONE, splits_mod.NONE)}
        if not entries:
            return

        def work() -> bool:
            changed = False
            with self._rewrite_lock, store.bulk():
                for video_id, entry in entries.items():
                    for playlist_id in store.playlists_with_video(video_id):
                        new = _rewritten(store.playlist_tracks(playlist_id), video_id, entry)
                        if new is not None:
                            store.replace_playlist_tracks(playlist_id, new)
                            changed = True
                    favourites = store.favourites_with_video(video_id)
                    if favourites:
                        new = _rewritten(favourites, video_id, entry)
                        if new is not None:
                            store.replace_favourites([f["id"] for f in favourites], new,
                                                     max(f["added_at"] for f in favourites))
                            changed = True
            return changed

        def done(changed: bool) -> None:
            if changed:
                self.refresh_library()
            self._schedule_split_refresh()

        tasks.run_async(work, done, lambda exc: log.warning("could not update lists: %s", exc))

    def _apply_all_splits(self) -> bool:
        """At start: every video already split, applied to the queue and lists."""
        for video_id, entry in list(self.splits.entries.items()):
            if entry.get("status") in (splits_mod.DONE, splits_mod.NONE):
                self.player.apply_splits(video_id, entry)
        self._rewrite_saved()
        return False

    def _schedule_split_refresh(self) -> None:
        """Pages showing long videos re-draw once the songs settle."""
        if self._split_refresh_source:
            GLib.source_remove(self._split_refresh_source)
        self._split_refresh_source = GLib.timeout_add(800, self._refresh_split_pages)

    def _refresh_split_pages(self) -> bool:
        self._split_refresh_source = 0
        page = self._nav.get_visible_page()
        refresh = getattr(page, "refresh_songs", None)
        if callable(refresh):
            refresh()
        return False

    def import_spotify(self, text: str = "") -> None:
        from .import_ui import ImportDialog
        ImportDialog(self, text).present(self)

    def _on_text_dropped(self, _target, value, _x, _y) -> bool:
        from . import importer
        if isinstance(value, str) and importer.parse_link(value):
            self.import_spotify(value.strip())
            return True
        return False

    def edit_songs(self, video_id: str, track: dict | None = None) -> None:
        from .split_edit import SplitEditor
        entry = self.splits.entry(video_id)
        if entry is None:
            self.toast("Muzika has not looked at this video yet.")
            return
        SplitEditor(self, video_id, entry).present(self)

    # --------------------------------------------------------------- shortcuts

    def _install_shortcuts(self) -> None:
        actions = [
            ("shortcuts", lambda *_: self._show_shortcuts()),
            ("clear-cache", lambda *_: self._clear_cache()),
            ("sync-now", lambda *_: self.sync_library()),
            ("sync-folder", lambda *_: self.choose_sync_folder()),
            ("settings", lambda *_: self.show_settings()),
        ]
        for name, callback in actions:
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

        controller = Gtk.ShortcutController()
        controller.set_scope(Gtk.ShortcutScope.GLOBAL)

        def add(trigger: str, callback) -> None:
            controller.add_shortcut(Gtk.Shortcut.new(
                Gtk.ShortcutTrigger.parse_string(trigger),
                Gtk.CallbackAction.new(lambda *_a, cb=callback: (cb(), True)[1])))

        def add_typing_safe(trigger: str, callback) -> None:
            """A bare key must never beat the cursor in a text box.

            GTK does give the focused widget the key first, but a shortcut
            that steals the space bar mid-search is bad enough to be worth
            ruling out rather than relying on propagation order.
            """
            def guarded() -> None:
                focus = self.get_focus()
                if isinstance(focus, (Gtk.Text, Gtk.TextView)):
                    return
                callback()
            add(trigger, guarded)

        add("<Control>comma", self.show_settings)
        add("<Control>f", lambda: self.activate_destination("search"))
        add("<Control>h", lambda: self.activate_destination("home"))
        add("<Control>l", lambda: self.activate_destination("library"))
        add_typing_safe("space", self.player.toggle)
        add("<Control>Right", self.player.next)
        add("<Control>Left", self.player.previous)
        add("<Control>s", lambda: setattr(self.player, "shuffle", not self.player.shuffle))
        add("<Control>e", lambda: self.activate_destination("explore"))
        add("<Control>i", self.recognise_song)
        add("<Control>r", self._shortcut_cycle_repeat)
        add("<Control>d", self._shortcut_favourite)
        add("<Control>p", self._shortcut_add_to_playlist)
        add("<Control>n", lambda: self.sync_library())
        add_typing_safe("plus", lambda: self._nudge_volume(0.05))
        add_typing_safe("minus", lambda: self._nudge_volume(-0.05))
        add("Escape", self.go_back)
        self.add_controller(controller)

    def _shortcut_cycle_repeat(self) -> None:
        from .player import REPEAT_ALL, REPEAT_NONE, REPEAT_ONE
        order = [REPEAT_NONE, REPEAT_ALL, REPEAT_ONE]
        self.player.repeat = order[(order.index(self.player.repeat) + 1) % len(order)]

    def _shortcut_favourite(self) -> None:
        track = self.player.current
        if track is None:
            return
        state = self.store.toggle_favourite(track)
        self.refresh_library()
        self._schedule_export()
        self.toast("Added to favourites" if state else "Removed from favourites")

    def _shortcut_add_to_playlist(self) -> None:
        track = self.player.current
        if track is not None:
            self.add_to_playlist([track])

    def _nudge_volume(self, delta: float) -> None:
        self.player.volume = min(1.0, max(0.0, self.player.volume + delta))

    # -------------------------------------------------------------- settings

    def show_settings(self, page: str | None = None) -> None:
        from .settings import SettingsDialog
        dialog = SettingsDialog(self)
        if page:
            dialog.set_visible_page_name(page)
        dialog.present(self)

    # ----------------------------------------------------------- recognition

    def recognise_song(self) -> None:
        # Ctrl+I again while one is open would record twice.
        if self.get_visible_dialog() is None:
            from .recognise_ui import RecogniseDialog
            RecogniseDialog(self).present(self)

    def recognised_changed(self) -> None:
        self._search.refresh_recent()

    def search_for(self, query: str) -> None:
        self.activate_destination("search")
        self._search.search_for(query)

    # ------------------------------------------------------------------ sync

    def choose_sync_folder(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title("Choose a folder that Syncthing, Dropbox, Nextcloud "
                         "or OpenCloud already syncs")
        current = sync_mod.sync_folder()
        if current and current.exists():
            dialog.set_initial_folder(Gio.File.new_for_path(str(current)))

        def chosen(source, result):
            try:
                folder = source.select_folder_finish(result)
            except Exception:
                return  # dismissed
            if folder is None:
                return
            sync_mod.set_sync_folder(folder.get_path())
            self.toast(f"Sync folder set to {folder.get_basename()}")
            self.sync_library()

        dialog.select_folder(self, None, chosen)

    def sync_library(self, quiet: bool = False) -> None:
        if sync_mod.backend() == sync_mod.BACKEND_DROPBOX:
            from . import dropbox as dropbox_mod

            def work():
                return dropbox_mod.sync(self.store)
        else:
            folder = sync_mod.sync_folder()
            if folder is None:
                if not quiet:
                    self.toast("Choose a sync folder first")
                    self.show_settings()
                return

            def work():
                return sync_mod.sync(self.store, folder)

        def done(result):
            self.refresh_library()
            self._rewrite_saved()
            if quiet:
                return
            if not result.get("ok"):
                self.toast("Library exported (nothing to import yet)")
                return
            bits = []
            if result["playlists_added"]:
                bits.append(f"{result['playlists_added']} new playlists")
            if result["playlists_updated"]:
                bits.append(f"{result['playlists_updated']} updated")
            if result["favourites_added"]:
                bits.append(f"{result['favourites_added']} favourites")
            if result.get("library_added"):
                bits.append(f"{result['library_added']} saved items")
            self.toast("Synced · " + (", ".join(bits) if bits else "already up to date"))
            # Sync now just wrote the file; push it out rather than leaving it
            # for Syncthing's watcher delay.
            folder_now = sync_mod.sync_folder()
            if folder_now is not None:
                syncthing.rescan_async(folder_now)

        tasks.run_async(work, done,
                        lambda exc: None if quiet else self.toast(f"Sync failed: {exc}"))

    def _clear_cache(self) -> None:
        from .images import loader
        removed = loader.clear_disk_cache()
        self.api.clear_stream_cache()
        self.toast(f"Cleared {removed} cached images and the stream cache")

    def _show_shortcuts(self) -> None:
        rows = [
            ("Ctrl+F", "Search"), ("Ctrl+I", "Recognise a song"), ("Ctrl+H", "Home"), ("Ctrl+L", "Library"),
            ("Space", "Play / Pause"), ("Ctrl+→", "Next song"),
            ("Ctrl+←", "Previous song"), ("Ctrl+S", "Toggle shuffle"),
        ]
        group = Adw.PreferencesGroup()
        for keys, description in rows:
            row = Adw.ActionRow()
            row.set_title(description)
            label = Gtk.Label(label=keys)
            label.add_css_class("dim-label")
            label.add_css_class("numeric")
            row.add_suffix(label)
            group.add(row)

        page = Adw.PreferencesPage()
        page.add(group)
        dialog = Adw.PreferencesDialog()
        dialog.set_title("Keyboard Shortcuts")
        dialog.add(page)
        dialog.present(self)


def _safe(fetch, item):
    try:
        return fetch(item)
    except Exception as exc:  # noqa: BLE001 - one unreadable list must not sink the rest
        log.warning("could not read %s: %s", item.get("id"), exc)
        return None


def _rewritten(tracks: list[dict], video_id: str, entry: dict) -> list[dict] | None:
    """A saved list brought in line with a video's songs, and its songs
    swapped for the songs on their own where found. None when unchanged."""
    new = splits_mod.rewrite(tracks, video_id, entry) or tracks
    new = splits_mod.prefer_standalone(new, {video_id: entry})
    return None if [t.get("id") for t in new] == [t.get("id") for t in tracks] \
        and new == tracks else new
