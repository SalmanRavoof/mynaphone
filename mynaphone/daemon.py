# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""The recorder state machine: media-session events in, verified takes out."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import browsers, playlists, silence, smtc as S
from .bridge import Bridge, BridgeError, BridgeEvent, SpotifyState, YouTubeEvent, YouTubeState
from .capture import LoopbackCapture, ProcessCapture, Take
from .config import Config
from .postprocess import PostProcessor
from .sessions import ForeignAudioMonitor, app_session_volume
from .store import Store, tier_rank
from .takes import TakeMeta, is_silent, judge, longest_hole_ms, output_path, sidecar, tag_flac, trim, write_flac

log = logging.getLogger("mynaphone")


@dataclass
class ActiveTake:
    """The take the recorder is making now, with the song's metadata and the capture that records it. `flags` says
    what happened during it, such as a seek or a pause, for the verdict. With `upgrade_on_higher_tier` on and the
    song in the library at a lower tier, `replace_id` is that copy's id, and a kept take replaces it."""
    app: str
    key: tuple[str, str, str]
    meta: TakeMeta
    take: Take
    t_event: float                              # monotonic time of the track-change event
    flags: dict = field(default_factory=dict)
    replace_id: int | None = None
    session: object = None
    capture: object = None
    paused_at: float | None = None              # monotonic time the current pause began
    paused_seconds: float = 0.0                 # time spent in earlier pauses


STOP = "STOP"
BLIP_SECONDS = 2.0   # a take replaced by the next song this fast was never that song playing
START_LAG_MAX_MS = 6000   # the most start-up delay forgiven; Spotify's has been 1.5 to 3.7 s
START_LEAD_MAX_MS = 2500   # the most a song's first reading may run ahead of the clock and still be its start
NEAR_END_SECONDS = 10.0   # Spotify's buffering or pause this close to the end belongs to the next track
END_TAIL_SECONDS = 3.0   # audio kept past a track change; Spotify's sound trails its clock by 1.3-2.2 s
TIMELINE_LOG_SECONDS = 20.0   # log each timeline reading this far into a take, to diagnose seek and stall flags
COVER_WAIT_SECONDS = 5.0   # a media-session thumbnail read that takes longer won't finish
COVER_RETRY_SECONDS = 3.0   # Spotify attaches the thumbnail a moment after the track change
READING_GAP_MS = 5000   # Spotify's media session sends a timeline reading about every 4.5 s while it plays


class Recorder:
    """Records a take of each song the source apps play, from Windows' media-session events and the bridge's reports.
    It skips a song Mynaphone has archived, unless `upgrade_on_higher_tier` lets a higher tier replace it. A writer
    thread judges ended takes and writes the kept ones to the inbox. `run` is its main loop, and the window gets its
    events through `on_event`."""
    def __init__(self, cfg: Config, loop: asyncio.AbstractEventLoop | None = None):
        self.cfg = cfg
        self.loop = loop or asyncio.get_event_loop()
        self.queue: asyncio.Queue = asyncio.Queue()
        self.store = Store(cfg.paths.db_path)
        self.process_mode = cfg.capture.mode == "process" and ProcessCapture.available()
        if cfg.capture.mode == "process" and not self.process_mode:
            log.warning("per-app capture helper not found; falling back to whole-device loopback")
        self.captures: dict[str, object] = {}
        if self.process_mode:
            rate = cfg.capture.sample_rate or 48000
            for src in cfg.rules.sources:
                self.captures[src.lower()] = ProcessCapture(src, rate, cfg.capture.preroll_seconds)
        else:
            self.captures["*"] = LoopbackCapture(cfg.capture.device, cfg.capture.preroll_seconds)
        self.smtc = S.SmtcListener(self.loop, self.queue)
        self.bridge = (Bridge(self.loop, self.queue, cfg.bridge.port, on_status=self._bridge_status,
                              on_extension=self._extension_status)
                       if cfg.bridge.enabled else None)
        self.active: ActiveTake | None = None
        self.pending: S.Snapshot | None = None      # a source track seen while not playing
        self.skipping_key: tuple | None = None      # current track we decided not to record
        self._last_prune = 0.0
        self.on_event = None                        # optional callable(dict) for UIs
        self.paused = False                         # when True, no new takes are started
        self.harvest = cfg.rules.harvest_mode       # when True, skip songs already archived
        self._skips: list[float] = []               # monotonic times of recent harvest skips
        self.foreign = ForeignAudioMonitor(cfg.rules.sources, cfg.rules.foreign_audio_threshold_db)
        self.post = PostProcessor(cfg, self.store, on_event=lambda e: self._emit(e.pop("kind"), **e))
        # ended takes are written out one at a time on their own thread and database connection, while the
        # event loop goes on reading the player
        self._saves: set[asyncio.Task] = set()
        self._writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mynaphone-writer")
        self._writer_store: Store | None = None
        # where the last kept song ended: its capture, and the earliest and latest frame (the writer thread's own)
        self._song_end: tuple[object, int, int] | None = None
        self._covers: set[asyncio.Task] = set()     # thumbnail reads, each holding a media session
        self.job = None                             # a playlist being recorded (playlist_job.PlaylistJob)
        self._details_asked = False                 # the track-details backfill runs once per start
        self.silence = silence.SilenceWatch(cfg.rules.silence_warning_seconds)
        self._now_playing: dict[str, S.Snapshot] = {}   # each source app's latest media-session reading
        if self.bridge is not None:
            self.bridge.on_track_details = self._got_track_details

    # -- observers -------------------------------------------------------------------------

    def _emit(self, kind: str, **data) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"kind": kind, **data})
        except Exception:
            log.exception("event listener failed")

    def _bridge_status(self, connected: bool) -> None:
        self._emit("bridge", connected=connected)
        if connected and not self._details_asked:
            self._details_asked = True
            self.loop.call_later(10.0, lambda: asyncio.ensure_future(self._backfill_track_details()))

    def _extension_status(self, browser: str, connected: bool) -> None:
        """The browser extension in `browser` (its program file, '' when Windows didn't say) connected or left."""
        self._emit("extension", browser=browsers.name_of(browser) if browser else "", connected=connected)

    # -- Spotify's track details for older songs ---------------------------------------------

    async def _backfill_track_details(self) -> None:
        """Ask the bridge for the track details (ISRC, numbers) of songs recorded while it couldn't read them:
        before October 12 its token expired after an hour, and 158 songs went without. One a second."""
        uris = self.store.missing_track_details()
        if not uris or self.bridge is None:
            return
        log.info("asking Spotify for the track details of %d older songs", len(uris))
        try:
            res = await self.bridge.request("track_details", timeout=len(uris) * 4.0 + 60.0, uris=uris)
            log.info("Spotify gave track details for %s of %d older songs", res.get("done", "?"), len(uris))
        except BridgeError as e:
            log.info("the track-details backfill stopped: %s", e)
            self._details_asked = False         # the next connection tries again

    def _got_track_details(self, uri: str, info, error) -> None:
        if not uri or not isinstance(info, dict) or not info.get("source"):
            if error:
                log.info("Spotify could not give track details for %s: %s", uri, str(error)[:200])
            return
        for row in self.store.conn.execute("SELECT id, meta_json, identity_json, missing_json FROM tracks "
                                           "WHERE source_uri=?", (uri,)).fetchall():
            try:
                meta = json.loads(row["meta_json"] or "{}")
                ident = json.loads(row["identity_json"] or "{}")
                missing = json.loads(row["missing_json"] or "[]")
            except ValueError:
                continue
            meta.setdefault("extra", {})["track_info"] = info
            if info.get("isrc") and not ident.get("isrc"):
                ident["isrc"] = info["isrc"]
                missing = [m for m in missing if m != "isrc"]
            self.store.conn.execute("UPDATE tracks SET meta_json=?, identity_json=?, missing_json=? WHERE id=?",
                                    (json.dumps(meta, ensure_ascii=False), json.dumps(ident, ensure_ascii=False),
                                     json.dumps(missing), int(row["id"])))
        self.store.conn.commit()

    # -- recording a playlist ----------------------------------------------------------------

    async def list_playlists(self) -> dict:
        """Ask the bridge for your Spotify playlists and wait up to 30 seconds. It raises `BridgeError` when the
        `[bridge]` setting `enabled` is off, or when the bridge doesn't answer."""
        if self.bridge is None:
            raise BridgeError("the Spotify bridge is turned off in config.toml")
        return await self.bridge.request("playlists", timeout=30.0)

    async def check_playlist(self, uri: str) -> dict:
        """A playlist's or album's name and songs, and how many of them the library holds. An album's songs stay in
        the index, so the Library can count it while Spotify is closed."""
        if self.bridge is None:
            raise BridgeError("the Spotify bridge is turned off in config.toml")
        got = await self.bridge.request("tracks", timeout=120.0, uri=uri)
        tracks = got.get("tracks") or []
        if tracks and uri.startswith("spotify:album:"):
            await self._album_isrcs(tracks)
            self.store.save_album_tracks(uri, tracks)
        return {"uri": uri, "name": got.get("name") or "", "tracks": tracks, **playlists.summary(self.store, tracks)}

    async def _album_isrcs(self, tracks: list[dict]) -> None:
        """Give an album's songs their ISRCs when the library doesn't know them by their Spotify ids, so a song you
        have from its single or another edition counts as the album's. An older bridge has no ISRCs to give."""
        uris = [t["uri"] for t in tracks if (t.get("uri") or "").startswith("spotify:track:") and not t.get("isrc")
                and playlists.match(self.store, t) is None]
        if not uris:
            return
        try:
            got = (await self.bridge.request("isrcs", timeout=len(uris) * 2.0 + 30.0, uris=uris)).get("isrcs") or {}
        except BridgeError as e:
            log.info("no ISRCs from Spotify for %d songs of an album: %s", len(uris), e)
            return
        for t in tracks:
            if t.get("uri") in got:
                t["isrc"] = got[t["uri"]]

    async def save_playlist(self, uri: str, name: str) -> dict:
        """Write a playlist's M3U8 without recording anything."""
        checked = await self.check_playlist(uri)
        path, listed, missing = playlists.save(self.store, self.cfg.paths.library_dir, uri, name, checked["tracks"])
        return {"path": str(path), "listed": listed, "missing": missing}

    async def start_job(self, uri: str, name: str, keep_file: bool = True) -> dict:
        """Record a playlist's or album's missing songs. `keep_file` writes its M3U8 at the end."""
        from .playlist_job import PlaylistJob
        if self.job is not None:
            raise BridgeError(f"{self.job.name} is still being recorded")
        checked = await self.check_playlist(uri)
        if not checked["tracks"]:
            raise BridgeError("Spotify didn't list any songs in it")
        # the job can end while it starts, when Spotify won't play, and then self.job is None again
        job = self.job = PlaylistJob(self, uri, name or checked["name"] or "Playlist", checked["tracks"],
                                     keep_file=keep_file)
        await job.start()
        return job.progress()

    async def stop_job(self, why: str = "you stopped it") -> None:
        """Stop the playlist job, if there is one, without pausing Spotify. `why` is the reason it gives in the log
        and on the Status page."""
        if self.job is not None:
            await self.job.finish(why, stopped=True)

    def _job_result(self, uri: str, kept: bool, reasons: list[str], title: str = "", duration_ms: int = 0) -> None:
        if self.job is not None:
            asyncio.ensure_future(self.job.on_result(uri, kept, reasons, title, duration_ms))

    def _for_job(self, app: str) -> bool:
        """A playlist is being recorded and this song comes from Spotify, so the job hears about it."""
        return self.job is not None and (app or "").lower().startswith("spotify")

    async def _have_it_already(self, a: ActiveTake) -> None:
        """During a playlist job, the library may hold a song from another release, under another Spotify id and a
        title or length a little different (Holiday, from its COLORS single, November 20, 2026). Spotify gives the
        song's ISRC a moment after it starts, too late for the check in _start, so the take stops here and the job
        moves on."""
        isrc = (a.meta.extra.get("track_info") or {}).get("isrc")
        if not isrc or not a.meta.source_uri:
            return
        a.flags["isrc_checked"] = True
        twin = self.store.find_isrc(isrc)
        if twin is None:
            return
        if (self.cfg.quality.upgrade_on_higher_tier
                and tier_rank(a.meta.quality_tier) > tier_rank(twin["quality_tier"])):
            return
        self.active = None
        take = a.capture.end_take(0.0) if a.capture is not None else None
        if take is not None:
            take.chunks = []
        self.skipping_key = a.key
        if twin["source_uri"] != a.meta.source_uri:
            self.store.add_alias(a.meta.source_uri, int(twin["id"]))
        log.info("already archived (%s), found by its ISRC: %s - %s", twin["quality_tier"], a.meta.artist,
                 a.meta.title)
        reason = "already_archived_skipped"
        self._emit("skipped", artist=a.meta.artist, title=a.meta.title, reason=reason)
        self.store.log_take(started_at=a.meta.started_at, ended_at=a.meta.started_at, artist=a.meta.artist,
                            title=a.meta.title, album=a.meta.album, source_app=a.meta.app,
                            source_uri=a.meta.source_uri, expected_ms=a.meta.expected_ms, verdict="skip",
                            reasons=[reason], quality_tier=a.meta.quality_tier)
        self._emit("idle")
        await self.job.on_track(a.meta.source_uri, archived=True, title=a.meta.title, duration_ms=a.meta.expected_ms)

    def request_stop(self) -> None:
        """Thread-safe: ask the run loop to shut down."""
        self.loop.call_soon_threadsafe(self.queue.put_nowait, STOP)

    def set_paused(self, paused: bool) -> None:
        """Thread-safe: pause/resume starting new takes."""
        def apply():
            self.paused = paused
            self._emit("paused", paused=paused)
        self.loop.call_soon_threadsafe(apply)

    def set_harvest(self, on: bool) -> None:
        """Thread-safe: toggle skipping of already-archived songs."""
        def apply():
            self.harvest = on
            log.info("harvest mode %s", "on" if on else "off")
            self._emit("harvest", on=on)
        self.loop.call_soon_threadsafe(apply)

    async def _harvest_skip(self, session, artist: str, title: str) -> bool:
        """Skip to the next song, at most 30 times per minute so a looping queue can't run away."""
        now = time.monotonic()
        self._skips = [t for t in self._skips if now - t < 60.0]
        if len(self._skips) >= 30:
            log.warning("harvest: skip limit reached, not skipping %s - %s", artist, title)
            return False
        try:
            ok = await session.try_skip_next_async()
        except Exception as e:
            log.warning("harvest: skip failed: %s", e)
            return False
        if ok:
            self._skips.append(now)
            log.info("harvest: skipped %s - %s (already archived)", artist, title)
        return bool(ok)

    # -- lifecycle -------------------------------------------------------------------------

    def capture_for(self, app: str):
        """The per-app capture whose source `app` equals or ends with, whatever its case. With no such capture it's
        the whole-device capture, or None when there's no whole-device capture either."""
        a = (app or "").lower()
        for name, cap in self.captures.items():
            if name != "*" and (a == name or a.endswith(name)):
                return cap
        return self.captures.get("*")

    async def run(self) -> None:
        """Start the captures and the post-processor, then turn media-session and bridge events into takes until
        `request_stop`. It ends the take in progress and waits for every verdict before it stops the captures."""
        for cap in self.captures.values():
            cap.start()
        self.foreign.start()
        self.post.start()
        await self.smtc.start()
        if self.bridge:
            await self.bridge.start()
        log.info("mynaphone running; sources=%s inbox=%s", self.cfg.rules.sources, self.cfg.paths.inbox_dir)
        first = next(iter(self.captures.values()))
        desc = ("per-app capture of " + ", ".join(self.cfg.rules.sources)) if self.process_mode else first.device_name
        self._emit("started", device=desc, rate=first.rate, mode="process" if self.process_mode else "device")
        self._emit("idle")
        ticker = asyncio.create_task(self._ticker())
        # evaluate whatever is already playing
        for sess in self.smtc.sessions():
            await self._handle(await S.snapshot(sess), "sessions", sess)
        try:
            while True:
                ev = await self.queue.get()
                if ev == STOP:
                    break
                try:
                    if isinstance(ev, BridgeEvent):
                        await self._on_bridge(ev)
                    elif isinstance(ev, YouTubeEvent):
                        await self._on_youtube(ev)
                    elif isinstance(ev, S.SmtcEvent):
                        await self._on_smtc(ev)
                except Exception:
                    log.exception("error handling %s", ev)
        finally:
            # before anything here waits, so no media-session change can hook the sessions again during shutdown
            self.smtc.stop()
            ticker.cancel()
            if self.active:
                await self._finish("shutdown")
            # a song that ended a moment ago still has its last seconds coming in, so save before the captures stop
            await self.settle()
            # a playlist being recorded stops too, while the bridge can still put its shuffle back
            await self.stop_job("the recorder stopped")
            self._writer.shutdown(wait=True)
            await self._cancel_covers()
            for cap in self.captures.values():
                cap.stop()
            self.foreign.stop()
            self.post.stop()
            if self.bridge:
                await self.bridge.stop()
            self._drop_queued()
            self._emit("stopped")
            log.info("recorder stopped")

    async def _cancel_covers(self) -> None:
        """Thumbnail reads still waiting hold Windows' session objects; end them while their thread is alive."""
        covers = list(self._covers)
        for t in covers:
            t.cancel()
        if covers:
            await asyncio.gather(*covers, return_exceptions=True)

    def _drop_queued(self) -> None:
        """Events still waiting hold Windows' session objects; drop them while their thread is alive."""
        while True:
            try:
                self.queue.get_nowait()
            except asyncio.QueueEmpty:
                return

    async def _ticker(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await self._tick()
            except Exception:
                log.exception("tick failed")

    # -- event routing ---------------------------------------------------------------------

    async def _on_smtc(self, ev: S.SmtcEvent) -> None:
        if ev.kind == "sessions":
            seen_source = False
            present = set()
            for sess in self.smtc.sessions():
                app = sess.source_app_user_model_id or ""
                if self.cfg.rules.is_source(app):
                    seen_source = True
                    present.add(app)
                    await self._handle(await S.snapshot(sess), "sessions", sess)
            for app in [a for a in self._now_playing if a not in present]:
                del self._now_playing[app]
                ended = self.silence.quiet.get(app)
                if self.silence.forget(app):
                    self._quiet_ended(app, ended, "its player closed")
            if not seen_source and self.active:
                await self._finish("session_gone")
            return
        if not self.cfg.rules.is_source(ev.app):
            return
        snap = await S.snapshot(ev.session)
        await self._handle(snap, ev.kind, ev.session)

    async def _handle(self, snap: S.Snapshot, kind: str, session) -> None:
        if self.cfg.rules.is_source(snap.app):
            self._now_playing[snap.app] = snap
        a = self.active
        if a and a.app.lower() == snap.app.lower() and snap.key != a.key and not self._is_blank(snap):
            # boundary: the session now reports a different track. Start the next take first, since it can only
            # reach preroll_seconds back into the ring buffer for its opening, and save the old one in the background.
            ended = self._end_take("track_change")
            try:
                await self._handle(snap, kind, session)
            finally:
                if ended is not None:
                    self._save_later(ended)
            return
        if a and a.app.lower() == snap.app.lower():
            # same track: pause/stop/seek/stall checks
            if snap.status != S.PAUSED and a.paused_at is not None:
                a.paused_seconds += time.monotonic() - a.paused_at
                a.paused_at = None
            if snap.status == S.PAUSED and self._near_end(a):
                # Spotify pauses at the end of its queue once the last song finishes (Amidinine). That is
                # the song ending; a pause seconds early still fails the length check.
                log.info("paused in the last seconds of %s; taken as its end", a.meta.title)
                await self._finish("stopped")
            elif snap.status == S.PAUSED:
                if not a.flags.get("paused"):
                    log.info("paused during take: %s", a.meta.title)
                a.flags["paused"] = True
                if a.paused_at is None:
                    a.paused_at = time.monotonic()
            elif snap.status in (S.STOPPED, S.CLOSED):
                await self._finish("stopped")
            elif kind == "timeline" and snap.status == S.PLAYING:
                self._check_timeline(a, snap)
            return
        # no active take for this app: decide whether to start one
        if self._is_blank(snap) or self.cfg.rules.is_ignored_title(snap.title) or not snap.artist:
            if self.active is None:
                self.skipping_key = None
            self.pending = None
            return
        if snap.status != S.PLAYING:
            self.pending = snap
            return
        if self.skipping_key == snap.key:
            return
        if self.paused:
            self.skipping_key = snap.key
            self._emit("skipped", artist=snap.artist, title=snap.title, reason="paused_by_user")
            return
        await self._start(snap, session)

    @staticmethod
    def _is_blank(snap: S.Snapshot) -> bool:
        return not (snap.title or snap.artist)

    @staticmethod
    def _is_browser(app: str) -> bool:
        return browsers.is_browser(app)

    def _youtube_ok(self, snap: S.Snapshot) -> tuple[bool, str]:
        """For a browser source: only record when the extension in that browser says a music video/track is playing."""
        yt = self.bridge.youtube_for(snap.app) if self.bridge is not None else None
        if yt is None or not yt.fresh:
            return False, "browser extension not reporting"
        if not yt.is_music:
            return False, "not music"
        if yt.duration_s and snap.end_ms and abs(yt.duration_s * 1000 - snap.end_ms) > 3000:
            return False, "extension and media session disagree on the video"
        return True, ""

    async def _on_youtube(self, ev: YouTubeEvent) -> None:
        st = ev.state
        a = self.active
        if a is None or not self._is_browser(a.app) or st is None:
            return
        if st.browser and st.browser != browsers.program(a.app):
            return      # another browser's tab
        if (st.video_id and a.meta.extra.get("youtube", {}).get("video_id")
                and st.video_id != a.meta.extra["youtube"]["video_id"]):
            return
        if st.event in ("seeking", "seeked") and (time.monotonic() - a.t_event) > 2.0:
            if not a.flags.get("seek"):
                log.info("seek reported by the browser during %s", a.meta.title)
            a.flags["seek"] = True
        if st.paused and not st.ended and (time.monotonic() - a.t_event) > 1.0:
            a.flags["paused"] = True
        if st.rate and abs(st.rate - 1.0) > 0.01:
            a.flags["seek"] = True
            log.info("playback speed %.2fx during %s; take cannot be used", st.rate, a.meta.title)

    def _enrich_from_youtube(self, meta: TakeMeta, yt: YouTubeState) -> None:
        info = {"video_id": yt.video_id, "url": yt.url, "host": yt.host, "channel": yt.channel, "genre": yt.genre,
                "page_title": yt.title, "duration_s": yt.duration_s, "description": yt.description}
        if yt.music:
            info["music"] = yt.music
            if yt.music.get("title"):
                meta.title = yt.music["title"]
            if yt.music.get("artist"):
                meta.artist = yt.music["artist"]
            album = yt.music.get("album") or ""
            if album and not re.search(r"\b(views?|likes?|subscribers?)\b", album, re.I):
                meta.album = album
            elif re.search(r"\b(views?|likes?)\b", meta.album or "", re.I):
                meta.album = ""
            if yt.music.get("year") and str(yt.music["year"]).isdigit():
                info["year"] = int(yt.music["year"])
        meta.source_uri = f"youtube:video:{yt.video_id}" if yt.video_id else ""
        meta.extra["youtube"] = info

    def _check_timeline(self, a: ActiveTake, snap: S.Snapshot) -> None:
        since_start = time.monotonic() - a.t_event
        if since_start < 3.0 or snap.last_updated is None:
            return
        exp_s = a.meta.expected_ms / 1000.0
        # At a track boundary Spotify updates the timeline before the media properties, so the
        # snapshot can pair the old title with the next track's duration/position. Ignore those.
        if a.meta.expected_ms and abs(snap.end_ms - a.meta.expected_ms) > 1000:
            return
        if snap.position_ms < 3000 and since_start > exp_s - 5.0:
            return
        # The position is as of the reading's own timestamp. A reading handled late (the queue waits while
        # a long song is written out) would otherwise look seconds behind, so bring it up to now.
        position = snap.expected_position_ms()
        expected = a.flags.get("start_position_ms", 0) + since_start * 1000.0
        drift = position - expected
        tol = self.cfg.rules.duration_tolerance_seconds * 1000.0
        if since_start < TIMELINE_LOG_SECONDS:
            age = ((dt.datetime.now(dt.timezone.utc) - snap.last_updated).total_seconds() * 1000.0)
            log.info("timeline in %s: at %.1fs, reported %.1fs (%.0f ms old), drift %+.1fs, start lag %s",
                     a.meta.title, since_start, snap.position_ms / 1000, age, drift / 1000,
                     a.flags.get("start_lag_ms", "unset"))
        # Spotify names a track a second or more before its sound starts, so its position begins behind
        # the clock. The first reading once the song is under way sets that lag; a stall is falling
        # further behind it. A small lead is taken the same way, so the start can't pass for a seek.
        if "start_lag_ms" not in a.flags:
            if position < 1000:
                return
            a.flags["start_lag_ms"] = int(min(max(-drift, -START_LEAD_MAX_MS), START_LAG_MAX_MS))
        drift += a.flags["start_lag_ms"]
        if drift > tol and not a.flags.get("seek"):
            a.flags["seek"] = True
            log.info("seek detected (+%.1fs) in %s", drift / 1000, a.meta.title)
        elif drift < -tol and not a.flags.get("buffering"):
            a.flags["buffering"] = True
            log.info("playback stalled (%.1fs behind) in %s", -drift / 1000, a.meta.title)

    @staticmethod
    def _near_end(a: ActiveTake) -> bool:
        """Within the song's last NEAR_END_SECONDS, where Spotify loads the next track or stops its queue.

        Counts only the time the song played: while it is paused the clock runs on but the song stands
        still (The Gathering of the Pact, paused at 0:42, was taken as ended 90 s later)."""
        if not a.meta.expected_ms:
            return False
        now = time.monotonic()
        paused = a.paused_seconds + (now - a.paused_at if a.paused_at is not None else 0.0)
        return now - a.t_event - paused > a.meta.expected_ms / 1000.0 - NEAR_END_SECONDS

    async def _on_bridge(self, ev: BridgeEvent) -> None:
        st = ev.state
        a = self.active
        if a is None or not a.app.lower().startswith("spotify") or st is None:
            return
        if ev.kind == "lyrics":
            self._attach_lyrics(a.meta)
            return
        if st.name and a.meta.title and st.name.strip().lower() != a.meta.title.strip().lower():
            return  # bridge is reporting a different track than the media session; ignore
        self._enrich_from_bridge(a.meta, st)
        if self._for_job(a.app) and not a.flags.get("isrc_checked"):
            await self._have_it_already(a)
            if self.active is not a:
                return
        since_start = time.monotonic() - a.t_event
        # Spotify loads the next track during the last seconds of this one and reports buffering while it
        # does. A real stall there still shows up in the verdict as extra wall-clock time.
        near_end = self._near_end(a)
        if st.is_buffering and since_start > 2.0:
            if near_end:
                if not a.flags.get("buffering_near_end"):
                    log.info("buffering reported in the last seconds of %s; ignored (Spotify loading the next track)",
                             a.meta.title)
                a.flags["buffering_near_end"] = True
                return
            if not a.flags.get("buffering"):
                log.info("buffering reported by spotify during %s", a.meta.title)
            a.flags["buffering"] = True

    def _attach_lyrics(self, meta: TakeMeta) -> None:
        if self.bridge and meta.source_uri and meta.source_uri in self.bridge.lyrics:
            meta.extra["spotify_lyrics"] = self.bridge.lyrics[meta.source_uri]

    @staticmethod
    def _enrich_from_bridge(meta: TakeMeta, st: SpotifyState) -> None:
        if st.uri:
            meta.source_uri = st.uri
        if st.album and st.album.get("uri"):
            meta.album_uri = st.album["uri"]
        if st.artists:
            meta.artist_uris = [x.get("uri", "") for x in st.artists if x.get("uri")]
        if st.image:
            img = st.image
            if img.startswith("spotify:image:"):
                img = "https://i.scdn.co/image/" + img.split(":", 2)[2]
            meta.cover_url = img
        if st.duration_ms and not meta.expected_ms:
            meta.expected_ms = st.duration_ms
        if st.quality:
            meta.quality_raw = st.quality
            meta.quality_tier = st.tier
        if st.album_info:
            meta.extra["album_info"] = st.album_info
        if st.metadata:
            meta.extra["track_metadata"] = {k: v for k, v in st.metadata.items() if v not in (None, "")}
        if st.track_info:
            meta.extra["track_info"] = st.track_info
        md = st.metadata or {}
        for k in ("album_track_number", "track_number"):
            if md.get(k) and not meta.track_number:
                try:
                    meta.track_number = int(md[k])
                except ValueError:
                    pass
        for k in ("album_disc_number", "disc_number"):
            if md.get(k) and not meta.disc_number:
                try:
                    meta.disc_number = int(md[k])
                except ValueError:
                    pass

    # -- take lifecycle --------------------------------------------------------------------

    async def _start(self, snap: S.Snapshot, session) -> None:
        now_mono = time.monotonic()
        meta = TakeMeta(
            app=snap.app, artist=snap.artist, title=snap.title, album=snap.album,
            album_artist=snap.album_artist, track_number=snap.track_number, expected_ms=snap.end_ms,
            started_at=dt.datetime.now(dt.timezone.utc).isoformat(),
        )
        if self.bridge and self.bridge.state.fresh and snap.app.lower().startswith("spotify"):
            st = self.bridge.state
            if not st.name or st.name.strip().lower() == snap.title.strip().lower():
                self._enrich_from_bridge(meta, st)
        if (self.bridge and self.bridge.state.fresh and snap.app.lower().startswith("spotify")
                and self.bridge.state.is_ad):
            self.skipping_key = snap.key
            log.info("advertisement, not recording: %s - %s", snap.artist, snap.title)
            self._emit("skipped", artist=snap.artist, title=snap.title, reason="advertisement")
            return
        if self._is_browser(snap.app):
            ok, why = self._youtube_ok(snap)
            if not ok:
                self.skipping_key = snap.key
                log.info("not recording browser audio (%s): %s - %s", why, snap.artist, snap.title)
                self._emit("skipped", artist=snap.artist, title=snap.title,
                           reason="not_music" if why == "not music" else "browser_unverified")
                return
            self._enrich_from_youtube(meta, self.bridge.youtube_for(snap.app))
            meta.quality_tier = "youtube"
        start_pos = snap.expected_position_ms()
        existing = self.store.find_archived(meta.artist, meta.title, meta.expected_ms, meta.source_uri or None,
                                            isrc=(meta.extra.get("track_info") or {}).get("isrc"))
        replace_id = None
        if existing is not None:
            better = (self.cfg.quality.upgrade_on_higher_tier
                      and tier_rank(meta.quality_tier) > tier_rank(existing["quality_tier"]))
            if not better:
                self.skipping_key = snap.key
                log.info("already archived (%s): %s - %s", existing["quality_tier"], meta.artist, meta.title)
                skipped = False
                if self._for_job(snap.app) and await self.job.on_track(meta.source_uri, archived=True,
                                                                       title=meta.title, duration_ms=meta.expected_ms):
                    skipped = True
                elif self.harvest and session is not None:
                    skipped = await self._harvest_skip(session, meta.artist, meta.title)
                self._emit("skipped", artist=meta.artist, title=meta.title,
                           reason="already_archived_skipped" if skipped else "already_archived")
                self.store.log_take(started_at=meta.started_at, ended_at=meta.started_at, artist=meta.artist,
                                    title=meta.title, album=meta.album, source_app=meta.app,
                                    source_uri=meta.source_uri, expected_ms=meta.expected_ms, verdict="skip",
                                    reasons=["already_archived_skipped" if skipped else "already_archived"],
                                    quality_tier=meta.quality_tier)
                return
            replace_id = int(existing["id"])
            log.info("upgrade: %s -> %s for %s - %s",
                     existing["quality_tier"], meta.quality_tier, meta.artist, meta.title)
        if meta.expected_ms and meta.expected_ms / 1000.0 < self.cfg.rules.min_duration_seconds:
            self.skipping_key = snap.key
            log.info("too short (%.0fs), not recording: %s - %s", meta.expected_ms / 1000, meta.artist, meta.title)
            self._emit("skipped", artist=meta.artist, title=meta.title, reason="too_short")
            if self._for_job(snap.app):
                await self.job.on_skipped(meta.source_uri, "too_short", meta.title, meta.expected_ms)
            return
        if meta.expected_ms and meta.expected_ms / 1000.0 > self.cfg.rules.max_duration_seconds:
            self.skipping_key = snap.key
            log.info("too long (%.0fs; podcast or mix?), not recording: %s - %s",
                     meta.expected_ms / 1000, meta.artist, meta.title)
            self._emit("skipped", artist=meta.artist, title=meta.title, reason="too_long")
            if self._for_job(snap.app):
                await self.job.on_skipped(meta.source_uri, "too_long", meta.title, meta.expected_ms)
            return
        # If the change was noticed late (position already > 0), reach back into the ring buffer
        # for the audio that played since the real boundary.
        cap = self.capture_for(snap.app)
        if cap is None or not cap.healthy:
            self.skipping_key = snap.key
            log.warning("no live capture for %s; not recording %s - %s", snap.app, meta.artist, meta.title)
            self._emit("skipped", artist=meta.artist, title=meta.title, reason="capture_not_ready")
            return
        lead = self.cfg.capture.lead_margin_seconds
        back = min(start_pos / 1000.0 + lead, max(cap.ring_seconds - 0.1, lead))
        take = cap.begin_take(now_mono - back)
        effective_start = max(0, int(start_pos - (back - lead) * 1000))
        flags = {"start_position_ms": effective_start, "reported_start_ms": int(start_pos)}
        self._check_volumes(snap.app, flags)
        self.active = ActiveTake(app=snap.app, key=snap.key, meta=meta, take=take, t_event=now_mono - (back - lead),
                                 flags=flags, replace_id=replace_id, session=session, capture=cap)
        self.pending = None
        self.skipping_key = None
        log.info("recording: %s - %s [%s] expected %.1fs, start pos %.1fs, tier %s",
                 meta.artist, meta.title, meta.album, meta.expected_ms / 1000, start_pos / 1000, meta.quality_tier)
        self._emit("recording", artist=meta.artist, title=meta.title, album=meta.album,
                   expected_ms=meta.expected_ms, tier=meta.quality_tier, t_event=self.active.t_event)
        cover = asyncio.create_task(self._fetch_cover(session, snap.key, meta))
        self._covers.add(cover)
        cover.add_done_callback(self._covers.discard)
        if self._for_job(snap.app):
            # the bridge can name the song a second after the media session does, so the job gets its title too
            await self.job.on_track(meta.source_uri, archived=False, title=meta.title, duration_ms=meta.expected_ms)

    def _check_volumes(self, app: str, flags: dict) -> None:
        """A take recorded below full volume is a quiet, degraded file; flag it so the verdict rejects it.

        Windows' master volume and mute do not affect per-app capture (measured), but the app's slider
        in the Volume Mixer and the app's own volume control do.
        """
        mixer = app_session_volume(app)
        if mixer is not None:
            vol, muted = mixer
            if muted or vol < 0.99:
                flags["mixer_volume"] = 0 if muted else int(round(vol * 100))
                log.info("%s is at %s%% in the Windows Volume Mixer; the take will be rejected",
                         app, flags["mixer_volume"])
        if self.bridge is not None and app.lower().startswith("spotify") and self.bridge.state.fresh:
            v = self.bridge.state.volume
            if v is not None and v < 0.99:
                flags["app_volume"] = int(round(v * 100))
                log.info("Spotify's own volume is at %s%%; the take will be rejected", flags["app_volume"])
        yt = self.bridge.youtube_for(app) if self.bridge is not None and self._is_browser(app) else None
        if yt is not None and yt.fresh:
            if yt.muted or (yt.volume is not None and yt.volume < 0.99):
                flags["app_volume"] = 0 if yt.muted else int(round((yt.volume or 0) * 100))
                log.info("YouTube player volume is at %s%%; the take will be rejected", flags["app_volume"])

    async def _fetch_cover(self, session, key: tuple[str, str, str], meta: TakeMeta) -> None:
        """Grab the media-session thumbnail; Spotify attaches it a moment after the track change.

        The task keeps only the take's metadata, and each read has a time limit: reads that never finished once
        held every song's audio until the app quit."""
        for attempt in range(4):
            if self.active is None or self.active.meta is not meta:
                return
            try:
                snap = await asyncio.wait_for(S.snapshot(session, with_thumbnail=True), COVER_WAIT_SECONDS)
                if snap.key == key and snap.thumbnail:
                    meta.cover = snap.thumbnail
                    self._emit("cover", artist=meta.artist, title=meta.title, data=snap.thumbnail)
                    return
            except TimeoutError:
                log.info("no cover from the media session for %s in %.0f s", meta.title, COVER_WAIT_SECONDS)
                return
            except Exception as e:
                log.debug("cover fetch failed: %s", e)
            await asyncio.sleep(COVER_RETRY_SECONDS)

    async def _finish(self, reason: str) -> None:
        ended = self._end_take(reason)
        if ended is not None:
            self._save_later(ended)

    def _save_later(self, ended: tuple[ActiveTake, Take, dict, float]) -> None:
        """Judge and write an ended take in the background. The event queue used to wait for it, 5 to 9 seconds a
        song, so the next song's first timeline readings were handled late; on October 2 that made 7 complete
        songs look seeked."""
        task = self.loop.create_task(self._write_take(*ended))
        self._saves.add(task)
        task.add_done_callback(self._saved)

    def _saved(self, task: asyncio.Task) -> None:
        self._saves.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("could not save a take", exc_info=task.exception())

    async def settle(self) -> None:
        """Wait until every ended take has been saved."""
        while self._saves:
            await asyncio.gather(*list(self._saves), return_exceptions=True)

    def _job_dropped(self, a: ActiveTake) -> None:
        """A take that won't be judged: the job mustn't wait for its verdict."""
        if self._for_job(a.app):
            self.job.on_dropped(a.meta.source_uri, a.meta.title, a.meta.expected_ms)

    def _end_take(self, reason: str) -> tuple[ActiveTake, Take, dict, float] | None:
        """Stop the active take's capture and settle its flags. Quick, so the next take can start at once."""
        a, self.active = self.active, None
        if a is None:
            return None
        tail = END_TAIL_SECONDS if reason == "track_change" else 0.0
        take = a.capture.end_take(tail) if a.capture is not None else None
        if take is None:
            self._job_dropped(a)
            return None
        a.meta.ended_at = dt.datetime.now(dt.timezone.utc).isoformat()
        flags = dict(a.flags)
        flags["overflows"] = take.overflows
        flags["device_changes"] = take.device_changes
        flags["end_reason"] = reason
        report = self.foreign.events_since(take.t_begin)
        if report.events:
            flags["foreign_audio"] = {"apps": report.apps, "max_db": round(report.max_db, 1),
                                      "count": len(report.events), "isolated": self.process_mode}
            if self.process_mode:
                log.info("other apps made sound during the take (%s) but per-app capture kept it out",
                         ", ".join(report.apps))
        self.foreign.forget_before(take.t_begin)
        # a no-sound warning stood for this app, and none of the take's own sound ever arrived
        q = self.silence.quiet.get(a.app)
        heard = getattr(a.capture, "last_sound_at", None)
        if q is not None and q.cause and (heard is None or heard < take.t_begin + silence.TAIL_SECONDS):
            flags["no_sound"] = q.cause
        wall_s = (take.t_end or time.monotonic()) - a.t_event
        if reason == "track_change" and wall_s < BLIP_SECONDS:
            # Spotify names the last song for a moment when you press play on the next one; that isn't a take
            log.info("dropped %.1f s of %s - %s: the player moved on at once", wall_s, a.meta.artist, a.meta.title)
            self._job_dropped(a)
            return None
        # a stop reported at the song's expected end (YouTube does this between tracks) is a normal finish
        at_end = (bool(a.meta.expected_ms)
                  and wall_s >= a.meta.expected_ms / 1000.0 - self.cfg.rules.duration_tolerance_seconds)
        if reason in ("stopped", "session_gone", "shutdown") and not at_end:
            flags["ended_early"] = reason
        if (self.bridge and self.bridge.state.fresh
                and self.bridge.state.name.strip().lower() == a.meta.title.strip().lower()):
            self._enrich_from_bridge(a.meta, self.bridge.state)
        self._attach_lyrics(a.meta)
        return a, take, flags, wall_s

    async def _write_take(self, a: ActiveTake, take: Take, flags: dict, wall_s: float) -> None:
        """Judge, write and index an ended take on the writer thread; this is the slow part."""
        if take.tail_until:
            await asyncio.sleep(max(0.0, take.tail_until - time.monotonic()) + 0.2)
        try:
            await self.loop.run_in_executor(self._writer, self._finalize, a, take, flags, wall_s)
        except Exception:
            # no verdict is coming for this take, so a playlist being recorded mustn't wait for one
            self._job_result(a.meta.source_uri, False, ["not_saved"], a.meta.title, a.meta.expected_ms)
            raise
        finally:
            take.chunks = []        # written out; whatever still holds the take doesn't keep its audio

    def _wstore(self) -> Store:
        """The writer thread's own connection to the index. The event loop and the post-processor share the other
        one, and two threads writing through one connection can mix up each other's transactions."""
        if self._writer_store is None:
            self._writer_store = Store(self.cfg.paths.db_path)
        return self._writer_store

    def _last_end_in(self, a: ActiveTake, take: Take) -> tuple[int, int] | None:
        """Where the song before this one ended, in samples of `take`, when the same capture recorded it whole. A
        player runs its songs together, so this one starts there. The published lengths are whole milliseconds, so
        each end gets 2 ms to spare."""
        if self._song_end is None or take.first_frame is None or self._song_end[0] is not a.capture:
            return None
        spare = take.rate // 500
        return self._song_end[1] - take.first_frame - spare, self._song_end[2] - take.first_frame + spare

    def _finalize(self, a: ActiveTake, take: Take, flags: dict, wall_s: float) -> None:
        cfg = self.cfg
        meta = a.meta
        store = self._wstore()
        audio = take.audio()
        cut = trim(audio, take.rate, meta.expected_ms, cfg.capture.lead_margin_seconds + 1.5,
                   self._last_end_in(a, take))
        audio, lead_ms = cut.audio, cut.lead_ms
        captured_s = len(audio) / float(take.rate)
        flags["hole_ms"] = longest_hole_ms(audio, take.rate)
        flags["silent"] = is_silent(audio)
        if flags["silent"] and len(audio):
            # Armadham was kept with nothing in it on October 5, before the no-sound warning, which can be off
            flags.setdefault("no_sound", "silent_audio")
        verdict = judge(meta, captured_s, wall_s, flags, cfg)
        self._song_end = None
        if verdict.keep and take.first_frame is not None:
            length = int(meta.expected_ms / 1000.0 * take.rate)
            self._song_end = (a.capture, take.first_frame + cut.earliest + length,
                              take.first_frame + cut.latest + length)
        verdict.trimmed_lead_ms = lead_ms
        root = cfg.paths.inbox_dir if verdict.keep else cfg.paths.discard_dir
        path = None
        if verdict.keep and meta.cover_url.startswith("http"):
            # prefer the full-size cover when the network is up; the SMTC thumbnail stays as fallback
            try:
                import urllib.request
                req = urllib.request.Request(meta.cover_url, headers={"User-Agent": "mynaphone/0.1"})
                with urllib.request.urlopen(req, timeout=6) as r:
                    data = r.read()
                if data[:3] == b"\xff\xd8\xff" or data[:4] == b"\x89PNG":
                    meta.cover = data
            except Exception as e:
                log.debug("cover download failed (%s); using thumbnail if any", e)
        # a take skipped before any sound reached the capture trims to nothing; an empty FLAC can't be
        # tagged and has nothing to inspect, so such a discard gets no files, only its row in the store
        if verdict.keep or (cfg.rules.keep_discards_days > 0 and len(audio)):
            path = output_path(root, meta)
            write_flac(path, audio, take.rate, cfg.capture.bit_depth)
            try:
                tag_flac(path, meta, verdict, take.rate, cfg.capture.bit_depth)
            except Exception as e:
                log.warning("tagging failed for %s: %s", path.name, e)
            sidecar(path, meta, verdict, flags, take.rate, cfg.capture.bit_depth)
        store.log_take(
            started_at=meta.started_at, ended_at=meta.ended_at, artist=meta.artist, title=meta.title,
            album=meta.album, source_app=meta.app, source_uri=meta.source_uri, expected_ms=meta.expected_ms,
            captured_ms=verdict.captured_ms, wall_ms=verdict.wall_ms,
            verdict="keep" if verdict.keep else "discard", reasons=verdict.reasons,
            file_path=str(path) if path else None, quality_tier=meta.quality_tier,
        )
        if verdict.keep:
            fields = dict(artist=meta.artist, title=meta.title, album=meta.album, album_artist=meta.album_artist,
                          track_number=meta.track_number, duration_ms=meta.expected_ms, source_app=meta.app,
                          source_uri=meta.source_uri, quality_tier=meta.quality_tier, file_path=str(path),
                          state="inbox", meta_json={"album_uri": meta.album_uri, "artist_uris": meta.artist_uris,
                                                    "cover_url": meta.cover_url, "quality": meta.quality_raw,
                                                    "played_title": meta.title, "played_artist": meta.artist,
                                                    "played_album": meta.album, "extra": meta.extra})
            if a.replace_id is not None:
                old = store.conn.execute("SELECT file_path FROM tracks WHERE id=?", (a.replace_id,)).fetchone()
                store.replace_track(a.replace_id, **fields)
                if old and old["file_path"]:
                    for p in (Path(old["file_path"]), Path(old["file_path"]).with_suffix(".json")):
                        try:
                            p.unlink(missing_ok=True)
                        except Exception:
                            pass
            else:
                store.add_track(**fields)
            log.info("KEPT %.1fs -> %s", captured_s, path.name)
            if self.job is not None:
                self.loop.call_soon_threadsafe(self._job_result, meta.source_uri, True, [], meta.title,
                                               meta.expected_ms)
            self._emit("kept", artist=meta.artist, title=meta.title, album=meta.album, path=str(path),
                       captured_ms=verdict.captured_ms, expected_ms=meta.expected_ms, tier=meta.quality_tier)
            self.post.kick()
        else:
            log.info("DISCARDED %s - %s: %s", meta.artist, meta.title, ", ".join(verdict.reasons))
            if self.job is not None:
                self.loop.call_soon_threadsafe(self._job_result, meta.source_uri, False, list(verdict.reasons),
                                               meta.title, meta.expected_ms)
            self._emit("discarded", artist=meta.artist, title=meta.title, album=meta.album, reasons=verdict.reasons,
                       captured_ms=verdict.captured_ms, expected_ms=meta.expected_ms, tier=meta.quality_tier)
        if self.active is None:
            self._emit("idle")

    # -- housekeeping ----------------------------------------------------------------------

    async def _tick(self) -> None:
        a = self.active
        if a and a.meta.expected_ms:
            overrun = time.monotonic() - a.t_event - a.meta.expected_ms / 1000.0
            if overrun > self.cfg.rules.duration_tolerance_seconds + 3.0:
                log.info("overrun by %.1fs with no track change; closing take", overrun)
                await self._finish("overrun")
        if self.pending and time.monotonic() - self._last_prune > 2.0:
            # re-evaluate a track that was seen while paused, in case playback resumed without an event
            pass
        if time.monotonic() - self._last_prune > 3600:
            self._last_prune = time.monotonic()
            self._prune_discards()
        await self._watch_silence()

    # -- playing but silent ----------------------------------------------------------------

    async def _watch_silence(self) -> None:
        """Warn when a source app plays a song and no sound reaches its capture (silence.py)."""
        if self.silence.seconds <= 0:
            return
        for app, snap in list(self._now_playing.items()):
            cap = self.capture_for(app)
            playing, position = self._playing_now(snap)
            standing = self.silence.quiet.get(app)
            what = self.silence.step(app, snap.key, playing and not self.paused, position, cap)
            if what == silence.QUIET:
                await self._quiet_started(app, snap, cap)
            elif what == silence.SOUND:
                self._quiet_ended(app, standing, "sound came back")
        now = time.monotonic()
        for app, q in list(self.silence.quiet.items()):
            if q.cause and now - q.checked >= silence.RECHECK_SECONDS:
                await self._recheck_quiet(app, q)

    def _playing_now(self, snap: S.Snapshot) -> tuple[bool, int]:
        """Whether a source app is playing a song right now, and where in it (ms), for the silence watch. The position
        is the player's own, so a stall stands still. For Spotify it's the media session's last reading, brought up to
        now by one reading's gap at most, and for a browser the extension's, which goes quiet while a video loads. A
        report Windows couldn't trace to a browser stands in for any of them, so a browser counts only while its song
        records."""
        if snap.status != S.PLAYING or self._is_blank(snap) or self.cfg.rules.is_ignored_title(snap.title):
            return False, 0
        if self._is_browser(snap.app):
            yt = self.bridge.youtube_for(snap.app) if self.bridge is not None else None
            a = self.active
            if (yt is None or not yt.fresh or not yt.is_music or yt.paused or yt.ended or yt.seeking
                    or a is None or a.app != snap.app):
                return False, 0
            ahead = min(max(time.monotonic() - yt.received_at, 0.0), 2.0)
            return True, int((yt.position_s + ahead) * 1000)
        if snap.app.lower().startswith("spotify") and self.bridge is not None and self.bridge.state.fresh:
            st = self.bridge.state
            if st.is_paused or st.is_buffering or st.is_ad:
                return False, 0
        if snap.last_updated is None:
            return True, snap.position_ms
        ahead = (dt.datetime.now(dt.timezone.utc) - snap.last_updated).total_seconds() * 1000.0
        return True, snap.position_ms + int(min(max(ahead, 0.0), READING_GAP_MS))

    async def _silence_cause(self, app: str, cap, q: silence.Quiet) -> tuple[str, str]:
        """Why no sound arrives, and the Spotify Connect device when that's why. The surest causes come first."""
        st = self.bridge.state if self.bridge is not None else None
        spotify = st is not None and st.fresh and app.lower().startswith("spotify")
        if spotify and st.remote_device:
            return silence.CONNECT, st.remote_device
        if cap is None or not cap.healthy:
            return silence.CAPTURE, ""
        # the Volume Mixer lookup can take seconds, so it waits on another thread
        mixer = await self.loop.run_in_executor(None, app_session_volume, app)
        if mixer is not None and (mixer[1] or mixer[0] < 0.005):
            return silence.MUTED, ""
        if spotify and st.volume is not None and st.volume < 0.005:
            return silence.APP_VOLUME, ""
        yt = self.bridge.youtube_for(app) if self.bridge is not None and self._is_browser(app) else None
        if yt is not None and yt.fresh and (yt.muted or (yt.volume is not None and yt.volume < 0.005)):
            return silence.APP_VOLUME, ""
        last = getattr(cap, "last_audio_at", None)
        if last is None or last < q.since:
            return silence.NO_AUDIO, ""
        return silence.SILENT_AUDIO, ""

    async def _quiet_started(self, app: str, snap: S.Snapshot, cap) -> None:
        q = self.silence.quiet[app]
        q.title = snap.title
        cause, device = await self._silence_cause(app, cap, q)
        if self.silence.quiet.get(app) is not q:        # it ended while the cause was looked up
            return
        q.cause, q.device, q.checked = cause, device, time.monotonic()
        log.warning("no sound from %s for %.0f s of %s: %s", app, self.silence.seconds, snap.title,
                    silence.explain(cause, app, device))
        self._emit_quiet(q, new=True)

    async def _recheck_quiet(self, app: str, q: silence.Quiet) -> None:
        cause, device = await self._silence_cause(app, self.capture_for(app), q)
        q.checked = time.monotonic()
        if self.silence.quiet.get(app) is q and (cause, device) != (q.cause, q.device):
            q.cause, q.device = cause, device
            log.info("still no sound from %s: %s", app, silence.explain(cause, app, device))
            self._emit_quiet(q, new=False)

    def _emit_quiet(self, q: silence.Quiet, new: bool) -> None:
        self._emit("silence", app=q.app, cause=q.cause, device=q.device, title=q.title, new=new,
                   headline=silence.headline(q.app), text=silence.explain(q.cause, q.app, q.device),
                   tip=silence.tray_tip(q.app))

    def _quiet_ended(self, app: str, q: silence.Quiet | None, why: str) -> None:
        if q is None:
            return
        if q.cause:
            log.info("the no-sound warning for %s ended after %.0f s: %s", app, time.monotonic() - q.since, why)
        self._emit("sound", app=app)

    def _prune_discards(self) -> None:
        days = self.cfg.rules.keep_discards_days
        if days <= 0:
            return
        cutoff = time.time() - days * 86400
        for p in self.cfg.paths.discard_dir.glob("*"):
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
            except Exception:
                pass
