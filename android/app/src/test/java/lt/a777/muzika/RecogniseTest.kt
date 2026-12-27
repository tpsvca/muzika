package lt.a777.muzika

import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeoutOrNull
import lt.a777.muzika.data.Track
import lt.a777.muzika.sources.Recognise
import lt.a777.muzika.sources.Recognise.Hit
import lt.a777.muzika.sources.ShazamSignature
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.Base64
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.floor
import kotlin.math.sin

/** Mirrors the desktop's tests/test_recognise.py; the rules are the same. */
class RecogniseTest {
    private val hit = Hit("Swingle Jingle", "Lionel Hampton", offset = 61.5)
    private val asked = mutableListOf<String>()

    private fun identify(key: String, vararg shazam: Any?, audd: Any? = null): Hit? = runBlocking {
        val answers = shazam.toMutableList()
        fun give(answer: Any?): Hit? { if (answer is Exception) throw answer; return answer as Hit? }
        Recognise.identify(ShortArray(0), key, onWaiting = { asked += "waiting" },
            shazam = { asked += "shazam"; give(answers.removeAt(0)) },
            audd = { _, _ -> asked += "audd"; give(audd) })
    }

    @Test fun `shazam answers and nobody else is asked`() {
        assertEquals(hit, identify("key", hit))
        assertEquals(listOf("shazam"), asked)
    }

    @Test fun `unknown is an answer, not a reason to ask audd`() {
        assertNull(identify("key", null))
        assertEquals(listOf("shazam"), asked)
    }

    @Test fun `busy with a key goes to audd at once`() {
        assertEquals(hit, identify("key", Recognise.Busy(), audd = hit))
        assertEquals(listOf("shazam", "audd"), asked)
    }

    @Test fun `busy without a key asks shazam once more, and only once`() {
        try { identify("", Recognise.Busy(), Recognise.Busy()); fail() } catch (_: Recognise.Busy) {}
        assertEquals(listOf("shazam", "waiting", "shazam"), asked)
    }

    /** Seconds recorded each time somebody was about to be asked. */
    private val lengths = mutableListOf<Int>()

    private fun listen(key: String, vararg shazam: Any?, audd: Any? = null, loud: Short = 900,
                       tookMs: Long = 9_000): Hit? =
        runBlocking {
            val answers = shazam.toMutableList()
            var clock = 0L
            fun give(answer: Any?): Hit? { if (answer is Exception) throw answer; return answer as Hit? }
            Recognise.listen(
                heard = { s -> lengths += s; ShortArray(s * Recognise.RATE) { loud } }, key = key,
                onWaiting = { asked += "waiting" },
                shazam = { asked += "shazam"; give(answers.removeAt(0)) },
                audd = { _, _ -> asked += "audd"; give(audd) },
                now = { clock.also { clock += tookMs } })
        }

    @Test fun `a song named early ends the listening`() {
        assertEquals(hit, listen("key", hit))
        assertEquals(listOf(3), lengths); assertEquals(listOf("shazam"), asked)
    }

    @Test fun `not named early listens on and asks three times at most`() {
        assertNull(listen("key", null, null, null))
        assertEquals(listOf(3, 6, 12), lengths); assertEquals(List(3) { "shazam" }, asked)
    }

    @Test fun `busy early leaves shazam alone until the end`() {
        assertEquals(hit, listen("key", Recognise.Busy(), audd = hit))
        assertEquals(listOf(3, 12), lengths); assertEquals(listOf("shazam", "audd"), asked)
        asked.clear()
        // The rest of the listening was wait enough.
        assertEquals(hit, listen("", Recognise.Busy(), hit))
        assertEquals(listOf("shazam", "shazam"), asked)
    }

    @Test fun `silence asks nobody`() {
        try { listen("key", loud = 0); fail() } catch (_: Recognise.Silent) {}
        assertEquals(emptyList<String>(), asked)
    }

    @Test fun `closing the sheet stops the second request`() = runBlocking {
        withTimeoutOrNull(300) {
            async { Recognise.identify(ShortArray(0), "",
                shazam = { asked += "shazam"; throw Recognise.Busy() }) }.await()
        }
        assertEquals(listOf("shazam"), asked)
    }

    @Test fun `offline is not busy`() {
        try { identify("key", Recognise.Offline()); fail() } catch (_: Recognise.Offline) {}
        assertEquals(listOf("shazam"), asked)
    }

    @Test fun `answers are read`() {
        assertEquals(hit, Recognise.parseShazam(JSONObject("""{"matches":[{"offset":61.5}],
            "track":{"title":"Swingle Jingle","subtitle":"Lionel Hampton"}}""")))
        assertNull(Recognise.parseShazam(JSONObject("""{"matches":[]}""")))
        assertNull(Recognise.parseAudd(JSONObject("""{"status":"success","result":null}""")))
        assertEquals(hit.copy(offset = null), Recognise.parseAudd(JSONObject(
            """{"status":"success","result":{"title":"Swingle Jingle","artist":"Lionel Hampton"}}""")))
        for ((code, words) in listOf(900 to "does not accept", 901 to "used up", 19 to "odd")) {
            try {
                Recognise.parseAudd(JSONObject(
                    """{"status":"error","error":{"error_code":$code,"error_message":"odd"}}"""))
                fail()
            } catch (e: Recognise.AuddError) { assertTrue(e.message!!, words in e.message!!) }
        }
    }

    @Test fun `play from here only when it can be trusted`() {
        val track = Track("x", "Swingle Jingle", "Lionel Hampton", duration = 180)
        assertEquals(76.5, Recognise.spot(hit, track, 15.0)!!, 0.001)
        assertNull(Recognise.spot(hit, track.copy(title = "Swingle Jingle (Live)"), 15.0))
        assertNull(Recognise.spot(hit, track.copy(duration = 80), 15.0))
        assertNull(Recognise.spot(hit.copy(offset = null), track, 15.0))
    }

    @Test fun `the wav header fits its samples`() {
        val wav = Recognise.wav(shortArrayOf(1, -2, 3))
        assertEquals(50, wav.size)
        val b = ByteBuffer.wrap(wav).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(42, b.getInt(4)); assertEquals(16000, b.getInt(24)); assertEquals(6, b.getInt(40))
        assertEquals(-2, b.getShort(46).toInt())
    }

    // ------------------------------------------------------ the fingerprint

    /** The same made-up sound that shazamio_core fingerprinted for the resource file. */
    private fun sound(): ShortArray {
        var seed = 12345L
        return ShortArray(16000 * 12) { i ->
            val t = i / 16000.0
            seed = (seed * 1103515245L + 12345L) and 0x7fffffffL
            var x = 0.0
            intArrayOf(330, 660, 1200, 2400, 4100).forEachIndexed { k, f ->
                x += sin(2 * PI * f * (1 + 0.1 * floor(t * (3 + k) % 7)) * t) * 3000 * (1 - (t * (3 + k)) % 1)
            }
            (x + ((seed shr 16) % 801 - 400)).toInt().toShort()
        }
    }

    private fun decode(uri: String): Pair<ByteArray, List<Triple<Int, Int, Pair<Int, Int>>>> {
        val bytes = Base64.getDecoder().decode(uri.substringAfter("base64,"))
        val b = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).apply { position(56) }
        val peaks = mutableListOf<Triple<Int, Int, Pair<Int, Int>>>()
        while (b.remaining() >= 8) {
            val band = b.getInt() - 0x60030040; val size = b.getInt(); val end = b.position() + size
            var pass = 0
            while (b.position() < end) {
                val step = b.get().toInt() and 0xff
                if (step == 0xff) { pass = b.getInt(); continue }
                pass += step
                val magnitude = b.getShort().toInt() and 0xffff
                peaks += Triple(band, pass, (b.getShort().toInt() and 0xffff) to magnitude)
            }
            b.position(end + (4 - size % 4) % 4)
        }
        return bytes to peaks
    }

    @Test fun `the fingerprint is the one the original makes`() {
        val expected = decode(javaClass.getResource("/shazam-signature.txt")!!.readText().trim())
        val ours = decode(ShazamSignature.uri(sound()))
        assertTrue(expected.second.size > 100)
        // Header: magic, rate and length alike (sizes and checksum follow the peaks).
        for (range in listOf(0..3, 12..47)) {
            assertArrayEquals(expected.first.sliceArray(range), ours.first.sliceArray(range))
        }
        // The original counts in 32-bit floats; the quietest peaks round differently.
        val same = expected.second.count { (band, pass, at) ->
            ours.second.any { it.first == band && it.second == pass &&
                abs(it.third.first - at.first) <= 1 && abs(it.third.second - at.second) <= 16 }
        }
        assertTrue("$same of ${expected.second.size}", same >= expected.second.size * 0.98)
        assertTrue(abs(ours.second.size - expected.second.size) <= expected.second.size * 0.02)
    }
}
