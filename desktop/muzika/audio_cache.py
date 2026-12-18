"""Songs on disk before they are needed.

While one song plays, the audio of the next few is downloaded here, so the
next song starts at once and a dropped connection does not stop the music.
Measured on 2026-12-10: looking up a stream address takes about 1.5 s
before a song can start at all; a whole song downloads in about 7 s, and an
80-minute mix (86 MB) in 12 s.

Split detection reads the same files: a mix that is being split is
downloaded once, and plays from disk afterwards.

Only YouTube audio is kept. Files are named after the video id; a song
inside a mix is its mix's file. The oldest files go once the folder passes
``LIMIT_BYTES``, never one that is wanted right now.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import splits

log = logging.getLogger(__name__)

CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "muzika" / "audio"
LIMIT_BYTES = 2 * 1024 ** 3
AHEAD = 3                     # songs kept ready after the current one
FORMAT = "bestaudio[acodec=opus]/bestaudio/best"
ATTEMPTS = 4                  # YouTube 403s about one download in three, at random
RETRY_FAILED_S = 10 * 60

_VIDEO_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
_UNFINISHED = (".part", ".ytdl", ".temp")


def source_of(track: dict | None) -> str | None:
    """The YouTube video whose audio a track plays, or None if not cacheable."""
    if not track or track.get("source") not in (None, "", "youtube", "ytmusic"):
        return None
    vid = splits.parent_id(track) or track.get("id") or ""
    return vid if _VIDEO_ID.match(vid) else None


class AudioCache:
    def __init__(self, folder: Path | None = None, limit_bytes: int = LIMIT_BYTES,
                 downloader=None) -> None:
        self._dir = Path(folder or CACHE_DIR)
        self._limit = limit_bytes
        self._download = downloader or self._yt_dlp
        self._lock = threading.Lock()
        self._busy: dict[str, threading.Event] = {}
        self._failed: dict[str, float] = {}
        self._wanted: list[str] = []
        self._wake = threading.Condition(self._lock)
        self._worker: threading.Thread | None = None
        self.enabled = True

    # ----------------------------------------------------------- reading

    def path(self, video_id: str | None) -> Path | None:
        """The finished file for a video, or None. Marks it as just used."""
        if not video_id or not self._dir.is_dir():
            return None
        for entry in self._dir.glob(f"{video_id}.*"):
            if entry.name.endswith(_UNFINISHED) or entry.stem != video_id:
                continue
            try:
                os.utime(entry)
            except OSError:
                pass
            return entry
        return None

    def has(self, video_id: str | None) -> bool:
        return self.path(video_id) is not None

    def busy(self, video_id: str | None) -> bool:
        """A download of this video is under way."""
        with self._lock:
            return bool(video_id) and video_id in self._busy

    # ----------------------------------------------------------- fetching

    def fetch(self, video_id: str) -> Path:
        """The video's audio on disk, downloaded now if need be (blocking).

        Two callers asking for the same video share one download.
        """
        hit = self.path(video_id)
        if hit is not None:
            return hit
        with self._lock:
            event = self._busy.get(video_id)
            mine = event is None
            if mine:
                event = self._busy[video_id] = threading.Event()
        if not mine:
            event.wait(timeout=900)
            hit = self.path(video_id)
            if hit is not None:
                return hit
            raise RuntimeError("the audio could not be downloaded")
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            error: Exception | None = None
            for attempt in range(ATTEMPTS):
                if attempt:
                    time.sleep(3 * attempt)
                try:
                    self._download(video_id, self._dir)
                except Exception as exc:  # noqa: BLE001 - retried, then reported
                    error = exc
                    log.info("download of %s failed (attempt %d): %s", video_id, attempt + 1, exc)
                    continue
                hit = self.path(video_id)
                if hit is not None:
                    self._failed.pop(video_id, None)
                    self.trim()
                    return hit
            self._failed[video_id] = time.time()
            raise RuntimeError(f"the audio could not be downloaded: {error or 'no file'}")
        finally:
            with self._lock:
                self._busy.pop(video_id, None)
            event.set()

    @staticmethod
    def _yt_dlp(video_id: str, folder: Path) -> None:
        # In a process of its own: inside the app, a download's Python work
        # holds the interpreter lock and made the song being started wait
        # (8.8 s instead of 1.5 s, measured).
        cmd = [sys.executable, "-m", "yt_dlp", "-q", "--no-warnings", "--no-playlist",
               "--no-progress", "-f", FORMAT, "-o", str(folder / "%(id)s.%(ext)s"),
               # Chunked: one long request is throttled to about real time.
               "--http-chunk-size", "10M", f"https://www.youtube.com/watch?v={video_id}"]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        if done.returncode != 0:
            raise RuntimeError(((done.stderr or "").strip().splitlines() or ["yt-dlp failed"])[-1])

    # ------------------------------------------------------ keeping ahead

    def want(self, video_ids: list[str]) -> None:
        """These, in this order, should be on disk soon. Replaces the last wish:
        a song skipped past is no longer worth downloading."""
        ids: list[str] = []
        for vid in video_ids:
            if vid and vid not in ids:
                ids.append(vid)
        with self._wake:
            self._wanted = ids
            self._wake.notify()
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="muzika-audio-cache",
                                                daemon=True)
                self._worker.start()

    def _run(self) -> None:
        while True:
            with self._wake:
                video_id = None
                while video_id is None:
                    now = time.time()
                    video_id = next((v for v in self._wanted
                                     if self.enabled and v not in self._busy
                                     and now - self._failed.get(v, 0) > RETRY_FAILED_S
                                     and not self.has(v)), None)
                    if video_id is None:
                        self._wake.wait(timeout=60)
            try:
                started = time.time()
                path = self.fetch(video_id)
                log.info("buffered %s in %.1fs (%.1f MB)", video_id, time.time() - started,
                         path.stat().st_size / 1e6)
            except Exception as exc:  # noqa: BLE001 - it streams instead
                log.info("could not buffer %s: %s", video_id, exc)

    # ------------------------------------------------------------ trimming

    def trim(self) -> None:
        """Oldest first, until under the limit; never one wanted now."""
        try:
            files = [(f.stat().st_mtime, f.stat().st_size, f) for f in self._dir.iterdir()
                     if f.is_file()]
        except OSError:
            return
        total = sum(size for _, size, _ in files)
        with self._lock:
            keep = set(self._wanted) | set(self._busy)
        for _mtime, size, file in sorted(files, key=lambda f: f[0]):
            if total <= self._limit:
                break
            if file.name.split(".")[0] in keep:
                continue
            try:
                file.unlink()
                total -= size
            except OSError:
                pass


_shared: AudioCache | None = None


def shared() -> AudioCache:
    global _shared
    if _shared is None:
        _shared = AudioCache()
    return _shared
