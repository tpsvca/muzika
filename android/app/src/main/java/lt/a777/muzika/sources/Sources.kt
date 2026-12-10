package lt.a777.muzika.sources

import android.util.Log
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import lt.a777.muzika.data.Prefs
import lt.a777.muzika.data.Track
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import org.schabi.newpipe.extractor.ServiceList
import org.schabi.newpipe.extractor.stream.Description
import org.schabi.newpipe.extractor.stream.StreamInfo
import org.schabi.newpipe.extractor.stream.StreamInfoItem

/**
 * Every source behind one interface: search returns [Track]s, and [resolve]
 * turns one into a playable URL. No accounts, no API keys anywhere.
 */
object Sources {
    private const val TAG = "Sources"

    /**
     * Resolved stream URLs, kept until shortly before they expire.
     *
     * Working one out costs NewPipeExtractor a page fetch and a signature
     * decipher - measured at 1.1-2.6s per track - and it was being paid again
     * every single time, even replaying the song you just heard.
     */
    private val streamCache = java.util.concurrent.ConcurrentHashMap<String, Cached>()

    private class Cached(val url: String, val expiresAt: Long)

    /** YouTube states the expiry in the URL; anything else gets 30 minutes. */
    private fun expiryOf(url: String): Long {
        val seconds = Regex("[?&]expire=(\\d+)").find(url)?.groupValues?.get(1)?.toLongOrNull()
        return if (seconds != null) seconds * 1000 - 60_000
        else System.currentTimeMillis() + 30 * 60_000
    }

    private fun cached(id: String): String? {
        val hit = streamCache[id] ?: return null
        if (System.currentTimeMillis() >= hit.expiresAt) {
            streamCache.remove(id)
            return null
        }
        return hit.url
    }

    const val YOUTUBE = "youtube"
    const val SOUNDCLOUD = "soundcloud"
    const val BANDCAMP = "bandcamp"
    const val LOCAL = "local"

    val LABELS = mapOf(
        YOUTUBE to "YouTube", SOUNDCLOUD to "SoundCloud", BANDCAMP to "Bandcamp",
        LOCAL to "On this device",
    )

    // ------------------------------------------------------------- searching

    fun searchYouTube(query: String, limit: Int = 20): List<Track> = try {
        val extractor = ServiceList.YouTube.getSearchExtractor(query)
        extractor.fetchPage()
        extractor.initialPage.items
            .filterIsInstance<StreamInfoItem>()
            .take(limit)
            .map { item ->
                Track(
                    id = videoId(item.url) ?: item.url,
                    title = item.name ?: "",
                    artist = item.uploaderName ?: "",
                    duration = item.duration.toInt().coerceAtLeast(0),
                    thumb = item.thumbnails.lastOrNull()?.url,
                    source = YOUTUBE,
                    url = item.url,
                )
            }
    } catch (e: Exception) {
        Log.w(TAG, "youtube search failed", e); emptyList()
    }

    fun searchSoundCloud(query: String, limit: Int = 15): List<Track> = try {
        val extractor = ServiceList.SoundCloud.getSearchExtractor(query)
        extractor.fetchPage()
        extractor.initialPage.items
            .filterIsInstance<StreamInfoItem>()
            .take(limit)
            .map { item ->
                Track(
                    id = "sc:${item.url}",
                    title = item.name ?: "",
                    artist = item.uploaderName ?: "SoundCloud",
                    duration = item.duration.toInt().coerceAtLeast(0),
                    thumb = item.thumbnails.lastOrNull()?.url,
                    source = SOUNDCLOUD,
                    url = item.url,
                )
            }
    } catch (e: Exception) {
        Log.w(TAG, "soundcloud search failed: ${e.message}"); emptyList()
    }

    /** Bandcamp's own autocomplete endpoint - the one its website calls. */
    fun searchBandcamp(query: String, limit: Int = 15): List<Track> = try {
        val payload = JSONObject()
            .put("search_text", query)
            .put("search_filter", "t")
            .put("full_page", false)
            .toString()
        val request = okhttp3.Request.Builder()
            .url("https://bandcamp.com/api/bcsearch_public_api/1/autocomplete_elastic")
            .addHeader("User-Agent", NpeDownloader.USER_AGENT)
            .post(payload.toRequestBody("application/json".toMediaType()))
            .build()
        NpeDownloader.client.newCall(request).execute().use { response ->
            val root = JSONObject(response.body?.string() ?: "{}")
            val results = root.optJSONObject("auto")?.optJSONArray("results")
            val out = mutableListOf<Track>()
            if (results != null) {
                for (i in 0 until results.length()) {
                    val entry = results.getJSONObject(i)
                    if (entry.optString("type") != "t") continue
                    val url = entry.optString("item_url_path").ifEmpty {
                        entry.optString("item_url_root")
                    }
                    if (url.isEmpty()) continue
                    out.add(
                        Track(
                            id = "bc:$url",
                            title = entry.optString("name"),
                            artist = entry.optString("band_name").ifEmpty { "Bandcamp" },
                            thumb = entry.optString("img").ifEmpty { null },
                            source = BANDCAMP,
                            url = url,
                        )
                    )
                    if (out.size >= limit) break
                }
            }
            out
        }
    } catch (e: Exception) {
        Log.w(TAG, "bandcamp search failed", e); emptyList()
    }

    /**
     * Songs from every enabled source. YouTube goes through YouTube Music's own
     * search, which knows about albums and durations; NewPipe is the fallback
     * when that answers with nothing.
     */
    suspend fun searchAll(query: String): Map<String, List<Track>> = coroutineScope {
        // The sources are independent, so waiting for them one at a time only
        // ever cost the sum of their latencies.
        val youtube = async(Dispatchers.IO) {
            Innertube.search(query, Innertube.F_SONGS)
                .filter { it.playable }.map { it.toTrack() }
                .ifEmpty { searchYouTube(query) }
        }
        val soundcloud = if (Prefs.sourceSoundCloud)
            async(Dispatchers.IO) { searchSoundCloud(query) } else null
        val bandcamp = if (Prefs.sourceBandcamp)
            async(Dispatchers.IO) { searchBandcamp(query) } else null

        val out = linkedMapOf<String, List<Track>>()
        youtube.await().takeIf { it.isNotEmpty() }?.let { out[YOUTUBE] = it }
        soundcloud?.await()?.takeIf { it.isNotEmpty() }?.let { out[SOUNDCLOUD] = it }
        bandcamp?.await()?.takeIf { it.isNotEmpty() }?.let { out[BANDCAMP] = it }
        out
    }

    /** Albums, artists or playlists - YouTube Music is the only source with them. */
    fun searchCatalogue(query: String, filter: String): List<Innertube.Item> =
        Innertube.search(query, filter)

    // ------------------------------------------------------------- resolving

    /**
     * Page URL for a track, rebuilding YouTube's from the id when needed. A
     * song inside a long video streams from its video, whatever it carries.
     */
    private fun pageUrl(track: Track): String {
        Splits.segmentOf(track)?.let { return "https://www.youtube.com/watch?v=${it.videoId}" }
        return track.url ?: "https://www.youtube.com/watch?v=${track.id}"
    }

    /**
     * What the stream cache is keyed by. Every song inside a video plays from
     * the video's own stream, so 26 songs cost one extraction, not 26.
     */
    private fun cacheKey(track: Track): String = Splits.parentId(track)

    /**
     * Highest-bitrate audio stream URL. NewPipeExtractor handles YouTube and
     * SoundCloud; Bandcamp pages carry their stream URL in the page JSON.
     */
    fun resolve(track: Track): String? {
        cached(cacheKey(track))?.let { return it }
        // One extraction per stream at a time: the player, the prefetcher and
        // a search warming its first results can all ask for the same one at
        // once, and the second asker then just takes the first one's answer.
        synchronized(resolving.computeIfAbsent(cacheKey(track)) { Any() }) {
            cached(cacheKey(track))?.let { return it }
            val url = extract(track) ?: return null
            streamCache[cacheKey(track)] = Cached(url, expiryOf(url))
            return url
        }
    }

    private val resolving = java.util.concurrent.ConcurrentHashMap<String, Any>()

    /**
     * Drop a held URL that the server refused (403): YouTube sometimes
     * revokes one well before its stated expiry, and the next [resolve] must
     * then fetch a fresh one rather than hand the dead one back.
     */
    fun forget(track: Track) {
        streamCache.remove(cacheKey(track))
    }

    /** A stream we already hold, or null - never goes to the network. */
    fun cachedUrl(track: Track): String? = cached(cacheKey(track))

    /** Resolve ahead of time, so the next track starts without a wait. */
    fun prefetch(track: Track) {
        if (cached(cacheKey(track)) != null) return
        runCatching { resolve(track) }
    }

    /**
     * Read a YouTube video's page for the songs inside it: chapters, the
     * description, its length. The same fetch yields the stream, so that is
     * kept too - a long video worth looking inside is usually about to play.
     * Null when the page could not be read (offline, removed); the caller
     * then simply tries again another time.
     */
    fun inspect(videoId: String): Splits.Facts? = try {
        val info = StreamInfo.getInfo("https://www.youtube.com/watch?v=$videoId")
        info.audioStreams.maxByOrNull { it.averageBitrate }?.content?.let { url ->
            streamCache[videoId] = Cached(url, expiryOf(url))
        }
        factsOf(info)
    } catch (e: Exception) {
        Log.w(TAG, "could not read $videoId: ${e.message}")
        null
    }

    private fun factsOf(info: StreamInfo): Splits.Facts {
        val description = info.description?.let { d ->
            if (d.type == Description.HTML) Splits.htmlToText(d.content.orEmpty()) else d.content.orEmpty()
        }.orEmpty()
        return Splits.Facts(
            title = info.name.orEmpty(),
            uploader = info.uploaderName.orEmpty(),
            durationS = info.duration,
            thumb = info.thumbnails.lastOrNull()?.url,
            chapters = info.streamSegments.orEmpty().map { it.startTimeSeconds to it.title.orEmpty() },
            description = description,
        )
    }

    private fun extract(track: Track): String? = try {
        // A file on disk needs no extractor at all.
        if (track.source == LOCAL) {
            lt.a777.muzika.data.LocalMusic.absolute(track)?.let { "file://${it.absolutePath}" }
        } else if (track.source == BANDCAMP) resolveBandcamp(pageUrl(track))
        else {
            Log.d(TAG, "extracting ${pageUrl(track)}")
            val info = StreamInfo.getInfo(pageUrl(track))
            // The page is already here: a long video is looked inside for
            // free instead of with a second fetch later.
            if (track.source == YOUTUBE && info.duration >= Splits.LONG_S) {
                runCatching { lt.a777.muzika.data.SplitStore.offer(Splits.parentId(track), factsOf(info)) }
            }
            info.audioStreams.maxByOrNull { it.averageBitrate }?.content
        }
    } catch (e: Exception) {
        Log.w(TAG, "resolve failed for ${track.title}: ${e.message}")
        null
    }

    private fun resolveBandcamp(pageUrl: String): String? {
        val request = okhttp3.Request.Builder()
            .url(pageUrl)
            .addHeader("User-Agent", NpeDownloader.USER_AGENT)
            .build()
        NpeDownloader.client.newCall(request).execute().use { response ->
            val html = response.body?.string() ?: return null
            // Bandcamp embeds the stream url as "mp3-128":"https://..."
            val match = Regex("\"mp3-128\"\\s*:\\s*\"(https?:[^\"]+)\"").find(html)
                ?: return null
            return match.groupValues[1].replace("\\/", "/")
        }
    }

    private fun videoId(url: String?): String? {
        if (url == null) return null
        return Regex("[?&]v=([A-Za-z0-9_-]{11})").find(url)?.groupValues?.get(1)
            ?: Regex("youtu\\.be/([A-Za-z0-9_-]{11})").find(url)?.groupValues?.get(1)
    }
}
