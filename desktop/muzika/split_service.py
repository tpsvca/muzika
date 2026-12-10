"""Keeps the songs-inside-videos record and works through videos to look at.

Every long video Muzika meets is looked at, not just ones the user picks: the
ones in playlists and favourites when the app starts, every long video a page
shows or the queue holds, and every video the phone asks about (it cannot
analyse audio itself, so it writes a ``wanted`` entry into the shared file).

One video at a time, in the background. A video being played or opened jumps
the line.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from gi.repository import Gio, GLib, GObject

from . import db as db_mod, session, split_detect, splits, sync as sync_mod, syncthing, tasks

log = logging.getLogger(__name__)

LOCAL_FILE = db_mod.DATA_DIR / "splits.json"
NAMING_PAUSE_S = 30 * 60


class SplitService(GObject.Object):
    __gsignals__ = {
        # A video's songs changed (found, edited, or arrived from the phone).
        "changed": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # The video being looked at now, or "" when idle.
        "working": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, local_file: Path | None = None, detector=None, namer=None,
                 aligner=None) -> None:
        super().__init__()
        self._file = local_file or LOCAL_FILE
        self._detect = detector or (lambda video: split_detect.detect(video, use_shazam=False))
        self._name = namer or split_detect.name_entry
        self._align = aligner or split_detect.align_entry
        # Videos split by their chapters or album lengths, waiting to have
        # their song starts moved onto the real gaps. Before naming, after
        # splitting; one that cannot be downloaded is tried again next start.
        self._aligning: list[str] = []
        self._align_failed: set[str] = set()
        # Videos split into "Part N"s, waiting for Shazam. Done after every
        # waiting video has been split: naming takes minutes a video, and
        # the songs themselves matter more than their names.
        self._naming: list[str] = []
        self._naming_paused_until = 0.0
        self._entries: dict[str, dict] = splits.read_file(self._file)
        for video_id in list(self._entries):
            self._follow_up(video_id, naming=False)
        self._queue: list[dict] = []
        self._running: str | None = None
        self._export_source = 0
        self._pull_source = 0
        self._monitor = None
        self._own_fingerprint: tuple[int, int] | None = None
        self.enabled = True

    # ------------------------------------------------------------- reading

    @property
    def entries(self) -> dict[str, dict]:
        return self._entries

    def entry(self, video_id: str) -> dict | None:
        return self._entries.get(video_id)

    @property
    def working_on(self) -> str | None:
        return self._running

    def pending(self, video_id: str) -> bool:
        return video_id == self._running or any(v["id"] == video_id for v in self._queue)

    def expand(self, tracks: list[dict], start: int | None = None) -> tuple[list[dict], int | None]:
        """Long videos replaced by their songs; unknown ones queued for a look.

        ``start`` is an index into ``tracks``; the returned one points at the
        first song of whatever it pointed at.
        """
        out: list[dict] = []
        new_start = None
        for n, track in enumerate(tracks):
            if n == start:
                new_start = len(out)
            if splits.is_long(track) and splits.needs_detection(self._entries.get(track["id"])):
                self.request(track, urgent=n == start)
            out.extend(splits.expand([track], self._entries))
        return out, new_start

    # ------------------------------------------------------------ requests

    def request(self, track: dict, urgent: bool = False) -> None:
        if not self.enabled or not splits.is_long(track):
            return
        vid = track["id"]
        if not splits.needs_detection(self._entries.get(vid)) or vid == self._running:
            return
        existing = next((v for v in self._queue if v["id"] == vid), None)
        if existing is not None:
            if urgent:
                self._queue.remove(existing)
                self._queue.insert(0, existing)
            return
        video = {k: track.get(k) for k in ("id", "title", "subtitle", "thumb", "duration")}
        if urgent:
            self._queue.insert(0, video)
        else:
            self._queue.append(video)
        GLib.idle_add(self._pump)

    def scan(self, store) -> None:
        """Queue every long video already saved or recently played."""
        def work():
            return store.long_tracks(splits.LONG_S)

        def done(tracks):
            for track in tracks:
                self.request(track)
            GLib.idle_add(self._pump)       # aligning waiting from the last run

        tasks.run_async(work, done, lambda exc: log.debug("scan failed: %s", exc))

    def _pump(self) -> bool:
        if self._running or not self.enabled:
            return False
        if not self._queue:
            if self._aligning:
                self._align_next()
            elif self._naming and time.time() >= self._naming_paused_until:
                self._name_next()
            return False
        video = self._queue.pop(0)
        if not splits.needs_detection(self._entries.get(video["id"])):
            GLib.idle_add(self._pump)
            return False
        self._running = video["id"]
        self.emit("working", video["id"])

        def done(entry):
            self._running = None
            self._store_entry(video["id"], entry)
            self._follow_up(video["id"])
            self.emit("working", "")
            GLib.idle_add(self._pump)

        def failed(exc):
            log.warning("could not find songs in %s: %s", video["id"], exc)
            self._running = None
            self._store_entry(video["id"], {
                "status": splits.FAILED, "updated_at": time.time(), "title": video.get("title"),
                "artist": video.get("subtitle"), "duration": video.get("duration"),
                "thumb": video.get("thumb"), "songs": [], "error": str(exc)[:200]})
            self.emit("working", "")
            GLib.timeout_add_seconds(5, self._pump)

        tasks.run_async(lambda: self._detect(video), done, failed)
        return False

    def _follow_up(self, video_id: str, naming: bool = True) -> None:
        """Queue what a split video still needs: aligning, then names.

        Names only for a video split just now: parts Shazam did not know
        once are not asked about again at every start.
        """
        entry = self._entries.get(video_id)
        if splits.needs_aligning(entry):
            if video_id not in self._aligning and video_id not in self._align_failed:
                self._aligning.append(video_id)
        elif naming and split_detect.needs_naming(entry) and video_id not in self._naming:
            self._naming.append(video_id)

    @staticmethod
    def _starts(entry: dict | None) -> list[int]:
        return [s["start"] for s in (entry or {}).get("songs") or []]

    def _align_next(self) -> None:
        video_id = self._aligning.pop(0)
        entry = self._entries.get(video_id)
        if not splits.needs_aligning(entry):
            GLib.idle_add(self._pump)
            return
        self._running = video_id
        given = self._starts(entry)

        def done(aligned):
            self._running = None
            current = self._entries.get(video_id)
            # Only onto the very songs it was given: an edit or another
            # device's answer since then wins.
            if current is not None and not current.get("edited") \
                    and not current.get("aligned") and self._starts(current) == given:
                self._store_entry(video_id, aligned)
                self._follow_up(video_id)
            GLib.idle_add(self._pump)

        def failed(exc):
            self._running = None
            self._align_failed.add(video_id)
            log.info("could not line up the songs in %s: %s", video_id, exc)
            # Named meanwhile all the same.
            if split_detect.needs_naming(self._entries.get(video_id)) \
                    and video_id not in self._naming:
                self._naming.append(video_id)
            GLib.timeout_add_seconds(5, self._pump)

        tasks.run_async(lambda: self._align(video_id, dict(entry)), done, failed)

    def _name_next(self) -> None:
        video_id = self._naming.pop(0)
        entry = self._entries.get(video_id)
        if not split_detect.needs_naming(entry):
            GLib.idle_add(self._pump)
            return
        self._running = video_id

        def done(named):
            self._running = None
            current = self._entries.get(video_id)
            # Only onto the very songs it was given: an edit, a fresh split or
            # another device's answer since then wins.
            if named is not None and current is not None and not current.get("edited") \
                    and [s["start"] for s in current.get("songs") or []] \
                    == [s["start"] for s in named["songs"]]:
                self._store_entry(video_id, named)
            GLib.idle_add(self._pump)

        def failed(exc):
            self._running = None
            if isinstance(exc, split_detect.ShazamBusy):
                # Rate-limited: this video goes back in line and naming rests
                # for a while. Splitting goes on meanwhile.
                log.info("Shazam is not answering; naming again in %d min", NAMING_PAUSE_S // 60)
                self._naming.insert(0, video_id)
                self._naming_paused_until = time.time() + NAMING_PAUSE_S
                GLib.timeout_add_seconds(NAMING_PAUSE_S + 1, self._pump)
            else:
                log.info("could not name the songs in %s: %s", video_id, exc)
            GLib.timeout_add_seconds(5, self._pump)

        tasks.run_async(lambda: self._name(video_id, dict(entry)), done, failed)

    # -------------------------------------------------------------- writing

    def update(self, video_id: str, entry: dict) -> None:
        """An edit by the user: rename, join, split here."""
        self._store_entry(video_id, entry)

    def redetect(self, video_id: str) -> None:
        """Forget what is known, corrections included, and look again."""
        current = self._entries.get(video_id) or {}
        self._entries[video_id] = {
            "status": splits.WANTED, "updated_at": time.time(), "title": current.get("title"),
            "artist": current.get("artist"), "duration": current.get("duration"),
            "thumb": current.get("thumb"), "songs": [], "device": session.device_name(),
            "gen": int(current.get("gen") or 0) + 1}
        self._save()
        self.request(splits.video_track(video_id, self._entries[video_id]), urgent=True)

    def _store_entry(self, video_id: str, entry: dict) -> None:
        current = self._entries.get(video_id)
        if current and current.get("edited") and not entry.get("edited"):
            return                      # the user's own corrections always stand
        entry = dict(entry, device=session.device_name(),
                     gen=max(int(entry.get("gen") or 0), int((current or {}).get("gen") or 0)))
        self._entries[video_id] = entry
        self._save()
        self.emit("changed", video_id)

    def _save(self) -> None:
        try:
            splits.write_file(self._file, self._entries, session.device_name())
        except OSError as exc:
            log.warning("could not save %s: %s", self._file, exc)
        self._schedule_export()

    # ------------------------------------------------------------------ sync

    def _sync_path(self) -> Path | None:
        folder = sync_mod.sync_folder()
        if folder is None or sync_mod.backend() != sync_mod.BACKEND_FOLDER:
            return None
        return folder / splits.FILENAME

    def _schedule_export(self) -> None:
        if self._sync_path() is None:
            return
        if self._export_source:
            GLib.source_remove(self._export_source)
        self._export_source = GLib.timeout_add_seconds(2, self._export)

    def _export(self) -> bool:
        self._export_source = 0
        path = self._sync_path()
        if path is None:
            return False
        # Somebody else's newer entries go back out with ours, not over them.
        merged, _ = splits.merge(self._entries, splits.read_file(path))
        try:
            splits.write_file(path, merged, session.device_name())
            self._own_fingerprint = self._fingerprint(path)
            syncthing.rescan_async(path.parent)
        except OSError as exc:
            log.warning("could not write %s: %s", path, exc)
        return False

    @staticmethod
    def _fingerprint(path: Path) -> tuple[int, int] | None:
        try:
            stat = path.stat()
        except OSError:
            return None
        return stat.st_size, stat.st_mtime_ns

    def pull(self) -> list[str]:
        """Take in the other devices' entries. Returns the videos that changed."""
        path = self._sync_path()
        if path is None:
            return []
        theirs = splits.read_file(path)
        changed = [vid for vid, entry in theirs.items()
                   if splits.merge({vid: self._entries[vid]} if vid in self._entries else {},
                                   {vid: entry})[1]]
        if changed:
            self._entries, _ = splits.merge(self._entries, theirs)
            try:
                splits.write_file(self._file, self._entries, session.device_name())
            except OSError as exc:
                log.warning("could not save %s: %s", self._file, exc)
        for vid in changed:
            entry = self._entries[vid]
            if entry.get("status") == splits.WANTED:
                self.request(splits.video_track(vid, entry))
            else:
                self.emit("changed", vid)
                # Split on the phone from its chapters: lined up here.
                self._follow_up(vid, naming=False)
                GLib.idle_add(self._pump)
        # Requests already merged earlier but never looked at (app restarted).
        for vid, entry in list(self._entries.items()):
            if entry.get("status") == splits.WANTED and not self.pending(vid):
                self.request(splits.video_track(vid, entry))
        return changed

    def watch(self) -> None:
        if self._monitor is not None:
            self._monitor.cancel()
            self._monitor = None
        path = self._sync_path()
        if path is None:
            return
        self._monitor = Gio.File.new_for_path(str(path)).monitor_file(Gio.FileMonitorFlags.NONE, None)
        self._monitor.connect("changed", self._on_file_changed)
        self.pull()

    def _on_file_changed(self, _monitor, _file, _other, event) -> None:
        if event not in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.CREATED):
            return
        path = self._sync_path()
        if path is not None and self._fingerprint(path) == self._own_fingerprint:
            return                      # our own write coming back
        if self._pull_source:
            GLib.source_remove(self._pull_source)
        self._pull_source = GLib.timeout_add(1500, self._pull_later)

    def _pull_later(self) -> bool:
        self._pull_source = 0
        self.pull()
        return False

    def flush(self) -> None:
        """On quit: write the sync file now if a write is waiting."""
        if self._export_source:
            GLib.source_remove(self._export_source)
            self._export()
