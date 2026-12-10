package lt.a777.muzika

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import lt.a777.muzika.data.Prefs
import lt.a777.muzika.data.Track
import lt.a777.muzika.player.MuzikaPlayer
import lt.a777.muzika.player.Session
import lt.a777.muzika.sources.Splits
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import java.io.File

/**
 * The queue follows the songs inside a long video, like the desktop's
 * `apply_splits`: the whole video becomes its songs where it stood, and the
 * current track becomes the song at the current spot, with the spot counted
 * from that song's own start.
 */
@RunWith(RobolectricTestRunner::class)
class SplitQueueTest {

    private val vid = "t1LCPRwtycY"
    private val other = Track(id = "aaaaaaaaaaa", title = "Before", duration = 200)
    private val mix = Track(id = vid, title = "Mix", artist = "Band", duration = 600)
    private val entry = Splits.Entry(
        status = Splits.DONE, title = "Mix", artist = "Band", duration = 600,
        songs = listOf(
            Splits.Song(0, 200_000, "One", "Band"),
            Splits.Song(200_000, 400_000, "Two", "Band"),
            Splits.Song(400_000, 600_000, "Three", "Band"),
        ),
    )

    private fun restore(queue: List<Track>, cursor: Int, positionMs: Long) {
        val context = ApplicationProvider.getApplicationContext<Context>()
        Prefs.open(context)
        Prefs.updateSyncFolder(File(context.cacheDir, "none-${System.nanoTime()}").path)
        Session.openAt(File(context.cacheDir, "session-${System.nanoTime()}").apply { mkdirs() })
        Session.saveQueue(queue, queue.indices.toList(), false, null)
        Session.savePosition(queue[cursor], cursor, positionMs, queue[cursor].duration * 1000L, 0)
        Session.flush()
        MuzikaPlayer.resetForTest()
        MuzikaPlayer.restore(context)
    }

    @Before
    fun setUp() = restore(listOf(other, mix), 1, 250_000)

    @Test
    fun `a restored whole video becomes its songs and the spot moves into the right one`() {
        assertTrue(MuzikaPlayer.applySplits(vid, entry))
        assertEquals(listOf(other.id, "$vid#t=0", "$vid#t=200", "$vid#t=400"), MuzikaPlayer.queueView.map { it.id })
        assertEquals("$vid#t=200", MuzikaPlayer.current?.id)
        assertEquals(2, MuzikaPlayer.queueIndex)
        // 250 s into the video is 50 s into "Two".
        assertEquals(50_000L, MuzikaPlayer.positionMs)
        assertEquals(50_000L, MuzikaPlayer.trackPositionMs())
        assertEquals(200_000L, MuzikaPlayer.trackDurationMs())
        // Nothing to do the second time.
        assertFalse(MuzikaPlayer.applySplits(vid, entry))
    }

    @Test
    fun `a renamed song is renamed in the queue and a joined one becomes the song at its start`() {
        MuzikaPlayer.applySplits(vid, entry)
        MuzikaPlayer.applySplits(vid, Splits.rename(entry, 1, "Highway"))
        assertEquals("Highway", MuzikaPlayer.current?.title)
        MuzikaPlayer.applySplits(vid, Splits.joinNext(Splits.rename(entry, 1, "Highway"), 0))
        assertEquals(listOf(other.id, "$vid#t=0", "$vid#t=400"), MuzikaPlayer.queueView.map { it.id })
        assertEquals("$vid#t=0", MuzikaPlayer.current?.id)
        // Still the same moment of the video: 250 s in, which the joined song starts at 0.
        assertEquals(250_000L, MuzikaPlayer.trackPositionMs())
    }

    @Test
    fun `a video that turns out one song plays whole again from the same moment`() {
        MuzikaPlayer.applySplits(vid, entry)
        val one = Splits.joinNext(Splits.joinNext(entry, 0), 0)
        assertEquals(Splits.NONE, one.status)
        MuzikaPlayer.applySplits(vid, one)
        assertEquals(listOf(other.id, vid), MuzikaPlayer.queueView.map { it.id })
        assertEquals(250_000L, MuzikaPlayer.trackPositionMs())
    }

    @Test
    fun `split here moves playback into the new song, even when no list held it`() {
        // Only "Two" is queued (played from a favourite, say), 150 s into it.
        restore(listOf(other, Track(id = "$vid#t=200", title = "Two", artist = "Band", duration = 200)), 1, 150_000)
        val cut = Splits.splitAt(entry, 350_000)
        assertTrue(MuzikaPlayer.applySplits(vid, cut))
        assertEquals(listOf(other.id, "$vid#t=200", "$vid#t=350"), MuzikaPlayer.queueView.map { it.id })
        assertEquals("$vid#t=350", MuzikaPlayer.current?.id)
        assertEquals("Two (2)", MuzikaPlayer.current?.title)
        assertEquals(0L, MuzikaPlayer.trackPositionMs())
    }

    @Test
    fun `the saved session holds the songs, so a restart resumes in the right song`() {
        MuzikaPlayer.applySplits(vid, entry)
        Session.flush()
        val saved = Session.load()!!
        assertEquals("$vid#t=200", saved.queue[saved.order[saved.cursor]].id)
        assertEquals(50_000L, saved.positionMs)
    }
}
