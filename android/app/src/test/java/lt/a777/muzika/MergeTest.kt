package lt.a777.muzika

import lt.a777.muzika.data.Track
import lt.a777.muzika.sources.Merge
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * Merging playlists found in search into one of your own. The same cases as
 * the desktop's `test_merge.py`; keep the two in step.
 */
class MergeTest {

    private fun t(id: String, title: String, artist: String = "Band") =
        Track(id = id, title = title, artist = artist, duration = 200)

    private fun ids(tracks: List<Track>) = tracks.map { it.id }

    @Test fun listsAreJoinedInTheOrderPickedAndEachSongKeptOnce() {
        val blues = listOf(t("a0000000000", "Pride and Joy", "Stevie Ray Vaughan"),
            t("b0000000000", "Texas Flood", "Stevie Ray Vaughan"))
        val rock = listOf(t("c0000000000", "Tush", "ZZ Top"),
            t("b0000000000", "Texas Flood", "Stevie Ray Vaughan"),                 // same id
            t("d0000000000", "Pride and Joy (Remastered)", "Stevie Ray Vaughan"),  // same song
            t("e0000000000", "Pride and Joy", "Some Cover Band"))                  // a cover: kept
        val (tracks, dropped) = Merge.combine(listOf(blues, rock))
        assertEquals(listOf("a0000000000", "b0000000000", "c0000000000", "e0000000000"), ids(tracks))
        assertEquals(2, dropped)
    }

    @Test fun unnamedPartsOfDifferentMixesAreAllKept() {
        val one = listOf(t("H05hKwh7sfY#t=0", "Part 1", "Dark Country"),
            t("H05hKwh7sfY#t=177", "Part 2", "Dark Country"))
        val two = listOf(t("whrfFKBSP3I#t=0", "Part 1", "Dark Country"),
            t("H05hKwh7sfY#t=0", "Part 1", "Dark Country"))
        val (tracks, dropped) = Merge.combine(listOf(one, two))
        assertEquals(listOf("H05hKwh7sfY#t=0", "H05hKwh7sfY#t=177", "whrfFKBSP3I#t=0"), ids(tracks))
        assertEquals(1, dropped)
    }

    @Test fun tracksWithoutAnIdAreLeftOutAndEmptyListsAreFine() {
        val (tracks, dropped) = Merge.combine(listOf(emptyList(),
            listOf(Track(id = "", title = "x")), listOf(t("a0000000000", "One"))))
        assertEquals(listOf("a0000000000"), ids(tracks))
        assertEquals(0, dropped)
    }

    @Test fun theSuggestedNameListsThePlaylistsOrCountsThem() {
        assertEquals("Blues Rock + Southern Rock",
            Merge.suggestedName(listOf("Blues Rock", "Southern Rock")))
        assertEquals("A very long playlist name indeed + 2 more",
            Merge.suggestedName(listOf("A very long playlist name indeed",
                "Another long playlist name", "Third")))
        assertEquals("Merged playlist", Merge.suggestedName(emptyList()))
    }
}
