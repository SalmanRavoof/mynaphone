<h1>
  <img src="docs/images/banner.png" alt="Mynaphone" width="880">
</h1>

[![Tests](https://github.com/SalmanRavoof/mynaphone/actions/workflows/tests.yml/badge.svg)](https://github.com/SalmanRavoof/mynaphone/actions/workflows/tests.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)
![Windows 10 2004+ and 11](https://img.shields.io/badge/Windows-10%202004%2B%20%7C%2011-0078D4)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-3776AB)

Keeps a private, properly tagged copy of the songs you play on your Windows PC, so you can listen
when the internet is down.

Mynaphone runs in the system tray. When a song plays in Spotify, or in YouTube Music in Chrome,
Edge, Brave, Vivaldi, or Opera (through a small browser extension that comes in this repository), it
records that app's own audio and keeps the recording only if it captured the whole song cleanly.

Then it finds out which song it was, using a free AcoustID key you register once, adds lyrics and
cover art, and files it as an AAC file in a folder layout you can copy to a phone or to a USB stick
for the car.

The name is [myna plus gramophone](docs/name.md). The myna is the Indian bird that repeats whatever
it hears.

**[Install](docs/install.md)** · **[Record your first song](docs/first-song.md)** ·
**[Everyday use](docs/using.md)** · **[Troubleshooting](docs/troubleshooting.md)** ·
**[All docs](docs/README.md)**

![The Status page recording Woh Ladki Jo from Spotify, with the cover, a progress line, the counts and the last few takes](docs/images/status.png)

> [!NOTE]
> Mynaphone has no packaged release yet. It runs from a copy of this repository with Python, and the
> [install guide](docs/install.md) takes about 15 minutes. It is in daily use by its author.

## What it does

- Records per app, so notifications and other programs never end up in a recording.
- Keeps a take only when the song played from the first second to the last, with no pause, seek,
  stall or dropout. Anything else is discarded and the reason is written down.
- Tells you when Spotify says it's playing and no sound reaches Mynaphone, with the likely cause, such
  as Spotify muted in the Volume Mixer or playing on another device (the Spotify bridge spots that one).
- Identifies each song by acoustic fingerprint through AcoustID and MusicBrainz, and fills in artist,
  album, year, track number, composer, singers, label, ISRC and more. This needs the free AcoustID
  key; without it, songs are filed with the tags Spotify reported.
- Adds synced lyrics and cover art. Spotify's own lyrics arrive through the optional Spotify bridge,
  which needs Spicetify; LRCLIB supplies the rest with no setup.
- Files songs as `Soundtracks/<Album (Year)>/<NN Title>.m4a` or `Artists/<Artist>/<Album>/...`, with
  singers in the artist tag and the music director as album artist and composer.
- Skips any song it already has, unless the song is now playing at a higher quality tier.
- Remembers which metadata is still missing for every song, retries on its own, and lets you fill
  in the rest by hand.
- Counts how many of each album's songs you have, and keeps a Wanted list of the albums you're nearest
  to finishing. With the Spotify bridge, it plays an album's missing songs in Spotify and records them.
- Records and verifies without internet. Lookups wait for the connection to come back.

| Every take and why it was kept or discarded | Each song's missing details beside the editor |
|---|---|
| ![The Activity page, listing takes with their result and reason above the live log](docs/images/activity.png) | ![The Library page, with a song's missing details beside the editor](docs/images/library.png) |

## Things it never does

- Download files from Spotify, YouTube or anywhere else.
- Decrypt, bypass or remove copy protection of any kind. It records the sound Windows is already
  sending to your speakers, the same way a screen recorder does.
- Share anything. It has no accounts, no cloud and no upload feature. Everything stays on your PC.

## Services, formats and players it works with

| | Supported today | Notes |
|---|---|---|
| Music sources | Spotify desktop app; YouTube and YouTube Music in Chrome, Edge, Brave, Vivaldi, or Opera with the bundled browser extension | Brave, Vivaldi, and Opera haven't been tested end to end yet. Any other Windows app that reports what it plays can be added by process name, untested |
| Spotify plans | Free, Premium, Premium with lossless | The recording matches the plan's stream quality; lossless captures stay FLAC |
| Output formats | AAC (default), MP3, Opus, FLAC | Full tags, cover art and lyrics in every format |
| Players for the result | Car head units, iPhone, Android, any computer; foobar2000, MusicBee, Poweramp, Navidrome, Jellyfin, Plexamp | Synced lyrics are embedded and also saved as `.lrc` files |
| Metadata sources | AcoustID, MusicBrainz, Spotify, YouTube Music, LRCLIB, Cover Art Archive, Apple's iTunes Search API, Last.fm | All free; AcoustID needs a free application key, and Last.fm (optional, for genres) a free API key |

## System requirements

| | Minimum |
|---|---|
| Windows | 10 version 2004 (build 19041) or later, or Windows 11, 64-bit |
| Python | 3.11 or later |
| Processor and memory | Any PC that runs Spotify comfortably. Measured on the author's laptop: under 1 % of the CPU while listening, about 500 MB of memory with the window open |
| Disk | About 9 MB per archived song as AAC, 30 MB as FLAC, plus 2 GB of working space; 5,000 songs need about 45 GB |
| Audio | Any output device; the recording does not depend on your speakers or the Windows volume |
| Network | Needed only for identification, lyrics and cover art, about 100 KB per song; recording works offline |
| Optional | Spicetify for the Spotify bridge (exact ids, quality tier, Spotify's lyrics); Chrome, Edge, Brave, Vivaldi, or Opera with the bundled extension for YouTube |

macOS and Linux are not supported, because per-app audio capture and the media-session data the
recorder depends on are Windows features. The library it produces plays on any device.

## Install

1. Install Python 3.11 or later from the [Python downloads for Windows](https://www.python.org/downloads/windows/),
   ticking **Add python.exe to PATH**.
2. Download or clone this repository, for example to `D:\Mynaphone`.
3. In PowerShell, inside that folder, run these 3 commands:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\pip install -e .
   .\.venv\Scripts\python -m mynaphone setup-tools
   ```

   The last one downloads ffmpeg and Chromaprint into the `tools` folder and builds the small
   capture helper with the C# compiler that comes with Windows. No administrator rights are needed.
4. Copy `config.example.toml` to `config.toml`.
5. Start the app:

   ```powershell
   .\.venv\Scripts\python -m mynaphone gui
   ```

   It opens on a **Set up** page that walks you through the rest: the free AcoustID key, the library
   folder with an estimate of how many songs fit, and the optional Spotify and browser bridges.
   To open it later without PowerShell, tick **Shortcut in the Start menu** in Settings.

The [install guide](docs/install.md) covers each step in full, with screenshots of the Set up and
Setup check pages, plus updating and uninstalling.

## Quick start

1. Open Mynaphone and go to **Setup check**. Select **Run checks** and fix anything marked Problem.
2. In Spotify, set **Streaming quality** to a fixed value rather than Automatic, and switch
   **Normalize volume**, **Crossfade** and **Automix** off. The Setup check page lists these.
3. On the **Status** page, select **Start**. The myna's eye in the tray icon turns red while a song records.
4. Play a song in Spotify from its beginning and let it finish.
5. Within a minute the song appears on the **Library** page with its tags, and the file is in your
   library folder.

[Record your first song](docs/first-song.md) walks through the same steps and shows what each page
looks like along the way.

## Documentation

The [documentation index](docs/README.md) groups every page by what you want to do. You can also read
them on the [docs site](https://salmanravoof.github.io/mynaphone/), with search and a reference made
from the code.

| Page | What you'll find |
|---|---|
| [Install guide](docs/install.md) | Setup step by step, the AcoustID key, the Spotify and browser bridges, updating, uninstalling |
| [Record your first song](docs/first-song.md) | A first recording from start to finish, and what each page shows along the way |
| [Using Mynaphone](docs/using.md) | Everyday tasks: recording, harvest mode, fixing a song's details, copying to a USB stick |
| [The window and the tray](docs/window.md) | Every page, button and column, with screenshots |
| [Settings reference](docs/settings.md) | Every setting, where it is in the window, its default and what it changes |
| [Command line](docs/command-line.md) | Every command and option, for running without the window |
| [How it works](docs/how-it-works.md) | The capture pipeline, the keep-or-discard rules, identification, what goes over the network |
| [Troubleshooting guide](docs/troubleshooting.md) | Symptoms, causes and fixes, and where the logs are |
| [Questions and answers](docs/faq.md) | Quality, account safety, formats, devices, privacy, comparisons with other tools |
| [Security and privacy](docs/security.md) | What the app can reach, what it sends, and how to report a vulnerability |
| [Legal notice](docs/legal.md) | What the app does and doesn't do, and what you are responsible for |
| [Design research](docs/research.md) | The survey of existing tools and techniques the design came from |
| [Where the name comes from](docs/name.md) | The myna, the gramophone, and what each one has to do with the app |

## Intended use and legal notice

Mynaphone records the audio that your own computer is already playing, through Windows' per-app
audio capture. It does not download files from any service, does not remove or bypass encryption
or any other copy protection, and does not share anything with anyone.

It is built for one person keeping a private copy of music they listen to, on their own machine, for
their own listening.

Whether making such a copy is permitted depends on where you live and on the terms of the services
you use. Some services' terms prohibit recording or ripping their streams.

You are responsible for checking the law and the terms that apply to you before you use Mynaphone,
and for what you do with the recordings. Don't share, upload, sell or redistribute them.

Mynaphone is an independent open-source project with no connection to Spotify, YouTube, Google,
MusicBrainz, AcoustID, LRCLIB, Apple or Last.fm. Those names are trademarks of their owners and
appear here only to say which services the app works with.

The software comes without warranty of any kind, as the [GPL license text](LICENSE) and the
[legal notice](docs/legal.md) explain.

## Getting help and contributing

- For a question or a problem, start with the [troubleshooting guide](docs/troubleshooting.md) and the
  [questions and answers](docs/faq.md). [Getting help](SUPPORT.md) says what to include in an issue.
- Bug reports and ideas are welcome as [GitHub issues](https://github.com/SalmanRavoof/mynaphone/issues).
- The [contributing guide](CONTRIBUTING.md) explains how to set up a development environment, run
  the tests, and which kinds of changes will not be merged.
- Report a security problem privately, as the [security policy](SECURITY.md) describes.

## License

Mynaphone is free software under the [GNU General Public License, version 3 or later](LICENSE). You
may use, study, share and improve it, and a modified version you distribute must come with its
source under the same terms. The components it builds on have their own compatible licenses, listed
in the [third-party notices](THIRD_PARTY_NOTICES.md). You may reuse the documentation under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

The Mynaphone name, the myna mark and the wordmark are not covered by either license. They belong to
Salman Ravoof, all rights reserved, and may not be copied or reused. A modified version you distribute
needs its own name and logo. See [Name and logo](docs/legal.md#name-and-logo).

## Acknowledgements

Mynaphone stands on other people's open work. Each project below is linked to its home, and the
[third-party notices](THIRD_PARTY_NOTICES.md) give every license.

Song data and lookups:

- [The MusicBrainz database](https://musicbrainz.org), run by the MetaBrainz Foundation, for
  releases, recordings, credits and the [genre list](https://musicbrainz.org/genres).
- [The AcoustID service](https://acoustid.org), for matching fingerprints to MusicBrainz recordings.
- [The Cover Art Archive](https://coverartarchive.org), for album covers by MusicBrainz release.
- [The LRCLIB project](https://lrclib.net), for synced and plain lyrics.
- [Apple's iTunes Search API](https://performance-partners.apple.com/search-api) and
  [the Last.fm API](https://www.last.fm/api), for genres.
- [The ytmusicapi library](https://github.com/sigma67/ytmusicapi), for YouTube Music catalog lookups.

Audio, tags and the window:

- [The FFmpeg project](https://ffmpeg.org), through the [gyan.dev Windows builds](https://www.gyan.dev/ffmpeg/builds/),
  for encoding.
- [The Chromaprint library](https://acoustid.org/chromaprint) and its `fpcalc` tool, for fingerprints.
- [Qt](https://www.qt.io/), through [Qt for Python (PySide6)](https://doc.qt.io/qtforpython-6/), for the
  window and the tray icon.
- [The mutagen library](https://github.com/quodlibet/mutagen), for reading and writing tags.
- [PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch) on [PortAudio](https://portaudio.com/), for
  whole-device capture, and [python-soundfile](https://github.com/bastibe/python-soundfile) on
  [libsndfile](https://libsndfile.github.io/libsndfile/), for writing FLAC.
- [PyWinRT](https://github.com/pywinrt/pywinrt), for the Windows media-session API, and
  [pycaw](https://github.com/AndreMiras/pycaw) with [comtypes](https://github.com/enthought/comtypes),
  for per-app volume and audio sessions.
- [NumPy](https://numpy.org), [psutil](https://github.com/giampaolo/psutil) and
  [websockets](https://github.com/python-websockets/websockets).
- [Spicetify](https://spicetify.app), which hosts the Spotify bridge inside the Spotify app.
