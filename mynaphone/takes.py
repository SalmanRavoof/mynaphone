# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""Finalizing a take: trimming, verdict, FLAC writing and provisional tagging."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple

import numpy as np
import soundfile as sf
from mutagen.flac import FLAC, Picture

log = logging.getLogger("mynaphone.takes")

SILENCE = 10 ** (-60 / 20)       # -60 dBFS: anything below is treated as silence for trimming
AUDIBLE = 10 ** (-45 / 20)       # -45 dBFS: clearly audible, so the song has begun
HOLE = 10 ** (-80 / 20)          # -80 dBFS: what a player sends while it waits or is paused
HOLE_MS = 300                    # a stretch this long inside the music spoils the take
LEAD_GAP_MS = 200                # a stretch this long below HOLE in the lead window is the gap between songs
NEXT_GAP_MS = 50                 # silence at least this long comes before the next song's first sound
LEAD_SEARCH_S = 1.5              # how far past the last song's end the first sound is looked for


@dataclass
class TakeMeta:
    """What the recorder knows about the song a take records. It begins with the media session's reading and gets
    what the Spotify bridge or the browser extension adds. `sidecar` writes it, all but `cover`, into the `.json`
    file next to the take for the post-processor to read."""
    app: str
    artist: str = ""
    title: str = ""
    album: str = ""
    album_artist: str = ""
    track_number: int = 0
    disc_number: int = 0
    expected_ms: int = 0
    source_uri: str = ""
    album_uri: str = ""
    artist_uris: list[str] = field(default_factory=list)
    quality_tier: str = "unknown"
    quality_raw: dict | None = None
    cover: bytes | None = None
    cover_url: str = ""
    started_at: str = ""
    ended_at: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class Verdict:
    """The verdict `judge` gives a take, with the `reasons` the recorder discards it for, such as "paused" or "seek".
    `keep` is True when there are none. `captured_ms` is the length of the trimmed recording and `wall_ms` how long
    the take ran by the clock. `trimmed_lead_ms` is how many milliseconds `trim` cut from its start."""
    keep: bool
    reasons: list[str]
    captured_ms: int
    wall_ms: int
    trimmed_lead_ms: int = 0


class Trimmed(NamedTuple):
    """A take cut to its song. The song's own first sample, silent or not, lies from `earliest` to `latest`, both in
    samples of the untrimmed take. Players run songs together, so the next song starts one song length later, and
    the recorder hands that on as the next take's `bounds`."""
    audio: np.ndarray
    lead_ms: int
    earliest: int
    latest: int


def trim(audio: np.ndarray, rate: int, expected_ms: int, lead_window_s: float,
         bounds: tuple[int, int] | None = None) -> Trimmed:
    """Cut a take to its song: from its start, looked for within `lead_window_s`, for the published length.

    A song can open with silence of its own, so its first sound isn't always its start. Counting the length from
    the first sound took in that much of the next song, up to 1.5 s, and the 0.3 s once added to be safe took in
    more: on December 22, 2026, 268 of 997 songs ended with the next one's sound. So when a silence near the end
    gives way to sound, that's the next song, and the cut slides back to end there.

    `bounds` is where the song before this one ended in this take, the earliest and the latest sample it can be.
    It tells the two apart when no silence does, as on Hamilton, where songs opened with up to 2 s of the last one
    and lost as much of their own end.
    """
    if len(audio) == 0:
        return Trimmed(audio, 0, 0, 0)
    mono = np.max(np.abs(audio), axis=1)
    window = min(len(mono), int(lead_window_s * rate))
    # The window can open on the previous song's quiet tail (about -50 dBFS, Toxicity), which isn't
    # silence by the -60 dB rule. The player's gap between songs is digital silence, so the song
    # starts after the last such gap in the window.
    gap = _lead_gap_end(mono, rate, window)
    if bounds is not None and not (0 <= bounds[1] < len(mono) and (not gap or bounds[0] <= gap)):
        bounds = None                       # an ad or a pause came between them, so that end says nothing
    begin = gap
    if bounds is not None:
        begin = max(gap, bounds[0], 0)
        window = min(len(mono), max(window, begin + int(LEAD_SEARCH_S * rate)))
    sound = mono[begin:window] > SILENCE
    first = begin + int(np.argmax(sound)) if sound.any() else window
    before = np.flatnonzero(mono[:first] > SILENCE)
    earliest = int(before[-1]) + 1 if len(before) else 0
    latest = first
    if bounds is not None:
        earliest = max(earliest, bounds[0], 0)
        latest = max(earliest, min(first, bounds[1]))
    start = latest
    if expected_ms > 0:
        length = int(expected_ms / 1000.0 * rate)
        following = _next_song(mono, rate, earliest + length, latest + length)
        if following is not None:
            silent_from, start = following[0] - length, following[1] - length
            earliest, latest = min(max(earliest, silent_from), start), start
        audio = audio[start:start + length]
    else:
        audio = audio[start:]
    return Trimmed(audio, int(start * 1000 / rate), earliest, latest)


def _next_song(mono: np.ndarray, rate: int, lo: int, hi: int) -> tuple[int, int] | None:
    """Where the longest silence of NEXT_GAP_MS or more that gives way to sound from sample `lo` to `hi` begins and
    ends. None when there's no such silence: the song ends silent, or runs straight into the next."""
    blk = max(1, rate // 200)                          # 5 ms blocks
    base = max(0, lo - 3 * rate)                       # the silence can begin well before the song's end
    n = (min(len(mono), hi + blk) - base) // blk
    if hi <= lo or n <= 0:
        return None
    quiet = mono[base: base + n * blk].reshape(n, blk).max(axis=1) <= SILENCE
    edges = np.diff(np.concatenate(([0], quiet.astype(np.int8), [0])))
    best = None
    for a, b in zip(np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)):
        begins, ends = base + int(a) * blk, base + int(b) * blk
        if b == n or (b - a) * blk * 1000 < NEXT_GAP_MS * rate or not lo <= ends <= hi:
            continue
        if best is None or ends - begins > best[1] - best[0]:
            best = begins, ends
    return best


def _lead_gap_end(mono: np.ndarray, rate: int, window: int) -> int:
    """Where the last stretch of LEAD_GAP_MS or more below HOLE ends in the first window samples; 0 if none."""
    blk = max(1, rate // 100)                          # 10 ms blocks
    n = window // blk
    if n == 0:
        return 0
    quiet = mono[: n * blk].reshape(n, blk).max(axis=1) < HOLE
    edges = np.diff(np.concatenate(([0], quiet.astype(np.int8), [0])))
    starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
    gaps = ends[(ends - starts) * blk * 1000 >= LEAD_GAP_MS * rate]
    return int(gaps[-1]) * blk if len(gaps) else 0


def longest_hole_ms(audio: np.ndarray, rate: int, tail_s: float = 10.0) -> int:
    """The longest stretch of near-digital silence between the song's first clearly audible moment and its
    last tail_s seconds, which are left out because songs end quietly.

    A player that pauses mid-song leaves a hole like this in the capture. One that stalls while it loads
    usually sends nothing at all, so the song comes out whole and only runs late.
    """
    blk = max(1, rate // 100)                          # 10 ms blocks
    n = len(audio) // blk
    if n == 0:
        return 0
    peaks = np.max(np.abs(audio[: n * blk]), axis=1).reshape(n, blk).max(axis=1)
    loud = np.flatnonzero(peaks > AUDIBLE)
    if len(loud) == 0:
        return 0
    quiet = peaks[loud[0]: max(int(loud[0]), n - int(tail_s * rate / blk))] < HOLE
    if not quiet.any():
        return 0
    edges = np.diff(np.concatenate(([0], quiet.astype(np.int8), [0])))
    longest = int((np.flatnonzero(edges == -1) - np.flatnonzero(edges == 1)).max())
    return longest * blk * 1000 // rate


def is_silent(audio: np.ndarray) -> bool:
    """Nothing in the recording rises above HOLE: no sound reached the capture at all."""
    return len(audio) == 0 or float(np.max(np.abs(audio))) <= HOLE


def judge(meta: TakeMeta, captured_s: float, wall_s: float, flags: dict, cfg) -> Verdict:
    """Decide whether to keep a take, from its `flags` and how `captured_s` and `wall_s` compare with the song's
    length. The `[rules]` settings set the limits, and each `discard_on_` setting decides whether its flag counts."""
    reasons: list[str] = []
    tol = cfg.rules.duration_tolerance_seconds
    # The no-sound warning stood through the take (silence.py), so that's the cause, named first. Its last cause,
    # only silence arriving, is also what a song that opens quietly looks like, so it counts once the whole
    # recording turns out silent. A mixer or player volume the start-up check already named isn't said twice.
    cause = flags.get("no_sound")
    if cause and (cause != "silent_audio" or flags.get("silent")) and not (
            (cause == "muted" and flags.get("mixer_volume") is not None)
            or (cause == "app_volume" and flags.get("app_volume") is not None)):
        reasons.append(f"no_sound:{cause}")
    exp_s = meta.expected_ms / 1000.0
    # A stall only spoils the file when it left a hole in the music (see longest_hole_ms). Without the
    # audio to look at, assume it did.
    hole = flags.get("hole_ms")
    spoiled = hole is None or hole >= HOLE_MS
    if meta.expected_ms <= 0:
        reasons.append("no_duration")
    elif exp_s < cfg.rules.min_duration_seconds:
        reasons.append("too_short")
    if flags.get("start_position_ms", 0) > 1500:
        reasons.append(f"started_mid_track:{flags['start_position_ms']}ms")
    if flags.get("paused") and cfg.rules.discard_on_pause:
        reasons.append("paused")
    if flags.get("seek") and cfg.rules.discard_on_seek:
        reasons.append("seek")
    if flags.get("buffering"):
        if spoiled:
            reasons.append("buffering")
        else:
            log.info("%s stalled, but the audio has no hole in it; keeping the take", meta.title)
    if flags.get("overflows", 0):
        reasons.append(f"capture_overflow:{flags['overflows']}")
    if flags.get("device_changes", 0):
        reasons.append("device_changed")
    if flags.get("ended_early"):
        reasons.append(flags["ended_early"])
    if flags.get("mixer_volume") is not None:
        reasons.append(f"mixer_volume:{flags['mixer_volume']}")
    if flags.get("app_volume") is not None:
        reasons.append(f"app_volume:{flags['app_volume']}")
    fa = flags.get("foreign_audio")
    if fa and cfg.rules.discard_on_foreign_audio and not fa.get("isolated"):
        reasons.append("foreign_audio:" + ",".join(fa.get("apps", [])))
    if meta.expected_ms > 0:
        if abs(captured_s - exp_s) > tol:
            reasons.append(f"length_mismatch:{captured_s:.1f}s_vs_{exp_s:.1f}s")
        if wall_s - exp_s > tol + 1.0 and spoiled:
            reasons.append(f"stalled:{wall_s - exp_s:.1f}s_extra")
        if exp_s - wall_s > tol:
            reasons.append(f"cut_short:{exp_s - wall_s:.1f}s_missing")
    return Verdict(keep=not reasons, reasons=reasons, captured_ms=int(captured_s * 1000), wall_ms=int(wall_s * 1000))


_bad = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(s: str, limit: int = 80) -> str:
    """`s` as part of a take's file name, with "_" for each character Windows forbids. It's at most `limit`
    characters long, or "untitled" when nothing remains."""
    s = _bad.sub("_", s).strip(" .")
    return (s or "untitled")[:limit]


FLAC_BLOCK_SECONDS = 10    # written a block at a time: the whole song at once took 1.3 GB for 7 minutes


def write_flac(path: Path, audio: np.ndarray, rate: int, bit_depth: int) -> None:
    """Write the take as FLAC. A 16-bit file gets TPDF dither before the float samples are truncated. Both go a
    block at a time in 32-bit floats: done on the whole song in 64-bit floats, a 7-minute take needed about 1.3 GB,
    and on October 30 this PC, with 68 of its 69 GB of memory committed, couldn't find 84 MB for a short one."""
    subtype = "PCM_24" if bit_depth == 24 else "PCM_16"
    channels = audio.shape[1] if audio.ndim > 1 else 1
    rng = np.random.default_rng()
    block = max(1, int(rate * FLAC_BLOCK_SECONDS))
    with sf.SoundFile(str(path), "w", samplerate=rate, channels=channels, subtype=subtype, format="FLAC") as f:
        for i in range(0, len(audio), block):
            part = np.asarray(audio[i:i + block], dtype=np.float32)
            if bit_depth == 16:
                part = part + ((rng.random(part.shape, dtype=np.float32) + rng.random(part.shape, dtype=np.float32)
                                - 1.0) / 32768.0)
            f.write(np.clip(part, -1.0, 1.0))


def tag_flac(path: Path, meta: TakeMeta, verdict: Verdict, rate: int, bit_depth: int) -> None:
    """Write provisional tags from `meta` into the take's FLAC file `path`, and the cover if `meta` has one. Its
    `MYNAPHONE_` tags say how and when Mynaphone recorded the take."""
    f = FLAC(str(path))
    f.delete()
    f["TITLE"] = meta.title
    if meta.artist:
        f["ARTIST"] = meta.artist
    if meta.album:
        f["ALBUM"] = meta.album
    if meta.album_artist:
        f["ALBUMARTIST"] = meta.album_artist
    if meta.track_number:
        f["TRACKNUMBER"] = str(meta.track_number)
    if meta.disc_number:
        f["DISCNUMBER"] = str(meta.disc_number)
    f["MYNAPHONE_SOURCE_APP"] = meta.app
    if meta.source_uri:
        f["MYNAPHONE_SOURCE_URI"] = meta.source_uri
    f["MYNAPHONE_QUALITY_TIER"] = meta.quality_tier
    f["MYNAPHONE_CAPTURED_AT"] = meta.started_at
    f["MYNAPHONE_CAPTURE_FORMAT"] = f"{rate}Hz/{bit_depth}bit float-loopback"
    f["MYNAPHONE_STAGE"] = "inbox"
    f["COMMENT"] = "Captured by mynaphone; metadata provisional until post-processing."
    if meta.cover:
        pic = Picture()
        pic.type = 3
        pic.mime = "image/jpeg" if meta.cover[:3] == b"\xff\xd8\xff" else "image/png"
        pic.data = meta.cover
        f.clear_pictures()
        f.add_picture(pic)
    f.save()


def sidecar(path: Path, meta: TakeMeta, verdict: Verdict, flags: dict, rate: int, bit_depth: int) -> None:
    """Save the take's `meta` without its cover, with `verdict`, `flags`, `rate` and `bit_depth`, in a `.json` file
    named after `path`. The post-processor files a take only once this file is there."""
    doc = {
        "meta": {k: v for k, v in meta.__dict__.items() if k != "cover"},
        "verdict": verdict.__dict__,
        "flags": flags,
        "capture": {"rate": rate, "bit_depth": bit_depth},
        "written_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    path.with_suffix(".json").write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")


def output_path(root: Path, meta: TakeMeta) -> Path:
    """The path for a take's FLAC file in `root`, the inbox or the discard folder. Its name is `Artist - Title
    [id].flac`, with 8 random hex digits as the id."""
    stem = (f"{safe_name(meta.artist or 'Unknown Artist')} - {safe_name(meta.title or 'Unknown Title')} "
            f"[{uuid.uuid4().hex[:8]}]")
    return root / f"{stem}.flac"
