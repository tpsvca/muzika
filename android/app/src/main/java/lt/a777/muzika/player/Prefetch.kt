package lt.a777.muzika.player

import lt.a777.muzika.data.Track
import lt.a777.muzika.sources.Sources
import lt.a777.muzika.sources.Splits

/**
 * Which streams to have on disk before they are needed: the rule, kept pure
 * so it can be tested without a player.
 *
 * The owner's rule is "at least three songs buffered ahead, so playlists
 * never stop to load". A song is counted by the stream it plays from: the
 * songs inside one mix share their video's stream, so a mix counts once and
 * the look goes on until three different streams are covered. The stream
 * playing now is ExoPlayer's own business (it buffers it whole; see
 * [MuzikaPlayer.attach]) and is not counted.
 */
object Prefetch {
    /** Streams kept ready ahead of the one playing. */
    const val AHEAD = 3

    /** The most of one stream fetched ahead: ~1.5 hours of YouTube's Opus audio. */
    const val WHOLE_LIMIT = 100L * 1024 * 1024

    /**
     * One stream to fetch: [track] is the first upcoming track that plays from
     * it (what gets resolved), [stream] its key ([Splits.parentId]). For the
     * songs of a mix, [fromMs]..[untilMs] is the stretch of the video they
     * span, so a very long mix need not be fetched whole; null [untilMs]
     * means the whole stream.
     */
    data class Target(val track: Track, val stream: String, val fromMs: Long = 0L, val untilMs: Long? = null)

    /**
     * The next [count] distinct streams in play order after [cursor] -
     * respecting shuffle, since [order] is the order actually played - and
     * round to the start with [repeatAll]. Local files need no fetching.
     */
    fun plan(queue: List<Track>, order: List<Int>, cursor: Int, repeatAll: Boolean,
             count: Int = AHEAD): List<Target> {
        if (order.isEmpty() || count <= 0) return emptyList()
        val playing = order.getOrNull(cursor)?.let { queue.getOrNull(it) }
        val playingStream = playing?.let { Splits.parentId(it) }
        val steps = if (repeatAll) order.size - 1 else order.size - 1 - cursor
        val out = LinkedHashMap<String, Target>()
        var songs = 0
        for (step in 1..steps.coerceAtLeast(0)) {
            val position = if (repeatAll) (cursor + step).mod(order.size) else cursor + step
            val track = order.getOrNull(position)?.let { queue.getOrNull(it) } ?: continue
            if (track.source == Sources.LOCAL || track.id.isEmpty()) continue
            val stream = Splits.parentId(track)
            if (stream == playingStream) continue
            songs++
            val segment = Splits.segmentOf(track)
            val known = out[stream]
            if (known == null) {
                if (out.size >= count) break
                out[stream] = Target(track, stream, segment?.startMs ?: 0L, segment?.endMs)
            } else if (known.untilMs != null && songs <= count) {
                // Another of the next [count] songs is in the same mix: widen
                // the stretch to cover it, or the whole stream once a
                // whole-video track wants it. Songs of the mix further on are
                // not needed yet - a 22-song mix is not fetched for its first.
                out[stream] = if (segment == null) known.copy(fromMs = 0L, untilMs = null)
                else known.copy(fromMs = minOf(known.fromMs, segment.startMs),
                    untilMs = maxOf(known.untilMs, segment.endMs))
            }
        }
        return out.values.toList()
    }

    /**
     * How many bytes of a stream to fetch: (position, length), length -1 for
     * "to the end". Whole when it is small enough ([wholeMax]) or the target
     * wants it whole; otherwise the stretch the songs span, estimated from
     * the stream's average bytes per second, with a margin either side - and
     * always from 0 when it starts near the beginning, since the container's
     * header and index sit there.
     */
    fun byteRange(target: Target, contentLength: Long?, durationMs: Long?, wholeMax: Long): Pair<Long, Long> {
        val until = target.untilMs
        // A long video played whole: whole up to [WHOLE_LIMIT], else its first
        // [WHOLE_LIMIT] - hours of it would push everything else off the disk.
        if (until == null && contentLength != null && contentLength > WHOLE_LIMIT) return 0L to WHOLE_LIMIT
        if (contentLength == null || contentLength <= wholeMax || until == null ||
            durationMs == null || durationMs <= 0) return 0L to -1L
        val perMs = contentLength.toDouble() / durationMs
        // A minute either side, and more deep into a long mix: the bitrate is
        // not quite even, so the estimate drifts the further in it is.
        val margin = 60_000L + target.fromMs * 3 / 100
        val from = ((target.fromMs - margin).coerceAtLeast(0) * perMs).toLong()
        val to = (((until + margin) * perMs).toLong()).coerceAtMost(contentLength)
        val start = if (from < 2L * 1024 * 1024) 0L else from
        return start to (to - start).coerceAtLeast(0)
    }
}
