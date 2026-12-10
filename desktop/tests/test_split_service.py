"""The split service: requests, detection results, edits and the sync file.

A fake detector stands in for yt-dlp and ffmpeg; the sync folder is a temporary
one, never the real ~/Muzika-Sync.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gi.repository import GLib  # noqa: E402

from muzika import db, split_service, splits, sync, syncthing  # noqa: E402

VID = "t1LCPRwtycY"
LONG = {"kind": "song", "id": VID, "title": "Rock 'n' Rebels", "subtitle": "Ain't No Limits",
        "duration": 3743, "thumb": None}


def _entry(n=3, **extra):
    step = 3743000 // n
    songs = [{"start": i * step, "end": (i + 1) * step if i < n - 1 else 3743000,
              "title": f"Song {i + 1}", "artist": "Ain't No Limits", "named_by": "album"}
             for i in range(n)]
    return dict({"status": splits.DONE, "method": splits.ALBUM, "songs": songs,
                 "title": LONG["title"], "artist": LONG["subtitle"], "duration": 3743,
                 "thumb": None, "updated_at": time.time()}, **extra)


def _spin(until, seconds=5.0):
    context = GLib.MainContext.default()
    deadline = time.time() + seconds
    while time.time() < deadline and not until():
        context.iteration(False)
        time.sleep(0.005)
    return until()


@pytest.fixture()
def folder(tmp_path, monkeypatch):
    sync_dir = tmp_path / "Muzika-Sync"
    sync_dir.mkdir()
    config = {"sync_folder": str(sync_dir), "device_name": "testbox"}
    monkeypatch.setattr(sync, "load_config", lambda: dict(config))
    monkeypatch.setattr(sync, "save_config", lambda c: config.update(c))
    monkeypatch.setattr(sync, "sync_folder", lambda: sync_dir)
    monkeypatch.setattr(sync, "backend", lambda: sync.BACKEND_FOLDER)
    monkeypatch.setattr(syncthing, "rescan_async", lambda _p: None)
    return sync_dir


def _service(tmp_path, detector, aligner=None, quick=None, matcher=None):
    # Never the real aligner, quick look or song lookup: they go online.
    return split_service.SplitService(
        local_file=tmp_path / "splits.json", detector=detector,
        aligner=aligner or (lambda _vid, entry: dict(entry, aligned=True)),
        quick=quick, matcher=matcher)


class _UseStore:
    def __init__(self, in_use):
        self._in_use = set(in_use)

    def long_tracks(self, _seconds):
        return []

    def videos_in_use(self):
        return self._in_use


def test_a_long_video_is_looked_at_once_and_expands_into_its_songs(tmp_path, folder):
    calls = []
    service = _service(tmp_path, lambda video: (calls.append(video["id"]), _entry())[1])
    changed = []
    service.connect("changed", lambda _s, vid: changed.append(vid))

    tracks, start = service.expand([{"id": "shortsong00", "duration": 200}, LONG], 1)
    assert [t["id"] for t in tracks] == ["shortsong00", VID] and start == 1
    assert _spin(lambda: changed == [VID])
    tracks, start = service.expand([{"id": "shortsong00", "duration": 200}, LONG], 1)
    assert [t["id"] for t in tracks][1:] == [splits.song_id(VID, s["start"]) for s in _entry()["songs"]]
    assert start == 1
    service.expand([LONG])
    _spin(lambda: False, 0.2)
    assert calls == [VID]


def test_the_result_reaches_the_sync_file_and_a_crash_is_recorded_as_failed(tmp_path, folder):
    service = _service(tmp_path, lambda video: _entry())
    service.request(LONG, urgent=True)
    assert _spin(lambda: service.entry(VID) is not None)
    service.flush()
    data = json.loads((folder / splits.FILENAME).read_text())
    assert data["format"] == "muzika-splits" and data["videos"][VID]["status"] == splits.DONE

    def boom(_video):
        raise RuntimeError("yt-dlp went away")
    other = dict(LONG, id="whrfFKBSP3I")
    broken = _service(tmp_path / "b", boom)
    broken.request(other, urgent=True)
    assert _spin(lambda: broken.entry("whrfFKBSP3I") is not None)
    assert broken.entry("whrfFKBSP3I")["status"] == splits.FAILED
    assert not splits.needs_detection(broken.entry("whrfFKBSP3I"))


def test_corrections_survive_detection_and_start_over_beats_them(tmp_path, folder):
    service = _service(tmp_path, lambda video: _entry(4))
    service.update(VID, splits.rename(_entry(), 0, "Dust Off My Soul", None))
    assert service.entry(VID)["edited"]
    service._store_entry(VID, _entry(5))          # a late detection result
    assert service.entry(VID)["songs"][0]["title"] == "Dust Off My Soul"

    service.redetect(VID)
    assert service.entry(VID)["gen"] == 1 and service.entry(VID)["status"] == splits.WANTED
    assert _spin(lambda: service.entry(VID)["status"] == splits.DONE)
    assert len(service.entry(VID)["songs"]) == 4 and service.entry(VID)["gen"] == 1
    # The phone still holding the old correction does not bring it back.
    merged, _ = splits.merge(service.entries, {VID: _entry(2, edited=True, gen=0)})
    assert len(merged[VID]["songs"]) == 4


def test_the_phone_asks_and_the_desktop_answers_through_the_file(tmp_path, folder):
    service = _service(tmp_path, lambda video: _entry())
    wanted = {"status": splits.WANTED, "updated_at": time.time(), "title": LONG["title"],
              "artist": LONG["subtitle"], "duration": 3743, "songs": [], "device": "pixel"}
    splits.write_file(folder / splits.FILENAME, {VID: wanted}, "pixel")
    service.pull()
    assert _spin(lambda: (service.entry(VID) or {}).get("status") == splits.DONE)
    service.flush()
    assert json.loads((folder / splits.FILENAME).read_text())["videos"][VID]["status"] == splits.DONE


def test_an_edit_from_the_phone_arrives_and_a_stale_one_does_not(tmp_path, folder):
    service = _service(tmp_path, lambda video: _entry())
    service._store_entry(VID, _entry(3))
    changed = []
    service.connect("changed", lambda _s, vid: changed.append(vid))
    phone = splits.join_next(_entry(3), 0)
    splits.write_file(folder / splits.FILENAME, {VID: phone, "not a video": {"status": "done"}}, "pixel")
    assert service.pull() == [VID] and changed == [VID]
    assert len(service.entry(VID)["songs"]) == 2
    assert service.pull() == []                   # nothing new the second time
    assert "not a video" not in service.entries


def test_saved_lists_follow_the_songs(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    store = db.Store(tmp_path / "muzika.db")
    other = {"kind": "song", "id": "abcdefghijk", "title": "Other", "subtitle": "X", "duration": 200}
    lookalike = dict(other, id="t1LCPRwtycZ#t=0")   # one letter off: must stay out
    playlist = store.create_playlist("Outlaw")
    store.add_many_to_playlist(playlist, [other, LONG, lookalike])
    store.add_favourite(LONG)
    assert store.playlists_with_video(VID) == [playlist]
    assert [f["id"] for f in store.favourites_with_video(VID)] == [VID]

    entry = _entry(3)
    new = splits.rewrite(store.playlist_tracks(playlist), VID, entry)
    store.replace_playlist_tracks(playlist, new)
    ids = [t["id"] for t in store.playlist_tracks(playlist)]
    assert ids == ["abcdefghijk"] + [splits.song_id(VID, s["start"]) for s in entry["songs"]] \
        + ["t1LCPRwtycZ#t=0"]
    favourites = store.favourites_with_video(VID)
    store.replace_favourites([f["id"] for f in favourites], splits.rewrite(favourites, VID, entry),
                             favourites[0]["added_at"])
    assert [f["id"] for f in store.favourites()] == [splits.song_id(VID, s["start"]) for s in entry["songs"]]
    # Once more changes nothing.
    assert splits.rewrite(store.playlist_tracks(playlist), VID, entry) is None
    # A whole video put back by an older phone is folded in again, not doubled.
    store.add_many_to_playlist(playlist, [LONG])
    again = splits.rewrite(store.playlist_tracks(playlist), VID, entry)
    assert [t["id"] for t in again] == ids
    assert [t["id"] for t in store.long_tracks(splits.LONG_S)] == [VID]


def _unnamed(n=3):
    entry = _entry(n)
    for k, song in enumerate(entry["songs"]):
        song.update(title=f"Part {k + 1}", named_by=None)
    return dict(entry, method=splits.SILENCE)


def _named(video_id, entry):
    time.sleep(0.2)                              # Shazam at work
    songs = [dict(s, title=f"Song {k + 1}", named_by=splits.NAMED_SHAZAM)
             for k, s in enumerate(entry["songs"])]
    return dict(entry, songs=songs, updated_at=time.time())


def test_every_video_is_split_before_any_is_named(tmp_path, folder):
    order = []
    other = dict(LONG, id="whrfFKBSP3I")

    def detector(video):
        order.append(("split", video["id"]))
        return _unnamed()

    def namer(video_id, entry):
        order.append(("name", video_id))
        return _named(video_id, entry)

    service = _service(tmp_path, detector)
    service._name = namer
    service.request(LONG)
    service.request(other)
    assert _spin(lambda: len(order) == 4 and service.working_on is None)
    assert order == [("split", VID), ("split", "whrfFKBSP3I"), ("name", VID), ("name", "whrfFKBSP3I")]
    assert service.entry(VID)["songs"][0]["title"] == "Song 1"
    service.flush()
    data = json.loads((folder / splits.FILENAME).read_text())
    assert data["videos"][VID]["songs"][0]["title"] == "Song 1"


def test_a_rename_made_while_names_are_looked_up_is_kept(tmp_path, folder):
    service = _service(tmp_path, lambda video: _unnamed())
    service._name = _named
    service.request(LONG, urgent=True)
    assert _spin(lambda: service.entry(VID) is not None)
    service.update(VID, splits.rename(service.entry(VID), 0, "My name", None))
    _spin(lambda: False, 1.0)
    assert service.entry(VID)["songs"][0]["title"] == "My name"
    assert service.entry(VID)["songs"][1]["title"] == "Part 2"


def test_a_busy_shazam_pauses_naming_but_not_splitting(tmp_path, folder):
    from muzika import split_detect
    calls = []

    def namer(video_id, entry):
        calls.append(video_id)
        raise split_detect.ShazamBusy("Shazam is not answering")

    service = _service(tmp_path, lambda video: _unnamed())
    service._name = namer
    service.request(LONG, urgent=True)
    assert _spin(lambda: calls == [VID] and service.working_on is None)
    assert service._naming == [VID] and service._naming_paused_until > time.time() + 60
    other = dict(LONG, id="whrfFKBSP3I")
    service.request(other)
    assert _spin(lambda: service.entry("whrfFKBSP3I") is not None)     # splitting goes on
    _spin(lambda: False, 0.5)
    assert calls == [VID]                                               # naming rests


def test_shazam_gives_up_on_a_mix_it_has_never_heard_of(monkeypatch, tmp_path):
    from muzika import split_detect
    asked = []
    monkeypatch.setattr(split_detect, "clip", lambda *a, **k: b"")
    monkeypatch.setattr(split_detect, "_recognise", lambda pcm: asked.append(1))
    monkeypatch.setattr(split_detect.time, "sleep", lambda s: None)
    parts = _unnamed(10)["songs"]
    assert split_detect.name_with_shazam("x.webm", parts) == 0
    assert len(asked) == 2 * split_detect.SHAZAM_GIVE_UP_AFTER       # 2 samples a part, 4 parts


def test_shazam_that_stops_answering_is_reported_busy(monkeypatch):
    from muzika import split_detect

    def slow(pcm):
        raise TimeoutError()
    monkeypatch.setattr(split_detect, "clip", lambda *a, **k: b"")
    monkeypatch.setattr(split_detect, "_recognise", slow)
    monkeypatch.setattr(split_detect.time, "sleep", lambda s: None)
    with pytest.raises(split_detect.ShazamBusy):
        split_detect.name_with_shazam("x.webm", _unnamed(5)["songs"])


def test_chapter_starts_are_moved_onto_the_real_gaps_after_splitting(tmp_path, folder):
    """Chapters a few seconds off: the songs are there at once, then lined up."""
    calls = []

    def aligner(vid, entry):
        calls.append(vid)
        songs, _ = splits.snap_to_gaps(entry["songs"], [1252.0, 2490.5])
        return dict(entry, songs=songs, aligned=True, updated_at=time.time())

    service = _service(tmp_path, lambda video: _entry(method=splits.CHAPTERS), aligner)
    service.request(LONG)
    assert _spin(lambda: (service.entry(VID) or {}).get("aligned"))
    assert calls == [VID]
    assert [s["start"] for s in service.entry(VID)["songs"]] == [0, 1252000, 2490500]
    service.flush()
    on_disk = json.loads((folder / splits.FILENAME).read_text())["videos"][VID]
    assert on_disk["aligned"] and on_disk["songs"][1]["start"] == 1252000   # reaches the phone


def test_aligning_waiting_from_the_last_run_happens_but_not_twice(tmp_path, folder):
    stored = {VID: _entry(method=splits.CHAPTERS),
              "D4J_r1o6mZw": _entry(method=splits.CHAPTERS, aligned=True),
              "pG2aljzW-T8": _entry(method=splits.SILENCE),
              "n10uf2p0vgs": _entry(method=splits.CHAPTERS, edited=True)}
    splits.write_file(tmp_path / "splits.json", stored, "testbox")
    calls = []
    service = _service(tmp_path, lambda video: None,
                       lambda vid, entry: (calls.append(vid), dict(entry, aligned=True))[1])
    service.startup_delay_s = 0
    service.scan(_UseStore(stored))
    assert _spin(lambda: bool(calls) and not service.working_on)
    _spin(lambda: False, 0.3)
    assert calls == [VID]                     # not the aligned, the silence-split or the edited one


def test_an_aligning_that_fails_keeps_the_songs_and_is_not_retried_at_once(tmp_path, folder):
    calls = []

    def aligner(vid, entry):
        calls.append(vid)
        raise RuntimeError("the audio could not be downloaded")

    service = _service(tmp_path, lambda video: _entry(method=splits.CHAPTERS), aligner)
    service.request(LONG)
    assert _spin(lambda: bool(calls) and not service.working_on)
    service.request(LONG)
    _spin(lambda: False, 0.3)
    assert calls == [VID]
    assert service.entry(VID)["status"] == splits.DONE and len(service.entry(VID)["songs"]) == 3


def test_an_edit_made_while_aligning_is_kept(tmp_path, folder):
    service = _service(tmp_path, lambda video: _entry(method=splits.CHAPTERS),
                       lambda vid, entry: (service.update(vid, dict(entry, edited=True, method=splits.EDITED)),
                                           dict(entry, songs=splits.snap_to_gaps(entry["songs"], [1250.0])[0],
                                                aligned=True))[1])
    service.request(LONG)
    assert _spin(lambda: (service.entry(VID) or {}).get("edited"))
    _spin(lambda: False, 0.3)
    assert not service.entry(VID).get("aligned")
    assert service.entry(VID)["songs"][1]["start"] == 3743000 // 3


def test_a_quick_look_splits_a_chaptered_mix_without_the_slow_queue(tmp_path, folder):
    slow = []
    service = _service(tmp_path, lambda video: (slow.append(video["id"]), _entry())[1],
                       quick=lambda video: _entry(method=splits.CHAPTERS))
    service.request(LONG, urgent=True)
    assert service.pending(VID)
    assert _spin(lambda: service.entry(VID) is not None)
    assert service.entry(VID)["method"] == splits.CHAPTERS and slow == []
    assert _spin(lambda: service.entry(VID).get("aligned"))        # then lined up: it is in use


def test_when_only_the_sound_can_tell_the_video_goes_to_the_slow_queue(tmp_path, folder):
    slow = []
    service = _service(tmp_path, lambda video: (slow.append(video["id"]), _entry(method=splits.SILENCE))[1],
                       quick=lambda video: None)
    service.request(LONG)
    assert _spin(lambda: slow == [VID] and service.entry(VID) is not None)


def test_quick_looks_run_side_by_side(tmp_path, folder):
    import threading
    running, most = [0], [0]
    lock = threading.Lock()

    def quick(video):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        time.sleep(0.3)
        with lock:
            running[0] -= 1
        return _entry(method=splits.CHAPTERS)

    service = _service(tmp_path, lambda video: None, quick=quick)
    ids = ["aaaaaaaaaaa", "bbbbbbbbbbb", "ccccccccccc", "ddddddddddd", "eeeeeeeeeee", "fffffffffff"]
    started = time.time()
    service.expand([dict(LONG, id=vid) for vid in ids])
    assert _spin(lambda: all(service.entry(v) for v in ids), 5)
    assert most[0] == split_service.QUICK_WORKERS and time.time() - started < 1.5


def test_a_search_glance_splits_but_downloads_nothing_until_the_video_is_used(tmp_path, folder):
    aligned = []
    service = _service(tmp_path, lambda video: None,
                       aligner=lambda vid, entry: (aligned.append(vid), dict(entry, aligned=True))[1],
                       quick=lambda video: _entry(method=splits.CHAPTERS))
    service.peek([LONG, {"id": "shortsong00", "duration": 200}])
    assert _spin(lambda: service.entry(VID) is not None)
    _spin(lambda: False, 0.3)
    assert aligned == [] and service.entry("shortsong00") is None
    tracks, _ = service.expand([LONG])                                # now played
    assert len(tracks) == 3
    assert _spin(lambda: aligned == [VID])


def test_songs_are_looked_up_on_their_own_once_lined_up_and_then_used(tmp_path, folder):
    def matcher(entry):
        songs = [dict(s, match={"id": f"single{n:05d}", "title": s["title"], "artist": s["artist"],
                                "duration": (s["end"] - s["start"]) // 1000, "thumb": None,
                                "for": splits.match_for(s)})
                 for n, s in enumerate(entry["songs"])]
        return dict(entry, songs=songs, updated_at=time.time())

    service = _service(tmp_path, lambda video: _entry(method=splits.CHAPTERS), matcher=matcher)
    service.request(LONG)
    assert _spin(lambda: bool(service.entry(VID)) and "match" in service.entry(VID)["songs"][0])
    assert service.entry(VID)["aligned"]
    tracks, _ = service.expand([LONG])
    assert [t["id"] for t in tracks] == ["single00000", "single00001", "single00002"]


def test_an_entry_with_record_positions_for_artists_is_repaired_at_start(tmp_path, folder):
    broken = _entry(2)
    for n, song in enumerate(broken["songs"]):
        song["artist"] = f"A{n + 1}"
    splits.write_file(tmp_path / "splits.json", {VID: dict(broken, updated_at=1.0)}, "testbox")
    service = _service(tmp_path, lambda video: None)
    assert [s["artist"] for s in service.entry(VID)["songs"]] == ["Ain't No Limits"] * 2
    assert service.entry(VID)["updated_at"] > 1.0          # newer: it wins on the other devices
    service.flush()
    data = json.loads((folder / splits.FILENAME).read_text())
    assert data["videos"][VID]["songs"][0]["artist"] == "Ain't No Limits"
    on_disk = splits.read_file(tmp_path / "splits.json")
    assert on_disk[VID]["songs"][1]["artist"] == "Ain't No Limits"
