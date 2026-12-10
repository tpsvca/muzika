"""Merging playlists found in search into one of your own."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from muzika import merge  # noqa: E402


def _t(vid, title, artist="Band"):
    return {"kind": "song", "id": vid, "title": title, "subtitle": artist, "duration": 200}


def test_lists_are_joined_in_the_order_picked_and_each_song_kept_once():
    blues = [_t("a0000000000", "Pride and Joy", "Stevie Ray Vaughan"), _t("b0000000000", "Texas Flood", "Stevie Ray Vaughan")]
    rock = [_t("c0000000000", "Tush", "ZZ Top"),
            _t("b0000000000", "Texas Flood", "Stevie Ray Vaughan"),                  # same id
            _t("d0000000000", "Pride and Joy (Remastered)", "Stevie Ray Vaughan"),   # same song
            _t("e0000000000", "Pride and Joy", "Some Cover Band")]                   # a cover: kept
    tracks, dropped = merge.combine([blues, rock])
    assert [t["id"] for t in tracks] == ["a0000000000", "b0000000000", "c0000000000", "e0000000000"]
    assert dropped == 2


def test_unnamed_parts_of_different_mixes_are_all_kept():
    one = [_t("H05hKwh7sfY#t=0", "Part 1", "Dark Country"), _t("H05hKwh7sfY#t=177", "Part 2", "Dark Country")]
    two = [_t("whrfFKBSP3I#t=0", "Part 1", "Dark Country"), _t("H05hKwh7sfY#t=0", "Part 1", "Dark Country")]
    tracks, dropped = merge.combine([one, two])
    assert [t["id"] for t in tracks] == ["H05hKwh7sfY#t=0", "H05hKwh7sfY#t=177", "whrfFKBSP3I#t=0"]
    assert dropped == 1


def test_tracks_without_an_id_are_left_out_and_empty_lists_are_fine():
    tracks, dropped = merge.combine([[], [{"title": "x"}], [_t("a0000000000", "One")]])
    assert [t["id"] for t in tracks] == ["a0000000000"] and dropped == 0


def test_the_suggested_name_lists_the_playlists_or_counts_them():
    assert merge.suggested_name(["Blues Rock", "Southern Rock"]) == "Blues Rock + Southern Rock"
    assert merge.suggested_name(["A very long playlist name indeed", "Another long playlist name",
                                 "Third"]) == "A very long playlist name indeed + 2 more"
    assert merge.suggested_name([]) == "Merged playlist"
