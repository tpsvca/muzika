"""What song is this? A few seconds of sound in, a title and artist out.

Shazam is asked while the recording goes on: after 3 s, which is enough for
most songs it knows, then after 6 s, then with all 12 s. The first answer ends
it, so a tap costs one request as a rule and three at most. Shazam has no public service for this and answers 429 when
asked too often from one connection, so a request is never repeated behind the
user's back - shazamio's own client retries a refused request several times
over, which is why only its fingerprint is used here and the request is ours.

Once Shazam is busy it is not asked early again. The full recording goes to
AudD - if the user has put their own AudD key in Settings - or without a key
to Shazam once more, at least 8 s after it refused. Shazam gets a fingerprint; AudD gets the recording,
which is why it is off until a key is there.
"""

from __future__ import annotations

import array
import asyncio
import io
import logging
import re
import threading
import time
import uuid
import wave

import requests

log = logging.getLogger(__name__)

RATE = 16000
LISTEN_S = 12                 # the longest it listens
EARLY_S = (3, 6)              # when Shazam is asked before that
RETRY_AFTER_S = 8             # before asking a busy Shazam the second time
TIMEOUT_S = 12
#: Quieter than this at its loudest is a muted microphone or nothing playing.
SILENT_PEAK = 60

SHAZAM, AUDD = "Shazam", "AudD"
AUDD_URL = "https://api.audd.io/"
AUDD_DASHBOARD = "https://dashboard.audd.io/"

#: Set while someone is waiting for an answer. Naming the songs in long mixes
#: uses Shazam too, and holds back so that this goes first.
user_waiting = threading.Event()


class Busy(RuntimeError):
    """Too many requests from this connection, or the service is down."""


class Offline(RuntimeError):
    """No answer at all."""


class Silent(RuntimeError):
    """Nothing was heard, so nobody was asked."""


class NotInstalled(RuntimeError):
    """The fingerprint library is an optional part of the install."""


class AuddError(RuntimeError):
    """AudD refused: a wrong key, or its requests used up. Worded for the user."""


def available() -> bool:
    try:
        import shazamio_core  # noqa: F401
    except Exception:  # noqa: BLE001 - optional
        return False
    return True


def wav_bytes(pcm: bytes) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(pcm)
    return out.getvalue()


def peak(pcm: bytes) -> int:
    samples = array.array("h", pcm[:len(pcm) // 2 * 2])
    return max(max(samples), -min(samples)) if samples else 0


# ------------------------------------------------------------------ shazam

def _signature(pcm: bytes) -> tuple[str, int]:
    try:
        from shazamio_core import Recognizer, SearchParams
    except Exception as exc:  # noqa: BLE001 - missing, or built for another Python
        raise NotInstalled("Song recognition is not installed") from exc

    async def make():
        # Left alone it takes the middle 10 s, and Shazam's offset then counts
        # from there instead of from where the recording began.
        return await Recognizer().recognize_bytes(
            value=wav_bytes(pcm), options=SearchParams(segment_duration_seconds=LISTEN_S))
    made = asyncio.run(make()).signature
    return made.uri, made.samples


def shazam(pcm: bytes) -> dict | None:
    """One request. None when Shazam does not know the song."""
    uri, samples = _signature(pcm)
    url = ("https://amp.shazam.com/discovery/v5/en/US/iphone/-/tag/"
           f"{str(uuid.uuid4()).upper()}/{str(uuid.uuid4()).upper()}")
    try:
        answer = requests.post(
            url, timeout=TIMEOUT_S,
            params={"sync": "true", "webv3": "true", "sampling": "true", "connected": "",
                    "shazamapiversion": "v3", "sharehub": "true", "video": "v3"},
            headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Muzika",
                     "Content-Language": "en_US", "Accept-Language": "en-US"},
            json={"timezone": "Europe/London", "context": {}, "geolocation": {},
                  "timestamp": int(time.time() * 1000),
                  "signature": {"uri": uri, "samplems": samples}})
    except requests.Timeout as exc:
        raise Busy("Shazam did not answer in time") from exc
    except requests.RequestException as exc:
        raise Offline("Shazam could not be reached") from exc
    if answer.status_code != 200:
        log.info("shazam answered %s", answer.status_code)
        raise Busy(f"Shazam answered {answer.status_code}")
    try:
        return parse_shazam(answer.json())
    except ValueError as exc:
        raise Busy("Shazam's answer made no sense") from exc


def parse_shazam(answer: dict) -> dict | None:
    track = answer.get("track") or {}
    if not track.get("title"):
        return None
    images = track.get("images") or {}
    first = (answer.get("matches") or [{}])[0]
    offset = first.get("offset")
    return {"title": track["title"], "artist": track.get("subtitle") or "",
            "thumb": images.get("coverarthq") or images.get("coverart"),
            # Seconds into the song at which the recording began.
            "offset": float(offset) if isinstance(offset, (int, float)) else None,
            "service": SHAZAM}


# -------------------------------------------------------------------- audd

def audd(pcm: bytes, key: str) -> dict | None:
    """One request with the user's own key. None when AudD does not know it."""
    try:
        answer = requests.post(AUDD_URL, timeout=TIMEOUT_S * 2, data={"api_token": key},
                               files={"file": ("sample.wav", wav_bytes(pcm), "audio/wav")})
        body = answer.json()
    except ValueError as exc:
        raise AuddError("AudD is not answering properly right now") from exc
    except requests.RequestException as exc:
        raise Offline("AudD could not be reached") from exc
    return parse_audd(body)


def parse_audd(body: dict) -> dict | None:
    if body.get("status") != "success":
        error = body.get("error") or {}
        code = error.get("error_code")
        if code == 900:
            raise AuddError("AudD does not accept this token. Check it in Settings.")
        if code in (901, 902):
            raise AuddError("Your AudD requests are used up.")
        raise AuddError(f"AudD refused: {error.get('error_message') or 'unknown error'}")
    found = body.get("result") or {}
    if not found.get("title"):
        return None
    # AudD's timecode is not said to be the start or the end of the
    # recording, so it is not used for "Play from here".
    return {"title": found["title"], "artist": found.get("artist") or "",
            "thumb": None, "offset": None, "service": AUDD}


def check_key(key: str) -> None:
    """Raises when AudD does not take the key. Uses one request."""
    audd(bytes(RATE * 2 * 3), key)


# ---------------------------------------------------------------- the rules

def identify(pcm: bytes, key: str = "", cancelled: threading.Event | None = None,
             on_waiting=None, busy_at: float | None = None) -> dict | None:
    """Shazam once; when it is busy, AudD with a key, or Shazam once more.

    `busy_at`: when (time.monotonic) Shazam already refused this recording.
    """
    cancelled = cancelled or threading.Event()
    if busy_at is None:
        try:
            return shazam(pcm)
        except NotInstalled:
            if not key:
                raise
            return audd(pcm, key)
        except Busy:
            busy_at = time.monotonic()
    if key:
        return audd(pcm, key)
    wait = busy_at + RETRY_AFTER_S - time.monotonic()
    if wait > 0:
        if on_waiting:
            on_waiting()
        if cancelled.wait(wait):
            return None
    return shazam(pcm)


def listen(heard, key: str = "", cancelled: threading.Event | None = None,
           on_full=None, on_waiting=None) -> dict | None:
    """Name the song while it is still being recorded.

    `heard(seconds)` waits until that much is recorded and returns everything
    so far, or None when cancelled. `on_full(pcm)` gets the whole recording,
    if it came to that.
    """
    busy_at = None
    for seconds in EARLY_S:
        pcm = heard(seconds)
        if pcm is None:
            return None
        if len(pcm) >= LISTEN_S * RATE * 2:
            break                       # a slow answer; the full recording is next
        if peak(pcm) < SILENT_PEAK:
            continue
        try:
            hit = shazam(pcm)
        except Busy:
            busy_at = time.monotonic()
            break
        except (Offline, NotInstalled):
            break                       # it may be back by the end
        if hit:
            return hit
    pcm = heard(LISTEN_S)
    if pcm is None:
        return None
    if on_full:
        on_full(pcm)
    if peak(pcm) < SILENT_PEAK:
        raise Silent("Nothing was heard")
    return identify(pcm, key, cancelled, on_waiting, busy_at)


def give_way(limit_s: float = 60) -> None:
    """For background work: wait while someone is waiting for an answer."""
    until = time.monotonic() + limit_s
    while user_waiting.is_set() and time.monotonic() < until:
        time.sleep(0.2)


# -------------------------------------------------------------- play from here

_FEATURING = re.compile(r"\s*[\(\[]?\b(feat|ft|featuring)\b\.?.*$", re.I)


def _exact(title: str) -> str:
    return re.sub(r"\W+", " ", _FEATURING.sub("", title or "")).strip().casefold()


def spot(hit: dict, track: dict, since_start_s: float) -> float | None:
    """Where in `track` the music around the user is now, in seconds.

    None when it cannot be trusted: Shazam gave no offset, the version found
    is titled differently (live, remix, remaster), or the song is as good as
    over. Shazam does not say how long its version is, so the title has to do.
    """
    if hit.get("offset") is None or _exact(hit["title"]) != _exact(track.get("title")):
        return None
    at = hit["offset"] + since_start_s
    if at < 0 or at > (track.get("duration") or 0) - 10:
        return None
    return at
