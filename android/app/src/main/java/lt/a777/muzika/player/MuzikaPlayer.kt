package lt.a777.muzika.player

import android.annotation.SuppressLint
import android.content.Context
import android.content.ComponentName
import android.content.Intent
import android.content.ServiceConnection
import android.os.IBinder
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.MediaMetadata
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.exoplayer.source.SilenceMediaSource
import androidx.media3.session.MediaSessionService
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import lt.a777.muzika.data.SplitStore
import lt.a777.muzika.data.Store
import lt.a777.muzika.data.Track
import lt.a777.muzika.sources.SongRadio
import lt.a777.muzika.sources.Sources
import lt.a777.muzika.sources.Splits
import lt.a777.muzika.widget.NowPlayingWidget

private const val TAG = "MuzikaPlayer"

/** How long a track may fail to advance before it is treated as stalled. */
private const val STALL_TIMEOUT_MS = 12_000L

/** A pause, a skip and a resume in quick succession write the handoff file once. */
private const val HANDOFF_SETTLE_MS = 1_500L

/** How often a paused player looks for another device's session: 8 ticks, 4 s. */
private const val FOLLOW_TICKS = 8

/** Marks the stand-in item a [MuzikaPlayer.cue] puts in ExoPlayer. */
private object CueTag

/**
 * A song inside a video that ends this close to the end of the video's stream
 * is left to ExoPlayer's own end of item, which crosses into a lined-up next
 * track without a gap.
 */
private const val STREAM_END_SLACK_MS = 1_000L

const val REPEAT_NONE = 0
const val REPEAT_ALL = 1
const val REPEAT_ONE = 2

/**
 * Playback and the queue.
 *
 * The queue keeps tracks in the order they were added; [order] is the sequence
 * actually played. Shuffling permutes the order, never the queue, so turning
 * shuffle off restores what you had without refetching anything.
 */
@SuppressLint("StaticFieldLeak")
object MuzikaPlayer {
    private lateinit var context: Context
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main)

    var exo: ExoPlayer? = null
        private set

    private var queue: List<Track> = emptyList()
    private var order: MutableList<Int> = mutableListOf()
    private var cursor: Int = -1
    private var resolveToken = 0

    /**
     * Which [order] index is already lined up inside ExoPlayer as the item
     * after the current one, or null when nothing is queued.
     *
     * Keeping the next track in ExoPlayer's own playlist is not an
     * optimisation, it is what keeps playback alive in the background. If the
     * player is allowed to reach STATE_ENDED, Media3 immediately drops the
     * service out of the foreground, and Android then refuses to let a
     * backgrounded app start a foreground service again
     * (ForegroundServiceStartNotAllowedException, "BFGS denied"). Playback
     * carries on unprotected until the process is reaped - the "music stopped
     * and never came back" bug. Handing the next item to ExoPlayer before the
     * current one ends means the player goes READY -> BUFFERING -> READY and
     * never sits in ENDED at all.
     */
    private var queuedNext: Int? = null

    /** Guards the one automatic retry of a failed track. */
    private var retriedCurrent = false

    // Song radio - see [SongRadio]. A song found by searching and heard out is
    // followed by a radio built from it instead of by the next search result.
    /** How long the current track has actually been heard, and which track that is. */
    private var heardMs = 0L
    private var heardTrack: String? = null
    /** The radio already fetched for the current track: its id, and the tracks. */
    private var songRadio: Pair<String, List<Track>>? = null
    /** The track a radio has been asked for, so it is only ever asked once. */
    private var songRadioAsked: String? = null
    /**
     * The radio's first track is what ExoPlayer holds as its next item, in
     * place of the next search result. The queue on screen is untouched until
     * the song really ends: skipping still goes to the next result.
     */
    private var radioLinedUp = false
    /**
     * Whether you want sound right now - as opposed to whether there is any.
     *
     * Every recovery path used to end in play(): the retry after a stream
     * error, the skip after a second one, a stream that finished resolving.
     * So a player left paused, whose dead stream URL failed in the background
     * (YouTube answers 403 once a URL goes stale), started playing the next
     * song by itself - in a pocket, hours later. With handoff that also made
     * it the "newest" session and stole it from the desktop.
     *
     * Set by play and by starting something; cleared by every pause - this
     * app's, the notification's, unplugged headphones, a lost audio focus.
     * Nothing automatic may make a sound unless it is set.
     */
    private var wantsPlay = false
    /** Stall detection: the last position we saw, and when it stopped moving. */
    private var lastPositionSeen = -1L
    private var stalledSince = 0L
    private var recovering = false
    /** Counts tick() passes, so the widget is refreshed far less often. */
    private var widgetTicks = 0
    /** Counts tick() passes between saves of the position. */
    private var saveTicks = 0
    /** Counts tick() passes between looks at the handoff file while paused. */
    private var followTicks = 0
    /** The short wait for the exact end of a song inside a video; see [checkSongEnd]. */
    private var songEndJob: kotlinx.coroutines.Job? = null

    /**
     * Start-delay measurement: when the current load began and how long its
     * stream took to resolve. Logged once sound starts ("start: ... sound
     * after N ms"), so the delay between a tap and music is a number in
     * logcat rather than a feeling.
     */
    private var loadStartedAt = 0L
    private var loadResolveMs = -1L

    /**
     * Whether the app is on screen. Taking over another device's session
     * says so in a toast only then: one shown later, when the app is next
     * opened, would describe something long since over.
     */
    var inFront = false

    /**
     * The media notification was swiped away. Media3 turns that into a stop,
     * and showing the next session from another device would put it straight
     * back, so nothing is cued until something is played here again.
     */
    private var notificationDismissed = false

    /** Whether the saved session has been read back yet; it only ever is once. */
    private var restored = false
    /**
     * Where a restored track should start. Nothing is loaded into ExoPlayer on
     * restore - that means a network round trip for a stream nobody asked for
     * yet - so the position waits here until play is pressed.
     */
    private var resumeAtMs = 0L
    /**
     * When this device's own playback last changed. Another device's session
     * is taken over only when it is newer than this - see [followOtherDevice].
     */
    private var localChangedAt = 0L
    /**
     * Which remote session was last taken over, so it is never taken twice.
     * The timestamp comparison alone is not enough: with the other device's
     * clock running ahead, its session stays "newer" than anything done here,
     * and every widget redraw would take it over again from the top.
     */
    private var adoptedRemote: String? = null
    /** Our own binding to [PlaybackService]; see [ensureService]. */
    private var serviceBinding: ServiceConnection? = null
    /** The pending write of the handoff file, so a burst of changes writes once. */
    private var handoffJob: kotlinx.coroutines.Job? = null

    // Observed by Compose
    var current by mutableStateOf<Track?>(null)
        private set
    var isPlaying by mutableStateOf(false)
        private set
    var loading by mutableStateOf(false)
        private set
    var shuffle by mutableStateOf(false)
        private set
    var repeat by mutableIntStateOf(REPEAT_NONE)
        private set
    var positionMs by mutableStateOf(0L)
        private set
    var durationMs by mutableStateOf(0L)
        private set
    var errorText by mutableStateOf<String?>(null)
    /** Something worth saying that is not an error - shown once, then cleared. */
    var notice by mutableStateOf<String?>(null)
    var queueView by mutableStateOf<List<Track>>(emptyList())
        private set
    var queueIndex by mutableIntStateOf(-1)
        private set
    // Compose state, not a plain field: the detail pages decide whether to show
    // Play or Pause by comparing against it, and a plain field never invalidates.
    var source by mutableStateOf<String?>(null)
        private set

    /** Whether the queue has somewhere to go - the notification asks too. */
    val hasNext: Boolean
        get() = repeat != REPEAT_NONE || cursor + 1 < order.size
    val hasPrevious: Boolean
        get() = cursor > 0 || trackPositionMs() > 5000

    /**
     * True when a restored track is showing but nothing is loaded to play it:
     * play has to resolve a stream first rather than just un-pause.
     */
    private val needsLoad: Boolean
        get() = current != null && ((exo?.mediaItemCount ?: 0) == 0 || cued)

    /** ExoPlayer holds the silent stand-in from [cue], not a real stream. */
    private val cued: Boolean
        get() = exo?.currentMediaItem?.localConfiguration?.tag === CueTag

    // ------------------------------------------------ songs inside long videos
    //
    // A song inside a long video (Splits) plays as a stretch of its video's
    // stream. Consecutive songs of one video are NOT separate clipped media
    // items: with YouTube's Opus audio every clip start flushes the decoder
    // and leaves an audible gap. Instead ExoPlayer holds the video itself,
    // un-clipped; starting a song is a seek to its start, and the next song
    // of the same video that starts where this one ends is no seek and no
    // reload at all - only the metadata changes (replaceMediaItem with the
    // same URI is applied in place by Media3, without touching playback).
    // The end of a song is watched for in [checkSongEnd], since the stream
    // itself never signals it.
    //
    // Every position shown, saved or handed off counts from the song's own
    // start; only the calls into ExoPlayer deal in the whole video.

    /** Where a song sits in its video, or null for a track played whole. */
    private fun window(track: Track?): Splits.Segment? = Splits.segmentOf(track)

    /** Where [track] starts in the stream it plays from. */
    private fun startOffset(track: Track): Long = window(track)?.startMs ?: 0L

    /**
     * The current track, if it is what ExoPlayer actually holds - not while
     * its stream is still being fetched with the previous one still loaded.
     */
    private fun loadedTrack(): Track? {
        val track = current ?: return null
        val item = exo?.currentMediaItem ?: return null
        return track.takeIf { item.mediaId == it.id && item.localConfiguration?.tag !== CueTag }
    }

    /** The clip start of the item ExoPlayer holds: a lined-up song begins at its own start. */
    private fun clipStartMs(player: ExoPlayer): Long =
        player.currentMediaItem?.clippingConfiguration?.startPositionMs ?: 0L

    /** Position in the whole stream - for a song, in its video. */
    private fun streamPositionMs(player: ExoPlayer): Long =
        clipStartMs(player) + player.currentPosition.coerceAtLeast(0)

    /** How far into the current track playback is, counted from the track's (the song's) own start. */
    internal fun trackPositionMs(): Long {
        val player = exo ?: return if (current != null) resumeAtMs else 0L
        if (cued) return player.currentPosition.coerceAtLeast(0)
        if (needsLoad) return resumeAtMs
        val track = loadedTrack() ?: return resumeAtMs     // the next one is still resolving
        val window = window(track) ?: return player.currentPosition.coerceAtLeast(0)
        return (streamPositionMs(player) - window.startMs).coerceIn(0, window.lengthMs)
    }

    /** The current track's length: a song's own, never its video's. */
    internal fun trackDurationMs(): Long {
        window(current)?.let { return it.lengthMs }
        val raw = exo?.duration ?: C.TIME_UNSET
        return if (raw > 0) raw else durationMs
    }

    /** Like [trackDurationMs], but unknown stays unknown (C.TIME_UNSET), as Media3 expects. */
    internal fun sessionDurationMs(): Long = window(current)?.lengthMs ?: (exo?.duration ?: C.TIME_UNSET)

    /** Buffered up to, counted like [trackPositionMs]. For the media session. */
    internal fun trackBufferedMs(): Long {
        val player = exo ?: return 0L
        val track = loadedTrack()
        val window = window(track) ?: return player.bufferedPosition
        return (clipStartMs(player) + player.bufferedPosition - window.startMs).coerceIn(0, window.lengthMs)
    }

    /** Whether [next] plays from the same stream as [now]: songs of one video. */
    private fun sameStream(now: Track?, next: Track?): Boolean {
        if (now == null || next == null) return false
        if (Splits.segmentOf(now) == null && Splits.segmentOf(next) == null) return false
        return Splits.parentId(now) == Splits.parentId(next)
    }

    /** What plays after the current track, if anything. */
    private fun followingTrack(): Track? =
        followingIndex()?.let { order.getOrNull(it) }?.let { queue.getOrNull(it) }

    /**
     * Called every tick while playing: has the current song inside a video
     * reached its end? Within the last 700 ms a timer is set for the exact
     * moment, so the next song's title changes on the beat rather than up to
     * half a second late, and a jump to a song elsewhere is not preceded by a
     * snatch of whatever comes next in the video.
     */
    private fun checkSongEnd() {
        val player = exo ?: return
        val track = loadedTrack() ?: return
        val window = window(track) ?: return
        if (!player.isPlaying || recovering || songEndJob?.isActive == true) return
        val now = streamPositionMs(player)
        if (now < window.startMs - 1_500) return          // not inside this song at all
        var end = window.endMs
        val streamLength = player.duration.takeIf { it > 0 }?.let { it + clipStartMs(player) }
        if (streamLength != null && end >= streamLength - STREAM_END_SLACK_MS) {
            // The video's last song. ExoPlayer's own end of item crosses into
            // a lined-up next track gaplessly; only a repeat or another song
            // of this same video has to be done by hand, just before the end.
            if (repeat != REPEAT_ONE && !sameStream(track, followingTrack())) return
            end = streamLength - 250
        }
        val remaining = end - now
        if (remaining <= 20) {
            songEnded()
        } else if (remaining < 700) {
            songEndJob = scope.launch {
                kotlinx.coroutines.delay(remaining)
                songEndJob = null
                if (loadedTrack()?.id == track.id) checkSongEnd()
            }
        }
    }

    private fun songEnded() {
        songEndJob?.cancel(); songEndJob = null
        android.util.Log.d(TAG, "song ended: ${current?.id} at ${exo?.let { streamPositionMs(it) }} ms")
        if (repeat == REPEAT_ONE) { seekTo(0); return }
        next(user = false)
        // Whatever follows needs its stream fetched first: meanwhile the old
        // item would play on into the video's next song. Silent until it lands.
        if (loading && loadedTrack() == null) exo?.volume = 0f
    }

    /**
     * Move to [track] inside the stream ExoPlayer already holds - another song
     * of the same video. Nothing at all when it follows on from where playback
     * is; a seek when it does not (shuffle, skipping). Returns false when a
     * normal load is needed.
     */
    private fun switchInStream(track: Track, startAtMs: Long): Boolean {
        val player = exo ?: return false
        if (needsLoad || recovering) return false
        val item = player.currentMediaItem ?: return false
        if (item.localConfiguration?.tag === CueTag) return false
        if (Splits.segmentOf(track) == null && !item.mediaId.contains("#t=")) return false
        if (Splits.videoOf(item.mediaId) != Splits.parentId(track)) return false
        if (player.playbackState == Player.STATE_IDLE || player.playbackState == Player.STATE_ENDED) return false
        val clip = clipStartMs(player)
        val target = startOffset(track) + startAtMs
        if (target < clip) return false             // before a lined-up song's clip: needs the whole video
        songEndJob?.cancel(); songEndJob = null
        resolveToken++                              // an older load still resolving is superseded
        loading = false
        dropQueuedNext()
        retagCurrent(track)
        val seek = kotlin.math.abs(streamPositionMs(player) - target) > 1_500
        android.util.Log.d(TAG, "in-stream: ${track.id} at ${streamPositionMs(player)} ms, " +
            if (seek) "seek to $target" else "no seek")
        if (seek) player.seekTo(target - clip)
        player.volume = 1f
        ensureService()
        player.play()
        durationMs = trackDurationMs()
        positionMs = trackPositionMs()
        scope.launch(Dispatchers.IO) { Store.recordPlay(track) }
        prefetchNext()
        return true
    }

    /**
     * Give the item ExoPlayer is playing [track]'s id and metadata, in place.
     * Same URI, so Media3 updates it without interrupting playback; the
     * notification, lock screen and widget follow.
     */
    private fun retagCurrent(track: Track) {
        val player = exo ?: return
        val item = player.currentMediaItem ?: return
        val meta = item.mediaMetadata
        if (item.mediaId == track.id && meta.title?.toString() == track.title &&
            meta.artist?.toString() == track.artist) return
        player.replaceMediaItem(player.currentMediaItemIndex,
            item.buildUpon().setMediaId(track.id).setMediaMetadata(metadata(track)).build())
    }

    /**
     * Cross into the item already lined up in ExoPlayer, when it is the one
     * the cursor moved to - a song's end, or a skip, without fetching
     * anything or leaving a moment of the old stream audible.
     */
    private fun crossToLinedUp(): Boolean {
        val player = exo ?: return false
        val lined = queuedNext ?: return false
        if (lined != cursor || player.mediaItemCount <= player.currentMediaItemIndex + 1) return false
        val track = order.getOrNull(cursor)?.let { queue.getOrNull(it) } ?: return false
        android.util.Log.d(TAG, "crossing into the lined-up ${track.id}")
        queuedNext = null
        resolveToken++
        loading = false
        songEndJob?.cancel(); songEndJob = null
        player.seekTo(player.currentMediaItemIndex + 1, 0)
        if (player.currentMediaItemIndex == 1) player.removeMediaItem(0)
        player.volume = 1f
        ensureService()
        player.play()
        // Timed like a load: sound may need the lined-up stream to buffer first.
        val crossed = android.os.SystemClock.elapsedRealtime()
        loadStartedAt = crossed
        loadResolveMs = 0
        scope.launch {
            // Still playing a moment later and never stopped: no wait at all.
            kotlinx.coroutines.delay(100)
            if (loadStartedAt == crossed && player.isPlaying) {
                android.util.Log.i(TAG, "start: ${track.id} lined up, played on without a stop")
                loadStartedAt = 0L
            }
        }
        scope.launch(Dispatchers.IO) { Store.recordPlay(track) }
        prefetchNext()
        return true
    }

    /**
     * The songs of a video just became known (or were edited): put them in
     * the queue in place of the whole video, like the desktop's
     * `apply_splits`. If that video is playing, it carries on without a break
     * - the same stream keeps playing and the current track becomes whichever
     * song is at the current spot. Returns whether anything changed.
     */
    fun applySplits(videoId: String, entry: Splits.Entry): Boolean {
        if (queue.isEmpty()) return false
        val newQueue = mutableListOf<Track>()
        val mapping = HashMap<Int, List<Int>>()
        val placed = HashMap<String, Int>()
        queue.forEachIndexed { index, item ->
            if (item.id == videoId || Splits.parentId(item) == videoId) {
                // Songs as stretches of the video first; the swap for
                // standalone tracks is done below, around the song playing.
                val replaced = Splits.rewrite(listOf(item), videoId, entry, standalone = false) ?: listOf(item)
                mapping[index] = replaced.map { track ->
                    placed.getOrPut(track.id) { newQueue.add(track); newQueue.size - 1 }
                }
            } else {
                mapping[index] = listOf(newQueue.size)
                newQueue.add(item)
            }
        }

        val old = current
        val wasLoaded = loadedTrack() != null
        // Where playback is in the whole video, so the song there carries on.
        val absolute = old?.takeIf { Splits.parentId(it) == videoId }
            ?.let { startOffset(it) + trackPositionMs() }
        // Songs that exist on their own become those tracks (prefer_standalone),
        // in place, so the mapping above still holds - all but the one playing:
        // that one plays from the mix's stream, and swapping it would cut the
        // music off mid-song. Whatever plays at the current spot after the
        // change counts as playing too.
        val playingIds = buildSet {
            old?.let { add(it.id) }
            if (absolute != null && entry.split) {
                add(Splits.songId(videoId, entry.songs[Splits.songAt(entry, absolute)].start))
            }
        }
        val swapped = Splits.preferStandalone(newQueue, mapOf(videoId to entry), keep = playingIds)
        if (swapped !== newQueue) { newQueue.clear(); newQueue.addAll(swapped) }
        if (newQueue == queue) return false
        val newOrder = mutableListOf<Int>()
        val used = HashSet<Int>()
        var newCursor = -1
        order.forEachIndexed { position, oldIndex ->
            val picks = mapping[oldIndex].orEmpty().filter { it !in used }
            if (position == cursor) {
                newCursor = newOrder.size
                if (absolute != null && picks.size > 1) {
                    val at = picks.indexOfFirst { (Splits.segmentOf(newQueue[it])?.endMs ?: 0L) > absolute }
                    newCursor += if (at < 0) picks.size - 1 else at
                } else if (picks.isEmpty()) {
                    newCursor = maxOf(0, newOrder.size - 1)
                }
            }
            newOrder.addAll(picks)
            used.addAll(picks)
        }
        if (shuffle && newCursor in newOrder.indices) {
            val upcoming = newOrder.subList(newCursor + 1, newOrder.size).shuffled()
            newOrder.subList(newCursor + 1, newOrder.size).clear()
            newOrder.addAll(upcoming)
        }
        // "Split here" leaves playback at the very start of a new song that no
        // list holds yet - the queue had only the song it was cut from, which
        // has now ended. Playback is in the new one, so it joins the queue
        // right after that song and becomes current; the music never stops.
        if (absolute != null && entry.split && newCursor in newOrder.indices) {
            val here = Splits.songsAsTracks(Splits.videoTrack(videoId, entry), entry)[Splits.songAt(entry, absolute)]
            val atCursor = newQueue[newOrder[newCursor]]
            // (Compared by the entry, not the track: a track's end is rounded
            // to whole seconds and can sit just past the cut.)
            if (Splits.segmentOf(atCursor)?.videoId == videoId && atCursor.id != here.id &&
                newQueue.none { it.id == here.id }) {
                newQueue.add(here.copy(thumb = atCursor.thumb ?: here.thumb, album = atCursor.album ?: here.album))
                newOrder.add(newCursor + 1, newQueue.size - 1)
                newCursor += 1
            }
        }
        dropQueuedNext()
        songEndJob?.cancel(); songEndJob = null
        queue = newQueue
        order = newOrder
        cursor = if (newOrder.isEmpty()) -1 else minOf(newCursor, newOrder.size - 1)
        val now = order.getOrNull(cursor)?.let { queue.getOrNull(it) }
        if (absolute != null && now != null && Splits.parentId(now) == videoId) {
            if (wasLoaded) {
                // Playing: same stream, new name. Positions now count from the song.
                current = now
                retagCurrent(now)
            } else {
                // Restored, parked or still resolving: the saved spot was in the old track.
                resumeAtMs = (absolute - startOffset(now)).coerceAtLeast(0)
                positionMs = resumeAtMs
            }
        }
        // Only a device that is playing speaks for the session: songs found
        // for a paused or restored queue must not take it from the desktop.
        val quiet = !isPlaying
        val changedAt = localChangedAt
        saveQueue(handoff = !quiet)
        queueView = order.mapNotNull { queue.getOrNull(it) }
        queueIndex = cursor
        current = order.getOrNull(cursor)?.let { queue.getOrNull(it) }
        notifyWidget()
        durationMs = trackDurationMs()
        positionMs = trackPositionMs()
        savePosition(handoff = !quiet)
        // Nothing was done here that makes this device's session newer.
        if (quiet) localChangedAt = changedAt
        if (needsLoad) cue()
        prefetchNext()
        return true
    }

    /** A queue taken in from disk or another device, brought in line with the songs known here. */
    private fun applyKnownSplits() {
        // Long videos nobody has looked inside yet are looked at now; their
        // songs then arrive through [applySplits] like any others.
        SplitStore.look(queue)
        for (vid in queue.map { Splits.parentId(it) }.distinct()) {
            val entry = SplitStore.entry(vid) ?: continue
            if (entry.status == Splits.DONE || entry.status == Splits.NONE) applySplits(vid, entry)
        }
    }

    /**
     * Read back what was playing before the process died, once.
     *
     * Needs no ExoPlayer, so the widget can call it to show the right track
     * after a reboot without starting a player just to draw itself.
     */
    fun restore(appContext: Context) {
        if (!::context.isInitialized) context = appContext.applicationContext
        if (restored) return
        restored = true
        Session.open(context)
        if (queue.isNotEmpty()) return
        Session.load()?.let { applySnapshot(it) }
        // Whatever this device last did, another may have played since.
        followOtherDevice()
    }

    /** Back to a fresh process, for tests that share this singleton. */
    internal fun resetForTest() {
        restored = false; adoptedRemote = null; localChangedAt = 0L; wantsPlay = false
        retriedCurrent = false; recovering = false; loading = false; errorText = null
        queue = emptyList(); order = mutableListOf(); cursor = -1
        current = null; source = null; notice = null; resumeAtMs = 0
        notificationDismissed = false; inFront = false
        heardMs = 0; heardTrack = null; songRadio = null; songRadioAsked = null
        radioLinedUp = false
    }

    /** Takes on a saved session, paused, with nothing loaded until play. */
    private fun applySnapshot(saved: Session.Snapshot) {
        queue = saved.queue
        order = saved.order.toMutableList()
        cursor = saved.cursor
        shuffle = saved.shuffle
        repeat = saved.repeat
        source = saved.source
        resumeAtMs = saved.positionMs
        positionMs = saved.positionMs
        durationMs = saved.durationMs
        queueView = order.mapNotNull { queue.getOrNull(it) }
        queueIndex = cursor
        current = order.getOrNull(cursor)?.let { queue.getOrNull(it) }
        localChangedAt = saved.savedAt
        applyKnownSplits()
        cue()
    }

    /**
     * Put the current track in front of the system without fetching it.
     *
     * The notification, the lock screen and the media card in the shade all
     * come from the media session, and Media3 hides them as soon as ExoPlayer
     * is empty or idle - which is exactly how a restored track, a parked one
     * and another device's session were left. So the shade kept showing the
     * song this phone last played, or nothing, while the widget showed the
     * desktop's: "Rusty Cage" in the app and on the widget, a stale card in
     * the shade.
     *
     * A silent source the length of the track, carrying its title, artist and
     * artwork, sits paused at the saved spot instead. It costs no network, and
     * play still resolves the real stream first - see [needsLoad].
     */
    @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
    private fun cue() {
        val player = exo ?: return
        val track = current
        val length = durationMs.takeIf { it > 0 } ?: ((track?.duration ?: 0) * 1000L)
        if (track == null || length <= 0 || notificationDismissed) {
            player.stop()
            player.clearMediaItems()
            return
        }
        val silence = SilenceMediaSource(length * 1000).apply {
            updateMediaItem(
                MediaItem.Builder()
                    .setUri(android.net.Uri.EMPTY)
                    .setMediaId(track.id)
                    .setTag(CueTag)
                    .setMediaMetadata(metadata(track))
                    .build()
            )
        }
        // Never meant to be heard; a stand-in that played would also claim
        // the session for this phone and send it to the other devices.
        player.playWhenReady = false
        player.volume = 1f
        player.setMediaSource(silence, resumeAtMs.coerceIn(0, length - 1))
        player.prepare()
    }

    /**
     * Take over another device's session when it is newer than anything done
     * here: pause on the desktop, press play on the phone, and the phone
     * carries on with the same song, spot and shuffled order.
     *
     * Never while this device is playing - that is its own, newer session.
     * Asked before play, skip and back act, when the app comes to the front,
     * and when the widget redraws, so what is shown is what play will do.
     *
     * Returns whether it took anything over.
     */
    fun followOtherDevice(announce: Boolean = false): Boolean {
        if (!::context.isInitialized || isPlaying || loading) return false
        val remote = Handoff.newerThan(localChangedAt) ?: return false
        val stamp = "${remote.deviceId}@${remote.snapshot.savedAt}"
        if (stamp == adoptedRemote) return false
        adoptedRemote = stamp
        dropQueuedNext()
        resolveToken++          // a resolve still in flight belongs to the old queue
        exo?.stop()
        exo?.clearMediaItems()
        applySnapshot(remote.snapshot)
        exo?.repeatMode =
            if (repeat == REPEAT_ONE) Player.REPEAT_MODE_ONE else Player.REPEAT_MODE_OFF
        // Kept locally, but not written back to the handoff file: nothing has
        // happened here yet, and claiming the session would only bounce it.
        saveQueue(handoff = false)
        savePosition(handoff = false)
        notifyWidget()
        if (announce) {
            notice = "Picked up \u201c${current?.title.orEmpty()}\u201d from ${remote.device}"
        }
        return true
    }

    @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
    fun attach(appContext: Context) {
        if (exo != null) return
        context = appContext.applicationContext
        AudioCache.open(context)
        exo = ExoPlayer.Builder(context)
            // Every web stream goes through the disk cache: what was prefetched
            // plays from there, what streams now is kept for next time.
            .setMediaSourceFactory(
                androidx.media3.exoplayer.source.DefaultMediaSourceFactory(AudioCache.dataSourceFactory(context)))
            // Sound as soon as one second is in, not the default two and a
            // half: a tap should be heard. And the whole song buffered ahead
            // (ten minutes, held to ExoPlayer's ~13 MB audio budget), not 50
            // seconds - the song keeps playing through a dropped connection,
            // and lands on disk whole for the next time.
            .setLoadControl(
                androidx.media3.exoplayer.DefaultLoadControl.Builder()
                    .setBufferDurationsMs(120_000, 600_000, 1_000, 2_500)
                    .build())
            // Streaming needs the CPU and the Wi-Fi radio kept awake. Without
            // this the stream simply stops mid-song once the device dozes, and
            // never comes back - the WAKE_LOCK permission was declared in the
            // manifest but nothing was ever using it.
            .setWakeMode(C.WAKE_MODE_NETWORK)
            // Let Media3 handle audio focus: duck for a notification, pause for
            // a call, resume afterwards.
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(C.USAGE_MEDIA)
                    .setContentType(C.AUDIO_CONTENT_TYPE_MUSIC)
                    .build(),
                /* handleAudioFocus = */ true,
            )
            // Pause when headphones are unplugged rather than playing out loud.
            .setHandleAudioBecomingNoisy(true)
            .build().also { player ->
            player.addListener(object : Player.Listener {
                override fun onPlaybackStateChanged(state: Int) {
                    if (state == Player.STATE_ENDED) next(user = false)
                    if (state == Player.STATE_READY) {
                        durationMs = trackDurationMs().coerceAtLeast(0)
                        retriedCurrent = false
                    }
                    // Buffering is shown, so a stalled stream never looks like
                    // it is happily playing.
                    loading = state == Player.STATE_BUFFERING
                }

                override fun onMediaItemTransition(item: MediaItem?, reason: Int) {
                    if (reason != Player.MEDIA_ITEM_TRANSITION_REASON_AUTO) return
                    if (radioLinedUp) {
                        // The looked-up song ended and ExoPlayer has crossed
                        // into the radio's first track by itself.
                        radioLinedUp = false
                        if (startSongRadio()) {
                            if (player.currentMediaItemIndex == 1) player.removeMediaItem(0)
                            current?.let { track ->
                                scope.launch(Dispatchers.IO) { Store.recordPlay(track) }
                            }
                            prefetchNext()
                        }
                        return
                    }
                    val advanced = queuedNext ?: return
                    queuedNext = null
                    cursor = advanced
                    publishQueue()
                    // The finished track is still sitting at index 0.
                    if (player.currentMediaItemIndex == 1) player.removeMediaItem(0)
                    order.getOrNull(cursor)?.let { queue.getOrNull(it) }?.let { track ->
                        scope.launch(Dispatchers.IO) { Store.recordPlay(track) }
                    }
                    prefetchNext()
                }

                override fun onPlayWhenReadyChanged(playWhenReady: Boolean, reason: Int) {
                    // Pauses that do not come through pause(): headphones
                    // unplugged, audio focus lost for good.
                    if (!playWhenReady) wantsPlay = false
                }

                override fun onIsPlayingChanged(playing: Boolean) {
                    isPlaying = playing
                    if (playing && loadStartedAt > 0) {
                        val fromDisk = player.currentMediaItem?.localConfiguration?.uri?.host == "muzika.invalid"
                        android.util.Log.i(TAG, "start: ${current?.id} sound after " +
                            "${android.os.SystemClock.elapsedRealtime() - loadStartedAt} ms " +
                            "(resolve $loadResolveMs ms${if (fromDisk) ", from disk" else ""})")
                        loadStartedAt = 0L
                    }
                    notifyWidget()
                    // Pausing is the moment most likely to be the last one
                    // before the process is reaped, so the exact spot is kept.
                    savePosition()
                }

                override fun onPlayerError(error: PlaybackException) {
                    onStreamError(trackPositionMs())
                }
            })
        }
        restore(context)
        if (repeat == REPEAT_ONE) exo?.repeatMode = Player.REPEAT_MODE_ONE
        // Restored before there was a player - by the widget, after a reboot.
        if (needsLoad) cue()
        tick()
    }

    private fun tick() {
        scope.launch {
            while (true) {
                exo?.takeUnless { needsLoad }?.let { player ->
                    val position = trackPositionMs()
                    positionMs = position
                    trackDurationMs().takeIf { it > 0 }?.let { durationMs = it }
                    watchForStall(position)
                    checkSongEnd()
                    // A song that ended while the next stream was fetched went
                    // quiet; once that stream is in, it is heard again.
                    if (player.volume < 1f && loadedTrack() != null) player.volume = 1f
                    countHeard()
                    // The widget's progress bar has to be pushed to the
                    // launcher; every 500ms would be wasteful, so it moves in
                    // ~3s steps, which is under half a percent of a typical
                    // track. Costs nothing when no widget is placed.
                    if (isPlaying && ++widgetTicks >= 6) {
                        widgetTicks = 0
                        notifyWidget()
                    }
                    // Every ten seconds while playing, so a process killed
                    // mid-song resumes close to where it was.
                    if (isPlaying && ++saveTicks >= 20) {
                        saveTicks = 0
                        // Local only: other devices work out the position
                        // from when the track started, so a write every ten
                        // seconds would only churn the synced folder.
                        savePosition(handoff = false)
                    }
                }
                // Paused here: what the desktop moves on to has to reach the
                // widget and the notification even with the app out of
                // sight, which a check driven by the open app never did.
                if (!isPlaying && !loading && ++followTicks >= FOLLOW_TICKS) {
                    followTicks = 0
                    followOtherDevice(announce = inFront)
                }
                kotlinx.coroutines.delay(500)
            }
        }
    }

    /**
     * A stream can die without ExoPlayer ever reporting an error: the socket
     * goes half-open, the buffer drains, and the player sits there believing it
     * is still playing while the position never moves again. That is what makes
     * it look like the music simply stopped and will not come back.
     *
     * So the position is watched directly, and a track that has not advanced
     * while it should be playing is reloaded from where it stopped.
     */
    private fun watchForStall(position: Long) {
        if (!isPlaying || recovering) {
            stalledSince = 0L
            lastPositionSeen = position
            return
        }
        if (position != lastPositionSeen) {
            lastPositionSeen = position
            stalledSince = 0L
            return
        }
        val now = System.currentTimeMillis()
        if (stalledSince == 0L) {
            stalledSince = now
            return
        }
        if (now - stalledSince >= STALL_TIMEOUT_MS) {
            stalledSince = 0L
            reloadCurrent(position)
        }
    }

    /**
     * Make sure the playback service is running and allowed to go foreground.
     *
     * It used to be started only from MainActivity.onCreate. Resuming the app
     * does not call onCreate, so once Android reaped the service it never came
     * back: audio kept playing from the app process with no foreground service
     * protecting it, and the process was killed sooner or later with no way to
     * recover. Starting it whenever playback begins is what keeps the process
     * alive for as long as there is sound.
     *
     * It is bound, not started as a foreground service. A foreground start
     * gives the service five seconds to call startForeground, and Media3 only
     * does that once sound is under way - so a stream that failed in those
     * five seconds (YouTube answering 403, a dead network) got the app
     * killed for not responding. Seen on Android 8 from the widget: tap play,
     * 403, "Bringing down service while still waiting for start foreground",
     * ANR. Binding is allowed from the background, keeps the session up for
     * as long as the process lives, and leaves going foreground to Media3,
     * which starts itself the moment it does. Staying in the foreground once
     * there is what [queuedNext] is for.
     */
    private fun ensureService() {
        if (!::context.isInitialized || PlaybackService.running || serviceBinding != null) return
        val binding = object : ServiceConnection {
            override fun onServiceConnected(name: ComponentName?, service: IBinder?) {}
            override fun onServiceDisconnected(name: ComponentName?) {}
        }
        val bound = runCatching {
            context.bindService(
                Intent(context, PlaybackService::class.java)
                    .setAction(MediaSessionService.SERVICE_INTERFACE),
                binding, Context.BIND_AUTO_CREATE,
            )
        }.getOrDefault(false)
        if (bound) serviceBinding = binding
    }

    /** Let the service go: the app was swiped away with nothing playing. */
    fun releaseService() {
        val binding = serviceBinding ?: return
        serviceBinding = null
        runCatching { context.unbindService(binding) }
    }

    /**
     * Work out the next track's stream while this one plays, so pressing skip
     * - or simply reaching the end - does not mean waiting a second or two for
     * an extractor.
     */
    private fun prefetchNext() {
        // The next three streams of the play order (a mix counts once), their
        // URLs resolved and their audio fetched to disk in the background -
        // see [Prefetch] and [AudioCache]. Called on every track, queue,
        // shuffle and repeat change; a plan replaces the last one, so fetches
        // for songs no longer coming up stop.
        val targets = Prefetch.plan(queue, order, cursor, repeat == REPEAT_ALL)
        AudioCache.plan(current, targets)
        val follows = followingIndex()?.let { order.getOrNull(it) }?.let { queue.getOrNull(it) }
        if (follows == null && targets.isEmpty()) return
        scope.launch {
            // The very next one first and right here, so it can be lined up
            // in ExoPlayer at once; the rest the prefetcher resolves itself.
            withContext(Dispatchers.IO) {
                follows?.takeIf { AudioCache.offlineUrl(it) == null }?.let { Sources.prefetch(it) }
            }
            lineUpNext()
        }
    }

    /** What is on disk and what is coming up, for checking the prefetch from logcat. */
    fun cacheReport(): String = AudioCache.describe()

    /** The [order] index that should play after the current one, if any. */
    private fun followingIndex(): Int? = when {
        repeat == REPEAT_ONE -> null
        cursor + 1 < order.size -> cursor + 1
        repeat == REPEAT_ALL && order.isNotEmpty() -> 0
        else -> null
    }

    /**
     * Hand the next track to ExoPlayer so it can cross over on its own.
     *
     * Only ever uses a stream we already hold: going to the network here would
     * put the wait back where the gap used to be. If nothing is cached yet the
     * STATE_ENDED fallback in the listener still moves things along.
     */
    private fun lineUpNext() {
        val player = exo ?: return
        if (queuedNext != null || player.mediaItemCount != 1) return
        pendingSongRadio()?.let { tracks ->
            // A radio is waiting for this song to end, so its first track goes
            // where the next search result would have. Without a stream for it
            // yet nothing is lined up at all: the wrong song must not follow.
            val url = Sources.cachedUrl(tracks.first()) ?: AudioCache.offlineUrl(tracks.first()) ?: return
            player.addMediaItem(mediaItem(tracks.first(), url))
            radioLinedUp = true
            return
        }
        val index = followingIndex() ?: return
        val track = order.getOrNull(index)?.let { queue.getOrNull(it) } ?: return
        // The next song of the video already playing plays on from the same
        // stream - see [switchInStream] - and needs no item of its own.
        if (sameStream(current, track)) return
        val url = Sources.cachedUrl(track) ?: AudioCache.offlineUrl(track) ?: return
        player.addMediaItem(mediaItem(track, url, clipped = true))
        queuedNext = index
    }

    /** Forget anything lined up - the queue underneath it has moved. */
    private fun dropQueuedNext() {
        queuedNext = null
        radioLinedUp = false
        exo?.let { player ->
            while (player.mediaItemCount > player.currentMediaItemIndex + 1) {
                player.removeMediaItem(player.mediaItemCount - 1)
            }
        }
    }

    /**
     * One place that builds the media item, so recovery cannot drift from it.
     *
     * A song inside a video is normally its whole video, started at the song
     * by position. [clipped] is for one lined up as the next item: ExoPlayer
     * starts that at 0, so its clip starts at the song (never ends: the song's
     * end is watched for, and the next song of the video plays on from it).
     */
    @androidx.annotation.OptIn(androidx.media3.common.util.UnstableApi::class)
    private fun mediaItem(track: Track, url: String, clipped: Boolean = false): MediaItem =
        MediaItem.Builder()
            .setUri(url)
            .setMediaId(track.id)
            .setMediaMetadata(metadata(track))
            // Kept on disk under the video and format, not the URL, which
            // changes on every resolve: see [AudioCache].
            .setCustomCacheKey(AudioCache.keyFor(track, url))
            .also { builder ->
                val start = startOffset(track)
                if (clipped && start > 0) {
                    builder.setClippingConfiguration(
                        MediaItem.ClippingConfiguration.Builder().setStartPositionMs(start).build())
                }
            }
            .build()

    private fun metadata(track: Track): MediaMetadata = MediaMetadata.Builder()
        .setTitle(track.title)
        .setDisplayTitle(track.title)
        .setArtist(track.artist)
        .setAlbumTitle(track.album)
        .setAlbumArtist(track.artist)
        .setIsBrowsable(false)
        .setIsPlayable(true)
        .setArtworkUri(track.thumb?.let { android.net.Uri.parse(it) })
        .build()

    /**
     * A stream failed. While playing, a dropped connection should not cost you
     * the song: try it once more with a freshly resolved URL, and only move on
     * if that fails too. While paused, do nothing you would hear - see
     * [wantsPlay] - and only [park].
     */
    internal fun onStreamError(atMs: Long) {
        if (!wantsPlay) { park(atMs); return }
        if (!retriedCurrent) {
            retriedCurrent = true
            reloadCurrent(atMs)
            return
        }
        errorText = "Could not play “${current?.title.orEmpty()}”"
        // The songs of one video share its stream: if it cannot be had, none
        // of them can. Skip past all of them at once rather than failing
        // through a 26-song mix one song at a time.
        val failed = current?.takeIf { Splits.segmentOf(it) != null }?.let { Splits.parentId(it) }
        while (failed != null && cursor + 1 < order.size &&
            Splits.parentId(queue[order[cursor + 1]]) == failed
        ) cursor++
        next(user = false)
    }

    /**
     * Drop a dead stream but keep the song and the spot. Same state as a track
     * restored after a restart: shown, paused, with nothing loaded, so play
     * resolves a fresh URL and carries on from exactly here.
     */
    private fun park(atMs: Long) {
        dropQueuedNext()
        resolveToken++          // a resolve still in flight would start playback
        recovering = false
        resumeAtMs = atMs.coerceAtLeast(0)
        positionMs = resumeAtMs
        retriedCurrent = false
        loading = false
        cue()
        // Locally only: nothing happened that another device should hear of.
        savePosition(handoff = false)
        notifyWidget()
    }

    /** Re-resolve the stream and pick up where it stopped. */
    private fun reloadCurrent(resumeAt: Long) {
        val track = order.getOrNull(cursor)?.let { queue.getOrNull(it) } ?: return
        if (recovering) return
        recovering = true
        loading = true
        val token = resolveToken
        scope.launch {
            // A fresh URL - the held one is what just failed - and with no
            // network, the copy on disk if it is whole.
            val url = withContext(Dispatchers.IO) {
                Sources.forget(track)
                Sources.resolve(track) ?: AudioCache.offlineUrl(track)
            }
            if (token != resolveToken) return@launch
            recovering = false
            if (!wantsPlay) {
                // Paused while it was being fetched again.
                park(resumeAt)
                return@launch
            }
            if (url == null) {
                loading = false
                errorText = "Lost the stream for “${track.title}”"
                next(user = false)
                return@launch
            }
            queuedNext = null
            exo?.setMediaItem(mediaItem(track, url), startOffset(track) + resumeAt)
            exo?.volume = 1f
            exo?.prepare()
            exo?.play()
        }
    }

    // ------------------------------------------------------------- song radio

    /** Counts real listening, and gets the radio ready once there is enough. */
    private fun countHeard() {
        val track = current
        if (track?.id != heardTrack) {
            heardTrack = track?.id
            heardMs = 0; songRadio = null; songRadioAsked = null
        }
        if (track == null || !isPlaying) return
        heardMs += 500
        if (songRadioAsked == track.id) return
        if (!SongRadio.isSearchSource(source) || repeat == REPEAT_ONE) return
        // A mix found by searching plays on as a mix: its next song is not
        // replaced by a radio.
        if (sameStream(track, followingTrack())) return
        val duration = durationMs.takeIf { it > 0 } ?: (track.duration * 1000L)
        if (!SongRadio.heardEnough(heardMs, duration)) return
        songRadioAsked = track.id
        // Fetched while the song is still playing, and its first stream too,
        // so ExoPlayer can cross into the radio without ever reaching
        // STATE_ENDED - see [queuedNext] for why that matters.
        scope.launch {
            val tracks = runCatching { SongRadio.build(track) }.getOrDefault(emptyList())
            if (tracks.isEmpty() || current?.id != track.id) return@launch
            songRadio = track.id to tracks
            withContext(Dispatchers.IO) { Sources.prefetch(tracks.first()) }
            if (current?.id != track.id) return@launch
            dropQueuedNext()
            lineUpNext()
        }
    }

    /** The radio waiting for the current song to end, if there is one. */
    private fun pendingSongRadio(): List<Track>? {
        val ready = songRadio ?: return null
        if (ready.first != current?.id || !SongRadio.isSearchSource(source)) return null
        if (repeat == REPEAT_ONE) return null
        return ready.second.takeIf { it.isNotEmpty() }
    }

    /**
     * The looked-up song has ended: the queue becomes that song followed by
     * its radio, standing on the radio's first track. The song stays as the
     * thing just played, so Previous goes back to it; the rest of the search
     * results make way. Loading the track is left to the caller.
     */
    private fun startSongRadio(): Boolean {
        val seed = current ?: return false
        val radio = pendingSongRadio() ?: return false
        songRadio = null
        // Like every other way into the queue: long videos as their songs,
        // unknown ones looked at. The first stays first - it is what
        // ExoPlayer may already have crossed into.
        val tracks = listOf(radio.first()) + SplitStore.expandToPlay(radio.drop(1), null).first
        queue = listOf(seed) + tracks
        order = queue.indices.toMutableList()
        cursor = 1
        queuedNext = null
        source = SongRadio.SOURCE_PREFIX + seed.id
        saveQueue()
        publishQueue()
        notice = "Radio from “${seed.title}”"
        return true
    }

    // ------------------------------------------------------------ queue edits

    fun setQueue(tracks: List<Track>, start: Int? = null, shuffled: Boolean? = null,
                 sourceId: String? = null) {
        // A long video plays as its songs (decision D2), shuffled with
        // everything else; one not looked at yet is looked at first.
        tracks.getOrNull(start ?: -1)?.takeIf { SplitStore.pending(it) }?.let {
            notice = "Finding the songs in \u201c${it.title}\u201d\u2026"
        }
        val (expanded, from) = SplitStore.expandToPlay(tracks, start)
        val kept = expanded.withIndex().filter { it.value.id.isNotEmpty() }
        val playable = kept.map { it.value }
        if (playable.isEmpty()) return
        val start = from?.let { at -> kept.indexOfFirst { it.index >= at }.takeIf { it >= 0 } }
        queue = playable
        source = sourceId
        val useShuffle = shuffled ?: shuffle
        shuffle = useShuffle
        order = playable.indices.toMutableList()
        if (useShuffle) {
            order.shuffle()
            if (start != null && start in playable.indices) {
                order.remove(start); order.add(0, start)
            }
            cursor = 0
        } else {
            cursor = start?.takeIf { it in playable.indices } ?: 0
        }
        saveQueue()
        publishQueue()
        loadCurrent()
    }

    /** Straight after [setQueue]: begin the song that is being loaded at [ms]. */
    fun startAt(ms: Long) = loadCurrent(ms.coerceAtLeast(0))

    fun append(tracks: List<Track>) {
        val playable = SplitStore.expandToPlay(tracks, null).first.filter { it.id.isNotEmpty() }
        if (playable.isEmpty()) return
        val base = queue.size
        queue = queue + playable
        val fresh = (base until base + playable.size).toMutableList()
        if (shuffle) fresh.shuffle()
        order.addAll(fresh)
        saveQueue()
        publishQueue()
        if (cursor < 0) { cursor = 0; loadCurrent() } else prefetchNext()
    }

    fun playNext(track: Track) {
        val songs = SplitStore.expandToPlay(listOf(track), null).first
        val base = queue.size
        queue = queue + songs
        order.addAll((cursor + 1).coerceIn(0, order.size), songs.indices.map { base + it })
        dropQueuedNext()
        saveQueue()
        publishQueue()
        prefetchNext()
    }

    fun jumpTo(position: Int) {
        if (position in order.indices) { cursor = position; loadCurrent() }
    }

    fun removeAt(position: Int) {
        if (position !in order.indices) return
        dropQueuedNext()
        order.removeAt(position)
        if (position < cursor) cursor--
        else if (position == cursor) { cursor--; next() }
        saveQueue()
        publishQueue()
        prefetchNext()
    }

    fun clear() {
        exo?.stop(); exo?.clearMediaItems(); queuedNext = null
        queue = emptyList(); order = mutableListOf(); cursor = -1
        current = null; isPlaying = false; source = null; resumeAtMs = 0
        publishQueue()
        AudioCache.plan(null, emptyList())
        Session.clear()
    }

    private fun publishQueue() {
        queueView = order.mapNotNull { queue.getOrNull(it) }
        queueIndex = cursor
        current = order.getOrNull(cursor)?.let { queue.getOrNull(it) }
        notifyWidget()
        savePosition()
    }

    /** The queue and its order - only when they change, since they can be large. */
    private fun saveQueue(handoff: Boolean = true) {
        if (!::context.isInitialized) return
        localChangedAt = System.currentTimeMillis()
        Session.saveQueue(queue, order.toList(), shuffle, source)
        if (handoff) scheduleHandoff()
    }

    /** Which track and how far into it; cheap, so it is saved often. */
    private fun savePosition(handoff: Boolean = true) {
        if (!::context.isInitialized || queue.isEmpty()) return
        localChangedAt = System.currentTimeMillis()
        Session.savePosition(current, cursor, currentPosition(), durationMs, repeat)
        if (handoff) scheduleHandoff()
    }

    private fun currentPosition(): Long = trackPositionMs().coerceAtLeast(0)

    /**
     * Tell the other devices what is playing, a moment after it settles.
     *
     * Skipped while a stream is still resolving: the player is then still on
     * the previous track, and its position would be written against the new
     * one. Sound starting fires this again with the right numbers.
     */
    private fun scheduleHandoff() {
        handoffJob?.cancel()
        handoffJob = scope.launch {
            kotlinx.coroutines.delay(HANDOFF_SETTLE_MS)
            if (queue.isEmpty() || loading) return@launch
            Handoff.publish(queue, order.toList(), cursor, shuffle, repeat,
                currentPosition(), durationMs, playing = isPlaying)
        }
    }

    /** Keeps the home-screen widget in step with whatever is playing. */
    private fun notifyWidget() {
        if (!::context.isInitialized) return
        runCatching { NowPlayingWidget.refresh(context) }
    }

    // -------------------------------------------------------------- transport

    fun toggle() {
        // Pressed again while a song is still being fetched: that is a pause.
        if (isPlaying || (loading && wantsPlay)) pause() else play()
    }

    /** Un-pause - or, for a track restored from an earlier run, fetch it and pick up where it was. */
    fun play() {
        followOtherDevice(announce = true)
        notificationDismissed = false
        if (needsLoad) { loadCurrent(resumeAtMs); return }
        wantsPlay = true
        ensureService(); exo?.play()
    }
    fun pause() { wantsPlay = false; loadStartedAt = 0L; exo?.pause() }

    /**
     * The paused notification was swiped away, which Media3 delivers as stop.
     *
     * Passed straight to ExoPlayer, that left the track loaded but idle: the
     * app went on showing it, and play then un-paused a player that had
     * nothing prepared - silence. Parking keeps the song and the spot, so
     * play resolves it afresh.
     */
    fun dismiss() {
        wantsPlay = false
        notificationDismissed = true
        if (current != null) park(currentPosition())
        else { exo?.stop(); exo?.clearMediaItems() }
    }

    fun next(user: Boolean = true) {
        if (user && !isPlaying) followOtherDevice(announce = true)
        if (order.isEmpty()) return
        if (repeat == REPEAT_ONE && !user) { seekTo(0); exo?.play(); return }
        // Reached only when the radio's first stream was not ready in time to
        // be lined up; the usual way in is the transition in the listener.
        if (!user && startSongRadio()) { loadCurrent(); return }
        when {
            cursor + 1 < order.size -> { cursor++; loadCurrent() }
            repeat == REPEAT_ALL -> { cursor = 0; loadCurrent() }
            else -> { exo?.pause() }
        }
    }

    fun previous() {
        if (!isPlaying) followOtherDevice(announce = true)
        if (needsLoad && resumeAtMs > 5000) { loadCurrent(); return }
        if (trackPositionMs() > 5000) { seekTo(0); return }
        if (cursor > 0) { cursor--; loadCurrent() } else seekTo(0)
    }

    fun seekTo(ms: Long) {
        // Nothing loaded yet: remember the spot for when play is pressed.
        if (needsLoad) {
            resumeAtMs = ms.coerceAtLeast(0); positionMs = resumeAtMs; savePosition()
            if (cued) exo?.seekTo(resumeAtMs)   // so the notification's bar moves too
            return
        }
        val player = exo ?: return
        val track = loadedTrack()
        val window = window(track)
        if (track == null || window == null) { player.seekTo(ms.coerceAtLeast(0)); return }
        // A song: the same spot in its video, never past the song's own end.
        val target = window.startMs + ms.coerceIn(0, (window.lengthMs - 500).coerceAtLeast(0))
        val clip = clipStartMs(player)
        if (target < clip) { loadCurrent(target - window.startMs); return }   // before a lined-up clip
        songEndJob?.cancel(); songEndJob = null
        player.seekTo(target - clip)
        positionMs = trackPositionMs()
    }

    /** Named to avoid clashing with the JVM setter of the `shuffle` property. */
    fun applyShuffle(enabled: Boolean) {
        if (enabled == shuffle) return
        dropQueuedNext()
        shuffle = enabled
        val currentIndex = order.getOrNull(cursor)
        order = if (enabled) {
            val rest = order.filter { it != currentIndex }.toMutableList()
            rest.shuffle()
            (listOfNotNull(currentIndex) + rest).toMutableList()
        } else {
            order.sorted().toMutableList()
        }
        currentIndex?.let { cursor = order.indexOf(it) }
        saveQueue()
        publishQueue()
        prefetchNext()
    }

    fun cycleRepeat() {
        repeat = (repeat + 1) % 3
        savePosition()
        // Repeat-one is handed to ExoPlayer rather than done by hand: looping
        // through STATE_ENDED would drop the service out of the foreground on
        // every single pass. See [queuedNext].
        exo?.repeatMode =
            if (repeat == REPEAT_ONE) Player.REPEAT_MODE_ONE else Player.REPEAT_MODE_OFF
        if (repeat == REPEAT_ONE) dropQueuedNext() else prefetchNext()
    }

    // --------------------------------------------------------------- loading

    private fun loadCurrent(startAtMs: Long = 0L) {
        val track = order.getOrNull(cursor)?.let { queue.getOrNull(it) } ?: return
        // Every load is meant to be heard - pausing before it arrives says otherwise.
        wantsPlay = true
        notificationDismissed = false
        // Saved as the position while the stream resolves, so dying in that
        // second or two does not lose a restored spot.
        resumeAtMs = startAtMs
        publishQueue()
        // Another song of the video already playing: no fetch, often no seek.
        if (switchInStream(track, startAtMs)) return
        if (startAtMs == 0L && crossToLinedUp()) return
        loading = true
        resolveToken++
        val token = resolveToken
        // Where in its stream it starts: for a song, a spot in the video.
        val streamStart = startOffset(track) + startAtMs
        val started = android.os.SystemClock.elapsedRealtime()
        loadStartedAt = started

        scope.launch {
            // A stream whose audio is all on disk needs no URL at all: no
            // extractor, no network before the first note. Otherwise a URL we
            // hold, or a fresh one.
            val url = withContext(Dispatchers.IO) {
                Sources.cachedUrl(track)?.takeUnless { AudioCache.has(track) }
                    ?: AudioCache.offlineUrl(track)
                    ?: Sources.resolve(track)
            }
            if (token != resolveToken) return@launch
            loadResolveMs = android.os.SystemClock.elapsedRealtime() - started
            loading = false
            // The video's songs may have become known while its stream was
            // fetched (the same page lists the chapters): play the song now
            // standing where the video was.
            val playing = order.getOrNull(cursor)?.let { queue.getOrNull(it) }
                ?.takeIf { Splits.parentId(it) == Splits.parentId(track) } ?: track
            if (!wantsPlay) {
                // Paused while it was being fetched: stay on it, silent.
                park((streamStart - startOffset(playing)).coerceAtLeast(0))
                return@launch
            }
            if (url == null) {
                errorText = "No stream for “${track.title}”"
                next(user = false)
                return@launch
            }
            ensureService()
            queuedNext = null
            android.util.Log.d(TAG, "load: ${playing.id} from $streamStart ms")
            exo?.setMediaItem(mediaItem(playing, url), streamStart)
            exo?.volume = 1f
            exo?.prepare()
            exo?.play()
            withContext(Dispatchers.IO) { Store.recordPlay(playing) }
            prefetchNext()
        }
    }
}
