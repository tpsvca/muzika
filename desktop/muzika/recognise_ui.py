"""The "Recognise a song" dialog: listen, ask, and offer to play what it was."""

from __future__ import annotations

import logging
import threading
import time

from gi.repository import Adw, GLib, Gst, Gtk

from . import importer, recognise, tasks
from . import sync as sync_mod
from .widgets import Thumb, escape

log = logging.getLogger(__name__)

MICROPHONE, COMPUTER = "microphone", "computer"
DEVICES = {MICROPHONE: None, COMPUTER: "@DEFAULT_MONITOR@"}


class Recorder:
    """Sound from the microphone, or from whatever this computer is playing."""

    def __init__(self, source: str, seconds: float, on_error):
        self._want = int(seconds * recognise.RATE) * 2
        self._data = bytearray()
        self._on_error = on_error
        self._stopped = False
        Gst.init(None)
        device = DEVICES[source]
        self._pipe = Gst.parse_launch(
            "pulsesrc name=src ! audioconvert ! audioresample ! "
            f"audio/x-raw,format=S16LE,channels=1,rate={recognise.RATE} ! "
            "appsink name=sink emit-signals=true sync=false")
        if device:
            self._pipe.get_by_name("src").set_property("device", device)
        self._sink = self._pipe.get_by_name("sink")
        self._handler = self._sink.connect("new-sample", self._sample)
        self._bus = self._pipe.get_bus()
        self._bus.add_signal_watch()
        self._bus_handler = self._bus.connect("message::error", self._error)

    def start(self) -> None:
        self._pipe.set_state(Gst.State.PLAYING)

    def heard(self, seconds: float) -> bytes | None:
        """Everything so far, once it is that long. None until then."""
        if len(self._data) < min(int(seconds * recognise.RATE) * 2, self._want):
            return None
        return bytes(self._data[:self._want])

    def _sample(self, sink) -> Gst.FlowReturn:      # on GStreamer's thread
        sample = sink.emit("pull-sample")
        if sample is None or self._stopped:
            return Gst.FlowReturn.EOS
        buffer = sample.get_buffer()
        self._data += buffer.extract_dup(0, buffer.get_size())
        if len(self._data) >= self._want:
            GLib.idle_add(self._finish)
            return Gst.FlowReturn.EOS
        return Gst.FlowReturn.OK

    def _finish(self) -> bool:
        if not self._stopped:
            self.stop()
        return False

    def _error(self, _bus, message) -> None:
        problem, detail = message.parse_error()
        log.warning("could not record: %s (%s)", problem.message, detail)
        if not self._stopped:
            failed = self._on_error
            self.stop()
            failed(problem.message)

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._pipe.set_state(Gst.State.NULL)
        self._sink.disconnect(self._handler)
        self._bus.disconnect(self._bus_handler)
        self._bus.remove_signal_watch()
        self._on_error = None


class RecogniseDialog(Adw.Dialog):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx
        self._recorder: Recorder | None = None
        self._pcm: bytes | None = None
        self._started = 0.0
        self._longer = 0
        self._cancel = threading.Event()
        self._paused_player = False
        self._source = sync_mod.get("recognise_source") or MICROPHONE
        if self._source not in DEVICES:
            self._source = MICROPHONE

        self.set_title("Recognise a Song")
        self.set_content_width(420)
        self.set_content_height(470)
        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self._slot = Adw.Bin(vexpand=True)
        view.set_content(self._slot)
        self.set_child(view)
        self.connect("closed", self._on_closed)
        self.listen()

    # ------------------------------------------------------------ listening

    def _new_attempt(self) -> threading.Event:
        """Whatever the last attempt still has under way no longer counts."""
        self._cancel.set()
        self._cancel = threading.Event()
        self._stop_recording()
        return self._cancel

    def _stop_recording(self) -> None:
        if self._longer:
            GLib.source_remove(self._longer)
            self._longer = 0
        if self._recorder is not None:
            self._recorder.stop()
            self._recorder = None

    def listen(self) -> None:
        cancel = self._new_attempt()
        self._pcm = None
        # Muzika's own music would be all the microphone hears.
        if self._source == MICROPHONE and self.ctx.player.playing:
            self.ctx.player.pause()
            self._paused_player = True
        self._show_listening()
        try:
            self._recorder = Recorder(self._source, recognise.LISTEN_S, self._cannot_record)
        except GLib.Error as exc:
            self._cannot_record(exc.message)
            return
        self._started = time.monotonic()
        self._recorder.start()
        self._longer = GLib.timeout_add(
            int((recognise.EARLY_S[-1] + 1) * 1000), self._listening_longer)
        recorder = self._recorder

        def heard(seconds):
            while not cancel.wait(0.05):
                pcm = recorder.heard(seconds)
                if pcm is not None:
                    return pcm
            return None

        def full(pcm):
            def show():
                if not cancel.is_set():
                    self._stop_recording()
                    self._pcm = pcm
                    self._show_working("Looking It Up…")
                return False
            GLib.idle_add(show)

        self._identify(cancel, lambda key, waiting: recognise.listen(
            heard, key, cancel, full, waiting))

    def _listening_longer(self) -> bool:
        self._longer = 0
        self._hint.set_label("Not sure yet, listening a little longer…")
        return GLib.SOURCE_REMOVE

    def _cannot_record(self, _why: str) -> None:
        self._new_attempt()
        self._message("microphone-sensitivity-muted-symbolic", "Could Not Listen",
                      "Muzika could not open the sound input. Check it in the "
                      "system's Sound settings.", ("Try Again", self.listen))

    # --------------------------------------------------------------- asking

    def ask(self) -> None:
        """Also what "Ask Again" does: the same recording, a new request."""
        cancel = self._new_attempt()
        pcm = self._pcm
        self._show_working("Looking It Up…")
        self._identify(cancel, lambda key, waiting: recognise.identify(
            pcm, key, cancel, waiting))

    def _identify(self, cancel: threading.Event, ask) -> None:
        """Run `ask(key, waiting)` off the main thread and show what it finds."""
        key = sync_mod.get("audd_key") or ""
        api = self.ctx.api

        def waiting():
            GLib.idle_add(lambda: (not cancel.is_set() and self._show_working(
                "Shazam Is Busy", "Trying once more in a moment…"), False)[1])

        def named(hit):
            """The name at once; finding it on YouTube Music takes a moment more."""
            if not cancel.is_set():
                self._stop_recording()
                self._show_working(hit["title"], hit["artist"])
            return False

        def work():
            recognise.user_waiting.set()
            try:
                hit = ask(key, waiting)
            finally:
                recognise.user_waiting.clear()
            if hit is None or cancel.is_set():
                return hit, None
            GLib.idle_add(named, hit)
            try:
                found, _quality = importer.match_row(
                    api, {"title": hit["title"], "artist": hit["artist"], "duration": 0})
            except Exception as exc:  # noqa: BLE001 - the name is still worth showing
                log.info("could not look up %s: %s", hit["title"], exc)
                found = None
            return hit, found

        def done(result):
            if not cancel.is_set():
                self._show_result(*result)

        def failed(exc):
            if not cancel.is_set():
                self._show_problem(exc)

        tasks.run_async(work, done, failed)

    def _show_problem(self, exc: Exception) -> None:
        again = ("Ask Again", self.ask)
        if isinstance(exc, recognise.Silent):
            where = ("The microphone picked up no sound. It may be muted."
                     if self._source == MICROPHONE else "Nothing is playing on this computer.")
            self._message("microphone-sensitivity-muted-symbolic", "Heard Nothing", where,
                          ("Try Again", self.listen))
        elif isinstance(exc, recognise.Busy):
            has_key = bool(sync_mod.get("audd_key"))
            self._message("content-loading-symbolic", "Shazam Is Busy",
                          "It has had too many requests from this connection. The sound "
                          "is kept, so you can ask again without the song playing.",
                          again, None if has_key else ("Set Up a Backup…", self._open_settings))
        elif isinstance(exc, recognise.AuddError):
            self._message("dialog-warning-symbolic", "Shazam Is Busy",
                          f"{exc}", again, ("Open Settings…", self._open_settings))
        elif isinstance(exc, recognise.Offline):
            self._message("network-offline-symbolic", "No Connection",
                          "The sound is kept, so you can ask again once you are online.", again)
        elif isinstance(exc, recognise.NotInstalled):
            self._message("dialog-warning-symbolic", "Recognition Is Not Installed",
                          "Run Muzika's install.sh again to add it. With an AudD token in "
                          "Settings it works without.", ("Open Settings…", self._open_settings))
        else:
            self._message("dialog-warning-symbolic", "Something Went Wrong", str(exc), again)

    def _open_settings(self) -> None:
        window = self.ctx
        self.close()
        window.show_settings("recognition")

    # ---------------------------------------------------------------- views

    def _box(self, spacing: int = 12) -> Gtk.Box:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing,
                      valign=Gtk.Align.CENTER)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(24)
        return box

    @staticmethod
    def _label(text: str, *classes: str) -> Gtk.Label:
        label = Gtk.Label(label=text, wrap=True, justify=Gtk.Justification.CENTER)
        for name in classes:
            label.add_css_class(name)
        return label

    @staticmethod
    def _button(label: str, callback, *classes: str) -> Gtk.Button:
        button = Gtk.Button(label=label, halign=Gtk.Align.CENTER)
        button.add_css_class("pill")
        for name in classes:
            button.add_css_class(name)
        button.connect("clicked", lambda *_: callback())
        return button

    def _show_listening(self) -> None:
        box = self._box(18)
        switch = Gtk.Box(halign=Gtk.Align.CENTER)
        switch.add_css_class("linked")
        first = None
        for name, label in ((MICROPHONE, "Microphone"), (COMPUTER, "This Computer")):
            button = Gtk.ToggleButton(label=label, active=name == self._source)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.connect("toggled", self._on_source, name)
            switch.append(button)
        box.append(switch)
        icon = Gtk.Image(icon_name="audio-input-microphone-symbolic", pixel_size=48,
                         halign=Gtk.Align.CENTER)
        icon.add_css_class("listening")
        box.append(icon)
        box.append(self._label("Listening…", "title-2"))
        self._hint = self._label(
            "Usually takes a few seconds" if self._source == MICROPHONE
            else "Hears whatever this computer is playing", "dim-label")
        box.append(self._hint)
        self._slot.set_child(box)

    def _on_source(self, button: Gtk.ToggleButton, name: str) -> None:
        if button.get_active() and name != self._source:
            self._source = name
            sync_mod.put("recognise_source", name)
            GLib.idle_add(lambda: (self.listen(), False)[1])

    def _show_working(self, title: str, detail: str = "") -> None:
        box = self._box(18)
        box.append(Adw.Spinner(width_request=48, height_request=48, halign=Gtk.Align.CENTER))
        box.append(self._label(title, "title-2"))
        if detail:
            box.append(self._label(detail, "dim-label"))
        self._slot.set_child(box)

    def _message(self, icon: str, title: str, text: str, main, other=None) -> None:
        page = Adw.StatusPage(icon_name=icon, title=title, description=escape(text))
        page.add_css_class("compact")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.append(self._button(main[0], main[1], "suggested-action"))
        if other:
            box.append(self._button(*other))
        page.set_child(box)
        self._slot.set_child(page)

    def _show_result(self, hit: dict | None, track: dict | None) -> None:
        if hit is None:
            self._message("system-search-symbolic", "No Match",
                          "Move closer to the music, or try a part with singing. Live "
                          "versions and AI-made songs are often unknown.",
                          ("Try Again", self.listen))
            return
        box = self._box()
        shown = track or {"title": hit["title"], "subtitle": hit["artist"], "thumb": hit["thumb"]}
        thumb = Thumb(160)
        thumb.set_halign(Gtk.Align.CENTER)
        thumb.set_url(shown.get("thumb") or hit["thumb"])
        box.append(thumb)
        box.append(self._label(hit["title"], "title-2"))
        box.append(self._label(hit["artist"], "dim-label"))
        if track is None:
            box.append(self._label("Not found on YouTube Music.", "dim-label"))
            box.append(self._button("Search For It", lambda: self._search(hit), "suggested-action"))
            self._slot.set_child(box)
            return

        self.ctx.store.record_recognised(track)
        self.ctx.recognised_changed()
        plays = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        plays.append(self._button("Play", lambda: self._play(track), "suggested-action"))
        if recognise.spot(hit, track, time.monotonic() - self._started) is not None:
            plays.append(self._button("Play From Here", lambda: self._play(
                track, recognise.spot(hit, track, time.monotonic() - self._started))))
        box.append(plays)
        saves = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER)
        favourite = Gtk.ToggleButton(label="Favourite",
                                     active=self.ctx.store.is_favourite(track["id"]))
        favourite.add_css_class("pill")
        favourite.connect("toggled", lambda b: self._favourite(track, b.get_active()))
        saves.append(favourite)
        saves.append(self._button("Playlist…", lambda: self._to_playlist(track)))
        box.append(saves)
        self._slot.set_child(box)

    # -------------------------------------------------------------- actions

    def _play(self, track: dict, at_s: float | None = None) -> None:
        ctx = self.ctx
        self._paused_player = False         # this plays instead
        self.close()
        ctx.play_tracks([track], 0, shuffle=False, source="search")
        if at_s:
            ctx.player.seek(int(at_s * Gst.SECOND))

    def _favourite(self, track: dict, wanted: bool) -> None:
        if self.ctx.store.is_favourite(track["id"]) != wanted:
            self.ctx.store.toggle_favourite(track)
            self.ctx.refresh_library()

    def _to_playlist(self, track: dict) -> None:
        ctx = self.ctx
        self.close()
        ctx.add_to_playlist([track])

    def _search(self, hit: dict) -> None:
        ctx = self.ctx
        self.close()
        ctx.search_for(f"{hit['artist']} {hit['title']}".strip())

    def _on_closed(self, *_args) -> None:
        self._cancel.set()
        self._stop_recording()
        self._pcm = None
        self._slot.set_child(None)      # its buttons hold on to this dialog
        if self._paused_player:
            self._paused_player = False
            self.ctx.player.play()
