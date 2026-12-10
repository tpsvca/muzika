package lt.a777.muzika.sources

import lt.a777.muzika.data.Track

/**
 * Merging playlists found in search into one of your own.
 *
 * Pure rules, the desktop's (`muzika/merge.py`); keep the two in step. Lists
 * are joined in the order they were picked, and a song that is in more than
 * one of them is kept once - the first time it appears. "The same song" is
 * the same track id, or the same title and main artist ("Song" and "Song
 * (Remastered)" by one band are one song; a cover by another band is not) -
 * which is [SongRadio.songKey], so the two features never disagree about it.
 */
object Merge {
    /**
     * The unnamed parts of different mixes are all "Part 1", "Part 2"...: they
     * are told apart by id only, never by name - otherwise the second mix
     * would lose every part the first one has.
     */
    private val UNNAMED_PART = Regex("^Part \\d+$")

    const val FALLBACK_NAME = "Merged playlist"

    /** "Blues Rock + Southern Rock", or "Blues Rock + 3 more" when long. */
    fun suggestedName(titles: List<String>, limit: Int = 60): String {
        val clean = titles.map { it.trim() }.filter { it.isNotEmpty() }
        if (clean.isEmpty()) return FALLBACK_NAME
        val joined = clean.joinToString(" + ")
        // Counted in characters as a person sees them, as Python counts them:
        // an emoji in a title is one, not the two UTF-16 units it takes here.
        if (joined.codePointCount(0, joined.length) <= limit || clean.size == 1) return joined
        return "${clean[0]} + ${clean.size - 1} more"
    }

    /** Every list's tracks, in order, each song once. Returns (tracks, repeats dropped). */
    fun combine(lists: List<List<Track>>): Pair<List<Track>, Int> {
        val out = ArrayList<Track>()
        val seenIds = HashSet<String>()
        val seenSongs = HashSet<Pair<String, String>>()
        var dropped = 0
        for (tracks in lists) {
            for (track in tracks) {
                if (track.id.isEmpty()) continue
                val key = if (UNNAMED_PART.matches(track.title)) "" to ""
                          else SongRadio.songKey(track)
                if (track.id in seenIds || (key.first.isNotEmpty() && key in seenSongs)) {
                    dropped++
                    continue
                }
                seenIds.add(track.id)
                if (key.first.isNotEmpty()) seenSongs.add(key)
                out.add(track)
            }
        }
        return out to dropped
    }
}
