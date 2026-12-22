# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

from mynaphone import export
from mynaphone.bridge import Bridge, SpotifyState
from mynaphone.capture import _RingCapture, process_table, root_pid
from mynaphone.sessions import ForeignAudioMonitor, ForeignReport, ForeignSound


def test_spotify_tier_mapping():
    assert SpotifyState(quality={"bitrateLevel": 3}).tier == "high"
    assert SpotifyState(quality={"bitrateLevel": 4}).tier == "very_high"
    assert SpotifyState(quality={"bitrateLevel": 5, "losslessStatus": 2}).tier == "hifi"
    assert SpotifyState(quality={"bitrate_level": "very_high"}).tier == "very_high"
    assert SpotifyState(quality=None).tier == "unknown"


class _Loop:
    def call_soon_threadsafe(self, fn, *a):
        fn(*a)


def test_bridge_converts_spotify_lyrics_to_lrc():
    q = asyncio.Queue()
    b = Bridge(_Loop(), q, 0)
    b._store_lyrics({"uri": "spotify:track:1", "lyrics": {"synced": True, "language": "ta", "lines": [
        {"t": 1230, "w": "first"}, {"t": 61500, "w": "second"}]}})
    got = b.lyrics["spotify:track:1"]
    assert got["synced"] and got["language"] == "ta"
    assert got["lrc"] == "[00:01.23]first\n[01:01.50]second"
    assert not q.empty()
    b._store_lyrics({"uri": "spotify:track:2", "lyrics": {"synced": False, "lines": [{"t": None, "w": "plain"}]}})
    assert b.lyrics["spotify:track:2"]["lrc"] == "plain"


def test_takes_know_where_they_overlap():
    """The recorder places the end of one song in the next one's take by counting frames from the capture's start."""
    cap = _RingCapture(preroll_seconds=60.0)
    cap.rate = 48000
    chunk = np.full((480, 2), 0.1, np.float32)
    for _ in range(3):
        cap._push(chunk)
    assert cap.begin_take(0.0).first_frame == 0                          # it reaches into the ring buffer
    assert cap.begin_take(time.monotonic() + 60).first_frame == 3 * 480        # nothing in the ring is late enough
    cap._note_restart()                 # audio went missing, so nothing lines up with what came before
    assert cap.begin_take(0.0).first_frame >= 3600 * 48000


def test_ring_capture_reaches_back_in_time(monkeypatch):
    import mynaphone.capture as cap
    now = [100.0]
    monkeypatch.setattr(cap.time, "monotonic", lambda: now[0])
    r = _RingCapture(preroll_seconds=3.0)
    r.rate, r.channels = 10, 2          # 10 Hz for easy arithmetic
    for i in range(50):                 # 5 s of 0.1 s chunks
        now[0] += 0.1
        r._push(np.full((1, 2), float(i), np.float32))
    assert 2.9 <= r.ring_seconds <= 3.1  # trimmed to the pre-roll
    take = r.begin_take(now[0] - 1.0)   # reach back 1 s
    assert 9 <= len(take.chunks) <= 11
    now[0] += 0.1
    r._push(np.full((1, 2), 99.0, np.float32), glitch=True)
    assert take.overflows == 1
    done = r.end_take()
    assert done is take and done.t_end == now[0] and not r.recording
    assert done.audio()[-1, 0] == 99.0


def test_root_pid_picks_the_top_process(monkeypatch):
    import mynaphone.capture as cap
    monkeypatch.setattr(cap, "process_table", lambda: [
        (4, 0, "System"), (900, 600, "explorer.exe"),
        (2236, 900, "chrome.exe"), (2232, 2236, "chrome.exe"), (5120, 2236, "chrome.exe"),
        (27520, 900, "Spotify.exe"), (27600, 27520, "Spotify.exe")])
    assert cap.root_pid("chrome.exe") == 2236       # the browser, not its lower-numbered child
    assert cap.root_pid("spotify.exe") == 27520
    assert cap.root_pid("msedge.exe") is None


def test_root_pid_ignores_lone_short_lived_processes():
    """Chrome starts lone chrome.exe processes with lower pids for a few seconds; they mustn't take over."""
    from mynaphone.capture import root_pid
    table = [(900, 600, "explorer.exe"), (2236, 17416, "chrome.exe"), (2240, 2236, "chrome.exe"),
             (5120, 2236, "chrome.exe"), (344, 4400, "chrome.exe")]
    assert root_pid("chrome.exe", table=table) == 2236              # the root with children
    assert root_pid("chrome.exe", current=2236, table=table) == 2236
    assert root_pid("chrome.exe", current=344, table=table[:4]) == 2236   # the lone one has gone


def test_process_table_lists_this_process():
    import psutil
    table = {pid: (ppid, name) for pid, ppid, name in process_table()}
    assert table[os.getpid()] == (os.getppid(), psutil.Process().name())


def test_source_app_lookups_are_quick_when_captures_start_together():
    """Each source app's capture looks up its process as the recorder starts. Through psutil.process_iter
    those lookups held the GIL for 10-20 s and the window stopped responding."""
    threads = [threading.Thread(target=root_pid, args=(name,)) for name in ("Spotify.exe", "chrome.exe", "x.exe")]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert time.perf_counter() - t0 < 2.0


def test_foreign_monitor_source_matching_and_report():
    m = ForeignAudioMonitor(["Spotify.exe"])
    assert m._is_source("spotify.exe") and m._is_source("mynaphone-capture.exe") and not m._is_source("chrome.exe")
    rep = ForeignReport([
        ForeignSound(1.0, "a.exe", -30.0), ForeignSound(2.0, "b.exe", -10.0), ForeignSound(3.0, "a.exe", -50.0)])
    assert rep.apps == ["a.exe", "b.exe"] and rep.max_db == -10.0


def test_another_apps_sound_is_logged_once_a_stretch(caplog):
    """Slay the Spire 2 wrote 1,144 log lines in 3.5 hours on October 31, 2026, one every 5 seconds."""
    m = ForeignAudioMonitor(["Spotify.exe"])
    with caplog.at_level(logging.DEBUG, logger="mynaphone.sessions"):
        for t in range(600):                                      # a game playing for 10 minutes
            m._heard("SlayTheSpire2.exe", -40.0, 1000.0 + t)
        m._heard("SlayTheSpire2.exe", -40.0, 1000.0 + 599 + 61)   # back after a quiet minute
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    debug = [r for r in caplog.records if r.levelno == logging.DEBUG]
    assert info == ["other app making sound: SlayTheSpire2.exe (-40 dBFS)"] * 2
    assert len(debug) == 99                                       # every 6 s or so, with -v
    assert len(m.events_since(0).events) == 601                   # whole-device takes still see every sound


def test_export_plan_and_mirror(tmp_path):
    lib = tmp_path / "lib"
    (lib / "Artists" / "X" / "Singles").mkdir(parents=True)
    song = lib / "Artists" / "X" / "Singles" / "S.m4a"
    song.write_bytes(b"audio")
    (lib / "Artists" / "X" / "Singles" / "S.lrc").write_text("[00:01.00]x")
    dest = tmp_path / "usb"
    p = export.plan(lib, dest, include_lyrics=False)
    assert len(p.copy) == 1 and p.skip == 0
    export.run(p)
    assert (dest / "Artists" / "X" / "Singles" / "S.m4a").read_bytes() == b"audio"
    assert not (dest / "Artists" / "X" / "Singles" / "S.lrc").exists()
    p2 = export.plan(lib, dest)
    assert p2.copy == [] and p2.skip == 1
    stale = dest / "Artists" / "Old" / "gone.m4a"
    stale.parent.mkdir(parents=True)
    stale.write_bytes(b"old")
    p3 = export.plan(lib, dest, mirror=True)
    assert p3.remove == [stale]
    export.run(p3)
    assert not stale.exists() and not stale.parent.exists()
    p4 = export.plan(lib, dest, include_lyrics=True)
    assert [d.name for _, d in p4.copy] == ["S.lrc"]


def test_export_copies_the_playlist_files(tmp_path):
    lib = tmp_path / "lib"
    (lib / "Playlists").mkdir(parents=True)
    (lib / "Playlists" / "Road trip.m3u8").write_text("#EXTM3U\n../Artists/X/Singles/S.m4a\n", encoding="utf-8")
    dest = tmp_path / "usb"
    p = export.plan(lib, dest)
    assert [d.relative_to(dest).as_posix() for _, d in p.copy] == ["Playlists/Road trip.m3u8"]
    export.run(p)
    old = dest / "Playlists" / "Old name.m3u8"
    old.write_text("#EXTM3U\n", encoding="utf-8")
    assert export.plan(lib, dest, mirror=True).remove == [old]


def test_car_playlists_give_each_path_from_the_drives_root():
    text = "#EXTM3U\n#EXTINF:120,X - S\n../Soundtracks/Leo (2023)/Ratata.m4a\n# not in your library yet: Y - T\n"
    car = export.car_playlist(text, Path("F:/Playlists/Road trip.m3u"))
    assert car == ("#EXTM3U\r\n#EXTINF:120,X - S\r\n\\Soundtracks\\Leo (2023)\\Ratata.m4a\r\n"
                   "# not in your library yet: Y - T\r\n").encode("utf-8")
    # a folder on the drive keeps its own place in each path, and the text stays UTF-8
    car = export.car_playlist("../Artists/Björk/Post (1995)/01 Army of Me.m4a", Path("E:/Music/Playlists/x.m3u"))
    assert car == "\\Music\\Artists\\Björk\\Post (1995)\\01 Army of Me.m4a\r\n".encode("utf-8")


def test_export_writes_a_car_playlist_beside_each_one(tmp_path):
    lib = tmp_path / "lib"
    (lib / "Playlists").mkdir(parents=True)
    (lib / "Playlists" / "Road trip.m3u8").write_text("#EXTM3U\n../Artists/X/Singles/S.m4a\n", encoding="utf-8")
    dest = tmp_path / "usb"
    p = export.plan(lib, dest)
    assert p.playlists == 1 and [d.name for _, d in p.write] == ["Road trip.m3u"]
    export.run(p)
    assert (dest / "Playlists" / "Road trip.m3u").read_bytes().endswith(b"\\Artists\\X\\Singles\\S.m4a\r\n")
    again = export.plan(lib, dest)
    assert again.write == [] and again.copy == [] and again.skip == 2


def test_export_counts_new_changed_moved_and_gone_songs(tmp_path):
    lib, dest = tmp_path / "lib", tmp_path / "usb"
    for rel in ("Soundtracks/Film (2005)/01 A.m4a", "Artists/X/Singles/B.m4a", "Artists/X/Singles/C.m4a"):
        (lib / rel).parent.mkdir(parents=True, exist_ok=True)
        (lib / rel).write_bytes(b"x" * 100)
    export.run(export.plan(lib, dest))
    (lib / "Artists" / "X" / "Singles" / "C.m4a").write_bytes(b"y" * 120)         # re-tagged
    moved = lib / "Soundtracks" / "Film (2008)" / "01 A.m4a"                     # its film's folder changed
    moved.parent.mkdir(parents=True)
    (lib / "Soundtracks" / "Film (2005)" / "01 A.m4a").rename(moved)
    gone = dest / "Artists" / "Z" / "Singles" / "Gone.m4a"                        # left the library
    gone.parent.mkdir(parents=True)
    gone.write_bytes(b"z" * 50)
    gone.with_suffix(".lrc").write_text("[00:01.00]z", encoding="utf-8")
    (dest / "Artists" / "X" / "Singles" / "B.lrc").write_text("[00:01.00]b", encoding="utf-8")
    p = export.plan(lib, dest)
    assert (p.songs, p.new_songs, p.changed_songs, p.moved_songs, p.gone_songs) == (3, 1, 1, 1, 1)
    assert p.remove == []                                   # counted, and left alone without the box ticked
    p = export.plan(lib, dest, mirror=True)
    names = sorted(f.relative_to(dest).as_posix() for f in p.remove)
    # B's lyrics stay with B, though lyrics aren't being copied
    assert names == ["Artists/Z/Singles/Gone.lrc", "Artists/Z/Singles/Gone.m4a", "Soundtracks/Film (2005)/01 A.m4a"]
    assert p.bytes_needed == 0                              # the removals give back more than the copies take
    export.run(p)
    assert not gone.parent.exists() and (dest / "Soundtracks" / "Film (2008)" / "01 A.m4a").exists()


def test_removing_songs_stays_in_mynaphones_folders(tmp_path):
    lib, dest = tmp_path / "lib", tmp_path / "usb"
    (lib / "Artists" / "X").mkdir(parents=True)
    (lib / "Artists" / "X" / "S.m4a").write_bytes(b"audio")
    theirs = [dest / "My music" / "own.mp3", dest / "sticker.pdf", dest / "loose.m4a"]
    for f in theirs:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"theirs")
    leftover = dest / "Artists" / "X" / "S.m4a.part"         # from a copy that stopped halfway
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"half")
    p = export.plan(lib, dest, mirror=True)
    assert p.remove == [leftover]
    export.run(p)
    assert all(f.exists() for f in theirs)


def test_drive_names_read_the_way_explorer_shows_them():
    assert export.drive_name("F:\\", "SAL1") == "SAL1 (F:)"
    assert export.drive_name("F:\\") == "the drive F:"
    assert export.drive_name("D:\\Phone\\Music") == "Music"


def test_ended_take_collects_its_tail_alongside_the_next(monkeypatch):
    """Spotify's sound trails its clock, so the last song is still playing when the next is named."""
    import mynaphone.capture as capture
    now = [100.0]       # a fake clock: before Python 3.13, Windows' monotonic clock ticks every 15.6 ms
    monkeypatch.setattr(capture.time, "monotonic", lambda: now[0])
    cap = _RingCapture(3.0)
    cap.rate = 10

    def chunk(v):
        now[0] += 1.0
        return np.full((10, 2), v, dtype=np.float32)

    cap.begin_take(now[0])
    cap._push(chunk(1))
    old = cap.end_take(tail_seconds=2.5)
    new = cap.begin_take(now[0] + 0.5)
    cap._push(chunk(2))
    assert [c[0, 0] for c in old.chunks] == [1, 2] and [c[0, 0] for c in new.chunks] == [2]
    now[0] += 1.0                                          # the tail is over
    cap._push(chunk(3))
    assert [c[0, 0] for c in old.chunks] == [1, 2] and [c[0, 0] for c in new.chunks] == [2, 3]
    assert cap.end_take().tail_until is None
