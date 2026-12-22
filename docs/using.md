# Using Mynaphone

Each section below is one task, in numbered steps. For what every page, button and column means,
see [The window and the tray](window.md). If you haven't recorded anything yet,
[Record your first song](first-song.md) is the place to start.

## Record from Spotify

1. On the **Status** page, select **Start**. The state changes to Listening.
2. In Spotify, play a song from its beginning.
3. Let it play to the end without pausing or seeking. The Status page shows the cover, the song and
   a progress line while it records, and the myna's eye in the tray icon turns red.
4. When the next song starts, the previous one is judged. It appears on the **Activity** page as
   Kept or Discarded, with the reason when discarded.
5. About a minute later the song shows as Filed, with its library path, and on the **Library** page
   with any metadata still missing.

Identification needs the AcoustID key from the Set up page. Without it the song is filed with the
tags Spotify reported.

A song that is already in the library is skipped, so replaying favorites is safe. Anything longer
than 15 minutes is skipped too, which keeps podcasts out.

The same song often sits on an album and on a single, under two Spotify ids. If both get recorded,
the second is recognized when it's identified, shows as Duplicate, and goes to the discard folder
instead of the library, unless it's at a higher tier. Its Spotify id is remembered from then on, so
that version is skipped like any song in the library.

## Record YouTube Music in a browser

This needs the browser extension from [step 9 of the install guide](install.md#step-9-optional-load-the-browser-extension-for-youtube).

1. In **Settings**, make sure **Also record YouTube and YouTube Music playing in a browser** is
   ticked, and select **Save settings**.
2. On the **Status** page, select **Stop** and then **Start**. A change of sources takes effect the
   next time the recorder starts.
3. In a browser with the extension loaded, open music.youtube.com and play a track from the beginning.

Ordinary YouTube videos are ignored; only tracks YouTube itself marks as music are recorded. A change
of playback speed, a seek or a pause discards the take, the same as for Spotify.

## Record a Spotify playlist or album

Mynaphone can play a playlist or album in Spotify for you and record the songs your library doesn't
have. It needs the [Spotify bridge](install.md) connected.

1. On the **Status** page, press **Record a playlist**.
2. Pick one of your playlists, or **Liked Songs**, or paste a link to any Spotify playlist or album.
   The dialog says how many of its songs are in your library, how many are left to record, and how
   many Spotify can't play where you are.
3. Press **Record the missing songs**. Spotify starts the playlist at the first song you don't have,
   in order, with shuffle and repeat off.
4. Leave the PC alone. The **Status** page shows how many songs are saved and how many are left.

When a song you already have comes up, Mynaphone jumps to the next one you're missing, so it plays as
little as it can of what you have. That includes a song you have from another release, such as its
single, which Mynaphone knows by its ISRC. A song that doesn't record all the way through gets one
more try at the end, and if it fails again it's on the list of songs to play again. At the end Spotify
pauses, even when its autoplay has started another song, and the playlist's own shuffle setting comes
back. Pick something else in Spotify, press **Stop the playlist**, or stop the recorder, and it stops.

**Save the playlist file** writes the playlist to your library without recording anything. The
[playlist files](how-it-works.md#playlist-files) section explains where they go and how they stay
pointed at the right songs.

The warning below about sleep applies here too.

## Finish an album

Mynaphone counts how many of each album's songs you have, and keeps a Wanted list of the albums you're
nearest to finishing. Recording the missing songs needs the [Spotify bridge](install.md) connected.

1. On the **Status** page, press the button beside **Record a playlist**, such as **47 wanted albums**.
2. Pick an album. The ones with the fewest songs left to record are at the top. On the right, Mynaphone
   reads the album's songs from Spotify and marks each one as in your library, missing, or one Spotify
   can't play where you are.
3. Press **Record the missing songs**. Spotify plays the album from the first song you don't have and
   jumps past the ones you have, the same way **Record a playlist** does.

An album goes on the Wanted list once you have 3 of its songs. To add one with fewer, open it in the
**Albums** view of the **Library** page and press **Want this album**.

**Take it off the Wanted list** keeps an album off the list until you add it again. You can change how
many songs that takes in Settings, under **Wanted list**. The [album counts](how-it-works.md#counting-an-albums-songs)
section explains how Mynaphone tells which songs of an album you have.

## Record a playlist unattended with harvest mode

Harvest mode tells Spotify to skip any song that is already archived, so a long playlist captures
only what is new. Recording a playlist from the **Status** page does that for one playlist; harvest
mode works with whatever you start in Spotify yourself.

1. On the **Status** page, tick **Skip songs already in the library, so an unattended playlist
   records only new ones**. The same switch is in the tray menu and in Settings.
2. Start a playlist or album in Spotify and leave the PC alone.
3. Come back later and check the **Activity** page.

You can turn the Windows master volume down or mute the speakers while it runs, because per-app
capture ignores both. Leave Spotify's own volume slider and its slider in the Windows Volume Mixer at
100 %, since those are applied before the audio reaches the recorder. A take started with either
below 100 % is rejected, and the reason says so.

> [!WARNING]
> Keep the PC awake while harvesting. If Windows goes to sleep, playback stops and the song in
> progress is discarded. In **Settings** > **System** > **Power & sleep**, set **Sleep** to Never
> while plugged in.

The skipping stops at 30 songs a minute, so a playlist that is entirely archived doesn't loop
forever. Turn the switch off when you're listening yourself, otherwise songs you already own jump away.

## Pause the recorder without stopping it

1. Select **Pause** on the Status page, or **Pause recording** in the tray menu. The recorder keeps
   listening and the bridges stay connected, but no new take starts.
2. Select **Resume** to continue.

Pausing the recorder doesn't affect a song already in progress. Spotify's own pause button does,
and discards the take.

## Keep it in the tray

Closing the window hides it, and recording continues. Click the tray icon to bring it back. If you
don't see the icon by the clock, it's under the **^** arrow; drag it next to the clock to keep it in
view.

- To stop completely, right-click the tray icon and select **Quit**.
- To launch with Windows, tick **Start with Windows** in Settings. It opens hidden in the tray unless
  you untick **When Windows starts it, open in the tray**.
- Opening Mynaphone yourself, from a shortcut or PowerShell, always shows the window.

Only one copy runs at a time, so starting Mynaphone again while it's in the tray brings its window
back. Started while it's still quitting, it opens once that copy has closed.

## Find out why a take was discarded

1. Open the **Activity** page.
2. Find the song. The **Detail** column names the first cause, and "and 2 more" means other checks
   failed as a result. Rest the mouse on the detail to see the full list.
3. Look the reason up in [every discard reason](troubleshooting.md#every-discard-reason), which says
   what each one means and what to do.

The rejected recording stays in the discard folder for 3 days, adjustable in Settings, with a `.json`
file next to it holding the full measurements.

Most discards mean the song wasn't played cleanly end to end. Play it again from the start.

## Fix a song's details by hand

1. Open the **Library** page. Tick **Needs attention** to list only songs with something missing, or
   type part of a song's title, artist, or album in the search box to find it.
2. Select a song. The right side shows its cover, its file path, what is missing and every field.
3. Edit any field. Lists such as composers or genres take several names separated by semicolons.
4. To add lyrics, paste them into the **Lyrics** box. Lines that start with timestamps like
   `[01:23.45]` count as synced.
5. To replace the cover, select **Cover image** and choose a picture file.
6. To choose the folder layout yourself, change **Filed as** to Soundtrack, Album, Single or Compilation.
7. If the song has no vocals, set **Instrumental** to **Yes, no vocals**. Lyrics and lyricist then
   stop showing as missing, and the app stops looking for them. Choose **No, it has vocals** when the
   app guessed wrong from a title or album that says "Instrumental".
8. Select **Save**. The file is re-tagged, and moved if its folder name changed.

![The bottom of the Library editor, with Filed as, Instrumental, the Lyrics box and the Save button](images/library-editor.png)

Fields you edit get a blue border, and automatic lookups never overwrite them.

### Songs in the Unsorted folder

A song lands in `Unsorted` when the app couldn't tell who performs it. That happens with a YouTube
upload that has no credits in its description and no match in any database.

1. On the **Library** page, tick **Needs attention** and select the song.
2. Type the artist and album, and choose **Filed as**.
3. Select **Save**. The app moves the file to its proper folder.

## Look a song up again

1. On the **Library** page, select the song.
2. Select **Look up again**.

Mynaphone fingerprints the file once more, matches it against what Spotify showed when it was recorded,
queries AcoustID, MusicBrainz and the lyrics sources, keeps your manual edits, and reports what is still
missing. A song tagged as the wrong version, artist or song gets the right match this way.

It also does this on its own: lyrics every half hour, and a full lookup for incomplete songs once a
week. To look up the whole library at once, run the [`refresh` command](command-line.md#refresh).

## Copy your library to a USB stick

1. Plug in the stick. For a car it should be formatted FAT32, which most sticks are.
2. On the **Library** page, select **Copy to USB**. The stick shows up in the list by its name, and
   Mynaphone compares it with your library right away. To copy to a phone or another folder, select
   **Choose a folder...**.
3. Tick **Copy lyrics too, for phone apps that show them** only for a phone, since cars skip lyrics
   files.
4. Tick **Take songs off the stick when they leave your library** to keep the stick in step with your
   library. It only looks in Mynaphone's own folders on the stick, such as Artists and Soundtracks, so
   your other files stay. The dialog remembers both boxes for next time.
5. Read what copying will do to the stick, then select the **Copy** button.
6. When it says the stick is up to date, select **Eject** and take the stick out.

![The Copy to USB dialog](images/export-dialog.png)

Each copy after the first only writes the new and changed songs, so it's quick. Your playlists go
on the stick twice, as M3U8 files for phones and as `.m3u` files for car players such as Mazda Connect.

## Change where files go

1. In **Settings** > **Folders**, set the **Inbox** for temporary working files and the **Library**
   for the collection.
2. Select **Save settings**.

Existing library files stay where they are, and new songs go to the new folder. To move the whole
collection, quit Mynaphone, move the folder in File Explorer, then point **Library** at its new place.

## Choose the quality and format

In **Settings** > **Capture**:

- **Bit depth**: keep 16-bit for Spotify Free, Premium and YouTube. Choose 24-bit only for Spotify's
  lossless tier.
- **Library format**: AAC 256 kbps, the default, plays in cars and on phones at about 9 MB a song.
  AAC 320 and 192, MP3 320 and 256, and Opus 160 and 128 are also offered. Opus is the smallest, but
  most cars can't play it. FLAC is lossless and about 3 times larger. Songs captured at the lossless
  tier always stay FLAC.

The space estimate under the Library folder updates as you choose. Capture settings take effect the
next time you select **Start**, and the format applies to new songs.

## Run without the window

For a console recorder, for example on a PC without a monitor:

```powershell
.\.venv\Scripts\python -m mynaphone run
```

Press <kbd>Ctrl</kbd>+<kbd>C</kbd> to stop it. The [command line reference](command-line.md) lists
this and every other command.
