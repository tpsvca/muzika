"""Songs inside long videos: the rules and the shared record of them.

A one-hour "full album" or mix on YouTube is many songs in one video. Muzika
shows and plays those songs one by one without downloading or cutting
anything: a song is a stretch of the original video, played from the same
stream.

**A song is fully described by its id and its length.** The id is the video id,
``#t=`` and the second it starts at - ``H05hKwh7sfY#t=177`` - and its
``duration`` gives the end. So a song can sit in a playlist, the favourites,
the history, the queue or the handoff file exactly like any other track, with
no new fields anywhere. Only the list of songs *inside* a video needs a record
of its own: ``muzika-splits.json``, beside the library file in the sync folder.

Everything in this module is pure (no network, no audio) and is mirrored on
Android in ``sources/Splits.kt``; keep the two in step. Finding the songs lives
in ``split_detect.py``.
"""

from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

log = logging.getLogger(__name__)

FILENAME = "muzika-splits.json"
FORMAT = "muzika-splits"
VERSION = 1

#: Videos this long or longer are looked at for songs. Shorter ones are
#: songs, or a song with an intro; a 12-minute prog-rock track with chapters
#: for its movements must stay one track.
LONG_S = 10 * 60   # a mix of four songs is ~12 min; few single songs run this long

#: Cuts closer than this to either end of a video are the intro or outro
#: fading, not a song boundary.
EDGE_S = 20
#: A part shorter than this is folded into the one before it. Real songs on
#: these mixes run two minutes and up; 40 s is a pause inside a song.
MIN_PART_S = 40

# What found an entry's songs.
CHAPTERS, DESCRIPTION, ALBUM, SILENCE, EDITED = (
    "chapters", "description", "album", "silence", "edited")
# Where a song's name came from.
NAMED_CHAPTER, NAMED_ALBUM, NAMED_SHAZAM, NAMED_USER = "chapter", "album", "shazam", "user"

# Entry states. ``wanted`` is a request (the phone asking the desktop to look
# at a video); ``none`` means looked at and it is one song; ``failed`` is
# retried after a day.
DONE, NONE, WANTED, FAILED = "done", "none", "wanted", "failed"
RETRY_FAILED_S = 6 * 3600   # a failure is usually YouTube having a bad moment

_ID = re.compile(r"^(?P<vid>[A-Za-z0-9_-]{11})#t=(?P<start>\d+)$")
_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


# ----------------------------------------------------------------------- ids

def song_id(video_id: str, start_ms: int) -> str:
    return f"{video_id}#t={int(start_ms) // 1000}"


def segment_of(track: dict | None) -> tuple[str, int, int] | None:
    """(video id, start ms, end ms) for a song inside a video, else None."""
    if not track:
        return None
    match = _ID.match(str(track.get("id") or ""))
    if not match:
        return None
    start = int(match.group("start")) * 1000
    length = int(track.get("duration") or 0) * 1000
    if length <= 0:
        return None
    return match.group("vid"), start, start + length


def parent_id(track: dict | None) -> str | None:
    """The video a track streams from: its own id, or its parent's."""
    if not track:
        return None
    seg = segment_of(track)
    return seg[0] if seg else track.get("id")


def is_long(track: dict | None) -> bool:
    """A YouTube video long enough to hold several songs."""
    if not track or track.get("source") not in (None, "", "youtube"):
        return False
    if segment_of(track):
        return False
    return (_VIDEO_ID.match(str(track.get("id") or "")) is not None
            and int(track.get("duration") or 0) >= LONG_S)


# ------------------------------------------------------------ reading names

# Track numbers in front of a title: "1) ", "01. ", "#3 ", and a record's side
# and place ("A1 – ", "B12. "), which read as "Artist - Song" otherwise.
_NUMBERING = re.compile(r"^\s*(?:[A-H]?\d{1,3}\s*[).:\-–—]\s+|\d{1,3}[).]\s*|[#№]\s*\d{1,3}\s*[).:\-–—]?\s*)")
_POSITION = re.compile(r"^[A-H]\d{1,2}$")
_DASHES = re.compile(r"^\s*[-–—|:•·]+\s*|\s*[-–—|:•·]+\s*$")
_STAMP = r"(?:\d{1,2}:)?\d{1,2}:\d{2}"
_LINE = re.compile(
    rf"^\s*[\[(]?(?P<a>{_STAMP})[\])]?(?:\s*[-–—~]\s*[\[(]?(?P<b>{_STAMP})[\])]?)?\s*(?P<rest>.*)$")
_LINE_TRAILING = re.compile(rf"^(?P<rest>.*?)\s*[\[(]?(?P<a>{_STAMP})[\])]?\s*$")


def seconds(stamp: str) -> int:
    total = 0
    for part in stamp.split(":"):
        total = total * 60 + int(part)
    return total


def clean_title(raw: str) -> str:
    """"1) Shadow on the Run", "01. Shadow…", "– Shadow…" → "Shadow on the Run"."""
    text = (raw or "").strip()
    text = _DASHES.sub("", text)
    text = _NUMBERING.sub("", text, count=1)
    text = _DASHES.sub("", text)
    return text.strip()


def split_artist(title: str, default_artist: str) -> tuple[str, str]:
    """"Artist - Song" names its artist; anything else is the uploader's."""
    for sep in (" - ", " – ", " — "):
        if sep in title:
            artist, song = title.split(sep, 1)
            if artist.strip() and song.strip():
                return song.strip(), artist.strip()
    return title, default_artist


def parse_timestamps(text: str) -> list[tuple[int, str]]:
    """A tracklist in a description: one timestamp per line, in order.

    Handles "00:00 Title", "00:00 - Title", "[00:00] Title", "00:00-02:57 Title"
    and "Title 00:00". Needs at least three lines, starting near zero and
    rising, or it is not a tracklist but a comment about one moment.
    """
    found: list[tuple[int, str]] = []
    for line in (text or "").splitlines():
        match = _LINE.match(line)
        if match and match.group("rest").strip():
            found.append((seconds(match.group("a")), match.group("rest")))
            continue
        trailing = _LINE_TRAILING.match(line)
        if trailing and trailing.group("rest").strip() and ":" in line:
            found.append((seconds(trailing.group("a")), trailing.group("rest")))
    if len(found) < 3 or found[0][0] > 30:
        return []
    if any(b[0] <= a[0] for a, b in zip(found, found[1:])):
        return []
    return [(at, clean_title(title)) for at, title in found]


def _norm(value: str | None) -> str:
    """Case, punctuation and accents removed, for comparing names."""
    import unicodedata
    value = unicodedata.normalize("NFKD", (value or "").lower())
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def repair_positions(entry: dict) -> dict | None:
    """An entry split by chapters like "A1 – Mano Pasaka" before record
    positions were understood: the "A1" became each song's artist. Returns the
    entry with the video's artist put back, or None when nothing needs it.
    The user's own corrections are left alone."""
    if not entry or entry.get("edited"):
        return None
    songs = entry.get("songs") or []
    if not any(_POSITION.match(s.get("artist") or "") for s in songs):
        return None
    fixed = [dict(s, artist=entry.get("artist") or "") if _POSITION.match(s.get("artist") or "") else s
             for s in songs]
    return dict(entry, songs=fixed)


def default_artist(uploader: str) -> str:
    return re.sub(r"\s*-\s*Topic$", "", (uploader or "").strip())


# ---------------------------------------------------------- building songs

def _song(start_ms: int, end_ms: int, title: str, artist: str, named_by: str | None) -> dict:
    return {"start": int(start_ms), "end": int(end_ms), "title": title,
            "artist": artist, "named_by": named_by}


def from_marks(marks: list[tuple[float, str]], duration_s: float, uploader: str) -> list[dict]:
    """Chapters or description timestamps → songs. Each runs to the next."""
    artist = default_artist(uploader)
    marks = sorted((max(0.0, float(at)), title) for at, title in marks)
    songs = []
    for n, (at, raw) in enumerate(marks):
        end = marks[n + 1][0] if n + 1 < len(marks) else float(duration_s)
        if end - at < 5:
            continue
        title, who = split_artist(clean_title(raw) or f"Part {n + 1}", artist)
        songs.append(_song(round(at * 1000), round(end * 1000), title, who, NAMED_CHAPTER))
    return songs if len(songs) >= 2 else []


def from_chapters(chapters: list[dict], duration_s: float, uploader: str) -> list[dict]:
    marks = [(c.get("start_time") or 0, c.get("title") or "") for c in chapters or []]
    return from_marks(marks, duration_s, uploader)


def tidy_cuts(cuts: list[float], duration_s: float) -> list[float]:
    """Silence midpoints → song boundaries: away from the edges, and no part
    shorter than MIN_PART_S (it joins the part before it)."""
    kept: list[float] = []
    for cut in sorted(cuts):
        if cut < EDGE_S or cut > duration_s - EDGE_S:
            continue
        if cut - (kept[-1] if kept else 0.0) < MIN_PART_S:
            continue
        kept.append(cut)
    if kept and duration_s - kept[-1] < MIN_PART_S:
        kept.pop()
    return kept


# Chapter marks and album lengths are often a few seconds off the real change
# of song (one mix had 13 of 25 starts 2-6 s out, so each song began with the
# last bars of the one before). A real gap this close wins.
ALIGN_WINDOW_S = 8.0
_ALIGNABLE = (CHAPTERS, DESCRIPTION, ALBUM)


def needs_aligning(entry: dict | None) -> bool:
    """Songs found from marks (not from the audio) whose starts were never
    checked against the gaps in the sound."""
    return bool(entry) and entry.get("status") == DONE and entry.get("method") in _ALIGNABLE \
        and not entry.get("edited") and not entry.get("aligned") and len(entry.get("songs") or []) > 1


def snap_to_gaps(songs: list[dict], gaps_s: list[float],
                 window_s: float = ALIGN_WINDOW_S) -> tuple[list[dict], int]:
    """Every song start moved onto the nearest real gap within ``window_s``.

    A start with no gap that close (songs that run into each other) stays.
    Returns (songs, how many moved); a song never ends up shorter than
    ``MIN_PART_S`` - the gap would rather be a quiet bar inside a song.
    """
    out = [dict(s) for s in songs]
    moved = 0
    for n in range(1, len(out)):
        start = out[n]["start"]
        near = [g for g in gaps_s if abs(g * 1000 - start) <= window_s * 1000]
        if not near:
            continue
        new = int(round(min(near, key=lambda g: abs(g * 1000 - start)) * 1000))
        if abs(new - start) < 500:
            continue
        if new - out[n - 1]["start"] < MIN_PART_S * 1000 or out[n]["end"] - new < MIN_PART_S * 1000:
            continue
        out[n]["start"] = new
        out[n - 1]["end"] = new
        moved += 1
    return out, moved


def from_cuts(cuts: list[float], duration_s: float, uploader: str) -> list[dict]:
    """Unnamed parts between cuts. Named later by an album or by Shazam."""
    bounds = [0.0] + tidy_cuts(cuts, duration_s) + [float(duration_s)]
    artist = default_artist(uploader)
    if len(bounds) < 3:
        return []
    return [_song(round(a * 1000), round(b * 1000), f"Part {n + 1}", artist, None)
            for n, (a, b) in enumerate(zip(bounds, bounds[1:]))]


def align_album(parts: list[dict], album: list[tuple[str, int]], artist: str,
                tolerance_s: float = 4.0) -> list[dict] | None:
    """Name parts from an album's track lengths, in order.

    One part may hold several album tracks when they crossfade without a
    silence between them; then the cut inside is placed by the album lengths.
    Accepted only if every album track is used up exactly at the end of the
    video and at least four in five parts fit within ``tolerance_s`` (or 2%).
    """
    if not parts or not album:
        return None
    named: list[dict] = []
    i = 0
    fits = 0
    for part in parts:
        length = (part["end"] - part["start"]) / 1000
        best: tuple[float, int] | None = None
        for n in range(1, 7):
            if i + n > len(album):
                break
            err = abs(sum(d for _, d in album[i:i + n]) - length)
            if best is None or err < best[0]:
                best = (err, n)
        if best is None:
            return None
        err, n = best
        if err <= max(tolerance_s, 0.02 * length):
            fits += 1
        chunk = album[i:i + n]
        total = sum(d for _, d in chunk) or 1
        at = float(part["start"])
        span = part["end"] - part["start"]
        for k, (title, dur) in enumerate(chunk):
            end = part["end"] if k == len(chunk) - 1 else at + span * dur / total
            named.append(_song(round(at), round(end), title, artist, NAMED_ALBUM))
            at = end
        i += n
    if i != len(album) or fits < 0.8 * len(parts):
        return None
    return named


def from_album_lengths(album: list[tuple[str, int]], duration_s: float, artist: str) -> list[dict] | None:
    """No usable silences, but the video is the album back to back: lay the
    album's lengths end to end, scaled to the video."""
    total = sum(d for _, d in album)
    if len(album) < 2 or not total or abs(total - duration_s) > max(10.0, 0.02 * duration_s):
        return None
    scale = duration_s / total
    at = 0.0
    songs = []
    for title, dur in album:
        end = at + dur * scale
        songs.append(_song(round(at * 1000), round(end * 1000), title, artist, NAMED_ALBUM))
        at = end
    songs[-1]["end"] = round(duration_s * 1000)
    return songs


def mark_repeats(songs: list[dict], same: list[tuple[int, int]]) -> list[dict]:
    """Copy names onto parts that the audio says are the same song again."""
    for first, again in sorted(same):
        if 0 <= first < again < len(songs):
            songs[again]["repeat_of"] = first
            if songs[first].get("named_by"):
                songs[again]["title"] = songs[first]["title"]
                songs[again]["artist"] = songs[first]["artist"]
                songs[again]["named_by"] = songs[first]["named_by"]
    return songs


# ----------------------------------------------------------- editing songs

def rename(entry: dict, index: int, title: str, artist: str | None = None) -> dict:
    songs = [dict(s) for s in entry["songs"]]
    songs[index]["title"] = title.strip() or songs[index]["title"]
    if artist is not None and artist.strip():
        songs[index]["artist"] = artist.strip()
    songs[index]["named_by"] = NAMED_USER
    return _edited(entry, songs)


def join_next(entry: dict, index: int) -> dict:
    songs = [dict(s) for s in entry["songs"]]
    if not 0 <= index < len(songs) - 1:
        return entry
    songs[index]["end"] = songs[index + 1]["end"]
    del songs[index + 1]
    return _edited(entry, songs)


def _next_part(title: str) -> str:
    """The name of the second half of a cut song: "Title (2)", and cutting
    that again gives "Title (3)", not "Title (2) (2)"."""
    match = re.match(r"^(.*) \((\d+)\)$", title or "")
    if match:
        return f"{match.group(1)} ({int(match.group(2)) + 1})"
    return f"{title} (2)"


def split_at(entry: dict, at_ms: int) -> dict:
    """Cut the song playing at ``at_ms`` in two there."""
    songs = [dict(s) for s in entry["songs"]]
    for n, song in enumerate(songs):
        if song["start"] + MIN_PART_S * 500 < at_ms < song["end"] - MIN_PART_S * 500:
            tail = dict(song, start=int(at_ms), title=_next_part(song["title"]), named_by=None)
            tail.pop("repeat_of", None)
            song["end"] = int(at_ms)
            songs.insert(n + 1, tail)
            return _edited(entry, songs)
    return entry


def _edited(entry: dict, songs: list[dict]) -> dict:
    return dict(entry, songs=songs, status=DONE if len(songs) > 1 else NONE,
                method=EDITED, edited=True, updated_at=time.time())


# -------------------------------------------------------------- expanding

def songs_as_tracks(video: dict, entry: dict) -> list[dict]:
    """The songs of one video as ordinary tracks."""
    vid = video["id"]
    mix = entry.get("title") or video.get("title") or ""
    out = []
    for song in entry.get("songs") or []:
        start = int(song["start"]) // 1000 * 1000
        length = max(1, round((int(song["end"]) - start) / 1000))
        out.append({
            "kind": "song",
            "id": song_id(vid, start),
            "title": song.get("title") or "",
            "subtitle": song.get("artist") or video.get("subtitle") or "",
            "thumb": song.get("thumb") or entry.get("thumb") or video.get("thumb"),
            "duration": length,
            "mix": mix,
            "album": mix,
        })
    return out


def expand(tracks: list[dict], entries: dict[str, dict]) -> list[dict]:
    """Every long video whose songs are known, replaced by those songs."""
    out: list[dict] = []
    for track in tracks:
        entry = entries.get(track.get("id") or "") if is_long(track) else None
        if entry and entry.get("status") == DONE and len(entry.get("songs") or []) > 1:
            out.extend(songs_as_tracks(track, entry))
        else:
            out.append(track)
    return out


# ------------------------------------------------- the songs on their own

# A song inside a mix is often on YouTube Music on its own too (measured: 4-5
# of the first 6 songs of the DV8 and "Rock 'n' Rebels" mixes). That one is
# used instead wherever it fits: its own start and end, its own id for
# playlists, radio and lyrics. ``match`` on a song records the lookup:
# {"id", "title", "artist", "duration", "thumb", "for"} - or "id": null when
# nothing fitted - and "for" is the "title|artist" it was looked up for, so a
# rename makes it stale.
MATCH_SLACK_S = 12          # the mix's cut and the single differ by a fade
MATCH_SLACK_SHARE = 0.08
_UNNAMED = re.compile(r"^Part \d+$")


def match_for(song: dict) -> str:
    return f"{song.get('title') or ''}|{song.get('artist') or ''}"


def wants_match(song: dict) -> bool:
    """A named song not looked up yet under its current name."""
    title = song.get("title") or ""
    if not title or _UNNAMED.match(title) or song.get("repeat_of") is not None:
        return False
    match = song.get("match")
    return not isinstance(match, dict) or match.get("for") != match_for(song)


def needs_matching(entry: dict | None) -> bool:
    return bool(entry) and entry.get("status") == DONE and len(entry.get("songs") or []) > 1 \
        and any(wants_match(s) for s in entry["songs"])


def valid_match(song: dict) -> dict | None:
    match = song.get("match")
    if isinstance(match, dict) and match.get("id") and match.get("for") == match_for(song):
        return match
    return None


def lengths_fit(song_s: float, single_s: float) -> bool:
    return abs(single_s - song_s) <= max(MATCH_SLACK_S, MATCH_SLACK_SHARE * song_s)


def standalone_of(track: dict, entries: dict[str, dict]) -> dict | None:
    """The song on its own for a song inside a mix, if one was found."""
    seg = segment_of(track)
    if not seg:
        return None
    entry = entries.get(seg[0])
    if not entry or entry.get("status") != DONE:
        return None
    song = next((s for s in entry.get("songs") or []
                 if int(s["start"]) // 1000 * 1000 == seg[1]), None)
    match = valid_match(song) if song else None
    if not match:
        return None
    return {"kind": "song", "id": match["id"], "title": match.get("title") or song.get("title") or "",
            "subtitle": match.get("artist") or song.get("artist") or "",
            "thumb": match.get("thumb") or track.get("thumb"),
            "duration": int(match.get("duration") or track.get("duration") or 0),
            "mix": track.get("mix") or entry.get("title") or ""}


def prefer_standalone(tracks: list[dict], entries: dict[str, dict],
                      taken: set[str] | None = None, keep: set[int] | None = None) -> list[dict]:
    """Songs inside mixes swapped for the songs on their own, where found.

    Never into a duplicate: a single already in the list (or in ``taken``)
    leaves the mix's song as it is. ``keep`` holds positions not to touch -
    the song playing from the mix's stream right now.
    """
    present = set(taken if taken is not None else (t.get("id") for t in tracks))
    out = []
    for n, track in enumerate(tracks):
        single = None if keep and n in keep else standalone_of(track, entries)
        if single and single["id"] not in present:
            present.add(single["id"])
            out.append(single)
        else:
            out.append(track)
    return out


def song_at(entry: dict, position_ms: int) -> int:
    """Index of the song playing at a position in the whole video."""
    songs = entry.get("songs") or []
    for n, song in enumerate(songs):
        if position_ms < song["end"]:
            return n
    return max(0, len(songs) - 1)


# --------------------------------------------------------------- merging

def _rank(entry: dict) -> tuple[int, int, float]:
    """A newer generation wins (a "start over" bumps it); within one, edits
    beat detection, a result beats a request, then newer wins."""
    status = entry.get("status")
    level = 3 if entry.get("edited") else 2 if status in (DONE, NONE) else 1 if status == FAILED else 0
    return int(entry.get("gen") or 0), level, float(entry.get("updated_at") or 0)


def merge(mine: dict[str, dict], theirs: dict[str, dict]) -> tuple[dict[str, dict], bool]:
    """Combine two sets of entries. Returns (merged, whether mine changed)."""
    merged = dict(mine)
    changed = False
    for vid, entry in (theirs or {}).items():
        if not isinstance(entry, dict) or not _VIDEO_ID.match(vid):
            continue
        current = merged.get(vid)
        if current is None or _rank(entry) > _rank(current):
            merged[vid] = entry
            changed = True
    return merged, changed


def needs_detection(entry: dict | None, now: float | None = None) -> bool:
    if entry is None or entry.get("status") == WANTED:
        return True
    if entry.get("status") == FAILED:
        return (now or time.time()) - float(entry.get("updated_at") or 0) > RETRY_FAILED_S
    return False


# ---------------------------------------------------------------- storage

def _write_atomically(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".syncthing." + target.name + ".", suffix=".tmp",
                               dir=str(target.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def encode(entries: dict[str, dict], device: str) -> str:
    return json.dumps({"format": FORMAT, "version": VERSION, "updated_at": time.time(),
                       "device": device, "videos": entries}, ensure_ascii=False, indent=1)


def decode(text: str) -> dict[str, dict]:
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        return {}
    videos = data.get("videos")
    return {k: v for k, v in videos.items() if isinstance(v, dict)} if isinstance(videos, dict) else {}


def read_file(path: Path) -> dict[str, dict]:
    try:
        return decode(path.read_text(encoding="utf-8"))
    except OSError:
        return {}


def write_file(path: Path, entries: dict[str, dict], device: str) -> None:
    _write_atomically(path, encode(entries, device))


# --------------------------------------------------- keeping saved lists right

def video_track(vid: str, entry: dict) -> dict:
    """The whole video as one track, rebuilt from its entry."""
    return {"kind": "video", "id": vid, "title": entry.get("title") or "",
            "subtitle": entry.get("artist") or "", "thumb": entry.get("thumb"),
            "duration": int(entry.get("duration") or 0)}


def rewrite(tracks: list[dict], vid: str, entry: dict, whole: bool = True) -> list[dict] | None:
    """A saved list (playlist, favourites) brought in line with a video's songs.

    - The whole video becomes all of its songs, where it stood (``whole``).
    - A single song saved from it keeps its place and takes the current name;
      if an edit removed its id (a join), it becomes the song now playing at
      its start. Two saved songs that end up the same song are kept once.
    - Once the video turns out to be one song after all, its songs become the
      whole video again.

    Returns None when nothing changes.
    """
    songs = entry.get("songs") or []
    ok = entry.get("status") == DONE and len(songs) > 1
    whole_track = video_track(vid, entry)
    as_tracks = songs_as_tracks(whole_track, entry) if ok else []
    by_id = {t["id"]: t for t in as_tracks}
    out: list[dict] = []
    seen: set[str] = set()
    changed = False

    def put(track: dict) -> None:
        if track["id"] not in seen:
            seen.add(track["id"])
            out.append(track)

    for track in tracks:
        tid = track.get("id") or ""
        seg = segment_of(track)
        if tid == vid and ok and whole:
            for song in as_tracks:
                put(song)
            changed = True
        elif seg and seg[0] == vid:
            if not ok:
                if vid not in seen:
                    put(dict(whole_track, title=whole_track["title"] or track.get("title", "")))
                changed = True
                continue
            # By its middle, not its start: a start moved onto the real gap
            # a few seconds later must not turn it into the song before.
            new = by_id.get(tid) or as_tracks[song_at(entry, (seg[1] + seg[2]) // 2)]
            fresh = dict(track, **{k: new[k] for k in ("id", "title", "subtitle", "duration")})
            if fresh != track:
                changed = True
            if fresh["id"] in seen:
                changed = True
            put(fresh)
        else:
            out.append(track)
    return out if changed else None
