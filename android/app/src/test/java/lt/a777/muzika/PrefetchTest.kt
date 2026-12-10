package lt.a777.muzika

import lt.a777.muzika.data.Track
import lt.a777.muzika.player.AudioCache
import lt.a777.muzika.player.Prefetch
import lt.a777.muzika.sources.Sources
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The next three songs on disk before they are needed: which streams, in
 * which order, and how much of a long mix.
 */
class PrefetchTest {

    private fun song(n: Int) = Track(id = "song%07d".format(n), title = "Song $n", duration = 200)
    private val mixId = "mixmixmix01"
    private fun inMix(startS: Int, lengthS: Int = 200) =
        Track(id = "$mixId#t=$startS", title = "Mix song at $startS", duration = lengthS)

    @Test
    fun `the next three songs of the play order, not of the queue`() {
        val queue = (0 until 6).map(::song)
        // Shuffled: plays 0, 4, 2, 5, 1, 3.
        val order = listOf(0, 4, 2, 5, 1, 3)
        val plan = Prefetch.plan(queue, order, cursor = 0, repeatAll = false)
        assertEquals(listOf(4, 2, 5).map { song(it).id }, plan.map { it.stream })
        assertTrue(plan.all { it.untilMs == null })
    }

    @Test
    fun `a mix counts once and the look goes on until three streams are covered`() {
        val queue = listOf(song(0), inMix(0), inMix(200), inMix(400), song(1), song(2), song(3))
        val plan = Prefetch.plan(queue, queue.indices.toList(), cursor = 0, repeatAll = false)
        assertEquals(listOf(mixId, song(1).id, song(2).id), plan.map { it.stream })
        // The mix's stretch covers all three of its songs.
        assertEquals(0L, plan[0].fromMs)
        assertEquals(600_000L, plan[0].untilMs)
        assertEquals(inMix(0).id, plan[0].track.id)
    }

    @Test
    fun `a long run of one mix's songs is fetched only for the first of them`() {
        val queue = listOf(song(0)) + (0 until 10).map { inMix(it * 200) } + listOf(song(1), song(2))
        val plan = Prefetch.plan(queue, queue.indices.toList(), cursor = 0, repeatAll = false)
        assertEquals(listOf(mixId, song(1).id, song(2).id), plan.map { it.stream })
        // The next three songs are all in the mix: its stretch covers those three.
        assertEquals(600_000L, plan[0].untilMs)
    }

    @Test
    fun `songs of the mix playing now are its own stream, not counted`() {
        val queue = listOf(inMix(0), inMix(200), inMix(400), song(1), song(2), song(3), song(4))
        val plan = Prefetch.plan(queue, queue.indices.toList(), cursor = 0, repeatAll = false)
        assertEquals(listOf(song(1).id, song(2).id, song(3).id), plan.map { it.stream })
    }

    @Test
    fun `at the end of the queue, repeat all goes round to the start`() {
        val queue = (0 until 4).map(::song)
        assertEquals(emptyList<String>(),
            Prefetch.plan(queue, queue.indices.toList(), cursor = 3, repeatAll = false).map { it.stream })
        assertEquals(listOf(song(0).id, song(1).id, song(2).id),
            Prefetch.plan(queue, queue.indices.toList(), cursor = 3, repeatAll = true).map { it.stream })
        // Two left: two, not three.
        assertEquals(listOf(song(2).id, song(3).id),
            Prefetch.plan(queue, queue.indices.toList(), cursor = 1, repeatAll = false).map { it.stream })
    }

    @Test
    fun `local files and a whole video of a mix`() {
        val local = Track(id = "local:Music/a.flac", title = "A", source = Sources.LOCAL)
        val whole = Track(id = mixId, title = "Mix", duration = 3600)
        val queue = listOf(song(0), local, inMix(600), whole, song(1))
        val plan = Prefetch.plan(queue, queue.indices.toList(), cursor = 0, repeatAll = false)
        assertEquals(listOf(mixId, song(1).id), plan.map { it.stream })
        // The same video whole as well: the whole stream, then.
        assertNull(plan[0].untilMs)
    }

    @Test
    fun `small streams are fetched whole, a long mix around its songs`() {
        val mb = 1024L * 1024
        val near = Prefetch.Target(inMix(0), mixId, 0, 600_000)
        // An ordinary song: whole.
        assertEquals(0L to -1L, Prefetch.byteRange(Prefetch.Target(song(1), song(1).id), 4 * mb, 200_000,
            AudioCache.WHOLE_MAX_BYTES))
        // A small enough stream: whole, even for a stretch of it.
        assertEquals(0L to -1L, Prefetch.byteRange(near, 12 * mb, 720_000, AudioCache.WHOLE_MAX_BYTES))
        // Unknown length: whole.
        assertEquals(0L to -1L, Prefetch.byteRange(near, null, null, AudioCache.WHOLE_MAX_BYTES))
        // A long video played whole: whole up to 100 MB, then its first 100 MB.
        val whole = Prefetch.Target(Track(id = mixId, title = "Mix", duration = 3600), mixId)
        assertEquals(0L to -1L, Prefetch.byteRange(whole, 64 * mb, 4_280_000, AudioCache.WHOLE_MAX_BYTES))
        assertEquals(0L to 100 * mb, Prefetch.byteRange(whole, 150 * mb, 9_000_000, AudioCache.WHOLE_MAX_BYTES))
        // 200 MB for 200 minutes (1 MB a minute), songs at 0-10 min: from 0, 11 min worth.
        val (from, length) = Prefetch.byteRange(near, 200 * mb, 12_000_000, AudioCache.WHOLE_MAX_BYTES)
        assertEquals(0L, from)
        assertClose(11 * mb, length)
        // Songs at 100-110 min: a minute and 3 % of 100 min either side, 96 to 114 min.
        val far = Prefetch.Target(inMix(6000), mixId, 6_000_000, 6_600_000)
        val (farFrom, farLength) = Prefetch.byteRange(far, 200 * mb, 12_000_000, AudioCache.WHOLE_MAX_BYTES)
        assertClose(96 * mb, farFrom)
        assertClose(18 * mb, farLength)
    }

    /** Byte estimates go through doubles: a byte either way is the same answer. */
    private fun assertClose(expected: Long, actual: Long) =
        assertTrue("$actual is not ~$expected", kotlin.math.abs(expected - actual) <= 2)
}
