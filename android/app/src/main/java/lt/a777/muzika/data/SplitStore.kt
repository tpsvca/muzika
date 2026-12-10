package lt.a777.muzika.data

import android.content.Context
import android.util.Log
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.asCoroutineDispatcher
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import lt.a777.muzika.sources.Sources
import lt.a777.muzika.sources.Splits
import java.io.File
import java.util.concurrent.Executors

/**
 * Keeps the record of songs inside long videos, and works through the videos
 * still to be looked at.
 *
 * Every long video the phone meets is looked at, not just ones the user picks
 * (the owner's decision D1): the ones in playlists and favourites when the app
 * starts, every long video a page shows or the queue holds, and every one that
 * plays. The phone reads chapters and the description's tracklist; anything
 * else is asked of the desktop with a `wanted` entry, and its answer arrives
 * through `muzika-splits.json` in the sync folder.
 *
 * Up to [PARALLEL] videos at a time, in the background, so opening a playlist
 * with several mixes splits them all within seconds, yet a playlist of fifty
 * mixes is not fifty page fetches in one burst. A video being played jumps
 * the line.
 *
 * Mirrors the desktop's `split_service.py`. Its state lives on the main
 * thread; files are read and written on one writer thread, in order.
 */
object SplitStore {
    private const val TAG = "SplitStore"
    private const val LOCAL_FILE = "splits.json"

    /** A sync client can touch the file several times as it lands. */
    private const val SETTLE_MS = 700L
    /** Same backstop as [SyncWatcher]: FUSE may swallow inotify events from Syncthing. */
    private const val POLL_MS = 4_000L
    /** Several edits in a row write the shared file once. */
    private const val EXPORT_DELAY_MS = 2_000L
    /**
     * Page reads at once for what is in front of the user - a list opened,
     * the queue, a search, a merge. One at a time with a 1.5 s breath made a
     * playlist of six mixes take half a minute to split; four is what the
     * desktop's merge reads lists with - quick, without looking like a flood.
     */
    private const val PARALLEL = 4
    /** A short breath per slot between two reads, so fifty mixes are never a burst. */
    private const val PAUSE_BETWEEN_MS = 250L
    /**
     * The start-up sweep of every saved long video ([scan]) stays one read at
     * a time with a long breath: a library of a hundred mixes read four at a
     * time is a burst YouTube answers with an HTML error page instead of JSON
     * (seen on the emulator), and that spoils the stream lookups too.
     */
    private const val BACKLOG_PAUSE_MS = 1_500L

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)

    /** Every file write goes through one thread, so an older copy never lands on a newer one. */
    private val writer = Executors.newSingleThreadExecutor { Thread(it, "muzika-splits").apply { isDaemon = true } }
        .asCoroutineDispatcher()

    private var localFile: File? = null

    /** Replaced whole on every change, so other threads can read it without a lock. */
    @Volatile
    private var entries: Map<String, Splits.Entry> = emptyMap()

    /**
     * Bumped whenever a video's songs change, for Compose: pages that show
     * lists key their expansion on it and re-render when songs arrive.
     */
    var version by mutableIntStateOf(0)
        private set

    /** The video being looked at now, or null when idle. */
    var working by mutableStateOf<String?>(null)
        private set

    /**
     * Told when a video's songs change, on the main thread. Set by the app to
     * the player, whose queue follows the songs like the saved lists do.
     */
    var onChanged: ((String, Splits.Entry) -> Unit)? = null

    private val queue = ArrayDeque<Track>()
    /** The start-up sweep's videos: read only when [queue] is empty, one at a time. */
    private val backlog = ArrayDeque<Track>()
    /** Videos whose page is being read right now, at most [PARALLEL]. */
    private val running = HashSet<String>()

    /**
     * Videos queued only for a quiet look (a search showed them): chapters and
     * the description are read, but nothing is asked of the desktop when they
     * hold none - nobody has played or saved them yet.
     */
    private val quiet = HashSet<String>()

    /**
     * Videos read quietly that turned out to have neither chapters nor a
     * tracklist. If one is then played or saved, the desktop is asked
     * straight away, without reading the same page again.
     */
    private val peeked = HashMap<String, Track>()

    /** Waiting for a video's look to finish - see [detectNow]. */
    private val waiters = HashMap<String, MutableList<kotlinx.coroutines.CompletableDeferred<Unit>>>()

    /**
     * Videos this process has looked at already. A `wanted` entry still
     * "needs detection" - the desktop has not answered yet - but reading the
     * same page again here would only find the same nothing.
     */
    private val lookedAt = HashSet<String>()

    private var exportJob: Job? = null
    private var pollJob: Job? = null
    private var resumed = 0

    /** The shared file as we last wrote it and as we last read it: size and timestamp. */
    private var ownStamp: Pair<Long, Long>? = null
    private var seenStamp: Pair<Long, Long>? = null

    // ------------------------------------------------------------------- start

    /** Once per process, from the Application: read what is known and set to work. */
    fun open(context: Context) {
        if (localFile != null) return
        val file = File(context.applicationContext.filesDir, LOCAL_FILE)
        localFile = file
        scope.launch {
            val loaded = withContext(writer) { readFile(file) }
            entries = Splits.merge(loaded, entries).first
            if (entries.isNotEmpty()) version++
            pull()
            applyAll()
            scan()
        }
    }

    /** The app came to the front: look at the shared file now, then every few seconds. */
    fun resume() {
        resumed++
        if (pollJob?.isActive == true || localFile == null) return
        pollJob = scope.launch {
            while (isActive && resumed > 0) {
                check()
                delay(POLL_MS)
            }
        }
    }

    /** Nothing ticks while the app is out of sight. */
    fun pause() {
        resumed = maxOf(0, resumed - 1)
        if (resumed == 0) { pollJob?.cancel(); pollJob = null }
    }

    // ----------------------------------------------------------------- reading

    fun entry(videoId: String): Splits.Entry? = entries[videoId]

    /** Long videos whose songs are known, replaced by those songs. */
    fun expand(tracks: List<Track>): List<Track> = Splits.expand(tracks, entries)

    /** Queue a look at every long video in [tracks] that has not been looked at. */
    fun look(tracks: List<Track>) {
        for (track in tracks) if (Splits.isLong(track)) request(track)
    }

    /**
     * A search just showed these: read the chapters and description of each
     * long video not known yet, in the background, so a tap on one plays its
     * songs at once. Quiet - the desktop is only asked about a video someone
     * actually plays, saves or opens ([request]).
     */
    fun peek(tracks: List<Track>) {
        if (localFile == null) return
        val ids = tracks.filter { Splits.isLong(it) }.mapTo(HashSet()) { it.id }
        scope.launch {
            // The last search's quiet looks not started yet are dropped: a
            // new search means those results are gone from the screen.
            val stale = quiet.filter { it !in ids && it !in running }.toSet()
            queue.removeAll { it.id in stale }
            quiet.removeAll(stale)
            for (track in tracks) if (Splits.isLong(track)) request(track, quietly = true)
        }
    }

    /**
     * Look inside every long video in [tracks] not known yet and wait for it,
     * up to [timeoutMs] - for a merge, which saves the songs, not the videos.
     * The looks run [PARALLEL] at a time; whatever is still unknown at the
     * deadline is saved whole and put in line later by [rewriteSaved].
     */
    suspend fun detectNow(tracks: List<Track>, timeoutMs: Long = 8_000L) {
        if (localFile == null) return
        val waits = withContext(Dispatchers.Main.immediate) {
            tracks.filter { Splits.isLong(it) && wantsLook(it.id) }.distinctBy { it.id }.map { track ->
                val done = kotlinx.coroutines.CompletableDeferred<Unit>()
                waiters.getOrPut(track.id) { mutableListOf() }.add(done)
                request(track, urgent = true)
                done
            }
        }
        if (waits.isEmpty()) return
        kotlinx.coroutines.withTimeoutOrNull(timeoutMs) { waits.forEach { it.await() } }
    }

    private fun finished(vid: String) {
        waiters.remove(vid)?.forEach { it.complete(Unit) }
    }

    /**
     * For playing: long videos replaced by their songs, unknown ones queued for
     * a look - the one [start] points at first. The returned index points at
     * the first song of whatever [start] pointed at.
     */
    fun expandToPlay(tracks: List<Track>, start: Int?): Pair<List<Track>, Int?> {
        val known = entries
        val out = ArrayList<Track>(tracks.size)
        var newStart: Int? = null
        tracks.forEachIndexed { n, track ->
            if (n == start) newStart = out.size
            // The one about to play is looked inside by resolving its stream,
            // which reads the same page (see [offer]); asking here as well
            // would fetch it twice. Only an already cached stream needs a look.
            val resolving = n == start && Sources.cachedUrl(track) == null
            if (Splits.isLong(track) && !resolving) request(track, urgent = n == start)
            out.addAll(Splits.expandSegments(listOf(track), known))
        }
        // Standalone songs over the whole list at once, so one already in it
        // is not added a second time. One for one: [newStart] still holds.
        return Splits.preferStandalone(out, known) to newStart
    }

    /** Whether the phone is still to read this video's page - for "Finding the songs…". */
    fun pending(track: Track): Boolean =
        Splits.isLong(track) && Splits.needsDetection(entries[track.id]) && track.id !in lookedAt

    // ---------------------------------------------------------------- requests

    fun request(track: Track, urgent: Boolean = false, quietly: Boolean = false, sweep: Boolean = false) {
        if (localFile == null || !Splits.isLong(track)) return
        scope.launch {
            val vid = track.id
            if (!quietly) {
                // Read quietly before and nothing found: now it is wanted,
                // so the desktop is asked - without a second page read.
                peeked.remove(vid)?.let { seen ->
                    if (entries[vid] == null) store(vid, Splits.wanted(seen, gen = 0, device = Prefs.deviceName))
                    finished(vid)
                    return@launch
                }
                quiet.remove(vid)
            }
            if (!wantsLook(vid)) {
                if (vid !in running) finished(vid)    // a running look finishes by itself
                return@launch
            }
            if (sweep) {
                if (queue.none { it.id == vid } && backlog.none { it.id == vid }) backlog.addLast(track)
                pump()
                return@launch
            }
            // Wanted in front now: out of the slow sweep, into the quick line.
            backlog.removeAll { it.id == vid }
            val at = queue.indexOfFirst { it.id == vid }
            if (at >= 0) {
                if (urgent) queue.addFirst(queue.removeAt(at))
                return@launch
            }
            if (quietly && vid !in running) quiet.add(vid)
            if (urgent) queue.addFirst(track) else queue.addLast(track)
            pump()
        }
    }

    private fun wantsLook(vid: String): Boolean =
        Splits.needsDetection(entries[vid]) && vid !in lookedAt && vid !in running

    private fun pump() {
        while (running.size < PARALLEL) {
            // The sweep only gets a turn when nothing else is being read.
            val swept = queue.isEmpty() && running.isEmpty()
            val video = queue.removeFirstOrNull()
                ?: (if (swept) backlog.removeFirstOrNull() else null)
                ?: return
            if (!wantsLook(video.id)) { finished(video.id); continue }
            running.add(video.id)
            working = video.id
            Log.d(TAG, "looking inside ${video.id}${if (video.id in quiet) " (quietly)" else ""}, " +
                "${running.size} at once, ${queue.size} waiting")
            scope.launch {
                val facts = withContext(Dispatchers.IO) { Sources.inspect(video.id) }
                running.remove(video.id)
                working = running.firstOrNull()
                // Looked at even when the page could not be read: offline, every
                // list redraw would otherwise ask again. The next start retries.
                lookedAt.add(video.id)
                val quietly = quiet.remove(video.id)
                if (facts != null) consider(video, facts, quietly)
                finished(video.id)
                delay(if (swept) BACKLOG_PAUSE_MS else PAUSE_BETWEEN_MS)
                pump()
            }
            if (swept) return
        }
    }

    /**
     * A page read while resolving a stream: a long video about to play is
     * looked inside for free. Called from any thread.
     */
    fun offer(videoId: String, facts: Splits.Facts) {
        if (localFile == null) return
        scope.launch {
            if (!wantsLook(videoId)) return@launch
            lookedAt.add(videoId)
            queue.removeAll { it.id == videoId }
            // Resolved to be played: no longer just a search result.
            quiet.remove(videoId)
            val video = Track(id = videoId, title = facts.title, artist = Splits.defaultArtist(facts.uploader),
                duration = facts.durationS.toInt(), thumb = facts.thumb)
            consider(video, facts)
            finished(videoId)
        }
    }

    /**
     * Chapters, then the description; failing both, ask the desktop - once.
     * A [quietly] read (a search result) asks nobody; it is remembered in
     * [peeked] so playing it later asks without another read.
     */
    private fun consider(video: Track, facts: Splits.Facts, quietly: Boolean = false) {
        val vid = video.id
        val current = entries[vid]
        if (facts.durationS < Splits.LONG_S || !Splits.needsDetection(current)) return
        val found = Splits.entryFrom(facts, Prefs.deviceName)
        when {
            found != null -> store(vid, found.copy(thumb = video.thumb ?: found.thumb))
            // A request already stands (ours or the desktop's), or the
            // desktop failed and retries by itself: nothing new to say.
            current != null -> Unit
            quietly -> peeked[vid] = video.copy(
                title = video.title.ifEmpty { facts.title },
                artist = video.artist.ifEmpty { Splits.defaultArtist(facts.uploader) },
                duration = facts.durationS.toInt(),
                thumb = video.thumb ?: facts.thumb,
            )
            else -> store(vid, Splits.wanted(
                video.copy(
                    title = video.title.ifEmpty { facts.title },
                    artist = video.artist.ifEmpty { Splits.defaultArtist(facts.uploader) },
                    duration = facts.durationS.toInt(),
                    thumb = video.thumb ?: facts.thumb,
                ), gen = 0, device = Prefs.deviceName))
        }
    }

    /** At start: every long video already saved, queued for a look if it was never looked at. */
    private suspend fun scan() {
        val tracks = withContext(Dispatchers.IO) {
            runCatching { Store.longTracks(Splits.LONG_S) }.getOrDefault(emptyList())
        }
        tracks.forEach { request(it, sweep = true) }
    }

    /** The library took in lists from another device: scan them and bring them in line. */
    fun libraryChanged() {
        if (localFile == null) return
        scope.launch {
            val settled = entries.filterValues { it.status == Splits.DONE || it.status == Splits.NONE }.keys.toList()
            if (settled.isNotEmpty()) rewriteSaved(settled)
            scan()
        }
    }

    // ----------------------------------------------------------------- writing

    /** An edit by the user: rename, join, split here. */
    fun update(videoId: String, entry: Splits.Entry) = store(videoId, entry)

    /** Forget what is known, corrections included, and look again. */
    fun redetect(videoId: String) {
        val current = entries[videoId]
        val fresh = Splits.Entry(
            status = Splits.WANTED, updatedAt = Splits.now(), title = current?.title,
            artist = current?.artist, duration = current?.duration ?: 0, thumb = current?.thumb,
            device = Prefs.deviceName, gen = (current?.gen ?: 0) + 1,
        )
        entries = entries + (videoId to fresh)
        saveLocal()
        scheduleExport()
        version++
        lookedAt.remove(videoId)
        peeked.remove(videoId)
        request(Splits.videoTrack(videoId, fresh), urgent = true)
    }

    private fun store(videoId: String, entry: Splits.Entry) {
        Log.d(TAG, "songs of $videoId: ${entry.status}, ${entry.songs.size} songs (${entry.method})")
        val current = entries[videoId]
        if (current != null && current.edited && !entry.edited) return   // the user's corrections always stand
        val final = entry.copy(device = Prefs.deviceName, gen = maxOf(entry.gen, current?.gen ?: 0))
        entries = entries + (videoId to final)
        saveLocal()
        scheduleExport()
        changed(listOf(videoId))
    }

    /** Songs changed for these videos: the player's queue, the saved lists and the pages follow. */
    private fun changed(videoIds: List<String>) {
        version++
        for (vid in videoIds) entries[vid]?.let { entry -> runCatching { onChanged?.invoke(vid, entry) } }
        rewriteSaved(videoIds)
    }

    /** At start: every video already split, applied to the queue and the saved lists. */
    private fun applyAll() {
        val settled = entries.filterValues { it.status == Splits.DONE || it.status == Splits.NONE }.keys.toList()
        if (settled.isEmpty()) return
        for (vid in settled) entries[vid]?.let { entry -> runCatching { onChanged?.invoke(vid, entry) } }
        rewriteSaved(settled)
    }

    /**
     * Bring playlists and favourites in line with these videos' songs, the
     * desktop's `_rewrite_saved` rule, then send the library out so the
     * desktop sees the same lists.
     */
    private fun rewriteSaved(videoIds: List<String>) {
        val known = entries
        scope.launch {
            val changed = withContext(Dispatchers.IO) {
                runCatching {
                    Store.transaction {
                        var any = false
                        for (vid in videoIds) {
                            val entry = known[vid] ?: continue
                            for (playlistId in Store.playlistsWithVideo(vid)) {
                                val new = Splits.rewrite(Store.playlistTracks(playlistId), vid, entry)
                                if (new != null) { Store.replacePlaylistTracks(playlistId, new); any = true }
                            }
                            val favourites = Store.favouritesWithVideo(vid)
                            if (favourites.isNotEmpty()) {
                                val new = Splits.rewrite(favourites.map { it.first }, vid, entry)
                                if (new != null) {
                                    Store.replaceFavourites(favourites.map { it.first.id }, new,
                                        favourites.maxOf { it.second })
                                    any = true
                                }
                            }
                        }
                        any
                    }
                }.onFailure { Log.w(TAG, "could not update saved lists: ${it.message}") }.getOrDefault(false)
            }
            if (changed) {
                withContext(Dispatchers.IO) { runCatching { Sync.push() } }
                version++
            }
        }
    }

    /**
     * A saved list just took in a long video or a song of one (a favourite,
     * say): put it in line now - its songs, or a song's standalone track -
     * and have an unknown video looked at, so it follows once its songs are in.
     */
    fun followSaved(track: Track) {
        val vid = Splits.parentId(track)
        if (entries[vid] != null) rewriteSaved(listOf(vid))
        if (Splits.isLong(track)) request(track)
    }

    private fun saveLocal() {
        val file = localFile ?: return
        val text = Splits.encode(entries, Prefs.deviceName)
        scope.launch(writer) { writeAtomically(file, text) }
    }

    // ------------------------------------------------------------------- sync

    private fun syncFile(): File? {
        if (Prefs.syncBackend != Prefs.BACKEND_FOLDER) return null
        val folder = File(Prefs.syncFolder)
        return if (folder.isDirectory) File(folder, Splits.FILENAME) else null
    }

    private fun stamp(file: File): Pair<Long, Long>? =
        if (file.isFile) file.lastModified() to file.length() else null

    private fun scheduleExport() {
        exportJob?.cancel()
        exportJob = scope.launch {
            delay(EXPORT_DELAY_MS)
            export()
        }
    }

    /**
     * Write the shared file: ours merged with what is there, so somebody
     * else's newer entries go back out with ours, not under them.
     */
    private suspend fun export() {
        val file = syncFile() ?: return
        val theirs = withContext(writer) { readFile(file) }
        takeIn(theirs)
        val text = Splits.encode(Splits.merge(entries, theirs).first, Prefs.deviceName)
        val written = withContext(writer) {
            writeAtomically(file, text)
            stamp(file)
        }
        ownStamp = written
        seenStamp = written
        Syncthing.scanAsync(file)
    }

    /** Has the shared file moved since we last read or wrote it? */
    private suspend fun check() {
        val file = syncFile() ?: return
        val now = withContext(Dispatchers.IO) { stamp(file) } ?: return
        if (now == seenStamp || now == ownStamp) return
        delay(SETTLE_MS)
        pull()
    }

    /** Take in the other devices' entries. Returns the videos that changed. */
    private suspend fun pull(): List<String> {
        val file = syncFile() ?: return emptyList()
        val (theirs, stamp) = withContext(writer) { readFile(file) to stamp(file) }
        seenStamp = stamp
        return takeIn(theirs)
    }

    private fun takeIn(theirs: Map<String, Splits.Entry>): List<String> {
        val mine = entries
        // The file lacks something only this phone knows (its own finds, say,
        // written over by another device): send it back out.
        if (exportJob?.isActive != true && Splits.merge(theirs, mine).second) scheduleExport()
        val changed = theirs.filter { (vid, entry) ->
            Splits.merge(mine[vid]?.let { mapOf(vid to it) } ?: emptyMap(), mapOf(vid to entry)).second
        }.keys.toList()
        if (changed.isEmpty()) return changed
        Log.d(TAG, "songs changed on another device: $changed")
        entries = Splits.merge(mine, theirs).first
        saveLocal()
        val settled = mutableListOf<String>()
        for (vid in changed) {
            val entry = entries[vid] ?: continue
            if (entry.status == Splits.WANTED) {
                // Asked to look again (a "start over"): chapters may be here.
                lookedAt.remove(vid)
                request(Splits.videoTrack(vid, entry))
            } else {
                settled.add(vid)
            }
        }
        if (settled.isNotEmpty()) changed(settled) else version++
        return changed
    }

    // ------------------------------------------------------------------ files

    private fun readFile(file: File): Map<String, Splits.Entry> =
        if (!file.isFile) emptyMap()
        else runCatching { Splits.decode(file.readText()) }.getOrDefault(emptyMap())

    /**
     * Written beside the target and renamed over it, so a kill mid-write leaves
     * the old file and a sync client never sees half of one. The temporary name
     * is one Syncthing ignores by default.
     */
    private fun writeAtomically(target: File, text: String) {
        try {
            target.parentFile?.mkdirs()
            val temp = File(target.parentFile, ".syncthing.${target.name}.tmp")
            temp.writeText(text)
            if (!temp.renameTo(target)) {
                target.delete()
                temp.renameTo(target)
            }
        } catch (e: Exception) {
            Log.w(TAG, "could not save ${target.name}: ${e.message}")
        }
    }
}
