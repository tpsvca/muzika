"""Playing songs inside a long video, through the real GStreamer player.

A song is a stretch of one stream. Moving to the next song of the same video
must not fetch anything or stop the pipeline (that is what makes a split mix
gapless), positions count from the song's own start, and a video whose songs
turn up while it plays becomes its songs without a break.
"""

from __future__ import annotations

import sys
import time
import wave
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gi  # noqa: E402

gi.require_version("Gst", "1.0")
from gi.repository import GLib, Gst  # noqa: E402

from muzika import session, splits, sync  # noqa: E402

Gst.init(None)
needs_gst = pytest.mark.skipif(Gst.ElementFactory.find("playbin3") is None,
                               reason="GStreamer playbin3 is not installed")

VID = "abcdefghijk"
ENTRY = {"status": splits.DONE, "title": "Long mix", "artist": "Band", "duration": 60,
         "songs": [{"start": 0, "end": 20000, "title": "One", "artist": "Band", "named_by": "chapter"},
                   {"start": 20000, "end": 40000, "title": "Two", "artist": "Band", "named_by": "chapter"},
                   {"start": 40000, "end": 60000, "title": "Three", "artist": "Band", "named_by": "chapter"}]}
WHOLE = {"kind": "video", "id": VID, "title": "Long mix", "subtitle": "Band", "duration": 60 * 25}
SONGS = splits.songs_as_tracks(WHOLE, ENTRY)
OTHER = {"kind": "song", "id": "zzzzzzzzzzz", "title": "Elsewhere", "subtitle": "X", "duration": 60}


class _Api:
    def __init__(self, uri: str) -> None:
        self.uri = uri
        self.fetched: list[str] = []

    def stream(self, track, retry_on_403: bool = True):
        self.fetched.append(splits.parent_id(track))
        return self.uri, {}

    def prefetch(self, _track):
        return None

    def forget_stream(self, _key):
        return None

    def radio(self, **_kwargs):
        return []


class _Store:
    def record_play(self, _track):
        return None


def _spin(until, seconds: float = 8.0) -> bool:
    context = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        context.iteration(False)
        if until():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture()
def player(tmp_path, monkeypatch):
    monkeypatch.setattr(sync, "CONFIG_DIR", tmp_path / "config")
    monkeypatch.setattr(sync, "CONFIG_FILE", tmp_path / "config" / "config.json")
    monkeypatch.setattr(session, "session_dir", tmp_path / "local")
    session._cache.update(key=None, text=None)
    clip = tmp_path / "mix.wav"
    with wave.open(str(clip), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * 8000 * 60)
    from muzika.player import Player
    made = Player(_Api(clip.as_uri()), _Store())
    yield made
    if made._handoff_source:
        GLib.source_remove(made._handoff_source)
        made._handoff_source = 0
    made._queue, made._order, made._cursor = [], [], -1
    made._bin.set_state(Gst.State.NULL)


def _settled(player) -> bool:
    return _spin(lambda: player._loaded and player._pending_seek_ns is None
                 and player._bin.get_state(0)[1] == Gst.State.PLAYING)


def _absolute(player) -> float:
    ok, position = player._bin.query_position(Gst.Format.TIME)
    return position / Gst.SECOND if ok else -1.0


@needs_gst
def test_a_song_starts_at_its_place_in_the_video_and_counts_from_zero(player):
    player.set_queue(SONGS, 1, shuffle=False)
    assert _settled(player)
    assert 19.5 <= _absolute(player) <= 21.5
    position, duration = player.position_duration()
    assert position < 1.5 * Gst.SECOND
    assert duration == 20 * Gst.SECOND


@needs_gst
def test_the_next_song_of_the_same_video_follows_on_without_a_new_fetch(player):
    player.set_queue(SONGS, 0, shuffle=False)
    assert _settled(player)
    player.seek(19 * Gst.SECOND)
    assert _spin(lambda: player.current["id"] == SONGS[1]["id"], seconds=6)
    assert player._api.fetched == [VID]
    assert player._loaded and _absolute(player) >= 19.5
    assert player.position_duration()[0] < 2 * Gst.SECOND


@needs_gst
def test_jumping_to_another_song_of_the_video_is_a_seek_not_a_fetch(player):
    player.set_queue(SONGS, 0, shuffle=False)
    assert _settled(player)
    player.jump_to(2)
    assert _spin(lambda: 39.5 <= _absolute(player) <= 42)
    assert player.current["title"] == "Three"
    assert player._api.fetched == [VID]
    player.previous()                       # within five seconds: the song before
    assert _spin(lambda: 19.5 <= _absolute(player) <= 22)
    assert player.current["title"] == "Two"


@needs_gst
def test_seeking_stays_inside_the_song(player):
    player.set_queue(SONGS, 1, shuffle=False)
    assert _settled(player)
    player.seek(5 * Gst.SECOND)
    assert _spin(lambda: 24.5 <= _absolute(player) <= 26.5)
    player.seek(50 * Gst.SECOND)            # past its end: held just inside it
    assert _spin(lambda: 39 <= _absolute(player) <= 40.5 or player.current["title"] == "Three")


@needs_gst
def test_a_video_from_elsewhere_after_the_mix_is_fetched_as_usual(player):
    player.set_queue([SONGS[2], OTHER], 0, shuffle=False)
    assert _settled(player)
    player.next(user=True)
    assert _settled(player)
    assert player._api.fetched == [VID, OTHER["id"]]
    assert player.position_duration()[1] > 50 * Gst.SECOND


@needs_gst
def test_songs_found_while_the_whole_video_plays_take_over_without_a_break(player):
    player.set_queue([OTHER, WHOLE, OTHER], 1, shuffle=False)
    assert _settled(player)
    player.seek(25 * Gst.SECOND)
    assert _spin(lambda: 24.5 <= _absolute(player) <= 26.5)
    assert player.apply_splits(VID, ENTRY)
    assert [t["id"] for t in player.queue] == [OTHER["id"], SONGS[0]["id"], SONGS[1]["id"],
                                               SONGS[2]["id"], OTHER["id"]]
    assert player.current["title"] == "Two"
    assert player._api.fetched == [VID]          # the stream was never touched
    position, duration = player.position_duration()
    assert 4 * Gst.SECOND <= position <= 7 * Gst.SECOND and duration == 20 * Gst.SECOND
    assert not player.apply_splits(VID, ENTRY)   # second time: nothing to do


def test_songs_found_for_a_video_waiting_in_the_queue_replace_it(player):
    player._queue = [OTHER, WHOLE]
    player._order = [0, 1]
    player._cursor = 0
    assert player.apply_splits(VID, ENTRY)
    assert [player.queue[i]["title"] for i in range(len(player.queue))] == ["Elsewhere", "One", "Two", "Three"]
    assert player.current["id"] == OTHER["id"]


@needs_gst
def test_rapid_skips_stay_in_the_stream_and_never_bounce_back(player):
    """Previous right after a jump, while the jump's seek is still in flight:
    the stale position must not look like the earlier song ending."""
    player.set_queue(SONGS, 0, shuffle=False)
    assert _settled(player)
    player.jump_to(2)
    player.previous()                       # immediately, no settling
    player.previous()
    assert player.current["title"] == "One"
    assert _spin(lambda: 0 <= _absolute(player) <= 2.5)
    _spin(lambda: False, seconds=1.5)
    assert player.current["title"] == "One"
    assert player._api.fetched == [VID]
    assert player.position_duration()[0] < 4 * Gst.SECOND


@needs_gst
def test_a_seek_while_the_first_song_is_still_loading_is_not_lost(player):
    player.set_queue(SONGS, 1, shuffle=False)
    assert _spin(lambda: player._loaded)
    player.seek(10 * Gst.SECOND)            # before or during preroll
    assert _spin(lambda: 29.0 <= _absolute(player) <= 32.0)
    assert player.current["title"] == "Two"
    assert 9 * Gst.SECOND <= player.position_duration()[0] <= 12 * Gst.SECOND


@needs_gst
def test_seeking_backwards_within_a_song_does_not_end_it(player):
    player.set_queue(SONGS, 1, shuffle=False)
    assert _settled(player)
    player.seek(19 * Gst.SECOND)
    _spin(lambda: False, seconds=0.4)
    player.seek(2 * Gst.SECOND)
    _spin(lambda: False, seconds=1.5)
    assert player.current["title"] == "Two"
    assert 2 * Gst.SECOND <= player.position_duration()[0] <= 5 * Gst.SECOND


VID_B, VID_C = "bbbbbbbbbbb", "ccccccccccc"


def _whole(vid):
    return dict(WHOLE, id=vid, title=f"Mix {vid[0]}")


def _entry_for(vid, names):
    songs = [{"start": n * 20000, "end": (n + 1) * 20000, "title": name, "artist": "Band",
              "named_by": None} for n, name in enumerate(names)]
    return dict(ENTRY, songs=songs, title=f"Mix {vid[0]}")


def test_songs_arriving_out_of_order_leave_the_queue_exactly_like_the_page(player):
    """Videos analysed one by one while the playlist plays, in any order,
    with one that fails and one whose names arrive after its songs."""
    short = dict(OTHER)
    original = [_whole(VID), short, _whole(VID_B), _whole(VID_C)]
    player._queue, player._order, player._cursor = list(original), [0, 1, 2, 3], 0
    entries = {}

    def arrive(vid, entry):
        entries[vid] = entry
        player.apply_splits(vid, entry)

    arrive(VID_C, _entry_for(VID_C, ["c1", "c2"]))
    arrive(VID, _entry_for(VID, ["Part 1", "Part 2", "Part 3"]))       # early, unnamed
    assert player.current["id"] == splits.song_id(VID, 0)
    arrive(VID_B, {"status": splits.FAILED, "songs": [], "updated_at": 1.0})
    arrive(VID, _entry_for(VID, ["a1", "a2", "a3"]))                    # named
    page = splits.expand(original, entries)
    assert [t["id"] for t in player.queue] == [t["id"] for t in page]
    assert [player.queue[i]["title"] for i in player._order] == [t["title"] for t in page]
    assert player.current["title"] == "a1"


@needs_gst
def test_a_video_that_cannot_be_streamed_is_skipped_whole(player):
    failing = {"stream_calls": 0}
    real = player._api.stream

    def stream(track, retry_on_403=True):
        if splits.parent_id(track) == VID:
            failing["stream_calls"] += 1
            raise RuntimeError("HTTP Error 403: Forbidden")
        return real(track)
    player._api.stream = stream
    player.set_queue(SONGS + [OTHER], 0, shuffle=False)
    assert _spin(lambda: player.current["id"] == OTHER["id"] and player._loaded, seconds=8)
    assert failing["stream_calls"] == 1          # not once per song


class _Cache:
    """Stands in for the audio cache: one file on disk, and the wishes."""

    def __init__(self, files: dict[str, Path]) -> None:
        self.files = files
        self.wishes: list[list[str]] = []

    def path(self, video_id):
        return self.files.get(video_id)

    def has(self, video_id):
        return video_id in self.files

    def want(self, ids):
        self.wishes.append(list(ids))


@needs_gst
def test_a_buffered_song_plays_from_disk_without_looking_anything_up(player, tmp_path):
    clip = Path(player._api.uri.replace("file://", ""))
    player._cache = _Cache({"zzzzzzzzzzz": clip})
    player.set_queue([OTHER], 0, shuffle=False)
    assert _settled(player)
    assert player._api.fetched == []
    assert player._bin.get_property("current-uri").startswith("file://")


@needs_gst
def test_the_next_three_songs_are_asked_for_and_a_mix_counts_once(player):
    player._cache = _Cache({})
    a, b, c, d = ({"kind": "song", "id": f"{x * 11}", "title": x, "duration": 60} for x in "abcd")
    player.set_queue([OTHER, SONGS[0], SONGS[1], a, b, c, d], 0, shuffle=False)
    assert _settled(player)
    # What is playing, then the next three: two songs of one mix (one file) and a.
    assert player._cache.wishes[-1] == ["zzzzzzzzzzz", VID, "aaaaaaaaaaa"]
    player.next(user=True)
    assert _spin(lambda: player.current["id"] == SONGS[0]["id"] and player._loaded)
    assert player._cache.wishes[-1] == [VID, "aaaaaaaaaaa", "bbbbbbbbbbb"]
