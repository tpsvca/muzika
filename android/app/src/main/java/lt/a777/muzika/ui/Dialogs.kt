package lt.a777.muzika.ui

import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import lt.a777.muzika.data.SplitStore
import lt.a777.muzika.data.Store
import lt.a777.muzika.data.Sync
import lt.a777.muzika.data.Track
import lt.a777.muzika.player.MuzikaPlayer

@Composable
fun NameDialog(
    title: String,
    initial: String,
    confirmLabel: String,
    onDismiss: () -> Unit,
    onConfirm: (String) -> Unit,
) {
    var text by remember { mutableStateOf(initial) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            OutlinedTextField(
                value = text, onValueChange = { text = it },
                singleLine = true, label = { Text("Name") }
            )
        },
        confirmButton = {
            TextButton(
                enabled = text.isNotBlank(),
                onClick = { onDismiss(); onConfirm(text.trim()) }
            ) { Text(confirmLabel) }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } }
    )
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun TrackMenu(
    track: Track,
    onDismiss: () -> Unit,
    toast: (String) -> Unit,
    onChanged: () -> Unit,
    removeFrom: PlaylistContext? = null,
) {
    var choosingPlaylist by remember { mutableStateOf(false) }
    var editingSongs by remember { mutableStateOf(false) }
    var favourite by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(track.id) {
        favourite = withContext(Dispatchers.IO) { Store.isFavourite(track.id) }
    }

    if (choosingPlaylist) {
        PlaylistPicker(
            tracks = listOf(track),
            onDismiss = { choosingPlaylist = false; onDismiss() },
            toast = toast,
            onChanged = onChanged,
        )
        return
    }
    if (editingSongs) {
        SplitEditSheet(lt.a777.muzika.sources.Splits.parentId(track),
            onDismiss = { editingSongs = false; onDismiss() }, toast = toast)
        return
    }

    ModalBottomSheet(onDismissRequest = onDismiss) {
        Column(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            ListItem(
                headlineContent = { Text(track.title) },
                supportingContent = { Text(track.artist) },
                leadingContent = { Cover(track.thumb, 48.dp) }
            )
            HorizontalDivider()
            ListItem(
                headlineContent = { Text("Play next") },
                leadingContent = { Icon(Icons.Filled.QueuePlayNext, null) },
                modifier = Modifier.clickable {
                    MuzikaPlayer.playNext(track); toast("Playing next"); onDismiss()
                }
            )
            ListItem(
                headlineContent = { Text("Add to queue") },
                leadingContent = { Icon(Icons.Filled.PlaylistAdd, null) },
                modifier = Modifier.clickable {
                    MuzikaPlayer.append(listOf(track)); toast("Added to queue"); onDismiss()
                }
            )
            ListItem(
                headlineContent = { Text("Add to playlist…") },
                leadingContent = { Icon(Icons.Filled.LibraryAdd, null) },
                modifier = Modifier.clickable { choosingPlaylist = true }
            )
            ListItem(
                headlineContent = {
                    Text(if (favourite) "Remove from favourites" else "Add to favourites")
                },
                leadingContent = {
                    Icon(if (favourite) Icons.Filled.Star else Icons.Filled.StarBorder, null)
                },
                modifier = Modifier.clickable {
                    scope.launch {
                        val state = withContext(Dispatchers.IO) {
                            Store.toggleFavourite(track).also { Sync.push() }
                        }
                        // A long video with known songs is kept as those songs.
                        if (state) SplitStore.followSaved(track)
                        toast(if (state) "Added to favourites" else "Removed from favourites")
                        onChanged(); onDismiss()
                    }
                }
            )
            // A song inside a long video: its name and where it starts and
            // ends can be corrected, and travel to the desktop.
            if (canEditSongs(track)) {
                ListItem(
                    headlineContent = { Text("Edit songs\u2026") },
                    leadingContent = { Icon(Icons.Filled.Edit, null) },
                    modifier = Modifier.clickable { editingSongs = true }
                )
            }
            // Only for your own playlists, and only when looking at the track
            // inside one. Taking a song out used to mean finding the Reorder
            // mode first, which is not where anyone looks to delete something.
            if (removeFrom != null) {
                HorizontalDivider()
                ListItem(
                    headlineContent = { Text("Remove from “${removeFrom.name}”") },
                    leadingContent = {
                        Icon(Icons.Filled.PlaylistRemove, null,
                            tint = MaterialTheme.colorScheme.error)
                    },
                    modifier = Modifier.clickable {
                        scope.launch {
                            withContext(Dispatchers.IO) {
                                Store.removeFromPlaylist(removeFrom.id, track.id)
                                Sync.push()
                            }
                            toast("Removed “${track.title}”")
                            onChanged(); onDismiss()
                        }
                    }
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PlaylistPicker(
    tracks: List<Track>,
    onDismiss: () -> Unit,
    toast: (String) -> Unit,
    onChanged: () -> Unit,
    /** Prefilled for "New playlist…" - a merge names its playlist after what went into it. */
    suggestedName: String = "",
    /** Said above the choices when what is being saved is not obvious ("Save 120 merged songs"). */
    heading: String? = null,
    /** A line under [heading]: what else is worth knowing before choosing. */
    note: String? = null,
) {
    var playlists by remember { mutableStateOf(emptyList<Store.Playlist>()) }
    var creating by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    LaunchedEffect(Unit) {
        playlists = withContext(Dispatchers.IO) { Store.playlists() }
    }

    fun addTo(id: Long, name: String) {
        scope.launch {
            // A long video is saved as its songs, once they are known.
            val saving = SplitStore.expand(tracks)
            val added = withContext(Dispatchers.IO) {
                Store.addManyToPlaylist(id, saving).also { Sync.push() }
            }
            // Long videos not looked inside yet are, now; once their songs
            // are known the playlist is rewritten to them (rewriteSaved).
            SplitStore.look(saving)
            val skipped = saving.size - added
            toast(
                when {
                    added == 0 -> "Already in “$name”"
                    skipped > 0 -> "Added $added to “$name” · $skipped already there"
                    added == 1 -> "Added to “$name”"
                    else -> "Added $added to “$name”"
                }
            )
            onChanged(); onDismiss()
        }
    }

    if (creating) {
        NameDialog("New playlist", suggestedName, "Create", onDismiss = { creating = false }) { name ->
            scope.launch {
                val id = withContext(Dispatchers.IO) { Store.createPlaylist(name) }
                addTo(id, name)
            }
        }
        return
    }

    ModalBottomSheet(onDismissRequest = onDismiss) {
        Column(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            if (heading != null) {
                Text(heading, style = MaterialTheme.typography.titleMedium,
                    modifier = Modifier.padding(horizontal = 16.dp))
                if (note != null) {
                    Text(note, style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 2.dp))
                }
                Spacer(Modifier.height(8.dp))
            }
            ListItem(
                headlineContent = { Text("New playlist…") },
                supportingContent = suggestedName.ifEmpty { null }?.let { { Text("“$it”") } },
                leadingContent = { Icon(Icons.Filled.Add, null) },
                modifier = Modifier.clickable { creating = true }
            )
            HorizontalDivider()
            LazyColumn(Modifier.heightIn(max = 380.dp)) {
                items(playlists, key = { it.id }) { playlist ->
                    ListItem(
                        headlineContent = { Text(playlist.name) },
                        supportingContent = { Text(songCount(playlist.count)) },
                        leadingContent = { Cover(playlist.thumb, 40.dp) },
                        modifier = Modifier.clickable { addTo(playlist.id, playlist.name) }
                    )
                }
            }
        }
    }
}
