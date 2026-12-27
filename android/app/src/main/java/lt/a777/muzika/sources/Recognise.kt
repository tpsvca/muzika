package lt.a777.muzika.sources

import kotlinx.coroutines.delay
import lt.a777.muzika.data.Track
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONException
import org.json.JSONObject
import java.io.IOException
import java.io.InterruptedIOException
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.UUID
import java.util.concurrent.TimeUnit

/**
 * What song is this? The desktop's `recognise.py`, rule for rule.
 *
 * Shazam is asked while the recording goes on: after 3 s, then 6 s, then with
 * all 12 s. The first answer ends it, so a tap costs one request as a rule and
 * three at most; Shazam has no public service for this and refuses (429) a
 * connection that asks too often. Once it is busy the full recording goes to
 * AudD if the user has put their own key in Settings, or without a key to
 * Shazam once more, at least 8 s after it refused.
 * Shazam gets a fingerprint, AudD gets the recording.
 */
object Recognise {
    const val RATE = ShazamSignature.RATE
    /** The longest it listens, and when Shazam is asked before that. */
    const val LISTEN_S = 12
    val EARLY_S = listOf(3, 6)
    const val RETRY_AFTER_MS = 8_000L
    const val AUDD_DASHBOARD = "https://dashboard.audd.io/"
    const val AUDD_PRICES = "https://audd.io/"

    /** Quieter than this at its loudest is a muted microphone. */
    const val SILENT_PEAK = 60

    data class Hit(
        val title: String, val artist: String, val thumb: String? = null,
        /** Seconds into the song at which the recording began, when known. */
        val offset: Double? = null,
    )

    /** Too many requests from this connection, or the service is down. */
    class Busy(message: String = "Shazam is busy") : IOException(message)
    /** No answer at all. */
    class Offline(message: String = "No connection") : IOException(message)
    /** Nothing was heard, so nobody was asked. */
    class Silent : IOException("Nothing was heard")
    /** AudD refused: a wrong key, or its requests used up. Worded for the user. */
    class AuddError(message: String) : IOException(message)

    private val client by lazy {
        OkHttpClient.Builder()
            .connectTimeout(8, TimeUnit.SECONDS)
            .readTimeout(15, TimeUnit.SECONDS)
            .retryOnConnectionFailure(false)
            .build()
    }

    // ------------------------------------------------------------- the rules

    suspend fun identify(
        samples: ShortArray,
        key: String,
        onWaiting: () -> Unit = {},
        shazam: suspend (ShortArray) -> Hit? = ::shazam,
        audd: suspend (ShortArray, String) -> Hit? = ::audd,
        /** When ([now]) Shazam already refused this recording. */
        busyAt: Long? = null,
        now: () -> Long = { System.nanoTime() / 1_000_000 },
    ): Hit? {
        val refused = busyAt ?: try {
            return shazam(samples)
        } catch (e: Busy) {
            now()
        }
        if (key.isNotEmpty()) return audd(samples, key)
        val wait = refused + RETRY_AFTER_MS - now()
        if (wait > 0) {
            onWaiting()
            delay(wait)
        }
        return shazam(samples)
    }

    /**
     * Name the song while it is still being recorded. [heard] waits until that
     * many seconds are recorded and returns everything so far; [onFull] gets
     * the whole recording, if it came to that.
     */
    suspend fun listen(
        heard: suspend (Int) -> ShortArray,
        key: String,
        onFull: (ShortArray) -> Unit = {},
        onWaiting: () -> Unit = {},
        shazam: suspend (ShortArray) -> Hit? = ::shazam,
        audd: suspend (ShortArray, String) -> Hit? = ::audd,
        now: () -> Long = { System.nanoTime() / 1_000_000 },
    ): Hit? {
        var busyAt: Long? = null
        for (seconds in EARLY_S) {
            val sofar = heard(seconds)
            // A slow answer; the full recording is next.
            if (sofar.size >= LISTEN_S * RATE) break
            if (peak(sofar) < SILENT_PEAK) continue
            try {
                shazam(sofar)?.let { return it }
            } catch (e: Busy) {
                busyAt = now()
                break
            } catch (e: Offline) {
                break                   // it may be back by the end
            }
        }
        val all = heard(LISTEN_S)
        onFull(all)
        if (peak(all) < SILENT_PEAK) throw Silent()
        return identify(all, key, onWaiting, shazam, audd, busyAt, now)
    }

    fun peak(samples: ShortArray): Int = samples.maxOfOrNull { kotlin.math.abs(it.toInt()) } ?: 0

    // ---------------------------------------------------------------- shazam

    /** One request, blocking. Null when Shazam does not know the song. */
    fun shazam(samples: ShortArray): Hit? {
        val now = System.currentTimeMillis()
        val body = JSONObject()
            .put("timezone", "Europe/London")
            .put("timestamp", now)
            .put("context", JSONObject())
            .put("geolocation", JSONObject())
            .put("signature", JSONObject()
                .put("uri", ShazamSignature.uri(samples))
                .put("samplems", samples.size * 1000L / RATE))
        val url = "https://amp.shazam.com/discovery/v5/en/US/iphone/-/tag/" +
            "${UUID.randomUUID().toString().uppercase()}/${UUID.randomUUID().toString().uppercase()}" +
            "?sync=true&webv3=true&sampling=true&connected=&shazamapiversion=v3&sharehub=true&video=v3"
        val request = Request.Builder().url(url)
            .header("User-Agent", "Mozilla/5.0 (Linux; Android) Muzika")
            .header("Content-Language", "en_US")
            .post(body.toString().toRequestBody("application/json".toMediaType()))
            .build()
        try {
            client.newCall(request).execute().use { response ->
                if (response.code != 200) throw Busy("Shazam answered ${response.code}")
                return parseShazam(JSONObject(response.body?.string().orEmpty()))
            }
        } catch (e: Busy) {
            throw e
        } catch (e: JSONException) {
            throw Busy("Shazam's answer made no sense")
        } catch (e: InterruptedIOException) {
            throw Busy("Shazam did not answer in time")
        } catch (e: IOException) {
            throw Offline("Shazam could not be reached")
        }
    }

    private fun JSONObject.text(key: String): String =
        if (isNull(key)) "" else optString(key).trim()

    fun parseShazam(answer: JSONObject): Hit? {
        val track = answer.optJSONObject("track") ?: return null
        val title = track.text("title").ifEmpty { return null }
        val images = track.optJSONObject("images")
        val offset = answer.optJSONArray("matches")?.optJSONObject(0)?.optDouble("offset")
        return Hit(
            title, track.text("subtitle"),
            images?.text("coverarthq")?.ifEmpty { null } ?: images?.text("coverart")?.ifEmpty { null },
            offset?.takeIf { !it.isNaN() },
        )
    }

    // ------------------------------------------------------------------ audd

    /** One request with the user's own key, blocking. Null when AudD does not know it. */
    fun audd(samples: ShortArray, key: String): Hit? {
        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("api_token", key)
            .addFormDataPart("file", "sample.wav", wav(samples).toRequestBody("audio/wav".toMediaType()))
            .build()
        try {
            client.newCall(Request.Builder().url("https://api.audd.io/").post(body).build())
                .execute().use { return parseAudd(JSONObject(it.body?.string().orEmpty())) }
        } catch (e: AuddError) {
            throw e
        } catch (e: JSONException) {
            throw AuddError("AudD is not answering properly right now")
        } catch (e: IOException) {
            throw Offline("AudD could not be reached")
        }
    }

    fun parseAudd(answer: JSONObject): Hit? {
        if (answer.optString("status") != "success") {
            val error = answer.optJSONObject("error")
            throw AuddError(when (error?.optInt("error_code")) {
                900 -> "AudD does not accept this token. Check it in Settings."
                901, 902 -> "Your AudD requests are used up."
                else -> "AudD refused: ${error?.text("error_message")?.ifEmpty { null } ?: "unknown error"}"
            })
        }
        val found = answer.optJSONObject("result") ?: return null
        val title = found.text("title").ifEmpty { return null }
        return Hit(title, found.text("artist"))
    }

    /** Throws when AudD does not take the key. Uses one request. */
    fun checkKey(key: String) { audd(ShortArray(RATE * 3), key) }

    internal fun wav(samples: ShortArray): ByteArray {
        val bytes = samples.size * 2
        val out = ByteBuffer.allocate(44 + bytes).order(ByteOrder.LITTLE_ENDIAN)
        out.put("RIFF".toByteArray()).putInt(36 + bytes).put("WAVEfmt ".toByteArray())
        out.putInt(16).putShort(1).putShort(1).putInt(RATE).putInt(RATE * 2).putShort(2).putShort(16)
        out.put("data".toByteArray()).putInt(bytes)
        out.asShortBuffer().put(samples)
        return out.array()
    }

    // --------------------------------------------------------- play from here

    private val FEATURING = Regex("\\s*[(\\[]?\\b(feat|ft|featuring)\\b\\.?.*$", RegexOption.IGNORE_CASE)
    private val NOT_WORD = Regex("[^\\p{L}\\p{N}_]+")

    private fun exact(title: String) =
        NOT_WORD.replace(FEATURING.replace(title, ""), " ").trim().lowercase()

    /**
     * Where in [track] the music around the user is now, in seconds. Null when
     * it cannot be trusted: no offset, a version titled differently (live,
     * remix), or a song as good as over.
     */
    fun spot(hit: Hit, track: Track, sinceStartS: Double): Double? {
        val offset = hit.offset ?: return null
        if (exact(hit.title) != exact(track.title)) return null
        return (offset + sinceStartS).takeIf { it >= 0 && it <= track.duration - 10 }
    }
}
