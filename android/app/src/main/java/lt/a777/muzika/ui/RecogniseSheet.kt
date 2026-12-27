package lt.a777.muzika.ui

import android.Manifest
import android.annotation.SuppressLint
import android.content.Intent
import android.content.pm.PackageManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.net.Uri
import android.os.SystemClock
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.core.*
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.*
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.scale
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import lt.a777.muzika.data.Prefs
import lt.a777.muzika.data.Store
import lt.a777.muzika.data.Sync
import lt.a777.muzika.data.Track
import lt.a777.muzika.player.MuzikaPlayer
import lt.a777.muzika.sources.Recognise
import lt.a777.muzika.sources.SpotifyImport

/**
 * Listening for a song, held outside composition so that a rotation neither
 * stops it nor starts it over. Opened by the big button, the search field,
 * the widget, the quick settings tile and the launcher shortcut.
 */
object Recogniser {
    sealed interface State {
        data object NeedsMicrophone : State
        data object Listening : State
        data class Working(val waiting: Boolean = false, val hit: Recognise.Hit? = null) : State
        data class Found(val hit: Recognise.Hit, val track: Track?) : State
        data object NoMatch : State
        data object Silent : State
        data object NoMicrophone : State
        data class Failed(val why: Exception) : State
    }

    var visible by mutableStateOf(false)
        private set
    var state by mutableStateOf<State>(State.Listening)
        private set
    /** Not named early, so listening on. */
    var longer by mutableStateOf(false)
        private set
    /** Bumped when a song joins the recognised list, for the Search tab. */
    var version by mutableIntStateOf(0)

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var job: Job? = null
    private var samples: ShortArray? = null
    private var startedAt = 0L
    private var pausedPlayer = false

    /** Show the sheet; the sheet starts listening once it may. */
    fun open() {
        if (visible) return
        state = State.NeedsMicrophone
        visible = true
    }

    fun close(resume: Boolean = true) {
        job?.cancel(); job = null
        samples = null
        visible = false
        if (pausedPlayer && resume) MuzikaPlayer.play()
        pausedPlayer = false
    }

    fun denied() { state = State.NeedsMicrophone }

    fun listen() {
        job?.cancel()
        samples = null
        // Muzika's own music would be all the microphone hears.
        if (MuzikaPlayer.isPlaying) { MuzikaPlayer.pause(); pausedPlayer = true }
        longer = false
        state = State.Listening
        job = scope.launch {
            val count = MutableStateFlow(0)
            val sound = ShortArray(Recognise.RATE * Recognise.LISTEN_S)
            answer {
                coroutineScope {
                    val recording = launch(Dispatchers.IO) {
                        try {
                            record(sound) { count.value = it }
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            throw NoMicrophone(e)
                        }
                    }
                    val hinting = launch {
                        delay((Recognise.EARLY_S.last() + 1) * 1000L)
                        longer = true
                    }
                    withContext(Dispatchers.IO) {
                        Recognise.listen(
                            heard = { seconds ->
                                sound.copyOf(count.first { it >= seconds * Recognise.RATE })
                            },
                            key = Prefs.auddKey,
                            onFull = { samples = it; scope.launch {
                                if (state is State.Listening) state = State.Working()
                            } },
                            onWaiting = ::waiting,
                        )
                    }.also { recording.cancel(); hinting.cancel() }
                }
            }
        }
    }

    /** The same recording, a new request. */
    fun askAgain() {
        val heard = samples ?: return listen()
        job?.cancel()
        job = scope.launch { ask(heard) }
    }

    private suspend fun ask(heard: ShortArray) {
        state = State.Working()
        answer {
            withContext(Dispatchers.IO) {
                Recognise.identify(heard, Prefs.auddKey, onWaiting = ::waiting)
            }
        }
    }

    private fun waiting() {
        scope.launch { if (state is State.Working) state = State.Working(waiting = true) }
    }

    private class NoMicrophone(cause: Exception) : Exception(cause)

    /** Show what [ask] finds, or why it did not. */
    private suspend fun answer(ask: suspend () -> Recognise.Hit?) {
        state = try {
            val hit = ask()
            if (hit == null) State.NoMatch
            else {
                // The name at once; finding it on YouTube Music takes a moment more.
                state = State.Working(hit = hit)
                val track = withContext(Dispatchers.IO) {
                    runCatching {
                        SpotifyImport.matchRow(SpotifyImport.youtubeMusic,
                            SpotifyImport.Row(hit.title, hit.artist, 0)).first?.track
                    }.getOrNull()?.also { Store.recordRecognised(it) }
                }
                if (track != null) version++
                State.Found(hit, track)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: NoMicrophone) {
            android.util.Log.w(TAG, "could not record", e.cause)
            State.NoMicrophone
        } catch (e: Recognise.Silent) {
            State.Silent
        } catch (e: Exception) {
            android.util.Log.i(TAG, "not recognised: ${e.message}")
            State.Failed(e)
        }
    }

    /** Where the music around the user is in [found], or null; see [Recognise.spot]. */
    fun spot(found: State.Found): Double? = found.track?.let {
        Recognise.spot(found.hit, it, (SystemClock.elapsedRealtime() - startedAt) / 1000.0)
    }

    fun play(track: Track, atS: Double? = null) {
        close(resume = false)
        MuzikaPlayer.setQueue(listOf(track), 0, false, "search")
        if (atS != null) MuzikaPlayer.startAt((atS * 1000).toLong())
    }

    @SuppressLint("MissingPermission")      // the sheet asks before listen()
    private suspend fun record(heard: ShortArray, onHeard: (Int) -> Unit) {
        val smallest = AudioRecord.getMinBufferSize(
            Recognise.RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val recorder = AudioRecord(
            MediaRecorder.AudioSource.MIC, Recognise.RATE, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(smallest, Recognise.RATE))
        try {
            check(recorder.state == AudioRecord.STATE_INITIALIZED) { "no microphone" }
            recorder.startRecording()
            startedAt = SystemClock.elapsedRealtime()
            var at = 0
            while (at < heard.size) {
                kotlin.coroutines.coroutineContext.ensureActive()
                val read = recorder.read(heard, at, minOf(1600, heard.size - at))
                check(read > 0) { "the microphone stopped ($read)" }
                at += read
                onHeard(at)
            }
        } finally {
            runCatching { recorder.stop() }
            recorder.release()
        }
    }

    private const val TAG = "Recogniser"
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun RecogniseSheet(nav: Nav, onSearch: (String) -> Unit) {
    val context = LocalContext.current
    var refused by remember { mutableStateOf(false) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) Recogniser.listen() else { refused = true; Recogniser.denied() }
    }
    fun allowed() = context.checkSelfPermission(Manifest.permission.RECORD_AUDIO) ==
        PackageManager.PERMISSION_GRANTED
    fun start() { if (allowed()) Recogniser.listen() else ask.launch(Manifest.permission.RECORD_AUDIO) }

    LaunchedEffect(Unit) { if (Recogniser.state is Recogniser.State.NeedsMicrophone) start() }

    var saving by remember { mutableStateOf<Track?>(null) }
    saving?.let { track ->
        PlaylistPicker(listOf(track), onDismiss = { saving = null }, toast = nav.toast,
            onChanged = nav.changed)
        return
    }

    ModalBottomSheet(
        onDismissRequest = { Recogniser.close() },
        sheetState = rememberModalBottomSheetState(skipPartiallyExpanded = true),
    ) {
        Column(
            Modifier.fillMaxWidth().padding(horizontal = 24.dp).padding(bottom = 32.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            when (val state = Recogniser.state) {
                Recogniser.State.NeedsMicrophone -> Said(
                    Icons.Rounded.Mic, "Muzika needs the microphone",
                    "Only while it is listening for a song. Shazam gets a fingerprint of the " +
                        "sound, not the recording.",
                ) {
                    Button(onClick = ::start) { Text("Allow") }
                    // Refused twice, Android no longer asks: only its settings help.
                    if (refused) TextButton(onClick = {
                        context.startActivity(Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                            Uri.parse("package:${context.packageName}")))
                    }) { Text("Open app settings") }
                }
                Recogniser.State.Listening -> {
                    ListeningMark()
                    Title("Listening…")
                    Detail(if (Recogniser.longer) "Not sure yet, listening a little longer…"
                        else "Hold the phone near the music")
                    FilledTonalButton(onClick = { Recogniser.close() }) { Text("Cancel") }
                }
                is Recogniser.State.Working -> {
                    CircularProgressIndicator(Modifier.padding(24.dp).size(56.dp))
                    Title(state.hit?.title ?: if (state.waiting) "Shazam is busy" else "Looking it up…")
                    state.hit?.let { Detail(it.artist) }
                    if (state.waiting) Detail("Trying once more in a moment…")
                    FilledTonalButton(onClick = { Recogniser.close() }) { Text("Cancel") }
                }
                is Recogniser.State.Found -> FoundSong(state, nav, onSearch) { saving = it }
                Recogniser.State.NoMatch -> Said(
                    Icons.Rounded.SearchOff, "No match",
                    "Move closer to the music, or try a part with singing. Live versions and " +
                        "AI-made songs are often unknown.",
                ) { Button(onClick = ::start) { Text("Try again") } }
                Recogniser.State.Silent -> Said(
                    Icons.Rounded.MicOff, "Heard nothing",
                    "The microphone picked up no sound. It may be switched off in quick " +
                        "settings, or in use by a call.",
                ) { Button(onClick = ::start) { Text("Try again") } }
                Recogniser.State.NoMicrophone -> Said(
                    Icons.Rounded.MicOff, "Could not listen",
                    "The microphone is not available. Another app may be using it.",
                ) { Button(onClick = ::start) { Text("Try again") } }
                is Recogniser.State.Failed -> Problem(state.why, nav)
            }
        }
    }
}

@Composable
private fun Problem(why: Exception, nav: Nav) {
    fun settings() { Recogniser.close(); nav.push(Dest.Settings) }
    when (why) {
        is Recognise.Busy -> Said(
            Icons.Rounded.HourglassEmpty, "Shazam is busy",
            "It has had too many requests from this connection. The sound is kept, so you " +
                "can ask again without the song playing.",
        ) {
            Button(onClick = Recogniser::askAgain) { Text("Ask again") }
            if (Prefs.auddKey.isEmpty()) TextButton(onClick = ::settings) { Text("Set up a backup") }
        }
        is Recognise.AuddError -> Said(
            Icons.Rounded.HourglassEmpty, "Shazam is busy", why.message.orEmpty(),
        ) {
            Button(onClick = Recogniser::askAgain) { Text("Ask again") }
            TextButton(onClick = ::settings) { Text("Open Settings") }
        }
        is Recognise.Offline -> Said(
            Icons.Rounded.CloudOff, "No connection",
            "The sound is kept, so you can ask again once you are online.",
        ) { Button(onClick = Recogniser::askAgain) { Text("Ask again") } }
        else -> Said(Icons.Rounded.ErrorOutline, "Something went wrong", why.message.orEmpty()) {
            Button(onClick = Recogniser::askAgain) { Text("Ask again") }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun FoundSong(found: Recogniser.State.Found, nav: Nav, onSearch: (String) -> Unit,
                      onSave: (Track) -> Unit) {
    val track = found.track
    Cover(track?.thumb ?: found.hit.thumb, 168.dp)
    Title(found.hit.title)
    Detail(found.hit.artist)
    if (track == null) {
        Detail("Not found on YouTube Music.")
        Button(onClick = {
            Recogniser.close(); onSearch("${found.hit.artist} ${found.hit.title}".trim())
        }) { Text("Search for it") }
        return
    }
    val scope = rememberCoroutineScope()
    var liked by remember(track.id) { mutableStateOf(false) }
    LaunchedEffect(track.id) { liked = withContext(Dispatchers.IO) { Store.isFavourite(track.id) } }
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp, Alignment.CenterHorizontally)) {
        Button(onClick = { Recogniser.play(track) }) {
            Icon(Icons.Rounded.PlayArrow, null, Modifier.size(20.dp))
            Spacer(Modifier.width(6.dp)); Text("Play")
        }
        if (Recogniser.spot(found) != null) {
            FilledTonalButton(onClick = { Recogniser.play(track, Recogniser.spot(found)) }) {
                Text("Play from here")
            }
        }
    }
    Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        FilterChip(
            selected = liked,
            onClick = {
                scope.launch {
                    liked = withContext(Dispatchers.IO) {
                        Store.toggleFavourite(track).also { Sync.push() }
                    }
                    nav.changed()
                }
            },
            label = { Text(if (liked) "Liked" else "Like") },
            leadingIcon = {
                Icon(if (liked) Icons.Rounded.Favorite else Icons.Rounded.FavoriteBorder, null,
                    Modifier.size(18.dp))
            },
        )
        AssistChip(onClick = { onSave(track) }, label = { Text("Playlist") },
            leadingIcon = { Icon(Icons.Rounded.Add, null, Modifier.size(18.dp)) })
    }
}

@Composable
private fun ListeningMark() {
    val pulse by rememberInfiniteTransition(label = "listening").animateFloat(
        1f, 1.18f, infiniteRepeatable(tween(900), RepeatMode.Reverse), label = "ring")
    Box(Modifier.padding(20.dp).size(132.dp), contentAlignment = Alignment.Center) {
        Box(Modifier.size(108.dp).scale(pulse)
            .background(MaterialTheme.colorScheme.primary.copy(alpha = 0.22f), CircleShape))
        Box(Modifier.size(100.dp).background(MaterialTheme.colorScheme.primary, CircleShape),
            contentAlignment = Alignment.Center) {
            Icon(Icons.Rounded.Mic, null, Modifier.size(48.dp),
                tint = MaterialTheme.colorScheme.onPrimary)
        }
    }
}

@Composable
private fun Title(text: String) = Text(text, style = MaterialTheme.typography.headlineSmall,
    fontWeight = FontWeight.Bold, textAlign = TextAlign.Center)

@Composable
private fun Detail(text: String) = Text(text, style = MaterialTheme.typography.bodyLarge,
    color = MaterialTheme.colorScheme.onSurfaceVariant, textAlign = TextAlign.Center)

@Composable
private fun Said(icon: ImageVector, title: String, text: String, buttons: @Composable () -> Unit) {
    Icon(icon, null, Modifier.padding(top = 8.dp).size(56.dp),
        tint = MaterialTheme.colorScheme.primary)
    Title(title)
    Detail(text)
    buttons()
}
