"""Correcting the songs found inside a long video: rename, join, split here.

Detection is never perfect - a pause inside a song looks like a gap between
two, and two crossfaded songs look like one. Every correction is stored as an
edit, which detection never overwrites, and travels to the phone with the rest
of muzika-splits.json.
"""

from __future__ import annotations

from gi.repository import Adw, Gst, Gtk

from . import splits
from .widgets import escape

METHOD_LABEL = {
    splits.CHAPTERS: "from the video's chapters",
    splits.DESCRIPTION: "from the tracklist in the description",
    splits.ALBUM: "from the album's track lengths",
    splits.SILENCE: "from the silences between songs",
    splits.EDITED: "corrected by you",
}


def format_duration(seconds: int) -> str:
    """m:ss or h:mm:ss, and 0:00 for the very start (never blank)."""
    seconds = max(0, int(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


class SplitEditor(Adw.Dialog):
    def __init__(self, ctx, video_id: str, entry: dict):
        super().__init__()
        self.ctx = ctx
        self._vid = video_id
        self._entry = entry
        self.set_title("Songs")
        self.set_content_width(560)
        self.set_content_height(640)

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        self._body = Adw.Bin()
        scrolled = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scrolled.set_child(self._body)
        view.set_content(scrolled)
        self.set_child(view)

        self._handler = ctx.splits.connect("changed", self._on_changed)
        self.connect("closed", lambda *_: ctx.splits.disconnect(self._handler))
        self._build()

    def _on_changed(self, _service, video_id: str) -> None:
        if video_id == self._vid:
            self._entry = self.ctx.splits.entry(video_id) or self._entry
            self._build()

    # ------------------------------------------------------------------ view

    def _build(self) -> None:
        entry = self._entry
        songs = entry.get("songs") or []
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(18)

        group = Adw.PreferencesGroup()
        group.set_title(escape(entry.get("title") or "Long video"))
        how = METHOD_LABEL.get(entry.get("method"), "")
        count = len(songs) if entry.get("status") == splits.DONE else 1
        group.set_description(
            f"{count} song{'s' if count != 1 else ''}{' · ' + how if how else ''}. "
            "Type “Artist - Title” to set the artist too; press Enter to save.")

        if entry.get("status") == splits.DONE:
            for n, song in enumerate(songs):
                group.add(self._song_row(n, song, last=n == len(songs) - 1))
        else:
            row = Adw.ActionRow(title="Played as one song",
                                subtitle="No breaks were found, or all songs were joined.")
            group.add(row)
        box.append(group)

        actions = Adw.PreferencesGroup()
        split_row = Adw.ActionRow(title="Split here")
        at = self._playing_at()
        if at is None:
            split_row.set_subtitle("Play this video, pause where a new song starts, then come back.")
        else:
            split_row.set_subtitle(f"Start a new song at {format_duration(at // 1000)} in the video")
        split_button = Gtk.Button(label="Split", valign=Gtk.Align.CENTER)
        split_button.set_sensitive(at is not None)
        split_button.connect("clicked", lambda _b: self._split_here())
        split_row.add_suffix(split_button)
        actions.add(split_row)

        again = Adw.ActionRow(title="Find the songs again",
                              subtitle="Forget your corrections and look at the video afresh.")
        again_button = Gtk.Button(label="Start over", valign=Gtk.Align.CENTER)
        again_button.add_css_class("destructive-action")
        again_button.connect("clicked", lambda _b: self._start_over())
        again.add_suffix(again_button)
        actions.add(again)
        box.append(actions)
        self._body.set_child(box)

    def _song_row(self, n: int, song: dict, last: bool) -> Gtk.Widget:
        start, end = song["start"] // 1000, song["end"] // 1000
        row = Adw.EntryRow()
        row.set_title(escape(f"{n + 1} · {format_duration(start)} – {format_duration(end)}"
                      f" · {song.get('artist') or ''}"))
        row.set_text(song.get("title") or "")
        row.set_show_apply_button(True)
        row.connect("apply", lambda r, i=n: self._rename(i, r.get_text()))

        play = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        play.set_valign(Gtk.Align.CENTER)
        play.add_css_class("flat")
        play.set_tooltip_text("Play from this song")
        play.connect("clicked", lambda _b, i=n: self._play_from(i))
        row.add_suffix(play)

        join = Gtk.Button.new_from_icon_name("go-down-symbolic")
        join.set_valign(Gtk.Align.CENTER)
        join.add_css_class("flat")
        join.set_tooltip_text("Join with the next song")
        join.set_sensitive(not last)
        join.connect("clicked", lambda _b, i=n: self._apply(splits.join_next(self._entry, i)))
        row.add_suffix(join)
        return row

    # --------------------------------------------------------------- actions

    def _apply(self, entry: dict) -> None:
        if entry is self._entry:
            return
        self.ctx.splits.update(self._vid, entry)

    def _rename(self, index: int, text: str) -> None:
        title, artist = splits.split_artist(text.strip(), "")
        self._apply(splits.rename(self._entry, index, title, artist or None))

    def _playing_at(self) -> int | None:
        """Where in the whole video playback is, if this video is playing."""
        current = self.ctx.player.current
        if not current or splits.parent_id(current) != self._vid:
            return None
        position, _ = self.ctx.player.position_duration()
        seg = splits.segment_of(current)
        return (seg[1] if seg else 0) + position // Gst.MSECOND

    def _split_here(self) -> None:
        at = self._playing_at()
        if at is None:
            return
        if self._entry.get("status") != splits.DONE:
            whole = {"start": 0, "end": int(self._entry.get("duration") or 0) * 1000,
                     "title": self._entry.get("title") or "Part 1",
                     "artist": self._entry.get("artist") or "", "named_by": None}
            base = dict(self._entry, status=splits.DONE, songs=[whole])
        else:
            base = self._entry
        new = splits.split_at(base, at)
        if new is base:
            self.ctx.toast("Too close to the start or end of a song to split there")
            return
        self._apply(new)

    def _play_from(self, index: int) -> None:
        video = splits.video_track(self._vid, self._entry)
        songs = splits.songs_as_tracks(video, self._entry)
        if songs:
            self.ctx.play_tracks(songs, index, shuffle=False)

    def _start_over(self) -> None:
        self.ctx.splits.redetect(self._vid)
        self.ctx.toast("Looking at the video again…")
        self.close()
