## 2026-12-27 — Songs are named after about 3 seconds instead of 12 (not released yet)

### Changed
- **What**: Shazam is asked while the recording goes on, after 3 s, 6 s and 12 s, and listening stops at the first answer. The name is shown at once, while the song is still being looked up on YouTube Music.
- **Why**: requested; a song often cannot be heard for 12 seconds.
- **Measured** (cached songs with simulated room noise): of 15 songs Shazam knew, 11 were named from 3 s and the other 4 only from the full 12 s (nothing between 5 and 11 s helped, 2 s was never enough). Desktop, live: name on screen 3.4 s after opening, buttons after 4.3 s.
- **Busy Shazam**: after a refusal it is not asked early again. AudD, or Shazam once more without a token, gets the full 12 s recording. A tap costs three Shazam requests at most.

### Tests
- Desktop 231 and Android 165 passed (the live Shazam probe is skipped by default). Emulator: named from 3 s (Android 15), busy and "Ask again" (Android 14). Not tested: a real microphone in a room.

## 2026-12-27 — Recognise a song: Shazam, with AudD as the backup (v1.19.0)

### Added
- **What**: both apps can name the song playing around you and play it, from the start or from the moment you are hearing. Shazam is asked once. When it is busy, AudD is asked straight away if the user added their own token; without one the same recording goes to Shazam once more after 8 s, then "Ask again" reuses it.
- **Why**: requested, after the mockups below.
- **Desktop**: microphone button beside Search, Ctrl+I, a choice of microphone or this computer's own sound, a Recognised list in Search, and Settings → Recognition with the steps to get a token.
- **Android**: a big Identify button in the middle of the bottom bar, a microphone in the search field, a home-screen widget, a quick settings tile and a launcher shortcut. The Recognised list and token steps are there too. Microphone permission is asked for on first use.
- **Docs**: README explains what is sent where and how to get a token; the website has a card for it (goes live when pushed).
- **Details**: Android's fingerprint is a Kotlin port of SongRec's code (by way of Audile, GPL-3.0), so builds need no Rust or NDK. The token stays on each device and is not synced. The recognised list is not synced either.

### Changed
- **What**: naming the songs in long mixes uses the same single request, stops at Shazam's first refusal and waits while the user is identifying a song.
- **Why**: shazamio repeated refused requests without saying so, which kept Shazam refusing.
- **What**: the desktop's `config.json` is readable by the user only.
- **Why**: it can hold a Dropbox or AudD token.
- **What**: reopening Muzika from Recents or rotating no longer repeats a launcher shortcut on Android.
- **Why**: it would have switched the microphone on by itself.

### Tests
- Desktop 226 and Android 162 passed. Live: Shazam named 4 of 4 songs with simulated room noise, and its time offset was within 0.2 s on 3 songs. On an Android 15 emulator: button, widget, tile, shortcut, match, play from here, busy, wrong token, silence, rotation.
- Not tested: a real microphone in a real room, and a successful AudD answer (no token here; its refusal of a wrong one was).

## 2026-12-27 — Song recognition: feasibility and mockups

### Added
- **What**: `docs/song-recognition-mockups-2026-12-27.html`, with GNOME and Android mockups for recognising a song by sound, what can be reused, the risks and a build order. No app code changed.
- **Why**: requested: check whether Audile's recognition could be built into Muzika, and show how it could look.
- **Android entry points**: a larger Identify button in the middle of the bottom bar and a one-tap home screen widget, added to the mockups on request; the search microphone and quick settings tile stay.
- **Found**: Shazam limits requests (HTTP 429) and shazamio retries without saying so, so the feature must send one request per tap. Noise and a real microphone are not tested yet.

## 2026-12-27 — GNOME 51 and Python 3.15 on the desktop

### Changed
- **What**: the volume control in the player bar is a `Gtk.ScaleButton`, replacing the deprecated `Gtk.VolumeButton` that was built on it. It looks and works the same.
- **Why**: requested: bring the app up to the newest GNOME (GTK 4.24, libadwaita 1.10).

### Fixed (this machine, not the repo)
- **What**: reinstalled for Python 3.15.
- **Why**: Fedora 45 replaced Python 3.14, and the virtualenv could no longer find the app. After a Fedora upgrade that changes Python, run `desktop/install.sh` again.

### Tests
- Desktop: 208 passed on Python 3.15.

## 2026-12-18 — A refused song plays from disk instead of "Forbidden" (v1.18.2)

### Fixed
- **What**: when YouTube refuses a song's stream twice, the desktop now plays the copy the audio cache is downloading (or already has) instead of stopping. If there is no download either, the song is dropped cleanly, and the next Play asks for a fresh address.
- **Why**: reported with a screenshot ("trying to play and to shuffle - getting Forbidden"). The log showed two 403s for "I'm A King Bee", then the file finished downloading 4 s later and went unused. After that, every press of Play replayed the same refused URL: the dead stream stayed marked as loaded, so Play only restarted the pipeline.
- **Details**: `AudioCache.busy()`; `Player._awaiting_download` holds the load that is waiting for the file; a failed download in that state reports "YouTube refused it" and parks the song at its spot.

### Changed (this machine, not the repo)
- yt-dlp 2026.08.19 → 2026.12.12 and ytmusicapi → 1.12.4 (pip --user). After the update, 3 out of 3 fresh stream links for the same song answered normally.

### Tests
- Desktop: 208 passed. New tests for refused twice with the download landing later, refused twice with the download failing, and refused twice with no cache. All 3 fail on v1.18.1.

## 2026-12-16 — Desktop no longer grows to gigabytes (v1.18.1)

### Fixed
- **What**: closed pages and redrawn song lists are freed again on the desktop. Every song row ever drawn, and every playlist, album or artist page ever opened, used to stay in memory with all its covers: the running app had reached 1.6 GB after 37 hours (1.3 GB of it heap). In a test run, opening the 11 playlists three times took it from 300 MB to 3.5 GB; it now goes back to about 350 MB after each round.
- **Why**: reported ("eating RAM so much"). Handlers that refer to a row or page, connected to the row's own buttons or to the player, form a reference cycle that runs through GTK's C side, where Python's collector cannot see it. The pages unhooked from the player only on "destroy", which a page held by the player never reaches.
- **Details**:
  - Song rows pass their button clicks on by looking up the row from the button, holding no reference to it.
  - Pages that come and go (playlist, album/artist/playlist, mood, local album/artist) connect through `BasePage.hook()`. The window releases a page when it is popped or replaced away, and a page that redraws drops the old content's handlers.
  - 3 s after a page closes, the window hands the freed memory back to the system (`malloc_trim`); otherwise the process keeps its high-water mark.
  - The "now playing" mark on song rows is set by walking the open pages. The list of weakrefs it used went dead with rows still on screen once rows were freeable: PyGObject drops and re-creates a widget's Python wrapper.

### Tests
- Desktop: 205 passed. New `tests/test_memory.py`: a dropped row and a released page are freed at the GTK level, a row still passes on clicks after Python lets go of it, a page left unreleased stays alive (what release is for), and redrawing keeps the player hook. 4 of its 5 tests fail on v1.18.0.
- Real window in a throwaway HOME, the owner's library copied in, animations off: 11 playlists opened and closed per round, plus a sidebar switch away from an open playlist. Object counts were flat over 6 rounds. A click on a row of an open 467-song playlist still reached the player.

## 2026-12-10 — Next songs ready on disk, songs from mixes as the real tracks (v1.18.0)

### Added
- **What**: while a song plays, the next 3 songs in play order are downloaded in the background, on the desktop and on Android. Shuffle and repeat are followed. A skip or the end of a song then starts from disk, and a dropped connection no longer stops the music. A mix counts as one song, however many of its songs come next. Android fetches only the stretch of a long mix around the coming songs.
- **Why**: requested: "at least three songs buffered ahead, so playlists never stop to load". Before, the next song began only after a 1.5 s stream lookup, and a seek far into a mix over the network took 10–31 s.
- **Details**:
  - Desktop: files in `~/.cache/muzika/audio`, 2 GB cap, oldest first, never one playing or coming up. A song not on disk yet is downloaded while it streams, and whichever is ready first plays. Split detection reads the same files, so a mix is downloaded once.
  - Android: Media3 disk cache, 1 GB cap. Everything streamed is kept by video and format, not by URL, so it survives YouTube's expiring links. A song fully on disk plays with no network at all. YouTube's audio is asked for in 4 MB pieces, which come at full speed; one long request is held to about real time.
  - Both: after a search, the first 3 songs have their streams looked up (Android also puts their first seconds on disk), and long videos among the results get a quick look for chapters and tracklists. Nothing is asked of the desktop until one is played or saved.
- **What**: songs inside mixes that also exist as separate tracks on YouTube Music are swapped for those tracks. They have their own cover, the right volume and a clean start, and they work for radio and lyrics. The desktop looks each named song up (same title without version notes, same main artist, length within 12 s or 8 %) and records it as `match` in `muzika-splits.json` (docs/sync-format.md). Queues, playlists and favourites use the separate track unless the list already holds it. The song playing right now is never swapped. A rename makes the match stale until the desktop looks again.
- **Why**: a stretch of somebody's upload is a worse copy of a song that is on YouTube Music on its own.
- **What**: the phone looks inside up to 4 long videos at a time (it was 1, with a 1.5 s pause), so opening a list of mixes splits them within seconds. The startup sweep of the whole library stays at one at a time.
- **What**: "Play next" on a long video puts its songs in, in order. Radio, autoplay, Spotify import and Merge also bring long videos in as their songs.

### Fixed
- **What**: chapters named after a record's side and place ("A1 – Mano Pasaka") no longer give every song the artist "A1". Entries already split that way are repaired once when the desktop starts, and the repair syncs to the phone.
- **Why**: found while testing the separate-track lookup on the B. Gorbulskis record (5S2BHJ2FEXA). All 15 songs had artists "A1"…"B8", so none could be found.
- **What**: the desktop no longer uses GStreamer's download mode, which held playback until it expected the whole file to arrive in time. A song took 6.8 s to start instead of 1.0 s, and a mix 13 s instead of 1 s.
- **What**: `pyproject.toml` license is now an SPDX string (needs setuptools 77+). Older setuptools versions warned on every install, and the old format stops working on 2027-02-18.

### Tests
- Desktop: 200 passed. Android: 151 passed.
- Real desktop player (fake audio output, throwaway HOME), DV8 songs plus one song 14:42 into the 86 MB H05hKwh7sfY mix: song 1 streamed in 2.2 s, and the next 3 were on disk within 12 s (about 3 MB each, 2–4 s per download). Songs 2–5 all played from disk. The mix downloaded in 6.8 s, and its song started at the right spot (882 s).
- Android emulator (api36, debug build), 4-song queue: song 1 sound after 1.8 s (stream lookup 1.5 s). The next 3 were downloaded in full in 2.3–4.9 s each, and each skip had sound after 34–61 ms.
- Separate-track lookup on 5 of the owner's mixes (read-only): Rock 'n' Rebels 19 of 20 found, DV8 Outlaw 21 of 26, no false matches. A guitar lesson's chapters and an album named "I"…"VI" matched nothing, as they should.

## 2026-12-10 — Songs in mixes start where they really start (v1.17.1)

### Fixed
- **What**: songs from mixes split by their chapter marks, a tracklist or album lengths are moved onto the real gap between songs. Each start goes to the nearest silence within 8 s, if there is one. Mixes already split are fixed once, in the background, when the desktop starts. Mixes the phone split by chapters are fixed when they reach the desktop.
- **Why**: reported while listening ("some songs are cut not correctly"). The chapter marks of "Outlaw Country Southern Rock with a Touch of Hip Hop" (H05hKwh7sfY) were 2–6 s off for 13 of 25 song changes. Songs began with the last bars of the song before ("Chrome Hearts" +5 s, "Bourbon and Burnouts" +6.4 s), or lost their first seconds ("Dead Men Don't Dial" −5.5 s).
- **What**: a song saved in a playlist or favourites is matched to the video's new songs by its middle, not its start, on desktop and Android. A start moved a few seconds later no longer turns a saved song into the song before it.
- **Details**:
  - Songs that run into each other, with no gap, keep their mark.
  - A gap that would leave a song under 40 s is ignored.
  - The new `aligned` field in `muzika-splits.json` is documented in docs/sync-format.md. The phone keeps it as it is.
  - Shazam naming at startup still covers only freshly split videos, so parts it never recognised are not looked up again on every launch.

### Tests
- Desktop: 178 passed, with new tests for snapping, the aligning pass (after splitting, left over from the last run, failure, an edit made meanwhile) and saved songs following a start in either direction. Android: 131 passed, with a saved-song test using the measured H05hKwh7sfY starts and the `aligned` field surviving a phone rewrite.
- Real run on a copy of the owner's library (throwaway HOME): 12 mixes aligned in 2 min. In H05hKwh7sfY 20 of 26 starts moved by 0.6–6.4 s; the other mixes moved 0–9 starts each, mostly by under 1.5 s. The "Southern Rock" playlist followed all 26 songs in order, and the sync file carries `aligned` for all 12.

## 2026-12-10 — Merge playlists found in search (v1.17.0)

### Added
- **What**: in Search, playlists and albums can be merged into one of your own playlists, on the desktop and on Android. Press "Merge…" by the Playlists or Albums heading (Android: "Merge…" on those headings or a long press on a card; picked cards show their order), pick two or more, then "Merge N into a playlist". Save to a new playlist, with a name suggested from the ones picked ("Blues Rock + Southern Rock", or "… + 2 more"), or add to an existing one. A plain click still opens a playlist.
- **Why**: requested ("add possibility to merge searched playlists on desktop and mobile").
- **Rules** (`desktop/muzika/merge.py`, mirrored in `android/.../sources/Merge.kt`, same tests on both sides):
  - Lists are joined in the order they were picked.
  - A song in more than one list is kept once: the same track, or the same title and main artist ("Song" and "Song (Remastered)" by one band). A cover by another band is kept.
  - Unnamed parts of mixes ("Part 1") are matched by track only, so two mixes never lose each other's parts.
  - Every list is read in full (desktop: no 200-song cap; Android: InnerTube continuations past the first 100). Long videos become their songs before the lists are combined, and a list that cannot be read is named and skipped.

### Tests
- Desktop: 170 passed (4 new in `tests/test_merge.py`). In the real window, three "blues rock playlist" results of 60, 39 and 50 songs were merged into one playlist of 129 (20 repeats kept once, every id unique), in the order picked. The suggested name was "Blues Music Playlist - Best Blues Songs of All Time + 2 more", and the playlist reached `muzika-library.json`.
- Android: 129 passed (4 new in `MergeTest`). Emulator (api36), debug build:
  - Three "outlaw country playlist" results (153 + 52 + 170 rows) became 231 songs (144 kept once), in the desktop's order, with the name prefilled. They reached `muzika-library.json` with no duplicate ids.
  - Two "dark country" playlists added to that existing playlist: 105 repeats dropped (the same 105 as the desktop). A known long video went in as its 13 songs.
  - An album plus a playlist merged into a new playlist.
  - Cancel, Back and closing the sheet saved nothing.
  - Offline, the toast named the unreadable lists and kept the picks, and retrying worked once the network was back.

## 2026-12-10 — Blank notifications on the desktop (fix, shipped in v1.17.0)

### Fixed
- **What**: desktop notifications ("toasts") with an "&" in a title showed up empty, just a close button over the play button. Example: "26 songs in “…DV8's Felonies & Melodies…”". Notifications are now plain text. This also fixed older ones such as "Removed “Rock & Roll”", and folder names in Settings.
- **Why**: reported with a screenshot. Libadwaita reads a toast's title as markup, and a bare "&" made it reject the whole text ("Entity did not end with a semicolon" in the journal).
- **What**: "Finding the songs in …" is said once per video. Before, it could appear four times in 14 seconds, once for each play and each start of detection. The edit dialog also escapes video and artist names.
- **Android**: unchanged; its messages were never markup.

## 2026-12-10 — Songs inside long videos, and Spotify playlist import (v1.16.0)

### Added
- **What**: a long YouTube video (10 minutes or more) such as a "full album" or a mix now plays and shows as its separate songs everywhere: catalogue playlists, your playlists, favourites, the queue and shuffle. Nothing is downloaded or cut. The songs stream from the original video, and moving from one song to the next of the same video is not a new fetch. On the desktop it is not even a seek, so playback is gapless.
- **Why**: requested (decisions D1, D2, D3, D6 and D7 in `docs/song-splitting-plan-2026-12-10.html`): "it must cover all long tracks by default", and a video "must look like separate playlist with the separate songs and possibility to shuffle".
- **How songs are found** (desktop, in this order): the video's chapters (yt-dlp also reads description tracklists); timestamps in the description; the album the video is: an album linked in the description (Deezer, Apple Music, Spotify) or an album by the uploader whose length fits (Deezer, then MusicBrainz), aligned to silence cuts or laid out by track lengths, with its cover; silence detection on the downloaded low-bitrate audio (about 24 MB an hour); a repeat check that marks a mix that plays the same songs twice; and Shazam (shazamio, unofficial, decision D4) for parts still unnamed, where two samples of a part must agree. Every long video in playlists, favourites and history is looked at in the background at start, and a video being played goes first. Naming is a second pass, run once every waiting video is split: songs show first (as "Part 1", "Part 2"...) and names follow. Naming stops on a mix Shazam has never heard of (4 parts in a row unknown) and rests 30 minutes when Shazam stops answering.
- **Android**: reads chapters and description timestamps itself and asks the desktop about the rest through the sync file.
- **What**: Edit songs (song menu): rename (typing "Artist - Title" sets the artist too), join with the next song, split at the spot that is playing, or "Find the songs again". Corrections are kept as edits that detection never overwrites, and they travel to the other device.
- **What**: `muzika-splits.json`, a second sync file next to `muzika-library.json`. A song inside a video is an ordinary track with the id `VIDEO#t=<start second>` and its own duration, so the library file, history, queue and handoff need no new fields. Merge rule: start-over generation, then edits, then results over requests, then newer. Documented in `docs/sync-format.md`.
- **What**: saved lists follow the songs. Once a video's songs are known, a playlist or the favourites holding the whole video hold its songs in the same place. A saved single song keeps its place through renames and joins. A video that turns out to be one song goes back to being the whole video. This is re-applied after every library import, so an older device putting the whole video back changes nothing.
- **What**: Import from Spotify (decisions D8, D10 and D12). Android: Share a playlist or album from the Spotify app and pick Muzika. Desktop: paste the link into Search, drop it on the window, or use the Import button in Library → Playlists. Each song is looked up on YouTube Music: the artist must match and titles must agree; within 25 s of Spotify's length is a match, within 60 s a loose match (optional), anything else is left out. Repeats are kept once. A results screen shows what was found, found loosely and not found before the playlist is created; a playlist of the same name gets only the new songs. Spotify shows other apps the first 100 songs of a playlist, so for longer ones an Exportify CSV can be imported instead. The Spotify Web API is not used.
- **What**: Android: Share a playlist or album from the Spotify app and pick Muzika (an extra "Muzika" share target). Typing or pasting a link from Library → Playlists works too, and so does an Exportify CSV picked from the phone. Lookups run four at a time and survive rotating the phone.
- **Optional dependency**: `pip install .[songs]` (shazamio, numpy) for naming. `install.sh` tries it and carries on without it; unnamed parts are then "Part 1", "Part 2"...

### Fixed
- **What**: YouTube answers "403 Forbidden" to about one audio download in three, at random, which failed whole videos for a day. Downloads now retry up to 4 times with a fresh link, and a failed video is tried again after 6 hours (was 24).
- **What**: when a video's stream cannot be had, both players now skip all of its songs at once. Before, one dead stream could fail through a 26-song mix one song at a time.
- **What**: Spotify separates artists with a bare comma (Exportify) or a comma and a no-break space (the embed page); both now become "A, B", so the search uses the first artist instead of the whole list.
- **What**: a second "Split here" on the same song gives "Title (3)", not "Title (2) (2)". The edit dialog shows the first song's start as 0:00 instead of blank. The "N songs in …" toast appears once, not after every edit.
- **Why**: all found while testing before release.
- **What**: two races in playing songs of one stream, found by driving the real window against a real video. (1) Previous or a jump pressed while the previous seek was still in flight fell back to a full reload. (2) A stale position read right after seeking back across a song boundary looked like the song ending, and skipped forward again. In-stream seeks now carry a guard until the stream lands, and a seek during preroll replaces the waiting one.
- **Why**: found in testing before release.

### Tests
- Desktop: 166 passed. New: `test_splits.py` (27), `test_split_playback.py` (12, real playbin3: offsets, follow-on without a fetch, jumps, rapid skips, a seek during preroll, the queue rewritten while playing, out-of-order arrivals, a whole failed video skipped with one stream attempt), `test_split_service.py` (11: requests, failures, edits surviving detection, start over, phone requests answered through the file, lists following songs, splitting before naming, a busy Shazam), `test_importer.py` (10).
- Android: 125 passed, including `SplitsTest` (24), `SplitQueueTest` (5, Robolectric) and `SpotifyImportTest` (15). `TopPlaylistsTest` "newest first" no longer flakes (two edits could land in the same millisecond).
- **The owner's YouTube playlist "Outlaw country in southern rock with touch of hip Hop"** (20 items, 12 of them 10 minutes or longer), opened and played in the real desktop window from a throwaway home:
  - all 12 long videos were split: 5 by chapters, 7 by silence
  - the 20 items became 105 songs, in the playlist's order, while it played
  - the queue matched the page exactly
  - 8 songs of the first mix played through with no break
  - Shuffle put songs from 20 different videos in its first 20 places
  - the videos without chapters took 12–100 s each to split
  - Shazam knew none of their songs (they appear to be AI-made); naming now gives up on such a mix after about a minute
- Desktop GUI run (pG2aljzW-T8 in a playlist):
  - the playlist and favourites became its 13 songs
  - song 1 rolled into song 2 with one stream fetch in total
  - a jump, Previous, rename, join and split here all worked, and the playlist and queue followed
  - both sync files were written
  - Spotify import: "All Out 80s" was read with the 100-song cap, 15 of 15 sampled songs matched exactly, and the playlist was created
- Android emulator (api36), debug build:
  - chapters found and the playlist rewritten
  - song 1 → 2 in the same stream ("in-stream … no seek", no extract)
  - a jump seeked within the stream; the notification shows the song and its own position
  - kill-and-restore resumed in "Hell Don't Scare Me" at 0:15
  - a desktop-written splits file was taken in, and the phone wrote its own missing entry back
  - rename, join and split here worked
- Android emulator (api34), Spotify import:
  - a share started the app cold and also reached it while running
  - "All Out 80s": 98 of 100 found; "Today's Top Hits": 50 of 50; an album: 10 of 10
  - the CSV route worked; adding to a same-named playlist added only the new songs; other shared text gave a friendly message

## 2026-12-10 — Plan: songs inside long mixes, catalogue sources, Spotify import (report only, no code changed)

### Added
- **What**: `docs/song-splitting-plan-2026-12-10.html`, a decision report on splitting hour-long YouTube mixes into songs, on Spotify/Deezer/MusicBrainz/Last.fm/ListenBrainz/Discogs as catalogue sources, and on an in-app Spotify playlist import. It has 12 decisions with answer buttons and comment boxes.
- **Why**: requested. It evaluates a pasted "Smart Track Splitting" proposal before anything is built.
- **Measured on the 9-video playlist "Outlaw country & southern rock with a touch of hip hop"**: 5 videos carry chapters (105 songs) and 4 have no timestamps in chapters, description or top 40 comments. On a chaptered video, ffmpeg `silencedetect=noise=-40dB:d=1` matched all 12 chapter boundaries within 1.4 s. On "Rock 'n' Rebels" (65 min, no timestamps), silence cuts plus the linked album's track lengths (iTunes lookup) named all 20 songs, 19 within 2 s. A local spectral comparison showed "Best Dark Country Songs" is 5 songs played twice. Streaming the 50 kbit/s audio through ffmpeg takes 16 s and 24 MB per 65 min.
- **Main conclusions**: use chapters, description timestamps, album alignment and silence detection, and drop fingerprinting and ML segmentation. Play consecutive songs of one video through one un-clipped stream on both apps (Media3 clipping is not gapless with Opus). Don't use the Spotify Web API: since Feb 2026 dev-mode apps read only the owner's playlists, and the Developer Policy forbids combining Spotify content with other services' streams. Deezer is keyless for covers and album lengths but offers 30 s audio only.

## 2026-11-24 — Song radio: a song you looked up and heard out starts its own radio (v1.15.0)

### Added
- **What**: search for a song, play it to the end, and a radio built from that song follows — on the desktop and on Android. It takes YouTube Music's radio for the song (style, mood, feeling) and threads more by the same band through it: the second track and every fourth after that, eight at most. The song itself stays in the queue as the thing just played; a "Radio from “…”" toast says what happened.
- **Why**: requested. Until now the next search result followed, which is usually the same song again — live, remastered or a cover.
- **What**: it only happens when the song was actually listened to (half of it or more), so dragging the seek bar to the end does not start a radio. Skipping goes to the next search result as before. Playlists, albums and radios are never replaced, and repeat-one wins.
- **What**: other recordings of the same song ("- Live", "(Remastered)") are kept out of the radio, and a SoundCloud, Bandcamp or local song is matched to the catalogue first so it gets a radio too.
- **Rules in one place per platform**: `desktop/muzika/radio.py` and `android/.../sources/SongRadio.kt`, pure and mirrored, with the same tests on both sides.

### Changed
- **Desktop**: the radio is fetched while the song is still playing, so it starts as promptly as any next track. Search rows now mark the queue as coming from a search (`source="search"`).
- **Android**: the radio's first track is handed to ExoPlayer in place of the next search result before the song ends, so playback crosses over without reaching `STATE_ENDED` — which is what keeps it alive in the background.

### Tests
- Desktop: 106 passed (13 new in `tests/test_song_radio.py`: the blending rules, and the real player with a fake catalogue).
- Android: `SongRadioTest` (8 new) passes. `TopPlaylistsTest."playlists with no plays still appear, newest first"` failed in 2 of 3 runs and passed in 1; it creates two playlists in the same millisecond and is not touched by this change.
- Android 14 emulator, debug build: searched "black keys heavy soul", played the 2:09 result with the app in the background; at its end playback went straight into the radio (51-track queue, source `songradio:…`), no gap, no crash.

### Library
- New playlist **Modern Dirty Fuzz Blues and Blues Rock** (300 songs), written into `muzika-library.json`: 237 from the Spotify playlist of that name (243 listed, 4 of them repeats, 2 not on YouTube Music: "Coming Home" by Hidalgo/Dickinson/Nanji and "Done Loving You" by Chase Walker Band) plus 63 related songs picked from the radios of 60 of its tracks, two per artist at most.

## 2026-10-10 — The widget and the shade follow the desktop with the app closed (v1.14.4)

### Fixed
- **What**: with Muzika paused on the phone and the desktop playing on, the home-screen widget and the media card in the shade now switch to the desktop's song while the app is closed or in the background. Before, they stayed on the phone's last song ("Rusty Cage") until the app was opened.
- **Why**: reported with screenshots. Only the open app ever looked at `muzika-nowplaying.json`: its 4-second check lived in the app's screen, and the widget read the file only when it redrew.
- **What**: the shade's media card shows the song play will continue, including one taken over from the desktop or restored after a restart. Media3 hides the card whenever the player is empty, and taking over a session emptied it. A silent stand-in the length of the track now sits paused at the right spot. It carries the title, artist and artwork, costs no network, and play still fetches the real stream first.
- **What**: swiping the paused card away no longer leaves the track loaded but idle, which made the next play silent. The card also stays dismissed when the desktop moves on, until something is played on the phone.
- **What**: Android 8–12 could not play YouTube at all; the app crashed on the first stream (`NoSuchMethodError: URLDecoder.decode(String, Charset)` inside NewPipeExtractor; that method exists only from Android 13). Desugaring now uses `desugar_jdk_libs_nio`, as NewPipe itself does.
- **Why**: found by the emulator tests below on Android 11.
- **What**: Android 8–10 could not read or write the sync folder: the storage permissions were never asked for, and writing was not even declared. Every save failed with "Permission denied". The app now asks on launch. On Android 10 it also opts into legacy storage.
- **Why**: found by the emulator tests on Android 8.0 and 9.
- **What**: pressing play on the widget no longer gets the app killed when the stream fails in the first seconds. The playback service used to be started as a foreground service before the stream had even loaded. Android gives such a service 5 s to go foreground, and Media3 only does that once sound plays. A YouTube 403 in that window ended in "Bringing down service while still waiting for start foreground" and an ANR. The service is now bound instead, and Media3 goes foreground by itself when sound starts.
- **Why**: hit on the Android 8.0 emulator during these tests.

### Added
- **Player**: while paused, it checks the handoff file every 4 s for as long as its process is alive, app open or not. A "Picked up … from …" toast appears only while the app is on screen.
- **`HandoffJob`**: wakes the app when the handoff file changes while it is not running. One job listens to MediaStore, which from Android 11 sees every file Syncthing renames into place; a 15-minute periodic job covers older versions. Both are scheduled only while a widget is placed.
- **`android/tools/emulator-tests/`**: scripts that boot emulators, place the widget through the launcher and run the handoff scenarios (see its README).

### Changed
- Media3 "unstable API" uses are marked as opted in, so `lintDebug` reports no errors (it reported 19 before). Warnings are unchanged at 31.
- Desktop: no behaviour change. The version is 1.14.4 so it matches the tag.

### Tests
- **Emulators, one per Android version: 8.0, 9, 11, 12, 13, 14, 15, 16** (API 26, 28, 30, 31, 33, 34, 35, 36):
  - every check passed on every version (T1–T6, final build on 8.0, 9, 11, 12, 14 and 16)
  - widget play with the process killed reached the foreground with no ANR (8.0, 9, 12, 14, 16)
  - with the network cut mid-start (8.0, 9), there was no ANR
  - moving on to the next track while playing in the background stayed in the foreground (14)
  - **Results**:
    - 8.0 and 9 failed T6 (Permission denied) until the permission fix
    - 11 crashed in T5 until the desugaring fix
    - on 9, the widget missed a full-run check twice, each time right after the harness had opened the app; 0 misses in 10 repeats in a row
- **Android unit tests:** 73, all passing. 4 new tests in `HandoffJobTest`:
  - no jobs without a widget
  - both jobs with one
  - none with Dropbox
  - a fresh process's widget redraw shows the desktop's song
- **Desktop suite:** 93 passed.
- `TopPlaylistsTest` "newest first" failed in 2 of 4 runs, as before; it is unrelated (two playlists created in the same instant).

## 2026-10-10 — Desktop Settings: Syncthing status, no Dropbox help in folder mode

### Fixed
- **What**: with Method set to "Synced folder", the Dropbox row "How to get a token" no longer shows.
- **Why**: reported from a screenshot of the desktop Sync settings. The row was never hidden, so it showed up next to the folder settings.

### Added
- **What**: a **Syncthing** row under the sync folder. It says whether this computer's Syncthing shares the folder, and under which id. It also says the desktop reads the API key by itself, and that on the phone the key is pasted in Muzika's Settings.
- **Why**: v1.14.3 added an API key field on Android only, and the desktop had no way to show that it needs none.

### Tests
- **Desktop, 2 new tests:**
  - the status text for a shared folder, an unshared folder and no folder
  - the status text with no Syncthing set up
- **Desktop suite:** 93 passed. The dialog was rendered and checked by eye.

## 2026-10-10 — A pause on the phone reaches the desktop in seconds (v1.14.3)

### Added
- **What**: Android Settings → Sync → **Syncthing API key**. With the key set, Muzika asks the Syncthing app to scan `muzika-nowplaying.json` the moment it writes it, and the library file after an export. **Test Syncthing** says whether Syncthing answered, whether the key is right, and whether it shares the sync folder. Saving the key runs the same check.
- **Why**: reported ("still not syncink properly"). The phone had moved on to "Fake ID" and paused, but the PC still showed the 11:14 session 20 minutes later. Syncthing on Android does not notice another app's writes, and its full rescan runs hourly. The suggested workaround, a 60 s rescan interval, is not in the Syncthing app's folder screen, only in its Web GUI.

### Details
- The key cannot be read automatically: Syncthing-Fork keeps it in private storage. The desktop already reads it from `config.xml`.
- The phone's Syncthing API is on `127.0.0.1:8384`. Muzika tries HTTPS first, accepting Syncthing's own certificate, then plain HTTP. The HTTPS path has not been tried against a real phone yet: Syncthing is stopped on the test Pixel. That certificate is accepted only for the loopback address, and cleartext is allowed only for `127.0.0.1`.
- The folder is found through `/rest/config/folders` by its path, `/sdcard` and `/storage/emulated/0` counted as the same. A Syncthing folder that contains the Muzika folder works too.
- Nothing is sent without a key, or when the backend is Dropbox. Failures are silent: Syncthing paused by its run conditions costs one failed request.
- Desktop: no behaviour change. The version is 1.14.3 so it matches the tag.

### Tests
- **Android, 5 new tests (`SyncthingTest`)** against a stand-in Syncthing API on loopback:
  - the file just written is the one scanned, in the right folder, with the key
  - a sync folder inside a bigger Syncthing folder is scanned by its path in there
  - with no key, no request is made
  - the Settings check reports a wrong key, an unshared folder, and Syncthing not running
  - `Handoff.publish` writes the file and asks for the scan
- **Android suite:** 69 tests. SyncthingTest passed in three full runs in a row. In one of those runs the network-dependent TopPlaylistsTest failed, as it sometimes does. `assembleDebug` builds. Lint adds two warnings, both for the self-signed-certificate trust, which only applies to 127.0.0.1.
- **Desktop suite:** 91 passed.

## 2026-10-10 — What the phone is playing shows up on the desktop by itself (v1.14.2)

### Fixed
- **What**: a pause on the phone now appears in the desktop app as soon as Syncthing delivers it. The song shows in the player bar, with a "Picked up … from Nothing Phone (3)" toast. Before, it stayed at "Nothing playing" until you pressed play or clicked the window. The phone app works the same way while it is open.
- **Why**: reported. After pausing on the phone and waiting a few minutes, the desktop still said "Nothing playing".

**What actually happened**, from Syncthing's event log:
- The phone app (v1.14.1, confirmed in Obtainium) wrote `muzika-nowplaying.json` at 11:14:46. It was correct: "Good Morning Freedom", Blue Mink, 1:24.9 into the shuffled 465-track MyTop, paused.
- **Phone-side delay.** The phone's Syncthing announced the file only at about 11:19:25, after a burst of reconnects. Its connection to the PC kept dropping with `read timeout`. Android was holding Syncthing back in the background, and it only picks up another app's write at its next scan.
- **Desktop-side gap.** When the file did land at 11:19:33, the desktop app took no notice. Taking over waited for a press of play or a window click, so the window kept saying "Nothing playing".

**Changes.**
- **Desktop.** Watches `muzika-nowplaying.json` like the library file. A delivery while not playing is taken over within a second.
- **Desktop.** Asks Syncthing to scan straight after writing its own handoff file, as the library file already did. The phone sees a desktop pause without Syncthing's own watcher delay.
- **Android.** Checks every 4 s while the app is open. This costs a file stat, and the file is only read when it changed. The phone's FUSE storage does not reliably report another app's writes, so the check polls rather than relying on change notifications.
- **Desktop version** is now 1.14.2. This is the first release since the release workflow started checking the desktop version against the tag.

**What code cannot fix: the phone's Syncthing.**
- Research into Syncthing-Fork (the Android Syncthing app, `com.github.catfriend1.syncthingfork`) found no intent another app can use to ask it to rescan.
- Its only remote control is start, stop and follow, and that is off unless "Service Control by Broadcast" is enabled in its settings.
- On Android it sees other apps' writes only through file-change notifications, which are not guaranteed, and a full rescan every 3600 s by default.
- On the phone: give the Muzika folder a short full-rescan interval (60 s is cheap for a folder this small), and exempt Syncthing from battery optimisation.

### Tests
- **Desktop, 2 new tests:**
  - a real Gio file monitor, with the file written under Syncthing's temporary name and renamed into place, triggers the takeover
  - writing the handoff file asks Syncthing to scan that folder
- **Desktop suite:** 91 passed.
- **Android suite:** 64 tests, all passing. `assembleDebug` builds.

## 2026-10-10 — The GNOME app shows its real version

### Fixed
- **What**: the desktop About dialog said **1.0.0**. It now says **1.14.1**, the release it belongs to.
- **Why**: reported from the About dialog. Android takes its version from the git tag at release time. The desktop had its own version, written twice (`app.py` and `pyproject.toml`), and nothing ever compared it with the tag, so it stayed at 1.0.0 through every release.

### Changed
- **One place for the desktop version**: `desktop/muzika/__init__.py` (`__version__`). `pyproject.toml` reads it (`dynamic = ["version"]`), and the About dialog shows it.
- **The release workflow checks it.** A `v*` tag whose number differs from `__version__` now fails before anything is built. A release therefore needs the version bumped first: edit `__init__.py`, commit, then tag.
- **`tests/test_version.py`** keeps `__version__` equal to the newest `(vX.Y.Z)` in the CHANGELOG headings, and keeps `pyproject.toml` from repeating the number.

No new release tag: the desktop code is unchanged apart from the label, and the Android app was already 1.14.1. Desktop suite: 89 passed. The installed copy (`~/.local/share/muzika/venv`) was reinstalled and reports `muzika-1.14.1`.

## 2026-10-10 — A paused player no longer starts playing by itself (v1.14.1)

### Fixed (Android and GNOME)
- **What**: a paused player stays paused. A stream that fails in the background now just leaves the song and the spot where they were. Play fetches a fresh stream and carries on from exactly there.
- **Why**: reported during the v1.14.0 tests. The Pixel was left paused on "cardigan" and found 25 minutes later on the next song, "Afterglow". That is music out of nowhere, in a pocket. With handoff it also made the phone the "newest" session, so the desktop would then have picked up the phone's song instead of its own.

**Cause.** Every recovery path ended in play, on both platforms:
- the retry after a stream error
- the skip after a second error
- the skip after a song could not be resolved
- a stream that finished resolving after you had already pressed pause

YouTube answers 403 once a stream URL goes stale, and a paused player can still be fetching ahead. So the error arrived while paused, and the "recovery" started the music.

**Fix.** Each player now tracks whether you *want* sound, separately from whether there is any. Nothing automatic starts playback without it.
- **Android.** `wantsPlay` is set by play and by starting something. It is cleared by pause from any source: the app, the notification and lock screen (`QueuePlayer` now routes play and pause through the queue), unplugged headphones, and lost audio focus. A stream error while paused **parks** the track: the dead stream is dropped and the song and position are kept, the same state as a track restored after a restart. Pressing pause while a song is still being fetched now counts as a pause, and the fetch no longer starts it.
- **GNOME.** The same rule, on `_intended_playing`. Loading sets it, and pause clears it. A pipeline error while paused parks the track at its last position. A song that cannot be resolved is skipped only if you are still listening when the skip comes due, and pausing cancels that skip.
- **GNOME, also fixed.** The stale-stream (403) retry while playing restarted the song from 0:00. It now resumes where the stream died, as Android already did.

### Verified on the Pixel (release v1.14.1)
- **Setup.** Played "Gimme All Your Lovin'", paused at 0:22, then turned the Pixel's network off (`svc wifi/data disable`). Simply pausing did not trigger an error, because the player had already buffered ahead. A seek to 3:11 while paused and offline forced a fetch, and ExoPlayer reported a real `Playback error … UnknownHostException (no network)`.
- **While paused.** The app stayed on the same song at 3:11. It did not skip and made no sound. This is the situation that started "Afterglow" by itself in v1.14.0.
- **After the network came back.** Play fetched a fresh stream and carried on from 3:11 (191.1 s, then 196.9 s five seconds later).

### Tests
- **Android `PausedErrorTest`, 3 cases:**
  - a stream that dies while paused keeps the song, the spot and the silence
  - while playing, a failure is retried once and then skipped in shuffled order
  - pausing during a fetch keeps the song from starting
- **Android full suite:** 64 tests, all passing. `assembleDebug` builds.
- **Desktop, 4 new cases** on a real GStreamer pipeline. A real 403 is posted on the bus:
  - paused stays silent and on the same song at the same spot, and play resumes from there
  - while playing, a stale stream is fetched again and carries on past where it died
  - pausing during a slow resolve keeps it silent
  - an unresolvable song is skipped only while listening
- Three of those four **fail against the previous `player.py`**, which shows they reproduce the bug. The fourth passed before too, because the old retry also played on.
- **Desktop full suite:** 87 passed, three runs.

## 2026-10-10 — Carry what's playing between the desktop and the phone (v1.14.0)

### Added
- **What**: pause on the desktop, press play on the phone (app, widget or mini player), and the phone carries on with the same song, from the same spot, in the same shuffled order. It works the other way round too. Play takes over the other device's session automatically whenever that session is the newer one.
- **Why**: requested. The choice was automatic takeover rather than a separate "Continue from…" button.

**How.** A new file, `muzika-nowplaying.json`, sits beside the library file in the synced folder. The format is in `docs/sync-format.md` under "What is playing".

- **Writing.** Each device writes the file when its own playback changes: a track starts, play or pause, a seek, or a queue, shuffle or repeat change. Writes settle for 1.5 s and are skipped while a stream is resolving. There's no timer: while the writer is playing, a reader works the position out from when the file was written, walking through the shuffled order by track length. Each device also writes the file when it quits.
- **Takeover.** It happens on play, skip or back while not playing, when the window or app comes to the front, and when the widget redraws. The other device's session is taken over if it is newer than this device's last change. It arrives paused, with a toast: "Picked up "Mine" from Pixel 7 Pro".
- **Separate from the library file**, because it changes at every track. Inside the library file it would keep rewriting that file and cause sync conflicts.

**Guards.**
- A device never takes over its own write. Each install has a random `device_id`.
- The same remote session is never taken over twice. Without this, an other-device clock running ahead keeps that session "newer" forever, and every widget redraw would take it over again from the top. The Android tests caught this.
- A writer killed mid-song is wound forward for at most two hours.

**Desktop: restart survival.** The desktop had no saved state at all, so closing the window lost the queue. It now keeps the queue, shuffle order, track, position and repeat in `~/.local/share/muzika/session-*.json`, like the phone does since v1.13.0. A restored track resumes at its position without the start being heard: the pipeline prerolls paused, seeks once prerolled, and only then plays.

**Limits.**
- **Speed.** A pause reaches the other device as fast as Syncthing carries the file.
- **No remote control.** Starting on the phone does not pause the desktop.
- **Folder backend only.** Dropbox sync has no folder for this file.

### Verified end to end (release v1.14.0 on the Pixel, the real desktop player on Fedora)
The desktop player ran in a harness against a scratch sync folder, with real YouTube streams through yt-dlp, so nothing reached the real `~/Muzika-Sync`. The file moved between the devices with `adb push` and `adb pull`, standing in for Syncthing.

- **Desktop → phone.** The desktop shuffled "blues rock" (657 tracks), skipped once and paused "You Enjoy Myself" at 0:12.0. On the phone, play on the widget picked it up and played from 0:12; the app stayed closed. Skip on the phone then played "Gimme All Your Lovin'", the desktop's next track in its shuffled order.
- **Phone → desktop.** The phone paused at 0:21.6 and wrote its file ("Pixel 7 Pro", `playing: false`). The desktop, started fresh, already showed that track before play was pressed. Play resumed it at 0:21.6, track 3 of 657, with the same upcoming order ("Sub", "Leave The Light On").
- **Cleanup.** The test file was deleted from the Pixel afterwards. The Pixel's Syncthing is disconnected, so nothing reached the other devices.
- **Desktop install updated.** The installed desktop app (`~/.local/share/muzika/venv`) was reinstalled from this commit while it was not running.

### Seen during the test, not fixed here
The Pixel had been left paused on "cardigan". About 25 minutes later its widget showed the next track, "Afterglow", so the player had moved on by itself. The likely path is the one seen at 10:12 that morning: a stream error while paused (YouTube 403 on a later range request) triggers the retry and the error-skip. Both call play unconditionally, so a paused player can start playing on its own. With handoff this matters more: a phone that wakes itself this way claims the "newest session". The desktop's error path has the same shape.

### Tests
- Android `HandoffTest`, 10 cases:
  - the format both ways
  - winding forward across tracks and with repeat
  - the two-hour cap
  - only newer, only other devices
  - no folder means no file
  - the player takes a session over once, even with a clock running ahead
- Desktop `test_session_handoff.py`, 14 cases. Pure ones pin the format, including a literal copy of what Android writes. Three run a real GStreamer pipeline over a generated WAV:
  - reopening resumes at the saved spot and never plays from the top on the way
  - play takes over the phone's newer session and announces it
  - playing here writes the file, pause marks it stopped, and quitting writes at once
- Android full suite: 61 tests, all passing. `InnertubeTest` (live API) and `TopPlaylistsTest` each failed once and then passed twice on rerun, so both are flaky. `TopPlaylistsTest` creates two playlists within the same millisecond, an existing test problem.
- Desktop full suite: 83 passed, three runs. `ruff --select E9,F63,F7,F82` is clean.

## 2026-10-10 — Play on the widget resumes yesterday's song instead of opening Home

### Fixed
- **What**: the widget's play, next and previous now carry on from where you stopped - same track, same playlist, same shuffled order, same spot in the song - even after Android has killed the app. That holds for 30 days after the last listen.
- **Why**: reported. You paused "Kryptonite" in a shuffled playlist one evening. The next morning the widget still showed it, but pressing play opened the app for a split second and then landed on Home.

**Cause.** The queue lived only in memory. Android reaps a paused music app overnight, and the launcher keeps showing the widget's last picture, so it still read "Kryptonite". But the player behind it was empty, and the widget's rule for "nothing loaded" was to open the app. The flash of the playlist was the task's old screenshot, and Home was the cold start.

**Fix.** A new `player/Session.kt` keeps the playback state on disk in two files under the app's private storage. The queue and its shuffled order go in one, written only when they change, because a 657-track playlist is ~150 KB. The current track, its position and the repeat mode go in the other, written on every track change, on pause and every 10 s while playing.

On start, the player reads the saved state back. Nothing is loaded into ExoPlayer at that point, so no stream is resolved for a song nobody has asked for yet. Pressing play, from the widget, the mini player or Now Playing, then fetches the stream and starts the song at the saved position. Seeking before pressing play moves that position. Previous restarts the song.

- **The widget** reads the session too. After a reboot it shows the saved track and progress rather than "Nothing playing". A tap shows **Starting…** while the stream resolves. The broadcast stays open, for at most 9 s, until sound starts, because once the widget's receiver returns nothing keeps a freshly started process alive. With no saved session at all, it still opens the app.
- **Opening the app** after a reap now shows the saved track, paused, in the mini player.
- **Mismatched files.** The two files are written separately, so they can disagree if the process dies between writes. The position file names its track, and it is only trusted where that track actually sits in the queue. Otherwise the track is looked up by id. If the track is gone, the queue starts from the top at 0:00 rather than applying another song's position.
- **Expiry.** A session older than 30 days is ignored, which more than covers the week asked for. Listening refreshes the age, not only editing the queue.

### Tests
- `SessionTest`, 9 cases, all passing:
  - the shuffled order, track and position round-trip exactly
  - every track field survives, including Bandcamp and SoundCloud page URLs needed to re-resolve
  - a week-old session restores, and one past 30 days does not
  - a stale position follows its track by id
  - damaged files restore nothing rather than crash
  - the disk round-trip and clear work
  - `MuzikaPlayer.restore()` comes back paused on the right track at the right position
- Full unit suite: 51 tests in 12 suites, all passing. `assembleDebug` builds.

### Verified on the Pixel 7 Pro (release v1.13.0, over ADB)
The Pixel had a **debug** build of 1.11.1, which a release cannot update. It was uninstalled, with the user's approval, and the release APK (`CN=Muzika`, cert `a2ca9077…f9b75b`) installed in user 0. The widget was placed on the home screen by driving the launcher's widget picker with `input draganddrop`, so the "ADB cannot place a widget" note from 2026-10-01 no longer holds.

- **App restart.** Shuffled a 37-song playlist, skipped once and paused "Mine" at 0:38, then killed the process. A cold start showed "Mine" paused in the mini player. Play resumed it at 0:38, and two skips followed the saved shuffled order (The Great War, then All You Had To Do Was Stay).
- **Widget, process dead.** With no Muzika process running, play on the widget logged `Start proc … for broadcast NowPlayingWidget` and `Background started FGS: Allowed … BFGS denied: false`. The service went foreground, the saved track played, and the launcher kept focus, so the app never opened.
- **Widget, position.** Paused from the widget at 0:38.2, killed the process, pressed play on the widget: the same track resumed from 0:38.
- **Widget after a cold start.** Freshly placed with no process running, the widget showed the saved track rather than "Nothing playing".
- **Not testable from a shell.** `am broadcast` to the widget is refused because its receiver is not exported, so only a real tap on a placed widget exercises this path.

### Limits
- **No resume for the first song after updating.** The session that was lost before this build was never saved. Resuming starts working from the first song played on the new version.
- **Seen during the test, not fixed here.** One track ("All You Had To Do Was Stay") failed with HTTP 403 twice. The automatic skip that followed started the next song even though pause had just been pressed: a skip after an error ignores a pause. That behaviour predates this change.

## 2026-10-02 — "blues rock", and duplicates that slipped the old key

### Added
- **What**: a new "blues rock" playlist holding 657 tracks, merged from three Spotify CSV exports (192 + 226 + 320 rows)
- **Why**: requested
- **How**: the three lists overlap, so 738 rows reduced to 675 distinct songs before any lookup. 659 resolved; 13 of those are a loose length match, so they may be a different take. Five did not resolve at all and were left out rather than filled with a near-miss, all of them obscure: bLandPoe, Walerka, McLoud, The Healing Factory, PerSonic.

### Fixed — duplicates the import had let through
A word-overlap sweep across every playlist found four pairs that were genuinely the same
song entered twice. The duplicate key compared normalised strings, which missed two
classes:

- **"&" read differently from "and"**, so "Pride & Joy" and "Pride and Joy" were two songs.
- **Bracketed text was dropped**, which works when it trails but not when a title *opens*
  with it: "(I'm Your) Hoochie Coochie Man" and "I'm Your Hoochie Coochie Man (feat. …)"
  are one song and produced two different strings.

Removed, keeping the better copy of each: Pride and Joy (Stevie Ray Vaughan), I'm Your
Hoochie Coochie Man (Muddy Waters), Johnny B Goode (Chuck Berry, kept the correct
spelling), and Casablanca (kept "Jessica Jay" at the released length over "Jay Jessica" at
six minutes). MyTop is 465 and "blues rock" 657 as a result.

Four more pairs were examined and **left alone**, because looking alike is not being the
same song: Springsteen's "Born to Run" and "Born in the U.S.A."; Kingfish's "S.S.S." and
"Truth"; two Postmodern Jukebox arrangements of "All About That Bass"; and AC/DC's two
released versions of "Problem Child" at 5:46 and 5:25.

The key now compares significant words as a set, reads "&" as "and", and treats one title
contained in another as the same song. Containment alone was tried and is far too eager:
a title reducing to one word sits inside half the catalogue — "Born in the U.S.A." keeps
only "born", which is inside "Born to Run" — and one reducing to nothing, like "S.S.S.",
sits inside everything. So the contained title must carry at least two words of its own,
the artists must share one, and a title with no words left identifies nothing. Checked
against all nine cases above, including the ones that must *not* collapse: a live take
stays separate from the studio cut, and two artists' "Hallelujah" stay apart.

## 2026-10-02 — Filling out "Metal works" from a Spotify export

### Added
- **What**: 199 tracks from a 200-track Spotify CSV export, taking "Metal works" from 6 to 205 tracks
- **Why**: requested; the playlist had barely been started
- **How**: the same artist-verified, duration-matched import used for MyTop and "blues and more"

All 200 rows resolved and none needed a loose length match. One was already present and
was skipped.

The duplicate sweep flagged two rows, both artifacts of the check rather than real
duplicates, and both from titles whose distinctive words disappear:

- "I Am The Primal Fear" by Primal Fear — once the short words go, the title *is* the
  artist's name, so it matches every Primal Fear track in the playlist.
- "F.T.W. 84" by Rob Zombie — an initialism leaves nothing at all behind, so it matches
  on the artist alone.

In both cases the correct track is present once, at the right length. No repeated video
ids, no missing covers.

## 2026-10-02 — The desktop kept showing a playlist's old song count

### Fixed
- **What**: "blues and more" reached 273 tracks and the phone showed it at once, while the desktop went on saying 100 songs in both the sidebar and Home
- **Why**: the window rebuilds its views after importing the sync file, but only when the import reported something new. Here it correctly reported nothing: the rows were already in the database, because the import had been run against it directly. "Nothing imported" was being read as "nothing to show", so the views kept their stale counts with the real ones sitting underneath.
- **How**: rebuild the views whenever the import succeeds, and only announce it when something actually arrived. The two questions are not the same one.

This is the general case of anything other than the running window writing to the
database — a second instance, or an import run from a script — not just of how these
tracks happened to get there.

A refresh triggered this way no longer schedules an export. There is nothing of ours to
send back when the change came *from* the sync file, and writing anyway made every
incoming change bounce straight out again.

### Verified
Six tests on the decision, 69 green across the desktop suite, lint clean. Mutation-checked:
restoring the old "only refresh when something changed" rule does fail the two tests that
cover it, so they are not vacuous.

### Deploy
`desktop/install.sh` into the existing virtualenv at `~/.local/share/muzika/`.

## 2026-10-02 — Filling out "blues and more" from a Spotify export

### Added
- **What**: 173 tracks from a 175-track Spotify CSV export, taking "blues and more" from 100 to 273 tracks
- **Why**: requested; the playlist only had what had been added by hand
- **How**: the same artist-verified, duration-matched import used for MyTop

Every one of the 175 rows resolved, and none needed a loose length match — unusually clean
for a blues list, where live takes and remasters normally muddy the lengths. Two were
already present and were skipped.

Only two overlapping was worth checking rather than assuming, since 100 tracks is exactly
what a Spotify embed caps at and would have suggested this was the same playlist imported
twice. It is not: of the 273 entries, 128 do not correspond to any row in the CSV, so the
playlist was built from somewhere else and the two lists genuinely barely overlap.

Duplicates were audited three ways afterwards rather than trusted: no repeated video ids,
no CSV row matching more than one entry in the playlist, and a pairwise word-overlap sweep
across all 37,128 pairs. That sweep flagged one pair, Kingfish's "S.S.S." and "Truth",
which collide only because both titles are short enough that the artist's name dominates —
different songs, correctly both present. Every track has a cover.

## 2026-10-02 — A playlist changed on the desktop now reaches the phone without a relaunch

### Fixed
- **What**: a playlist edited on the desktop did not appear on the phone until the app was killed and reopened
- **Why**: the phone read the library file exactly once, when the main screen first composed, which in practice is once per launch. Syncthing had already delivered the file within a couple of seconds — the app simply never looked at it again. The desktop player has watched its copy since the beginning; the phone never did.
- **How**: the phone now watches the sync folder while it is in front, and checks again every time it is resumed.

Two mechanisms, because on Android neither is enough alone:

- The folder is watched rather than the file. A sync client writes a temporary file and renames it into place, so the inode a watcher had opened is not the one that ends up holding the library. Watching the name inside the directory is what catches the rename — watching the file would have looked correct and quietly never fired.
- `/storage/emulated/0` is a FUSE mount, where inotify does not reliably report writes made by a *different* app — and the writer here is always a different app. So the file's size and timestamp are also checked every four seconds while the app is in the foreground. When the event does arrive the reload is immediate; when it does not, the wait is a few seconds instead of a relaunch.

The player's own writes are not read back as news. Instead of ignoring events for a few seconds after writing — which leaves a window where a real incoming change is mistaken for the echo and thrown away, failing in exactly the way the original bug did — the file's fingerprint is recorded as the app leaves it. Anything that does not match is somebody else's change, however soon it lands.

Watching only pulls; local edits are already pushed as they happen. That keeps two devices from taking turns rewriting the file. A playlist that arrives this way also refreshes the widget, so it shows up on its second row too.

### Changed — the desktop writes sooner
The desktop waits after a change before writing the sync file, so that adding
ten songs writes once rather than ten times. That wait was five seconds, which
made it the largest single delay in the whole chain — longer than the transfer
and longer than the phone noticing the new file. It is now two, which a burst of
edits still arrives well inside.

Desktop → phone end to end is now roughly three to six seconds, against the
relaunch it used to take.

### Verified
Six tests on the watcher, and the suite is 42 green. The own-write guard was mutation-checked — removing it does fail the test that covers it, which is how I know that test is not vacuous. Syncthing itself was ruled out first: the phone reported the folder 100 % complete with nothing pending, so delivery was never the problem.

### Deploy
`./gradlew :app:testDebugUnitTest` on the Debian toolchain — 42 tests, all green. Desktop:
63 tests green, lint clean. Released as **v1.12.0**, built and signed by CI from the tag.

The signing certificate matches v1.9.1 (`a2ca9077…f9b75b`) and the versionCode went
10901 → 11200, so it installs over the existing app as an update — no uninstall, and the
library on the phone is kept. v1.12.0 is the first release since v1.9.1 and also carries
the three tags that were made locally and never pushed (v1.10.0, v1.11.0, v1.11.1).

**Not yet verified on a device.** No phone was attached, and the Nothing Phone 3 has no ADB at all. The one thing a device would settle is whether inotify fires across apps on that FUSE mount; the four-second poll exists precisely so the fix does not depend on the answer.

## 2026-10-02 — Importing the full Spotify playlist into MyTop

### Added
- **What**: the remaining tracks from the 467-track Spotify export, taking MyTop from 113 to 467 tracks
- **Why**: the earlier import could only read the 100 tracks Spotify's embed exposes; the CSV export carries the whole playlist
- **How**: each row is searched on YouTube Music and accepted only when the artist matches, so a same-titled song by somebody else is never substituted. The CSV's `Duration` column settles which take to take — within 25 seconds of Spotify's length — which separates a studio cut from a live or extended one.

Duplicates were skipped three ways: against what MyTop already held, against repeats inside the CSV itself, and again on the resolved match, since two different CSV rows can point at the same YouTube track. 354 added, 0 duplicate ids and 0 duplicate title+artist pairs afterwards, every track with a cover.

Two rows needed the spelling fixed before they resolved: the CSV says "Mandowar" for Manowar, and credits "Clint Eastwood" to Electronic Swing Orchestra rather than Gorillaz. Two did not resolve at all and were left out rather than filled with a near-miss: "Booyaka 619" (WWE/P.O.D.) and Rockpile's "Play That Fast Thing (One More Time)".

The library file was written and Syncthing asked to scan it, so the phone picks the playlist up without waiting.

## 2026-10-02 — Giving covers back to tracks already played without one

### Fixed
- **What**: Recently played still showed blank covers after the artwork fix — the fix applied to newly played tracks, but everything already stored without a cover stayed blank
- **Why**: I claimed those would repair themselves. They only would if you happened to play the same track again, which for a radio track is unlikely. That was wrong, and the gaps stayed.
- **How**: the app now repairs them on launch, quietly and in the background. First from playlists and favourites, where the cover is already known and nothing need be fetched; then by looking up whatever is left. It touches only rows missing a cover, a handful at a time, so it costs nothing on a healthy library.

On this library: 10 tracks were blank, 1 was filled from a playlist with no network at all, 8 more were resolved by lookup. The last one does not resolve — the id no longer returns anything — and is left alone rather than given something invented.

### Checked — Android does not share the fault
Its radio parser reads the thumbnail from its own JSON path and always did. Probed live against four paths: search songs 20/20 with artwork, artist page 5/5, radio 50/50, artist catalogue 151/151. No change needed there.

### Noted
`window.py` had no logger, so the first line of logging added to it would have thrown `NameError` at runtime. Lint caught it; one has been declared, matching the other modules.

## 2026-10-02 — Radio tracks arrived with no artwork

### Fixed
- **What**: everything played through a radio or an artist shuffle showed the placeholder note instead of its cover — in Now playing, Up next, and then in Recently played once it reached the history
- **Why**: a watch playlist, which is what a radio and an artist shuffle return, spells the field `thumbnail`. Search, album and artist results spell it `thumbnails`. The extractor read only the plural, so every radio track came back with nothing. Introduced with the artist radio and shuffle work, and missed because the artist page's own tracks come from a different endpoint and looked fine.
- **How**: both spellings are accepted, and a lone thumbnail object is tolerated as well as a list of sizes.

### Measured
| | before | after |
|---|---|---|
| radio tracks with artwork | 0/49 | **49/49** |
| artist shuffle with artwork | 0/49 | **49/49** |
| artist page (unchanged) | 5/5 | 5/5 |
| search results (unchanged) | 36/36 | 36/36 |

### Already stored
Of 253 history rows, 10 were saved without artwork; no playlist row was affected. Those repair themselves — each play writes a fresh row and the view takes the newest for a track, so playing one again picks up its cover.

## 2026-10-02 — The artist radio button said "repeat"

### Fixed
- **What**: the new radio button on the artist page was unreadable — an icon-only button in a row of icon-only buttons, drawn with the **repeat** symbol, which already means repeat on the player bar
- **Why**: Adwaita ships no radio-receiver icon. `radio-symbolic` sounds right but lives in the `ui/` set and is the form-control radio button, a plain circle, so reaching for it would have been worse.
- **How**: it is now a labelled **Radio** button, like Play and Shuffle beside it, so the meaning does not rest on an icon at all. The wireless arcs stand in for broadcast, and the tooltip says "Endless mix based on <artist>" rather than restating the label.

## 2026-10-02 — Desktop: shuffling an artist uses their whole catalogue

### Fixed
- **What**: shuffling an artist on the desktop played only the five songs listed on their page — "Shuffling 5 songs" for an artist with hundreds
- **Why**: the button shuffled whatever the page happened to show, which is a "top songs" shelf of about five. The same fault was fixed on Android last week; the desktop was left behind because that is where it was reported.
- **How**: YouTube Music publishes a shuffle playlist covering an artist's whole catalogue on the same page, and `ytmusicapi` already hands it over as `shuffleId` — it was being parsed and then ignored. Following it gives **234 tracks for P!nk instead of 5**. The page's own tracks remain the fallback for artists without one.

This is a better approach than the one taken on Android, which walks the album shelves and fetches up to twelve of them. Worth porting back.

### Added
An artist radio button on the artist page, from the `radioId` the page already carried — 98 tracks when tried.

### Measured
| | before | after |
|---|---|---|
| P!nk, shuffle | 5 tracks | **234** |
| P!nk, radio | not offered | 98 |

## 2026-10-01 — Widget playlists: artwork, and a tap that answers back

### Changed — covers instead of wrapped text
Each playlist is now its cover with a short label underneath, rather than a name that wrapped and clipped.

**Four, not five.** The widget has roughly 320dp of usable width. Five chips leave about 56dp each, which forces the cover down to ~40dp and the label under 9sp — smaller than is comfortable to read at arm's length on a home screen. Four gives about 72dp each: a 44dp cover with an 11sp label. Artwork alone was tempting and would have fitted five, but a playlist's cover here is just its first track's artwork, so two playlists can look alike; the label is what keeps them apart. The row needs more height for this, so it now appears above 150dp rather than 120dp.

### Fixed — tapping a playlist looked like nothing happened
Resolving a stream takes a second or two. In that gap the widget still showed the previous track with no sign the tap had landed, which reads as a dead button and invites a second press — and a second press would have started something else.

The tapped playlist's name now appears immediately, with **Starting…** beneath it, before anything touches the network. The real track replaces it the moment sound actually arrives. The name is read from the database rather than passed through the intent, so the acknowledgement is correct even for a widget drawn before the playlist was renamed.

Covers are cached once fetched, so a redraw does not refetch them, and the widget redraws itself when they arrive rather than waiting for the next update.

### Not verified on device
No widget is placed on the test phone's home screen and ADB cannot place one, so the layout has been built and its logic tested but not seen. Worth a look on the phone that has one.

## 2026-10-01 — Widget: a second row of your busiest playlists

### Added
- **What**: stretch the widget taller and a second row appears with up to four of your playlists. Tapping one shuffles it straight from the home screen.
- **Why "busiest"**: the order is counted from the listening history — every play of a track belonging to a playlist counts towards it — so a playlist you actually listen to rises above one you made and forgot. Playlists with no plays yet still appear, newest first, so a fresh library is not an empty row. Empty playlists are left out.
- Shuffled rather than played in order: the row is for putting something on, not for resuming a particular track.
- The widget now arrives two cells tall by default, and resizing re-renders. Without that last part it kept whatever it last drew, so stretching it appeared to do nothing — which is exactly what it did before this change.

### How the row is built
`RemoteViews` cannot inflate a list, so the four slots exist in the layout and are hidden individually when there is nothing to put in them. The row itself only shows when the widget is at least 120dp tall, decided **per widget** rather than once for all of them, since each can be a different size. The chip background has a light and a dark variant, like the rest of the widget, because `RemoteViews` inflate in the launcher's context and cannot read this app's theme.

### Tests
5 on the selection: that listening beats editing, that a fresh library still fills the row, that empty playlists are skipped, that it never returns more than the slots available, and that an empty library gives an empty row rather than an error. Android 35.

### Not verified on device
The Pixel has no widget placed on its home screen and placing one over ADB is not possible, so the row's appearance has not been seen — only its logic tested. The widget in use is on the other phone.

## 2026-10-01 — Car and headset skip buttons, artist radio, shuffling a whole artist

### Fixed — skip buttons from a car, headset or Bluetooth remote did nothing
- **Why**: those arrive as media-button key events, and Media3 decides whether to act on one by consulting the commands it has cached for the player. Muzika's queue is not ExoPlayer's — ExoPlayer holds one track at a time, so `QueuePlayer` advertises the skip commands itself, but nothing ever tells Media3 they appeared. The event was dropped before the player saw it.
- **Proof**: sending `KEYCODE_MEDIA_NEXT` to the phone — exactly what a car sends — left the track unchanged, and instrumenting `QueuePlayer` showed Media3 never called it at all, not even `hasNextMediaItem`.
- **How**: the session now handles the button itself, which sidesteps that bookkeeping. Verified on the phone: next advances the track, and previous steps back when pressed within five seconds or restarts the current one after that, which is the usual behaviour.

### Added — artist radio
A radio button on the artist page, seeded from their best-known song, which is what "more like this" means in practice.

### Changed — shuffling an artist plays the whole catalogue
The artist page lists a "top songs" shelf of five or ten tracks, and shuffle drew only from those, so it replayed the same handful. It now gathers the album and single shelves too and shuffles the lot. Albums are fetched in parallel and capped at twelve, since an artist with fifty records would otherwise mean fifty round trips before the first note; anything that fails is skipped rather than losing the gather.

### Noted
A test-loop fault is worth recording: `assembleDebug` without `-PmuzikaVersion` builds as version 1.0.0, so installing it over a newer release is refused as a downgrade. Those failures were being discarded, and several rounds of "testing" ran against stale code. Build test APKs with an explicit version above the installed one.

## 2026-09-27 — The shortcut icons vanished in dark mode on some phones

### Fixed
- **What**: the **Liked songs** and **Recently played** tiles showed a blank white square in dark mode on a Nothing phone, while looking correct in light mode and correct on a Pixel
- **Why**: the icon was drawn with a hardcoded `Color.White` on a background of `colorScheme.primary`. That only works on a palette where `primary` is dark. Nothing OS supplies a **monochrome dynamic palette**, so in dark mode `primary` *is* white — white icon, white background, nothing to see. In light mode the same palette makes `primary` black, which is why only dark mode was affected, and the app's own green palette pairs a light `primary` with a dark `onPrimary`, which is why a Pixel showed it correctly.
- **How**: the icon now uses `colorScheme.onPrimary`, which is by definition the colour Material intends to sit on `primary`, so it is correct in every scheme — the app's own, and any wallpaper-derived one. A caller-supplied tint is an arbitrary colour rather than a theme role, so that path picks whichever of black or white actually contrasts with it.

`tintFor`, used by the mood tiles, always returns lightness 0.55 whatever the theme, so white text on those is stable and was left alone.

### Verified
Builds clean and the suite passes. The visual check on the test device was cut short — the phone locked itself mid-test — and the device that actually shows the fault is not reachable over ADB, so the fix rests on the palette reasoning above rather than a screenshot.

## 2026-09-27 — Android: coming back from a result no longer wipes the search

### Fixed
- **What**: searching, opening a result and pressing back left an empty search box with no results and the keyboard up, as though the search had never happened
- **Why**: the root renders a tab only while nothing is pushed on top of it. Opening a result pushes a screen, so the Search tab leaves composition entirely and every `remember` inside it — the query, the filter, the results — is discarded. Coming back rebuilt it from scratch.
- **How**: that state now lives outside composition, so back returns to exactly the search you left. `searching` is deliberately left behind: the coroutine running a search is tied to composition and cancelled on the way out, so a spinner restored on return would never stop.
- The auto-focus was already conditional on there being no submitted query, so restoring the query also stops the keyboard reappearing over the results.

### Fixed — while in there
The offline state was declared and read but **never assigned**, so it could not appear at all: a search that failed because the network was down showed the ordinary "Nothing found" toast. It is now set from whether the catalogue call actually failed, and the toast is suppressed in that case, since an empty result and a dead connection are not the same thing.

### Verified
On the device, not just in a test: searched, opened an artist, pressed back — query kept, results kept.

## 2026-09-26 — Push a library change out immediately instead of waiting

### Added
- **What**: after every library write, and on **Sync now**, the desktop asks the local Syncthing to scan the folder at once
- **Why**: Syncthing notices a changed file through its filesystem watcher, which waits out `fsWatcherDelayS` — five seconds by default. Sensible for a folder of documents, needless for one small file we have just deliberately written. Measured between two machines: **8 s without the nudge, 3 s with it**.
- Best-effort and silent throughout. The folder backend has to keep working with Nextcloud, Dropbox or a plain network share, so Syncthing being absent, stopped, or not sharing this folder are all normal and cost nothing but a skipped call. The config is re-read whenever the sync folder changes, since the folder may have moved between shares.

### Not on Android
The Syncthing app keeps its configuration in private storage, so another app cannot read the API key it would need. Android writes the file immediately, as it already did, and its changes travel on Syncthing's own schedule.

### Already worked — measured, not assumed
The receiving app needs no prodding: it watches the library file and reloads by itself. Against the running desktop app, each of these landed in **about two seconds**, with no restart:

| change written to the file | picked up |
|---|---|
| a playlist added, by atomic rename as Syncthing lands a file | ~2 s |
| a track removed from a playlist | ~2 s |
| the whole library restored | ~2 s |

So the round trip is roughly Syncthing's delay plus two seconds, and the nudge is aimed at the larger half.

### Tests
10 tests on the cases that matter — an unshared path, no Syncthing at all, a config with the GUI off, a corrupt config, and an API that refuses the connection. None may raise, and none may reach the network when there is no folder to scan. Desktop 63.

## 2026-09-26 — Android: remove a song from your playlist without hunting for it

### Added
- **What**: **Remove from "<playlist>"** in the ⋮ menu of any song inside one of your own playlists
- **Why**: taking a song out was only possible after switching the screen into its reorder mode. The button that gets you there is labelled **Reorder**, which is not where anyone looks to delete something — so for practical purposes the feature was missing. It is now where the rest of the per-song actions already are.

### How it decides
The menu previously had no idea which list you were looking at, so it could not offer removal at all. It now carries an optional `PlaylistContext`, and only the rows inside one of your own playlists pass one. Everywhere else — YouTube Music albums and playlists, search results, Home shelves, the library — passes nothing and the item does not appear. A YouTube Music playlist is not ours to edit, and a song on its own has no playlist to be removed from.

Removal writes through `Store.removeFromPlaylist` and pushes the sync file, exactly as the reorder mode already did, so the other devices see it. The playlist screen reloads on its own because the change bumps the library version it watches.

The reorder mode keeps its own remove button; this adds a second, more obvious route rather than replacing it.

### Desktop
Unchanged — it already has a per-row remove button on its playlist page.

## 2026-09-26 — Desktop: no second transport bar inside Now Playing

### Removed
- **What**: the compact player bar added to the desktop's Lyrics and Queue tabs
- **Why**: it was a mistake. The desktop window already carries a player bar along its bottom edge at all times, so this stacked the same controls twice — two seek sliders and two play buttons, one directly above the other. The reasoning that produced it came from Android, where the Now Playing sheet covers the whole screen and genuinely has no other controls. That case is real and **the Android bar stays**; the desktop never had the problem it was solving.

### Tests
The three tests that asserted the bar appears are replaced by one asserting the opposite — that no tab of Now Playing grows a transport bar of its own — plus a check that removing it did not take the Song tab's own seek bar with it. Desktop 53.

## 2026-09-26 — "Forbidden" no longer ends the song

### Fixed
- **What**: playback occasionally stopped with a **Forbidden** toast and would not start again
- **Why**: YouTube hands back stream URLs that extract fine and then refuse the first byte — a stale player cache, an expired token, a different address. `stream()` already retried, but only when *extraction* raised; a 403 arrives later, from GStreamer, when the URL is actually fetched. The bus error handler simply gave up. Worse, the dead URL stayed in the stream cache, so pressing play again replayed the same dead address until it expired — up to half an hour of a song refusing to play.
- **How**: a Forbidden on the bus now drops that URL from the cache, clears yt-dlp's player cache and resolves once more before giving up. One retry per track, so a genuinely dead track cannot loop, and the retry is earned back after a few seconds of real playback so a song going stale twice in one session can still recover the second time.

### Tests
2 desktop tests on the cache invalidation — that only the rejected URL is dropped, and that forgetting an unknown key is harmless. Desktop 57.

## 2026-09-26 — Lyrics: no longer answers with somebody else's song

### Fixed
- **What**: "Open Invitation" by Jade Marie Patek — an English song — was shown timed Japanese words that did not follow the music
- **Why**: nothing verified the artist. LRCLIB carries twenty songs called *Open Invitation*; the artist-qualified search returned none, so the lookup fell back to a title-only search and accepted a stranger's song. The runtime check did not catch it either, because that entry is within five seconds of this track's length. YouTube Music had the correct words all along, but untimed — and "timed from anywhere beats untimed from nearer" chose the wrong song over the right one.
- **How**: a result is now checked against the artists this track could plausibly have, on both apps and for LRCLIB and NetEase alike. With nothing that matches, the provider returns nothing rather than a stranger — so the chain falls through to the correct untimed words instead.

### The part that needed a second attempt
Verifying against the *stored* artist alone made things worse, dropping three correct matches. The stored artist is frequently the uploading channel rather than the act:

| stored artist | title | actually by |
|---|---|---|
| RocKwiz | I'd Rather Go Blind - Beth Hart | Beth Hart |
| Rock s Músicas | Cream - Sunshine Of Your Love (HD) | Cream |
| Emma0815007 | T. Rex - Get It On (1971) HD… | T. Rex |

The performer is usually sitting in the title, so both sides of the dash now count as candidates too. That restores all three while still refusing the wrong *Open Invitation*, whose title has no dash and so offers only the stored artist.

### Measured
Same 18 tracks from the listening history:

| | before | after |
|---|---|---|
| timed | 15/18 | 14/18 |
| untimed | 1/18 | 1/18 |
| nothing | 2/18 | 3/18 |
| **wrong song** | **1** | **0** |

One fewer timed result, and the one lost was the wrong song. The reported track now returns YouTube Music's correct English words, untimed, with the pane saying so.

### Tests
5 desktop tests on artist matching and 1 Android live test that fails if this track is ever answered in CJK script again. Desktop 55, Android 30.

## 2026-09-26 — A big library no longer means a slow sync

### Fixed
- **What**: taking in a synced library got slow in proportion to its size — 2.4 s for 50,000 tracks on the desktop, and over a second for 2,000 on Android
- **Why**: every row was its own transaction. SQLite syncs to disk on each commit, so importing N tracks meant N fsyncs, and the cost was almost entirely waiting for the disk rather than doing any work. The whole import is now one transaction on both sides: `Store.bulk()` on the desktop, `Store.transaction {}` on Android. `add_many_to_playlist` is batched too.

### Measured
Desktop, same synthetic libraries before and after:

| tracks | file | export | import before | import after |
|---|---|---|---|---|
| 500 | 0.10 MB | 4 ms | 24 ms | **4 ms** |
| 5,000 | 1.02 MB | 35 ms | 237 ms | **38 ms** |
| 20,000 | 4.09 MB | 134 ms | 947 ms | **154 ms** |
| 50,000 | 10.24 MB | 340 ms | 2,388 ms | **396 ms** |

Android, on a desktop CPU under Robolectric, so a phone will be slower:

| tracks | file | import before | import after |
|---|---|---|---|
| 100 | 17.8 KB | 387 ms | **171 ms** |
| 500 | 88.4 KB | 787 ms | **370 ms** |
| 2,000 | 353 KB | 1,324 ms | **813 ms** |

### On the format itself
A track costs **181 bytes** on Android and **289** on the desktop, which carries a couple more fields. That is flat — measured across three library sizes the spread is 1.01× — so the file is linear in the number of tracks and holds no per-library overhead. 10,000 tracks is roughly 2 MB and parses in about 10 ms; parsing was never the bottleneck.

### Tests
`SyncScaleTest` guards the thing that would actually hurt: it fails if the cost per track stops being flat, which is what a format that starts repeating itself would look like. Android 29 tests, desktop 50.

## 2026-09-26 — Lyrics: 72% of tracks found timed words, now 83%

### Fixed
- **What**: songs whose timed lyrics were sitting on LRCLIB came back with nothing
- **Why**: two separate matching faults, both measured against a real listening history rather than guessed at.
  - **Only one dash orientation was tried.** A title is split on " - " and the left side taken as the artist. A track stored as `I'd Rather Go Blind - Beth Hart` was therefore searched for as a song called *"Beth Hart"* by an artist called *"I'd Rather Go Blind"*, which finds nothing — while twenty timed versions sat there under the obvious reading. Both orientations are now offered.
  - **The duration filter discarded live and session recordings.** Entries more than 20 seconds from the track's runtime were dropped outright, so an acoustic or session cut never matched the studio timings even though the words are identical. Having already searched on title and artist, a search that finds nothing of the right length now falls back to the rest instead of giving up.

### Measured
Same 18 tracks from the listening history, before and after:

| | before | after |
|---|---|---|
| timed | 13/18 (72%) | **15/18 (83%)** |
| untimed | 1/18 | **0/18** |
| nothing | 4/18 | 3/18 |

The three still missing have no artist recorded at all, or are genuinely absent from every provider.

### Checked and rejected
Five more lyrics services were probed live; none adds timed words, so none was added. `lyrics.ovh` works but serves plain text only; ChartLyrics returns 404 to everything; Textyl no longer resolves; QQ Music's search works but its lyric endpoint is gated and returns empty; Vagalume now needs an API key. Worth knowing before anyone proposes them again: the gap was never the number of providers.

### Tests
8 desktop tests on the title guessing, which needs no network, and an Android live test for the reversed orientation. Totals: desktop 50, Android 28.

## 2026-09-26 — One command to install, verified on five distributions

### Added
- **`desktop/bootstrap.sh`** — takes a bare machine to a working Muzika in one command:

  ```bash
  curl -fsSL https://raw.githubusercontent.com/tpsvca/muzika/main/desktop/bootstrap.sh | bash
  ```

  It works out the distribution, **prints the package command and waits for you to agree** before running anything, then clones and hands over to `install.sh`. It reads the confirmation from `/dev/tty` rather than stdin, because under `curl | bash` stdin is the script itself. `MUZIKA_SRC` chooses where to clone, `MUZIKA_YES=1` skips the prompt. With no terminal and no `MUZIKA_YES` it refuses rather than assuming consent.
- **openSUSE** joins Fedora, Debian/Ubuntu and Arch as a documented target.

### Fixed
- Package lists are now **verified rather than asserted**. Each was installed in a clean container and the app's own preflight run against it:

  | | result |
  |---|---|
  | Arch | packages install, preflight passes |
  | Fedora 42 | packages install, preflight passes |
  | Debian 13 (trixie) | packages install, preflight passes |
  | Ubuntu 25.10 | packages install, preflight passes |
  | openSUSE Tumbleweed | packages install, preflight passes |

  The one-liner itself was then run end to end on Debian 13 and Fedora 42: clone, install, `muzika` on the path, preflight clean.

### Changed
- Arch's command is `pacman -Syu`, not `-S`. A partial upgrade is the wrong thing to recommend on a rolling release, and `-S` alone hits the same stale-index 404 that Debian does.

### Tests
`tests/test_install_docs.py` — 16 tests holding the three copies of the package list together. `bootstrap.sh` must carry its own copy because it runs before the repo exists, `preflight.py` has the authoritative one and the README shows them to people; a fix applied to one and forgotten in the others is exactly how somebody ends up following instructions that cannot work. The tests also pin the specific lessons from this week: Debian refreshes its index first, Arch uses `-Syu`, `python3-venv` is present, and every list carries GStreamer's GObject bindings and not just its plugins. Desktop suite: 42 tests.

## 2026-09-26 — README: what to do when apt reports a 404

### Added
- A troubleshooting note for `404 Not Found` on a `.deb` while apt reports everything up to date. Debian's point releases supersede files and delete the old ones, so an index naming a superseded version asks for a file that exists on no mirror — confirmed against the pool, which carries `python3.13-venv_3.13.5-2+deb13u4`, `+deb13u5` and `3.13.15-1`, but not the plain `3.13.5-2` that apt was requesting. `apt update` does not help, because apt believes its index is current; the index has to be discarded and refetched.

## 2026-09-26 — Refresh the package index before installing

### Fixed
- **What**: the Debian install command could fail with a bare `404 Not Found` on a `.deb`
- **Why**: a package index older than the mirror's current state makes apt ask for a file that has already been removed from the pool — it wanted `python3.13-venv 3.13.5-2` while the mirror had moved on, and fetched `python3-venv 3.13.5-1` alongside it. Nothing about the package list was wrong; the index simply needed refreshing. `sudo apt update &&` is now part of the command, with a note saying why it is there.
- Arch's line is `pacman -Syu` rather than `-S` for the same reason, and because a partial upgrade is the wrong thing to recommend on a rolling release. Fedora and openSUSE refresh their metadata on their own.

## 2026-09-26 — install.sh failed silently on a fresh Debian

### Fixed
- **What**: on a fresh Debian 13 the installer printed `Creating the virtualenv…` and then stopped, with no error and no installed app
- **Why**: `python3-venv` is a separate package on Debian and Ubuntu that nothing else pulls in. Without it `python3 -m venv` cannot create an environment — and Debian's patched `venv/__init__.py` prints its *"you need to install the python3-venv package"* advice with a plain `print()`, i.e. to **stdout**, before exiting 1. The installer sent that step's stdout to `/dev/null`, so `set -e` killed the script and the one message that would have explained it was thrown away.
- **How**: no step discards its output any more. Each runs through a helper that captures stdout and stderr together and prints them if the step fails, so a failure now names itself. Verified by forcing one: the installer reports `That step failed. What it printed: Error: Unable to create directory …` and exits 1, where it used to exit silently.
- `--upgrade-deps` was dropped from the venv call. It made venv reach out to the network to upgrade pip, which is one more thing to fail on a fresh machine for no benefit here.

### Added
- `python3-venv` to the Debian/Ubuntu package list, and a note explaining what Debian splits out and why each piece is needed.
- The preflight now checks that `venv` and `ensurepip` are actually usable before the installer tries, so this is caught up front with the package named rather than discovered halfway through.

## 2026-09-26 — The Linux install instructions were wrong

### Fixed
- **What**: following the README on a fresh Debian installed cleanly and then the app would not start
- **Why**: the app calls `require_version` for **Gst** and **GstPbutils**, whose typelibs live in `gir1.2-gstreamer-1.0` and `gir1.2-gst-plugins-base-1.0`. Neither was in the package list, and nothing else pulls them in — verified: `gstreamer1.0-plugins-good`, `gstreamer1.0-plugins-bad` and `python3-gi` have no dependency on either. The plugin packages carry the plugins, not the GObject bindings. Added to the Debian/Ubuntu, Fedora and Arch lists, plus a new openSUSE list.
- **What**: `install.sh` reported success on systems the app cannot run on
- **Why**: it only checked that `import gi` and `require_version` worked for Gtk and Adw. It never checked Gst, and never checked the libadwaita *version*. The UI uses `Adw.WrapBox` and `Adw.InlineViewSwitcher`, both libadwaita 1.7, so on an older release the install succeeded and the app died later inside building a window.
- **What**: a missing typelib produced a `ValueError` traceback naming no package
- **Why**: `app.py` calls `require_version` at import time, so the failure happened before any check could run. The `muzika` command now points at a small launcher that checks the system first and only then imports Gtk.

### Added
- `muzika/preflight.py` — checks every typelib the code imports and every libadwaita widget the UI builds, then names the packages for the detected distribution. By capability, not by version number, so it stays correct as the UI adopts newer widgets. Run it directly when something is wrong:
  `~/.local/share/muzika/venv/bin/python -m muzika.preflight`
- **Minimum stated in the README**: libadwaita 1.7, i.e. Fedora 42+, Debian 13 (trixie)+, Ubuntu 25.04+, or a rolling release. Debian 12 and Ubuntu 22.04/24.04 LTS ship 1.5 or older and cannot run it.
- **An Updating section**: `cd muzika && git pull && cd desktop && ./install.sh`, which reuses the same virtualenv and leaves playlists, settings and history alone.
- **An "if it will not start" section** pointing at the preflight.

### Changed
- Every install command is now a single line, so it survives copy-paste. The backslash continuations are gone from the README entirely.

## 2026-09-26 — Which services can be added as sources (research, no code)

### Added
- **What**: `docs/audio-sources-feasibility-2026-09-26.md` — a measured study of TikTok, the paid streaming services and the open alternatives, with the probe commands so it can be re-run when the answers go stale
- **Why**: "can we add X?" keeps coming up and the answer is not guessable — it turns on whether a service offers search, whether yt-dlp or NewPipeExtractor can resolve it, and whether Android can reach it at all

### Findings
- **Amazon Music, Spotify, Apple Music, Deezer, Tidal, Qobuz, Pandora, Napster are impossible.** No extractor exists in yt-dlp or NewPipeExtractor for any of them; all serve Widevine-DRM'd audio to a paid account. This is a wall, not a gap — nothing to build against.
- **TikTok cannot be a source.** Extraction works (8 yt-dlp extractors, live pull returned AAC with `track`/`artist`), but no TikTok search exists anywhere, and Android has no way to resolve it. The content is also wrong for a library: sampled durations were 42–120 s, clips rather than songs, often labelled `original sound`. The shape that would work is a desktop "Import from a link" saving into the local library — not built.
- **Three are viable on both platforms**, because each hands over a plain stream URL and so needs no extractor at all: **Audius** (`audio/mpeg`), **Internet Archive** (`audio/flac`) and **Radio Browser** (`audio/aacp`). All probed live, no account, no API key.
- Rejected with reasons: Mixcloud (desktop-only), Jamendo (needs an embedded `client_id`, which would break unmodified third-party installs), Bilibili/Niconico (regional, no NewPipe), PeerTube (viable but little music).

### Noted
Android's reach is bounded by NewPipeExtractor, which ships exactly four services — `bandcamp`, `peertube`, `soundcloud`, `youtube`. Any future source must either be one of those or expose a direct URL.

## 2026-09-25 — Lyrics cached, timed lyrics found more often, transport on every tab

### Added — lyrics cache (both apps)
- **What**: lyrics are now held in memory per track. Leaving the Lyrics tab and coming back, or replaying the song, no longer goes back to the network.
- **Why**: nothing was cached. Every visit asked up to four providers again, for words that never change.
- Held for **max(1 hour, three times the song length)** on a hit, so skipping back or repeating is free; a **miss** is cached too, for max(10 minutes, twice the song length) — short enough that lyrics published later are not written off for the session, long enough to stop the tab hammering four providers for a song that has none.
- Bounded at 128 tracks, least-recently-used dropped first.
- **Measured (desktop)**: first look 961 ms, second **0.0 ms**, miss 6,250 ms then **0.01 ms**. A deliberate "Try again" drops the entry and really does go back out (252 ms).

### Fixed — the words could not follow the song
- **What**: an untimed wall of lyrics was sometimes returned while timed ones existed
- **Why**: the LRCLIB provider returned the first hit it could format, timed or not, from the first title variant that answered. It also took the first six search results and *then* filtered by duration, so six wrong-length matches meant no lyrics at all. Untimed hits are now kept aside until every variant has been tried, results are filtered by duration first and timed entries are preferred within a single response.
- **Evidence**: emulating the Android lookup exactly against live LRCLIB over 16 real tracks, 2 changed from untimed to timed ("Redneck", "Down the Drain" — both without an artist). A track restored from the synced library or read off a badly tagged file arrives with no artist, while the same song from a search arrives with one — which is how two devices could disagree about the same song.
- **What**: the KuGou lyrics provider could never answer on Android
- **Why**: its search host serves no HTTPS at all, and Android has refused cleartext by default since Android 9 — the app declared no exception, so three requests per lookup were made and silently refused. A scoped network-security config now permits cleartext for that one host, and the other two KuGou endpoints were switched to HTTPS.
- Untimed lyrics now say so — "No timings for this one, so it cannot follow the song" — with a **Look again** button, instead of sitting there as a static wall with no explanation. "No lyrics found" gained a retry too.

### Added — transport on the Lyrics and Queue tabs
- **What**: a compact player bar at the bottom of both tabs, on desktop and Android: what is playing, where it is, and previous / play-pause / next
- **Why**: the Song tab carried all the controls, so reading the lyrics meant switching back a tab just to pause.

### Tests
6 Android (live provider tests, including the cache and the artist-less lookup) and 12 desktop. Verified on device: the mini bar appears on both tabs, the lyrics view scrolls with the song, and re-entering the tab shows cached lyrics immediately. Totals: Android 27, desktop 26.

## 2026-09-25 — v1.5.0: the background-playback fix actually reaches phones

### Fixed
- **What**: v1.4.0 was the newest release, so a phone installing from GitHub still had the bug where playback dies in the background and only comes back after restarting the app
- **Why**: the fix was committed to `main` but never tagged. Nothing was published, so there was nothing to update to. v1.4.0 predates it.

### Added
- **Background playback** in Settings. It reports whether Android will let Muzika keep playing once you leave the app, and opens the system exemption dialog when it will not.
- **Why**: a media foreground service is enough on stock Android — verified on a Pixel, 11 minutes backgrounded across two track changes. Several OEM builds, Nothing OS among them, run their own killer on top and stop the app regardless. There is no API to opt out; the only supported route is the user granting the exemption, so the app says so plainly instead of playing worse in silence.
- The **version number** now appears in Settings → About. Until now there was no way to tell from inside the app which build was installed.

### Tests
3 Robolectric tests for the exemption reading and the settings intent. Android total 21, all passing. Verified on device: the row shows the warning state on a phone that is not exempt, and tapping it opens `com.android.settings…RequestIgnoreBatteryOptimizations`.

## 2026-09-25 — Recently played and My playlists on the desktop Home page

### Added
- **What**: Home now opens with two sections of your own — **Recently played** (last 12 songs, newest first) and **My playlists** (local playlists, most recently changed first) — above YouTube Music's recommendations
- **Why**: your own listening was reachable only through Library tabs, or a sidebar list that is replaced by the queue as soon as anything plays
- Clicking a recent tile plays **the whole shelf from that track**, not just the one song, so it behaves like a queue rather than a one-shot
- **See all** on Recently played opens the Library's History tab; **+** on My playlists creates one
- Both sections render **before the network answers**. They come from SQLite, so Home is useful the instant it opens instead of showing a full-page spinner; only the recommendations below sit under a spinner.

### Fixed
- **What**: when YouTube Music failed or returned nothing, the whole Home and Explore page was replaced by an error screen
- **Why**: `extra_widgets()` was built and then discarded on the empty path. Explore lost its mood pills the same way. Your own playlists and history do not come from YouTube Music and must not disappear with it — the page now renders what it has and reports the failure inline, with Try again. A page with nothing of its own still falls back to the error screen, and now shows the real reason rather than a generic line.

### Changed
- A track change marks Home stale rather than redrawing it, so the page does not jump back to the top under someone who is reading it; it refreshes the next time Home is opened. A change you made yourself — creating a playlist, toggling a favourite — shows immediately. Neither path re-fetches the recommendations.
- `Shelf` takes an optional header action and an empty-state hint, so an empty section explains itself instead of leaving a gap under a heading.

### Tests
6 new desktop tests (14 total, all passing) covering both sections rendering, surviving a YouTube Music failure, the error path for an empty library, play-from-clicked-track, playlist opening, and stale-marking. They build real widgets, so they skip where GTK is absent — CI byte-compiles and lints instead.

## 2026-09-25 — Background playback: the real cause, and the fix

### Fixed
- **What**: music played for a few minutes in the background, then stopped and never came back
- **Why**: at the end of every track ExoPlayer reached `STATE_ENDED` while the next stream was being resolved. Media3 drops the service out of the foreground the instant that happens, and Android then **refuses** to let a backgrounded app put it back:

  ```
  E/ActivityManager: Background started FGS: Disallowed [uidState: SVC; BFGS denied: true]
  android.app.ForegroundServiceStartNotAllowedException: startForegroundService() not allowed
      at androidx.media3.session.MediaNotificationManager.startForeground(MediaNotificationManager.java:363)
  ```

  From the first track change onwards playback ran with no foreground service protecting it — oom adj 700, the service record gone entirely — until the system reclaimed the process.
- **How**: the next track is now handed to ExoPlayer's own playlist while the current one is still playing, using only a stream that is already cached. The player crosses over internally, going READY → BUFFERING → READY, and never sits in `STATE_ENDED` at all. Repeat-one is handed to ExoPlayer's `REPEAT_MODE_ONE` for the same reason: looping by hand went through `STATE_ENDED` on every pass.
- `ensureService()` no longer asks for a foreground start when the service is already running. It could never have succeeded from the background, and each denied attempt spends the app's allowance.

An earlier fix in this series — starting the service whenever playback begins, rather than only in `MainActivity.onCreate` — was necessary but not sufficient. It is kept; this is the other half.

### Measured — background playback

11 minutes backgrounded, across two track changes:

| | Before | After |
|---|---|---|
| Foreground service after first track change | dropped, then **gone** | **held for the full run** |
| Process oom adj | 700 (reclaimable) | **200 (perceptible)** |
| `startForegroundService` denials | one per track change | **0** |
| Buffering events across 2 track changes | — | **2** |

### Added
- **Offline state in search** — a failed lookup showed an empty screen indistinguishable from "no results". It now says so, and offers Retry.
- **Desktop keyboard shortcuts** — repeat, favourite, add-to-playlist, sync now, volume, and back. `space`, `plus` and `minus` are ignored while a text box has focus, so they cannot steal a keystroke mid-search.
- **Tests** — 8 desktop tests covering the sync merge rules and local-library identifiers, and 9 Android tests covering library grouping and store/sync behaviour. Android total is now 18 including the live API probes.

### Changed
- **Prefetch widened** from one track ahead to two: skipping twice in a row no longer waits on an extractor for the second skip.
- **Library lists memoised** — album, artist and playlist groupings were rebuilt on every recomposition.

### Fixed — measurement
`SpeedProbe` was still looking for `VISITOR_DATA` when the page spells it `visitorData` — the exact bug the app itself had fixed some time ago. The probe had been reporting a false negative ever since.

## 2026-09-25 — SoundCloud on the desktop: 2.9s to 0.3s

### Fixed
- **What**: SoundCloud search on the desktop took 1.5-2.9 s, against 72 ms for the same search on Android
- **Why**: the desktop went through yt-dlp's `scsearch`, which spins up a full extractor to do what is one HTTP request. It now calls the same API SoundCloud's own website calls, reading the public web client id out of the script bundles the homepage loads — the way the site itself obtains it — and caching it for the life of the process. The id is warmed in the background at startup, so even the first search does not pay for it.
- yt-dlp remains the fallback: if SoundCloud changes and the API path fails, the source degrades to slow rather than disappearing.
- Results now carry real durations and 300 px artwork, which `scsearch`'s flat extraction did not provide.

### Measured

| | Before | After |
|---|---|---|
| SoundCloud search | 1,522–2,872 ms | **307 ms** (1,048 ms if the id is cold) |
| SoundCloud + Bandcamp together | 1,522–2,872 ms | **729 ms** |

Playback was re-checked: a SoundCloud result still resolves to a playable stream (809 ms), and that path is cached and prefetched like every other source.

## 2026-09-25 — Desktop speed, song loading, and live updates

### Fixed — speed
- **What**: a desktop search made **three sequential** POSTs (466 + 370 + 1033 ms) and only then searched SoundCloud and Bandcamp, also one after the other
- **Why**: everything was serial inside one worker thread, so the latencies simply added up. The two YouTube Music pages now run together, the other sources run together, and the whole lot runs alongside rather than after. `limit` dropped from 40 to 20, which also stops ytmusicapi fetching continuation pages nobody scrolls to.
- **What**: **every play resolved the stream from scratch** — 1.2-1.5 s on the desktop, 1.1-2.6 s on Android, *including replaying the song you just heard*
- **Why**: nothing was cached. Both apps now keep resolved URLs until shortly before they expire (YouTube states the expiry in the URL itself; anything else gets 30 minutes), and both **prefetch the next track while the current one plays**, so skipping and reaching the end are instant instead of a round trip.

### Added — live updates
The desktop watched nothing: a playlist changed on your phone only appeared after a restart. It now monitors the library file and reloads when another device writes to it, debounced, and ignores its own writes so it cannot loop. Settings re-arms the watcher when the folder or backend changes.

### Measured

| | Before | After |
|---|---|---|
| Desktop YouTube search | 1,892 ms | **~1,250 ms** |
| Desktop stream, replay | 1,471 ms | **0 ms** |
| Android stream, replay | 1,517 ms | **0 ms** |
| External change picked up | restart required | **~4 s, no restart** |

Local database queries were never the problem — playlists, favourites, history and the local index all return in under a millisecond.

### Still slow, and not fixed here
- **SoundCloud and Bandcamp on the desktop: 1.5-2.9 s**, against 72 ms for the same SoundCloud search on Android. The desktop goes through yt-dlp's `scsearch`; Android uses NewPipeExtractor. That gap is now the slowest part of a desktop search.
- **First play of a track not seen before** still costs 1.2-2.6 s in both apps. That is the extractor doing real work, and only the cache and prefetch hide it.

## 2026-09-25 — Search was 25 seconds. It is now under two.

### Fixed
- **What**: every YouTube Music API call re-downloaded the ~480 KB YouTube Music homepage before doing any work
- **Why**: the visitor id was looked up as `VISITOR_DATA`, but the page spells it **`visitorData`**. The regex never matched, so nothing was ever cached, and each call paid ~1.7 s and half a megabyte before it started. A visitor id is optional — every endpoint answers without one, which is why this went unnoticed while everything still *worked*. It is now resolved at most once, in the background at startup, and a failure is remembered rather than retried.
- **What**: a search ran six requests one after another
- **Why**: the latencies simply added up. Songs, SoundCloud, Bandcamp, artists, albums and playlists are independent, and now run concurrently.
- **What**: every thumbnail was requested at 544×544, including for list rows 56 dp tall
- **Why**: roughly four times the pixels that can be displayed — about 1 MB of images per search instead of a tenth of that, plus the decode cost. Rows and cards now ask for 256 px; detail pages still get 544.

### Measured, before and after, against the live API

| | Before | After |
|---|---|---|
| One InnerTube call | 5,746 ms | **380 ms** |
| Artists / albums / playlists | 5.7 / 5.8 / 6.7 s | 0.34 / 0.47 / 0.38 s |
| Full search, as the screen ran it | **25,320 ms** | **1,774 ms** |
| Same work fully parallel | 6,278 ms | **529 ms** |

Bandwidth was never the constraint: SoundCloud (72 ms) and Bandcamp (605 ms) were always fast. This was wasted round trips.

### Added
- `app/src/test/.../SpeedProbe.kt` — times each network path against the real API, so a regression like this shows up as a number instead of a feeling.

### Verified
- All 7 parser tests still pass; artwork, durations and metadata unchanged.

## 2026-09-25 — Progress bar on the home-screen widget

### Added
- **What**: the now-playing widget shows a progress bar for the current track
- **How it keeps moving**: a widget is not a live view — it only redraws when something pushes an update. The player therefore refreshes it on a timer while playing, in ~3 second steps (under half a percent of a typical track) rather than the 500 ms of the internal tick, because each update is an IPC to the launcher.
- **What**: widget artwork is cached and re-applied on every update
- **Why**: an update rebuilds the whole RemoteViews, so without caching the cover would revert to the placeholder on every refresh — and refetching it three times a minute would be wasteful.
- **What**: `onTaskRemoved` now defers to Media3 when playback is still running, instead of swallowing the call and leaving its foreground bookkeeping inconsistent.

### Verified on the device
- Widget rendered on the home screen with cover art, title, artist, controls and the bar
- The bar **moves**: measured 352 → 552 accent-coloured pixels across 25 seconds of playback

### Open, and not fixed by this change
Playback still stops when the app is backgrounded on the Pixel. Two different proximate causes appeared in the logs, so this needs more work rather than a guess:
- `ActivityManager: Stopping service due to app idle … PlaybackService` — the service was reaped, which should not happen to a foreground service
- a later run instead **paused** at a fixed position while the buffer kept filling, coincident with `getNewOutputDevices … AUDIO_DEVICE_OUT_SPEAKER`, i.e. an audio route change tripping the becoming-noisy handling

## 2026-09-25 — Music stopped mid-song and never recovered

### Fixed
- **What**: playback died partway through a track and stayed dead, while the button still showed a pause icon as though nothing was wrong
- **Why**: **the player never took a wake lock.** `WAKE_LOCK` was declared in the manifest from the start and nothing ever used it. Without `setWakeMode(C.WAKE_MODE_NETWORK)` the CPU and the Wi-Fi radio doze while the screen is off, the stream stalls, and ExoPlayer sits there believing it is still playing — so the position freezes and the icon keeps lying.
- **What**: no audio focus handling — a call or another app could talk over Muzika, and it would not duck, pause or resume
- **What**: unplugging headphones kept playing out loud
- **What**: a dropped connection skipped the song entirely
- **Why**: `onPlayerError` went straight to the next track. A transient network blip should not cost you what you were listening to; it now retries the same track once with a freshly resolved URL and only moves on if that fails too.

### Added
- **What**: a stall watchdog. A stream can die without ExoPlayer ever reporting an error — the socket goes half-open, the buffer drains, and the player reports "playing" forever. The position is now watched directly, and a track that has not advanced for 12 seconds while it should be playing is re-resolved and resumed **from where it stopped**.
- **What**: buffering is surfaced in the UI, so a stalled stream can no longer look like healthy playback.

### Verified on the device
- `dumpsys power` shows `PARTIAL_WAKE_LOCK 'ExoPlayer:WakeLockManager'` held by Muzika's uid during playback, and `dumpsys wifi` shows a Wi-Fi lock held. Neither existed before — the same greps returned nothing.

## 2026-09-25 — Save the song that is playing, without hunting for it

### Added
- **What**: **Add to playlist** for the currently playing track, on both apps
- **Why**: both had a favourites toggle for what was playing, but adding it to a playlist meant leaving the player, finding the same song again in a list, and opening its row menu. The action belongs where the song is.
- **Desktop**: a new button in the player bar beside the favourites star, opening the existing playlist chooser. It greys out when nothing is playing, like the star does.
- **Android**: an *Add to playlist* button next to *Add to favourites* on the now-playing screen, opening the existing playlist picker.

### Verified
- Android: the picker opens **over** the now-playing sheet without the nested-sheet glitch that was the risk here, and dismisses cleanly
- Adding a track already in the playlist is a no-op, as intended
- Adding a new one — *The Unforgiven* — took MyTop from 4 songs to 5
- It reached the desktop: Syncthing carried the file and the import reported `playlists_updated: 1`, with MyTop showing the same 5 songs
- Desktop reinstalled and runs with the new button, MPRIS responding, no errors

## 2026-09-25 — Published to GitHub, v1.0.0 released

### Added
- **What**: the repo is live at `github.com/tpsvca/muzika`, **private** for now
- **What**: `v1.0.0` tagged, and CI published a **signed** `muzika-1.0.0.apk` (15 MB) to the release

### Fixed (the CI took two attempts)
- **What**: the release workflow failed instantly on every push, and the run was attributed to the workflow file rather than a job
- **Why**: a 0-second failure is workflow *validation*, not a build error. Two contexts were used where Actions does not allow them — `secrets` in a step-level `if`, then `runner` in job-level `env`. `secrets` is resolved once into a job-level env string, and `MUZIKA_KEYSTORE` is now exported from the restore step through `GITHUB_ENV`, so it is set only when a keystore was really restored and a fork with no secrets still falls through to the unsigned build.
- **What**: the release job now runs `apksigner verify` on its own output and warns if the APK came out unsigned, rather than leaving it to be discovered after publishing.

### Verified
- All three workflows registered `active`; `release.yml` correctly does **not** fire on a branch push
- The `v1.0.0` run is green at every step
- The published asset downloads and verifies: `CN=Muzika`, SHA-256 `a2ca9077…`, identical to the local keystore
- `aapt2` on the downloaded APK: `lt.a777.muzika`, versionName `1.0.0`, minSdk 26

### Still to do
- The repo is private; flipping it to public is a one-click change in Settings
- The Pixel still runs the **debug-signed** build. Installing the release APK over it needs an uninstall first, because Android refuses an APK signed by a different key — the library would come back from the sync folder, but it is a deliberate step, not an automatic one.

## 2026-09-25 — Packaged both apps for GitHub

### Changed
- **What**: restructured into a monorepo — `desktop/` (Python/GTK4) and `android/` (Kotlin/Compose), with `docs/`, `CHANGELOG.md` and one `README.md` shared
- **Why**: the two apps share the sync format, so one issue tracker and one release page keeps them honest with each other.
- **What**: the desktop app is relocatable — `style.css` moved inside the package, `bin/muzika` derives its own path, and the `.desktop` entry uses `Exec=muzika` instead of a hard-coded home directory
- **Why**: it could only ever have run from `/home/<user>/projects/muzika`.

### Added
- **What**: `LICENSE` — GPL-3.0-or-later
- **Why**: the Android app links NewPipeExtractor, which is GPL-3.0. Not a preference, a requirement.
- **What**: `desktop/pyproject.toml` and `desktop/install.sh` — `pip install` gives a `muzika` command; the script adds the menu entry and icon under `~/.local`
- **What**: release signing driven entirely by environment variables, with an unsigned fallback so a fork builds out of the box
- **What**: three GitHub Actions workflows — debug APK on every push, byte-compile + lint for the desktop, and a signed release APK attached to the Release on any `v*` tag
- **What**: `README.md` covering both apps, install instructions per distribution, screenshots, a plain statement of what the project is not affiliated with, and the licence reasoning
- **What**: `.gitignore` excluding build output, `local.properties` and any keystore

### Verified
- `pip install` of `desktop/` into a clean venv produces a working `muzika` command; the packaged CSS resolves from site-packages and the app launches
- Android **debug** build succeeds from the new layout
- Android **release** build with no secrets set produces `app-release-unsigned.apk` — the fork path works
- Android **release** build with the signing variables set produces `app-release.apk`, and `apksigner verify` reports *Verifies*, v2 scheme, `CN=Muzika`, SHA-256 matching the keystore
- 107 files staged; audited for tokens, keys and personal paths — nothing sensitive tracked
- The installed launcher was repaired after the move and the app runs from the installed package

### Note
The signing keystore lives in `~/.muzika-signing/` (mode 600, outside the repo) with the GitHub secret values beside it. Losing it means never being able to ship an upgrade to anyone who installed a release, because Android refuses an APK signed by a different key.

## 2026-09-25 — Media controls in the shade, home-screen widget, launcher shortcuts

### Fixed
- **What**: nothing appeared in the notification shade or lock screen while Muzika was playing
- **Why**: `PlaybackService` built a `MediaSession` but never registered it. Media3 only adds a session automatically when a **`MediaController` connects**, and nothing here uses one — the UI drives the ExoPlayer directly — so the service never went foreground and the system had no media controls to show. The platform said as much in its log: `setFgsIfNoSessionIsLinkedToNotification`. One `addSession(it)` fixes it.
- **What**: the media chip had no **next** button
- **Why**: the queue lives in `MuzikaPlayer`, not in ExoPlayer — each track is resolved to a stream URL only as it starts, so ExoPlayer holds exactly one item and reports "no next track". A `QueuePlayer` (`ForwardingPlayer`) now advertises the skip commands and routes them back to the real queue.
- **What**: a launcher shortcut opened the app but did nothing, unless it was the one shortcut that needed no async work
- **Why**: the request was held in Compose state that the effect was *keyed on*, and consuming it cleared that key — cancelling the coroutine at its first suspension point. The effect now keys on a counter that only ever increments.
- **What**: a shortcut fired at an already-running app landed on the wrong screen
- **Why**: with the default launch mode a second `MainActivity` was created, and the old one — still composed in the back stack — consumed the request first. `launchMode="singleTask"`, which is what a music app wants anyway.

### Added
- **What**: a **now-playing home-screen widget** (4×1, resizable) with artwork, title, artist and previous / play-pause / next; tapping it opens the app
- **Why**: requested. It updates from the player itself, and artwork is fetched asynchronously and pushed as a second update, because a widget update must return promptly.
- **What**: **launcher shortcuts** — long-press the icon for *Liked songs*, *Shuffle everything* and *Search*
- **What**: richer media metadata (album, album artist, display title) so the system chip has something to show

### Verified on the Pixel
- Service reaches `isForeground=true` with `types=0x00000002` (mediaPlayback) and posts a `MediaStyle` notification, `category=transport`
- The shade shows the full media chip: artwork, "This phone", title, artist, seek bar, previous, pause and **next** — `actions=3`, and the platform session bitmask gained `SKIP_TO_NEXT`
- The widget is registered, appears in the picker under "Muzika · 4 × 1", and its RemoteViews inflate and render (note icon, title, subtitle, three controls)
- All three shortcuts registered; **Search** and **Liked songs** open their screens and **Shuffle everything** starts playback (`state:started`), cold *and* warm
- Zero Muzika crashes throughout

### Note
Placing the widget is a manual drag and this phone's first home page is full, so it is not placed yet — long-press the home screen → Widgets → Muzika. A crash seen while trying to automate that drag was Omega Launcher's own (`com.saggitt.omega`, `width & height must be > 0`), not Muzika's; the widget root was changed from `match_parent` to `wrap_content` height regardless, since a zero-height measure is exactly what provokes it.

## 2026-09-25 — Desktop Settings, Dropbox backend, and local music on both devices

### Added
- **What**: a real **Settings** dialog on the desktop (`muzika/settings.py`, menu → Settings or `Ctrl+,`), replacing the two ad-hoc sync menu entries
- **Why**: sync had no visible configuration at all, and there was nowhere to put the new options.
- **What**: **Dropbox as a sync backend** (`muzika/dropbox.py`), selectable alongside the synced folder
- **Why**: requested, and it brings the desktop to parity with Android. Dropbox has no anonymous mode, so it takes an access token the user generates in their own app console — no app secret is baked in and no password is ever seen. Settings has a "Test the connection" button that names the account back.
- **What**: **local music libraries** (`muzika/local.py`) — point Muzika at folders of audio files and it indexes them
- **Why**: requested. Tags are read with GStreamer's discoverer, which is already a dependency and handles mp3, flac, m4a, ogg, opus and wav alike; embedded cover art is extracted once per album, art beside the files is picked up, and an untagged file falls back to its path. New `local_tracks` table, a **Music** tab in the Library, and local albums and artists folded into the existing Albums and Artists tabs.
- **What**: **"Copy music into the sync folder"** in Settings, with a live count and size of what is still to copy
- **Why**: requested — this is how a local music stock reaches the phone. Muzika copies into `<sync folder>/Music`; whichever service is running carries the files. The originals are never moved.
- **What**: Android indexes that same folder (`data/LocalMusic.kt`, `MediaMetadataRetriever` for tags), plays local files, shows them under a new **On device** shelf, and merges local albums and artists into its own Albums and Artists tabs. Settings gained a music-folder row and a rescan.

### The part that was almost silently broken
A local track's id has to be **identical on both devices** or every synced playlist entry dangles. The desktop first indexed relative to each music folder (`AC-DC/…`) while the phone indexed relative to the shared root (`musictest/AC-DC/…`) — the same file, two different ids. The canonical path is now `<library folder name>/<path inside it>` on both sides, which is exactly the shared layout, and the tag fallback counts from the *end* of the path so it stays right however deep a library sits.

### Verified end to end
- Desktop indexed 4 files: tags, track numbers and durations read; embedded art extracted; art beside the files picked up; an untagged file correctly resolved to `Untagged Band / Some Album / Nameless Song` from its path alone
- "Copy music into the sync folder" copied 4 files and was a no-op on the second run
- Syncthing carried all 4 to the Pixel; the app indexed them on launch with the same tags, artists, albums and track numbers
- **Track ids compared directly between the two databases: identical**
- Playing a local file on the phone loaded it into the player with no extractor involved
- Deleting the music again propagated, and the phone's rescan dropped the index to 0 while leaving playlists and saved items untouched — the wholesale-replace design picks up deletions
- Settings opens on the desktop with no warnings; the app syncs and runs clean

### Note
The test audio used above (1-second tones) was removed from the sync folder afterwards, so no music folder is configured yet — add yours in Settings → Music.

## 2026-09-25 — Saved albums, artists and playlists now sync

### Fixed
- **What**: albums saved in the desktop player never appeared on Android
- **Why**: the desktop keeps saved catalogue items (albums, artists, playlists) in its own `library` table, but `muzika-library.json` only ever carried playlists and favourites. Those saves had no way to travel. The sync file now has a `library` key and both clients read and write it.
- **What**: Android's Albums tab was derived from track metadata, so it could only ever show albums a saved *song* happened to name — which is why it read "No albums yet" against three saved albums on the desktop.
- **What**: track subtitles showed a stray "&" ("6uff • & • TENI")
- **Why**: YouTube Music emits its separators as their own runs, and only " • " was being filtered out.

### Added
- **What**: a `saved` table on Android (schema v3, migrated in place) mirroring the desktop's `library`
- **What**: a bookmark button on every album, artist and online playlist page, so saving works from the phone too
- **What**: Library's Albums, Artists and Playlists tabs merge saved catalogue items with the ones derived from your own songs; a saved one wins, so tapping it opens the real page
- **What**: `docs/sync-format.md` documents the `library` key and its merge rule

### Merge rule
Saved items are **unioned on `(kind, id)`**, like favourites — unsaving an album on one device does not unsave it on the other. Deletions still do not propagate; silent loss across devices is the worse failure.

### Verified end to end
- Desktop exported 7 saved items (3 albums, 2 artists, 2 playlists); Syncthing carried the 35,259-byte file to the Pixel
- Android's Library then showed **Albums · 3** — Painkiller / Judas Priest, Bix-Ray / Bix, Priesaika / Thundertale, matching the desktop exactly — and **Playlists · 4**, the two local ones plus both saved Katedra playlists
- Opening Painkiller loaded the real album ("Album • 1990 • Judas Priest") with its tracks, bookmark already filled
- **Reverse direction**: saved *IRON ORE* on the phone; the desktop import reported `library_added: 1` and now lists four saved albums
- Albums tab ends at 4 with no crashes

## 2026-09-25 — Android app: crash fix, recommendations, Explore, Library types, settings

### Fixed
- **What**: "Muzika keeps stopping" — `MuzikaPlayer.loadCurrent()` called `startForegroundService()` on *every* track load
- **Why**: on Android 12+ that throws when the app is backgrounded, which is exactly what happens when a track auto-advances with the screen off. The service is now started once, from the foreground, in `MainActivity.onCreate()`.
- **What**: lazy-list keys were bare track/item ids
- **Why**: a YouTube Music playlist may legitimately list the same song twice, and a repeated key crashes a Compose lazy list. Keys now pair the id with the position.
- **What**: opening an artist or album in the library ran a full SQLite scan on the main thread from the click handler; it now filters the list already in memory.

### Added
- **What**: `sources/Innertube.kt` — YouTube Music's own browse/search/next API, called anonymously
- **Why**: it answers without an account (only the *player* endpoint requires one, which is why streams still go through NewPipeExtractor). This is what makes albums, artists, playlists, moods and radios possible at all.
- **What**: `sources/Discover.kt` — home-page suggestions built on this device
- **Why**: requested "newest playlists adapting to my style". Top artists are derived from local play history and favourites, and each seeds a YouTube Music radio. No account, no profile on a server: the taste model is the phone's own history table.
- **What**: **Explore** tab — YouTube Music moods and genres (36 categories), each opening its shelves of playlists
- **What**: **Search** now returns songs, albums, artists and playlists, with filter chips, alongside SoundCloud and Bandcamp results
- **What**: **Library** now has Playlists, Songs, Artists, Albums and Liked, with counts on each chip
- **What**: **Settings** — light/dark/system theme, wallpaper colours, sync backend, sync folder, Dropbox, source toggles, clear history, refresh suggestions
- **What**: **Dropbox sync** (`data/Dropbox.kt`) as an alternative to the synced folder
- **Why**: requested. Dropbox has no anonymous mode, so it takes an access token the user generates in their own app console — no app secret is baked into the APK and no password is ever seen.
- **What**: artist and album pages, a mix page, and a real back stack so Home → mix → artist → album → back works
- **What**: `album` column on tracks (schema v2, migrated in place) and carried in `muzika-library.json`

### Changed
- **What**: grid-and-carousel layout with 544px artwork, 56dp rows, 48dp controls, larger mini-player
- **Why**: requested bigger icons and grid layout; the old UI was uniform 44dp list rows with no visual hierarchy.
- **What**: playlist reordering is now a mode behind one button instead of two buttons on every row, and gained "move down"
- **What**: every empty state now offers the action that fixes it

### Fixed (second pass, found by driving the app on the device)
- **What**: a detail page's button stayed on "Play" while that very page was playing
- **Why**: `MuzikaPlayer.source` was a plain field. The header compares against it to decide Play vs Pause, but a plain field never invalidates a Compose scope, so the header kept a stale answer. It is Compose state now.
- **What**: the library invented an artist called "G"
- **Why**: artist names were split on a bare `&` and `,`, so "G&G Sindikatas" became "G". Splitting now only happens on separators actually surrounded by spaces, which leaves AC/DC, G&G Sindikatas and "Tyler, The Creator" whole.
- **What**: "1 songs"
- **What**: every catalogue card repeated its own type in its subtitle ("Playlist • YouTube Music")

### Verified on the Pixel
- Build succeeds; APK installed (22.1 MB); no crashes across every screen
- **Live parser tests** (`app/src/test/.../InnertubeTest.kt`, 7 tests, all passing against the real API): songs search returns 20 tracks with durations, artists and album names; albums/artists/playlists are typed correctly; *Master of Puppets* returns its 8 tracks with cover and durations; a 100-track playlist loads; the Metallica artist page returns 5 top songs and 7 shelves including "Fans might also like"; a radio returns 50 tracks; 36 moods load and "Chill" alone yields 10 shelves
- **Schema v2 migrated in place** with no data loss: `user_version=2`, album column on all three tables, acdc 112 / MyTop 4 / 7 favourites intact, and `muzika-library.json` rewritten stamped `"device": "Pixel 7 Pro"`
- **Home adapts**: "Tuned to AC/DC and Thundertale", with Metallica radio / Relaxing Blues Music radio / AC/DC radio under "Made for you", AC/DC albums, AC/DC playlists, and Creedence Clearwater Revival / Mötley Crüe / Ozzy Osbourne under "Artists you might like"
- **Playback**: opening Metallica radio and pressing Play produced `AudioPlaybackConfiguration ... state:started usage=USAGE_MEDIA ... sampleRate=48000` from Muzika's uid, with the mini player, the equaliser glyph and the header's Pause state all correct
- **Explore** lists 36 moods; "Chill" opens Coffee shop blends, Unwind + explore and the rest with real artwork
- **Search** for a term returns Artists, Albums (with years) and Playlists side by side
- **Library** shows Playlists · 2, Songs · 124, Artists · 9, Albums
- **Dark theme** applies instantly across every surface including the mini player
- A 50-track radio scrolls to its last track with nothing hidden behind the mini player

### Removed
- **What**: OuterTune (`com.dd3boh.outertune.debug`), InnerTune (`com.zionhuang.music.debug`) and SimpMusic (`com.maxrave.simpmusic`), uninstalled from the Pixel
- **Why**: all three were dead-end fork attempts, superseded by our own app. They were present in the PlayStore (10) and povelniu (11) profiles, not Owner; removed from both, verified clean across users 0/10/11, with `lt.a777.muzika` left in place and relaunching with no crashes.

## 2026-09-25 — Muzika for Android, built from scratch

### Added
- **What**: our own Android app (`~/muzapp` on Debian, `lt.a777.muzika`), not a fork — Kotlin, Compose Material3, Media3 ExoPlayer with a MediaSessionService, plain SQLite, OkHttp, Coil
- **Why**: every existing client failed structurally. NewPipeExtractor resolves YouTube **anonymously** (verified: 5 audio streams, WEBMA_OPUS 160k, HTTP 206), which is what no innertube-based fork could still do.
- **Features**: multi-source search (YouTube, SoundCloud, Bandcamp), queue with shuffle and repeat, playlists with reorder/rename/delete, favourites, history, lyrics from LRCLIB/NetEase/KuGou with synced highlighting, and library sync over the same `muzika-library.json`.

### Verified on the device
- Installs and runs with zero crashes
- **Sync round-trip**: Fedora exported 33330 bytes → Syncthing → the app imported and wrote back 33817 bytes stamped `"device": "Pixel 7 Pro"` → Syncthing carried it back to Fedora. Both ends now hold MyTop (4) and acdc (112) with 7 favourites; folder reports `need=0 errors=0`.
- `muzika.db` created and populated in the app's data directory
- On-device playback was confirmed later the same day — see the entries above.

## 2026-09-25 — SoundCloud and Bandcamp as first-class sources

### Added
- **What**: `muzika/sources.py` — a source layer beyond YouTube Music, starting with **SoundCloud** and **Bandcamp**
- **Why**: requested. Neither needs an account or API key: SoundCloud search goes through yt-dlp's own `scsearch`, Bandcamp through the autocomplete endpoint its website uses, and yt-dlp extracts streams for both.
- **What**: search results now show SoundCloud and Bandcamp sections alongside YouTube's
- **What**: `Api.stream()` takes a whole track instead of a bare video id
- **Why**: non-YouTube tracks carry a page URL that an id cannot express. The player passes the track through.
- **What**: `source` and `url` columns on `favourites` and `playlist_tracks`, added by migration for existing databases, and carried in `muzika-library.json`
- **Why**: without them a Bandcamp track degraded to an unplayable YouTube id as soon as it was saved or synced.

### Verified
- All three sources play through the real player: soundcloud PLAYS, bandcamp PLAYS, youtube PLAYS
- Search renders `['Songs', 'SoundCloud', 'Bandcamp']`
- A Bandcamp track survives save → export → import with its source and URL intact
- The existing library migrated with no loss (acdc 112 songs, MyTop 4)
- A source that fails is skipped; it costs results, never the whole search

## 2026-09-25 — Lyrics: four sources, synced always preferred

### Fixed
- **What**: lyrics showed but did not follow the song
- **Why**: YouTube Music sometimes returns *plain* (untimed) lyrics, and we accepted them and stopped looking. Untimed text can never follow playback. The chain now treats **synced lyrics from any source as better than plain text from a nearer one**, and only falls back to plain when no provider has timings.

---

## Earlier entries were lost

On 2026-09-25 two changelog updates were written with `open(path, "w").write(new + open(path).read())`.
Python opens the file for writing — truncating it — *before* the read runs, so each of those
updates destroyed everything already in the file. The project is not under version control, so
there was no copy to restore from. Everything above was reassembled from drafts and from the
session transcript; the entries below existed and are gone. Their headings are recorded here
because that is all that survived:

- `## 2026-09-24 — Fixed: import crashed on FOREIGN KEY constraint`
- `## 2026-09-24 — Syncthing sync to the Pixel; debug overlay removed`
- `## 2026-09-24 — Android app (OuterTune fork) with Muzika sync`
- `## 2026-09-24 — Library sync through a synced folder`
- `## 2026-09-24 — Library tabs drop to icons instead of truncating`
- and further 2026-09-24 entries covering the desktop player's own construction, whose
  headings were never captured. the system-level changelog in the home directory has a 2026-09-24 entry describing
  that work from the system side and is the nearest surviving account.
