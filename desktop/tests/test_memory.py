"""Closed pages and dropped rows are freed.

A handler that refers to a widget, connected to one of its own children or to
the player, is a reference cycle through GTK's C side that Python's collector
cannot see. Every song row and every closed page used to stay in memory: the
desktop reached 1.6 GB after 37 hours (2026-12-16).

Widget tests, so they need GTK and skip where it is absent.
"""

from __future__ import annotations

import gc
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

gi = pytest.importorskip("gi")
try:
    gi.require_version("Adw", "1")
    gi.require_version("Gtk", "4.0")
    from gi.repository import Adw, GObject, Gtk
except (ValueError, ImportError) as exc:  # pragma: no cover - depends on the host
    pytest.skip(f"GTK4/libadwaita unavailable: {exc}", allow_module_level=True)

Adw.init()

from muzika.pages import BasePage  # noqa: E402
from muzika.widgets import SongRow  # noqa: E402

TRACK = {"id": "abc", "kind": "song", "title": "Title", "subtitle": "Artist",
         "duration": 200, "thumb": None}


class FakePlayer(GObject.Object):
    __gsignals__ = {
        "track-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }


class Ctx:
    def __init__(self) -> None:
        self.player = FakePlayer()

    def add_sidebar_button(self, _header) -> None:
        pass


class Page(BasePage):
    """Wired the way the playlist and album pages are."""

    def __init__(self, ctx) -> None:
        super().__init__(ctx, "Page")
        self.track_changes = 0
        self.clicks = 0
        header_button = Gtk.Button()
        self.hook(header_button, "clicked", lambda _b: self._clicked())
        self._header.pack_end(header_button)
        self.hook(ctx.player, "track-changed", lambda *_: self._track_changed())
        self.render()

    def render(self) -> None:
        box = Gtk.Box()
        for _ in range(3):
            button = Gtk.Button()
            self.hook(button, "clicked", lambda _b: self._clicked())
            box.append(button)
        box.append(SongRow(dict(TRACK)))
        self.show_content(box)

    def _clicked(self) -> None:
        self.clicks += 1

    def _track_changed(self) -> None:
        self.track_changes += 1


def finalized(obj: GObject.Object) -> list:
    """A flag set when GTK frees the C object (a Python weakref is no use:
    PyGObject may drop a wrapper while the widget lives on)."""
    gone: list = []
    obj.weak_ref(lambda: gone.append(True))
    return gone


def test_dropped_song_row_is_freed():
    box = Gtk.Box()
    row = SongRow(dict(TRACK))
    box.append(row)
    gone = finalized(row)
    box.remove(row)
    del row
    gc.collect()
    assert gone


def test_song_row_relays_its_signals_after_python_lets_go():
    """GTK keeps the row; Python holds nothing. Clicks must still arrive."""
    box = Gtk.Box()
    box.append(SongRow(dict(TRACK)))
    gc.collect()
    row = box.get_first_child()
    assert isinstance(row, SongRow) and row.track["id"] == "abc"
    seen = []
    row.connect("play-requested", lambda _r: seen.append("play"))
    row.connect("favourite-toggled", lambda _r: seen.append("favourite"))
    row.emit("activated")
    row.favourite_button.set_active(True)
    assert seen == ["play", "favourite"]


def test_released_page_is_freed_and_stops_listening():
    ctx = Ctx()
    page = Page(ctx)
    ctx.player.emit("track-changed")
    assert page.track_changes == 1
    gone = finalized(page)
    page.release()
    del page
    gc.collect()
    assert gone
    ctx.player.emit("track-changed")  # nothing left connected to call


def test_page_kept_without_release():
    """What release() is for: the player's handler keeps the page alive."""
    ctx = Ctx()
    page = Page(ctx)
    gone = finalized(page)
    del page
    gc.collect()
    assert not gone
    ctx.player.emit("track-changed")


def test_redrawn_content_drops_only_the_old_widgets_handlers():
    ctx = Ctx()
    page = Page(ctx)
    before = len(page._hooks)           # header 1 + player 1 + content 3
    page.render()
    page.render()
    assert len(page._hooks) == before   # old content's 3 dropped each time
    ctx.player.emit("track-changed")
    assert page.track_changes == 1      # the player hook survived the redraws
    page.release()
