"""Importing a Spotify playlist: links, Exportify CSVs and the matching rules.

The rules are the ones that carried five imports by hand; mirrored on Android
in `SpotifyImportTest.kt`.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from muzika import importer  # noqa: E402


def test_share_links_in_every_form_spotify_produces():
    pid = "37i9dQZF1DX4UtSsGT1Sbe"
    for text in (f"https://open.spotify.com/playlist/{pid}?si=abc123",
                 f"https://open.spotify.com/intl-de/playlist/{pid}",
                 f"Check this out https://open.spotify.com/playlist/{pid}?si=x&pt=y",
                 f"spotify:playlist:{pid}"):
        assert importer.parse_link(text) == ("playlist", pid)
    assert importer.parse_link("https://open.spotify.com/album/53xSvQBsPbUzoRj0pOuGGu") == \
        ("album", "53xSvQBsPbUzoRj0pOuGGu")
    assert importer.parse_link("https://open.spotify.com/track/53xSvQBsPbUzoRj0pOuGGu") is None
    assert importer.parse_link("metallica") is None


def test_the_embed_page_entity_becomes_rows_and_a_full_page_is_marked_capped():
    entity = {"type": "playlist", "name": "New Years jazz 2027",
              "trackList": [{"title": "'Deed I Do - Remastered 1993", "subtitle": "Nat King Cole Trio",
                             "duration": 150000}] * 100}
    source = importer.from_entity(entity)
    assert source["name"] == "New Years jazz 2027"
    assert source["rows"][0] == {"title": "'Deed I Do - Remastered 1993",
                                 "artist": "Nat King Cole Trio", "duration": 150}
    assert source["capped"]
    entity["trackList"] = entity["trackList"][:40]
    assert not importer.from_entity(entity)["capped"]


def test_exportify_csv_with_its_real_header():
    text = ("﻿\"Track URI\",\"Track Name\",\"Album Name\",\"Artist Name(s)\",\"Release Date\","
            "\"Duration (ms)\",\"Popularity\"\n"
            "\"spotify:track:1\",\"It Don't Mean A Thing\",\"Queen of Jazz\",\"Ella Fitzgerald,Duke Ellington\","
            "\"1957\",\"194000\",\"40\"\n"
            "\"spotify:track:2\",\"Satin Doll\",\"Alexandria\",\"Lorez Alexandria\",\"1964\",\"180500\",\"20\"\n")
    source = importer.from_csv(text, "jazz")
    assert source["rows"] == [
        {"title": "It Don't Mean A Thing", "artist": "Ella Fitzgerald, Duke Ellington", "duration": 194},
        {"title": "Satin Doll", "artist": "Lorez Alexandria", "duration": 180}]


def test_a_csv_with_minutes_and_seconds_and_one_without_artists():
    text = "Title,Artist,Duration\nFire,Ain't No Limits,3:12\n"
    assert importer.from_csv(text)["rows"] == [
        {"title": "Fire", "artist": "Ain't No Limits", "duration": 192}]
    try:
        importer.from_csv("Name,Plays\nx,1\n")
    except ValueError:
        pass
    else:
        raise AssertionError("a CSV without artists must be refused")


def test_version_notes_are_not_searched_for():
    assert importer.plain_title("Hungry Like the Wolf - 2009 Remaster") == "Hungry Like the Wolf"
    assert importer.plain_title("'Deed I Do - Remastered 1993") == "'Deed I Do"
    assert importer.plain_title("Satin Doll (Remastered)") == "Satin Doll"
    assert importer.plain_title("Paint It Black - Mono Version") == "Paint It Black"
    assert importer.plain_title("Live and Let Die") == "Live and Let Die"


def test_and_and_ampersand_and_brackets_are_one_song():
    assert importer.song_key("Pride & Joy", "Stevie Ray Vaughan") == \
        importer.song_key("Pride and Joy", "Stevie Ray Vaughan")
    assert importer.song_key("(I'm Your) Hoochie Coochie Man", "Muddy Waters") == \
        importer.song_key("I'm Your Hoochie Coochie Man", "Muddy Waters")


ROW = {"title": "Satin Doll", "artist": "Lorez Alexandria", "duration": 180}


def _r(title, artist, duration, vid="aaaaaaaaaaa"):
    return {"kind": "song", "id": vid, "title": title, "subtitle": artist, "duration": duration}


def test_the_artist_must_match_and_the_length_picks_the_recording():
    assert importer.judge(ROW, _r("Satin Doll", "Duke Ellington", 180)) is None
    assert importer.judge(ROW, _r("Satin Doll", "Lorez Alexandria", 190)) == (importer.EXACT, 10)
    assert importer.judge(ROW, _r("Satin Doll (Live)", "Lorez Alexandria", 230)) == (importer.LOOSE, 50)
    assert importer.judge(ROW, _r("Satin Doll", "Lorez Alexandria", 400)) is None
    assert importer.judge(ROW, _r("Something Else", "Lorez Alexandria", 180)) is None


def test_the_closest_studio_length_wins_over_the_first_result():
    results = [_r("Satin Doll (Live)", "Lorez Alexandria", 230, "live0000000"),
               _r("Satin Doll", "Lorez Alexandria", 182, "studio00000"),
               _r("Satin Doll", "Lorez Alexandria", 200, "other000000")]
    track, quality = importer.best(ROW, results)
    assert track["id"] == "studio00000" and quality == importer.EXACT
    assert importer.best(ROW, []) == (None, importer.MISSING)


class _Api:
    def __init__(self, answers):
        self.answers = answers
        self.queries = []

    def search(self, query, filter_=None, limit=20):
        self.queries.append((query, filter_))
        return self.answers.get((query, filter_), [])


def test_matching_a_list_marks_repeats_and_falls_back_to_videos():
    rows = [ROW, dict(ROW, title="Satin Doll - Remastered"),
            {"title": "Rare Live Cut", "artist": "Small Band", "duration": 240}]
    api = _Api({("Lorez Alexandria Satin Doll", "songs"): [_r("Satin Doll", "Lorez Alexandria", 181)],
                ("Small Band Rare Live Cut", "videos"): [_r("Rare Live Cut", "Small Band", 245, "video000000")]})
    results = importer.match_all(api, rows)
    assert [r["quality"] for r in results] == [importer.EXACT, importer.DUPLICATE, importer.EXACT]
    assert results[2]["track"]["id"] == "video000000"
    assert [t["id"] for t in importer.tracks_of(results)] == ["aaaaaaaaaaa", "video000000"]


def test_spotify_artist_separators_become_one_form():
    assert importer.artists("Ella Fitzgerald,\u00a0Duke Ellington") == "Ella Fitzgerald, Duke Ellington"
    assert importer.artists("Ella Fitzgerald,Duke Ellington") == "Ella Fitzgerald, Duke Ellington"
    assert importer.artists("Simon & Garfunkel") == "Simon & Garfunkel"
