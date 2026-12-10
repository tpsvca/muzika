package lt.a777.muzika

import kotlinx.coroutines.runBlocking
import lt.a777.muzika.data.Track
import lt.a777.muzika.sources.SpotifyImport
import lt.a777.muzika.sources.SpotifyImport.Hit
import lt.a777.muzika.sources.SpotifyImport.Quality
import lt.a777.muzika.sources.SpotifyImport.Row
import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/**
 * Importing a Spotify playlist: links, Exportify CSVs and the matching rules.
 *
 * Mirrors the desktop's `tests/test_importer.py`; the rules are the ones that
 * carried five imports by hand.
 */
class SpotifyImportTest {

    @Test
    fun `share links in every form spotify produces`() {
        val pid = "37i9dQZF1DX4UtSsGT1Sbe"
        for (text in listOf(
            "https://open.spotify.com/playlist/$pid?si=abc123",
            "https://open.spotify.com/intl-de/playlist/$pid",
            "Check this out https://open.spotify.com/playlist/$pid?si=x&pt=y",
            "spotify:playlist:$pid",
        )) {
            assertEquals(text, "playlist" to pid, SpotifyImport.parseLink(text))
        }
        assertEquals("album" to "53xSvQBsPbUzoRj0pOuGGu",
            SpotifyImport.parseLink("https://open.spotify.com/album/53xSvQBsPbUzoRj0pOuGGu"))
        assertNull(SpotifyImport.parseLink("https://open.spotify.com/track/53xSvQBsPbUzoRj0pOuGGu"))
        assertNull(SpotifyImport.parseLink("metallica"))
        assertNull(SpotifyImport.parseLink(null))
        assertTrue(SpotifyImport.mentionsSpotify("https://open.spotify.com/track/53xSvQBsPbUzoRj0pOuGGu"))
        assertFalse(SpotifyImport.mentionsSpotify("https://youtu.be/abc"))
    }

    private fun entity(type: String, count: Int) = JSONObject()
        .put("type", type).put("name", "New Years jazz 2027")
        .put("trackList", JSONArray().apply {
            repeat(count) {
                put(JSONObject().put("title", "'Deed I Do - Remastered 1993")
                    .put("subtitle", "Nat King Cole Trio").put("duration", 150000))
            }
        })

    @Test
    fun `the embed page entity becomes rows and a full page is marked capped`() {
        val source = SpotifyImport.fromEntity(entity("playlist", 100))
        assertEquals("New Years jazz 2027", source.name)
        assertEquals(Row("'Deed I Do - Remastered 1993", "Nat King Cole Trio", 150), source.rows[0])
        assertTrue(source.capped)
        assertFalse(SpotifyImport.fromEntity(entity("playlist", 40)).capped)
        // An album is never capped: Spotify lists all of it.
        assertFalse(SpotifyImport.fromEntity(entity("album", 100)).capped)
    }

    @Test
    fun `the entity is found inside the embed page`() {
        val html = "<html><script id=\"__NEXT_DATA__\" type=\"application/json\">" +
            JSONObject().put("props", JSONObject().put("pageProps", JSONObject().put("state",
                JSONObject().put("data", JSONObject().put("entity", entity("playlist", 3)))))) +
            "</script></html>"
        assertEquals(3, SpotifyImport.fromEntity(SpotifyImport.entityOf(html)).rows.size)
        try {
            SpotifyImport.entityOf("<html>nothing</html>")
            fail("a page without the data must be refused")
        } catch (_: java.io.IOException) {
        }
    }

    @Test
    fun `exportify csv with its real header`() {
        val text = "﻿\"Track URI\",\"Track Name\",\"Album Name\",\"Artist Name(s)\",\"Release Date\"," +
            "\"Duration (ms)\",\"Popularity\"\n" +
            "\"spotify:track:1\",\"It Don't Mean A Thing\",\"Queen of Jazz\",\"Ella Fitzgerald,Duke Ellington\"," +
            "\"1957\",\"194000\",\"40\"\n" +
            "\"spotify:track:2\",\"Satin Doll\",\"Alexandria\",\"Lorez Alexandria\",\"1964\",\"180500\",\"20\"\n"
        val source = SpotifyImport.fromCsv(text, "jazz")
        assertEquals(listOf(
            Row("It Don't Mean A Thing", "Ella Fitzgerald, Duke Ellington", 194),
            // Python's round(): 180.5 goes to the even 180, as on the desktop.
            Row("Satin Doll", "Lorez Alexandria", 180),
        ), source.rows)
        assertEquals("jazz", source.name)
        assertFalse(source.capped)
    }

    @Test
    fun `quoted commas, doubled quotes and line breaks survive the csv`() {
        val text = "Track Name,Artist Name(s),Duration (ms)\r\n" +
            "\"Hello, \"\"World\"\"\",\"A; B\",\"1000\"\r\n" +
            "\"Two\nLines\",C,2000\r\n"
        assertEquals(listOf(
            Row("Hello, \"World\"", "A", 1),
            Row("Two\nLines", "C", 2),
        ), SpotifyImport.fromCsv(text).rows)
    }

    @Test
    fun `a csv with minutes and seconds and one without artists`() {
        assertEquals(listOf(Row("Fire", "Ain't No Limits", 192)),
            SpotifyImport.fromCsv("Title,Artist,Duration\nFire,Ain't No Limits,3:12\n").rows)
        try {
            SpotifyImport.fromCsv("Name,Plays\nx,1\n")
            fail("a CSV without artists must be refused")
        } catch (_: IllegalArgumentException) {
        }
    }

    @Test
    fun `version notes are not searched for`() {
        assertEquals("Hungry Like the Wolf", SpotifyImport.plainTitle("Hungry Like the Wolf - 2009 Remaster"))
        assertEquals("'Deed I Do", SpotifyImport.plainTitle("'Deed I Do - Remastered 1993"))
        assertEquals("Satin Doll", SpotifyImport.plainTitle("Satin Doll (Remastered)"))
        assertEquals("Paint It Black", SpotifyImport.plainTitle("Paint It Black - Mono Version"))
        assertEquals("Live and Let Die", SpotifyImport.plainTitle("Live and Let Die"))
    }

    @Test
    fun `and and ampersand and brackets are one song`() {
        assertEquals(SpotifyImport.songKey("Pride & Joy", "Stevie Ray Vaughan"),
            SpotifyImport.songKey("Pride and Joy", "Stevie Ray Vaughan"))
        assertEquals(SpotifyImport.songKey("(I'm Your) Hoochie Coochie Man", "Muddy Waters"),
            SpotifyImport.songKey("I'm Your Hoochie Coochie Man", "Muddy Waters"))
    }

    private val row = Row("Satin Doll", "Lorez Alexandria", 180)

    private fun r(title: String, artist: String, duration: Int, id: String = "aaaaaaaaaaa") =
        Hit(Track(id = id, title = title, artist = artist, duration = duration))

    @Test
    fun `the artist must match and the length picks the recording`() {
        assertNull(SpotifyImport.judge(row, r("Satin Doll", "Duke Ellington", 180)))
        assertEquals(Quality.EXACT to 10, SpotifyImport.judge(row, r("Satin Doll", "Lorez Alexandria", 190)))
        assertEquals(Quality.LOOSE to 50,
            SpotifyImport.judge(row, r("Satin Doll (Live)", "Lorez Alexandria", 230)))
        assertNull(SpotifyImport.judge(row, r("Satin Doll", "Lorez Alexandria", 400)))
        assertNull(SpotifyImport.judge(row, r("Something Else", "Lorez Alexandria", 180)))
    }

    @Test
    fun `the closest studio length wins over the first result`() {
        val results = listOf(
            r("Satin Doll (Live)", "Lorez Alexandria", 230, "live0000000"),
            r("Satin Doll", "Lorez Alexandria", 182, "studio00000"),
            r("Satin Doll", "Lorez Alexandria", 200, "other000000"),
        )
        val (track, quality) = SpotifyImport.best(row, results)
        assertEquals("studio00000", track?.track?.id)
        assertEquals(Quality.EXACT, quality)
        assertEquals(null to Quality.MISSING, SpotifyImport.best(row, emptyList()))
    }

    private class FakeApi(val answers: Map<Pair<String, String>, List<Hit>>) : SpotifyImport.Searcher {
        val queries = mutableListOf<Pair<String, String>>()
        override fun search(query: String, filter: String, limit: Int): List<Hit> {
            synchronized(queries) { queries.add(query to filter) }
            return answers[query to filter] ?: emptyList()
        }
    }

    @Test
    fun `matching a list marks repeats and falls back to videos`() {
        val rows = listOf(row, row.copy(title = "Satin Doll - Remastered"),
            Row("Rare Live Cut", "Small Band", 240))
        val api = FakeApi(mapOf(
            ("Lorez Alexandria Satin Doll" to "songs") to listOf(r("Satin Doll", "Lorez Alexandria", 181)),
            ("Small Band Rare Live Cut" to "videos") to listOf(r("Rare Live Cut", "Small Band", 245, "video000000")),
        ))
        for (parallel in listOf(1, 4)) {
            val seen = mutableListOf<Int>()
            val results = runBlocking {
                SpotifyImport.matchAll(api, rows, parallel) { done, _ -> synchronized(seen) { seen.add(done) } }
            }
            assertEquals(listOf(Quality.EXACT, Quality.DUPLICATE, Quality.EXACT), results.map { it.quality })
            assertEquals("video000000", results[2].track?.id)
            assertEquals(listOf("aaaaaaaaaaa", "video000000"), SpotifyImport.tracksOf(results).map { it.id })
            assertEquals(listOf(1, 2, 3), seen.sorted())
        }
        // The repeat is never looked up.
        assertFalse(api.queries.any { it.first.contains("Remaster") })
    }

    @Test
    fun `a failed lookup is a miss, marked, and does not sink the import`() {
        val api = SpotifyImport.Searcher { query, _, _ ->
            if (query.startsWith("Broken")) throw java.io.IOException("offline")
            listOf(r("Satin Doll", "Lorez Alexandria", 181))
        }
        val results = runBlocking {
            SpotifyImport.matchAll(api, listOf(Row("Song", "Broken", 100), row))
        }
        assertEquals(listOf(Quality.MISSING, Quality.EXACT), results.map { it.quality })
        assertTrue(results[0].failed)
    }

    @Test
    fun `loose matches are left out when asked`() {
        val results = listOf(
            SpotifyImport.Result(row, Track(id = "e", title = "x"), Quality.EXACT),
            SpotifyImport.Result(row, Track(id = "l", title = "x"), Quality.LOOSE),
            SpotifyImport.Result(row, Track(id = "e", title = "x"), Quality.EXACT),
        )
        assertEquals(listOf("e", "l"), SpotifyImport.tracksOf(results).map { it.id })
        assertEquals(listOf("e"), SpotifyImport.tracksOf(results, includeLoose = false).map { it.id })
    }

    @Test
    fun `the artists of a search row leave out the album, views and year`() {
        val song = lt.a777.muzika.sources.Innertube.Item(
            kind = "song", id = "x", title = "Satin Doll",
            subtitle = "Lorez Alexandria • Duke Ellington • Alexandria the Great • 1964",
            album = "Alexandria the Great")
        assertEquals("Lorez Alexandria, Duke Ellington", SpotifyImport.artistsOf(song))
        val video = song.copy(subtitle = "Small Band • 1.2M views", album = null)
        assertEquals("Small Band", SpotifyImport.artistsOf(video))
    }

    @Test
    fun `spotify artist separators become one form`() {
        assertEquals("Ella Fitzgerald, Duke Ellington", SpotifyImport.artists("Ella Fitzgerald,\u00a0Duke Ellington"))
        assertEquals("Ella Fitzgerald, Duke Ellington", SpotifyImport.artists("Ella Fitzgerald,Duke Ellington"))
        assertEquals("Simon & Garfunkel", SpotifyImport.artists("Simon & Garfunkel"))
    }
}
