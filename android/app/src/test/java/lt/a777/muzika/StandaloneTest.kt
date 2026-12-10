package lt.a777.muzika

import android.content.Context
import androidx.test.core.app.ApplicationProvider
import lt.a777.muzika.data.Prefs
import lt.a777.muzika.data.Track
import lt.a777.muzika.player.MuzikaPlayer
import lt.a777.muzika.player.Session
import lt.a777.muzika.sources.Sources
import lt.a777.muzika.sources.Splits
import lt.a777.muzika.sources.Splits.Entry
import lt.a777.muzika.sources.Splits.Song
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import java.io.File

/**
 * Songs inside a mix that exist on their own on YouTube Music: the desktop
 * records the match per song (`"match"`), and wherever a mix becomes its
 * songs the standalone track takes the segment's place - the desktop's
 * `splits.prefer_standalone`.
 */
@RunWith(RobolectricTestRunner::class)
class StandaloneTest {

    private val vid = "H05hKwh7sfY"
    private val mix = Track(id = vid, title = "Outlaw Country mix", artist = "DV8", duration = 600,
        thumb = "https://i.ytimg.com/mix.jpg")

    private fun match(id: String?, forKey: String, title: String = "Felonies and Melodies") =
        JSONObject().put("match", JSONObject()
            .put("id", id ?: JSONObject.NULL)
            .put("title", title).put("artist", "DV8").put("duration", 179)
            .put("thumb", "https://lh3/felonies.jpg").put("for", forKey)).toString()

    /** One with a valid match, one stale (renamed since), one looked up and not found. */
    private fun entry() = Entry(
        status = Splits.DONE, title = "Outlaw Country mix", artist = "DV8", duration = 600,
        songs = listOf(
            Song(0, 177_000, "Felonies and Melodies", "DV8",
                extra = match("7RIK7iDSrHc", "Felonies and Melodies|DV8")),
            Song(177_000, 357_000, "Backseat Loaded", "DV8",
                extra = match("XXXXXXXXXXX", "Backseat Load|DV8", "Backseat Load")),
            Song(357_000, 600_000, "Gravel Road", "DV8", extra = match(null, "Gravel Road|DV8")),
        ),
    )

    private fun entries() = mapOf(vid to entry())

    // ------------------------------------------------------------- the rule

    @Test
    fun `a match counts only with an id and for the song's current name`() {
        val songs = entry().songs
        assertEquals("7RIK7iDSrHc", Splits.validMatch(songs[0])?.id)
        assertNotNull(Splits.matchOf(songs[1]))
        assertNull("renamed since it was looked up", Splits.validMatch(songs[1]))
        assertNotNull(Splits.matchOf(songs[2]))
        assertNull("looked up, nothing found", Splits.validMatch(songs[2]))
        assertNull(Splits.validMatch(Song(0, 1000, "No match", "X")))
        assertNull(Splits.validMatch(Song(0, 1000, "Bad", "X", extra = "{\"match\": 5}")))
    }

    @Test
    fun `a mix expands to its songs with the matched one as an ordinary track`() {
        val out = Splits.expand(listOf(mix), entries())
        assertEquals(listOf("7RIK7iDSrHc", "$vid#t=177", "$vid#t=357"), out.map { it.id })
        val alone = out[0]
        assertEquals("Felonies and Melodies", alone.title)
        assertEquals("DV8", alone.artist)
        assertEquals(179, alone.duration)
        assertEquals("https://lh3/felonies.jpg", alone.thumb)
        assertEquals(Sources.YOUTUBE, alone.source)
        assertNull(Splits.segmentOf(alone))
        // Without the swap, the same songs as stretches of the video.
        assertEquals(listOf("$vid#t=0", "$vid#t=177", "$vid#t=357"),
            Splits.expandSegments(listOf(mix), entries()).map { it.id })
    }

    @Test
    fun `a standalone track already in the list keeps the segment instead`() {
        val already = Track(id = "7RIK7iDSrHc", title = "Felonies and Melodies", artist = "DV8", duration = 179)
        val out = Splits.expand(listOf(already, mix), entries())
        assertEquals(listOf("7RIK7iDSrHc", "$vid#t=0", "$vid#t=177", "$vid#t=357"), out.map { it.id })
        // Two mixes holding the same song: only the first becomes the standalone track.
        val segment = Splits.songsAsTracks(mix, entry())[0]
        val twice = Splits.preferStandalone(listOf(segment, segment.copy(album = "again")), entries())
        assertEquals(listOf("7RIK7iDSrHc", "$vid#t=0"), twice.map { it.id })
    }

    @Test
    fun `nothing to swap returns the very same list`() {
        val plain = listOf(Track(id = "aaaaaaaaaaa", title = "A"), mix)
        assertSame(plain, Splits.preferStandalone(plain, entries()))
        val segments = Splits.expandSegments(listOf(mix), entries())
        assertSame(segments, Splits.preferStandalone(segments, emptyMap()))
        // Kept on purpose: the song playing.
        assertSame(segments, Splits.preferStandalone(segments, entries(), keep = setOf("$vid#t=0")))
    }

    @Test
    fun `the match travels back out of the file unchanged`() {
        val text = Splits.encode(entries(), "phone", now = 1.0)
        val back = Splits.decode(text)
        assertEquals(entries()[vid]!!.songs, back[vid]!!.songs)
        val song = JSONObject(text).getJSONObject("videos").getJSONObject(vid)
            .getJSONArray("songs").getJSONObject(0)
        val m = song.getJSONObject("match")
        assertEquals("7RIK7iDSrHc", m.getString("id"))
        assertEquals("Felonies and Melodies|DV8", m.getString("for"))
        assertEquals(179, m.getInt("duration"))
        assertTrue(JSONObject(text).getJSONObject("videos").getJSONObject(vid)
            .getJSONArray("songs").getJSONObject(2).getJSONObject("match").isNull("id"))
    }

    @Test
    fun `a renamed song loses its match until the desktop looks again`() {
        val renamed = Splits.rename(entry(), 0, "Felonies")
        assertNull(Splits.validMatch(renamed.songs[0]))
        assertEquals("$vid#t=0", Splits.expand(listOf(mix), mapOf(vid to renamed))[0].id)
    }

    // ---------------------------------------------------------- saved lists

    @Test
    fun `a saved playlist holding a matched song's segment gets the standalone track in its place`() {
        val before = Track(id = "aaaaaaaaaaa", title = "Before")
        val after = Track(id = "bbbbbbbbbbb", title = "After")
        val saved = listOf(before, Track(id = "$vid#t=0", title = "Felonies and Melodies", artist = "DV8",
            duration = 177), Track(id = "$vid#t=177", title = "Backseat Loaded", artist = "DV8", duration = 180), after)
        val out = Splits.rewrite(saved, vid, entry())!!
        assertEquals(listOf("aaaaaaaaaaa", "7RIK7iDSrHc", "$vid#t=177", "bbbbbbbbbbb"), out.map { it.id })
        // Done once; the second time there is nothing left to change.
        assertNull(Splits.rewrite(out, vid, entry()))
    }

    @Test
    fun `a saved whole video becomes its songs, matched ones as standalone tracks`() {
        val out = Splits.rewrite(listOf(mix), vid, entry())!!
        assertEquals(listOf("7RIK7iDSrHc", "$vid#t=177", "$vid#t=357"), out.map { it.id })
    }

    @Test
    fun `a saved list that has the standalone track already keeps the segment`() {
        val saved = listOf(Track(id = "7RIK7iDSrHc", title = "Felonies and Melodies"),
            Track(id = "$vid#t=0", title = "Felonies and Melodies", artist = "DV8", duration = 177))
        assertNull(Splits.rewrite(saved, vid, entry()))
    }

    @Test
    fun `the player leaves the standalone swap to itself`() {
        val out = Splits.rewrite(listOf(mix), vid, entry(), standalone = false)!!
        assertEquals(listOf("$vid#t=0", "$vid#t=177", "$vid#t=357"), out.map { it.id })
    }

    // --------------------------------------------------------------- queue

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

    @Test
    fun `the song playing from the mix stays, every other matched song is swapped`() {
        // 60 s into the video: "Felonies and Melodies" is the one playing.
        restore(listOf(Track(id = "ccccccccccc", title = "First", duration = 200), mix), 1, 60_000)
        assertTrue(MuzikaPlayer.applySplits(vid, entry()))
        assertEquals(listOf("ccccccccccc", "$vid#t=0", "$vid#t=177", "$vid#t=357"),
            MuzikaPlayer.queueView.map { it.id })
        assertEquals("$vid#t=0", MuzikaPlayer.current?.id)
        assertEquals(60_000L, MuzikaPlayer.trackPositionMs())
    }

    @Test
    fun `a matched song further down the queue becomes its standalone track`() {
        // 200 s in: "Backseat Loaded" plays; "Felonies and Melodies" is not playing.
        restore(listOf(mix), 0, 200_000)
        assertTrue(MuzikaPlayer.applySplits(vid, entry()))
        assertEquals(listOf("7RIK7iDSrHc", "$vid#t=177", "$vid#t=357"), MuzikaPlayer.queueView.map { it.id })
        assertEquals("$vid#t=177", MuzikaPlayer.current?.id)
        assertEquals(23_000L, MuzikaPlayer.trackPositionMs())
    }

    @Test
    fun `a match arriving later swaps the queued segment but not the current one`() {
        val plain = entry().copy(songs = entry().songs.map { it.copy(extra = null) })
        restore(listOf(mix), 0, 200_000)
        MuzikaPlayer.applySplits(vid, plain)
        assertEquals(listOf("$vid#t=0", "$vid#t=177", "$vid#t=357"), MuzikaPlayer.queueView.map { it.id })
        // The desktop's answer with the match lands while "Backseat Loaded" plays.
        val matched = plain.copy(songs = plain.songs.mapIndexed { n, song ->
            if (n == 1) song.copy(extra = match("YYYYYYYYYYY", "Backseat Loaded|DV8", "Backseat Loaded"))
            else song.copy(extra = entry().songs[n].extra)
        })
        assertTrue(MuzikaPlayer.applySplits(vid, matched))
        assertEquals(listOf("7RIK7iDSrHc", "$vid#t=177", "$vid#t=357"), MuzikaPlayer.queueView.map { it.id })
        assertEquals("$vid#t=177", MuzikaPlayer.current?.id)
    }
}
