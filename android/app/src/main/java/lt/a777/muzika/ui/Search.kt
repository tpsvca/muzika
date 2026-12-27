package lt.a777.muzika.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.lazy.grid.itemsIndexed
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import lt.a777.muzika.data.SplitStore
import lt.a777.muzika.data.Store
import lt.a777.muzika.data.Track
import lt.a777.muzika.player.AudioCache
import lt.a777.muzika.player.MuzikaPlayer
import lt.a777.muzika.sources.Innertube
import lt.a777.muzika.sources.Merge
import lt.a777.muzika.sources.Sources
import lt.a777.muzika.sources.Splits

private enum class Scope(val label: String, val filter: String?) {
    ALL("All", null),
    SONGS("Songs", Innertube.F_SONGS),
    ALBUMS("Albums", Innertube.F_ALBUMS),
    ARTISTS("Artists", Innertube.F_ARTISTS),
    PLAYLISTS("Playlists", Innertube.F_PLAYLISTS),
}

private class Results(
    val songs: Map<String, List<Track>> = emptyMap(),
    val cards: List<Innertube.Item> = emptyList(),
) {
    val isEmpty get() = songs.isEmpty() && cards.isEmpty()
}

/**
 * What the Search tab is showing, kept outside composition.
 *
 * Opening a result pushes a screen, and the root renders the tab only when
 * nothing is pushed - so Search leaves composition entirely and every
 * `remember` in it is discarded. Coming back showed an empty box and no
 * results, with the keyboard up, as though the search had never happened.
 * Holding it here means back returns to exactly the search you left.
 *
 * `searching` is deliberately not here: the coroutine running a search is tied
 * to composition and is cancelled on the way out, so a spinner restored on
 * return would never stop.
 */
private object SearchState {
    var query by mutableStateOf("")
    var scope by mutableStateOf(Scope.ALL)
    var submitted by mutableStateOf("")
    var results by mutableStateOf(Results())
    var offline by mutableStateOf(false)
    /** A search another screen wants run; see [searchFor]. */
    var asked by mutableStateOf<String?>(null)
    /**
     * Picking playlists and albums to merge into one of your own, and what
     * has been picked so far - in the order picked, which is the order their
     * songs go in. Kept here with the results, so the picks survive a look at
     * another filter: one from Playlists and one from Albums is a fair merge.
     */
    var merging by mutableStateOf(false)
    val picked = mutableStateListOf<Innertube.Item>()
}

/** Put words in the box and search for them as soon as the tab is shown. */
fun searchFor(words: String) { SearchState.query = words; SearchState.asked = words }

/** Lists that can go into a merge: the ones that are lists of songs. */
private fun mergeable(item: Innertube.Item) =
    item.kind == Innertube.PLAYLIST || item.kind == Innertube.ALBUM

private fun startPicking() { SearchState.merging = true }

private fun stopPicking() {
    SearchState.merging = false
    SearchState.picked.clear()
}

/** Pick or unpick. A long press outside picking starts it with this card picked. */
private fun togglePick(item: Innertube.Item) {
    val at = SearchState.picked.indexOfFirst { it.kind == item.kind && it.id == item.id }
    if (at < 0) SearchState.picked.add(item)
    else if (SearchState.merging) SearchState.picked.removeAt(at)
    SearchState.merging = true
}

private fun pickFor(item: Innertube.Item): CardPick? {
    if (!mergeable(item)) return null
    val at = SearchState.picked.indexOfFirst { it.kind == item.kind && it.id == item.id }
    return CardPick(SearchState.merging, if (at < 0) null else at + 1) { togglePick(item) }
}

/** The picked lists, read and joined: ready to be saved as one playlist. */
private class Merged(
    val tracks: List<Track>,
    val dropped: Int,
    val unreadable: List<String>,
    val name: String,
)

/**
 * Every song of one picked list, or null when it could not be read. A
 * playlist is read to its end (see [Innertube.playlist]); an album is one page.
 */
private fun readAll(item: Innertube.Item): List<Track>? = runCatching {
    when (item.kind) {
        Innertube.ALBUM -> Innertube.album(item.id)?.tracks
        else -> Innertube.playlist(item.id, everything = true)?.tracks
    }
}.getOrNull()

/**
 * Read the picked lists - four at a time, as the desktop does: enough to be
 * quick, few enough not to look like a flood - and join them. One list that
 * cannot be read does not sink the rest; it is named instead.
 */
private suspend fun gatherMerge(items: List<Innertube.Item>): Merged {
    val gate = Semaphore(4)
    val lists = withContext(Dispatchers.IO) {
        coroutineScope {
            items.map { item -> async { gate.withPermit { readAll(item) } } }.awaitAll()
        }
    }
    val unreadable = items.filterIndexed { n, _ -> lists[n] == null }.map { it.title }
    // Long videos nobody has looked inside yet are looked at now, four at a
    // time, and waited for (a few seconds at most): a merge is saved, so it
    // should hold the songs, not the hour-long videos. What the phone cannot
    // split itself goes to the desktop and is put in line when it answers.
    SplitStore.detectNow(lists.flatMap { it.orEmpty() })
    // A long video whose songs are known goes in as those songs - as saving
    // it anywhere does - before joining, so a song inside one list's mix and
    // the same song in another list are kept once, and the count said is the
    // count saved.
    val (tracks, dropped) = Merge.combine(lists.map { SplitStore.expand(it.orEmpty()) })
    return Merged(tracks, dropped, unreadable, Merge.suggestedName(items.map { it.title }))
}

/**
 * Work done in the background the moment results are on screen, so whatever
 * is tapped next plays at once:
 *
 * - long videos among the songs are looked inside (chapters, a tracklist in
 *   the description) - quietly: the desktop is only asked about one once it
 *   is played or saved;
 * - the first three songs have their streams resolved and their first
 *   seconds put on disk.
 *
 * A new search replaces both: what the last one started is dropped.
 */
private fun warmUp(found: Results) {
    val songs = found.songs.values.flatten()
    SplitStore.peek(songs)
    AudioCache.warmStarts(songs.filter { !Splits.isLong(it) }.take(3))
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SearchScreen(nav: Nav) {
    var searching by remember { mutableStateOf(false) }
    // How many lists a merge is reading (0 when none), and what it read.
    // Not in SearchState, for the reason `searching` is not.
    var gathering by remember { mutableIntStateOf(0) }
    var merged by remember { mutableStateOf<Merged?>(null) }
    val coroutines = rememberCoroutineScope()
    val keyboard = LocalSoftwareKeyboardController.current
    val focus = remember { FocusRequester() }

    fun run(term: String, within: Scope) {
        val clean = term.trim()
        if (clean.isEmpty()) return
        SearchState.submitted = clean
        searching = true
        keyboard?.hide()
        coroutines.launch {
            val found = withContext(Dispatchers.IO) {
                when (within) {
                    // "All" shows every kind at once, so every kind is fetched
                    // at once - six requests in sequence meant six latencies.
                    Scope.ALL -> coroutineScope {
                        val songs = async { Sources.searchAll(clean) }
                        val artists = async {
                            Innertube.search(clean, Innertube.F_ARTISTS).take(6)
                        }
                        val albums = async {
                            Innertube.search(clean, Innertube.F_ALBUMS).take(6)
                        }
                        val playlists = async {
                            Innertube.search(clean, Innertube.F_PLAYLISTS).take(6)
                        }
                        Results(
                            songs = songs.await(),
                            cards = artists.await() + albums.await() + playlists.await(),
                        )
                    }
                    Scope.SONGS -> Results(songs = Sources.searchAll(clean))
                    else -> Results(cards = Sources.searchCatalogue(clean, within.filter!!))
                }
            }
            SearchState.results = found
            searching = false
            warmUp(found)
            // Nothing found and the catalogue call failed is a dead network,
            // not an empty result - say so rather than showing a blank page.
            // This was declared and read but never actually set, so the
            // offline state could not appear at all.
            SearchState.offline = found.isEmpty && Innertube.lastCallFailed
            if (found.isEmpty && !SearchState.offline) nav.toast("Nothing found for “$clean”")
        }
    }

    fun merge() {
        val items = SearchState.picked.toList()
        if (items.size < 2) return
        stopPicking()
        gathering = items.size
        // When nothing could be read, the picks come back: trying again is
        // then one tap, not picking everything over.
        fun pickAgain() {
            SearchState.picked.clear(); SearchState.picked.addAll(items)
            SearchState.merging = true
        }
        coroutines.launch {
            val result = try {
                gatherMerge(items)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                gathering = 0
                pickAgain()
                nav.toast("Could not merge: ${e.message ?: "something went wrong"}")
                return@launch
            }
            gathering = 0
            val unread = result.unreadable.joinToString(", ") { "“$it”" }
            when {
                result.tracks.isEmpty() && result.unreadable.isNotEmpty() -> {
                    pickAgain()
                    nav.toast("Could not read $unread. Check the connection and try again.")
                }
                result.tracks.isEmpty() -> nav.toast("Those lists have no songs to merge")
                else -> {
                    nav.toast(listOfNotNull(
                        songCount(result.tracks.size),
                        if (result.dropped > 0) "${result.dropped} in more than one list, kept once" else null,
                        if (unread.isNotEmpty()) "could not read $unread" else null,
                    ).joinToString(" · "))
                    merged = result
                }
            }
        }
    }

    var heard by remember { mutableStateOf(emptyList<Track>()) }
    LaunchedEffect(Recogniser.version) {
        heard = withContext(Dispatchers.IO) { Store.recognised() }
    }

    // Back leaves picking before it leaves the tab.
    BackHandler(enabled = SearchState.merging) { stopPicking() }

    Column(Modifier.fillMaxSize()) {
        OutlinedTextField(
            value = SearchState.query,
            onValueChange = { SearchState.query = it },
            placeholder = { Text("Songs, albums, artists, playlists") },
            leadingIcon = { Icon(Icons.Rounded.Search, null) },
            trailingIcon = {
                if (SearchState.query.isNotEmpty()) {
                    IconButton(onClick = {
                        SearchState.query = ""; SearchState.results = Results()
                        SearchState.submitted = ""; stopPicking()
                    }) {
                        Icon(Icons.Rounded.Close, "Clear")
                    }
                } else {
                    IconButton(onClick = { Recogniser.open() }) {
                        Icon(Icons.Rounded.Mic, "Identify a song",
                            tint = MaterialTheme.colorScheme.primary)
                    }
                }
            },
            singleLine = true,
            shape = MaterialTheme.shapes.extraLarge,
            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
            keyboardActions = KeyboardActions(onSearch = { run(SearchState.query, SearchState.scope) }),
            modifier = Modifier.fillMaxWidth()
                .padding(horizontal = 16.dp, vertical = 10.dp)
                .focusRequester(focus),
        )

        // Filters stay visible so the same words can be re-run over another kind.
        Row(
            Modifier.fillMaxWidth()
                .horizontalScroll(rememberScrollState())
                .padding(horizontal = 16.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Scope.entries.forEach { entry ->
                FilterChip(
                    selected = SearchState.scope == entry,
                    onClick = {
                        SearchState.scope = entry
                        if (SearchState.submitted.isNotEmpty()) run(SearchState.submitted, entry)
                    },
                    label = { Text(entry.label) },
                )
            }
        }

        if (searching) LinearProgressIndicator(Modifier.fillMaxWidth().padding(top = 8.dp))
        if (gathering > 0) {
            GatheringBar(gathering)
        } else if (SearchState.merging) {
            PickingBar(SearchState.picked.size, onCancel = ::stopPicking, onMerge = ::merge)
        }

        when {
            SearchState.submitted.isEmpty() && heard.isNotEmpty() ->
                RecognisedList(heard, nav) { heard = emptyList() }
            SearchState.submitted.isEmpty() -> EmptyState(
                Icons.Rounded.Search, "Search everything",
                "YouTube Music, SoundCloud and Bandcamp at once. No account needed."
            )
            // An empty list and a dead connection look identical otherwise.
            SearchState.offline -> EmptyState(
                Icons.Rounded.CloudOff, "No connection",
                "Muzika could not reach the music services. Check your network "
                    + "and try again.",
                "Retry",
            ) { run(SearchState.submitted, SearchState.scope) }
            SearchState.scope == Scope.ALL || SearchState.scope == Scope.SONGS ->
                SongResults(SearchState.results, SearchState.scope == Scope.ALL, nav)
            else -> CardResults(SearchState.results.cards, nav)
        }
    }

    LaunchedEffect(Unit) {
        // With songs to show, the keyboard would only cover them.
        val any = withContext(Dispatchers.IO) { Store.recognised(1) }.isNotEmpty()
        if (!any && !Recogniser.visible && SearchState.asked == null &&
            SearchState.submitted.isEmpty()) runCatching { focus.requestFocus() }
    }
    LaunchedEffect(SearchState.asked) {
        SearchState.asked?.let { SearchState.asked = null; SearchState.scope = Scope.ALL; run(it, Scope.ALL) }
    }

    merged?.let { result ->
        // Saving is the ordinary add-to-playlist: songs of long videos, the
        // "already there" count, and the push to the sync folder all as usual.
        PlaylistPicker(
            tracks = result.tracks,
            onDismiss = { merged = null },
            toast = nav.toast,
            onChanged = nav.changed,
            suggestedName = result.name,
            heading = "Save ${songCount(result.tracks.size).replace(" song", " merged song")}",
            note = listOfNotNull(
                if (result.dropped > 0) "${result.dropped} in more than one list, kept once" else null,
                if (result.unreadable.isNotEmpty())
                    "Could not read ${result.unreadable.joinToString(", ") { "“$it”" }}" else null,
            ).joinToString(" · ").ifEmpty { null },
        )
    }
}

/** Songs found by listening, newest first, until there is a search to show. */
@Composable
private fun RecognisedList(heard: List<Track>, nav: Nav, onCleared: () -> Unit) {
    val scope = rememberCoroutineScope()
    LazyColumn(Modifier.fillMaxSize()) {
        item {
            Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 4.dp, top = 8.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Text("Recognised", style = MaterialTheme.typography.titleLarge,
                    modifier = Modifier.weight(1f))
                IconButton(onClick = {
                    scope.launch {
                        withContext(Dispatchers.IO) { Store.clearRecognised() }
                        onCleared()
                    }
                }) { Icon(Icons.Rounded.DeleteSweep, "Clear recognised songs") }
            }
        }
        itemsIndexed(heard, key = { _, track -> track.id }) { index, track ->
            SongRow(track, onPlay = { MuzikaPlayer.setQueue(heard, index, null, "recognised") },
                onMenu = { nav.openMenu(track, null) })
        }
    }
}

/** Shown while picking: how many, and the two ways out. */
@Composable
private fun PickingBar(count: Int, onCancel: () -> Unit, onMerge: () -> Unit) {
    Surface(
        color = MaterialTheme.colorScheme.secondaryContainer,
        shape = MaterialTheme.shapes.large,
        modifier = Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 10.dp),
    ) {
        Row(
            Modifier.padding(start = 16.dp, end = 8.dp, top = 6.dp, bottom = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text(
                    when (count) {
                        0 -> "Pick playlists and albums"
                        1 -> "1 picked · pick one more"
                        else -> "$count picked"
                    },
                    style = MaterialTheme.typography.titleSmall,
                )
                Text("Their songs go in the order you pick them",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSecondaryContainer.copy(alpha = 0.75f))
            }
            TextButton(onClick = onCancel) { Text("Cancel") }
            Button(onClick = onMerge, enabled = count >= 2) {
                Icon(Icons.Rounded.Merge, null, Modifier.size(18.dp))
                Spacer(Modifier.width(6.dp))
                Text(if (count >= 2) "Merge $count" else "Merge")
            }
        }
    }
}

/** While a merge reads its lists, which for long playlists takes a moment. */
@Composable
private fun GatheringBar(lists: Int) {
    Row(
        Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        CircularProgressIndicator(Modifier.size(20.dp), strokeWidth = 2.dp)
        Spacer(Modifier.width(12.dp))
        Text("Gathering the songs of $lists lists…",
            style = MaterialTheme.typography.bodyMedium)
    }
}

/** The way into picking, where there is something to pick. */
@Composable
private fun MergeAction(onClick: () -> Unit) {
    TextButton(onClick = onClick) {
        Icon(Icons.Rounded.Merge, null, Modifier.size(18.dp))
        Spacer(Modifier.width(6.dp))
        Text("Merge…")
    }
}

@Composable
private fun SongResults(results: Results, withCards: Boolean, nav: Nav) {
    LazyColumn(Modifier.fillMaxSize()) {
        if (withCards && results.cards.isNotEmpty()) {
            val byKind = results.cards.groupBy { it.kind }
            listOf(
                Innertube.ARTIST to "Artists",
                Innertube.ALBUM to "Albums",
                Innertube.PLAYLIST to "Playlists",
            ).forEach { (kind, label) ->
                val items = byKind[kind].orEmpty()
                if (items.isNotEmpty()) {
                    item(key = "cards-$kind") {
                        val canMerge = kind != Innertube.ARTIST && !SearchState.merging
                        SectionHeader(label,
                            actionLabel = if (canMerge) "Merge…" else null,
                            onAction = if (canMerge) ::startPicking else null)
                        Carousel(items, key = { it.id }) { item ->
                            CatalogueCard(item, nav, size = if (kind == Innertube.ARTIST)
                                132.dp else 156.dp, pick = pickFor(item))
                        }
                    }
                }
            }
        }
        results.songs.forEach { (source, tracks) ->
            item(key = "head-$source") {
                SectionHeader(
                    if (results.songs.size == 1) "Songs"
                    else "Songs on ${Sources.LABELS[source] ?: source}",
                    actionLabel = "Shuffle",
                    onAction = { MuzikaPlayer.setQueue(tracks, null, true, "search:$source") },
                )
            }
            itemsIndexed(tracks, key = { index, t -> "$source-$index-${t.id}" }) { _, track ->
                SongRow(track,
                    onPlay = {
                        MuzikaPlayer.setQueue(tracks, tracks.indexOf(track), false, "search:$source")
                    },
                    onMenu = { nav.openMenu(track, null) })
            }
        }
        item { Spacer(Modifier.height(24.dp)) }
    }
}

@Composable
private fun CardResults(items: List<Innertube.Item>, nav: Nav) {
    if (items.isEmpty()) {
        EmptyState(Icons.Rounded.SearchOff, "Nothing found", "Try different words.")
        return
    }
    LazyVerticalGrid(
        columns = GridCells.Adaptive(minSize = 150.dp),
        contentPadding = PaddingValues(horizontal = 8.dp, vertical = 10.dp),
        modifier = Modifier.fillMaxSize(),
    ) {
        // Always there, empty while picking: an item that came and went would
        // leave the grid anchored below it, with "Merge…" scrolled out of view
        // after every merge.
        item(key = "merge-action", span = { GridItemSpan(maxLineSpan) }) {
            if (!SearchState.merging && items.count(::mergeable) >= 2) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                    MergeAction(::startPicking)
                }
            }
        }
        itemsIndexed(items, key = { index, item -> "$index-${item.id}" }) { _, item ->
            CatalogueCard(item, nav, pick = pickFor(item))
        }
        item(span = { GridItemSpan(maxLineSpan) }) { Spacer(Modifier.height(24.dp)) }
    }
}
