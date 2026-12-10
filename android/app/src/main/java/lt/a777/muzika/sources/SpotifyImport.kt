package lt.a777.muzika.sources

import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import lt.a777.muzika.data.Track
import okhttp3.OkHttpClient
import okhttp3.Request
import org.json.JSONObject
import java.io.IOException
import java.text.Normalizer
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/**
 * Importing a Spotify playlist: a shared link, or an Exportify CSV.
 *
 * Spotify's own API is not used. Since February 2026 an app needs an owner
 * with Premium and sees only its owner's playlists, and its policy forbids
 * mixing Spotify content with another service's streams. What is used instead:
 *
 * - **The link Spotify's Share button sends.** Its embed page is public and
 *   lists the first 100 songs - title, artist, length. That is a hard cap on
 *   Spotify's side; a longer playlist says so and asks for the CSV. Nothing
 *   else on that page (no token) is read or used.
 * - **An Exportify CSV** (exportify.net), for the whole playlist.
 *
 * Each song is then found on YouTube Music. The artist has to match, and the
 * length decides which recording: within 25 s of Spotify's is the studio take,
 * within a minute is kept but marked loose, anything else is left out rather
 * than filled with a near-miss.
 *
 * The rules are the desktop's (`muzika/importer.py`); keep the two in step.
 */
object SpotifyImport {
    const val UA = "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
    const val EMBED_CAP = 100
    const val EXACT_S = 25
    const val LOOSE_S = 60

    enum class Quality { EXACT, LOOSE, MISSING, DUPLICATE }

    /** One song as Spotify (or the CSV) lists it. [duration] is in seconds. */
    data class Row(val title: String, val artist: String, val duration: Int)

    data class Source(val name: String, val rows: List<Row>, val capped: Boolean)

    /** A search result: the playable track and the artist text to judge it by. */
    data class Hit(val track: Track, val artists: String = track.artist) {
        val title: String get() = track.title
        val duration: Int get() = track.duration
    }

    /** One row looked up. [failed] marks a lookup the network broke, not a miss. */
    data class Result(val row: Row, val track: Track?, val quality: Quality,
                      val failed: Boolean = false)

    /** Searching YouTube Music, behind an interface so the rules can be tested. */
    fun interface Searcher {
        /** [filter] is "songs" or "videos". */
        fun search(query: String, filter: String, limit: Int): List<Hit>
    }

    private val LINK = Regex(
        "(?:open\\.spotify\\.com/(?:intl-[a-z]{2}/)?|spotify:)(playlist|album)[/:]([A-Za-z0-9]{22})")
    private val ANY_SPOTIFY = Regex("open\\.spotify\\.com/|spotify:")
    private val NEXT = Regex(
        "<script id=\"__NEXT_DATA__\" type=\"application/json\">(.*?)</script>",
        RegexOption.DOT_MATCHES_ALL)
    private val VERSION_NOISE = Regex(
        "\\s*(?:-\\s*(?:\\d{4}\\s+)?(?:remaster(?:ed)?|mono|stereo|single|radio|album|original)" +
            "(?:\\s+(?:version|edit|mix))?(?:\\s+\\d{4})?.*$" +
            "|\\((?:\\d{4}\\s+)?remaster(?:ed)?(?:\\s+\\d{4})?\\)" +
            "|\\[(?:\\d{4}\\s+)?remaster(?:ed)?(?:\\s+\\d{4})?\\])",
        RegexOption.IGNORE_CASE)
    private val AMPERSAND = Regex("\\s*&\\s*")
    private val LEADING_BRACKETS = Regex("^\\s*[(\\[]([^)\\]]*)[)\\]]\\s*")
    // radio.song_key, as SongRadio.kt has it.
    private val BRACKETS = Regex("[(\\[][^)\\]]*[)\\]]")
    private val SUFFIX = Regex(
        "\\s+-\\s+(live|remaster(ed)?|edit|radio edit|bonus track|mono|stereo|acoustic|" +
            "single version|album version|demo)\\b.*$", RegexOption.IGNORE_CASE)
    private val MARKS = Regex("\\p{M}+")
    private val NOT_PLAIN = Regex("[^a-z0-9]+")

    // ------------------------------------------------------------ reading

    /** ("playlist" | "album", id) from anything Spotify's Share sheet produces. */
    fun parseLink(text: String?): Pair<String, String>? =
        LINK.find(text ?: "")?.let { it.groupValues[1] to it.groupValues[2] }

    /** Whether the text points at Spotify at all - a song or artist, say. */
    fun mentionsSpotify(text: String?): Boolean = ANY_SPOTIFY.containsMatchIn(text ?: "")

    private val http: OkHttpClient by lazy {
        NpeDownloader.client.newBuilder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(20, TimeUnit.SECONDS)
            .callTimeout(30, TimeUnit.SECONDS)
            .build()
    }

    /** The entity on Spotify's public embed page (playlist or album). Blocking. */
    fun spotifyEmbed(kind: String, id: String): JSONObject {
        val request = Request.Builder()
            .url("https://open.spotify.com/embed/$kind/$id")
            .header("User-Agent", UA)
            .header("Accept-Language", "en-US,en;q=0.9")
            .build()
        val html = http.newCall(request).execute().use { response ->
            if (!response.isSuccessful) {
                throw IOException(
                    if (response.code == 404) "Spotify has no public $kind with that link"
                    else "Spotify answered ${response.code}")
            }
            response.body?.string() ?: ""
        }
        return entityOf(html)
    }

    /** The `entity` inside the embed page's `__NEXT_DATA__`. */
    fun entityOf(html: String): JSONObject {
        val json = NEXT.find(html)?.groupValues?.get(1)
            ?: throw IOException("Spotify's page has changed and could not be read")
        return try {
            JSONObject(json).getJSONObject("props").getJSONObject("pageProps")
                .getJSONObject("state").getJSONObject("data").getJSONObject("entity")
        } catch (e: org.json.JSONException) {
            throw IOException("Spotify's page has changed and could not be read")
        }
    }

    /** Python's round(): halves go to the even neighbour. */
    private fun pyRound(value: Double): Int = Math.rint(value).toInt()

    /** Spotify's artist list as "A, B": the embed page separates names with a
     *  comma and a no-break space, Exportify with a bare comma. */
    fun artists(text: String): String =
        text.replace('\u00a0', ' ').replace(Regex("""\s*,\s*"""), ", ").trim(' ', ',')

    fun fromEntity(entity: JSONObject): Source {
        val list = entity.optJSONArray("trackList")
        val rows = buildList {
            if (list != null) for (n in 0 until list.length()) {
                val t = list.optJSONObject(n) ?: continue
                val title = t.optString("title", "")
                if (title.isEmpty()) continue
                add(Row(title, artists(t.optString("subtitle", "")),
                    pyRound(t.optDouble("duration", 0.0).let { if (it.isNaN()) 0.0 else it } / 1000)))
            }
        }
        val name = entity.optString("name", "").ifEmpty { entity.optString("title", "") }
            .ifEmpty { "Spotify playlist" }
        return Source(name, rows, entity.optString("type") == "playlist" && rows.size >= EMBED_CAP)
    }

    /** Blocking: reads the playlist or album a shared link points at. */
    fun fromLink(text: String): Source {
        val (kind, id) = parseLink(text)
            ?: throw IllegalArgumentException("That is not a Spotify playlist or album link")
        return fromEntity(spotifyEmbed(kind, id))
    }

    /** RFC 4180-ish: quoted fields, doubled quotes, commas and newlines inside quotes. */
    fun csvRecords(text: String): List<List<String>> {
        val records = mutableListOf<List<String>>()
        var record = mutableListOf<String>()
        val field = StringBuilder()
        var quoted = false
        var i = 0
        var any = false
        while (i < text.length) {
            val c = text[i]
            if (quoted) {
                if (c == '"') {
                    if (i + 1 < text.length && text[i + 1] == '"') { field.append('"'); i++ }
                    else quoted = false
                } else field.append(c)
            } else when (c) {
                '"' -> { quoted = true; any = true }
                ',' -> { record.add(field.toString()); field.clear(); any = true }
                '\r' -> Unit
                '\n' -> {
                    record.add(field.toString()); field.clear()
                    records.add(record); record = mutableListOf(); any = false
                }
                else -> { field.append(c); any = true }
            }
            i++
        }
        if (any || field.isNotEmpty() || record.isNotEmpty()) {
            record.add(field.toString()); records.add(record)
        }
        return records
    }

    private fun column(header: List<String>, vararg names: String): Int? {
        val lowered = header.map { it.trim().lowercase() }
        for (name in names) {
            val at = lowered.indexOf(name)
            if (at >= 0) return at
        }
        return null
    }

    /** An Exportify (or similar) CSV: track name, artist name(s), duration. */
    fun fromCsv(text: String, name: String = "Spotify playlist"): Source {
        val records = csvRecords(text.trimStart('﻿'))
        val header = records.firstOrNull() ?: emptyList()
        val titleAt = column(header, "track name", "track_name", "title", "name")
        val artistAt = column(header, "artist name(s)", "artist name", "artist names", "artists", "artist")
        val msAt = column(header, "duration (ms)", "track duration (ms)", "duration_ms")
        val sAt = column(header, "duration", "length")
        if (titleAt == null || artistAt == null) {
            throw IllegalArgumentException("The CSV has no track name and artist columns")
        }
        val rows = records.drop(1).mapNotNull { record ->
            if (record.size <= maxOf(titleAt, artistAt) || record[titleAt].isBlank()) {
                return@mapNotNull null
            }
            val seconds = try {
                val ms = msAt?.let { record.getOrNull(it) }?.trim().orEmpty()
                val s = sAt?.let { record.getOrNull(it) }?.trim().orEmpty()
                when {
                    msAt != null && ms.isNotEmpty() -> pyRound(ms.toDouble() / 1000)
                    sAt != null && s.isNotEmpty() ->
                        if (":" in s) s.split(":").reversed()
                            .withIndex().sumOf { (k, p) -> p.trim().toInt() * pow60(k) }
                        else pyRound(s.toDouble())
                    else -> 0
                }
            } catch (e: NumberFormatException) {
                0
            }
            // Exportify joins several artists with commas inside the one field.
            val artist = record[artistAt].split(";")[0].trim()
            Row(record[titleAt].trim(), artists(artist), seconds)
        }
        return Source(name, rows, false)
    }

    private fun pow60(k: Int): Int { var v = 1; repeat(k) { v *= 60 }; return v }

    // ----------------------------------------------------------- matching

    private fun plain(text: String): String =
        NOT_PLAIN.replace(
            MARKS.replace(Normalizer.normalize(text, Normalizer.Form.NFKD), "").lowercase(), "")

    fun primaryArtist(name: String): String = Track(id = "", title = "", artist = name).primaryArtist

    /** "Hungry Like the Wolf - 2009 Remaster" → "Hungry Like the Wolf". */
    fun plainTitle(title: String): String =
        VERSION_NOISE.replace(title, "").trim().ifEmpty { title.trim() }

    /** Same song whatever the spelling: "&" is "and", brackets and versions go. */
    fun songKey(title: String, artist: String): Pair<String, String> {
        var t = AMPERSAND.replace(plainTitle(title), " and ")
        // A title that opens with brackets keeps their words: "(I'm Your)
        // Hoochie Coochie Man" is "I'm Your Hoochie Coochie Man".
        t = LEADING_BRACKETS.replace(t, "$1 ")
        val stripped = SUFFIX.replace(BRACKETS.replace(t, " "), "")
        return plain(stripped).ifEmpty { plain(t) } to plain(primaryArtist(artist))
    }

    private fun titlesAgree(wanted: String, found: String): Boolean {
        val a = songKey(wanted, "").first
        val b = songKey(found, "").first
        return a.isNotEmpty() && b.isNotEmpty() && (a == b || a in b || b in a)
    }

    private fun artistAgrees(wanted: String, found: String): Boolean {
        val a = plain(primaryArtist(wanted))
        val b = plain(found)
        return a.isNotEmpty() && b.isNotEmpty() && (a in b || b in a)
    }

    /** How well one search result fits one row: (EXACT | LOOSE, seconds off). */
    fun judge(row: Row, hit: Hit): Pair<Quality, Int>? {
        if (!artistAgrees(row.artist, hit.artists)) return null
        if (!titlesAgree(row.title, hit.title)) return null
        if (row.duration <= 0 || hit.duration <= 0) return Quality.LOOSE to 999
        val off = kotlin.math.abs(hit.duration - row.duration)
        return when {
            off <= EXACT_S -> Quality.EXACT to off
            off <= LOOSE_S -> Quality.LOOSE to off
            else -> null
        }
    }

    /** The closest studio-length match; the first result is not trusted for being first. */
    fun best(row: Row, hits: List<Hit>): Pair<Hit?, Quality> {
        val scored = hits.mapIndexedNotNull { n, hit ->
            judge(row, hit)?.let { (quality, off) -> Triple(quality, off, n) to hit }
        }
        val top = scored.minWithOrNull(
            compareBy<Pair<Triple<Quality, Int, Int>, Hit>>(
                { if (it.first.first == Quality.EXACT) 0 else 1 },
                { it.first.second }, { it.first.third })
        ) ?: return null to Quality.MISSING
        return top.second to top.first.first
    }

    fun matchRow(searcher: Searcher, row: Row): Pair<Hit?, Quality> {
        val query = "${primaryArtist(row.artist)} ${plainTitle(row.title)}".trim()
        var (found, quality) = best(row, searcher.search(query, "songs", 10))
        if (found == null || quality == Quality.LOOSE) {
            // A song YouTube Music lists only as a video (live sessions, small bands).
            val (other, otherQuality) = best(row, searcher.search(query, "videos", 6))
            if (other != null && (found == null || otherQuality == Quality.EXACT)) {
                found = other; quality = otherQuality
            }
        }
        return found to quality
    }

    /**
     * Every row looked up, [parallel] at a time. Rows that repeat a song already
     * seen earlier in the list are marked and not looked up again. [progress]
     * is told (done, total) after each row; cancelling the caller stops it.
     */
    suspend fun matchAll(
        searcher: Searcher,
        rows: List<Row>,
        parallel: Int = 1,
        progress: (Int, Int) -> Unit = { _, _ -> },
    ): List<Result> = coroutineScope {
        val seen = HashSet<Pair<String, String>>()
        val repeat = rows.map { !seen.add(songKey(it.title, it.artist)) }
        val gate = Semaphore(parallel.coerceAtLeast(1))
        val done = AtomicInteger(0)
        rows.mapIndexed { n, row ->
            async(Dispatchers.IO) {
                val result = if (repeat[n]) {
                    Result(row, null, Quality.DUPLICATE)
                } else gate.withPermit {
                    try {
                        val (hit, quality) = matchRow(searcher, row)
                        Result(row, hit?.track, quality)
                    } catch (e: CancellationException) {
                        throw e
                    } catch (e: Exception) {
                        // One failed lookup, not the import.
                        Result(row, null, Quality.MISSING, failed = true)
                    }
                }
                progress(done.incrementAndGet(), rows.size)
                result
            }
        }.awaitAll()
    }

    /** What gets saved: found songs (and loose ones if wanted), each once. */
    fun tracksOf(results: List<Result>, includeLoose: Boolean = true): List<Track> {
        val keep = if (includeLoose) setOf(Quality.EXACT, Quality.LOOSE) else setOf(Quality.EXACT)
        val ids = HashSet<String>()
        return results.mapNotNull { result ->
            result.track?.takeIf { result.quality in keep && ids.add(it.id) }
        }
    }

    // ------------------------------------------------- YouTube Music search

    private val VIEWS = Regex("^[\\d.,]+[KMB]? (views|plays)$", RegexOption.IGNORE_CASE)
    private val YEAR = Regex("^\\d{4}$")

    /** The artist names in a search row's subtitle, without the album, views and year. */
    fun artistsOf(item: Innertube.Item): String =
        item.subtitle.split(" • ").map { it.trim() }
            .filterNot { it.isEmpty() || it == item.album || VIEWS.matches(it) || YEAR.matches(it) }
            .joinToString(", ")

    /**
     * The real searcher. [Innertube.search] answers a failed call with an empty
     * list, and "artist title" never has no results at all on YouTube Music, so
     * an empty answer is asked again after a pause - several lookups run at
     * once, and the odd one is refused or times out. A song search still empty
     * after that counts as a failed lookup, not as a song that is not there.
     */
    val youtubeMusic = Searcher { query, filter, limit ->
        val params = if (filter == "videos") Innertube.F_VIDEOS else Innertube.F_SONGS
        var items = Innertube.search(query, params)
        for (pause in RETRY_PAUSES_MS) {
            if (items.isNotEmpty()) break
            android.util.Log.d("SpotifyImport", "empty $filter answer for \"$query\" " +
                "(call failed: ${Innertube.lastCallFailed}), asking again")
            Thread.sleep(pause)
            items = Innertube.search(query, params)
        }
        // A video search can come back empty for real; a song search cannot.
        if (items.isEmpty() && filter == "songs") throw IOException("YouTube Music did not answer")
        items.filter { it.playable }.take(limit).map { Hit(it.toTrack(), artistsOf(it)) }
    }

    private val RETRY_PAUSES_MS = longArrayOf(1_000, 3_000)
}
