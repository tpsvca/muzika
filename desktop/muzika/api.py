"""YouTube Music data access.

Everything here blocks; call it from a worker thread (see tasks.run_async).
Results are normalised into the small dicts the UI consumes, so no page code
ever touches a raw ytmusicapi payload.
"""

from __future__ import annotations

import logging
import random
import shutil
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import base64
import re

import requests
import yt_dlp
from ytmusicapi import YTMusic

from . import radio as radio_mod
from . import splits as splits_mod

log = logging.getLogger(__name__)

# Kinds used throughout the UI.
SONG = "song"
VIDEO = "video"
ALBUM = "album"
ARTIST = "artist"
PLAYLIST = "playlist"

_YTDLP_CACHE = Path.home() / ".cache" / "yt-dlp"

# Lyrics are cached in memory: they never change, and a miss is worth caching
# too so the tab stops re-asking four providers about a song that has none.
_LYRICS_CACHE_MAX = 128
_LYRICS_MISS = object()   # distinguishes "not cached" from "cached as None"

# LRCLIB is a free, key-less community lyrics database that also serves synced
# (LRC) lyrics, which YouTube Music often lacks even when it has plain text.
LRCLIB = "https://lrclib.net/api"
LRCLIB_HEADERS = {"User-Agent": "Muzika/1.0 (https://github.com/tpsvca/muzika)"}

# Junk YouTube titles carry that no lyrics database will match on.
_TITLE_NOISE = re.compile(
    r"""\s*[\(\[][^\)\]]*\b(?:official|video|audio|lyric|lyrics|visuali[sz]er|
        mv|hd|hq|4k|remaster(?:ed)?|explicit|clean|single\s+version|
        radio\s+edit|full\s+album|live)\b[^\)\]]*[\)\]]""",
    re.IGNORECASE | re.VERBOSE)
# Credit lines that LRC files stamp at 00:00 - not part of the song.
_CREDIT_LINE = re.compile(
    r"^\s*(?:\u4f5c\u8a5e|\u4f5c\u66f2|\u7f16\u66f2|\u5236\u4f5c|\u5f55\u97f3|\u6df7\u97f3|"
    r"by|lyrics?\s*by|composed?\s*by|arranged?\s*by|produced?\s*by)\s*[:\uff1a]",
    re.IGNORECASE)
_FEAT = re.compile(r"\s*[\(\[]?\b(?:feat|ft|featuring)\.?\s[^\)\]]*[\)\]]?",
                   re.IGNORECASE)


def _parse_lrc(text: str) -> list[tuple[int, str]]:
    """Turn LRC markup into (milliseconds, line) pairs."""
    lines: list[tuple[int, str]] = []
    for raw in (text or "").splitlines():
        stamps = re.findall(r"\[(\d+):(\d+)(?:[.:](\d+))?\]", raw)
        if not stamps:
            continue
        body = re.sub(r"\[[^\]]*\]", "", raw).strip()
        for minutes, seconds, fraction in stamps:
            hundredths = int((fraction or "0").ljust(2, "0")[:2])
            lines.append((int(minutes) * 60000 + int(seconds) * 1000 + hundredths * 10, body))
    lines.sort(key=lambda item: item[0])
    return lines


def _norm_name(value: str) -> str:
    """Case, punctuation and accents removed, for comparing artist names."""
    import unicodedata
    value = unicodedata.normalize("NFKD", (value or "").lower())
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def _artist_matches(wanted: str, found: str) -> bool:
    """Whether a result plausibly belongs to the artist we asked about.

    Lyrics databases are full of unrelated songs sharing a title, and some of
    them share a runtime too - "Open Invitation" by Jade Marie Patek was being
    answered with a Japanese song of the same name and almost the same length.
    A title-only search is still worth making, but what comes back has to be
    checked against the artist we actually know.
    """
    a, b = _norm_name(wanted), _norm_name(found)
    if not a or not b:
        return True          # nothing to check against; caller decides
    if a in b or b in a:
        return True
    at, bt = set(a.split()), set(b.split())
    if not at or not bt:
        return False
    overlap = len(at & bt) / min(len(at), len(bt))
    return overlap >= 0.5


def _plausible_artists(title: str, artist: str) -> list[str]:
    """Every name that could reasonably be this track's performer.

    The stored "artist" is frequently the uploading YouTube channel rather
    than the act - "I'd Rather Go Blind - Beth Hart" arrives credited to
    *RocKwiz*, "Cream - Sunshine Of Your Love (HD)" to *Rock s Musicas*. So
    checking a lyrics result against the stored artist alone throws away
    correct matches. The performer is usually sitting in the title instead,
    on one side of the dash, so both sides count as candidates.
    """
    names = [artist] if artist else []
    cleaned = _TITLE_NOISE.sub("", title or "").strip(" -\u2013\u2014")
    for dash in (" - ", " \u2013 ", " \u2014 "):
        if dash in cleaned:
            left, right = cleaned.split(dash, 1)
            names += [left.strip(), right.strip()]
            break
    return [n for n in names if n]


def _title_variants(title: str, artist: str) -> list[tuple[str, str]]:
    """Progressively looser (title, artist) guesses for lyric lookups."""
    title = (title or "").strip()
    artist = (artist or "").split(",")[0].strip()

    cleaned = _TITLE_NOISE.sub("", title).strip(" -\u2013\u2014")
    # "Artist - Song" is how a lot of uploads are named.
    split_artist, split_title = "", ""
    for dash in (" - ", " \u2013 ", " \u2014 "):
        if dash in cleaned:
            left, right = cleaned.split(dash, 1)
            split_artist, split_title = left.strip(), right.strip()
            break

    # Keyword stripping only knows English; fall back to dropping every
    # bracketed segment, which handles things like "[Oficialus Klipas]".
    bare = re.sub(r"[\(\[][^\)\]]*[\)\]]", "", title).strip(" -\u2013\u2014")
    bare_artist, bare_title = "", ""
    for dash in (" - ", " \u2013 ", " \u2014 "):
        if dash in bare:
            left, right = bare.split(dash, 1)
            bare_artist, bare_title = left.strip(), right.strip()
            break

    candidates: list[tuple[str, str]] = []

    def add(t: str, a: str) -> None:
        t, a = t.strip(" -\u2013\u2014"), a.strip()
        if t and (t, a) not in candidates:
            candidates.append((t, a))

    add(cleaned, artist)
    if split_title:
        add(split_title, artist or split_artist)
        add(split_title, split_artist)
        # And the other way round. "Song - Artist" is just as common an upload
        # title as "Artist - Song", and only guessing one of the two meant a
        # track stored as "I'd Rather Go Blind - Beth Hart" was searched for as
        # a song called "Beth Hart" - which finds nothing, while the words are
        # sitting there under the obvious reading.
        add(split_artist, split_title)
    add(bare, artist)
    if bare_title:
        add(bare_title, artist or bare_artist)
        add(bare_title, bare_artist)
        add(bare_artist, bare_title)
    add(_FEAT.sub("", cleaned), artist)
    if split_title:
        add(_FEAT.sub("", split_title), artist or split_artist)
    if bare_title:
        add(_FEAT.sub("", bare_title), artist or bare_artist)
        add(_FEAT.sub("", bare_title), "")
    add(cleaned, "")
    return candidates


def _thumb(item: dict, want: int = 400) -> str | None:
    """Pick the smallest thumbnail at least `want` px wide, else the largest.

    Both spellings are accepted on purpose. Search, album and artist results
    carry `thumbnails`, but a watch playlist - which is what a radio or an
    artist shuffle returns - spells it `thumbnail`. Reading only the plural
    meant every radio track arrived with no artwork, and since played tracks
    are written to the history, the Recently played row went blank too.
    """
    thumbs = item.get("thumbnails") or item.get("thumbnail") or []
    if isinstance(thumbs, dict):          # a lone thumbnail, not a list of sizes
        thumbs = [thumbs]
    if not thumbs:
        return None
    big_enough = [t for t in thumbs if t.get("width", 0) >= want]
    chosen = min(big_enough, key=lambda t: t["width"]) if big_enough else thumbs[-1]
    return chosen.get("url")


def _artists(item: dict) -> str:
    """Human-readable byline.

    `author` comes back as a dict, a list of dicts or a plain string depending
    on the endpoint, so every shape has to be handled - stringifying the dict
    put raw Python into the UI.
    """
    names = [a["name"] for a in (item.get("artists") or [])
             if isinstance(a, dict) and a.get("name")]
    if names:
        return ", ".join(names)
    for key in ("author", "artist", "channelName"):
        value = item.get(key)
        if isinstance(value, dict):
            if value.get("name"):
                return str(value["name"])
        elif isinstance(value, list):
            picked = [v["name"] for v in value if isinstance(v, dict) and v.get("name")]
            if picked:
                return ", ".join(picked)
        elif isinstance(value, str) and value:
            return value
    return ""


def _duration_seconds(item: dict) -> int:
    secs = item.get("duration_seconds")
    if isinstance(secs, int):
        return secs
    text = item.get("duration") or item.get("length") or ""
    parts = [p for p in str(text).split(":") if p.isdigit()]
    total = 0
    for part in parts:
        total = total * 60 + int(part)
    return total


def normalise(item: dict) -> dict | None:
    """Turn any ytmusicapi result into the shape the UI renders."""
    if not isinstance(item, dict):
        return None
    kind = (item.get("resultType") or item.get("type") or "").lower()

    if item.get("videoId") and kind in ("", "song", "video"):
        kind = kind or SONG
        subtitle = _artists(item)
        album = item.get("album")
        album_name = album.get("name") if isinstance(album, dict) else None
        if not subtitle and album_name:
            subtitle = album_name
        return {
            "kind": VIDEO if kind == "video" else SONG,
            "id": item["videoId"],
            "title": item.get("title") or "",
            "subtitle": subtitle,
            "thumb": _thumb(item),
            "duration": _duration_seconds(item),
                "album": album_name,
            "artists": _artists(item),
        }

    if kind == "album" or (item.get("browseId", "").startswith("MPRE")):
        return {
            "kind": ALBUM,
            "id": item.get("browseId"),
            "title": item.get("title") or "",
            "subtitle": _artists(item) or item.get("year") or "",
            "thumb": _thumb(item),
        }

    if kind == "artist" or item.get("channelId"):
        return {
            "kind": ARTIST,
            "id": item.get("browseId") or item.get("channelId"),
            "title": item.get("artist") or item.get("title") or "",
            "subtitle": item.get("subscribers") and f"{item['subscribers']} subscribers" or "",
            "thumb": _thumb(item),
        }

    if kind in ("playlist", "watch_playlist") or item.get("playlistId"):
        pid = item.get("browseId") or item.get("playlistId") or ""
        return {
            "kind": PLAYLIST,
            "id": pid,
            "title": item.get("title") or "",
            "subtitle": item.get("description") or _artists(item) or (
                f"{item['itemCount']} songs" if item.get("itemCount") else ""),
            "thumb": _thumb(item),
        }
    return None


class Api:
    """Thin, thread-safe facade over ytmusicapi and yt-dlp."""

    def __init__(self) -> None:
        self._ytm: YTMusic | None = None
        self._lock = threading.Lock()
        # requests.Session is not thread-safe, so anything run in parallel gets
        # its own client rather than sharing one across threads.
        self._local = threading.local()
        # Resolved stream URLs. Working one out costs yt-dlp a round trip
        # (~1.3s measured), and it was being paid again on every replay.
        self._stream_cache: dict[str, tuple[str, dict, float]] = {}
        self._lyrics_cache: OrderedDict[str, tuple[dict | None, float]] = OrderedDict()
        self._lyrics_lock = threading.Lock()

    @property
    def ytm(self) -> YTMusic:
        with self._lock:
            if self._ytm is None:
                self._ytm = YTMusic()
            return self._ytm

    @property
    def ytm_local(self) -> YTMusic:
        """A client owned by the calling thread, for parallel work."""
        client = getattr(self._local, "ytm", None)
        if client is None:
            client = YTMusic()
            self._local.ytm = client
        return client

    # ---------------------------------------------------------------- browse

    def home(self, limit: int = 8) -> list[dict]:
        shelves = []
        for shelf in self.ytm.get_home(limit=limit):
            items = [n for n in (normalise(i) for i in shelf.get("contents", [])) if n]
            if items:
                shelves.append({"title": shelf.get("title") or "", "items": items})
        return shelves

    def charts(self, country: str = "ZZ") -> list[dict]:
        data = self.ytm.get_charts(country)
        shelves = []
        for key, label in (("songs", "Top songs"), ("videos", "Top videos"), ("artists", "Top artists")):
            section = data.get(key)
            entries = section.get("items") if isinstance(section, dict) else section
            items = [n for n in (normalise(i) for i in (entries or [])) if n]
            if items:
                shelves.append({"title": label, "items": items})
        return shelves

    def mood_categories(self) -> list[dict]:
        out = []
        for section, entries in (self.ytm.get_mood_categories() or {}).items():
            for entry in entries:
                out.append({"title": entry.get("title", ""), "params": entry.get("params", ""),
                            "section": section})
        return out

    def mood_playlists(self, params: str) -> list[dict]:
        """Items in a mood / genre category.

        Not ytmusicapi's get_mood_playlists(): these pages mix playlists with
        music videos, and its parser looks for a browseId on the title run,
        which videos do not have - one video raises and the whole page is lost.
        Parsing the response here keeps the videos as playable entries.
        """
        response = self.ytm._send_request(
            "browse", {"browseId": "FEmusic_moods_and_genres_category", "params": params})
        items: list[dict] = []
        seen: set[str] = set()
        for section in self._browse_sections(response):
            for renderer in self._shelf_items(section):
                parsed = self._parse_two_row_item(renderer)
                if parsed and parsed["id"] not in seen:
                    seen.add(parsed["id"])
                    items.append(parsed)
        return items

    @staticmethod
    def _browse_sections(response: dict) -> list[dict]:
        try:
            tabs = response["contents"]["singleColumnBrowseResultsRenderer"]["tabs"]
            return tabs[0]["tabRenderer"]["content"]["sectionListRenderer"]["contents"]
        except (KeyError, IndexError, TypeError):
            return []

    @staticmethod
    def _shelf_items(section: dict) -> list[dict]:
        out = []
        for key in ("gridRenderer", "musicCarouselShelfRenderer",
                    "musicImmersiveCarouselShelfRenderer"):
            shelf = section.get(key)
            if not isinstance(shelf, dict):
                continue
            for entry in (shelf.get("items") or shelf.get("contents") or []):
                renderer = entry.get("musicTwoRowItemRenderer")
                if isinstance(renderer, dict):
                    out.append(renderer)
        return out

    @staticmethod
    def _parse_two_row_item(renderer: dict) -> dict | None:
        runs = (renderer.get("title") or {}).get("runs") or []
        title = runs[0].get("text") if runs else None
        if not title:
            return None
        subtitle = " ".join(
            r.get("text", "") for r in ((renderer.get("subtitle") or {}).get("runs") or []))

        thumbs = []
        try:
            thumbs = (renderer["thumbnailRenderer"]["musicThumbnailRenderer"]
                      ["thumbnail"]["thumbnails"])
        except (KeyError, TypeError):
            pass
        thumb = _thumb({"thumbnails": thumbs})

        endpoint = renderer.get("navigationEndpoint") or {}
        browse = endpoint.get("browseEndpoint") or {}
        browse_id = browse.get("browseId")
        if browse_id:
            page_type = ""
            try:
                page_type = (browse["browseEndpointContextSupportedConfigs"]
                             ["browseEndpointContextMusicConfig"]["pageType"])
            except (KeyError, TypeError):
                pass
            if "ARTIST" in page_type or browse_id.startswith("UC"):
                kind = ARTIST
            elif "ALBUM" in page_type or browse_id.startswith("MPRE"):
                kind = ALBUM
            else:
                kind = PLAYLIST
            return {"kind": kind, "id": browse_id, "title": title,
                    "subtitle": subtitle.strip(" \u2022"), "thumb": thumb}

        video_id = (endpoint.get("watchEndpoint") or {}).get("videoId")
        if video_id:
            music_type = ""
            try:
                music_type = (endpoint["watchEndpoint"]["watchEndpointMusicSupportedConfigs"]
                              ["watchEndpointMusicConfig"]["musicVideoType"])
            except (KeyError, TypeError):
                pass
            kind = VIDEO if "OMV" in music_type or "UGC" in music_type else SONG
            return {"kind": kind, "id": video_id, "title": title,
                    "subtitle": subtitle.strip(" \u2022"), "thumb": thumb, "duration": 0}
        return None

    def search(self, query: str, filter_: str | None = None, limit: int = 20) -> list[dict]:
        if filter_ is not None:
            results = self.ytm.search(query, filter=filter_, limit=limit)
            return [n for n in (normalise(r) for r in results) if n]

        # The unfiltered endpoint returns songs with no artists and no album -
        # that data only comes back when the songs filter is applied, so take
        # the song rows from there and keep everything else from the mixed
        # page. The two pages are independent, so they are fetched together
        # rather than one after the other.
        with ThreadPoolExecutor(max_workers=2) as pool:
            mixed_job = pool.submit(
                lambda: self.ytm_local.search(query, limit=limit))
            songs_job = pool.submit(
                lambda: self.ytm_local.search(query, filter="songs", limit=limit))
            try:
                mixed = mixed_job.result()
            except Exception:
                mixed = []
            try:
                songs = songs_job.result()
            except Exception:
                songs = []

        items = [n for n in (normalise(r) for r in mixed) if n]
        enriched = [n for n in (normalise(r) for r in songs) if n]
        if not enriched:
            return items
        others = [i for i in items if i["kind"] not in (SONG, VIDEO)]
        return enriched + others

    def search_sources(self, query: str, sources: list[str], limit: int = 15) -> dict[str, list[dict]]:
        """Search the non-YouTube sources. One dead source must not sink search."""
        from . import sources as source_mod
        with ThreadPoolExecutor(max_workers=max(1, len(sources))) as pool:
            jobs = {name: pool.submit(source_mod.search, name, query, limit)
                    for name in sources}
        found = {}
        for name, job in jobs.items():
            try:
                results = job.result()
            except Exception:
                continue
            if results:
                found[name] = results
        return found

    def search_suggestions(self, query: str) -> list[str]:
        try:
            return [s for s in self.ytm.get_search_suggestions(query) if isinstance(s, str)]
        except Exception:
            return []

    # ---------------------------------------------------------------- detail

    def playlist(self, playlist_id: str, limit: int | None = 200) -> dict:
        pid = playlist_id[2:] if playlist_id.startswith("VL") else playlist_id
        data = self.ytm.get_playlist(pid, limit=limit)
        tracks = [n for n in (normalise(t) for t in data.get("tracks", [])) if n]
        return {
            "kind": PLAYLIST,
            "id": playlist_id,
            "title": data.get("title") or "",
            "subtitle": _artists(data),
            "description": data.get("description") or "",
            "thumb": _thumb(data, 600),
            "count": data.get("trackCount") or len(tracks),
            "tracks": tracks,
        }

    def album(self, browse_id: str) -> dict:
        data = self.ytm.get_album(browse_id)
        tracks = []
        for track in data.get("tracks", []):
            norm = normalise(track)
            if norm:
                # Album tracks carry no thumbnail of their own.
                norm["thumb"] = norm["thumb"] or _thumb(data, 600)
                norm["album"] = data.get("title")
                tracks.append(norm)
        return {
            "kind": ALBUM,
            "id": browse_id,
            "title": data.get("title") or "",
            "subtitle": _artists(data),
            "description": data.get("description") or "",
            "thumb": _thumb(data, 600),
            "count": len(tracks),
            "tracks": tracks,
            "year": data.get("year"),
        }

    def artist(self, channel_id: str) -> dict:
        data = self.ytm.get_artist(channel_id)
        songs = (data.get("songs") or {}).get("results") or []
        tracks = [n for n in (normalise(s) for s in songs) if n]
        shelves = []
        for key, label in (("albums", "Albums"), ("singles", "Singles"), ("videos", "Videos")):
            entries = (data.get(key) or {}).get("results") or []
            items = [n for n in (normalise(e) for e in entries) if n]
            if items:
                shelves.append({"title": label, "items": items})
        return {
            "kind": ARTIST,
            "id": channel_id,
            "title": data.get("name") or "",
            "subtitle": data.get("subscribers") and f"{data['subscribers']} subscribers" or "",
            "description": data.get("description") or "",
            "thumb": _thumb(data, 600),
            "tracks": tracks,
            "shelves": shelves,
            "shuffle_id": (data.get("shuffleId") or None),
            "radio_id": (data.get("radioId") or None),
        }

    def artwork_for(self, video_id: str) -> str | None:
        """The cover for one track, for repairing history saved without one."""
        video_id = video_id.split("#t=")[0]
        try:
            data = self.ytm.get_watch_playlist(videoId=video_id, limit=1)
        except Exception as exc:  # noqa: BLE001 - one dead id must not stop the rest
            log.debug("artwork lookup failed for %s: %s", video_id, exc)
            return None
        track = (data.get("tracks") or [None])[0]
        return _thumb(track) if isinstance(track, dict) else None

    def artist_songs(self, channel_id: str, limit: int = 200) -> list[dict]:
        """Everything by an artist, not just the handful on their page.

        An artist page carries a "songs" shelf of five or so, and shuffling
        those replayed the same few every time. YouTube Music publishes a
        shuffle playlist for the whole catalogue on the same page, so this
        follows that instead and only falls back to the visible tracks when
        the page does not offer one.
        """
        detail = self.artist(channel_id)
        for key in ("shuffle_id", "radio_id"):
            target = detail.get(key)
            if not target:
                continue
            try:
                found = self.radio(playlist_id=target, limit=limit)
            except Exception as exc:  # noqa: BLE001 - fall through to the shelf
                log.debug("artist %s via %s failed: %s", channel_id, key, exc)
                continue
            if found:
                return found
        return detail.get("tracks") or []

    def radio(self, video_id: str | None = None, playlist_id: str | None = None,
              shuffle: bool = False, limit: int = 50) -> list[dict]:
        """Queue continuation - what YouTube Music would play next."""
        data = self.ytm.get_watch_playlist(videoId=video_id, playlistId=playlist_id,
                                           limit=limit, shuffle=shuffle)
        return [n for n in (normalise(t) for t in data.get("tracks", [])) if n]

    def radio_for(self, track: dict) -> list[dict]:
        """"Start radio" from any track. A song inside a long video has no
        radio of its own, so the same song is found in the catalogue first."""
        if not splits_mod.segment_of(track):
            return self.radio(video_id=track["id"])
        wanted = radio_mod.song_key(track)
        query = f"{radio_mod.primary_artist(track.get('subtitle') or '')} {track.get('title') or ''}"
        found = self.search(query.strip(), filter_="songs", limit=5)
        match = next((f for f in found if radio_mod.song_key(f) == wanted), None)
        if match is None:
            return []
        return self.radio(video_id=match["id"])

    def song_radio(self, track: dict, limit: int = radio_mod.LIMIT) -> list[dict]:
        """A radio grown from one song: its sound, and more by its band.

        The song's own YouTube Music radio supplies style, mood and feeling;
        the artist's catalogue supplies the band. `radio.blend` threads the
        two together. Returns nothing when the song cannot be placed in the
        catalogue at all - the caller then carries on as it would have.
        """
        video_id = track.get("id") or ""
        if track.get("source") not in (None, "", "youtube") or splits_mod.segment_of(track):
            # A SoundCloud, Bandcamp or local song has no radio of its own, so
            # find the same song in the catalogue and grow it from there.
            wanted = radio_mod.song_key(track)
            video_id = ""
            query = f"{radio_mod.primary_artist(track.get('subtitle') or '')} {track.get('title') or ''}"
            for found in self.search(query.strip(), filter_="songs", limit=5):
                if radio_mod.song_key(found) == wanted:
                    video_id = found["id"]
                    break
            if not video_id:
                return []

        data = self.ytm_local.get_watch_playlist(videoId=video_id, limit=limit)
        raw = data.get("tracks") or []
        similar = [n for n in (normalise(t) for t in raw) if n]

        by_artist: list[dict] = []
        artists = (raw[0].get("artists") or []) if raw else []
        channel = next((a.get("id") for a in artists if a.get("id")), None)
        if channel:
            try:
                by_artist = [t for t in self.artist_songs(channel, limit=60)
                             if t.get("kind") in (SONG, VIDEO)]
            except Exception as exc:  # noqa: BLE001 - the song's radio still stands
                log.debug("artist songs for radio failed: %s", exc)
            random.shuffle(by_artist)
        return radio_mod.blend(track, similar, by_artist, limit=limit)

    def lyrics(self, video_id: str, track: dict | None = None,
               refresh: bool = False) -> dict | None:
        """Lyrics for a track, from whichever source has them.

        Synced lyrics from *any* provider beat plain text from a closer one -
        a wall of untimed text cannot follow the song, so it is the last resort
        rather than the first answer.

        Cached: the words for a track do not change, and four providers is an
        expensive way to learn that twice. `refresh` drops the entry first, so
        a deliberate retry really does go back out.

        Returns {"text", "source", "lines": [(ms, text)] | None, "provider"}.
        """
        if refresh:
            self._forget_lyrics(video_id)
        else:
            hit = self._cached_lyrics(video_id)
            if hit is not _LYRICS_MISS:
                return hit

        result = self._lookup_lyrics(video_id, track)
        self._remember_lyrics(video_id, result, track)
        return result

    # ------------------------------------------------------------ lyric cache

    def _cached_lyrics(self, video_id: str):
        """The cached answer, or the _LYRICS_MISS sentinel when there is none.

        A sentinel rather than None because "we looked and there are no
        lyrics" is itself worth caching - otherwise every visit to the tab
        re-asks four providers for a song that has none.
        """
        with self._lyrics_lock:
            entry = self._lyrics_cache.get(video_id)
            if entry is None:
                return _LYRICS_MISS
            value, expires_at = entry
            if time.time() >= expires_at:
                del self._lyrics_cache[video_id]
                return _LYRICS_MISS
            self._lyrics_cache.move_to_end(video_id)
            return value

    def _remember_lyrics(self, video_id: str, value: dict | None,
                         track: dict | None) -> None:
        if not video_id:
            return
        song = int((track or {}).get("duration") or 0)
        # Comfortably past the end of the song either way, so skipping back or
        # repeating costs nothing; a miss expires sooner, so lyrics published
        # later are not written off for the whole session.
        ttl = max(3600, song * 3) if value else max(600, song * 2)
        with self._lyrics_lock:
            self._lyrics_cache[video_id] = (value, time.time() + ttl)
            self._lyrics_cache.move_to_end(video_id)
            while len(self._lyrics_cache) > _LYRICS_CACHE_MAX:
                self._lyrics_cache.popitem(last=False)

    def _forget_lyrics(self, video_id: str) -> None:
        with self._lyrics_lock:
            self._lyrics_cache.pop(video_id, None)

    def _lookup_lyrics(self, video_id: str, track: dict | None) -> dict | None:
        plain: list[dict] = []

        youtube = None if "#t=" in (video_id or "") else self._youtube_lyrics(video_id)
        if youtube and youtube.get("lines"):
            return youtube
        if youtube and youtube.get("text"):
            plain.append(youtube)

        if track:
            for fetch in (self._lrclib_lyrics, self._netease_lyrics, self._kugou_lyrics):
                try:
                    found = fetch(track)
                except Exception as exc:  # noqa: BLE001 - one bad provider must not stop the rest
                    log.debug("%s failed: %s", fetch.__name__, exc)
                    continue
                if found and found.get("lines"):
                    return found
                if found and found.get("text"):
                    plain.append(found)

        return plain[0] if plain else None

    # ---------------------------------------------------- more lyric sources

    @staticmethod
    def _lyric_result(lrc: str, provider: str) -> dict | None:
        lines = _parse_lrc(lrc)
        if not lines:
            return None
        # LRC files often carry credit lines at 00:00; they are not lyrics.
        cleaned = [(ms, text) for ms, text in lines
                   if text and not _CREDIT_LINE.match(text)]
        if not cleaned:
            return None
        return {"text": "\n".join(t for _, t in cleaned), "source": provider,
                "lines": cleaned, "provider": provider}

    def _netease_lyrics(self, track: dict) -> dict | None:
        headers = {"User-Agent": "Mozilla/5.0", "Referer": "https://music.163.com/"}
        duration = int(track.get("duration") or 0)
        known_artist = track.get("artists") or track.get("subtitle") or ""
        plausible = _plausible_artists(track.get("title") or "", known_artist)
        for title, artist in _title_variants(track.get("title") or "", known_artist):
            query = f"{title} {artist}".strip()
            response = requests.get("https://music.163.com/api/search/get",
                                    params={"s": query, "type": 1, "limit": 5},
                                    headers=headers, timeout=12)
            songs = ((response.json().get("result") or {}).get("songs")) or []
            for song in songs:
                if duration and abs(int(song.get("duration", 0)) / 1000 - duration) > 20:
                    continue
                # Same trap as LRCLIB: a fuzzy title search returns other
                # people's songs, and a matching runtime does not make it ours.
                if plausible and not any(
                        _artist_matches(n, a.get("name") or "")
                        for a in (song.get("artists") or [])
                        for n in plausible):
                    continue
                lyric = requests.get("https://music.163.com/api/song/lyric",
                                     params={"id": song["id"], "lv": 1, "kv": 1, "tv": -1},
                                     headers=headers, timeout=12)
                result = self._lyric_result(
                    (lyric.json().get("lrc") or {}).get("lyric") or "", "NetEase")
                if result:
                    return result
        return None

    def _kugou_lyrics(self, track: dict) -> dict | None:
        headers = {"User-Agent": "Mozilla/5.0"}
        duration = int(track.get("duration") or 0)
        for title, artist in _title_variants(
                track.get("title") or "", track.get("artists") or track.get("subtitle") or ""):
            query = f"{title} {artist}".strip()
            search = requests.get("http://mobilecdn.kugou.com/api/v3/search/song",
                                  params={"format": "json", "keyword": query,
                                          "page": 1, "pagesize": 5},
                                  headers=headers, timeout=12)
            songs = ((search.json().get("data") or {}).get("info")) or []
            for song in songs:
                if duration and abs(int(song.get("duration", 0)) - duration) > 20:
                    continue
                candidates = requests.get(
                    "http://krcs.kugou.com/search",
                    params={"ver": 1, "man": "yes", "client": "mobi", "hash": song["hash"]},
                    headers=headers, timeout=12).json().get("candidates") or []
                for candidate in candidates[:3]:
                    payload = requests.get(
                        "http://lyrics.kugou.com/download",
                        params={"ver": 1, "client": "pc", "id": candidate["id"],
                                "accesskey": candidate["accesskey"],
                                "fmt": "lrc", "charset": "utf8"},
                        headers=headers, timeout=12).json().get("content", "")
                    if not payload:
                        continue
                    lrc = base64.b64decode(payload).decode("utf-8", "ignore")
                    result = self._lyric_result(lrc, "KuGou")
                    if result:
                        return result
        return None

    def _youtube_lyrics(self, video_id: str) -> dict | None:
        try:
            watch = self.ytm.get_watch_playlist(videoId=video_id, limit=1)
            browse_id = watch.get("lyrics")
            if not browse_id:
                return None
            try:
                data = self.ytm.get_lyrics(browse_id, timestamps=True)
            except Exception:
                data = self.ytm.get_lyrics(browse_id)
        except Exception as exc:  # noqa: BLE001
            log.debug("youtube lyrics failed: %s", exc)
            return None
        if not data:
            return None
        raw = data.get("lyrics")
        if isinstance(raw, list):  # timed lyrics
            lines = [(int(getattr(line, "start_time", 0) or 0), str(getattr(line, "text", "")))
                     for line in raw]
            return {"text": "\n".join(t for _, t in lines),
                    "source": data.get("source") or "YouTube Music",
                    "lines": lines, "provider": "YouTube Music"}
        return {"text": raw or "", "source": data.get("source") or "YouTube Music",
                "lines": None, "provider": "YouTube Music"}

    def _lrclib_lyrics(self, track: dict) -> dict | None:
        title = track.get("title") or ""
        artist = track.get("artists") or track.get("subtitle") or ""
        album = track.get("album") or ""
        duration = int(track.get("duration") or 0)

        # Timed lyrics are the whole point of the pane, so an untimed hit is
        # kept aside rather than returned: a later variant may still have a
        # timed version. Settling for the first hit is why the same song could
        # follow along on one device and sit there as a static wall on
        # another - the two had slightly different titles or artists, so they
        # entered the loop at different variants.
        plain: dict | None = None
        plausible = _plausible_artists(title, artist)
        for candidate_title, candidate_artist in _title_variants(title, artist):
            if not candidate_artist:
                hits = [self._lrclib_search(candidate_title, "", duration,
                                            known_artist=plausible)]
            else:
                hits = [self._lrclib_get(candidate_title, candidate_artist, album,
                                         duration, known_artist=plausible),
                        self._lrclib_search(candidate_title, candidate_artist, duration,
                                            known_artist=plausible)]
            for hit in hits:
                if not hit:
                    continue
                if hit.get("lines"):
                    return hit
                if plain is None:
                    plain = hit
        return plain

    def _lrclib_request(self, path: str, params: dict):
        try:
            response = requests.get(f"{LRCLIB}/{path}", params=params,
                                    headers=LRCLIB_HEADERS, timeout=15)
        except Exception as exc:  # noqa: BLE001
            log.debug("lrclib %s failed: %s", path, exc)
            return None
        if response.status_code != 200:
            return None
        try:
            return response.json()
        except ValueError:
            return None

    @staticmethod
    def _lrclib_format(entry: dict) -> dict | None:
        if not isinstance(entry, dict) or entry.get("instrumental"):
            return None
        synced = entry.get("syncedLyrics") or ""
        plain = entry.get("plainLyrics") or ""
        lines = _parse_lrc(synced) if synced else None
        text = "\n".join(t for _, t in lines) if lines else plain
        if not text.strip():
            return None
        return {"text": text, "source": "LRCLIB", "lines": lines or None,
                "provider": "LRCLIB"}

    def _lrclib_get(self, title: str, artist: str, album: str, duration: int,
                    known_artist: str = "") -> dict | None:
        params = {"track_name": title, "artist_name": artist}
        if album:
            params["album_name"] = album
        if duration:
            # LRCLIB only matches within a couple of seconds, so a bad duration
            # is worse than none - retry without it.
            entry = self._lrclib_request("get", {**params, "duration": duration})
            if self._owns(entry, known_artist):
                formatted = self._lrclib_format(entry)
                if formatted:
                    return formatted
        entry = self._lrclib_request("get", params)
        if not self._owns(entry, known_artist):
            return None
        return self._lrclib_format(entry) if entry else None

    @staticmethod
    def _owns(entry, known_artist: str) -> bool:
        """Whether an LRCLIB entry belongs to the artist we know about."""
        if not entry or not known_artist:
            return bool(entry)
        plausible = known_artist if isinstance(known_artist, list) else [known_artist]
        found = (entry or {}).get("artistName") or ""
        return any(_artist_matches(n, found) for n in plausible)

    def _lrclib_search(self, title: str, artist: str, duration: int,
                       known_artist: str = "") -> dict | None:
        params = {"track_name": title}
        if artist:
            params["artist_name"] = artist
        results = self._lrclib_request("search", params)
        if not isinstance(results, list) or not results:
            return None
        # A title-only search is worth making, but only the artist we actually
        # know decides whether a result belongs to this song. Without this a
        # search for "Open Invitation" answers with a different artist's song
        # of the same name - and sometimes of nearly the same length, so the
        # runtime check does not catch it either.
        if known_artist:
            plausible = known_artist if isinstance(known_artist, list) else [known_artist]
            owned = [e for e in results
                     if any(_artist_matches(n, e.get("artistName") or "")
                            for n in plausible)]
            if not owned:
                return None
            results = owned
        if duration:
            # Fuzzy search will happily match a 4-minute song to an hour-long
            # mix, so prefer entries whose runtime is in the same ballpark.
            near = [e for e in results
                    if abs(int(e.get("duration") or 0) - duration) <= 20]
            if near:
                results = sorted(
                    near, key=lambda e: abs(int(e.get("duration") or 0) - duration))
            # Nothing close is not the same as nothing: a live, acoustic or
            # session recording never matches the studio runtime, and the words
            # are identical anyway. Rather than give up, fall through to the
            # unfiltered list - having already searched on title and artist.
            else:
                results = sorted(
                    results, key=lambda e: abs(int(e.get("duration") or 0) - duration))[:6]
        # Prefer an entry that actually carries synced lyrics.
        for entry in sorted(results, key=lambda e: not e.get("syncedLyrics"))[:6]:
            formatted = self._lrclib_format(entry)
            if formatted:
                return formatted
        return None

    # ---------------------------------------------------------------- stream

    def prefetch(self, track: dict) -> None:
        """Resolve ahead of time so the next track starts without a wait."""
        try:
            self.stream(track)
        except Exception:
            pass

    def stream(self, track: dict | str, retry_on_403: bool = True) -> tuple[str, dict]:
        """Resolve a playable audio URL plus the headers it must be fetched with.

        Takes a track dict (any source) or a bare YouTube video id. Non-YouTube
        sources carry the page URL in `url`; yt-dlp extracts all of them.

        A stale yt-dlp player cache makes YouTube hand back URLs that 403 on
        first byte, so on failure we wipe the cache once and retry - that is a
        real failure mode, not a hypothetical one.
        """
        if not isinstance(track, str) and splits_mod.segment_of(track):
            # A song inside a video streams from the video: one URL for all of
            # its songs, cached under the video's own id.
            track = splits_mod.parent_id(track)
        key = track if isinstance(track, str) else track.get("id")
        if key:
            hit = self._stream_cache.get(key)
            if hit and hit[2] > time.time():
                return hit[0], hit[1]

        if isinstance(track, str):
            target = f"https://music.youtube.com/watch?v={track}"
        else:
            # A file on disk needs no extractor at all.
            if track.get("source") == "local":
                from . import local as local_mod
                from . import sync as sync_mod
                path = local_mod.resolve(track, sync_mod.music_folders(),
                                         sync_mod.shared_music_dir())
                if path is None:
                    raise RuntimeError(f"Missing file: {track.get('url')}")
                import gi
                gi.require_version("Gst", "1.0")
                from gi.repository import Gst
                return Gst.filename_to_uri(path), {}
            target = track.get("url") or f"https://music.youtube.com/watch?v={track['id']}"
        opts = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "noplaylist": True,
            # Opus first: decoding it needs no gstreamer-libav.
            "format": "bestaudio[acodec=opus]/bestaudio/best",
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(target, download=False)
        except Exception as exc:
            if retry_on_403 and _YTDLP_CACHE.exists():
                log.warning("stream extraction failed (%s); clearing yt-dlp cache", exc)
                shutil.rmtree(_YTDLP_CACHE, ignore_errors=True)
                return self.stream(track, retry_on_403=False)
            raise
        url, headers = info["url"], (info.get("http_headers") or {})
        if key:
            # YouTube states the expiry in the URL; anything else gets
            # half an hour, well inside any sane lifetime.
            match = re.search(r"[?&]expire=(\d+)", url)
            expires = int(match.group(1)) - 60 if match else time.time() + 1800
            self._stream_cache[key] = (url, headers, expires)
        return url, headers

    def forget_stream(self, key: str | None) -> None:
        """Drop one cached URL, after it turned out to be dead.

        A URL that 403s is still a URL: without this the cache hands the same
        dead one back on every retry until it expires, and the song simply
        refuses to play for the next half hour.
        """
        if key:
            self._stream_cache.pop(key, None)

    @staticmethod
    def clear_stream_cache() -> None:
        shutil.rmtree(_YTDLP_CACHE, ignore_errors=True)


def watch_url(item: dict) -> str:
    seg = splits_mod.segment_of(item)
    if seg:
        return f"https://music.youtube.com/watch?v={seg[0]}&t={seg[1] // 1000}"
    if item.get("kind") in (SONG, VIDEO):
        return f"https://music.youtube.com/watch?v={item['id']}"
    if item.get("kind") == PLAYLIST:
        pid = item["id"]
        return f"https://music.youtube.com/playlist?list={pid[2:] if pid.startswith('VL') else pid}"
    return f"https://music.youtube.com/browse/{item.get('id', '')}"
