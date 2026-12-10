"""Merging playlists found in search into one of your own.

Pure rules, mirrored on Android in ``sources/Merge.kt``: lists are joined in
the order they were picked, and a song that is in more than one of them is
kept once - the first time it appears. "The same song" is the same track id,
or the same title and main artist ("Song" and "Song (Remastered)" by one band
are one song; a cover by another band is not).
"""

from __future__ import annotations

import re

from . import radio

# The unnamed parts of different mixes are all "Part 1", "Part 2"...: they are
# told apart by id only, never by name.
_UNNAMED_PART = re.compile(r"^Part \d+$")


def suggested_name(titles: list[str], limit: int = 60) -> str:
    """"Blues Rock + Southern Rock", or "Blues Rock + 3 more" when long."""
    titles = [t.strip() for t in titles if t and t.strip()]
    if not titles:
        return "Merged playlist"
    joined = " + ".join(titles)
    if len(joined) <= limit or len(titles) == 1:
        return joined
    return f"{titles[0]} + {len(titles) - 1} more"


def combine(lists: list[list[dict]]) -> tuple[list[dict], int]:
    """Every list's tracks, in order, each song once. Returns (tracks, repeats dropped)."""
    out: list[dict] = []
    seen_ids: set[str] = set()
    seen_songs: set[tuple[str, str]] = set()
    dropped = 0
    for tracks in lists:
        for track in tracks:
            track_id = track.get("id")
            if not track_id:
                continue
            key = ("", "") if _UNNAMED_PART.match(track.get("title") or "") else radio.song_key(track)
            if track_id in seen_ids or (key[0] and key in seen_songs):
                dropped += 1
                continue
            seen_ids.add(track_id)
            if key[0]:
                seen_songs.add(key)
            out.append(track)
    return out, dropped
