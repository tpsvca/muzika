<h1 align="center">Muzika</h1>

<p align="center">
  <b>A music player for Linux and Android that needs no account.</b><br>
  YouTube Music, SoundCloud, Bandcamp and your own files — with your library
  synced between every device you own.
</p>

<p align="center">
  <a href="../../releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/tpsvca/muzika?style=flat-square&color=2E6F40"></a>
  <a href="LICENSE"><img alt="Licence" src="https://img.shields.io/badge/licence-GPL--3.0--or--later-2E6F40?style=flat-square"></a>
  <img alt="Platforms" src="https://img.shields.io/badge/platforms-Linux%20%7C%20Android-2E6F40?style=flat-square">
  <img alt="Accounts required" src="https://img.shields.io/badge/accounts-none-2E6F40?style=flat-square">
</p>

<p align="center">
  <img src="docs/desktop/home.png" width="58%" />
  <img src="docs/android/home.png" width="24%" />
</p>

---

## What Muzika is

Two players — one for the **Linux desktop**, one for **Android** — that share a
single library file. Search once, save once, and the playlist you built on your
laptop is on your phone the next time you open it.

There is **no sign-in, no API key and no Muzika server**. YouTube Music's
catalogue endpoints answer anonymously, so browsing, searching and radios work
without an account; audio is resolved by the same extractors NewPipe and yt-dlp
use. The home page's suggestions are computed **on your own device** from your
own play history — it is not uploaded anywhere. (Recognising a song does ask an
outside service; [see below](#recognising-songs).)

### Sources

| Source | Search | Albums / artists | Streams |
|---|---|---|---|
| **YouTube Music** | yes | yes | yes |
| **SoundCloud** | yes | — | yes |
| **Bandcamp** | yes | — | yes |
| **Your own files** | yes | from tags | local |

Local files work for mp3, flac, m4a, aac, ogg, opus, wav, wma and more, read
with their real tags, track numbers and cover art — and an untagged file falls
back sensibly to its folder structure.

### Features

- **Search** songs, albums, artists and playlists, with filters.
- **Explore** — 36 of YouTube Music's moods and genres, each a shelf of curated
  playlists.
- **Song radio** — search for a song, listen to it to the end, and what follows
  is a radio built from it: YouTube Music's radio for that song (its style, mood
  and feeling) with more by the same band threaded through, instead of the next
  search result. Skipping still goes to the next result.
- **Songs inside long videos** — a one-hour "full album" or mix plays and
  shows as its separate songs, everywhere: playlists, favourites, the queue,
  shuffle. Songs come from the video's chapters or the tracklist in its
  description; the desktop also matches the album the video comes from
  (Deezer, Apple Music, MusicBrainz), finds the silences between songs, and
  names what is still unnamed with Shazam. The phone asks the desktop about
  videos it cannot work out itself. Every song can be renamed, joined with
  the next or split at the spot that is playing. Nothing is downloaded or
  cut: the songs stream from the original video, gaplessly.
- **Recognise a song** — the big Identify button on Android (also a home-screen
  widget, a quick settings tile and a launcher shortcut), the microphone beside
  Search or Ctrl+I on the desktop. Muzika names most songs after about
  3 seconds of listening (12 at most) and plays them, from the start or from the moment you are hearing. The
  desktop can also listen to whatever the computer itself is playing. See
  [Recognising songs](#recognising-songs).
- **Import from Spotify** — on Android, Share a Spotify playlist or album and
  pick Muzika; on the desktop, paste or drop the link. Each song is looked up
  on YouTube Music (the artist must match, the length decides between
  recordings) and you see what was found, found loosely and not found before
  saving. Spotify shows other apps the first 100 songs; for longer playlists
  import an [Exportify](https://exportify.net) CSV.
- **Made for you** — your most-played artists seed radios, and the home page is
  built from them.
- **Your library** — playlists you build, liked songs, saved albums and artists,
  listening history, and everything on disk.
- **Lyrics**, time-synced and following the song, from LRCLIB, NetEase and
  KuGou when YouTube Music has none.
- **Queue** with shuffle and repeat, reorderable playlists.
- **Light / dark / system** theming, wallpaper colours on Android.
- **System integration** — MPRIS on the desktop; media notification, lock-screen
  controls, a home-screen widget and launcher shortcuts on Android.

<p align="center">
  <img src="docs/android/explore.png" width="23%" />
  <img src="docs/android/search.png" width="23%" />
  <img src="docs/android/albums.png" width="23%" />
  <img src="docs/android/media-controls.png" width="23%" />
</p>

---

## Recognising songs

Shazam is asked first, while Muzika is still listening: after 3 seconds, after
6, and with the full 12 if needed. Listening stops at the first answer. Shazam
needs no account and gets a fingerprint of the sound, never the recording. It has no official public service for this, so it can
refuse for a while when asked too often, or stop working one day.

**Optional backup: AudD.** With your own AudD token, Muzika asks
[AudD](https://audd.io/) whenever Shazam is busy. AudD is sent the
12-second recording itself, so it is off until you add a token. To get one:

1. Sign up at [dashboard.audd.io](https://dashboard.audd.io/). No card is needed.
2. Copy the API token shown there.
3. Paste it into Muzika: **Settings → Recognition** on the desktop, **Settings →
   Recognising songs → AudD token** on Android. Use *Test* to check it.

The same token works on all your devices, but it is not synced: add it on each.
AudD gives 300 free requests in the first 14 days, then charges from $5 a month
for 1,000 (December 2026). Without a token, a busy Shazam is asked once more at
the end, and after that you can ask again with the same recording.

The fingerprint code is ported from [SongRec](https://github.com/marin-m/SongRec)
by way of [Audile](https://github.com/AudileTeam/Audile), both GPL-3.0.

---

## Install

### Android

**Obtainium (recommended — you get updates)**

1. Install [Obtainium](https://github.com/ImranR98/Obtainium).
2. *Add App* → paste `https://github.com/tpsvca/muzika` → *Add*.

It tracks every new release and updates in place.

**Or install the APK directly**

Download `muzika-x.y.z.apk` from the [latest release](../../releases/latest)
and open it. Android 8.0 (API 26) or newer.

> On first launch Muzika asks for all-files access. It is used for one thing:
> the sync folder holding `muzika-library.json` and, if you want it, your music.
> Nothing else is read.

### Linux

#### One command

```bash
curl -fsSL https://raw.githubusercontent.com/tpsvca/muzika/main/desktop/bootstrap.sh | bash
```

It works out your distribution, **shows you the package command and waits for
you to agree** before running anything, then clones the repo and installs.
Tested on Fedora, Debian, Ubuntu, Arch and openSUSE.

Piping a script from the internet into a shell deserves a second of thought,
so read it first if you would rather — it is 120 lines:

```bash
curl -fsSL https://raw.githubusercontent.com/tpsvca/muzika/main/desktop/bootstrap.sh -o muzika-bootstrap.sh
less muzika-bootstrap.sh && bash muzika-bootstrap.sh
```

`MUZIKA_SRC=/path` clones somewhere other than `~/muzika`, and `MUZIKA_YES=1`
skips the confirmation for an unattended install.

#### Or step by step

GTK4, libadwaita and GStreamer come from your distribution; the rest is a
normal Python install.

**Muzika needs libadwaita 1.7 or newer.** That means **Fedora 42+**,
**Debian 13 (trixie)+**, **Ubuntu 25.04+**, or a rolling release such as Arch.
Older releases — Debian 12, Ubuntu 22.04 and 24.04 LTS, Fedora 41 — ship
libadwaita 1.5 or earlier and the app will not start on them. `install.sh`
checks this and says so rather than letting you find out later.

<details open>
<summary><b>Fedora</b></summary>

```bash
sudo dnf install python3-gobject gtk4 libadwaita gstreamer1 gstreamer1-plugins-base gstreamer1-plugins-good gstreamer1-plugins-bad-free
```
</details>

<details>
<summary><b>Debian / Ubuntu</b></summary>

```bash
sudo apt update && sudo apt install python3-gi python3-gi-cairo python3-venv gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gstreamer1.0-plugins-good gstreamer1.0-plugins-bad
```
</details>

<details>
<summary><b>Arch</b></summary>

```bash
sudo pacman -Syu python-gobject gtk4 libadwaita gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad
```
</details>

<details>
<summary><b>openSUSE</b></summary>

```bash
sudo zypper install python3-gobject python3-gobject-Gdk typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 typelib-1_0-Gst-1_0 typelib-1_0-GstPbutils-1_0 gstreamer-plugins-good gstreamer-plugins-bad
```
</details>

> Debian and Ubuntu split things other distributions ship together, and
> nothing else pulls the pieces in:
>
> - `gir1.2-gstreamer-1.0` / `gir1.2-gst-plugins-base-1.0` are GStreamer's
>   GObject **bindings** — the plugin packages alone are not enough and the app
>   cannot start without them.
> - `python3-venv` is what lets `python3 -m venv` build an environment. Without
>   it `install.sh` cannot create the virtualenv.
>
> `apt update` is part of the command on purpose. A package index that predates
> the mirror's current version makes apt ask for a `.deb` that has already been
> removed from the pool, and it fails with a bare `404 Not Found`.

Then:

```bash
git clone https://github.com/tpsvca/muzika.git
cd muzika/desktop
./install.sh
```

That creates a virtualenv under `~/.local/share/muzika/venv`, links the
`muzika` command into `~/.local/bin`, and adds the menu entry and icon.
Nothing is installed system-wide and no system Python package is touched —
which is also why it works on Debian and Ubuntu, where `pip install --user`
is refused outright ([PEP 668](https://peps.python.org/pep-0668/)).

Run it from the applications menu, or `muzika`. To run from the checkout
without installing anything: `./bin/muzika`. To remove it: `./uninstall.sh`
(your playlists and settings are kept).

### Updating

Pull and re-run the installer. It reuses the same virtualenv, so this is also
how you move between versions:

```bash
cd muzika && git pull && cd desktop && ./install.sh
```

Your playlists, settings and listening history live in
`~/.local/share/muzika/` and are untouched by an update.

Separately, extraction only keeps working because `yt-dlp` and `ytmusicapi`
keep up with the services. Those move faster than Muzika does, so update them
whenever a search or a track stops working:

```bash
~/.local/share/muzika/venv/bin/pip install --upgrade yt-dlp ytmusicapi
```

### If apt cannot find a package

A `404 Not Found` on a `.deb` while apt insists everything is up to date means
the local package index is naming a version the mirror has already replaced —
Debian's point releases supersede files and remove the old ones. `apt update`
alone will not fix it, because apt believes its index is current. Throw the
index away and fetch it again:

```bash
sudo rm -rf /var/lib/apt/lists/* && sudo apt update
```

### If it will not start

Ask the app what is missing — it names the packages for your distribution:

```bash
~/.local/share/muzika/venv/bin/python -m muzika.preflight
```

---

## Syncing between devices

Both apps read and write **one file**, `muzika-library.json`, in a folder of
your choosing. Point every device at a folder your sync service already
carries and they meet — there is no account and no server in the middle.

Works with **Syncthing**, **Dropbox**, **Nextcloud**, **OpenCloud**, or
anything else that syncs a folder. Set it in **Settings → Sync** on each
device; Android defaults to `/storage/emulated/0/Muzika`. Dropbox can also be
driven directly over its API with a token you generate yourself.

To carry the audio as well, add a music folder in **Settings → Music** on the
desktop and press *Copy music into the sync folder*. Your originals are never
moved. The format is documented in [`docs/sync-format.md`](docs/sync-format.md).

The songs found inside long videos travel in a second file next to it,
`muzika-splits.json`, so a correction made on one device shows on the other.

---

## Building

### Android

```bash
cd android
./gradlew assembleDebug        # app/build/outputs/apk/debug/
./gradlew testDebugUnitTest    # live tests against the real API
```

JDK 17 and an Android SDK. Point at the SDK with `local.properties`
(`sdk.dir=/path/to/Android/Sdk`) or `ANDROID_HOME`.

### Desktop

```bash
cd desktop && pip install --user -e .
```

---

## How it works

YouTube Music's `browse`, `search` and `next` endpoints answer **anonymously**;
only its `player` endpoint demands a login. That single fact is why this works
without an account: the catalogue — search, albums, artists, moods, radios —
comes straight from InnerTube, while the audio stream is resolved by
[NewPipeExtractor](https://github.com/TeamNewPipe/NewPipeExtractor) on Android
and [yt-dlp](https://github.com/yt-dlp/yt-dlp) on the desktop.

| | Desktop | Android |
|---|---|---|
| UI | GTK4 + libadwaita | Jetpack Compose, Material 3 |
| Language | Python | Kotlin |
| Playback | GStreamer `playbin3` | Media3 ExoPlayer |
| Extraction | yt-dlp, ytmusicapi | NewPipeExtractor, InnerTube |
| Storage | SQLite | SQLite |

---

## Credits

Muzika stands on work other people did first:

- **[AudioTube](https://invent.kde.org/multimedia/audiotube)** (KDE) — the
  desktop player began as a GNOME-native answer to AudioTube, and its approach
  of pairing `ytmusicapi` with `yt-dlp` is the one Muzika still uses. If you are
  on KDE, use AudioTube; it is a fine player and better integrated there than
  this will ever be.
- **[NewPipeExtractor](https://github.com/TeamNewPipe/NewPipeExtractor)** (Team NewPipe)
- **[yt-dlp](https://github.com/yt-dlp/yt-dlp)** and
  **[ytmusicapi](https://github.com/sigma67/ytmusicapi)**
- **[LRCLIB](https://lrclib.net/)** for synced lyrics

---

## Support

Muzika is free and always will be. If it saved you some time or replaced
something worse, you can buy me a coffee:

<a href="https://www.paypal.com/donate/?business=jonas%40a777web.com&item_name=Muzika&currency_code=EUR&amount=5">
  <img alt="Buy me a coffee" src="https://img.shields.io/badge/Buy%20me%20a%20coffee-PayPal-2E6F40?style=for-the-badge&logo=paypal&logoColor=white">
</a>

---

## Contributing

Issues and pull requests are welcome — see
[CONTRIBUTING.md](CONTRIBUTING.md). Keep changes focused, and say in the PR
what you actually verified rather than what you expect to work.

---

## Legal

Muzika is an independent project, not affiliated with, endorsed by or connected
to Google, YouTube, SoundCloud or Bandcamp in any way.

It extracts publicly reachable streams the same way NewPipe and yt-dlp do.
Doing so may conflict with those services' Terms of Service in your
jurisdiction, and you are responsible for how you use it. Nothing here
circumvents DRM, paid subscriptions or access controls, and no content is
hosted or redistributed.

## Licence

[GPL-3.0-or-later](LICENSE). The Android app links NewPipeExtractor, which is
GPL-3.0 — so the GPL here is a requirement, not a preference.
