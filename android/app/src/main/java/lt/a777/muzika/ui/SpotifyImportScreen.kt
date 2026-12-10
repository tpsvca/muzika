package lt.a777.muzika.ui

import android.content.Context
import android.net.Uri
import android.provider.OpenableColumns
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import lt.a777.muzika.data.SplitStore
import lt.a777.muzika.data.Store
import lt.a777.muzika.data.Sync
import lt.a777.muzika.sources.SpotifyImport
import lt.a777.muzika.sources.SpotifyImport.Quality

/**
 * "Import from Spotify": a playlist shared from Spotify's Share sheet, a
 * pasted link, or an Exportify CSV for one longer than the 100 songs Spotify
 * shows other apps. Every song is looked up on YouTube Music; what was found,
 * found loosely and not found is shown before anything is saved.
 *
 * The state lives here rather than in the composable, so a rotation (which
 * recreates the activity) or the app going to the background does not lose a
 * lookup halfway through 100 songs. The desktop's dialog is `import_ui.py`.
 */
object SpotifyImporter {
    enum class Phase { IDLE, READING, READY, MATCHING, RESULTS, SAVING }

    /** How many songs are looked up at once. */
    private const val PARALLEL = 4

    var visible by mutableStateOf(false); private set
    var link by mutableStateOf("")
    var phase by mutableStateOf(Phase.IDLE); private set
    var error by mutableStateOf<String?>(null); private set
    var source by mutableStateOf<SpotifyImport.Source?>(null); private set
    var name by mutableStateOf("")
    var done by mutableIntStateOf(0); private set
    var results by mutableStateOf<List<SpotifyImport.Result>>(emptyList()); private set
    var includeLoose by mutableStateOf(true)

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var job: Job? = null

    /**
     * Opens the screen; a playlist or album link in [text] is read at once.
     * [shared] is text another app sent, which gets an answer even if empty.
     */
    fun open(text: String = "", shared: Boolean = false) {
        job?.cancel()
        reset()
        visible = true
        link = SpotifyImport.parseLink(text)?.let { (kind, id) -> "https://open.spotify.com/$kind/$id" }
            ?: text.trim()
        if (text.isBlank()) { if (shared) error = notALink(text); return }
        if (SpotifyImport.parseLink(text) != null) readLink() else error = notALink(text)
    }

    fun close() {
        job?.cancel()
        reset()
        visible = false
    }

    private fun reset() {
        phase = Phase.IDLE; error = null; source = null; name = ""
        done = 0; results = emptyList(); includeLoose = true
        ExpandState.open.clear()
    }

    private fun notALink(text: String): String =
        if (SpotifyImport.mentionsSpotify(text))
            "That Spotify link is not a playlist or an album. Open the playlist in Spotify, " +
                "then ⋯ → Share, and choose Muzika or copy the link."
        else "Muzika imports Spotify playlists and albums, and what was shared has no " +
            "Spotify playlist or album link in it."

    fun readLink() {
        val text = link.trim()
        if (SpotifyImport.parseLink(text) == null) { error = notALink(text); return }
        error = null
        phase = Phase.READING
        job?.cancel()
        job = scope.launch {
            try {
                gotSource(withContext(Dispatchers.IO) { SpotifyImport.fromLink(text) })
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                phase = Phase.IDLE
                error = "Could not read it: ${e.message ?: "no connection"}"
            }
        }
    }

    fun readCsv(context: Context, uri: Uri) {
        error = null
        phase = Phase.READING
        job?.cancel()
        job = scope.launch {
            try {
                gotSource(withContext(Dispatchers.IO) {
                    val resolver = context.contentResolver
                    val fileName = resolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME),
                        null, null, null)?.use { c -> if (c.moveToFirst()) c.getString(0) else null }
                    val text = resolver.openInputStream(uri)?.use { it.readBytes().decodeToString() }
                        ?: throw IllegalStateException("the file could not be opened")
                    val stem = fileName?.substringBeforeLast('.')?.replace('_', ' ')?.trim()
                    SpotifyImport.fromCsv(text, stem?.ifEmpty { null } ?: "Spotify playlist")
                })
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                phase = Phase.IDLE
                error = "Could not read the file: ${e.message ?: e.javaClass.simpleName}"
            }
        }
    }

    private fun gotSource(found: SpotifyImport.Source) {
        if (found.rows.isEmpty()) {
            phase = Phase.IDLE
            error = "The playlist is empty, or Spotify did not list its songs."
            return
        }
        source = found
        name = found.name
        phase = Phase.READY
    }

    fun find() {
        val rows = source?.rows ?: return
        error = null
        done = 0
        phase = Phase.MATCHING
        job?.cancel()
        job = scope.launch {
            try {
                val found = SpotifyImport.matchAll(SpotifyImport.youtubeMusic, rows, PARALLEL) { n, _ ->
                    // Called from the lookup threads; counted on the main one.
                    scope.launch { done = maxOf(done, n) }
                }
                results = found
                phase = Phase.RESULTS
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                phase = Phase.READY
                error = "Lookup failed: ${e.message ?: e.javaClass.simpleName}"
            }
        }
    }

    /** Looks up again only the rows whose lookup the network broke. */
    fun retryFailed() {
        val failed = results.withIndex().filter { it.value.failed }
        if (failed.isEmpty()) return
        error = null
        job?.cancel()
        job = scope.launch {
            phase = Phase.MATCHING
            done = results.size - failed.size
            try {
                // Each was the first of its song, so no repeats among them.
                val again = SpotifyImport.matchAll(SpotifyImport.youtubeMusic,
                    failed.map { it.value.row }, 2) { _, _ -> scope.launch { done++ } }
                results = results.toMutableList().also { list ->
                    failed.forEachIndexed { n, (index, _) -> list[index] = again[n] }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                error = "Lookup failed: ${e.message ?: e.javaClass.simpleName}"
            }
            phase = Phase.RESULTS
        }
    }

    /** Stops the lookup: back to the list as read, or to the results it was retrying. */
    fun cancelFind() {
        job?.cancel()
        phase = when {
            results.isNotEmpty() -> Phase.RESULTS   // a retry of the failed ones
            source != null -> Phase.READY
            else -> Phase.IDLE
        }
    }

    fun startOver() {
        job?.cancel()
        val keep = link
        reset()
        link = keep
    }

    /**
     * Playlists sync by name, so a playlist that already has this name gets the
     * new songs added rather than a second one of the same name being made.
     */
    fun save(onSaved: (Store.Playlist, added: Int, existed: Boolean) -> Unit) {
        val chosen = name.trim().ifEmpty { source?.name ?: "Spotify playlist" }
        // Saved as every other list is: a long video as its songs.
        val tracks = SplitStore.expand(SpotifyImport.tracksOf(results, includeLoose))
        phase = Phase.SAVING
        job = scope.launch {
            try {
                val (playlist, added, existed) = withContext(Dispatchers.IO) {
                    val existing = sameName(chosen)
                    val id = existing?.id ?: Store.createPlaylist(chosen)
                    val added = Store.addManyToPlaylist(id, tracks)
                    SplitStore.look(tracks)
                    // Out to muzika-library.json, so the desktop gets it too.
                    runCatching { Sync.push() }
                    Triple(Store.playlists().first { it.id == id }, added, existing != null)
                }
                job = null
                close()
                onSaved(playlist, added, existed)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                phase = Phase.RESULTS
                error = "Could not save: ${e.message ?: e.javaClass.simpleName}"
            }
        }
    }

    fun sameName(name: String): Store.Playlist? =
        Store.playlists().firstOrNull { it.name.trim().equals(name.trim(), ignoreCase = true) }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SpotifyImportScreen(nav: Nav) {
    val model = SpotifyImporter
    val context = LocalContext.current
    val keyboard = LocalSoftwareKeyboardController.current
    val clipboard = LocalClipboardManager.current
    val pickCsv = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        if (uri != null) model.readCsv(context.applicationContext, uri)
    }

    BackHandler {
        when (model.phase) {
            SpotifyImporter.Phase.MATCHING -> model.cancelFind()
            SpotifyImporter.Phase.SAVING -> Unit
            else -> model.close()
        }
    }

    Surface(Modifier.fillMaxSize()) {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = { Text("Import from Spotify") },
                    navigationIcon = {
                        IconButton(onClick = { model.close() }) {
                            Icon(Icons.Rounded.Close, "Close")
                        }
                    },
                )
            }
        ) { padding ->
            LazyColumn(
                Modifier.padding(padding).fillMaxSize(),
                contentPadding = PaddingValues(start = 20.dp, end = 20.dp, bottom = 32.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                val phase = model.phase
                if (phase == SpotifyImporter.Phase.IDLE || phase == SpotifyImporter.Phase.READING) {
                    item {
                        Text(
                            "In Spotify, open a playlist or album, then ⋯ → Share and choose " +
                                "Muzika - or copy the link and paste it here. Spotify shows other " +
                                "apps the first 100 songs; for a longer playlist export a CSV at " +
                                "exportify.net and choose it below.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    item {
                        OutlinedTextField(
                            value = model.link,
                            onValueChange = { model.link = it },
                            label = { Text("Spotify link") },
                            placeholder = { Text("https://open.spotify.com/playlist/…") },
                            singleLine = true,
                            enabled = phase == SpotifyImporter.Phase.IDLE,
                            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Go),
                            keyboardActions = KeyboardActions(onGo = { keyboard?.hide(); model.readLink() }),
                            trailingIcon = {
                                IconButton(onClick = {
                                    clipboard.getText()?.text?.let { model.link = it.trim() }
                                }) { Icon(Icons.Rounded.ContentPaste, "Paste") }
                            },
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    item {
                        Row(horizontalArrangement = Arrangement.spacedBy(12.dp),
                            verticalAlignment = Alignment.CenterVertically) {
                            Button(
                                onClick = { keyboard?.hide(); model.readLink() },
                                enabled = phase == SpotifyImporter.Phase.IDLE && model.link.isNotBlank(),
                            ) { Text("Read the playlist") }
                            OutlinedButton(
                                onClick = {
                                    pickCsv.launch(arrayOf("text/csv", "text/comma-separated-values", "*/*"))
                                },
                                enabled = phase == SpotifyImporter.Phase.IDLE,
                            ) {
                                Icon(Icons.Rounded.Description, null, Modifier.size(18.dp))
                                Spacer(Modifier.width(8.dp)); Text("CSV file…")
                            }
                        }
                    }
                }
                model.error?.let { message ->
                    item {
                        Text(message, color = MaterialTheme.colorScheme.error,
                            style = MaterialTheme.typography.bodyMedium)
                    }
                }
                when (phase) {
                    SpotifyImporter.Phase.IDLE -> Unit
                    SpotifyImporter.Phase.READING -> item {
                        Busy("Reading the playlist…", null)
                    }
                    SpotifyImporter.Phase.READY -> readyItems(model)
                    SpotifyImporter.Phase.MATCHING -> item {
                        val total = model.source?.rows?.size ?: 0
                        Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                            Text(model.name, style = MaterialTheme.typography.titleLarge,
                                fontWeight = FontWeight.Bold)
                            Busy("Looking up ${model.done} of $total on YouTube Music…",
                                if (total > 0) model.done.toFloat() / total else 0f)
                            OutlinedButton(onClick = { model.cancelFind() }) { Text("Cancel") }
                        }
                    }
                    SpotifyImporter.Phase.RESULTS, SpotifyImporter.Phase.SAVING ->
                        resultItems(model) { playlist, added, existed ->
                            nav.changed()
                            nav.toast(
                                if (existed) "${songCount(added)} added to “${playlist.name}”"
                                else "${songCount(added)} saved to “${playlist.name}”"
                            )
                            nav.goTo(Tab.LIBRARY)
                            nav.push(Dest.LocalPlaylist(playlist))
                        }
                }
            }
        }
    }
}

@Composable
private fun Busy(message: String, fraction: Float?) {
    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(message, style = MaterialTheme.typography.bodyMedium)
        if (fraction == null) LinearProgressIndicator(Modifier.fillMaxWidth())
        else LinearProgressIndicator(progress = { fraction.coerceIn(0f, 1f) },
            modifier = Modifier.fillMaxWidth())
    }
}

private fun LazyListScope.readyItems(model: SpotifyImporter) {
    val source = model.source ?: return
    item {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("${songCount(source.rows.size)} to look up",
                style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
            if (source.capped) CappedNote()
            OutlinedTextField(
                value = model.name, onValueChange = { model.name = it },
                label = { Text("Save as playlist") }, singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                Button(onClick = { model.find() }) {
                    Icon(Icons.Rounded.Search, null, Modifier.size(18.dp))
                    Spacer(Modifier.width(8.dp)); Text("Find the songs")
                }
                TextButton(onClick = { model.startOver() }) { Text("Another playlist") }
            }
        }
    }
    item { SectionLabel("Songs") }
    items(source.rows.take(200)) { row -> RowLine(row.title, row.artist) }
    if (source.rows.size > 200) item { RowLine("… and ${source.rows.size - 200} more", "") }
}

@Composable
private fun CappedNote() {
    Card(colors = CardDefaults.cardColors(
        containerColor = MaterialTheme.colorScheme.secondaryContainer)) {
        Row(Modifier.padding(14.dp), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Icon(Icons.Rounded.Info, null)
            Text(
                "Spotify only shows the first 100 songs of a playlist to other apps. To import " +
                    "all of it, export the playlist as a CSV at exportify.net and choose that " +
                    "file here instead.",
                style = MaterialTheme.typography.bodyMedium,
            )
        }
    }
}

private fun LazyListScope.resultItems(
    model: SpotifyImporter,
    onSaved: (Store.Playlist, Int, Boolean) -> Unit,
) {
    val results = model.results
    val by = Quality.entries.associateWith { q -> results.filter { it.quality == q } }
    val exact = by.getValue(Quality.EXACT)
    val loose = by.getValue(Quality.LOOSE)
    val missing = by.getValue(Quality.MISSING)
    val repeats = by.getValue(Quality.DUPLICATE)
    val failed = missing.count { it.failed }
    item {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Text("${exact.size + loose.size} of ${results.size} found",
                style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
            Text(
                "Found means the artist matches and the length is within 25 s of Spotify's. " +
                    "Loose means within a minute: possibly another recording. Songs not found " +
                    "are left out rather than replaced by something close.",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                Stat("Found", exact.size, MaterialTheme.colorScheme.primary, Modifier.weight(1f))
                Stat("Loose", loose.size, MaterialTheme.colorScheme.tertiary, Modifier.weight(1f))
                Stat("Not found", missing.size, MaterialTheme.colorScheme.error, Modifier.weight(1f))
                Stat("Repeats", repeats.size, MaterialTheme.colorScheme.onSurfaceVariant,
                    Modifier.weight(1f))
            }
            if (model.source?.capped == true) CappedNote()
            if (failed > 0) {
                Text("$failed lookup${if (failed == 1) "" else "s"} got no answer from " +
                    "YouTube Music, so ${if (failed == 1) "it is" else "they are"} counted as not found.",
                    color = MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium)
                OutlinedButton(onClick = { model.retryFailed() }) {
                    Icon(Icons.Rounded.Refresh, null, Modifier.size(18.dp))
                    Spacer(Modifier.width(8.dp)); Text("Look ${if (failed == 1) "it" else "them"} up again")
                }
            }
        }
    }
    expandable("found", "Found", exact) { it.track?.let { t -> "→ ${t.title} · ${t.artist}" } }
    expandable("loose", "Loose matches", loose) { it.track?.let { t ->
        "→ ${t.title} · ${formatDuration(t.duration)} (Spotify ${formatDuration(it.row.duration)})" } }
    expandable("missing", "Not found - left out", missing) { null }
    expandable("repeats", "Repeats - kept once", repeats) { null }
    item {
        var existing by remember { mutableStateOf<Store.Playlist?>(null) }
        LaunchedEffect(model.name) {
            existing = withContext(Dispatchers.IO) { SpotifyImporter.sameName(model.name) }
        }
        val saving = model.phase == SpotifyImporter.Phase.SAVING
        val count = SpotifyImport.tracksOf(results, model.includeLoose).size
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            ListItem(
                headlineContent = { Text("Include loose matches") },
                supportingContent = { Text("${songCount(loose.size)} within a minute of Spotify's length") },
                trailingContent = {
                    Switch(checked = model.includeLoose, enabled = loose.isNotEmpty() && !saving,
                        onCheckedChange = { model.includeLoose = it })
                },
                modifier = Modifier.clickable(enabled = loose.isNotEmpty() && !saving) {
                    model.includeLoose = !model.includeLoose
                },
            )
            OutlinedTextField(
                value = model.name, onValueChange = { model.name = it },
                label = { Text("Playlist name") }, singleLine = true, enabled = !saving,
                modifier = Modifier.fillMaxWidth(),
            )
            val target = model.name.trim().ifEmpty { model.source?.name ?: "Spotify playlist" }
            existing?.let {
                Text("You already have “${it.name}” (${songCount(it.count)}). Only songs not " +
                    "already in it are added.",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Row(horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalAlignment = Alignment.CenterVertically) {
                Button(
                    onClick = { model.save(onSaved) },
                    enabled = count > 0 && !saving,
                    modifier = Modifier.weight(1f, fill = false),
                ) {
                    Text(
                        if (existing != null) "Add to “${existing!!.name}”"
                        else "Create “$target”",
                        maxLines = 1, overflow = TextOverflow.Ellipsis,
                    )
                }
                if (saving) CircularProgressIndicator(Modifier.size(24.dp), strokeWidth = 2.dp)
                else TextButton(onClick = { model.startOver() }) { Text("Start over") }
            }
            Text("${songCount(count)} will be saved. The playlist syncs to the desktop " +
                "with the rest of the library.",
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

@Composable
private fun Stat(label: String, value: Int, colour: Color, modifier: Modifier) {
    Card(modifier) {
        Column(Modifier.fillMaxWidth().padding(vertical = 10.dp, horizontal = 6.dp),
            horizontalAlignment = Alignment.CenterHorizontally) {
            Text("$value", style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold, color = colour)
            Text(label, style = MaterialTheme.typography.labelSmall, maxLines = 1,
                overflow = TextOverflow.Ellipsis)
        }
    }
}

/** A collapsible list of rows; remembers whether it is open across recompositions. */
private fun LazyListScope.expandable(
    key: String,
    label: String,
    results: List<SpotifyImport.Result>,
    detail: (SpotifyImport.Result) -> String?,
) {
    if (results.isEmpty()) return
    item(key = "h-$key") {
        val open = ExpandState.open[key] == true
        ListItem(
            headlineContent = { Text("$label: ${results.size}", fontWeight = FontWeight.Medium) },
            trailingContent = {
                Icon(if (open) Icons.Rounded.ExpandLess else Icons.Rounded.ExpandMore,
                    if (open) "Collapse" else "Expand")
            },
            modifier = Modifier.clickable { ExpandState.open[key] = !open },
        )
    }
    if (ExpandState.open[key] == true) {
        items(results.size, key = { "r-$key-$it" }) { n ->
            val result = results[n]
            RowLine(result.row.title, result.row.artist, detail(result))
        }
    }
}

private object ExpandState {
    val open = mutableStateMapOf<String, Boolean>()
}

@Composable
private fun SectionLabel(text: String) {
    Text(text, style = MaterialTheme.typography.titleSmall, fontWeight = FontWeight.Bold,
        color = MaterialTheme.colorScheme.primary)
}

@Composable
private fun RowLine(title: String, artist: String, detail: String? = null) {
    Column(Modifier.fillMaxWidth().padding(start = 4.dp)) {
        Text(title, style = MaterialTheme.typography.bodyLarge, maxLines = 1,
            overflow = TextOverflow.Ellipsis)
        if (artist.isNotEmpty()) {
            Text(artist, style = MaterialTheme.typography.bodySmall, maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
        if (detail != null) {
            Text(detail, style = MaterialTheme.typography.bodySmall, maxLines = 2,
                overflow = TextOverflow.Ellipsis, color = MaterialTheme.colorScheme.tertiary)
        }
    }
}
