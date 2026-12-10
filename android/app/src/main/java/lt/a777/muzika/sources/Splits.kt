package lt.a777.muzika.sources

import lt.a777.muzika.data.Track
import org.json.JSONArray
import org.json.JSONObject

/**
 * Songs inside long videos: the rules and the shared record of them.
 *
 * A one-hour "full album" or mix on YouTube is many songs in one video. Muzika
 * shows and plays those songs one by one without downloading or cutting
 * anything: a song is a stretch of the original video, played from the same
 * stream.
 *
 * **A song is fully described by its id and its length.** The id is the video
 * id, `#t=` and the second it starts at - `H05hKwh7sfY#t=177` - and its
 * `duration` gives the end. So a song sits in a playlist, the favourites, the
 * history, the queue or the handoff file exactly like any other [Track], with
 * no new fields or columns anywhere. Only the list of songs *inside* a video
 * needs a record of its own: `muzika-splits.json`, beside the library file in
 * the sync folder (docs/sync-format.md).
 *
 * Everything here is pure (no network, no audio) and mirrors the desktop's
 * `muzika/splits.py`; keep the two in step. The desktop also finds songs by
 * silence, album lengths and Shazam - the phone cannot analyse audio, so it
 * only reads chapters and description tracklists and asks the desktop for the
 * rest with a `wanted` entry.
 */
object Splits {
    const val FILENAME = "muzika-splits.json"
    const val FORMAT = "muzika-splits"
    const val VERSION = 1

    /**
     * Videos this long or longer are looked at for songs. Shorter ones are
     * songs, or a song with an intro. Ten minutes, not twenty: real mixes of
     * 17-19 minutes have to be split too.
     */
    const val LONG_S = 10 * 60

    /** A part shorter than this is not a song; "split here" keeps half of it either side. */
    const val MIN_PART_S = 40

    // What found an entry's songs.
    const val CHAPTERS = "chapters"
    const val DESCRIPTION = "description"
    const val ALBUM = "album"
    const val SILENCE = "silence"
    const val EDITED = "edited"

    // Where a song's name came from.
    const val NAMED_CHAPTER = "chapter"
    const val NAMED_ALBUM = "album"
    const val NAMED_SHAZAM = "shazam"
    const val NAMED_USER = "user"

    // Entry states. `wanted` is a request (the phone asking the desktop to look
    // at a video); `none` means looked at and it is one song; `failed` is
    // retried after a day.
    const val DONE = "done"
    const val NONE = "none"
    const val WANTED = "wanted"
    const val FAILED = "failed"
    const val RETRY_FAILED_S = 6 * 3600   // a failure is usually YouTube having a bad moment

    private val ID = Regex("^([A-Za-z0-9_-]{11})#t=(\\d+)$")
    private val VIDEO_ID = Regex("^[A-Za-z0-9_-]{11}$")

    /** One song inside a video: milliseconds into it, in order, each ending where the next starts. */
    data class Song(
        val start: Long,
        val end: Long,
        val title: String,
        val artist: String,
        val namedBy: String? = null,
        val repeatOf: Int? = null,
        val thumb: String? = null,
        /** Fields this version does not know, kept as JSON so they travel back out untouched. */
        val extra: String? = null,
    )

    /** What is known about the songs inside one video. */
    data class Entry(
        val status: String,
        val method: String? = null,
        val title: String? = null,
        val artist: String? = null,
        val duration: Int = 0,
        val thumb: String? = null,
        val updatedAt: Double = 0.0,
        val gen: Int = 0,
        val edited: Boolean = false,
        val device: String? = null,
        val songs: List<Song> = emptyList(),
        val extra: String? = null,
    ) {
        /** Known to hold several songs, so lists show those instead of the video. */
        val split: Boolean get() = status == DONE && songs.size > 1
    }

    /**
     * The same song found on its own on YouTube Music, as the desktop records
     * it per song (`"match"` in the file; docs/sync-format.md). [forKey] is the
     * `title|artist` it was looked up for, so a rename makes it stale.
     */
    data class Match(
        val id: String?,
        val title: String,
        val artist: String,
        val duration: Int,
        val thumb: String?,
        val forKey: String,
    )

    /** Where a song sits in its video: (video id, start ms, end ms). */
    data class Segment(val videoId: String, val startMs: Long, val endMs: Long) {
        val lengthMs: Long get() = endMs - startMs
    }

    /** What the phone reads off a video page to find songs: NewPipe's StreamInfo, boiled down. */
    data class Facts(
        val title: String,
        val uploader: String,
        val durationS: Long,
        val thumb: String?,
        /** Chapters as (start second, title). */
        val chapters: List<Pair<Int, String>>,
        /** The description as plain text. */
        val description: String,
    )

    fun now(): Double = System.currentTimeMillis() / 1000.0

    // ------------------------------------------------------------------- ids

    fun songId(videoId: String, startMs: Long): String = "$videoId#t=${startMs / 1000}"

    /** (video id, start ms, end ms) for a song inside a video, else null. */
    fun segmentOf(track: Track?): Segment? {
        if (track == null) return null
        val match = ID.matchEntire(track.id) ?: return null
        val start = match.groupValues[2].toLongOrNull()?.times(1000) ?: return null
        val length = track.duration * 1000L
        if (length <= 0) return null
        return Segment(match.groupValues[1], start, start + length)
    }

    /** The video a track streams from: its own id, or its parent's. */
    fun parentId(track: Track): String = segmentOf(track)?.videoId ?: track.id

    /**
     * The video an id streams from, from the id alone. For keys - the stream
     * cache, the media item in the player - where a length is not to hand.
     */
    fun videoOf(id: String): String = ID.matchEntire(id)?.groupValues?.get(1) ?: id

    /** A YouTube video long enough to hold several songs. */
    fun isLong(track: Track?): Boolean {
        if (track == null || track.source !in setOf("", Sources.YOUTUBE)) return false
        if (segmentOf(track) != null) return false
        return VIDEO_ID.matches(track.id) && track.duration >= LONG_S
    }

    fun isVideoId(id: String): Boolean = VIDEO_ID.matches(id)

    // --------------------------------------------------------- reading names

    /** Track numbers in front of a title: "1) ", "01. ", "#3 ", and a record's "A1 – ". */
    private val NUMBERING = Regex(
        "^\\s*(?:[A-H]?\\d{1,3}\\s*[).:\\-–—]\\s+|\\d{1,3}[).]\\s*|[#№]\\s*\\d{1,3}\\s*[).:\\-–—]?\\s*)")
    private val DASHES = Regex("^\\s*[-–—|:•·]+\\s*|\\s*[-–—|:•·]+\\s*$")
    private const val STAMP = "(?:\\d{1,2}:)?\\d{1,2}:\\d{2}"
    private val LINE = Regex(
        "^\\s*[\\[(]?($STAMP)[\\])]?(?:\\s*[-–—~]\\s*[\\[(]?($STAMP)[\\])]?)?\\s*(.*)$")
    private val LINE_TRAILING = Regex("^(.*?)\\s*[\\[(]?($STAMP)[\\])]?\\s*$")
    private val TOPIC = Regex("\\s*-\\s*Topic$")

    fun seconds(stamp: String): Int = stamp.split(":").fold(0) { total, part -> total * 60 + part.toInt() }

    /** "1) Shadow on the Run", "01. Shadow…", "– Shadow…" → "Shadow on the Run". */
    fun cleanTitle(raw: String): String {
        var text = raw.trim()
        text = DASHES.replace(text, "")
        text = NUMBERING.replaceFirst(text, "")
        text = DASHES.replace(text, "")
        return text.trim()
    }

    /** "Artist - Song" names its artist; anything else is the uploader's. Returns (title, artist). */
    fun splitArtist(title: String, defaultArtist: String): Pair<String, String> {
        for (separator in listOf(" - ", " – ", " — ")) {
            val at = title.indexOf(separator)
            if (at < 0) continue
            val artist = title.substring(0, at)
            val song = title.substring(at + separator.length)
            if (artist.isNotBlank() && song.isNotBlank()) return song.trim() to artist.trim()
        }
        return title to defaultArtist
    }

    /**
     * A tracklist in a description: one timestamp per line, in order.
     *
     * Handles "00:00 Title", "00:00 - Title", "[00:00] Title", "00:00-02:57
     * Title" and "Title 00:00". Needs at least three lines, starting near zero
     * and rising, or it is not a tracklist but a comment about one moment.
     */
    fun parseTimestamps(text: String): List<Pair<Int, String>> {
        val found = mutableListOf<Pair<Int, String>>()
        for (line in text.lines()) {
            val match = LINE.matchEntire(line)
            if (match != null && match.groupValues[3].isNotBlank()) {
                found.add(seconds(match.groupValues[1]) to match.groupValues[3])
                continue
            }
            val trailing = LINE_TRAILING.matchEntire(line)
            if (trailing != null && trailing.groupValues[1].isNotBlank() && ':' in line) {
                found.add(seconds(trailing.groupValues[2]) to trailing.groupValues[1])
            }
        }
        if (found.size < 3 || found[0].first > 30) return emptyList()
        if (found.zipWithNext().any { (a, b) -> b.first <= a.first }) return emptyList()
        return found.map { (at, title) -> at to cleanTitle(title) }
    }

    fun defaultArtist(uploader: String): String = TOPIC.replace(uploader.trim(), "")

    /**
     * YouTube descriptions come from NewPipe as HTML: line breaks as `<br>`
     * and every timestamp wrapped in a link. The tracklist reader wants the
     * text a person sees.
     */
    fun htmlToText(html: String): String = html
        .replace(Regex("(?i)<br\\s*/?>"), "\n")
        .replace(Regex("(?i)</p>"), "\n")
        .replace(Regex("<[^>]+>"), "")
        .replace("&nbsp;", " ")
        .replace("&lt;", "<").replace("&gt;", ">")
        .replace("&quot;", "\"").replace("&#39;", "'").replace("&#x27;", "'")
        .replace("&amp;", "&")

    // ------------------------------------------------------------ building songs

    /** Python's round(): halves go to the even neighbour. Mirrored so both apps cut at the same ms. */
    private fun round(value: Double): Long = Math.rint(value).toLong()

    /** Chapters or description timestamps → songs. Each runs to the next. */
    fun fromMarks(marks: List<Pair<Double, String>>, durationS: Double, uploader: String): List<Song> {
        val artist = defaultArtist(uploader)
        val sorted = marks.map { (at, title) -> maxOf(0.0, at) to title }
            .sortedWith(compareBy({ it.first }, { it.second }))
        val songs = mutableListOf<Song>()
        sorted.forEachIndexed { n, (at, raw) ->
            val end = if (n + 1 < sorted.size) sorted[n + 1].first else durationS
            if (end - at < 5) return@forEachIndexed
            val (title, who) = splitArtist(cleanTitle(raw).ifEmpty { "Part ${n + 1}" }, artist)
            songs.add(Song(round(at * 1000), round(end * 1000), title, who, NAMED_CHAPTER))
        }
        return if (songs.size >= 2) songs else emptyList()
    }

    fun fromChapters(chapters: List<Pair<Int, String>>, durationS: Double, uploader: String): List<Song> =
        fromMarks(chapters.map { (at, title) -> at.toDouble() to title }, durationS, uploader)

    /**
     * What the phone can find on its own: chapters, then a tracklist in the
     * description. Null when neither gives two songs - then the desktop is
     * asked (a `wanted` entry).
     */
    fun entryFrom(facts: Facts, device: String, now: Double = now()): Entry? {
        val duration = facts.durationS.toDouble()
        var method = CHAPTERS
        var songs = fromChapters(facts.chapters, duration, facts.uploader)
        if (songs.isEmpty()) {
            method = DESCRIPTION
            songs = fromMarks(parseTimestamps(facts.description).map { (at, t) -> at.toDouble() to t },
                duration, facts.uploader)
        }
        if (songs.isEmpty()) return null
        return Entry(
            status = DONE, method = method, title = facts.title,
            artist = defaultArtist(facts.uploader), duration = facts.durationS.toInt(),
            thumb = facts.thumb, updatedAt = now, device = device, songs = songs,
        )
    }

    /** A request for the desktop to look at a video the phone could not split. */
    fun wanted(video: Track, gen: Int, device: String, now: Double = now()): Entry = Entry(
        status = WANTED, title = video.title, artist = video.artist, duration = video.duration,
        thumb = video.thumb, updatedAt = now, gen = gen, device = device,
    )

    // ------------------------------------------------------------ editing songs

    fun rename(entry: Entry, index: Int, title: String, artist: String? = null, now: Double = now()): Entry {
        val songs = entry.songs.toMutableList()
        val song = songs[index]
        songs[index] = song.copy(
            title = title.trim().ifEmpty { song.title },
            artist = if (artist != null && artist.isNotBlank()) artist.trim() else song.artist,
            namedBy = NAMED_USER,
        )
        return edited(entry, songs, now)
    }

    fun joinNext(entry: Entry, index: Int, now: Double = now()): Entry {
        val songs = entry.songs.toMutableList()
        if (index !in 0 until songs.size - 1) return entry
        songs[index] = songs[index].copy(end = songs[index + 1].end)
        songs.removeAt(index + 1)
        return edited(entry, songs, now)
    }

    /** Cut the song playing at [atMs] in two there. Returns [entry] itself when too close to an edge. */
    /** The second half of a cut song: "Title (2)"; cut again, "Title (3)". */
    fun nextPart(title: String): String {
        val m = Regex("""^(.*) \((\d+)\)$""").find(title)
        return if (m != null) "${m.groupValues[1]} (${m.groupValues[2].toInt() + 1})" else "$title (2)"
    }

    fun splitAt(entry: Entry, atMs: Long, now: Double = now()): Entry {
        val songs = entry.songs.toMutableList()
        val margin = MIN_PART_S * 500L
        for ((n, song) in songs.withIndex()) {
            if (song.start + margin < atMs && atMs < song.end - margin) {
                val tail = song.copy(start = atMs, title = nextPart(song.title), namedBy = null, repeatOf = null)
                songs[n] = song.copy(end = atMs)
                songs.add(n + 1, tail)
                return edited(entry, songs, now)
            }
        }
        return entry
    }

    private fun edited(entry: Entry, songs: List<Song>, now: Double): Entry = entry.copy(
        songs = songs, status = if (songs.size > 1) DONE else NONE,
        method = EDITED, edited = true, updatedAt = now,
    )

    // --------------------------------------------------------------- expanding

    /** The songs of one video as ordinary tracks. */
    fun songsAsTracks(video: Track, entry: Entry): List<Track> {
        val mix = entry.title?.ifEmpty { null } ?: video.title
        return entry.songs.map { song ->
            val start = song.start / 1000 * 1000
            val length = maxOf(1L, round((song.end - start) / 1000.0))
            Track(
                id = songId(video.id, start),
                title = song.title,
                artist = song.artist.ifEmpty { video.artist },
                thumb = song.thumb?.ifEmpty { null } ?: entry.thumb?.ifEmpty { null } ?: video.thumb,
                duration = length.toInt(),
                source = Sources.YOUTUBE,
                album = mix.ifEmpty { null },
            )
        }
    }

    /**
     * Every long video whose songs are known, replaced by those songs - and
     * each song that exists on its own on YouTube Music by that standalone
     * track ([preferStandalone]).
     */
    fun expand(tracks: List<Track>, entries: Map<String, Entry>): List<Track> =
        preferStandalone(expandSegments(tracks, entries), entries)

    /** [expand] without the standalone swap: the songs as stretches of their video. */
    fun expandSegments(tracks: List<Track>, entries: Map<String, Entry>): List<Track> {
        val out = ArrayList<Track>(tracks.size)
        for (track in tracks) {
            val entry = if (isLong(track)) entries[track.id] else null
            if (entry != null && entry.split) out.addAll(songsAsTracks(track, entry)) else out.add(track)
        }
        return out
    }

    // ------------------------------------------------------ standalone songs

    /** "Title|Artist" - what a [Match] has to have been looked up for to still count. */
    fun matchKey(song: Song): String = "${song.title}|${song.artist}"

    /** The song's standalone match as recorded, valid or not; null when there is none. */
    fun matchOf(song: Song): Match? {
        val extra = song.extra ?: return null
        val json = runCatching { JSONObject(extra) }.getOrNull()?.optJSONObject("match") ?: return null
        return Match(
            id = json.nullableString("id")?.ifEmpty { null },
            title = json.nullableString("title") ?: "",
            artist = json.nullableString("artist") ?: "",
            duration = json.optDouble("duration", 0.0).let { if (it.isNaN()) 0 else it.toInt() },
            thumb = json.nullableString("thumb")?.ifEmpty { null },
            forKey = json.nullableString("for") ?: "",
        )
    }

    /**
     * The match that may stand in for [song]: one with an id, looked up for
     * the song's current name. A rename makes the old one stale until the
     * desktop looks again; `{"id": null}` means it looked and found nothing.
     */
    fun validMatch(song: Song): Match? =
        matchOf(song)?.takeIf { it.id != null && it.forKey == matchKey(song) }

    /** The ordinary YouTube track a valid match plays as. */
    fun standaloneTrack(song: Song, match: Match, segment: Track? = null): Track = Track(
        id = match.id!!,
        title = match.title.ifEmpty { song.title },
        artist = match.artist.ifEmpty { song.artist },
        duration = if (match.duration > 0) match.duration else segment?.duration ?: 0,
        thumb = match.thumb ?: song.thumb?.ifEmpty { null } ?: segment?.thumb,
        source = Sources.YOUTUBE,
    )

    /** The song a segment track stands for in its video's entry, by its id. */
    fun songFor(track: Track, entry: Entry): Song? {
        val segment = segmentOf(track) ?: return null
        return entry.songs.firstOrNull { songId(segment.videoId, it.start) == track.id }
    }

    /** The standalone track a segment can be replaced by, or null when it has none. */
    fun standaloneFor(track: Track, entries: Map<String, Entry>): Track? {
        val segment = segmentOf(track) ?: return null
        val entry = entries[segment.videoId]?.takeIf { it.split } ?: return null
        val song = songFor(track, entry) ?: return null
        val match = validMatch(song) ?: return null
        return standaloneTrack(song, match, track)
    }

    /**
     * Each song inside a mix that exists on its own replaced by that ordinary
     * track, in place - the desktop's `splits.prefer_standalone`. A proper
     * studio track beats a stretch of somebody's upload: its own cover, the
     * album, the right volume, and a stream that starts at its first second.
     *
     * One for one, so an index into [tracks] still points at the same song.
     * When the standalone id is already in the list (saved on its own, or a
     * second mix holds the same song), the segment is kept instead: a list
     * never holds one track twice. Ids in [keep] stay as they are - the song
     * playing now plays on from its mix.
     */
    fun preferStandalone(tracks: List<Track>, entries: Map<String, Entry>,
                         keep: Set<String> = emptySet()): List<Track> {
        if (entries.isEmpty() || tracks.none { segmentOf(it) != null }) return tracks
        val present = tracks.mapTo(HashSet()) { it.id }
        var changed = false
        val out = tracks.map { track ->
            if (track.id in keep) return@map track
            val alone = standaloneFor(track, entries) ?: return@map track
            if (alone.id in present) return@map track
            present.add(alone.id)
            changed = true
            alone
        }
        return if (changed) out else tracks
    }

    /** Index of the song playing at a position in the whole video. */
    fun songAt(entry: Entry, positionMs: Long): Int {
        entry.songs.forEachIndexed { n, song -> if (positionMs < song.end) return n }
        return maxOf(0, entry.songs.size - 1)
    }

    // ----------------------------------------------------------------- merging

    private data class Rank(val gen: Int, val level: Int, val updatedAt: Double) : Comparable<Rank> {
        override fun compareTo(other: Rank): Int =
            compareValuesBy(this, other, { it.gen }, { it.level }, { it.updatedAt })
    }

    /**
     * A newer generation wins (a "start over" bumps it); within one, edits
     * beat detection, a result beats a request, then newer wins.
     */
    private fun rank(entry: Entry): Rank {
        val level = when {
            entry.edited -> 3
            entry.status == DONE || entry.status == NONE -> 2
            entry.status == FAILED -> 1
            else -> 0
        }
        return Rank(entry.gen, level, entry.updatedAt)
    }

    /** Combine two sets of entries. Returns (merged, whether mine changed). */
    fun merge(mine: Map<String, Entry>, theirs: Map<String, Entry>): Pair<Map<String, Entry>, Boolean> {
        val merged = LinkedHashMap(mine)
        var changed = false
        for ((vid, entry) in theirs) {
            if (!VIDEO_ID.matches(vid)) continue
            val current = merged[vid]
            if (current == null || rank(entry) > rank(current)) {
                merged[vid] = entry
                changed = true
            }
        }
        return merged to changed
    }

    fun needsDetection(entry: Entry?, now: Double = now()): Boolean {
        if (entry == null || entry.status == WANTED) return true
        if (entry.status == FAILED) return now - entry.updatedAt > RETRY_FAILED_S
        return false
    }

    // ----------------------------------------------------------------- storage

    private val ENTRY_KEYS = setOf("status", "method", "title", "artist", "duration", "thumb",
        "updated_at", "gen", "edited", "device", "songs")
    private val SONG_KEYS = setOf("start", "end", "title", "artist", "named_by", "repeat_of", "thumb")

    private fun JSONObject.nullableString(key: String): String? =
        if (!has(key) || isNull(key)) null else optString(key)

    /** Keys this version does not know, as JSON text, or null when there are none. */
    private fun extras(json: JSONObject, known: Set<String>): String? {
        val out = JSONObject()
        for (key in json.keys()) if (key !in known) out.put(key, json.get(key))
        return if (out.length() == 0) null else out.toString()
    }

    private fun putExtras(json: JSONObject, extra: String?) {
        if (extra == null) return
        val more = runCatching { JSONObject(extra) }.getOrNull() ?: return
        for (key in more.keys()) if (!json.has(key)) json.put(key, more.get(key))
    }

    private fun songFrom(json: JSONObject) = Song(
        start = json.optLong("start"),
        end = json.optLong("end"),
        title = json.nullableString("title") ?: "",
        artist = json.nullableString("artist") ?: "",
        namedBy = json.nullableString("named_by"),
        repeatOf = if (json.has("repeat_of") && !json.isNull("repeat_of")) json.optInt("repeat_of") else null,
        thumb = json.nullableString("thumb"),
        extra = extras(json, SONG_KEYS),
    )

    private fun songJson(song: Song): JSONObject = JSONObject()
        .put("start", song.start)
        .put("end", song.end)
        .put("title", song.title)
        .put("artist", song.artist)
        .put("named_by", song.namedBy ?: JSONObject.NULL)
        .also { json ->
            song.repeatOf?.let { json.put("repeat_of", it) }
            song.thumb?.let { json.put("thumb", it) }
            putExtras(json, song.extra)
        }

    fun entryFrom(json: JSONObject): Entry {
        val songsJson = json.optJSONArray("songs") ?: JSONArray()
        val songs = (0 until songsJson.length()).mapNotNull { songsJson.optJSONObject(it)?.let(::songFrom) }
        return Entry(
            status = json.nullableString("status") ?: WANTED,
            method = json.nullableString("method"),
            title = json.nullableString("title"),
            artist = json.nullableString("artist"),
            duration = json.optDouble("duration", 0.0).let { if (it.isNaN()) 0 else it.toInt() },
            thumb = json.nullableString("thumb"),
            updatedAt = json.optDouble("updated_at", 0.0).let { if (it.isNaN()) 0.0 else it },
            gen = json.optInt("gen", 0),
            edited = json.optBoolean("edited", false),
            device = json.nullableString("device"),
            songs = songs,
            extra = extras(json, ENTRY_KEYS),
        )
    }

    fun entryJson(entry: Entry): JSONObject = JSONObject()
        .put("status", entry.status)
        .put("method", entry.method ?: JSONObject.NULL)
        .put("title", entry.title ?: JSONObject.NULL)
        .put("artist", entry.artist ?: JSONObject.NULL)
        .put("duration", entry.duration)
        .put("thumb", entry.thumb ?: JSONObject.NULL)
        .put("updated_at", entry.updatedAt)
        .put("gen", entry.gen)
        .put("edited", entry.edited)
        .put("device", entry.device ?: JSONObject.NULL)
        .put("songs", JSONArray().also { array -> entry.songs.forEach { array.put(songJson(it)) } })
        .also { putExtras(it, entry.extra) }

    fun encode(entries: Map<String, Entry>, device: String, now: Double = now()): String {
        val videos = JSONObject()
        for ((vid, entry) in entries) videos.put(vid, entryJson(entry))
        return JSONObject()
            .put("format", FORMAT)
            .put("version", VERSION)
            .put("updated_at", now)
            .put("device", device)
            .put("videos", videos)
            .toString(1)
    }

    /** The entries in a splits file; nothing at all for anything that is not one. */
    fun decode(text: String): Map<String, Entry> {
        val data = runCatching { JSONObject(text) }.getOrNull() ?: return emptyMap()
        if (data.optString("format") != FORMAT) return emptyMap()
        val videos = data.optJSONObject("videos") ?: return emptyMap()
        val out = LinkedHashMap<String, Entry>()
        for (vid in videos.keys()) {
            val json = videos.optJSONObject(vid) ?: continue
            runCatching { entryFrom(json) }.getOrNull()?.let { out[vid] = it }
        }
        return out
    }

    // ---------------------------------------------------- keeping saved lists right

    /** The whole video as one track, rebuilt from its entry. */
    fun videoTrack(vid: String, entry: Entry): Track = Track(
        id = vid, title = entry.title ?: "", artist = entry.artist ?: "",
        thumb = entry.thumb, duration = entry.duration, source = Sources.YOUTUBE,
    )

    /**
     * A saved list (playlist, favourites) brought in line with a video's songs.
     *
     * - The whole video becomes all of its songs, where it stood ([whole]).
     * - A single song saved from it keeps its place and takes the current
     *   name; if an edit removed its id (a join), it becomes the song now
     *   playing at its start. Two saved songs that end up the same song are
     *   kept once.
     * - Once the video turns out to be one song after all, its songs become
     *   the whole video again.
     *
     * - A song with a valid standalone match becomes that track, unless the
     *   list holds it already ([preferStandalone]); [standalone] false leaves
     *   that to the caller (the player, which must not swap the song playing).
     *
     * Returns null when nothing changes.
     */
    fun rewrite(tracks: List<Track>, vid: String, entry: Entry, whole: Boolean = true,
                standalone: Boolean = true): List<Track>? {
        val ok = entry.split
        val wholeTrack = videoTrack(vid, entry)
        val asTracks = if (ok) songsAsTracks(wholeTrack, entry) else emptyList()
        val byId = asTracks.associateBy { it.id }
        val out = mutableListOf<Track>()
        val seen = HashSet<String>()
        var changed = false

        fun put(track: Track) {
            if (seen.add(track.id)) out.add(track)
        }

        for (track in tracks) {
            val segment = segmentOf(track)
            if (track.id == vid && ok && whole) {
                asTracks.forEach(::put)
                changed = true
            } else if (segment != null && segment.videoId == vid) {
                if (!ok) {
                    if (vid !in seen) put(wholeTrack.copy(title = wholeTrack.title.ifEmpty { track.title }))
                    changed = true
                    continue
                }
                // By its middle, not its start: a start the desktop moved onto
                // the real gap a few seconds later must not turn it into the
                // song before.
                val new = byId[track.id] ?: asTracks[songAt(entry, (segment.startMs + segment.endMs) / 2)]
                val fresh = track.copy(id = new.id, title = new.title, artist = new.artist, duration = new.duration)
                if (fresh != track) changed = true
                if (fresh.id in seen) changed = true
                put(fresh)
            } else {
                out.add(track)
            }
        }
        // A song that exists on its own goes in as that track (same place).
        val final = if (standalone && ok) preferStandalone(out, mapOf(vid to entry)) else out
        if (final !== out) changed = true
        return if (changed) final else null
    }
}
