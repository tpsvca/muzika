"""Songs inside mixes, swapped for the same songs on their own."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from muzika import split_detect, splits  # noqa: E402

VID = "H05hKwh7sfY"


def _entry(*songs):
    return {"status": splits.DONE, "method": splits.CHAPTERS, "title": "Outlaw mix", "artist": "DV8",
            "duration": 600, "songs": list(songs)}


def _song(start, end, title, artist="DV8", match=None):
    song = {"start": start * 1000, "end": end * 1000, "title": title, "artist": artist,
            "named_by": "chapter"}
    if match is not None:
        song["match"] = match
    return song


def _m(vid, title, artist="DV8", duration=179):
    return {"id": vid, "title": title, "artist": artist, "duration": duration, "thumb": None,
            "for": f"{title}|{artist}"}


ENTRY = _entry(_song(0, 177, "Felonies and Melodies", match=_m("7RIK7iDSrHc", "Felonies and Melodies")),
               _song(177, 351, "Backseat Loaded", match={"id": None, "for": "Backseat Loaded|DV8"}),
               _song(351, 600, "Dead Men Don't Dial"))
TRACKS = splits.songs_as_tracks(splits.video_track(VID, ENTRY), ENTRY)


def test_a_song_with_a_single_becomes_the_single_and_the_rest_stay():
    out = splits.prefer_standalone(TRACKS, {VID: ENTRY})
    assert [t["id"] for t in out] == ["7RIK7iDSrHc", f"{VID}#t=177", f"{VID}#t=351"]
    assert out[0]["duration"] == 179 and out[0]["subtitle"] == "DV8" and out[0]["mix"] == "Outlaw mix"


def test_a_rename_makes_the_lookup_stale_and_asks_again():
    renamed = _entry(*ENTRY["songs"])
    renamed["songs"][0] = dict(renamed["songs"][0], title="Felonies & Melodies")
    assert splits.prefer_standalone(TRACKS[:1], {VID: renamed})[0]["id"] == f"{VID}#t=0"
    assert splits.needs_matching(renamed)
    assert [splits.wants_match(s) for s in ENTRY["songs"]] == [False, False, True]


def test_never_into_a_duplicate_and_never_the_song_playing_from_the_mix():
    already = [{"id": "7RIK7iDSrHc", "title": "Felonies and Melodies"}] + TRACKS
    assert [t["id"] for t in splits.prefer_standalone(already, {VID: ENTRY})][:2] == ["7RIK7iDSrHc", f"{VID}#t=0"]
    assert splits.prefer_standalone(TRACKS, {VID: ENTRY}, keep={0})[0]["id"] == f"{VID}#t=0"


def test_unnamed_parts_and_repeats_are_not_looked_up():
    entry = _entry(_song(0, 200, "Part 1"), dict(_song(200, 400, "Song"), repeat_of=0), _song(400, 600, "Real"))
    assert [splits.wants_match(s) for s in entry["songs"]] == [False, False, True]


def _search(results):
    asked = []

    def search(query):
        asked.append(query)
        return results.get(query, [])
    search.asked = asked
    return search


def test_the_single_must_be_the_same_song_by_the_same_artist_and_about_as_long():
    song = _song(0, 155, "CARVED IN FLAME")
    hit = {"id": "Va1G_2JOCvU", "title": "Carved in Flame", "artist": "DV8", "duration": 144, "thumb": None}
    assert split_detect.find_single(song, _search({"DV8 CARVED IN FLAME": [hit]}))["id"] == "Va1G_2JOCvU"
    too_long = dict(hit, duration=189)                       # "Dust and Fury": 169 vs 189
    cover = dict(hit, artist="Somebody Else")
    other = dict(hit, title="Carved in Stone")
    for wrong in (too_long, cover, other):
        assert split_detect.find_single(song, _search({"DV8 CARVED IN FLAME": [wrong]})) is None
    remaster = dict(hit, title="Carved in Flame (Remastered)", artist="DV8, Guest")
    assert split_detect.find_single(song, _search({"DV8 CARVED IN FLAME": [remaster]})) is not None


def test_looking_up_a_mix_records_found_and_not_found_once():
    entry = _entry(_song(0, 177, "Felonies and Melodies"), _song(177, 351, "Backseat Loaded"),
                   _song(351, 600, "Part 3"))
    search = _search({"DV8 Felonies and Melodies": [{"id": "7RIK7iDSrHc", "title": "Felonies and Melodies",
                                                     "artist": "DV8", "duration": 179, "thumb": None}]})
    matched = split_detect.match_entry(entry, search)
    assert matched["songs"][0]["match"]["id"] == "7RIK7iDSrHc"
    assert matched["songs"][1]["match"] == {"id": None, "for": "Backseat Loaded|DV8"}
    assert "match" not in matched["songs"][2]
    assert not splits.needs_matching(matched) and split_detect.match_entry(matched, search) is None
    assert sorted(search.asked) == ["DV8 Backseat Loaded", "DV8 Felonies and Melodies"]


def test_youtube_music_not_answering_records_nothing():
    def down(_query):
        raise OSError("no network")
    with pytest.raises(RuntimeError):
        split_detect.match_entry(_entry(_song(0, 177, "A"), _song(177, 300, "B")), down)
