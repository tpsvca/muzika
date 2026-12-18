"""Playback: a GStreamer pipeline plus the queue that feeds it."""

from __future__ import annotations

import logging
import random
import time

import gi

gi.require_version("Gst", "1.0")
from gi.repository import GLib, GObject, Gst  # noqa: E402

from . import audio_cache, radio as radio_mod, session, splits, tasks  # noqa: E402

log = logging.getLogger(__name__)

REPEAT_NONE, REPEAT_ALL, REPEAT_ONE = "none", "all", "one"

#: A pause, a skip and a resume in quick succession write the handoff file once.
HANDOFF_SETTLE_MS = 1500


class Player(GObject.Object):
    """playbin3 wrapper with a shuffleable queue.

    The queue keeps tracks in the order they were added; `_order` is the
    sequence we actually play. Shuffling permutes `_order`, never the queue,
    so turning shuffle off restores the original order without refetching.
    """

    __gsignals__ = {
        "track-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "state-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "position-changed": (GObject.SignalFlags.RUN_FIRST, None, (GObject.TYPE_INT64, GObject.TYPE_INT64)),
        "queue-changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "playback-error": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
        # Worth saying, not an error: "Picked up … from Pixel 7 Pro".
        "notice": (GObject.SignalFlags.RUN_FIRST, None, (str,)),
    }

    def __init__(self, api, store, cache=None) -> None:
        super().__init__()
        self._api = api
        self._store = store
        # The audio cache (audio_cache.AudioCache) keeping the next songs on
        # disk; None plays straight from the network.
        self._cache = cache
        # Long videos turned into their songs (set by the window): radio and
        # autoplay put tracks in the queue without going through it otherwise.
        self.expand_tracks = lambda tracks: tracks
        # Shuffle, reorder, add or remove: what comes next changed.
        self.connect("queue-changed", lambda *_: self._keep_ahead())

        Gst.init(None)
        self._bin = Gst.ElementFactory.make("playbin3", "muzika-player")
        if self._bin is None:
            raise RuntimeError("GStreamer playbin3 is unavailable")
        self._headers: dict = {}
        self._bin.connect("source-setup", self._on_source_setup)

        # Audio only. Left to its own devices playbin3 will set up a video
        # chain and can open its own output window; we never want that.
        # GstPlayFlags: AUDIO|SOFT_VOLUME|BUFFERING. Not DOWNLOAD: in that
        # mode playback waits until GStreamer expects the whole file to
        # arrive in time - a song took 6.8 s to start instead of 1.0 s, a mix
        # 13 s instead of 1 s (measured 2026-12-10). Songs are kept on disk
        # by the audio cache instead.
        self._bin.set_property("flags", 0x002 | 0x010 | 0x100)
        fakesink = Gst.ElementFactory.make("fakesink", None)
        if fakesink is not None:
            fakesink.set_property("sync", False)
            self._bin.set_property("video-sink", fakesink)

        bus = self._bin.get_bus()
        bus.add_signal_watch()
        bus.connect("message::eos", lambda *_: self.next(user=False))
        bus.connect("message::error", self._on_bus_error)
        bus.connect("message::buffering", self._on_buffering)
        bus.connect("message::async-done", self._on_async_done)

        self._queue: list[dict] = []
        self._order: list[int] = []
        self._cursor: int = -1
        self._shuffle = False
        self._repeat = REPEAT_NONE
        self._loading = False
        self._resolve_token = 0
        # Which track has already used its one 403 retry.
        self._retried_track: str | None = None
        # The load (resolve token) that gave up on streaming and waits for
        # the audio cache's download instead.
        self._awaiting_download: int | None = None
        # What the user asked for. Querying the pipeline with a zero timeout
        # reports the state it has actually reached, and PLAYING is reached
        # asynchronously - so right after set_state() it still says PAUSED and
        # the button would show the wrong icon.
        self._intended_playing = False
        # Which page filled the queue, so that page's Play button can show
        # Pause while it is the thing playing.
        self._source: str | None = None
        self.autoplay_radio = True

        # Whether the current track is actually in the pipeline. A restored
        # track is shown but not loaded - that would mean resolving a stream
        # nobody asked for yet - so play has to load it first.
        self._loaded = False
        # Where a restored track starts, in nanoseconds, until it is loaded.
        self._resume_ns = 0
        # A seek waiting for the pipeline to preroll; playback starts after it.
        self._pending_seek_ns: int | None = None
        # When this machine's own playback last changed. Another device's
        # session is taken over only when it is newer - see follow_other_device.
        self._local_changed_at = 0.0
        # Which remote session was last taken over, so it is never taken twice
        # even if the other device's clock runs ahead of this one.
        self._adopted_remote: str | None = None
        self._handoff_source = 0
        self._save_ticks = 0
        # Where the pipeline last was, for when an error has already torn it
        # down and it can no longer be asked.
        self._last_position_ns = 0
        # The skip that follows a track failing to resolve, still to happen.
        # Pausing in the meantime cancels it.
        self._skip_pending = False
        # Song radio (see radio.py). How long the current track has actually
        # been heard, the track that count belongs to, the radio already
        # fetched for it, and the track a fetch has been started for.
        self._heard_ms = 0
        self._heard_track: str | None = None
        self._song_radio: tuple[str, list[dict]] | None = None
        self._song_radio_asked: str | None = None
        # The video whose stream is in the pipeline. A song inside a video is a
        # stretch of that one stream, so moving to another song of the same
        # video is a seek - or, for the very next song, nothing at all - and
        # never a fresh fetch. That is what makes a split mix play gaplessly.
        self._pipeline_parent: str | None = None
        self._end_timer = 0
        self._seek_guard: tuple[int, float] | None = None  # see _landed()

        GLib.timeout_add(500, self._tick)
        self._restore()

    # ------------------------------------------------------------- properties

    @property
    def current(self) -> dict | None:
        if 0 <= self._cursor < len(self._order):
            return self._queue[self._order[self._cursor]]
        return None

    @property
    def queue(self) -> list[dict]:
        return [self._queue[i] for i in self._order]

    @property
    def queue_position(self) -> int:
        return self._cursor

    @property
    def loading(self) -> bool:
        return self._loading

    @property
    def playing(self) -> bool:
        return self._intended_playing

    @property
    def shuffle(self) -> bool:
        return self._shuffle

    @shuffle.setter
    def shuffle(self, enabled: bool) -> None:
        if enabled == self._shuffle:
            return
        self._shuffle = enabled
        current_index = self._order[self._cursor] if 0 <= self._cursor < len(self._order) else None
        if enabled:
            rest = [i for i in self._order if i != current_index]
            random.shuffle(rest)
            self._order = ([current_index] if current_index is not None else []) + rest
        else:
            self._order = sorted(self._order)
        if current_index is not None:
            self._cursor = self._order.index(current_index)
        self.emit("queue-changed")
        self._save_queue()

    @property
    def repeat(self) -> str:
        return self._repeat

    @repeat.setter
    def repeat(self, mode: str) -> None:
        self._repeat = mode
        self.emit("state-changed")
        self._save_position()

    @property
    def volume(self) -> float:
        return float(self._bin.get_property("volume"))

    @volume.setter
    def volume(self, value: float) -> None:
        self._bin.set_property("volume", max(0.0, min(1.0, value)))

    # ------------------------------------------------------------ queue edits

    @property
    def source(self) -> str | None:
        return self._source

    def set_queue(self, tracks: list[dict], start: int | None = None,
                  shuffle: bool | None = None, source: str | None = None) -> None:
        """Replace the queue and start playing.

        `start` is the track the user picked, or None for "no preference".
        `shuffle` of None keeps whatever the shuffle toggle is currently set to,
        so clicking a song does not silently turn the toggle off.
        """
        tracks = [t for t in tracks if t.get("id")]
        if not tracks:
            return
        self._queue = list(tracks)
        self._order = list(range(len(tracks)))
        self._source = source
        if shuffle is None:
            shuffle = self._shuffle
        self._shuffle = shuffle
        if shuffle:
            random.shuffle(self._order)
            if start is not None and 0 <= start < len(tracks):
                # The user picked this track, so it plays first and the rest
                # are shuffled behind it.
                self._order.remove(start)
                self._order.insert(0, start)
            self._cursor = 0
        else:
            self._cursor = start if (start is not None and 0 <= start < len(tracks)) else 0
        self.emit("queue-changed")
        self._save_queue()
        self._load_current()

    def append(self, tracks: list[dict]) -> None:
        tracks = [t for t in tracks if t.get("id")]
        if not tracks:
            return
        base = len(self._queue)
        self._queue.extend(tracks)
        new_indices = list(range(base, base + len(tracks)))
        if self._shuffle:
            random.shuffle(new_indices)
        self._order.extend(new_indices)
        self.emit("queue-changed")
        self._save_queue()
        if self._cursor < 0:
            self._cursor = 0
            self._load_current()

    def play_next(self, track: dict) -> None:
        """Insert directly after the current track."""
        if not track.get("id"):
            return
        self._queue.append(track)
        self._order.insert(self._cursor + 1, len(self._queue) - 1)
        self.emit("queue-changed")
        self._save_queue()

    def remove_at(self, position: int) -> None:
        if not 0 <= position < len(self._order):
            return
        self._order.pop(position)
        if position < self._cursor:
            self._cursor -= 1
        elif position == self._cursor:
            self._cursor -= 1
            self.next(user=True)
        self.emit("queue-changed")
        self._save_queue()

    def clear(self) -> None:
        self._intended_playing = False
        self._bin.set_state(Gst.State.NULL)
        self._pipeline_parent = None
        self._seek_guard = None
        self._queue, self._order, self._cursor = [], [], -1
        self._loaded = False
        self._resume_ns = 0
        session.clear_local()
        self.emit("queue-changed")
        self.emit("track-changed")
        self.emit("state-changed")

    def apply_splits(self, video_id: str, entry: dict) -> bool:
        """The songs of a video just became known (or were edited): put them in
        the queue in place of the whole video. If that video is playing, carry
        on without a break - the same stream keeps playing and the current song
        becomes whichever one is at the current spot. Returns whether anything
        changed.
        """
        if not self._queue:
            return False
        new_queue: list[dict] = []
        mapping: dict[int, list[int]] = {}
        placed: dict[str, int] = {}
        playing = self._order[self._cursor] if 0 <= self._cursor < len(self._order) else -1
        taken = {t.get("id") for t in self._queue}
        for index, item in enumerate(self._queue):
            if item.get("id") == video_id or splits.parent_id(item) == video_id:
                replaced = splits.rewrite([item], video_id, entry) or [item]
                if index != playing:
                    # The songs on their own, where found - except what is
                    # playing from the mix's stream this moment.
                    replaced = splits.prefer_standalone(replaced, {video_id: entry}, taken)
                    taken.update(t["id"] for t in replaced)
                picks = []
                for track in replaced:
                    if track["id"] not in placed:
                        placed[track["id"]] = len(new_queue)
                        new_queue.append(track)
                    picks.append(placed[track["id"]])
                mapping[index] = picks
            else:
                mapping[index] = [len(new_queue)]
                new_queue.append(item)
        if new_queue == self._queue:
            return False

        current = self.current
        playing_whole = current is not None and current.get("id") == video_id
        position_ns = self.position_duration()[0] if playing_whole else 0
        order: list[int] = []
        used: set[int] = set()
        cursor = -1
        for position, old_index in enumerate(self._order):
            picks = [j for j in mapping.get(old_index, []) if j not in used]
            if position == self._cursor:
                cursor = len(order)
                if playing_whole and len(picks) > 1:
                    at_ms = position_ns // Gst.MSECOND
                    cursor += next((k for k, j in enumerate(picks)
                                    if (splits.segment_of(new_queue[j]) or (0, 0, 0))[2] > at_ms),
                                   len(picks) - 1)
                elif not picks:
                    cursor = max(0, len(order) - 1)
            order.extend(picks)
            used.update(picks)
        if self._shuffle and 0 <= cursor < len(order):
            upcoming = order[cursor + 1:]
            random.shuffle(upcoming)
            order = order[:cursor + 1] + upcoming
        self._queue, self._order = new_queue, order
        self._cursor = min(cursor, len(order) - 1) if order else -1
        if playing_whole and not self._loaded:
            # Restored or parked: the saved spot was in the whole video.
            self._resume_ns = max(0, position_ns - self._offset_ns())
        self.emit("queue-changed")
        self.emit("track-changed")
        self._save_queue()
        self._save_position()
        return True

    def jump_to(self, position: int) -> None:
        if 0 <= position < len(self._order):
            self._cursor = position
            self._load_current()

    # -------------------------------------------------------------- transport

    def play(self) -> None:
        self.follow_other_device(announce=True)
        if self.current is None:
            return
        if not self._loaded:
            # Restored, or taken over from another device: fetch the stream
            # and pick up where it was.
            self._load_current(start_ns=self._resume_ns)
            return
        self._intended_playing = True
        self._bin.set_state(Gst.State.PLAYING)
        self.emit("state-changed")
        self._save_position()

    def pause(self) -> None:
        self._intended_playing = False
        self._skip_pending = False
        if self._loaded:
            self._bin.set_state(Gst.State.PAUSED)
        self.emit("state-changed")
        self._save_position()

    def toggle(self) -> None:
        self.pause() if self.playing else self.play()

    def stop(self) -> None:
        self._intended_playing = False
        self._bin.set_state(Gst.State.NULL)
        self._pipeline_parent = None
        self._seek_guard = None
        self.emit("state-changed")

    def next(self, user: bool = True) -> None:
        if user and not self.playing:
            self.follow_other_device(announce=True)
        if not self._order:
            return
        if self._repeat == REPEAT_ONE and not user:
            self.seek(0)
            self.play()
            return
        if not user and self._start_song_radio():
            return
        if self._cursor + 1 < len(self._order):
            self._cursor += 1
            self._load_current()
            return
        if self._repeat == REPEAT_ALL:
            self._cursor = 0
            self._load_current()
            return
        if self.autoplay_radio and not user and self.current:
            self._extend_with_radio()
            return
        self.stop()

    def previous(self) -> None:
        if not self.playing:
            self.follow_other_device(announce=True)
        # Restart the track first, like every other music player.
        position, _ = self.position_duration()
        if position > 5 * Gst.SECOND:
            self.seek(0)
            return
        if self._cursor > 0:
            self._cursor -= 1
            self._load_current()
        else:
            self.seek(0)

    def seek(self, nanoseconds: int) -> None:
        if not self._loaded:
            # Nothing in the pipeline yet: remember the spot for play.
            self._resume_ns = max(0, int(nanoseconds))
            self._save_position()
            return
        # ACCURATE rather than KEY_UNIT: keyframe snapping can land several
        # seconds from where the user clicked, and for audio the extra cost
        # of an exact seek is negligible.
        window = self._window(self.current)
        target = max(0, int(nanoseconds))
        if window:
            target = min(window[0] + target, window[1] - Gst.SECOND // 2)
        if self._pending_seek_ns is not None:
            # Still prerolling: the seek waiting for it goes here instead.
            self._pending_seek_ns = target
            return
        self._seek_to(target)
        self._save_position()

    def _seek_to(self, target: int) -> None:
        self._bin.seek_simple(Gst.Format.TIME,
                              Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE, target)
        if self._window(self.current):
            self._seek_guard = (target, time.monotonic() + 3.0)

    def _landed(self, now: int) -> bool:
        """Whether a seek inside a video has arrived, or been given up on.

        Until the stream lands, position queries can still answer with where
        it was - which, seeking back across a song boundary, looks exactly
        like the song having ended.
        """
        if self._seek_guard is None:
            return True
        target, deadline = self._seek_guard
        if abs(now - target) < 1500 * Gst.MSECOND or time.monotonic() > deadline:
            self._seek_guard = None
            return True
        return False

    def seek_fraction(self, fraction: float) -> None:
        _, duration = self.position_duration()
        if duration > 0:
            self.seek(int(duration * max(0.0, min(1.0, fraction))))

    @staticmethod
    def _window(track: dict | None) -> tuple[int, int] | None:
        """(start, end) in nanoseconds of a song inside a video, else None."""
        seg = splits.segment_of(track)
        return (seg[1] * Gst.MSECOND, seg[2] * Gst.MSECOND) if seg else None

    def _offset_ns(self, track: dict | None = None) -> int:
        window = self._window(track if track is not None else self.current)
        return window[0] if window else 0

    def position_duration(self) -> tuple[int, int]:
        """Position and length of the current track. For a song inside a
        video both count from the song's own start, never the video's."""
        track = self.current
        window = self._window(track)
        if not self._loaded:
            length = int(track.get("duration") or 0) * Gst.SECOND if track else 0
            return self._resume_ns, length
        offset = window[0] if window else 0
        if self._pending_seek_ns is not None:
            if window:
                return max(0, self._pending_seek_ns - offset), window[1] - window[0]
            ok_dur, duration = self._bin.query_duration(Gst.Format.TIME)
            return self._pending_seek_ns, (duration if ok_dur else 0)
        ok_pos, position = self._bin.query_position(Gst.Format.TIME)
        position = position if ok_pos else 0
        if window:
            if not ok_pos or not self._landed(position):
                position = self._seek_guard[0] if self._seek_guard else offset
            return max(0, min(position - offset, window[1] - window[0])), window[1] - window[0]
        ok_dur, duration = self._bin.query_duration(Gst.Format.TIME)
        return position, (duration if ok_dur else 0)

    # ---------------------------------------------------------------- internals

    def _prefetch_next(self) -> None:
        """Resolve the following track while this one plays, so skipping and
        reaching the end are both instant instead of a yt-dlp round trip."""
        self._keep_ahead()
        nxt = self._cursor + 1
        if not (0 <= nxt < len(self._order)):
            return
        track = self._queue[self._order[nxt]]
        if self._cache is not None and self._cache.has(audio_cache.source_of(track)):
            return
        tasks.run_async(lambda: self._api.prefetch(track), lambda _r: None,
                        lambda _e: None)

    def _keep_ahead(self) -> None:
        """The song playing (or shown) and the next AHEAD songs on disk.

        Songs of one mix share its file, so they ask for it once.
        """
        if self._cache is None:
            return
        current = audio_cache.source_of(self.current)
        # The song shown first: a restored session's song is on disk by the
        # time play is pressed, and one playing from the network has a
        # fallback when YouTube cuts the stream.
        wanted: list[str] = [current] if current else []
        for position in range(self._cursor + 1,
                              min(len(self._order), self._cursor + 1 + audio_cache.AHEAD)):
            source = audio_cache.source_of(self._queue[self._order[position]])
            if source and source not in wanted:
                wanted.append(source)
        self._cache.want(wanted)

    def _load_current(self, start_ns: int = 0) -> None:
        track = self.current
        if track is None:
            return
        # Kept as the position while the stream resolves, so dying in that
        # second or two does not lose a restored spot.
        self._resume_ns = max(0, int(start_ns))
        if track["id"] != self._heard_track:
            # A retry or a resume of the same track keeps what was heard.
            self._heard_track = track["id"]
            self._heard_ms = 0
            self._song_radio = None
            self._song_radio_asked = None
        if self._switch_in_stream(track):
            return
        self._last_position_ns = self._resume_ns
        self._loaded = False
        self._pending_seek_ns = None
        self._loading = True
        # Every load is meant to be heard. Pausing before it arrives clears
        # this, and then nothing below may start the sound.
        self._intended_playing = True
        self._skip_pending = False
        self._awaiting_download = None
        self._resolve_token += 1
        token = self._resolve_token
        self._race_download(track, token)
        self._bin.set_state(Gst.State.NULL)
        self._pipeline_parent = None
        self._seek_guard = None
        self.emit("track-changed")
        self.emit("state-changed")
        self._save_position()

        def resolve():
            # Already on disk: no address to look up, no network to wait for.
            if self._cache is not None:
                hit = self._cache.path(audio_cache.source_of(track))
                if hit is not None:
                    return Gst.filename_to_uri(str(hit)), {}
            # The whole track goes through: non-YouTube sources carry the page
            # URL that yt-dlp needs, which a bare id cannot express.
            return self._api.stream(track)

        def done(result):
            if token != self._resolve_token:
                return  # superseded by a newer request
            url, headers = result
            self._headers = headers
            self._loading = False
            if not self._intended_playing:
                # Paused while it was being fetched: stay on it, silent.
                self._park(self._resume_ns)
                return
            self._loaded = True
            self._bin.set_property("uri", url)
            self._pipeline_parent = splits.parent_id(track)
            offset = self._offset_ns(track)
            if self._resume_ns > 0 or offset > 0:
                # A pipeline cannot seek before it has prerolled: pause it,
                # seek once it is ready, and only then let it play - so the
                # start of the song is never heard on the way. A song inside a
                # video starts by seeking to its place in the video.
                self._pending_seek_ns = offset + self._resume_ns
                self._bin.set_state(Gst.State.PAUSED)
            else:
                self._bin.set_state(Gst.State.PLAYING)
            self._resume_ns = 0
            self.emit("state-changed")
            self._save_position()
            tasks.run_async(lambda: self._store.record_play(track))
            self._prefetch_next()

        def failed(exc):
            if token != self._resolve_token:
                return
            self._loading = False
            wanted = self._intended_playing
            self._intended_playing = False
            self.emit("state-changed")
            self.emit("playback-error", f"Could not play “{track.get('title', '')}”: {exc}")
            # Move on only if you were listening, and only if you still are
            # when the moment comes.
            self._skip_pending = wanted
            GLib.timeout_add_seconds(1, self._skip_after_failure)

        tasks.run_async(resolve, done, failed)

    def _switch_in_stream(self, track: dict) -> bool:
        """Move to a song of the video already in the pipeline, without a new
        fetch: nothing at all when it follows on from where playback is, a seek
        when it does not (shuffle, skipping). Returns False when a normal load
        is needed."""
        parent = splits.parent_id(track)
        if (not self._loaded or self._loading
                or parent is None or parent != self._pipeline_parent):
            return False
        target = self._offset_ns(track) + self._resume_ns
        if self._streaming_mix_on_disk():
            ok, now = self._bin.query_position(Gst.Format.TIME)
            if self._pending_seek_ns is not None or not ok or abs(now - target) > 1500 * Gst.MSECOND:
                # A jump, and the mix is on disk by now: from the file that is
                # instant, over the network a seek takes 10-30 s.
                return False
        self._resume_ns = 0
        self._last_position_ns = max(0, target - self._offset_ns(track))
        self._intended_playing = True
        self._skip_pending = False
        if self._end_timer:
            GLib.source_remove(self._end_timer)
            self._end_timer = 0
        if self._pending_seek_ns is not None:
            # Still prerolling for an earlier song of this video: aim the
            # waiting seek here instead. ASYNC_DONE starts playback.
            self._pending_seek_ns = target
        else:
            ok, now = self._bin.query_position(Gst.Format.TIME)
            if self._seek_guard is not None or not ok or abs(now - target) > 1500 * Gst.MSECOND:
                self._seek_to(target)
            self._bin.set_state(Gst.State.PLAYING)
        self.emit("track-changed")
        self.emit("state-changed")
        self._save_position()
        tasks.run_async(lambda: self._store.record_play(track))
        self._prefetch_next()
        return True

    def _streaming_mix_on_disk(self) -> bool:
        uri = self._bin.get_property("current-uri") or ""
        return self._cache is not None and not uri.startswith("file:") \
            and self._cache.has(self._pipeline_parent)

    def _race_download(self, track: dict, token: int) -> None:
        """A song not on disk yet: download it alongside streaming it, and
        whichever is ready first plays.

        Seeking far into a mix over the network took 10-31 s before the first
        sound (measured); the whole mix downloads in 6-25 s, and then every
        song of it starts at once. A single song (3-6 MB) usually streams
        sooner - but YouTube refuses about one stream in three, and the file
        is then the way back in.
        """
        source = audio_cache.source_of(track)
        if self._cache is None or source is None or self._cache.has(source):
            return

        def failed(exc):
            log.info("could not download %s: %s", source, exc)
            if token != self._resolve_token or self._awaiting_download != token:
                return
            # Streaming had already been refused: nothing left to try.
            self._awaiting_download = None
            at = self._resume_ns
            self._park(at)
            self.emit("playback-error",
                      f"Could not play “{track.get('title', '')}”: YouTube refused it")

        def done(_path):
            if token != self._resolve_token:
                return                      # moved on meanwhile
            waiting = self._loading or self._pending_seek_ns is not None \
                or self._bin.get_state(0)[1] != Gst.State.PLAYING
            if waiting and self._intended_playing:
                log.info("%s on disk before the stream got going: playing the file", source)
                resume = self._resume_ns if self._loading else \
                    max(0, (self._pending_seek_ns or 0) - self._offset_ns(self.current))
                self._load_current(resume)

        tasks.run_async(lambda: self._cache.fetch(source), done, failed)

    def _check_song_end(self) -> None:
        """A song inside a video ends where the next one starts, which the
        stream itself never signals: watch for it."""
        window = self._window(self.current)
        if (window is None or not self.playing or not self._loaded
                or self._pending_seek_ns is not None):
            return
        ok, now = self._bin.query_position(Gst.Format.TIME)
        if not ok or not self._landed(now):
            return
        if now < window[0] - 1500 * Gst.MSECOND:
            return                      # not inside this song at all
        remaining = window[1] - now
        if remaining <= 20 * Gst.MSECOND:
            self.next(user=False)
        elif remaining < 700 * Gst.MSECOND and not self._end_timer:
            self._end_timer = GLib.timeout_add(max(1, remaining // Gst.MSECOND),
                                               self._on_end_timer)

    def _on_end_timer(self) -> bool:
        self._end_timer = 0
        self._check_song_end()
        return False

    # ------------------------------------------------------------- song radio

    def _prepare_song_radio(self, duration_ns: int) -> None:
        """Once a looked-up song has been heard, get its radio ready.

        Fetched while the song is still playing, so that when it ends the
        radio starts as promptly as any next track would.
        """
        track = self.current
        if track is None or self._song_radio_asked == track["id"]:
            return
        if not radio_mod.is_search_source(self._source) or self._repeat == REPEAT_ONE:
            return
        duration_ms = duration_ns // Gst.MSECOND if duration_ns > 0 else \
            int(track.get("duration") or 0) * 1000
        if not radio_mod.heard_enough(self._heard_ms, duration_ms):
            return
        seed_id = track["id"]
        self._song_radio_asked = seed_id

        def done(tracks):
            if tracks and self.current is not None and self.current["id"] == seed_id:
                self._song_radio = (seed_id, tracks)

        tasks.run_async(lambda: self._api.song_radio(track), done,
                        lambda exc: log.debug("song radio failed: %s", exc))

    def _start_song_radio(self) -> bool:
        """The looked-up song has ended: carry on with the radio built from it."""
        track = self.current
        ready = self._song_radio
        self._song_radio = None
        if track is None or ready is None or ready[0] != track["id"]:
            return False
        if not radio_mod.is_search_source(self._source):
            return False
        tracks = self.expand_tracks(list(ready[1]))
        # The song stays in the queue as the thing just played, so Previous
        # goes back to it; the rest of the search results make way.
        self._queue = [track] + list(tracks)
        self._order = list(range(len(self._queue)))
        self._cursor = 1
        self._source = radio_mod.SOURCE_PREFIX + track["id"]
        self.emit("queue-changed")
        self._save_queue()
        self._load_current()
        self.emit("notice", f"Radio from “{track.get('title', '')}”")
        return True

    def _extend_with_radio(self) -> None:
        track = self.current
        if track is None:
            return
        known = {t["id"] for t in self._queue}
        video_id = track["id"]

        def work():
            return self._api.radio(video_id=video_id, limit=25)

        def done(tracks):
            fresh = [t for t in self.expand_tracks(list(tracks)) if t["id"] not in known]
            if not fresh:
                self.stop()
                return
            self.append(fresh)
            self.next(user=True)

        tasks.run_async(work, done, lambda _exc: self.stop())

    def _on_source_setup(self, _playbin, source) -> None:
        """YouTube ties stream URLs to the client that requested them."""
        if not self._headers:
            return
        try:
            user_agent = self._headers.get("User-Agent")
            if user_agent and hasattr(source.props, "user_agent"):
                source.set_property("user-agent", user_agent)
            extra = Gst.Structure.new_empty("extra-headers")
            for key, value in self._headers.items():
                if key.lower() != "user-agent":
                    extra.set_value(key, value)
            source.set_property("extra-headers", extra)
        except Exception as exc:  # noqa: BLE001 - non-fatal, playback may still work
            log.debug("could not apply stream headers: %s", exc)

    def _skip_after_failure(self) -> bool:
        if self._skip_pending:
            self._skip_pending = False
            # The songs of one video share its stream: if it cannot be had,
            # none of them can. Skip past all of them at once, rather than
            # failing through a 26-song mix one song at a time.
            parent = splits.parent_id(self.current) if splits.segment_of(self.current) else None
            while (parent and self._cursor + 1 < len(self._order)
                   and splits.parent_id(self._queue[self._order[self._cursor + 1]]) == parent):
                self._cursor += 1
            self.next(user=False)
        return False

    def _park(self, at_ns: int) -> None:
        """Drop a dead stream but keep the song and the spot - the same state as
        a track restored after a restart: shown, paused, nothing loaded, so play
        resolves a fresh URL and carries on from exactly here."""
        self._resolve_token += 1        # a resolve in flight would start playback
        self._bin.set_state(Gst.State.NULL)
        self._pipeline_parent = None
        self._seek_guard = None
        self._intended_playing = False
        self._loading = False
        self._loaded = False
        self._pending_seek_ns = None
        self._skip_pending = False
        self._retried_track = None
        self._awaiting_download = None
        self._resume_ns = max(0, int(at_ns))
        self.emit("state-changed")
        # Locally only: nothing happened that another device should hear of.
        self._save_position(handoff=False)

    def _on_bus_error(self, _bus, message) -> None:
        error, debug = message.parse_error()
        log.warning("gstreamer error: %s (%s)", error.message, debug)
        if self._loaded and self._pending_seek_ns is None:
            ok, position = self._bin.query_position(Gst.Format.TIME)
            position -= self._offset_ns()
            if ok and position > 0:
                self._last_position_ns = position
        self._bin.set_state(Gst.State.NULL)
        self._pipeline_parent = None
        self._seek_guard = None

        # Paused, a stream can still fail in the background - YouTube answers
        # 403 once a URL goes stale. Every recovery below ends in playback, so
        # a paused player used to start the music by itself, and with handoff
        # also claim the session from the phone. Paused, do nothing you would
        # hear: keep the song and the spot, and fetch afresh on play.
        if not self._intended_playing:
            self._park(self._last_position_ns)
            return

        # "Forbidden" is YouTube rejecting a stream URL that extracted fine and
        # then went stale - a different address, an expired token, or a player
        # cache yt-dlp needs to rebuild. The URL is cached, so simply pressing
        # play again replays the same dead one. Throw it away and resolve once
        # more before giving up; one retry per track, so a genuinely dead
        # track cannot loop.
        track = self.current
        stale = "forbidden" in f"{error.message} {debug}".lower() or "403" in f"{debug}"
        if stale and track is not None and self._retried_track != track.get("id"):
            self._retried_track = track.get("id")
            log.info("stream was rejected; re-resolving %s", track.get("title", ""))
            self._api.forget_stream(splits.parent_id(track))
            self._api.clear_stream_cache()
            # From where it died, not from the top.
            self._load_current(start_ns=self._last_position_ns)
            return

        # Refused twice. YouTube refuses streams far more often than yt-dlp's
        # chunked downloads, and the audio cache usually has one under way
        # (started with the load): play from disk instead of giving up. Seen
        # 2026-12-18 - two 403s, then the file arrived 4 s later, unused.
        source = audio_cache.source_of(track) if track is not None else None
        if stale and self._cache is not None and source is not None:
            if self._cache.has(source):
                log.info("stream refused again; playing %s from disk", source)
                self._load_current(start_ns=self._last_position_ns)
                return
            log.info("stream refused again; waiting for the download of %s", source)
            self._loading = True
            self._loaded = False
            self._resume_ns = self._last_position_ns
            self._awaiting_download = self._resolve_token
            self._race_download(track, self._resolve_token)
            self.emit("state-changed")
            return

        # Drop the dead stream as well: left "loaded", Play set the same
        # refused URL going again, and failed again, on every press.
        self._park(self._last_position_ns)
        self.emit("playback-error", error.message)

    def _on_buffering(self, _bus, message) -> None:
        percent = message.parse_buffering()
        if percent < 100:
            self._bin.set_state(Gst.State.PAUSED)
        elif (self.current is not None and self._intended_playing
              and self._pending_seek_ns is None):
            self._bin.set_state(Gst.State.PLAYING)

    def _on_async_done(self, _bus, _message) -> None:
        target = self._pending_seek_ns
        if target is None:
            return
        self._pending_seek_ns = None
        self._bin.seek_simple(Gst.Format.TIME,
                              Gst.SeekFlags.FLUSH | Gst.SeekFlags.ACCURATE, target)
        if self._intended_playing:
            self._bin.set_state(Gst.State.PLAYING)
        # The handoff write was held back while this was pending.
        self._save_position()

    def _tick(self) -> bool:
        if self.current is not None:
            position, duration = self.position_duration()
            if self._loaded and self._pending_seek_ns is None and position > 0:
                self._last_position_ns = position
            # A few seconds of real playback means the stream was fine, so the
            # track earns its 403 retry back. Without this a song that goes
            # stale twice in one session refuses the second recovery.
            if position > 3 * Gst.SECOND and self._retried_track is not None:
                self._retried_track = None
            self.emit("position-changed", position, duration)
            if self.playing and self._loaded and self._pending_seek_ns is None:
                self._heard_ms += 500
                self._prepare_song_radio(duration)
                self._check_song_end()
            # Every ten seconds while playing, so a crash resumes close to
            # where it was. Local only: other devices work the position out
            # from when the track started.
            self._save_ticks += 1
            if self.playing and self._save_ticks >= 20:
                self._save_ticks = 0
                self._save_position(handoff=False)
        return True

    # ------------------------------------------------------------ persistence

    def _restore(self) -> None:
        """Pick up what was playing before the app was closed - or, if another
        device has played since, what it was playing."""
        saved = session.load_local()
        if saved is not None:
            self._apply(saved)
        self.follow_other_device()

    def _apply(self, saved: dict) -> None:
        """Take on a saved session, paused, with nothing loaded until play."""
        self._resolve_token += 1        # a resolve in flight belongs to the old queue
        self._bin.set_state(Gst.State.NULL)
        self._pipeline_parent = None
        self._seek_guard = None
        self._intended_playing = False
        self._loading = False
        self._loaded = False
        self._pending_seek_ns = None
        self._queue = list(saved["queue"])
        self._order = list(saved["order"])
        self._cursor = saved["cursor"]
        self._shuffle = saved["shuffle"]
        self._repeat = saved["repeat"]
        self._source = None
        self._resume_ns = int(saved["position_ms"]) * Gst.MSECOND
        self._local_changed_at = saved["saved_at"]
        self.emit("queue-changed")
        self.emit("track-changed")
        self.emit("state-changed")

    def follow_other_device(self, announce: bool = False) -> bool:
        """Take over another device's session when it is newer than anything
        done here: pause on the phone, press play here, and it carries on with
        the same song, spot and shuffled order.

        Never while playing - that is this machine's own, newer session. Asked
        before play, skip and back act, and when the window comes to the front,
        so what is shown is what play will do.
        """
        if self.playing or self._loading:
            return False
        remote = session.newer_than(self._local_changed_at)
        if remote is None:
            return False
        stamp = f"{remote['device_id']}@{remote['saved_at']}"
        if stamp == self._adopted_remote:
            return False
        self._adopted_remote = stamp
        self._apply(remote)
        # Kept locally, but not written back to the handoff file: nothing has
        # happened here yet, and claiming the session would only bounce it.
        self._save_queue(handoff=False)
        self._save_position(handoff=False)
        if announce and self.current:
            self.emit("notice", f"Picked up “{self.current.get('title', '')}” "
                                f"from {remote['device']}")
        return True

    def _position_ms(self) -> tuple[int, int]:
        position, duration = self.position_duration()
        return position // Gst.MSECOND, duration // Gst.MSECOND

    def _save_queue(self, handoff: bool = True) -> None:
        self._local_changed_at = time.time()
        session.save_queue(self._queue, list(self._order), self._shuffle)
        if handoff:
            self._schedule_handoff()

    def _save_position(self, handoff: bool = True) -> None:
        if not self._queue:
            return
        self._local_changed_at = time.time()
        position, duration = self._position_ms()
        session.save_position(self.current, self._cursor, position, duration, self._repeat)
        if handoff:
            self._schedule_handoff()

    def _schedule_handoff(self) -> None:
        if self._handoff_source:
            GLib.source_remove(self._handoff_source)
        self._handoff_source = GLib.timeout_add(HANDOFF_SETTLE_MS, self._publish_handoff)

    def _publish_handoff(self) -> bool:
        """Tell the other devices what is playing. Skipped while a stream is
        still resolving: the pipeline is then still on the previous track, and
        its position would be written against the new one. Sound starting
        fires this again with the right numbers."""
        self._handoff_source = 0
        if not self._queue or self._loading or self._pending_seek_ns is not None:
            return False
        position, duration = self._position_ms()
        session.publish(self._queue, list(self._order), self._cursor, self._shuffle,
                        self._repeat, position, duration, self.playing)
        return False

    def save_now(self) -> None:
        """On quit: the exact spot, locally and for the other devices, now -
        a timer still pending would never fire."""
        if self._handoff_source:
            GLib.source_remove(self._handoff_source)
            self._handoff_source = 0
        if not self._queue:
            return
        self._intended_playing = False
        self._save_position(handoff=False)
        if self._handoff_source:
            GLib.source_remove(self._handoff_source)
            self._handoff_source = 0
        position, duration = self._position_ms()
        session.publish(self._queue, list(self._order), self._cursor, self._shuffle,
                        self._repeat, position, duration, False)
