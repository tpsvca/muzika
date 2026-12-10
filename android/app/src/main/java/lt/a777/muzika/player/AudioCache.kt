package lt.a777.muzika.player

import android.content.Context
import android.net.Uri
import android.os.SystemClock
import android.util.Log
import androidx.annotation.OptIn
import androidx.media3.common.C
import androidx.media3.common.util.UnstableApi
import androidx.media3.database.StandaloneDatabaseProvider
import androidx.media3.datasource.DataSource
import androidx.media3.datasource.DataSpec
import androidx.media3.datasource.DefaultDataSource
import androidx.media3.datasource.DefaultHttpDataSource
import androidx.media3.datasource.TransferListener
import androidx.media3.datasource.cache.Cache
import androidx.media3.datasource.cache.CacheDataSource
import androidx.media3.datasource.cache.CacheEvictor
import androidx.media3.datasource.cache.CacheSpan
import androidx.media3.datasource.cache.CacheWriter
import androidx.media3.datasource.cache.ContentMetadata
import androidx.media3.datasource.cache.SimpleCache
import lt.a777.muzika.data.Track
import lt.a777.muzika.sources.Sources
import lt.a777.muzika.sources.Splits
import java.io.File
import java.util.TreeSet
import java.util.concurrent.Executors

/**
 * Audio on disk, so the next songs play without waiting for the network.
 *
 * Everything ExoPlayer streams goes through a [SimpleCache] (1 GB, least
 * recently used goes first), and the next [Prefetch.AHEAD] streams of the
 * play order are fetched into it in the background while the current song
 * plays. A song that is already here starts from disk - no stream URL needed,
 * no network round trip before the first note - and plays on through a lost
 * connection.
 *
 * A stream is stored under its video id and format (`H05hKwh7sfY#itag=251`),
 * not its URL: YouTube's URLs change on every resolve and expire after a few
 * hours, the audio does not. The songs inside a mix share their video's
 * stream, so they share one copy.
 *
 * Local files are read directly and never copied in here.
 */
@OptIn(UnstableApi::class)
object AudioCache {
    private const val TAG = "AudioCache"

    /** The cap; the least recently played goes first, never what is playing or next. */
    const val MAX_BYTES = 1L shl 30

    /**
     * A stream up to this size is fetched whole - any ordinary song, ~15
     * minutes of YouTube's Opus audio. A mix (an hour is ~60-70 MB) is fetched
     * only around the songs coming up: three mixes ahead in a playlist of
     * mixes would otherwise be 200 MB for three songs.
     */
    const val WHOLE_MAX_BYTES = 16L * 1024 * 1024

    /** The container's header and index sit at the start; a fetch from mid-stream takes these too. */
    private const val HEADER_BYTES = 512L * 1024

    /** Stands in for an expired URL when the whole stream is on disk: never actually fetched. */
    private const val OFFLINE_HOST = "muzika.invalid"

    private var cache: SimpleCache? = null
    private var upstream: DataSource.Factory? = null

    /** Streams that must not be evicted: playing now, or prefetched for next. */
    @Volatile
    private var protectedStreams: Set<String> = emptySet()

    /** One writer thread: the next song first, the one after it second. */
    private val worker = Executors.newSingleThreadExecutor { Thread(it, "muzika-prefetch").apply { isDaemon = true } }

    /** What the worker is to fetch, in order, and the write in progress. */
    @Volatile
    private var wanted: List<Prefetch.Target> = emptyList()
    @Volatile
    private var writing: Pair<String, CacheWriter>? = null
    private var draining = false
    private val lock = Any()

    // ------------------------------------------------------------------ setup

    fun open(context: Context) {
        if (cache != null) return
        val app = context.applicationContext
        cache = SimpleCache(
            File(app.cacheDir, "audio"),
            Evictor(MAX_BYTES) { protectedStreams },
            StandaloneDatabaseProvider(app),
        )
        // Same HTTP stack ExoPlayer used on its own before, so YouTube sees
        // nothing new - except that YouTube's audio is asked for in pieces.
        val http = DefaultHttpDataSource.Factory().setAllowCrossProtocolRedirects(true)
        upstream = DataSource.Factory { Chunked(http.createDataSource()) }
        Log.d(TAG, "opened: ${cache?.cacheSpace?.div(1024 * 1024)} MB on disk, ${cache?.keys?.size} streams")
    }

    /** For ExoPlayer: web streams through the cache, files and the rest straight from where they are. */
    fun dataSourceFactory(context: Context): DataSource.Factory {
        val plain = DefaultDataSource.Factory(context)
        val cached = cache?.let { cache ->
            CacheDataSource.Factory()
                .setCache(cache)
                .setUpstreamDataSourceFactory(DefaultDataSource.Factory(context, upstream!!))
                // A damaged cache file must never cost a song: read it from the web instead.
                .setFlags(CacheDataSource.FLAG_IGNORE_CACHE_ON_ERROR)
        } ?: return plain
        return DataSource.Factory { Switching(cached.createDataSource(), plain.createDataSource()) }
    }

    // ------------------------------------------------------------------- keys

    private val ITAG = Regex("[?&]itag=(\\d+)")
    private val CLEN = Regex("[?&]clen=(\\d+)")
    private val DUR = Regex("[?&]dur=([0-9.]+)")

    /** The stream a track plays from - a mix's songs all share their video's. */
    fun streamOf(track: Track): String = Splits.parentId(track)

    /** Where a stream's audio is kept: the video and its format, never the URL. */
    fun keyFor(track: Track, url: String): String {
        val itag = ITAG.find(url)?.groupValues?.get(1)
        return if (itag != null) "${streamOf(track)}#itag=$itag" else streamOf(track)
    }

    /** Whether all of a stored stream is on disk. */
    private fun complete(cache: Cache, key: String): Boolean {
        val length = ContentMetadata.getContentLength(cache.getContentMetadata(key))
        return length > 0 && cache.isCached(key, 0, length)
    }

    /**
     * A URL that plays [track] from disk alone, when its whole stream is here,
     * else null. Used when no fresh URL is to hand: right after a restart, or
     * once YouTube's has expired. The host does not exist; nothing asks it.
     */
    fun offlineUrl(track: Track): String? {
        val cache = cache ?: return null
        if (track.source == Sources.LOCAL) return null
        val stream = streamOf(track)
        val key = runCatching { cache.keys }.getOrDefault(emptySet<String>())
            .firstOrNull { (it == stream || it.startsWith("$stream#itag=")) && complete(cache, it) }
            ?: return null
        val itag = key.substringAfter("#itag=", "")
        return "https://$OFFLINE_HOST/cached" + if (itag.isNotEmpty()) "?itag=$itag" else ""
    }

    /** Whether the opening of [track]'s stream is on disk - enough to start it without the network. */
    private fun startOnDisk(track: Track): Boolean {
        val cache = cache ?: return false
        val stream = streamOf(track)
        return runCatching { cache.keys }.getOrDefault(emptySet<String>()).any {
            (it == stream || it.startsWith("$stream#itag=")) &&
                (cache.getCachedLength(it, 0, WARM_BYTES) >= WARM_BYTES || complete(cache, it))
        }
    }

    /** Whether [track]'s whole stream is on disk. */
    fun has(track: Track): Boolean = offlineUrl(track) != null

    // -------------------------------------------------------------- prefetch

    /**
     * The streams to have ready, in order: [playing] (kept, not fetched -
     * ExoPlayer streams it into the cache itself) and [targets]. Replaces the
     * last plan: a fetch no longer wanted - the queue moved, shuffle changed -
     * is stopped, and what is already on disk is skipped.
     */
    fun plan(playing: Track?, targets: List<Prefetch.Target>) {
        if (cache == null) return
        protectedStreams = (listOfNotNull(playing?.let(::streamOf)) + targets.map { it.stream }).toSet()
        synchronized(lock) {
            wanted = targets
            writing?.let { (stream, writer) ->
                if (targets.none { it.stream == stream }) {
                    Log.d(TAG, "prefetch: dropping $stream, no longer coming up")
                    writer.cancel()
                }
            }
            if (draining || targets.isEmpty()) return
            draining = true
        }
        worker.execute(::drain)
    }

    /** On the worker thread: fetch what is wanted, first things first, until nothing is left. */
    private fun drain() {
        val done = HashSet<String>()
        while (true) {
            val target = synchronized(lock) {
                wanted.firstOrNull { it.stream !in done }.also { if (it == null) draining = false }
            } ?: run {
                Log.d(TAG, "prefetch: done; coming up ${wanted.map { it.stream }}; on disk: ${describe()}")
                return
            }
            done.add(target.stream)
            runCatching { fetch(target) }.onFailure {
                if (it is java.io.InterruptedIOException || it is InterruptedException) {
                    Log.d(TAG, "prefetch of ${target.stream} stopped")
                } else {
                    Log.w(TAG, "prefetch of ${target.stream} failed: ${it.message}")
                }
            }
        }
    }

    private fun fetch(target: Prefetch.Target) {
        val cache = cache ?: return
        // A stream fully on disk needs neither a URL nor a byte.
        if (offlineUrl(target.track) != null) {
            Log.d(TAG, "prefetch: ${target.stream} already on disk")
            return
        }
        val started = SystemClock.elapsedRealtime()
        try {
            fetchFrom(cache, target, started)
        } catch (e: androidx.media3.datasource.HttpDataSource.InvalidResponseCodeException) {
            if (e.responseCode != 403) throw e
            // Refused: a URL revoked before its time. Once more with a fresh one.
            Log.d(TAG, "prefetch: ${target.stream} refused (403), resolving afresh")
            Sources.forget(target.track)
            fetchFrom(cache, target, started)
        }
    }

    private fun fetchFrom(cache: SimpleCache, target: Prefetch.Target, started: Long) {
        // Resolved here too: a URL that expired since it was resolved is
        // worked out afresh by [Sources.resolve].
        val url = Sources.resolve(target.track) ?: return
        if (synchronized(lock) { wanted.none { it.stream == target.stream } }) return
        val key = keyFor(target.track, url)
        val length = CLEN.find(url)?.groupValues?.get(1)?.toLongOrNull()
        val duration = DUR.find(url)?.groupValues?.get(1)?.toDoubleOrNull()?.times(1000)?.toLong()
        val (position, bytes) = Prefetch.byteRange(target, length, duration, WHOLE_MAX_BYTES)
        val source = CacheDataSource.Factory()
            .setCache(cache)
            .setUpstreamDataSourceFactory(upstream!!)
            .createDataSource()
        // Mid-stream: the header first, or seeking into the stretch would still need the network.
        Log.d(TAG, "prefetch: ${target.stream} bytes $position+${if (bytes > 0) bytes else "rest"} of ${length ?: "?"}")
        if (position > 0) write(source, url, key, 0, HEADER_BYTES, target.stream)
        val wrote = write(source, url, key, position, bytes, target.stream)
        val mb = "%.1f".format(wrote / 1048576.0)
        Log.i(TAG, "prefetch: cached $key ($mb MB${if (bytes > 0) ", part" else ""}) " +
            "in ${SystemClock.elapsedRealtime() - started} ms - ${target.track.title}")
    }

    private fun write(source: CacheDataSource, url: String, key: String, position: Long, length: Long,
                      stream: String): Long {
        val spec = DataSpec.Builder()
            .setUri(Uri.parse(url))
            .setKey(key)
            .setPosition(position)
            .setLength(if (length > 0) length else C.LENGTH_UNSET.toLong())
            .build()
        var written = 0L
        val writer = CacheWriter(source, spec, null) { _, cached, _ -> written = cached }
        synchronized(lock) { writing = stream to writer }
        try {
            writer.cache()
        } finally {
            synchronized(lock) { if (writing?.second === writer) writing = null }
        }
        return written
    }

    // ----------------------------------------------------------- warm starts

    /** The opening of a song: ~20 s of Opus, far more than playback needs to start. */
    private const val WARM_BYTES = 384L * 1024

    private val warmers = Executors.newFixedThreadPool(3) { Thread(it, "muzika-warm").apply { isDaemon = true } }
    private val warming = java.util.Collections.synchronizedList(mutableListOf<CacheWriter>())
    @Volatile
    private var warmGeneration = 0

    /**
     * Resolve the stream of each of [tracks] and put its first seconds on
     * disk, three at once - for the top search results, so a tap on one plays
     * from disk while the rest streams in behind it. Replaces the last call's
     * work: a new search stops what the old one started.
     */
    fun warmStarts(tracks: List<Track>) {
        val generation = ++warmGeneration
        synchronized(warming) { warming.forEach { it.cancel() }; warming.clear() }
        val cache = cache
        for (track in tracks) {
            if (track.source == Sources.LOCAL) continue
            warmers.execute {
                if (generation != warmGeneration) return@execute
                // All of it on disk, or its start and a live URL: nothing to do.
                if (offlineUrl(track) != null || (Sources.cachedUrl(track) != null && startOnDisk(track))) {
                    return@execute
                }
                val started = SystemClock.elapsedRealtime()
                val url = Sources.resolve(track) ?: return@execute
                if (cache == null || generation != warmGeneration) return@execute
                val key = keyFor(track, url)
                if (cache.getCachedLength(key, 0, WARM_BYTES) >= WARM_BYTES || complete(cache, key)) return@execute
                val spec = DataSpec.Builder().setUri(Uri.parse(url)).setKey(key)
                    .setPosition(0).setLength(WARM_BYTES).build()
                val source = CacheDataSource.Factory().setCache(cache)
                    .setUpstreamDataSourceFactory(upstream!!).createDataSource()
                val writer = CacheWriter(source, spec, null, null)
                warming.add(writer)
                runCatching { writer.cache() }
                warming.remove(writer)
                Log.d(TAG, "warm: ${track.id} resolved and its start on disk in " +
                    "${SystemClock.elapsedRealtime() - started} ms - ${track.title}")
            }
        }
    }

    /** What is on disk, for the log: stream key and MB, newest plan first. */
    fun describe(): String {
        val cache = cache ?: return "closed"
        return cache.keys.joinToString(", ") { key ->
            val mb = cache.getCachedBytes(key, 0, Long.MAX_VALUE) / 1048576.0
            "$key %.1f MB%s".format(mb, if (complete(cache, key)) " (whole)" else "")
        }
    }

    // ------------------------------------------------------------- plumbing

    /**
     * Least recently used goes first, like Media3's own evictor - except
     * streams that are playing or coming up, which a long list of fresh
     * fetches must never push out.
     */
    private class Evictor(private val maxBytes: Long, private val keep: () -> Set<String>) : CacheEvictor {
        private val spans = TreeSet<CacheSpan>(compareBy<CacheSpan>({ it.lastTouchTimestamp }, { it.key }, { it.position }))
        private var size = 0L

        override fun requiresCacheSpanTouches() = true
        override fun onCacheInitialized() {}
        override fun onStartFile(cache: Cache, key: String, position: Long, length: Long) {
            if (length != C.LENGTH_UNSET.toLong()) evict(cache, length)
        }
        override fun onSpanAdded(cache: Cache, span: CacheSpan) {
            spans.add(span); size += span.length
            evict(cache, 0)
        }
        override fun onSpanRemoved(cache: Cache, span: CacheSpan) {
            if (spans.remove(span)) size -= span.length
        }
        override fun onSpanTouched(cache: Cache, oldSpan: CacheSpan, newSpan: CacheSpan) {
            onSpanRemoved(cache, oldSpan)
            onSpanAdded(cache, newSpan)
        }

        private fun evict(cache: Cache, required: Long) {
            if (size + required <= maxBytes) return
            val keep = keep()
            val victims = mutableListOf<CacheSpan>()
            var freed = 0L
            for (span in spans) {
                if (size - freed + required <= maxBytes) break
                if (streamOf(span.key) in keep) continue
                victims.add(span); freed += span.length
            }
            victims.forEach { runCatching { cache.removeSpan(it) } }
        }

        private fun streamOf(key: String) = key.substringBefore("#itag=")
    }

    /**
     * YouTube's audio servers answer a request for the whole file, or from a
     * spot to its end, at about twice the speed it plays - ~32 KB/s, measured
     * from this machine with curl: 300 KB in 10 s. The same file asked for in
     * pieces of a few MB comes at full speed (10 MB in 1.6 s), which is how
     * YouTube's own players and NewPipe ask for it. So a read with no end
     * becomes a run of [CHUNK]-sized range requests, one after the other,
     * behind one continuous stream. Without this, a prefetch of a four-minute
     * song took two minutes, and a stalled connection meant a rebuffer.
     */
    private class Chunked(private val http: DataSource) : DataSource {
        private var spec: DataSpec? = null
        private var position = 0L
        /** Where the whole read ends (exclusive), or null while unknown. */
        private var end: Long? = null
        private var chunkLeft = 0L
        private var opened = false

        override fun addTransferListener(transferListener: TransferListener) =
            http.addTransferListener(transferListener)

        override fun open(dataSpec: DataSpec): Long {
            if (dataSpec.uri.host?.endsWith(".googlevideo.com") != true) {
                spec = null
                return http.open(dataSpec)
            }
            spec = dataSpec
            position = dataSpec.position
            end = if (dataSpec.length != C.LENGTH_UNSET.toLong()) dataSpec.position + dataSpec.length else null
            openChunk()
            // The whole file's size, from the first answer's Content-Range.
            val total = http.responseHeaders.entries
                .firstOrNull { it.key.equals("Content-Range", ignoreCase = true) }
                ?.value?.firstOrNull()?.substringAfterLast('/')?.trim()?.toLongOrNull()
            if (end == null && total != null) end = total
            return end?.let { it - dataSpec.position } ?: C.LENGTH_UNSET.toLong()
        }

        private fun openChunk() {
            val base = spec!!
            val left = end?.let { it - position }
            val length = if (left == null) CHUNK else minOf(CHUNK, left)
            chunkLeft = http.open(base.buildUpon().setPosition(position).setLength(length).build())
                .takeIf { it != C.LENGTH_UNSET.toLong() } ?: length
            opened = true
        }

        override fun read(buffer: ByteArray, offset: Int, length: Int): Int {
            if (spec == null) return http.read(buffer, offset, length)
            if (length == 0) return 0
            while (true) {
                if (end != null && position >= end!!) return C.RESULT_END_OF_INPUT
                if (!opened) openChunk()
                val read = http.read(buffer, offset, length)
                if (read != C.RESULT_END_OF_INPUT) {
                    position += read; chunkLeft -= read
                    return read
                }
                http.close(); opened = false
                // A short piece is the end of the file when its size is not known.
                if (end == null && chunkLeft > 0) return C.RESULT_END_OF_INPUT
            }
        }

        override fun getUri(): Uri? = http.uri ?: spec?.uri
        override fun getResponseHeaders(): Map<String, List<String>> = http.responseHeaders
        override fun close() {
            spec = null; opened = false
            http.close()
        }

        companion object {
            /** A piece YouTube still serves at full speed; 10 MB was measured fast too. */
            const val CHUNK = 4L * 1024 * 1024
        }
    }

    /** Web streams through the cache, anything else (local files) straight. */
    private class Switching(private val cached: DataSource, private val plain: DataSource) : DataSource {
        private var active: DataSource? = null

        override fun addTransferListener(transferListener: TransferListener) {
            cached.addTransferListener(transferListener)
            plain.addTransferListener(transferListener)
        }

        override fun open(dataSpec: DataSpec): Long {
            val scheme = dataSpec.uri.scheme
            val source = if (scheme == "http" || scheme == "https") cached else plain
            active = source
            return source.open(dataSpec)
        }

        override fun read(buffer: ByteArray, offset: Int, length: Int): Int = active!!.read(buffer, offset, length)
        override fun getUri(): Uri? = active?.uri
        override fun getResponseHeaders(): Map<String, List<String>> = active?.responseHeaders ?: emptyMap()
        override fun close() {
            try { active?.close() } finally { active = null }
        }
    }
}
