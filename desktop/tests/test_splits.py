"""Songs inside long videos: ids, tracklists, cuts, album alignment, merging.

Pure rules, mirrored on Android (`SplitsTest.kt`); keep the two in step. The
numbers come from real mixes measured on 2026-12-10.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from muzika import splits  # noqa: E402

MIX = {"kind": "video", "id": "t1LCPRwtycY", "title": "Rock 'n' Rebels mix",
       "subtitle": "Ain't No Limits", "duration": 3930, "thumb": "https://i.ytimg.com/x.jpg"}


# ---------------------------------------------------------------------- ids

def test_a_song_is_its_video_id_start_and_length():
    song = {"id": "H05hKwh7sfY#t=177", "duration": 180}
    assert splits.segment_of(song) == ("H05hKwh7sfY", 177000, 357000)
    assert splits.parent_id(song) == "H05hKwh7sfY"
    assert splits.song_id("H05hKwh7sfY", 177900) == "H05hKwh7sfY#t=177"


def test_plain_tracks_are_not_songs_inside_videos():
    assert splits.segment_of({"id": "H05hKwh7sfY", "duration": 4859}) is None
    assert splits.segment_of({"id": "local:Music/a.flac#t=3", "duration": 10}) is None
    assert splits.parent_id({"id": "abc"}) == "abc"


def test_only_youtube_videos_of_ten_minutes_or_more_are_long():
    assert splits.is_long(MIX)
    # The owner's "Special Playlist 3" mix runs 17 minutes.
    assert splits.is_long(dict(MIX, duration=17 * 60))
    assert splits.is_long(dict(MIX, duration=10 * 60))
    assert not splits.is_long(dict(MIX, duration=9 * 60 + 59))
    assert not splits.is_long(dict(MIX, source="soundcloud"))
    assert not splits.is_long({"id": "t1LCPRwtycY#t=0", "duration": 4000})


# ---------------------------------------------------------------- tracklists

def test_numbering_and_dashes_are_taken_off_titles():
    assert splits.clean_title("1) Shadow on the Run") == "Shadow on the Run"
    assert splits.clean_title("– 2) Blood on the Dust") == "Blood on the Dust"
    assert splits.clean_title("01. Fire") == "Fire"
    assert splits.clean_title("Felonies and Melodies") == "Felonies and Melodies"
    assert splits.clean_title("99 Problems") == "99 Problems"
    # A record's side and place: not the artist of "A1 – Mano Pasaka".
    assert splits.clean_title("A1 – Mano Pasaka") == "Mano Pasaka"
    assert splits.clean_title("B12. Aidas") == "Aidas"
    assert splits.split_artist(splits.clean_title("A1 – Mano Pasaka"), "B. Gorbulskis") == \
        ("Mano Pasaka", "B. Gorbulskis")
    assert splits.clean_title("B52s - Rock Lobster") == "B52s - Rock Lobster"
    assert splits.clean_title("U2 - One") == "U2 - One"


def test_songs_named_after_record_positions_get_the_videos_artist_back():
    entry = {"status": splits.DONE, "artist": "B. Gorbulskis", "songs": [
        {"start": 0, "end": 1000, "title": "Mano Pasaka", "artist": "A1"},
        {"start": 1000, "end": 2000, "title": "Aidas", "artist": "B7"}]}
    fixed = splits.repair_positions(entry)
    assert [s["artist"] for s in fixed["songs"]] == ["B. Gorbulskis", "B. Gorbulskis"]
    assert splits.repair_positions(fixed) is None
    assert splits.repair_positions(dict(entry, edited=True)) is None


def test_description_tracklists_in_the_forms_seen_on_real_mixes():
    dv8 = "intro text\n00:00-02:57  Felonies and Melodies\n02:57-05:57  Backseat Loaded\n05:57-08:52  Dead Men Don't Dial\n"
    assert splits.parse_timestamps(dv8) == [
        (0, "Felonies and Melodies"), (177, "Backseat Loaded"), (357, "Dead Men Don't Dial")]
    dashed = "00:00 – 1) Shadow on the Run\n03:15 – 2) Blood on the Dust\n06:34 – 3) Hell Don’t Scare Me"
    assert [t for _, t in splits.parse_timestamps(dashed)] == [
        "Shadow on the Run", "Blood on the Dust", "Hell Don’t Scare Me"]
    hours = "0:00:00 A\n0:58:10 B\n1:02:03 C"
    assert [s for s, _ in splits.parse_timestamps(hours)] == [0, 3490, 3723]


def test_a_single_time_mention_is_not_a_tracklist():
    assert splits.parse_timestamps("9:24 that drum 🥁 guitar 🎸") == []
    assert splits.parse_timestamps("5:00 a\n3:00 b\n7:00 c") == []        # not rising
    assert splits.parse_timestamps("2:00 a\n3:00 b\n4:00 c") == []        # does not start near zero


def test_chapters_become_songs_running_to_the_next_with_the_uploader_as_artist():
    chapters = [{"start_time": 0, "title": "Felonies and Melodies"},
                {"start_time": 177, "title": "Backseat Loaded"},
                {"start_time": 357, "title": "Slash - Anastasia"}]
    songs = splits.from_chapters(chapters, 532, "DV8 - Topic")
    assert [(s["start"], s["end"]) for s in songs] == [(0, 177000), (177000, 357000), (357000, 532000)]
    assert songs[0]["artist"] == "DV8"
    assert (songs[2]["title"], songs[2]["artist"]) == ("Anastasia", "Slash")


def test_one_chapter_is_not_a_split():
    assert splits.from_chapters([{"start_time": 0, "title": "Whole thing"}], 4000, "x") == []


# --------------------------------------------------------------------- cuts

def test_cuts_near_the_ends_and_parts_too_short_to_be_songs_are_dropped():
    # "Red Harvest": a cut 12 s from the end is the outro, not a song.
    cuts = [213.9, 372.1, 2435.8, 2446.5]
    assert splits.tidy_cuts(cuts, 2448) == [213.9, 372.1]
    # A 30-second "part" is a pause inside a song: it joins the one before.
    assert splits.tidy_cuts([130.3, 160.0, 397.0], 2599) == [130.3, 397.0]


def test_parts_between_cuts_are_unnamed_until_something_names_them():
    parts = splits.from_cuts([192.5, 382.0], 600, "Ain't No Limits")
    assert [(p["start"], p["end"], p["title"]) for p in parts] == [
        (0, 192500, "Part 1"), (192500, 382000, "Part 2"), (382000, 600000, "Part 3")]
    assert all(p["named_by"] is None for p in parts)
    assert splits.from_cuts([], 3000, "x") == []


# -------------------------------------------------------------------- album

# "Rock 'n' Rebels" on Apple Music, and ffmpeg's 14 silences in the video.
ALBUM = [("Dust Off My Soul", 192), ("Dust and Fury", 169), ("Highway Thunder", 232),
         ("Living Loud and Wild", 182), ("Raised by the Flame (Version 2)", 201), ("Rebel Dust", 217),
         ("Rust and Rumble", 180), ("Southern Dirt Anthem", 162), ("Steel and Thunder", 181),
         ("Through the Thickets", 200), ("Keep it alive", 215), ("Whiskey Burnin'", 208), ("Fire", 192),
         ("Whiskey Roads", 217), ("Runnin' Wild", 231), ("Thunder", 215), ("Whiskey and Gasoline", 147),
         ("Whiskey and Thunder", 220), ("Wasted Roads", 160), ("Raised by the Flame (Version 1)", 185)]
CUTS = [192.5, 382.0, 614.9, 796.9, 1737.3, 1937.8, 2152.6, 2359.6, 2552.4, 2769.4, 2999.8,
        3215.3, 3362.2, 3742.7, 3928.3]


def test_album_lengths_name_every_part_and_place_cuts_hidden_in_crossfades():
    parts = splits.from_cuts(CUTS, 3929.6, "Ain't No Limits")
    assert len(parts) == 15
    named = splits.align_album(parts, ALBUM, "Ain't No Limits")
    assert named is not None and len(named) == 20
    assert [s["title"] for s in named] == [t for t, _ in ALBUM]
    # Five songs crossfade between 796.9 s and 1737.3 s; the album places them.
    assert abs(named[5]["start"] - 998_000) < 3000
    assert named[-1]["end"] == parts[-1]["end"]
    assert all(s["named_by"] == splits.NAMED_ALBUM for s in named)


def test_an_album_that_does_not_fit_is_refused():
    parts = splits.from_cuts(CUTS, 3929.6, "x")
    assert splits.align_album(parts, ALBUM[:12], "x") is None
    assert splits.align_album(parts, [(t, d + 40) for t, d in ALBUM], "x") is None


def test_an_album_played_straight_through_is_laid_out_by_its_lengths():
    songs = splits.from_album_lengths([("A", 100), ("B", 200), ("C", 300)], 603, "x")
    assert [s["title"] for s in songs] == ["A", "B", "C"]
    assert songs[-1]["end"] == 603000
    assert splits.from_album_lengths([("A", 100), ("B", 200)], 900, "x") is None


def test_repeats_take_the_name_of_the_first_time():
    parts = splits.from_cuts([173.3, 358.1, 564.7, 743.2, 931.3, 1106.3, 1291.1, 1497.7, 1676.1],
                             1866, "Peaceful Piano")
    parts[0].update(title="Dust Road", named_by=splits.NAMED_SHAZAM)
    splits.mark_repeats(parts, [(0, 5), (1, 6)])
    assert parts[5]["title"] == "Dust Road" and parts[5]["repeat_of"] == 0
    assert parts[6]["repeat_of"] == 1 and parts[6]["title"] == "Part 7"


# ------------------------------------------------------------------ editing

def _entry():
    songs = splits.from_cuts([200, 400], 600, "Band")
    return {"status": splits.DONE, "method": splits.SILENCE, "songs": songs, "updated_at": 1.0}


def test_rename_join_and_split_here_are_edits_that_detection_never_undoes():
    entry = splits.rename(_entry(), 1, "Real Name", "Real Band")
    assert entry["songs"][1]["title"] == "Real Name" and entry["songs"][1]["artist"] == "Real Band"
    assert entry["edited"] and entry["method"] == splits.EDITED
    joined = splits.join_next(entry, 0)
    assert [(s["start"], s["end"]) for s in joined["songs"]] == [(0, 400000), (400000, 600000)]
    cut = splits.split_at(joined, 150000)
    assert [(s["start"], s["end"]) for s in cut["songs"]] == [(0, 150000), (150000, 400000), (400000, 600000)]
    # Too close to a boundary: nothing happens.
    assert splits.split_at(joined, 405000) is joined


def test_joining_everything_leaves_one_song_and_the_video_plays_whole():
    entry = splits.join_next(splits.join_next(_entry(), 0), 0)
    assert entry["status"] == splits.NONE


# ---------------------------------------------------------------- expanding

def test_a_long_video_with_known_songs_is_replaced_by_them_in_any_list():
    entry = {"status": splits.DONE, "title": "Rock 'n' Rebels mix",
             "songs": splits.from_album_lengths(ALBUM[:3], 593, "Ain't No Limits")}
    short = {"id": "khnokW3Mw24", "title": "Instant Crush", "duration": 337}
    out = splits.expand([short, MIX, short], {MIX["id"]: entry})
    assert [t["id"] for t in out] == ["khnokW3Mw24", "t1LCPRwtycY#t=0", "t1LCPRwtycY#t=192",
                                      "t1LCPRwtycY#t=361", "khnokW3Mw24"]
    song = out[2]
    assert song["title"] == "Dust and Fury" and song["subtitle"] == "Ain't No Limits"
    assert song["mix"] == "Rock 'n' Rebels mix" and song["thumb"] == MIX["thumb"]
    assert splits.segment_of(song) == ("t1LCPRwtycY", 192000, 361000)


def test_videos_still_being_looked_at_or_found_to_be_one_song_stay_whole():
    for entry in ({"status": splits.WANTED}, {"status": splits.NONE, "songs": []},
                  {"status": splits.FAILED}):
        assert splits.expand([MIX], {MIX["id"]: entry}) == [MIX]


def test_song_at_finds_the_song_playing_at_a_position():
    entry = {"songs": splits.from_album_lengths(ALBUM[:3], 593, "x")}
    assert splits.song_at(entry, 0) == 0
    assert splits.song_at(entry, 200_000) == 1
    assert splits.song_at(entry, 999_000) == 2


# ------------------------------------------------------------------ merging

def test_merge_edits_beat_detection_results_beat_requests_then_newer_wins():
    detected = {"status": splits.DONE, "updated_at": 5.0, "songs": [1, 2]}
    edited = {"status": splits.DONE, "edited": True, "updated_at": 1.0, "songs": [1]}
    wanted = {"status": splits.WANTED, "updated_at": 9.0}
    vid = "t1LCPRwtycY"
    merged, changed = splits.merge({vid: detected}, {vid: wanted})
    assert merged[vid] is detected and not changed
    merged, changed = splits.merge({vid: detected}, {vid: edited})
    assert merged[vid] is edited and changed
    newer = dict(detected, updated_at=6.0)
    assert splits.merge({vid: detected}, {vid: newer})[0][vid] is newer
    assert splits.merge({}, {"not an id": detected})[0] == {}


def test_requests_and_old_failures_are_looked_at_again():
    assert splits.needs_detection(None)
    assert splits.needs_detection({"status": splits.WANTED})
    assert not splits.needs_detection({"status": splits.DONE})
    assert not splits.needs_detection({"status": splits.FAILED, "updated_at": 100.0}, now=200.0)
    assert splits.needs_detection({"status": splits.FAILED, "updated_at": 100.0}, now=100.0 + 2 * 86400)


def test_the_file_round_trips_and_ignores_anything_else(tmp_path):
    path = tmp_path / splits.FILENAME
    entries = {MIX["id"]: {"status": splits.DONE, "songs": [], "updated_at": 1.0}}
    splits.write_file(path, entries, "fedora")
    assert splits.read_file(path) == entries
    assert not list(tmp_path.glob(".syncthing.*"))
    path.write_text('{"format": "muzika-library", "videos": {}}')
    assert splits.read_file(path) == {}
    assert splits.read_file(tmp_path / "missing.json") == {}


# ------------------------------------------------------ keeping lists right

def _done(songs):
    return {"status": splits.DONE, "title": "Mix", "artist": "Band", "duration": 600,
            "thumb": None, "songs": songs}


def test_a_saved_mix_becomes_its_songs_where_it_stood():
    entry = _done(splits.from_cuts([200, 400], 600, "Band"))
    vid = "t1LCPRwtycY"
    playlist = [{"id": "aaaaaaaaaaa"}, {"id": vid, "title": "Mix", "duration": 600}, {"id": "bbbbbbbbbbb"}]
    out = splits.rewrite(playlist, vid, entry)
    assert [t["id"] for t in out] == ["aaaaaaaaaaa", f"{vid}#t=0", f"{vid}#t=200", f"{vid}#t=400", "bbbbbbbbbbb"]
    assert splits.rewrite(out, vid, entry) is None          # already right: nothing to do


def test_single_saved_songs_follow_renames_and_joins_without_pulling_in_the_rest():
    vid = "t1LCPRwtycY"
    entry = _done(splits.from_cuts([200, 400], 600, "Band"))
    fav = [{"id": f"{vid}#t=200", "title": "Part 2", "subtitle": "Band", "duration": 200}]
    renamed = splits.rename(entry, 1, "Highway")
    assert splits.rewrite(fav, vid, renamed)[0]["title"] == "Highway"
    joined = splits.join_next(entry, 0)               # 0-400 is now one song
    out = splits.rewrite(fav, vid, joined)
    assert [(t["id"], t["duration"]) for t in out] == [(f"{vid}#t=0", 400)]
    both = [{"id": f"{vid}#t=0", "duration": 200}, {"id": f"{vid}#t=200", "duration": 200}]
    assert [t["id"] for t in splits.rewrite(both, vid, joined)] == [f"{vid}#t=0"]


def test_a_video_that_turns_out_one_song_comes_back_whole():
    vid = "t1LCPRwtycY"
    entry = {"status": splits.NONE, "edited": True, "title": "Mix", "artist": "Band",
             "duration": 600, "songs": []}
    saved = [{"id": f"{vid}#t=0", "duration": 200}, {"id": f"{vid}#t=200", "duration": 400}]
    assert [t["id"] for t in splits.rewrite(saved, vid, entry)] == [vid]


def test_starting_over_wins_over_old_corrections_everywhere():
    vid = "t1LCPRwtycY"
    edited = {"status": splits.DONE, "edited": True, "updated_at": 9.0, "songs": [1]}
    reset = {"status": splits.WANTED, "updated_at": 10.0, "gen": 1}
    merged, changed = splits.merge({vid: edited}, {vid: reset})
    assert merged[vid] is reset and changed
    assert splits.merge({vid: reset}, {vid: edited})[0][vid] is reset
    found = {"status": splits.DONE, "updated_at": 11.0, "gen": 1, "songs": [1, 2]}
    assert splits.merge({vid: reset}, {vid: found})[0][vid] is found


def test_cutting_a_cut_song_again_counts_up():
    assert splits._next_part("Shadows") == "Shadows (2)"
    assert splits._next_part("Shadows (2)") == "Shadows (3)"


def _songs(*starts, end=3000):
    return [{"start": s * 1000, "end": (starts[n + 1] if n + 1 < len(starts) else end) * 1000,
             "title": f"S{n}", "artist": "DV8", "named_by": "chapters"} for n, s in enumerate(starts)]


def test_song_starts_snap_to_a_real_gap_close_by_and_only_then():
    # Measured on H05hKwh7sfY: chapter 357 s, gap at 351.5 s; chapter 1780 s, gap 1786.4 s.
    songs = _songs(0, 357, 1780, 2752)
    out, moved = splits.snap_to_gaps(songs, [351.5, 1786.4, 2907.8, 1100.0])
    assert [s["start"] for s in out] == [0, 351500, 1786400, 2752000]   # 2752: nearest gap 156 s away
    assert [s["end"] for s in out] == [351500, 1786400, 2752000, 3000000]
    assert moved == 2
    assert songs[1]["start"] == 357000                                  # the input is left alone


def test_a_gap_that_would_leave_a_song_too_short_is_not_taken():
    out, moved = splits.snap_to_gaps(_songs(0, 45, 300), [38.0])
    assert [s["start"] for s in out] == [0, 45000, 300000] and moved == 0


def test_only_songs_found_from_marks_and_never_checked_need_aligning():
    base = {"status": splits.DONE, "songs": _songs(0, 200)}
    assert splits.needs_aligning(dict(base, method=splits.CHAPTERS))
    assert splits.needs_aligning(dict(base, method=splits.ALBUM))
    assert not splits.needs_aligning(dict(base, method=splits.CHAPTERS, aligned=True))
    assert not splits.needs_aligning(dict(base, method=splits.CHAPTERS, edited=True))
    assert not splits.needs_aligning(dict(base, method=splits.SILENCE))
    assert not splits.needs_aligning(dict(base, method=splits.CHAPTERS, status=splits.NONE))


def test_a_saved_song_follows_its_start_onto_the_gap_in_either_direction():
    vid = "H05hKwh7sfY"
    before = {"status": splits.DONE, "method": splits.CHAPTERS, "songs": _songs(0, 357, 1780, 2752),
              "title": "Mix", "artist": "DV8", "duration": 3000}
    after = dict(before, songs=splits.snap_to_gaps(before["songs"], [351.5, 1786.4])[0], aligned=True)
    saved = [t for t in splits.songs_as_tracks(splits.video_track(vid, before), before)][1:3]
    assert [t["id"] for t in saved] == [f"{vid}#t=357", f"{vid}#t=1780"]
    new = splits.rewrite(saved, vid, after)
    assert [t["id"] for t in new] == [f"{vid}#t=351", f"{vid}#t=1786"]
    assert [t["title"] for t in new] == ["S1", "S2"]
