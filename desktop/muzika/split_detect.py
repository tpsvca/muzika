"""Finding the songs inside a long video. Slow work: run it off the main loop.

In order of cost, stopping at the first that answers:

1. **Chapters.** yt-dlp returns them with the metadata it fetches anyway, and
   it already turns a timestamped tracklist in the description into chapters.
2. **Description timestamps** in forms yt-dlp does not read ("00:00-02:57 X").
3. **Silence.** ffmpeg reads the audio (from the shared audio cache, which
   the player then plays from) and reports the gaps between songs. On real mixes these
   matched the uploader's own chapters to within 1.4 s.
4. **Names for the parts**: the album the description links to, or an album by
   the uploader whose length fits the video, gives every part its title - and
   places the cuts that a crossfade hid. Parts that are the same audio again
   share a name. What is still unnamed is sampled and asked of Shazam, which
   only counts when two samples of the part agree.

Measured on 2026-12-10 against a nine-video playlist; see
docs/song-splitting-plan-2026-12-10.html.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import warnings

import requests

from . import splits

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
MB_UA = "Muzika/1.16 ( https://github.com/tpsvca/muzika )"
TIMEOUT = 15

SILENCE_NOISE_DB = -40
SILENCE_MIN_S = 1.0
#: Two parts count as the same song when their sound matches this well;
#: different songs on the same mix scored 0.3-0.5, repeats 0.79-0.84.
SAME_SONG = 0.7


# ------------------------------------------------------------------ video

_INFO: dict[str, tuple[float, dict]] = {}
_INFO_TTL_S = 30 * 60


def video_info(video_id: str) -> dict:
    """The video's metadata - kept a while: the quick look and the full one
    after it would otherwise ask twice."""
    hit = _INFO.get(video_id)
    if hit and time.time() - hit[0] < _INFO_TTL_S:
        return hit[1]
    info = _video_info(video_id)
    _INFO[video_id] = (time.time(), info)
    return info


def _video_info(video_id: str) -> dict:
    # In a process of its own: yt-dlp's work is pure Python, and twenty
    # quick looks after a search would otherwise hold the interpreter lock
    # the player needs to start a song.
    cmd = [sys.executable, "-m", "yt_dlp", "-J", "--skip-download", "--no-playlist",
           "--no-warnings", "-f", "worstaudio[acodec=opus]/worstaudio/bestaudio",
           f"https://www.youtube.com/watch?v={video_id}"]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(((done.stderr or "").strip().splitlines() or ["yt-dlp failed"])[-1])
    info = json.loads(done.stdout)
    return {
        "duration": float(info.get("duration") or 0),
        "title": info.get("title") or "",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "description": info.get("description") or "",
        "chapters": info.get("chapters") or [],
        "thumb": info.get("thumbnail"),
    }


def fetch_audio(video_id: str, folder: str, duration_s: float) -> str:
    """The video's audio on disk, from the shared audio cache.

    Silence detection, the repeat check and Shazam samples all read this one
    local file, and the player plays it afterwards: a mix that is split is
    downloaded once. Reading YouTube's URL directly is throttled to about
    real time, while yt-dlp's chunked download takes seconds (an 80-minute
    mix: 12 s). ``folder`` and ``duration_s`` are no longer needed.
    """
    from . import audio_cache
    return str(audio_cache.shared().fetch(video_id))


def silence_cuts(path: str) -> list[float]:
    """Midpoints of the silences in an audio file, in seconds."""
    cmd = ["ffmpeg", "-hide_banner", "-nostats", "-vn", "-i", path,
           "-af", f"silencedetect=noise={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_S}", "-f", "null", "-"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=900).stderr
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", out)]
    ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", out)]
    return [round((s + e) / 2, 2) for s, e in zip(starts, ends)]


def clip(path: str, start_s: float, length_s: float, rate: int = 8000) -> bytes:
    """Mono 16-bit PCM of one stretch of the file."""
    cmd = ["ffmpeg", "-v", "quiet", "-ss", f"{max(0.0, start_s):.2f}", "-t", f"{length_s:.2f}",
           "-i", path, "-ac", "1", "-ar", str(rate), "-f", "s16le", "-"]
    return subprocess.run(cmd, capture_output=True, timeout=60).stdout


# ---------------------------------------------------------------- repeats

def _profile(pcm: bytes):
    import numpy as np
    x = np.frombuffer(pcm, np.int16).astype(np.float32)
    if len(x) < 4096:
        return None
    frames = np.lib.stride_tricks.sliding_window_view(x, 1024)[::400] * np.hanning(1024)
    spec = np.log1p(np.abs(np.fft.rfft(frames))[:, 5:300])
    spec -= spec.mean(1, keepdims=True)
    spec /= np.linalg.norm(spec, axis=1, keepdims=True) + 1e-9
    return spec


def _similarity(a, b) -> float:
    best = 0.0
    for lag in range(-40, 41, 2):
        x, y = (a[lag:], b[:len(b) - lag]) if lag >= 0 else (a[:lag], b[-lag:])
        m = min(len(x), len(y))
        if m:
            best = max(best, float((x[:m] * y[:m]).sum(1).mean()))
    return best


def find_repeats(path: str, songs: list[dict]) -> list[tuple[int, int]]:
    """Pairs (first, again) of parts that are the same audio."""
    try:
        import numpy  # noqa: F401
    except ImportError:
        return []
    lengths = [(s["end"] - s["start"]) / 1000 for s in songs]
    candidates = [(i, j) for i in range(len(songs)) for j in range(i + 1, len(songs))
                  if abs(lengths[i] - lengths[j]) <= 3 and lengths[i] > 70]
    if not candidates:
        return []
    profiles: dict[int, object] = {}
    for n in {k for pair in candidates for k in pair}:
        profiles[n] = _profile(clip(path, songs[n]["start"] / 1000 + 30, 30))
    pairs = []
    taken: set[int] = set()
    for i, j in candidates:
        if j in taken or profiles.get(i) is None or profiles.get(j) is None:
            continue
        if _similarity(profiles[i], profiles[j]) >= SAME_SONG:
            pairs.append((i, j))
            taken.add(j)
    return pairs


# ----------------------------------------------------------------- albums

_SPOTIFY_ALBUM = re.compile(r"open\.spotify\.com/(?:intl-[a-z]{2}/)?album/([A-Za-z0-9]{22})")
_APPLE_ALBUM = re.compile(r"music\.apple\.com/[a-z]{2}/album/[^/\s]+/(\d+)")
_DEEZER_ALBUM = re.compile(r"deezer\.com/(?:[a-z]{2}/)?album/(\d+)")


def album_links(description: str) -> list[tuple[str, str]]:
    text = description or ""
    found = [("deezer", m) for m in _DEEZER_ALBUM.findall(text)]
    found += [("apple", m) for m in _APPLE_ALBUM.findall(text)]
    found += [("spotify", m) for m in _SPOTIFY_ALBUM.findall(text)]
    return found


def _get_json(url: str, **params) -> dict:
    response = requests.get(url, params=params or None, timeout=TIMEOUT,
                            headers={"User-Agent": MB_UA if "musicbrainz" in url else UA})
    response.raise_for_status()
    return response.json()


def _deezer_album(album_id: str) -> dict | None:
    data = _get_json(f"https://api.deezer.com/album/{album_id}")
    tracks = (data.get("tracks") or {}).get("data") or []
    if not tracks:
        return None
    return {"artist": (data.get("artist") or {}).get("name") or "",
            "cover": data.get("cover_xl") or data.get("cover_big"),
            "tracks": [(t.get("title") or "", int(t.get("duration") or 0)) for t in tracks]}


def _apple_album(album_id: str) -> dict | None:
    data = _get_json("https://itunes.apple.com/lookup", id=album_id, entity="song")
    results = data.get("results") or []
    album = next((r for r in results if r.get("wrapperType") == "collection"), {})
    songs = sorted((r for r in results if r.get("wrapperType") == "track"),
                   key=lambda r: (r.get("discNumber") or 1, r.get("trackNumber") or 0))
    if not songs:
        return None
    cover = (album.get("artworkUrl100") or "").replace("100x100", "1000x1000") or None
    return {"artist": album.get("artistName") or "", "cover": cover,
            "tracks": [(s.get("trackName") or "", round((s.get("trackTimeMillis") or 0) / 1000))
                       for s in songs]}


def _spotify_album(album_id: str) -> dict | None:
    from . import importer
    entity = importer.spotify_embed("album", album_id)
    tracks = entity.get("trackList") or []
    if not tracks:
        return None
    sources = ((entity.get("coverArt") or {}).get("sources") or [])
    cover = max(sources, key=lambda s: s.get("width") or 0).get("url") if sources else None
    return {"artist": entity.get("subtitle") or "", "cover": cover,
            "tracks": [(t.get("title") or "", round((t.get("duration") or 0) / 1000)) for t in tracks]}


def _deezer_album_by_length(artist: str, duration_s: float) -> dict | None:
    """An album by the uploader whose running time is the video's."""
    if not artist:
        return None
    data = _get_json("https://api.deezer.com/search/album", q=f'artist:"{artist}"', limit=25)
    for album in data.get("data") or []:
        if splits._norm(album.get("artist", {}).get("name")) != splits._norm(artist):
            continue
        found = _deezer_album(str(album["id"]))
        if found and abs(sum(d for _, d in found["tracks"]) - duration_s) <= max(15, 0.03 * duration_s):
            return found
    return None


def _musicbrainz_album_by_length(artist: str, duration_s: float) -> dict | None:
    """The same, from MusicBrainz: open data, one request a second."""
    if not artist:
        return None
    data = _get_json("https://musicbrainz.org/ws/2/release", fmt="json", limit=10,
                     query=f'artist:"{artist}"')
    for release in (data.get("releases") or [])[:5]:
        time.sleep(1.1)
        full = _get_json(f"https://musicbrainz.org/ws/2/release/{release['id']}",
                         fmt="json", inc="recordings")
        tracks = [(t.get("title") or "", round((t.get("length") or 0) / 1000))
                  for medium in full.get("media") or [] for t in medium.get("tracks") or []]
        if tracks and all(d for _, d in tracks) and \
                abs(sum(d for _, d in tracks) - duration_s) <= max(15, 0.03 * duration_s):
            return {"artist": artist,
                    "cover": f"https://coverartarchive.org/release/{release['id']}/front-1200",
                    "tracks": tracks}
    return None


def find_album(info: dict) -> dict | None:
    lookups = {"deezer": _deezer_album, "apple": _apple_album, "spotify": _spotify_album}
    for kind, album_id in album_links(info["description"]):
        try:
            found = lookups[kind](album_id)
        except Exception as exc:  # noqa: BLE001 - the next link may still answer
            log.debug("%s album %s failed: %s", kind, album_id, exc)
            continue
        if found:
            return found
    artist = splits.default_artist(info["uploader"])
    for lookup in (_deezer_album_by_length, _musicbrainz_album_by_length):
        try:
            found = lookup(artist, info["duration"])
        except Exception as exc:  # noqa: BLE001
            log.debug("%s failed: %s", lookup.__name__, exc)
            continue
        if found:
            return found
    return None


# ----------------------------------------------------------------- shazam

def shazam_available() -> bool:
    try:
        import shazamio  # noqa: F401
    except Exception:  # noqa: BLE001 - optional
        return False
    return True


def _recognise(pcm: bytes) -> tuple[str, str, str | None] | None:
    from shazamio import Shazam
    import wave

    fd, path = tempfile.mkstemp(suffix=".wav")
    try:
        with os.fdopen(fd, "wb") as handle, wave.open(handle, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(16000)
            out.writeframes(pcm)

        async def ask():
            # shazamio retries a rate-limited request with growing waits; a
            # sample that takes longer than this is skipped rather than
            # holding up every song after it.
            return await asyncio.wait_for(Shazam().recognize(path), SHAZAM_TIMEOUT_S)

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = asyncio.run(ask())
    finally:
        os.unlink(path)
    track = (result or {}).get("track") or {}
    if not track.get("title"):
        return None
    cover = ((track.get("images") or {}).get("coverarthq")
             or (track.get("images") or {}).get("coverart"))
    return track["title"], track.get("subtitle") or "", cover


SHAZAM_TIMEOUT_S = 15
SHAZAM_BUDGET_S = 240       # per video: the rest stay "Part N", editable
SHAZAM_GIVE_UP_AFTER = 4    # parts in a row it has never heard of: not in Shazam
SHAZAM_BUSY_AFTER = 3       # lookups in a row with no answer: it is rate-limiting


class ShazamBusy(RuntimeError):
    """Shazam stopped answering - try again later, not song after song now."""


def name_with_shazam(path: str, songs: list[dict], budget_s: float = SHAZAM_BUDGET_S) -> int:
    """Names unnamed parts; returns how many it named."""
    named = 0
    give_up_at = time.monotonic() + budget_s
    unknown_in_row = timeouts_in_row = 0
    for song in songs:
        if unknown_in_row >= SHAZAM_GIVE_UP_AFTER:
            # An AI-made or self-released mix: none of it is in Shazam, and
            # asking about the rest would only cost minutes.
            log.info("shazam: %d parts in a row unknown, giving up on this video", unknown_in_row)
            break
        if time.monotonic() > give_up_at:
            log.info("shazam: out of time, %d parts left unnamed", sum(
                1 for s in songs if not s.get("named_by") and s.get("repeat_of") is None))
            break
        if song.get("named_by") or song.get("repeat_of") is not None:
            continue
        start, length = song["start"] / 1000, (song["end"] - song["start"]) / 1000
        votes: list[tuple[str, str, str | None]] = []
        for at in (0.35, 0.65, 0.5):
            try:
                hit = _recognise(clip(path, start + length * at, 12, rate=16000))
                timeouts_in_row = 0
            except (TimeoutError, asyncio.TimeoutError):
                timeouts_in_row += 1
                if timeouts_in_row >= SHAZAM_BUSY_AFTER:
                    raise ShazamBusy("Shazam is not answering")
                hit = None
            except Exception as exc:  # noqa: BLE001 - network
                log.debug("shazam failed: %s", exc)
                hit = None
            if hit:
                votes.append(hit)
            time.sleep(1.2)
            keys = [splits._norm(v[0]) + "|" + splits._norm(v[1]) for v in votes]
            agreed = next((v for v, k in zip(votes, keys) if keys.count(k) >= 2), None)
            if agreed:
                song["title"], song["artist"] = agreed[0], agreed[1] or song["artist"]
                if agreed[2]:
                    song["thumb"] = agreed[2]
                song["named_by"] = splits.NAMED_SHAZAM
                named += 1
                break
            if at == 0.65 and not votes:
                break          # nothing on either sample: not in Shazam
        unknown_in_row = 0 if song.get("named_by") == splits.NAMED_SHAZAM or votes else unknown_in_row + 1
    return named


# ------------------------------------------------------------------ detect

def detect_quick(video: dict) -> dict | None:
    """What the metadata alone tells: chapters, a tracklist, an album of the
    right length. About two seconds and no download. None when only the
    sound can tell (silence detection).
    """
    vid = video["id"]
    info = video_info(vid)
    duration = info["duration"] or float(video.get("duration") or 0)
    entry = {"title": info["title"] or video.get("title") or "",
             "artist": splits.default_artist(info["uploader"]),
             "duration": int(duration), "thumb": video.get("thumb") or info["thumb"],
             "updated_at": time.time(), "device": "desktop"}
    songs = splits.from_chapters(info["chapters"], duration, info["uploader"])
    method = splits.CHAPTERS
    if not songs:
        songs = splits.from_marks(splits.parse_timestamps(info["description"]), duration,
                                  info["uploader"])
        method = splits.DESCRIPTION
    if songs:
        return dict(entry, status=splits.DONE, method=method, songs=songs)
    if duration < splits.LONG_S:
        return dict(entry, status=splits.NONE, method=None, songs=[])
    album = find_album(info)
    if album:
        artist = album["artist"] or entry["artist"]
        named = splits.from_album_lengths(album["tracks"], duration, artist)
        if named:
            for song in named:
                song["thumb"] = album.get("cover")
            # Lined up with the gaps in the sound later, when it is played.
            return dict(entry, status=splits.DONE, method=splits.ALBUM, songs=named)
    return None


def detect(video: dict, use_shazam: bool = True) -> dict:
    """Work out the songs inside one video. Returns a splits entry.

    The app passes ``use_shazam=False`` and names the parts later with
    :func:`name_entry`: naming can take minutes a video, and every other
    video's songs should not wait for it.
    """
    vid = video["id"]
    info = video_info(vid)
    duration = info["duration"] or float(video.get("duration") or 0)
    entry = {"title": info["title"] or video.get("title") or "",
             "artist": splits.default_artist(info["uploader"]),
             "duration": int(duration), "thumb": video.get("thumb") or info["thumb"],
             "updated_at": time.time(), "device": "desktop"}

    songs = splits.from_chapters(info["chapters"], duration, info["uploader"])
    method = splits.CHAPTERS
    if not songs:
        songs = splits.from_marks(splits.parse_timestamps(info["description"]), duration,
                                  info["uploader"])
        method = splits.DESCRIPTION
    if songs:
        return dict(entry, status=splits.DONE, method=method, songs=songs)

    if duration < splits.LONG_S:
        return dict(entry, status=splits.NONE, method=None, songs=[])

    album = find_album(info)
    with tempfile.TemporaryDirectory(prefix="muzika-split-") as folder:
        parts: list[dict] = []
        cuts: list[float] = []
        path = None
        try:
            path = fetch_audio(vid, folder, duration)
            cuts = silence_cuts(path)
            parts = splits.from_cuts(cuts, duration, info["uploader"])
        except Exception as exc:  # noqa: BLE001 - ffmpeg missing, stream gone
            log.warning("silence detection failed for %s: %s", vid, exc)
            if album is None:
                raise

        if album:
            artist = album["artist"] or entry["artist"]
            named = (splits.align_album(parts, album["tracks"], artist) if parts else None) \
                or splits.from_album_lengths(album["tracks"], duration, artist)
            if named:
                # By lengths alone the starts drift; the gaps in the sound are
                # right here, so line them up now.
                if cuts:
                    named, _moved = splits.snap_to_gaps(named, cuts)
                for song in named:
                    song["thumb"] = album.get("cover")
                return dict(entry, status=splits.DONE, method=splits.ALBUM, songs=named,
                            aligned=path is not None)

        if not parts or path is None:
            return dict(entry, status=splits.NONE, method=splits.SILENCE, songs=[])

        try:
            splits.mark_repeats(parts, find_repeats(path, parts))
        except Exception as exc:  # noqa: BLE001
            log.debug("repeat check failed: %s", exc)
        if use_shazam and shazam_available():
            _name_and_copy(path, parts)
        return dict(entry, status=splits.DONE, method=splits.SILENCE, songs=parts)


def align_entry(video_id: str, entry: dict) -> dict:
    """Songs found from chapters, a tracklist or album lengths, their starts
    moved onto the real gaps in the sound. Returns the entry stamped now and
    marked aligned - even when nothing moved, so it is not checked again.
    """
    with tempfile.TemporaryDirectory(prefix="muzika-align-") as folder:
        path = fetch_audio(video_id, folder, float(entry.get("duration") or 0))
        cuts = silence_cuts(path)
    songs, moved = splits.snap_to_gaps(entry.get("songs") or [], cuts)
    log.info("aligned %s: %d of %d song starts moved onto a gap", video_id, moved, len(songs))
    return dict(entry, songs=songs, aligned=True, updated_at=time.time())


def _name_and_copy(path: str, parts: list[dict]) -> int:
    named = name_with_shazam(path, parts)
    # A repeat takes the name of the song it repeats.
    splits.mark_repeats(parts, [(s["repeat_of"], n) for n, s in enumerate(parts)
                                if s.get("repeat_of") is not None])
    return named


def needs_naming(entry: dict | None) -> bool:
    return bool(entry) and entry.get("status") == splits.DONE and not entry.get("edited") \
        and any(not s.get("named_by") and s.get("repeat_of") is None
                for s in entry.get("songs") or [])


def name_entry(video_id: str, entry: dict) -> dict | None:
    """The second pass: name a split video's unnamed parts with Shazam.

    Returns the entry with names, stamped now, or None when nothing was named.
    """
    if not needs_naming(entry) or not shazam_available():
        return None
    parts = [dict(s) for s in entry["songs"]]
    with tempfile.TemporaryDirectory(prefix="muzika-name-") as folder:
        path = fetch_audio(video_id, folder, float(entry.get("duration") or 0))
        if not _name_and_copy(path, parts):
            return None
    return dict(entry, songs=parts, updated_at=time.time())


# ------------------------------------------------------- songs on their own

_local = threading.local()


def _ytm_songs(query: str) -> list[dict]:
    if getattr(_local, "ytm", None) is None:
        from ytmusicapi import YTMusic
        _local.ytm = YTMusic()
    found = []
    for r in _local.ytm.search(query, filter="songs", limit=5)[:5]:
        if not r.get("videoId"):
            continue
        thumbs = r.get("thumbnails") or []
        found.append({"id": r["videoId"], "title": r.get("title") or "",
                      "artist": ", ".join(a["name"] for a in r.get("artists") or [] if a.get("name")),
                      "duration": int(r.get("duration_seconds") or 0),
                      "thumb": thumbs[-1]["url"] if thumbs else None})
    return found


def find_single(song: dict, search=None) -> dict | None:
    """The song on its own on YouTube Music: same song (title without
    version notes), same main artist, and a length that fits."""
    from . import radio
    search = search or _ytm_songs
    want_title, want_artist = radio.song_key({"title": song.get("title"), "subtitle": song.get("artist")})
    if not want_title or not want_artist:
        return None
    length_s = (int(song["end"]) - int(song["start"])) / 1000
    for hit in search(f"{song.get('artist')} {song.get('title')}"):
        title, artist = radio.song_key({"title": hit["title"], "subtitle": hit["artist"]})
        if title != want_title:
            continue
        if not (artist == want_artist or want_artist in artist or artist in want_artist):
            continue
        if not hit["duration"] or not splits.lengths_fit(length_s, hit["duration"]):
            continue
        return hit
    return None


MATCH_WORKERS = 4


def match_entry(entry: dict, search=None) -> dict | None:
    """Every named song of a split video looked up on its own. Returns the
    entry stamped now, or None when there was nothing to look up."""
    from concurrent.futures import ThreadPoolExecutor
    songs = [dict(s) for s in entry.get("songs") or []]
    todo = [n for n, s in enumerate(songs) if splits.wants_match(s)]
    if not todo:
        return None

    def look(n):
        try:
            return n, find_single(songs[n], search)
        except Exception as exc:  # noqa: BLE001 - not found this time; tried again next start
            log.info("could not look up %s: %s", songs[n].get("title"), exc)
            return n, False

    with ThreadPoolExecutor(max_workers=MATCH_WORKERS) as pool:
        results = list(pool.map(look, todo))
    looked = 0
    for n, hit in results:
        if hit is False:
            continue
        looked += 1
        key = splits.match_for(songs[n])
        songs[n]["match"] = dict(hit, **{"for": key}) if hit else {"id": None, "for": key}
    if not looked:
        raise RuntimeError("YouTube Music did not answer")
    log.info("songs on their own: %d of %d found",
             sum(1 for n, h in results if h), len(todo))
    return dict(entry, songs=songs, updated_at=time.time())


def to_json(entry: dict) -> str:
    return json.dumps(entry, ensure_ascii=False, indent=1)
