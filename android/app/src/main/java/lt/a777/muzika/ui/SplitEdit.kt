package lt.a777.muzika.ui

import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import lt.a777.muzika.data.SplitStore
import lt.a777.muzika.data.Track
import lt.a777.muzika.player.MuzikaPlayer
import lt.a777.muzika.sources.Splits

/**
 * A list as it is shown: every long video whose songs are known replaced by
 * those songs (decision D2), re-rendered when songs arrive, and every long
 * video not looked at yet queued for a look.
 */
@Composable
fun rememberSongs(tracks: List<Track>): List<Track> {
    LaunchedEffect(tracks) { SplitStore.look(tracks) }
    val version = SplitStore.version
    return remember(tracks, version) { SplitStore.expand(tracks) }
}

/** Whether a track's ⋮ menu offers "Edit songs…": a song inside a video, or a video found to be one song. */
fun canEditSongs(track: Track): Boolean =
    Splits.segmentOf(track) != null || SplitStore.entry(track.id)?.status == Splits.NONE

private val METHOD_LABEL = mapOf(
    Splits.CHAPTERS to "from the video's chapters",
    Splits.DESCRIPTION to "from the tracklist in the description",
    Splits.ALBUM to "from the album's track lengths",
    Splits.SILENCE to "from the silences between songs",
    Splits.EDITED to "corrected by you",
)

/** 0:00, 2:57, 1:02:03 - a spot in a video, where zero is a real answer. */
private fun clock(ms: Long): String {
    val total = (ms / 1000).toInt()
    val h = total / 3600
    val m = total % 3600 / 60
    val s = total % 60
    return if (h > 0) "%d:%02d:%02d".format(h, m, s) else "%d:%02d".format(m, s)
}

/**
 * Correcting the songs found inside a long video: rename, join with the next,
 * split here, or start over.
 *
 * Detection is never perfect - a pause inside a song looks like a gap between
 * two, and two crossfaded songs look like one. Every correction is stored as
 * an edit, which detection never overwrites, and travels to the desktop with
 * the rest of muzika-splits.json. Mirrors the desktop's `split_edit.py`.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SplitEditSheet(videoId: String, onDismiss: () -> Unit, toast: (String) -> Unit) {
    val version = SplitStore.version
    val entry = remember(videoId, version) { SplitStore.entry(videoId) }
    if (entry == null) {
        LaunchedEffect(videoId) { toast("Muzika has not looked at this video yet"); onDismiss() }
        return
    }

    /** Where in the whole video playback is, if this video is playing. */
    val current = MuzikaPlayer.current
    val playingAt: Long? = current?.takeIf { Splits.parentId(it) == videoId }?.let {
        (Splits.segmentOf(it)?.startMs ?: 0L) + MuzikaPlayer.positionMs
    }

    fun apply(new: Splits.Entry) {
        if (new !== entry) SplitStore.update(videoId, new)
    }

    fun splitHere() {
        val at = playingAt ?: return
        val base = if (entry.status != Splits.DONE) entry.copy(
            status = Splits.DONE,
            songs = listOf(Splits.Song(0, entry.duration * 1000L, entry.title ?: "Part 1", entry.artist ?: "")),
        ) else entry
        val new = Splits.splitAt(base, at)
        if (new === base) toast("Too close to the start or end of a song to split there")
        else apply(new)
    }

    ModalBottomSheet(
        onDismissRequest = onDismiss,
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        LazyColumn(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            item {
                val count = if (entry.status == Splits.DONE) entry.songs.size else 1
                val how = METHOD_LABEL[entry.method]?.let { " · $it" }.orEmpty()
                Column(Modifier.padding(horizontal = 20.dp, vertical = 8.dp)) {
                    Text(entry.title?.ifEmpty { null } ?: "Long video",
                        style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold,
                        maxLines = 2, overflow = TextOverflow.Ellipsis)
                    Text("${songCount(count)}$how. Type “Artist - Title” to set the artist too.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
            }
            if (entry.status == Splits.DONE) {
                itemsIndexed(entry.songs, key = { n, song -> "$n-${song.start}" }) { n, song ->
                    SongEditRow(
                        number = n + 1, song = song, last = n == entry.songs.lastIndex,
                        playing = playingAt != null && playingAt >= song.start && playingAt < song.end,
                        onRename = { text ->
                            val (title, artist) = Splits.splitArtist(text.trim(), "")
                            apply(Splits.rename(entry, n, title, artist.ifEmpty { null }))
                        },
                        onPlay = {
                            val songs = Splits.songsAsTracks(Splits.videoTrack(videoId, entry), entry)
                            MuzikaPlayer.setQueue(songs, n, false, "split:$videoId")
                        },
                        onJoin = { apply(Splits.joinNext(entry, n)) },
                    )
                }
            } else {
                item {
                    ListItem(
                        headlineContent = { Text("Played as one song") },
                        supportingContent = { Text("No breaks were found, or all songs were joined.") },
                    )
                }
            }
            item {
                HorizontalDivider(Modifier.padding(vertical = 8.dp))
                ListItem(
                    headlineContent = { Text("Split here") },
                    supportingContent = {
                        Text(if (playingAt == null) "Play this video, pause where a new song starts, then come back."
                        else "Start a new song at ${clock(playingAt)} in the video")
                    },
                    trailingContent = {
                        FilledTonalButton(onClick = { splitHere() }, enabled = playingAt != null) { Text("Split") }
                    },
                )
                ListItem(
                    headlineContent = { Text("Find the songs again") },
                    supportingContent = { Text("Forget your corrections and look at the video afresh.") },
                    trailingContent = {
                        OutlinedButton(onClick = {
                            SplitStore.redetect(videoId)
                            toast("Looking at the video again…")
                            onDismiss()
                        }) { Text("Start over", color = MaterialTheme.colorScheme.error) }
                    },
                )
            }
        }
    }
}

@Composable
private fun SongEditRow(
    number: Int,
    song: Splits.Song,
    last: Boolean,
    playing: Boolean,
    onRename: (String) -> Unit,
    onPlay: () -> Unit,
    onJoin: () -> Unit,
) {
    var text by remember(song.title) { mutableStateOf(song.title) }
    val dirty = text.trim() != song.title && text.isNotBlank()
    Row(
        Modifier.fillMaxWidth().padding(start = 20.dp, end = 4.dp, top = 4.dp, bottom = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(
                "$number · ${clock(song.start)} – ${clock(song.end)} · ${song.artist}",
                style = MaterialTheme.typography.labelMedium, maxLines = 1, overflow = TextOverflow.Ellipsis,
                color = if (playing) MaterialTheme.colorScheme.primary
                else MaterialTheme.colorScheme.onSurfaceVariant,
            )
            OutlinedTextField(
                value = text, onValueChange = { text = it }, singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { if (dirty) onRename(text) }),
                trailingIcon = if (dirty) ({
                    IconButton(onClick = { onRename(text) }) { Icon(Icons.Rounded.Check, "Save the name") }
                }) else null,
            )
        }
        IconButton(onClick = onPlay) { Icon(Icons.Rounded.PlayArrow, "Play from this song") }
        IconButton(onClick = onJoin, enabled = !last) {
            Icon(Icons.Rounded.VerticalAlignBottom, "Join with the next song")
        }
    }
}
