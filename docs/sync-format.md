# Muzika library sync format

Syncthing, Dropbox, Nextcloud and OpenCloud all do the same thing: sync a
folder. So Muzika does not integrate with any of them. It writes one file into
a folder you already sync, and whichever service you run carries it.

No API keys, no OAuth, no account linking, and it works with any service that
can sync a directory — including ones not listed here.

## The file

`muzika-library.json`, written into the folder you choose.

```json
{
  "format": "muzika-library",
  "version": 1,
  "updated_at": 1790000000.0,
  "device": "fedora",
  "playlists": [
    {
      "name": "Road Trip",
      "updated_at": 1790000000.0,
      "tracks": [
        {"id": "khnokW3Mw24", "title": "Instant Crush",
         "artist": "Daft Punk", "duration": 337, "thumb": "https://…"}
      ]
    }
  ],
  "favourites": [
    {"id": "…", "title": "…", "artist": "…", "duration": 0, "thumb": null}
  ]
}
```

`id` is the YouTube video id, which is what makes the entry portable: any
client that can play a YouTube video id can play the track.

## Saved albums, artists and playlists

`library` carries what you have saved from the catalogue, as opposed to
playlists you built yourself:

```json
{
  "library": [
    {"kind": "album",    "id": "MPREb_…", "title": "Painkiller", "subtitle": "Judas Priest", "thumb": "…"},
    {"kind": "artist",   "id": "UC…",     "title": "Thundertale", "subtitle": "4.37K subscribers", "thumb": "…"},
    {"kind": "playlist", "id": "VLPL…",   "title": "Katedra", "subtitle": "Milda Drums", "thumb": "…"}
  ]
}
```

`kind` is one of `album`, `artist` or `playlist`, and `id` is the YouTube Music
browse id, so either client can open the real page from it. The key is additive:
a reader that predates it carries on with `playlists` and `favourites`.

## Music files

The library file describes music; it never contains audio. Files travel by
sitting in the synced folder:

```
<sync folder>/Music/<library folder name>/<whatever structure it had>
```

A local track's `id` is `local:` followed by that path *relative to `Music/`*,
and its `url` is the same relative path. Both clients compute it identically,
which is what lets a playlist mixing YouTube and local songs resolve on either
device. `source` is `"local"`.

Muzika copies into that folder and never moves the originals. Whichever
service the user runs — Syncthing, the Dropbox app, Nextcloud, OpenCloud —
carries the files; nothing here re-implements file transfer.

## Merge rules

Deliberately simple, because a sync conflict resolved cleverly and wrongly is
worse than one resolved predictably.

- **Playlists are matched by name**, case-insensitively.
- A playlist that exists on only one side is **created** on the other.
- When both sides have it and the track lists differ, the side with the newer
  `updated_at` **replaces** the other. The lists are not merged into something
  neither device chose.
- **Favourites are unioned.** A favourite is never removed by a sync.
- **Saved items are unioned**, on `(kind, id)`. Unsaving an album on one device
  does not unsave it on the other.
- Importing twice changes nothing — the operation is idempotent.

Deletions do not propagate. Removing a track on one device and syncing will
not remove it elsewhere unless that playlist is also the newer one. This is a
deliberate trade: silent data loss across devices is the worse failure.

## Writing

The file is written to a temporary name in the same directory and then
`os.replace()`d into place, so a sync client never picks up a half-written
file.

## Reading it again

Both players watch the file while they are running, so a change made on one
device shows up on the other without a restart.

The file has to be watched through its **directory**, not by itself. A sync
client writes a temporary file and renames it into place, which means the inode
a watcher had opened is not the inode that ends up holding the library; watching
the name within the directory is what catches the rename.

On Android there is a second mechanism behind the first. `/storage/emulated/0`
is a FUSE mount, and inotify there does not reliably report writes made by a
*different* app - which is the only case that matters, since the writer is the
sync client. The app therefore also checks the file's size and timestamp every
few seconds while it is in the foreground, and once more whenever it is resumed.
When the event does arrive the reload is immediate; when it does not, the delay
is bounded by the poll rather than by the next launch.

A reload must not be triggered by the player's own writes. Rather than ignoring
events for a few seconds after writing - which leaves a window where a genuine
incoming change is mistaken for the echo and dropped - each player records the
file's fingerprint as it leaves it. Anything that does not match is somebody
else's change, however soon it arrives.

Watching only pulls. Local edits are pushed as they happen, so there is no need
to write the file back on every reload, and not doing so keeps two devices from
taking turns rewriting it.

## What is playing: `muzika-nowplaying.json`

A second file, written into the same folder, carries **what is playing** from
one device to another: pause on the desktop, press play on the phone, and the
phone carries on with the same song, from the same spot, in the same shuffled
order. And the other way round.

It is kept out of the library file on purpose. It changes at every track and
every pause; folded into the library it would rewrite that file constantly and
turn every listening session into sync conflicts.

```json
{
  "format": "muzika-nowplaying",
  "version": 1,
  "device_id": "0b6c2f1e-…",
  "device": "Pixel 7 Pro",
  "updated_at": 1790000000.5,
  "playing": false,
  "position_ms": 38207,
  "duration_ms": 231000,
  "cursor": 1,
  "track_id": "khnokW3Mw24",
  "shuffle": true,
  "repeat": "none",
  "queue": [
    {"id": "khnokW3Mw24", "title": "Instant Crush", "artist": "Daft Punk",
     "duration": 337, "thumb": "https://…", "source": "youtube", "url": null}
  ],
  "order": [0]
}
```

- `queue` is the tracks in the order they were added; `order` is the sequence
  actually played - a permutation of queue indices when shuffled - and
  `cursor` is the index *into `order`* of the current track. Carrying the order
  rather than re-shuffling is what keeps "the same shuffle" the same.
- `track_id` names the current track. A reader trusts `cursor` only where that
  track actually sits, and otherwise looks it up by id.
- `repeat` is `none`, `all` or `one`. `updated_at` is in seconds, like the
  library file. Tracks use the library file's track shape, always with
  `source` and `url`.
- `device_id` is a random id per install. A device never takes over its own
  write. `device` is only ever shown: "Picked up … from Pixel 7 Pro".

**When it is written.** When the device's own playback changes: a track
starts, play or pause, a seek, the queue or shuffle or repeat changes - settled
for 1.5 s so a burst writes once, and not while a stream is still resolving.
Not on a timer: while `playing` is true a reader works the position out from
`updated_at`, walking forward through `order` by each track's `duration`. Both
players also write it when they quit. It is written under a temporary name
Syncthing ignores (`.syncthing.<name>.tmp`) and renamed into place.

**When it is taken over: the newest session wins.** Pressing play, skip or back
on a device that is not playing, bringing its window or app to the front, or
the widget redrawing, takes the file over when it came from another device and
is newer than the last change this device made to its own playback. It arrives
paused, at its position, with nothing loaded until play. A device that is
playing never takes anything over; its own session is the newer one.

**Limits.**
- **Delivery speed.** A pause reaches the other device as fast as the sync
  client carries the file. Both apps ask Syncthing to scan the file the
  moment they write it (`POST /rest/db/scan?folder=<id>&sub=<file>`), so on
  the same network it takes a few seconds. The desktop reads Syncthing's API
  key from its config.xml. On Android that file is private to the Syncthing
  app, so the key is pasted once in Settings → Syncthing API key; without it
  the phone's Syncthing may not notice the write until its next full rescan,
  hourly by default.
- **Writers that die.** A writer killed mid-song never says it stopped, so
  winding forward stops after two hours.
- **No remote control.** One device cannot pause another: starting on the
  phone leaves the desktop playing until you pause it.
- **Folder backend only.** The Dropbox backend has no shared folder for this file.

## Songs inside long videos: `muzika-splits.json`

A one-hour "full album" or mix on YouTube holds many songs. Both players show
and play them one by one, streaming the original video - nothing is downloaded
or cut. A third file in the same folder carries **which songs are inside which
video**, so the phone never re-does what the desktop worked out, and a
correction made on one device shows on the other.

### A song is an ordinary track

A song inside a video is a track like any other, in playlists, favourites,
history, the queue and the handoff file. Its id is the video id, `#t=`, and the
whole second it starts at; its `duration` gives the end:

```json
{"id": "H05hKwh7sfY#t=177", "title": "Backseat Loaded", "artist": "DV8",
 "duration": 180, "thumb": "https://…"}
```

`H05hKwh7sfY#t=177` with `duration` 180 is 177 s to 357 s of video
`H05hKwh7sfY`. No other field is needed anywhere. A position in the handoff
file (`position_ms`) counts from the song's own start, never the video's.

A player that predates this feature cannot play such an id, which is why both
apps ship it in the same release (1.16.0).

### The file

```json
{
  "format": "muzika-splits",
  "version": 1,
  "updated_at": 1796900000.0,
  "device": "fedora",
  "videos": {
    "H05hKwh7sfY": {
      "status": "done",
      "method": "chapters",
      "title": "Outlaw Country Southern Rock … Full Album",
      "artist": "DV8",
      "duration": 4859,
      "thumb": "https://…",
      "updated_at": 1796900000.0,
      "gen": 0,
      "edited": false,
      "device": "fedora",
      "songs": [
        {"start": 0, "end": 177000, "title": "Felonies and Melodies",
         "artist": "DV8", "named_by": "chapter"},
        {"start": 177000, "end": 357000, "title": "Backseat Loaded",
         "artist": "DV8", "named_by": "chapter"}
      ]
    }
  }
}
```

- `start` and `end` are milliseconds into the video. Songs are in order and
  touch: each `end` is the next `start`. A song's track id uses
  `start // 1000`.
- `status`: `done` (songs found), `none` (looked at; it is one song - play it
  whole), `wanted` (a request: the phone asks the desktop to look at it),
  `failed` (retried after a day).
- `method`: `chapters`, `description`, `album`, `silence` or `edited`.
- `named_by` per song: `chapter`, `album`, `shazam`, `user`, or null (an
  unnamed "Part 3"). `repeat_of`, when present, is the index of an earlier
  song that is the same audio. `thumb` per song is optional (an album cover).
- `edited` is true once the user corrected the songs (rename, join with next,
  split here). Detection never overwrites an edited entry.
- `gen` is bumped by "Find the songs again", which throws corrections away.
- `aligned` (optional, written by the desktop) is true once song starts found
  from chapters, a tracklist or album lengths were moved onto the real gaps in
  the sound: each start goes to the nearest silence within 8 seconds, if there
  is one. Chapter marks are often a few seconds off. The phone keeps the field
  as it is, and it splits by chapters without aligning, so the desktop aligns
  what the phone split. A saved song from a video is matched to the new songs
  by its middle, so a start that moved a few seconds still finds its own song.
- `match` per song (optional, written by the desktop) is the same song on its
  own on YouTube Music: `{"id", "title", "artist", "duration", "thumb", "for"}`,
  or `"id": null` when it looked and nothing fitted. It has to be the same
  title (version notes like "Remastered" ignored), the same main artist, and a
  length within 12 s or 8 % of the song in the mix. `for` is the
  `"title|artist"` it was looked up for, so a rename makes it stale until the
  desktop looks again. Both apps then use the stand-alone track instead of
  the stretch of the mix, in queues and saved lists, unless that list already
  holds it. The song playing right now is never swapped. Unnamed parts
  ("Part 3") and repeats are never looked up. The phone keeps the field as it is.

Only videos of **10 minutes or more** are looked at (a song that long that gets
cut by mistake is put back together with "Join with next").

### Merge rules

Per video, the entry that ranks higher wins, comparing in order:

1. `gen`, higher first ("start over" beats everything before it);
2. level: edited (3) > `done`/`none` (2) > `failed` (1) > `wanted` (0);
3. `updated_at`, newer first.

So a request never replaces a result, a result never replaces a correction,
and the newer of two results wins. Entries whose key is not an 11-character
video id are ignored.

### Who does what

- **Desktop**: chapters (yt-dlp also reads description tracklists), then
  description timestamps, then an album's track lengths (an album linked in
  the description - Deezer, Apple Music, Spotify - or an album by the uploader
  whose length fits, from Deezer or MusicBrainz), then silence detection on
  the downloaded low-bitrate audio, a repeat check, and Shazam for parts still
  unnamed (two samples of a part must agree).
- **Android**: chapters from NewPipeExtractor's stream segments and the
  description's timestamps. For anything else it writes a `wanted` entry and
  the desktop answers it.

### Saved lists follow the songs

When a video's songs become known or change, every playlist and the
favourites are brought in line: the whole video becomes all of its songs where
it stood; a single saved song keeps its place and takes the current name (if a
join removed its id, it becomes the song now playing at its start); once a
video turns out to be one song, its songs become the whole video again. The
rule is `splits.rewrite()` on the desktop and `Splits.rewrite()` on Android.
