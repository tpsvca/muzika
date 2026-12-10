"""Importing a Spotify playlist: a shared link, or an Exportify CSV.

Spotify's own API is not used. Since February 2026 an app needs an owner with
Premium and sees only its owner's playlists, and its policy forbids mixing
Spotify content with another service's streams. What is used instead:

- **The link Spotify's Share button copies.** Its embed page is public and
  lists the first 100 songs - title, artist, length. That is a hard cap on
  Spotify's side; a longer playlist says so and asks for the CSV.
- **An Exportify CSV** (exportify.net), for the whole playlist.

Each song is then found on YouTube Music. The rules are the ones that carried
five imports by hand in October and November: the artist has to match, and
the length decides which recording - within 25 s of Spotify's is the studio
take, within a minute is kept but marked loose, anything else is left out
rather than filled with a near-miss. Mirrored on Android in
``sources/SpotifyImport.kt``.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re

import requests

from . import radio

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
EMBED_CAP = 100
EXACT_S = 25
LOOSE_S = 60

_LINK = re.compile(r"(?:open\.spotify\.com/(?:intl-[a-z]{2}/)?|spotify:)(playlist|album)[/:]([A-Za-z0-9]{22})")
_NEXT = re.compile(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)
_VERSION_NOISE = re.compile(
    r"\s*(?:-\s*(?:\d{4}\s+)?(?:remaster(?:ed)?|mono|stereo|single|radio|album|original)"
    r"(?:\s+(?:version|edit|mix))?(?:\s+\d{4})?.*$"
    r"|\((?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?\)|\[(?:\d{4}\s+)?remaster(?:ed)?(?:\s+\d{4})?\])",
    re.IGNORECASE)

EXACT, LOOSE, MISSING, DUPLICATE = "exact", "loose", "missing", "duplicate"


# ----------------------------------------------------------------- reading

def parse_link(text: str) -> tuple[str, str] | None:
    match = _LINK.search(text or "")
    return (match.group(1), match.group(2)) if match else None


def spotify_embed(kind: str, item_id: str) -> dict:
    """The entity on Spotify's public embed page (playlist or album)."""
    response = requests.get(f"https://open.spotify.com/embed/{kind}/{item_id}",
                            headers={"User-Agent": UA}, timeout=20)
    response.raise_for_status()
    match = _NEXT.search(response.text)
    if not match:
        raise RuntimeError("Spotify's page has changed and could not be read")
    data = json.loads(match.group(1))
    return data["props"]["pageProps"]["state"]["data"]["entity"]


def artists(text: str) -> str:
    """Spotify's artist list as "A, B": the embed page separates names with a
    comma and a no-break space, Exportify with a bare comma."""
    text = text.replace("\u00a0", " ")
    return re.sub(r"\s*,\s*", ", ", text).strip(" ,")


def from_entity(entity: dict) -> dict:
    rows = [{"title": t.get("title") or "", "artist": artists(t.get("subtitle") or ""),
             "duration": round((t.get("duration") or 0) / 1000)}
            for t in entity.get("trackList") or [] if t.get("title")]
    return {"name": entity.get("name") or entity.get("title") or "Spotify playlist",
            "rows": rows, "capped": entity.get("type") == "playlist" and len(rows) >= EMBED_CAP}


def from_link(text: str) -> dict:
    link = parse_link(text)
    if link is None:
        raise ValueError("That is not a Spotify playlist or album link")
    return from_entity(spotify_embed(*link))


def _column(header: list[str], *names: str) -> int | None:
    lowered = [h.strip().lower() for h in header]
    for name in names:
        if name in lowered:
            return lowered.index(name)
    return None


def from_csv(text: str, name: str = "Spotify playlist") -> dict:
    """An Exportify (or similar) CSV: track name, artist name(s), duration."""
    reader = csv.reader(io.StringIO(text.lstrip("﻿")))
    header = next(reader, [])
    title_at = _column(header, "track name", "track_name", "title", "name")
    artist_at = _column(header, "artist name(s)", "artist name", "artist names", "artists", "artist")
    ms_at = _column(header, "duration (ms)", "track duration (ms)", "duration_ms")
    s_at = _column(header, "duration", "length")
    if title_at is None or artist_at is None:
        raise ValueError("The CSV has no track name and artist columns")
    rows = []
    for record in reader:
        if len(record) <= max(title_at, artist_at) or not record[title_at].strip():
            continue
        seconds = 0
        try:
            if ms_at is not None and record[ms_at].strip():
                seconds = round(float(record[ms_at]) / 1000)
            elif s_at is not None and record[s_at].strip():
                value = record[s_at].strip()
                seconds = (sum(int(p) * 60 ** k for k, p in enumerate(reversed(value.split(":"))))
                           if ":" in value else round(float(value)))
        except ValueError:
            seconds = 0
        # Exportify joins several artists with commas inside the one field.
        artist = record[artist_at].split(";")[0].strip()
        rows.append({"title": record[title_at].strip(), "artist": artists(artist), "duration": seconds})
    return {"name": name, "rows": rows, "capped": False}


# ---------------------------------------------------------------- matching

def plain_title(title: str) -> str:
    """"Hungry Like the Wolf - 2009 Remaster" → "Hungry Like the Wolf"."""
    return _VERSION_NOISE.sub("", title or "").strip() or (title or "").strip()


def song_key(title: str, artist: str) -> tuple[str, str]:
    """Same song whatever the spelling: "&" is "and", brackets and versions go."""
    title = re.sub(r"\s*&\s*", " and ", plain_title(title))
    # A title that opens with brackets keeps their words: "(I'm Your)
    # Hoochie Coochie Man" is "I'm Your Hoochie Coochie Man".
    title = re.sub(r"^\s*[\(\[]([^\)\]]*)[\)\]]\s*", r"\1 ", title)
    return radio.song_key({"title": title, "subtitle": artist})


def _titles_agree(wanted: str, found: str) -> bool:
    a = song_key(wanted, "")[0]
    b = song_key(found, "")[0]
    return bool(a and b) and (a == b or a in b or b in a)


def _artist_agrees(wanted: str, found: str) -> bool:
    a = radio.song_key({"title": "x", "subtitle": wanted})[1]
    b = radio._plain(found or "")
    return bool(a and b) and (a in b or b in a)


def judge(row: dict, result: dict) -> tuple[str, int] | None:
    """How well one search result fits one row: (EXACT|LOOSE, seconds off)."""
    if not _artist_agrees(row["artist"], result.get("subtitle") or result.get("artists") or ""):
        return None
    if not _titles_agree(row["title"], result.get("title") or ""):
        return None
    if not row.get("duration") or not result.get("duration"):
        return LOOSE, 999
    off = abs(int(result["duration"]) - int(row["duration"]))
    if off <= EXACT_S:
        return EXACT, off
    if off <= LOOSE_S:
        return LOOSE, off
    return None


def best(row: dict, results: list[dict]) -> tuple[dict | None, str]:
    scored = []
    for n, result in enumerate(results):
        verdict = judge(row, result)
        if verdict:
            scored.append((0 if verdict[0] == EXACT else 1, verdict[1], n, result, verdict[0]))
    if not scored:
        return None, MISSING
    scored.sort(key=lambda s: s[:3])
    return scored[0][3], scored[0][4]


def match_row(api, row: dict) -> tuple[dict | None, str]:
    query = f"{radio.primary_artist(row['artist'])} {plain_title(row['title'])}".strip()
    results = api.search(query, filter_="songs", limit=10)
    found, quality = best(row, results)
    if found is None or quality == LOOSE:
        # A song YouTube Music lists only as a video (live sessions, small bands).
        videos = api.search(query, filter_="videos", limit=6)
        other, other_quality = best(row, videos)
        if other is not None and (found is None or other_quality == EXACT):
            found, quality = other, other_quality
    return found, quality


def match_all(api, rows: list[dict], progress=None) -> list[dict]:
    """Every row looked up. Rows that repeat a song already seen are marked."""
    seen: set[tuple[str, str]] = set()
    out = []
    for n, row in enumerate(rows):
        key = song_key(row["title"], row["artist"])
        if key in seen:
            out.append({"row": row, "track": None, "quality": DUPLICATE})
        else:
            seen.add(key)
            try:
                track, quality = match_row(api, row)
            except Exception as exc:  # noqa: BLE001 - one failed lookup, not the import
                log.debug("lookup failed for %s: %s", row, exc)
                track, quality = None, MISSING
            if track is not None:
                track = {k: track[k] for k in ("kind", "id", "title", "subtitle", "thumb", "duration")
                         if k in track}
            out.append({"row": row, "track": track, "quality": quality})
        if progress:
            progress(n + 1, len(rows))
    return out


def tracks_of(results: list[dict], include_loose: bool = True) -> list[dict]:
    keep = (EXACT, LOOSE) if include_loose else (EXACT,)
    ids: set[str] = set()
    tracks = []
    for result in results:
        track = result["track"]
        if track and result["quality"] in keep and track["id"] not in ids:
            ids.add(track["id"])
            tracks.append(track)
    return tracks
