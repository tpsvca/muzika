package lt.a777.muzika

import lt.a777.muzika.data.Track
import lt.a777.muzika.sources.Splits
import lt.a777.muzika.sources.Splits.Entry
import lt.a777.muzika.sources.Splits.Song
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertSame
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Songs inside long videos: ids, tracklists, editing, expanding, merging.
 *
 * Mirrors desktop/tests/test_splits.py case for case (same inputs, same
 * outputs), minus silence cuts and album alignment, which only the desktop
 * does. Keep the two in step.
 */
class SplitsTest {

    private val mix = Track(id = "t1LCPRwtycY", title = "Rock 'n' Rebels mix",
        artist = "Ain't No Limits", duration = 3930, thumb = "https://i.ytimg.com/x.jpg")

    /** What splits.from_cuts([200, 400], 600, "Band") gives on the desktop. */
    private fun parts() = listOf(
        Song(0, 200_000, "Part 1", "Band"),
        Song(200_000, 400_000, "Part 2", "Band"),
        Song(400_000, 600_000, "Part 3", "Band"),
    )

    /** splits.from_album_lengths(ALBUM[:3], 593, …): three album lengths laid end to end. */
    private fun album(artist: String) = listOf(
        Song(0, 192_000, "Dust Off My Soul", artist, Splits.NAMED_ALBUM),
        Song(192_000, 361_000, "Dust and Fury", artist, Splits.NAMED_ALBUM),
        Song(361_000, 593_000, "Highway Thunder", artist, Splits.NAMED_ALBUM),
    )

    // ------------------------------------------------------------------- ids

    @Test
    fun `a song is its video id, start and length`() {
        val song = Track(id = "H05hKwh7sfY#t=177", title = "", duration = 180)
        assertEquals(Splits.Segment("H05hKwh7sfY", 177_000, 357_000), Splits.segmentOf(song))
        assertEquals("H05hKwh7sfY", Splits.parentId(song))
        assertEquals("H05hKwh7sfY#t=177", Splits.songId("H05hKwh7sfY", 177_900))
        assertEquals("H05hKwh7sfY", Splits.videoOf("H05hKwh7sfY#t=177"))
    }

    @Test
    fun `plain tracks are not songs inside videos`() {
        assertNull(Splits.segmentOf(Track(id = "H05hKwh7sfY", title = "", duration = 4859)))
        assertNull(Splits.segmentOf(Track(id = "local:Music/a.flac#t=3", title = "", duration = 10)))
        assertEquals("abc", Splits.parentId(Track(id = "abc", title = "")))
    }

    @Test
    fun `only youtube videos of ten minutes or more are long`() {
        assertTrue(Splits.isLong(mix))
        assertTrue(Splits.isLong(mix.copy(duration = 17 * 60)))
        assertTrue(Splits.isLong(mix.copy(duration = 600)))
        assertFalse(Splits.isLong(mix.copy(duration = 599)))
        assertFalse(Splits.isLong(mix.copy(duration = 9 * 60)))
        assertFalse(Splits.isLong(mix.copy(source = "soundcloud")))
        assertFalse(Splits.isLong(Track(id = "t1LCPRwtycY#t=0", title = "", duration = 4000)))
    }

    // ------------------------------------------------------------- tracklists

    @Test
    fun `numbering and dashes are taken off titles`() {
        assertEquals("Shadow on the Run", Splits.cleanTitle("1) Shadow on the Run"))
        assertEquals("Blood on the Dust", Splits.cleanTitle("– 2) Blood on the Dust"))
        assertEquals("Fire", Splits.cleanTitle("01. Fire"))
        assertEquals("Felonies and Melodies", Splits.cleanTitle("Felonies and Melodies"))
        assertEquals("99 Problems", Splits.cleanTitle("99 Problems"))
        // A record's side and place: not the artist of "A1 – Mano Pasaka".
        assertEquals("Mano Pasaka", Splits.cleanTitle("A1 – Mano Pasaka"))
        assertEquals("Aidas", Splits.cleanTitle("B12. Aidas"))
        assertEquals("Mano Pasaka" to "B. Gorbulskis",
            Splits.splitArtist(Splits.cleanTitle("A1 – Mano Pasaka"), "B. Gorbulskis"))
        assertEquals("B52s - Rock Lobster", Splits.cleanTitle("B52s - Rock Lobster"))
        assertEquals("U2 - One", Splits.cleanTitle("U2 - One"))
    }

    @Test
    fun `description tracklists in the forms seen on real mixes`() {
        val dv8 = "intro text\n00:00-02:57  Felonies and Melodies\n02:57-05:57  Backseat Loaded\n" +
            "05:57-08:52  Dead Men Don't Dial\n"
        assertEquals(listOf(0 to "Felonies and Melodies", 177 to "Backseat Loaded",
            357 to "Dead Men Don't Dial"), Splits.parseTimestamps(dv8))
        val dashed = "00:00 – 1) Shadow on the Run\n03:15 – 2) Blood on the Dust\n" +
            "06:34 – 3) Hell Don’t Scare Me"
        assertEquals(listOf("Shadow on the Run", "Blood on the Dust", "Hell Don’t Scare Me"),
            Splits.parseTimestamps(dashed).map { it.second })
        val hours = "0:00:00 A\n0:58:10 B\n1:02:03 C"
        assertEquals(listOf(0, 3490, 3723), Splits.parseTimestamps(hours).map { it.first })
    }

    @Test
    fun `a single time mention is not a tracklist`() {
        assertEquals(emptyList<Pair<Int, String>>(), Splits.parseTimestamps("9:24 that drum 🥁 guitar 🎸"))
        assertEquals(emptyList<Pair<Int, String>>(), Splits.parseTimestamps("5:00 a\n3:00 b\n7:00 c"))   // not rising
        assertEquals(emptyList<Pair<Int, String>>(), Splits.parseTimestamps("2:00 a\n3:00 b\n4:00 c"))   // starts late
    }

    @Test
    fun `chapters become songs running to the next with the uploader as artist`() {
        val chapters = listOf(0 to "Felonies and Melodies", 177 to "Backseat Loaded", 357 to "Slash - Anastasia")
        val songs = Splits.fromChapters(chapters, 532.0, "DV8 - Topic")
        assertEquals(listOf(0L to 177_000L, 177_000L to 357_000L, 357_000L to 532_000L),
            songs.map { it.start to it.end })
        assertEquals("DV8", songs[0].artist)
        assertEquals("Anastasia" to "Slash", songs[2].title to songs[2].artist)
    }

    @Test
    fun `one chapter is not a split`() {
        assertEquals(emptyList<Song>(), Splits.fromChapters(listOf(0 to "Whole thing"), 4000.0, "x"))
    }

    @Test
    fun `youtube descriptions arrive as html and are read as the text shown`() {
        val html = "Tracklist:<br><a href=\"https://www.youtube.com/watch?v=x&amp;t=0s\">00:00</a> One<br>" +
            "<a href=\"#\">03:00</a> Two &amp; Three<br><a href=\"#\">06:10</a> Four"
        assertEquals(listOf(0 to "One", 180 to "Two & Three", 370 to "Four"),
            Splits.parseTimestamps(Splits.htmlToText(html)))
    }

    @Test
    fun `the phone splits by chapters, then by the description, else asks the desktop`() {
        val base = Splits.Facts("Mix", "DV8 - Topic", 1800, null, emptyList(), "")
        val byChapters = Splits.entryFrom(base.copy(chapters = listOf(0 to "A", 900 to "B")), "Pixel", 5.0)
        assertEquals(Splits.CHAPTERS, byChapters?.method)
        assertEquals(Splits.DONE, byChapters?.status)
        assertEquals("DV8", byChapters?.artist)
        assertEquals(1_800_000L, byChapters?.songs?.last()?.end)
        val byText = Splits.entryFrom(base.copy(description = "0:00 A\n10:00 B\n20:00 C"), "Pixel", 5.0)
        assertEquals(Splits.DESCRIPTION, byText?.method)
        assertEquals(3, byText?.songs?.size)
        assertNull(Splits.entryFrom(base, "Pixel", 5.0))
    }

    // ---------------------------------------------------------------- editing

    private fun entry() = Entry(status = Splits.DONE, method = Splits.SILENCE, songs = parts(), updatedAt = 1.0)

    @Test
    fun `rename, join and split here are edits that detection never undoes`() {
        val renamed = Splits.rename(entry(), 1, "Real Name", "Real Band")
        assertEquals("Real Name", renamed.songs[1].title)
        assertEquals("Real Band", renamed.songs[1].artist)
        assertTrue(renamed.edited)
        assertEquals(Splits.EDITED, renamed.method)
        val joined = Splits.joinNext(renamed, 0)
        assertEquals(listOf(0L to 400_000L, 400_000L to 600_000L), joined.songs.map { it.start to it.end })
        val cut = Splits.splitAt(joined, 150_000)
        assertEquals(listOf(0L to 150_000L, 150_000L to 400_000L, 400_000L to 600_000L),
            cut.songs.map { it.start to it.end })
        // Too close to a boundary: nothing happens.
        assertSame(joined, Splits.splitAt(joined, 405_000))
    }

    @Test
    fun `joining everything leaves one song and the video plays whole`() {
        val all = Splits.joinNext(Splits.joinNext(entry(), 0), 0)
        assertEquals(Splits.NONE, all.status)
    }

    // -------------------------------------------------------------- expanding

    @Test
    fun `a long video with known songs is replaced by them in any list`() {
        val known = Entry(status = Splits.DONE, title = "Rock 'n' Rebels mix", songs = album("Ain't No Limits"))
        val short = Track(id = "khnokW3Mw24", title = "Instant Crush", duration = 337)
        val out = Splits.expand(listOf(short, mix, short), mapOf(mix.id to known))
        assertEquals(listOf("khnokW3Mw24", "t1LCPRwtycY#t=0", "t1LCPRwtycY#t=192", "t1LCPRwtycY#t=361",
            "khnokW3Mw24"), out.map { it.id })
        val song = out[2]
        assertEquals("Dust and Fury", song.title)
        assertEquals("Ain't No Limits", song.artist)
        assertEquals("Rock 'n' Rebels mix", song.album)
        assertEquals(mix.thumb, song.thumb)
        assertEquals(Splits.Segment("t1LCPRwtycY", 192_000, 361_000), Splits.segmentOf(song))
    }

    @Test
    fun `videos still being looked at or found to be one song stay whole`() {
        for (entry in listOf(Entry(status = Splits.WANTED), Entry(status = Splits.NONE),
                Entry(status = Splits.FAILED))) {
            assertEquals(listOf(mix), Splits.expand(listOf(mix), mapOf(mix.id to entry)))
        }
    }

    @Test
    fun `song at finds the song playing at a position`() {
        val entry = Entry(status = Splits.DONE, songs = album("x"))
        assertEquals(0, Splits.songAt(entry, 0))
        assertEquals(1, Splits.songAt(entry, 200_000))
        assertEquals(2, Splits.songAt(entry, 999_000))
    }

    // ---------------------------------------------------------------- merging

    @Test
    fun `merge - edits beat detection, results beat requests, then newer wins`() {
        val vid = "t1LCPRwtycY"
        val detected = Entry(status = Splits.DONE, updatedAt = 5.0, songs = parts().take(2))
        val edited = Entry(status = Splits.DONE, edited = true, updatedAt = 1.0, songs = parts().take(1))
        val wanted = Entry(status = Splits.WANTED, updatedAt = 9.0)
        var (merged, changed) = Splits.merge(mapOf(vid to detected), mapOf(vid to wanted))
        assertSame(detected, merged[vid]); assertFalse(changed)
        Splits.merge(mapOf(vid to detected), mapOf(vid to edited)).let { merged = it.first; changed = it.second }
        assertSame(edited, merged[vid]); assertTrue(changed)
        val newer = detected.copy(updatedAt = 6.0)
        assertSame(newer, Splits.merge(mapOf(vid to detected), mapOf(vid to newer)).first[vid])
        assertEquals(emptyMap<String, Entry>(), Splits.merge(emptyMap(), mapOf("not an id" to detected)).first)
    }

    @Test
    fun `requests and old failures are looked at again`() {
        assertTrue(Splits.needsDetection(null))
        assertTrue(Splits.needsDetection(Entry(status = Splits.WANTED)))
        assertFalse(Splits.needsDetection(Entry(status = Splits.DONE)))
        assertFalse(Splits.needsDetection(Entry(status = Splits.FAILED, updatedAt = 100.0), now = 200.0))
        assertTrue(Splits.needsDetection(Entry(status = Splits.FAILED, updatedAt = 100.0), now = 100.0 + 2 * 86400))
    }

    @Test
    fun `the file round trips and ignores anything else`() {
        val entries = mapOf(mix.id to Entry(status = Splits.DONE, updatedAt = 1.0, songs = parts()))
        assertEquals(entries, Splits.decode(Splits.encode(entries, "fedora")))
        assertEquals(emptyMap<String, Entry>(), Splits.decode("{\"format\": \"muzika-library\", \"videos\": {}}"))
        assertEquals(emptyMap<String, Entry>(), Splits.decode("not json"))
    }

    @Test
    fun `fields the phone does not know travel back out untouched`() {
        val text = """{"format": "muzika-splits", "version": 1, "videos": {"t1LCPRwtycY": {
            "status": "failed", "updated_at": 3.5, "gen": 2, "error": "ffmpeg missing",
            "songs": [{"start": 0, "end": 1000, "title": "A", "artist": "B", "named_by": null,
                       "repeat_of": 0, "score": 0.9}]}}}"""
        val entry = Splits.decode(text).getValue("t1LCPRwtycY")
        assertEquals(2, entry.gen)
        assertEquals(0, entry.songs[0].repeatOf)
        val again = Splits.decode(Splits.encode(mapOf("t1LCPRwtycY" to entry), "Pixel")).getValue("t1LCPRwtycY")
        assertEquals(entry, again)
        assertTrue(Splits.encode(mapOf("t1LCPRwtycY" to entry), "Pixel").contains("ffmpeg missing"))
    }

    // ---------------------------------------------------- keeping lists right

    private fun done(songs: List<Song>) =
        Entry(status = Splits.DONE, title = "Mix", artist = "Band", duration = 600, songs = songs)

    @Test
    fun `a saved mix becomes its songs where it stood`() {
        val entry = done(parts())
        val vid = "t1LCPRwtycY"
        val playlist = listOf(Track(id = "aaaaaaaaaaa", title = ""),
            Track(id = vid, title = "Mix", duration = 600), Track(id = "bbbbbbbbbbb", title = ""))
        val out = Splits.rewrite(playlist, vid, entry)!!
        assertEquals(listOf("aaaaaaaaaaa", "$vid#t=0", "$vid#t=200", "$vid#t=400", "bbbbbbbbbbb"), out.map { it.id })
        assertNull(Splits.rewrite(out, vid, entry))        // already right: nothing to do
    }

    @Test
    fun `a saved song follows its start when the desktop moves it onto the real gap`() {
        // Measured on H05hKwh7sfY: chapter 357 s -> gap 351.5 s; chapter 1780 s -> gap 1786.4 s.
        val vid = "H05hKwh7sfY"
        fun entry(vararg starts: Long) = done(starts.mapIndexed { n, s ->
            Song(start = s, end = if (n + 1 < starts.size) starts[n + 1] else 3_000_000L, title = "S$n", artist = "DV8")
        }).copy(duration = 3000)
        val before = entry(0, 357_000, 1_780_000, 2_752_000)
        val after = entry(0, 351_500, 1_786_400, 2_752_000)
        val saved = Splits.songsAsTracks(Splits.videoTrack(vid, before), before).subList(1, 3)
        assertEquals(listOf("$vid#t=357", "$vid#t=1780"), saved.map { it.id })
        val out = Splits.rewrite(saved, vid, after)!!
        assertEquals(listOf("$vid#t=351", "$vid#t=1786"), out.map { it.id })
        assertEquals(listOf("S1", "S2"), out.map { it.title })
    }

    @Test
    fun `an aligned mark from the desktop survives the phone rewriting the file`() {
        val json = """{"format":"muzika-splits","version":1,"videos":{"H05hKwh7sfY":{"status":"done",
            "method":"chapters","aligned":true,"updated_at":5,"songs":[{"start":0,"end":1000,"title":"A","artist":"B"}]}}}"""
        val again = Splits.encode(Splits.decode(json), "Pixel")
        assertTrue(again, Regex("\"aligned\"\\s*:\\s*true").containsMatchIn(again))
    }

    @Test
    fun `single saved songs follow renames and joins without pulling in the rest`() {
        val vid = "t1LCPRwtycY"
        val entry = done(parts())
        val fav = listOf(Track(id = "$vid#t=200", title = "Part 2", artist = "Band", duration = 200))
        val renamed = Splits.rename(entry, 1, "Highway")
        assertEquals("Highway", Splits.rewrite(fav, vid, renamed)!![0].title)
        val joined = Splits.joinNext(entry, 0)                // 0-400 is now one song
        assertEquals(listOf("$vid#t=0" to 400), Splits.rewrite(fav, vid, joined)!!.map { it.id to it.duration })
        val both = listOf(Track(id = "$vid#t=0", title = "", duration = 200),
            Track(id = "$vid#t=200", title = "", duration = 200))
        assertEquals(listOf("$vid#t=0"), Splits.rewrite(both, vid, joined)!!.map { it.id })
    }

    @Test
    fun `a video that turns out one song comes back whole`() {
        val vid = "t1LCPRwtycY"
        val entry = Entry(status = Splits.NONE, edited = true, title = "Mix", artist = "Band", duration = 600)
        val saved = listOf(Track(id = "$vid#t=0", title = "", duration = 200),
            Track(id = "$vid#t=200", title = "", duration = 400))
        assertEquals(listOf(vid), Splits.rewrite(saved, vid, entry)!!.map { it.id })
    }

    @Test
    fun `starting over wins over old corrections everywhere`() {
        val vid = "t1LCPRwtycY"
        val edited = Entry(status = Splits.DONE, edited = true, updatedAt = 9.0, songs = parts().take(1))
        val reset = Entry(status = Splits.WANTED, updatedAt = 10.0, gen = 1)
        val (merged, changed) = Splits.merge(mapOf(vid to edited), mapOf(vid to reset))
        assertSame(reset, merged[vid]); assertTrue(changed)
        assertSame(reset, Splits.merge(mapOf(vid to reset), mapOf(vid to edited)).first[vid])
        val found = Entry(status = Splits.DONE, updatedAt = 11.0, gen = 1, songs = parts().take(2))
        assertSame(found, Splits.merge(mapOf(vid to reset), mapOf(vid to found)).first[vid])
        assertNotNull(found)
    }

    @Test
    fun `cutting a cut song again counts up`() {
        assertEquals("Shadows (2)", Splits.nextPart("Shadows"))
        assertEquals("Shadows (3)", Splits.nextPart("Shadows (2)"))
    }
}
