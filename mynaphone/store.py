# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""SQLite index of archived tracks and a log of every take, used for dedup and status."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
import sqlite3
from pathlib import Path

log = logging.getLogger("mynaphone.store")

# Ordered quality tiers. Higher index = better. Unknown tiers rank as "unknown" (0).
TIERS = ["unknown", "low", "youtube", "normal", "high", "very_high", "hifi", "hifi24"]


def tier_rank(tier: str | None) -> int:
    """The place of `tier` in `TIERS`, so a better tier ranks higher. Case doesn't count, and a missing or unlisted
    tier ranks as `unknown`, the lowest."""
    t = (tier or "unknown").lower()
    return TIERS.index(t) if t in TIERS else 0


_norm_re = re.compile(r"[^a-z0-9]+")


def norm(s: str) -> str:
    """`s` in lowercase, minus anything in parentheses or brackets and anything from `feat` or `ft` on. Only runs of
    ASCII letters and digits stay, so `A.R. Rahman` becomes `a r rahman`."""
    s = (s or "").lower()
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)          # drop bracketed qualifiers like (feat. X) / [Remastered]
    s = re.sub(r"\b(feat|ft)\.?\b.*$", " ", s)
    return _norm_re.sub(" ", s).strip()


def local_time(stamp: str | None, fmt: str = "%H:%M", tz: dt.tzinfo | None = None) -> str:
    """A stored timestamp in this PC's time zone (or `tz`), for display. The database keeps UTC."""
    try:
        return dt.datetime.fromisoformat(stamp).astimezone(tz).strftime(fmt)
    except (TypeError, ValueError):
        return ""


SCHEMA = """
CREATE TABLE IF NOT EXISTS tracks (
    id INTEGER PRIMARY KEY,
    artist TEXT, title TEXT, album TEXT, album_artist TEXT, track_number INTEGER,
    artist_norm TEXT, title_norm TEXT,
    duration_ms INTEGER,
    source_app TEXT, source_uri TEXT, quality_tier TEXT,
    file_path TEXT, state TEXT,            -- inbox | library
    created_at TEXT, meta_json TEXT,
    lyrics_state TEXT, lyrics_tries INTEGER DEFAULT 0, identity_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_tracks_norm ON tracks(artist_norm, title_norm);
CREATE INDEX IF NOT EXISTS idx_tracks_uri ON tracks(source_uri);
CREATE TABLE IF NOT EXISTS takes (
    id INTEGER PRIMARY KEY,
    started_at TEXT, ended_at TEXT,
    artist TEXT, title TEXT, album TEXT, source_app TEXT, source_uri TEXT,
    expected_ms INTEGER, captured_ms INTEGER, wall_ms INTEGER,
    verdict TEXT, reasons TEXT, file_path TEXT, quality_tier TEXT
);
CREATE TABLE IF NOT EXISTS aliases (
    uri TEXT PRIMARY KEY,                  -- another player id for a song in tracks: its single, its album track
    track_id INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS hidden_retries (
    key TEXT PRIMARY KEY,                  -- a song taken off the list to play again: its player id, or artist|title
    hidden_at TEXT
);
CREATE TABLE IF NOT EXISTS playlists (
    uri TEXT PRIMARY KEY,                  -- a Spotify playlist or album saved as an M3U8 in the library
    name TEXT, tracks_json TEXT, file TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS albums (
    uri TEXT PRIMARY KEY,                  -- a Spotify album: whether you want it whole, and its songs
    wanted INTEGER, wanted_at TEXT,        -- 1 you put it on the Wanted list, 0 you took it off, NULL its count decides
    tracks_json TEXT, tracks_at TEXT       -- its songs as Spotify listed them, and when
);
"""


class Store:
    """The SQLite index at `path`, the `[paths]` setting `db_path`, with the songs Mynaphone kept in `tracks` and
    every take in `takes`. Opening it updates the schema and merges library rows of the same recording that share a
    file. A write through it waits up to 30 seconds for another connection's write to finish."""
    def __init__(self, path: Path):
        self.path = Path(path)
        # the recorder's writer, the post-processor and the window each have a connection; one waits for another's
        # write to finish rather than failing after the default 5 s
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        have = {r[1] for r in self.conn.execute("PRAGMA table_info(tracks)")}
        for col, typ in (("lyrics_state", "TEXT"), ("lyrics_tries", "INTEGER DEFAULT 0"), ("identity_json", "TEXT"),
                         ("manual_json", "TEXT"), ("missing_json", "TEXT"), ("last_lookup", "TEXT"),
                         ("lookup_tries", "INTEGER DEFAULT 0"), ("lyrics_tried_at", "TEXT"),
                         ("credits_tried_at", "TEXT")):
            if col not in have:
                self.conn.execute(f"ALTER TABLE tracks ADD COLUMN {col} {typ}")
        try:
            # find_archived's ISRC lookup read every row's JSON, 7 ms a song; an album's songs ask it dozens of times
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_tracks_isrc ON tracks(json_extract(identity_json, "
                              "'$.isrc'))")
            self.conn.execute("CREATE INDEX IF NOT EXISTS idx_tracks_spotify_isrc ON tracks(json_extract(meta_json, "
                              "'$.extra.track_info.isrc'))")
        except sqlite3.Error as e:
            log.warning("could not index the songs' ISRCs, so looking one up is slower: %s", e)
        self.conn.commit()
        self._migrate()
        self.merge_shared_files()

    def _migrate(self) -> None:
        """One-time changes to the index, counted in SQLite's user_version."""
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            # Until October 30 every LRCLIB lookup asked its overloaded /api/get and searched with the whole artist
            # credit. Songs that spent their 10 tries that way get 10 more with the fixed lookup, which found
            # Woh Ladki Jo, Aap Ki Kashish and Just Chill.
            self.conn.execute("UPDATE tracks SET lyrics_tries=0 WHERE lyrics_state='none' AND lyrics_tries >= 10")
            self.conn.execute("PRAGMA user_version=1")
            self.conn.commit()

    # -- dedup -----------------------------------------------------------------------------

    def find_archived(self, artist: str, title: str, duration_ms: int, uri: str | None = None,
                      tolerance_ms: int = 2000, isrc: str | None = None) -> sqlite3.Row | None:
        """Best existing copy of this song, matched by source uri or one of its aliases, by ISRC, or by
        normalized artist/title + duration."""
        if uri:
            row = self.conn.execute(
                "SELECT * FROM tracks WHERE source_uri=? ORDER BY id DESC LIMIT 1", (uri,)).fetchone()
            if row is None:
                row = self.conn.execute(
                    "SELECT t.* FROM aliases a JOIN tracks t ON t.id = a.track_id WHERE a.uri=?", (uri,)).fetchone()
            if row:
                return row
        row = self.find_isrc(isrc)
        if row:
            return row
        rows = self.conn.execute(
            "SELECT * FROM tracks WHERE artist_norm=? AND title_norm=?", (norm(artist), norm(title))).fetchall()
        best = None
        for r in rows:
            if r["duration_ms"] and abs(int(r["duration_ms"]) - int(duration_ms)) <= tolerance_ms:
                if best is None or tier_rank(r["quality_tier"]) > tier_rank(best["quality_tier"]):
                    best = r
        return best

    def find_isrc(self, isrc: str | None) -> sqlite3.Row | None:
        """The newest song with this ISRC, from its identity or from Spotify's track details."""
        if not isrc:
            return None
        return self.conn.execute(
            "SELECT * FROM tracks WHERE json_extract(identity_json, '$.isrc') = ? "
            "OR json_extract(meta_json, '$.extra.track_info.isrc') = ? ORDER BY id DESC LIMIT 1",
            (isrc, isrc)).fetchone()

    def add_track(self, **fields) -> int:
        """Add a song to `tracks` from `fields` and return its id. It sets `artist_norm` and `title_norm` with
        `norm`, and stores a dict or list in `meta_json` as JSON."""
        fields.setdefault("created_at", dt.datetime.now(dt.timezone.utc).isoformat())
        fields["artist_norm"] = norm(fields.get("artist", ""))
        fields["title_norm"] = norm(fields.get("title", ""))
        if isinstance(fields.get("meta_json"), (dict, list)):
            fields["meta_json"] = json.dumps(fields["meta_json"], ensure_ascii=False)
        cols = ", ".join(fields)
        qs = ", ".join("?" for _ in fields)
        cur = self.conn.execute(f"INSERT INTO tracks ({cols}) VALUES ({qs})", list(fields.values()))
        self.conn.commit()
        return int(cur.lastrowid)

    def replace_track(self, old_id: int, **fields) -> int:
        """Swap the song in row `old_id` for a new one from `fields` and return its id. The new row gets the old
        one's aliases, plus the old `source_uri` when it differs."""
        old = self.conn.execute("SELECT source_uri FROM tracks WHERE id=?", (old_id,)).fetchone()
        self.conn.execute("DELETE FROM tracks WHERE id=?", (old_id,))
        new_id = self.add_track(**fields)
        self.conn.execute("UPDATE aliases SET track_id=? WHERE track_id=?", (new_id, old_id))
        if old and old["source_uri"] and old["source_uri"] != fields.get("source_uri"):
            self.add_alias(old["source_uri"], new_id)
        self.conn.commit()
        return new_id

    # -- one song, several player ids ------------------------------------------------------

    def find_recording(self, recording_id: str, isrc: str, exclude_id: int | None = None) -> sqlite3.Row | None:
        """A library song that is the same recording: the same MusicBrainz recording, or else the same ISRC."""
        for path, value in (("$.mb_recording_id", recording_id), ("$.isrc", isrc)):
            if value:
                row = self.conn.execute(
                    "SELECT * FROM tracks WHERE state='library' AND id IS NOT ? AND json_extract(identity_json, ?) = ? "
                    "ORDER BY id LIMIT 1", (exclude_id, path, value)).fetchone()
                if row:
                    return row
        return None

    def add_alias(self, uri: str, track_id: int) -> None:
        """Record `uri` as another player id for the song in row `track_id`, so `find_archived` finds that song by it
        too. An empty `uri` does nothing."""
        if uri:
            self.conn.execute("INSERT OR REPLACE INTO aliases (uri, track_id) VALUES (?, ?)", (uri, track_id))
            self.conn.commit()

    def merge_shared_files(self) -> int:
        """Library rows of the same recording that share one file are one song filed twice, from an album and its
        single say, before duplicates were caught at filing. Keep the newest row, whose take wrote the file, with
        the others' player ids as its aliases. Rows that aren't known to be the same recording stay."""
        merged = 0
        groups = self.conn.execute(
            "SELECT file_path FROM tracks WHERE state='library' AND file_path IS NOT NULL "
            "GROUP BY file_path HAVING COUNT(*) > 1").fetchall()
        for (file_path,) in groups:
            rows = self.conn.execute(
                "SELECT id, source_uri, artist, title, json_extract(identity_json, '$.mb_recording_id') AS rec, "
                "json_extract(identity_json, '$.isrc') AS isrc FROM tracks WHERE file_path=? ORDER BY id",
                (file_path,)).fetchall()
            keep = rows[-1]
            for r in rows[:-1]:
                if not ((r["rec"] and r["rec"] == keep["rec"]) or (r["isrc"] and r["isrc"] == keep["isrc"])):
                    log.warning("%s - %s and %s - %s share %s but may be different recordings; both rows kept",
                                r["artist"], r["title"], keep["artist"], keep["title"], file_path)
                    continue
                if r["source_uri"] and r["source_uri"] != keep["source_uri"]:
                    self.conn.execute("INSERT OR REPLACE INTO aliases (uri, track_id) VALUES (?, ?)",
                                      (r["source_uri"], keep["id"]))
                self.conn.execute("UPDATE aliases SET track_id=? WHERE track_id=?", (keep["id"], r["id"]))
                self.conn.execute("DELETE FROM tracks WHERE id=?", (r["id"],))
                merged += 1
                log.info("merged a duplicate row of %s - %s, which shared its file", keep["artist"], keep["title"])
        if merged:
            self.conn.commit()
        return merged

    # -- take log --------------------------------------------------------------------------

    def log_take(self, **fields) -> int:
        """Add a take to `takes` from `fields` and return its id. It stores a list or tuple in `reasons` as a JSON
        list."""
        if isinstance(fields.get("reasons"), (list, tuple)):
            fields["reasons"] = json.dumps(list(fields["reasons"]))
        cols = ", ".join(fields)
        qs = ", ".join("?" for _ in fields)
        cur = self.conn.execute(f"INSERT INTO takes ({cols}) VALUES ({qs})", list(fields.values()))
        self.conn.commit()
        return int(cur.lastrowid)

    # -- status ----------------------------------------------------------------------------

    def summary(self) -> dict:
        """Song and take counts for the `status` command and the window. The keys are `tracks_inbox`,
        `tracks_library`, `takes_kept`, `takes_discarded` and `takes_skipped`."""
        c = self.conn
        return {
            "tracks_inbox": c.execute("SELECT COUNT(*) FROM tracks WHERE state='inbox'").fetchone()[0],
            "tracks_library": c.execute("SELECT COUNT(*) FROM tracks WHERE state='library'").fetchone()[0],
            "takes_kept": c.execute("SELECT COUNT(*) FROM takes WHERE verdict='keep'").fetchone()[0],
            "takes_discarded": c.execute("SELECT COUNT(*) FROM takes WHERE verdict='discard'").fetchone()[0],
            "takes_skipped": c.execute("SELECT COUNT(*) FROM takes WHERE verdict='skip'").fetchone()[0],
        }

    def recent_takes(self, n: int = 15) -> list[sqlite3.Row]:
        """The last `n` rows of `takes`, newest first."""
        return self.conn.execute("SELECT * FROM takes ORDER BY id DESC LIMIT ?", (n,)).fetchall()

    # -- songs to play again ---------------------------------------------------------------

    @staticmethod
    def retry_key(source_uri: str | None, artist: str, title: str) -> str:
        """The key a song goes by on the list to play again. It's the song's `source_uri` when it has one, or else
        its artist and title through `norm` with `|` between them."""
        return source_uri or f"{norm(artist)}|{norm(title)}"

    def songs_to_play_again(self) -> list[dict]:
        """Songs whose recording was discarded and that the library still doesn't have, last tried first.

        A song counts as saved once its player id or one of its aliases is in the library, or a library song has its
        artist and title as the player showed them. Songs taken off the list stay off."""
        hidden = {r[0] for r in self.conn.execute("SELECT key FROM hidden_retries")}
        uris = ({r[0] for r in self.conn.execute("SELECT source_uri FROM tracks WHERE source_uri IS NOT NULL")}
                | {r[0] for r in self.conn.execute("SELECT uri FROM aliases")})
        names = {(r[0], r[1]) for r in self.conn.execute("SELECT artist_norm, title_norm FROM tracks")}
        songs: dict[str, dict] = {}
        for t in self.conn.execute("SELECT * FROM takes WHERE verdict='discard' ORDER BY started_at DESC, id DESC"):
            key = self.retry_key(t["source_uri"], t["artist"] or "", t["title"] or "")
            if key in songs:
                songs[key]["tries"] += 1
                continue
            if (key in hidden or (t["source_uri"] and t["source_uri"] in uris)
                    or (norm(t["artist"] or ""), norm(t["title"] or "")) in names):
                continue
            try:
                reasons = json.loads(t["reasons"] or "[]")
            except ValueError:
                reasons = []
            songs[key] = {"key": key, "artist": t["artist"] or "", "title": t["title"] or "", "album": t["album"] or "",
                          "source_uri": t["source_uri"] or "", "last_try": t["started_at"] or "", "reasons": reasons,
                          "tries": 1}
        return list(songs.values())

    def missing_track_details(self, limit: int = 200) -> list[str]:
        """Spotify ids of library songs without Spotify's track details (ISRC, numbers), which the bridge couldn't
        read before October 12: its old token expired after an hour."""
        out = []
        for r in self.conn.execute("SELECT source_uri, meta_json FROM tracks WHERE source_uri LIKE 'spotify:track:%'"):
            try:
                extra = (json.loads(r["meta_json"] or "{}").get("extra") or {})
            except ValueError:
                extra = {}
            if not (extra.get("track_info") or {}).get("source"):
                out.append(r["source_uri"])
            if len(out) >= limit:
                break
        return out

    def hide_retry(self, key: str) -> None:
        """Take a song off the list to play again, for good: you skipped it on purpose, say."""
        self.conn.execute("INSERT OR REPLACE INTO hidden_retries (key, hidden_at) VALUES (?, ?)",
                          (key, dt.datetime.now(dt.timezone.utc).isoformat()))
        self.conn.commit()

    # -- albums ---------------------------------------------------------------------------

    def album_rows(self) -> dict[str, sqlite3.Row]:
        """Every row of the `albums` table, keyed by Spotify album uri. A row's `wanted` is your Wanted list choice,
        and its `tracks_json` has the album's songs as Spotify listed them."""
        return {r["uri"]: r for r in self.conn.execute("SELECT * FROM albums")}

    def set_wanted(self, uri: str, wanted: bool | None) -> None:
        """Put an album on the Wanted list by hand (True), take it off (False), or leave it to its count (None)."""
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        value = None if wanted is None else int(bool(wanted))
        self.conn.execute("INSERT INTO albums (uri, wanted, wanted_at) VALUES (?, ?, ?) "
                          "ON CONFLICT(uri) DO UPDATE SET wanted=excluded.wanted, wanted_at=excluded.wanted_at",
                          (uri, value, now))
        self.conn.commit()

    def save_album_tracks(self, uri: str, tracks: list[dict]) -> None:
        """Keep an album's songs as Spotify listed them, so its count holds while Spotify is closed."""
        now = dt.datetime.now(dt.timezone.utc).isoformat()
        self.conn.execute("INSERT INTO albums (uri, tracks_json, tracks_at) VALUES (?, ?, ?) ON CONFLICT(uri) "
                          "DO UPDATE SET tracks_json=excluded.tracks_json, tracks_at=excluded.tracks_at",
                          (uri, json.dumps(tracks, ensure_ascii=False), now))
        self.conn.commit()

    def library_rows(self, only_incomplete: bool = False) -> list[sqlite3.Row]:
        """The library's songs, in order of album artist, album, track number and title. With `only_incomplete`, only
        the ones still missing some metadata."""
        q = "SELECT * FROM tracks WHERE state='library'"
        if only_incomplete:
            q += " AND missing_json IS NOT NULL AND missing_json != '[]'"
        return self.conn.execute(q + " ORDER BY album_artist, album, track_number, title").fetchall()

    def track(self, track_id: int) -> sqlite3.Row | None:
        """The `tracks` row with the id `track_id`, or None when there's no such row."""
        return self.conn.execute("SELECT * FROM tracks WHERE id=?", (track_id,)).fetchone()

    def played_title(self, row) -> str:
        """The title the player showed when the song was recorded. Filing replaces the row's title with
        MusicBrainz's, which can drop words such as Instrumental. Older rows find it in their kept take."""
        return self._played(row, "title")

    def played_artist(self, row) -> str:
        """The artist the player showed when the song was recorded, before MusicBrainz's credit replaced it."""
        return self._played(row, "artist")

    def played_album(self, row) -> str:
        """The album the player showed when the song was recorded, before MusicBrainz's release replaced it."""
        return self._played(row, "album")

    def _played(self, row, field: str) -> str:
        try:
            value = json.loads(row["meta_json"] or "{}").get(f"played_{field}")
        except (TypeError, ValueError, AttributeError):
            value = None
        if value:
            return value
        if row["source_uri"]:
            r = self.conn.execute(f"SELECT {field} FROM takes WHERE source_uri=? AND verdict='keep' ORDER BY id DESC "
                                  "LIMIT 1", (row["source_uri"],)).fetchone()
            if r and r[0]:
                return r[0]
        return ""

    def incomplete_for_retry(self, min_age_days: float = 7.0, limit: int = 10) -> list[sqlite3.Row]:
        """Library songs still missing some metadata, with fewer than 30 lookups and none in the last `min_age_days`
        days. At most `limit` of them, oldest lookup first."""
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=min_age_days)).isoformat()
        return self.conn.execute(
            "SELECT * FROM tracks WHERE state='library' AND missing_json IS NOT NULL AND missing_json != '[]' "
            "AND (last_lookup IS NULL OR last_lookup < ?) AND COALESCE(lookup_tries,0) < 30 "
            "ORDER BY last_lookup LIMIT ?",
            (cutoff, limit)).fetchall()
