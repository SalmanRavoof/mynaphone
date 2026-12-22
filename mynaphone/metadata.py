# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""Metadata completeness, manual overrides and the shared "refresh one song" routine.

Every library song carries: the identity we found (identity_json), the fields a person typed in
(manual_json, never overwritten by lookups) and the list of fields still missing (missing_json).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
from pathlib import Path

from . import films, genres, identify, lyrics as lyr, titles, tools
from .config import Config
from .identify import Identity
from .library import classify, place, read_kept_tags, resolve_cover, tag, write_lyrics_sidecar
from .store import Store

log = logging.getLogger("mynaphone.metadata")

# field key -> label shown to people. Order = importance.
FIELDS = [
    ("title", "Title"), ("artist", "Artist"), ("album", "Album"), ("album_artist", "Album artist"),
    ("year", "Year"), ("track_number", "Track number"), ("track_total", "Track count"),
    ("disc_number", "Disc number"), ("cover", "Cover art"), ("lyrics", "Lyrics"), ("synced_lyrics", "Synced lyrics"),
    ("composers", "Composer"), ("lyricists", "Lyricist"), ("genres", "Genre"), ("isrc", "ISRC"),
    ("label", "Label"), ("mb_recording_id", "MusicBrainz id"),
]
LABELS = dict(FIELDS)

# fields a person can edit; the rest are lookup-only
EDITABLE = ["title", "artist", "album", "album_artist", "year", "track_number", "track_total",
            "disc_number", "disc_total", "composers", "lyricists", "genres", "isrc", "label", "kind", "instrumental"]
LIST_FIELDS = {"composers", "lyricists", "genres", "artists"}


def missing_fields(ident: Identity, has_cover: bool, lyrics_state: str) -> list[str]:
    """The keys in `FIELDS` a song still lacks, most important first. When `lyrics_state` is `instrumental`, the song
    counts as having its lyrics and lyricist."""
    miss = []
    for key, _ in FIELDS:
        if key == "cover":
            ok = has_cover
        elif key == "lyrics":
            ok = lyrics_state in ("plain", "synced", "instrumental")
        elif key == "synced_lyrics":
            ok = lyrics_state in ("synced", "instrumental")
        elif key == "year":
            ok = bool(ident.year)
        elif key == "lyricists" and lyrics_state == "instrumental":
            ok = True                     # no words, so no lyricist
        else:
            v = getattr(ident, key, None)
            ok = bool(v)
        if not ok:
            miss.append(key)
    return miss


def apply_manual(ident: Identity, manual: dict) -> None:
    """Put the fields you typed in the Library editor, `manual`, onto `ident`, over what the lookups found. It splits
    a list field's text at its semicolons."""
    for k, v in (manual or {}).items():
        if k == "instrumental":
            continue                      # not a tag; refresh_track reads it
        if k == "kind":
            if v == "soundtrack" and not ident.is_soundtrack:
                ident.secondary_types.append("Soundtrack")
            elif v in ("album", "single") and ident.is_soundtrack:
                ident.secondary_types = [t for t in ident.secondary_types if t.lower() != "soundtrack"]
            if v == "single":
                ident.release_type = "single"
            elif v == "album" and ident.release_type == "single":
                ident.release_type = "album"
            continue
        if k in LIST_FIELDS:
            v = [x.strip() for x in str(v).split(";") if x.strip()] if isinstance(v, str) else list(v)
        elif k in ("year", "track_number", "track_total", "disc_number", "disc_total"):
            try:
                v = int(v)
            except (TypeError, ValueError):
                continue
        if hasattr(ident, k):
            setattr(ident, k, v)
    if "year" in (manual or {}) and ident.year and not ident.date.startswith(str(ident.year)):
        ident.date = str(ident.year)


def identity_from_row(row) -> Identity:
    """The `Identity` from a `tracks` row's `identity_json`. The row's own title and artist names fill in empty ones,
    and its album or track number only when the JSON has no such key."""
    ident = Identity()
    try:
        d = json.loads(row["identity_json"] or "{}")
    except Exception:
        d = {}
    for k, v in d.items():
        if hasattr(ident, k):
            setattr(ident, k, v)
    ident.title = ident.title or (row["title"] or "")
    ident.artist = ident.artist or (row["artist"] or "")
    ident.album_artist = ident.album_artist or (row["album_artist"] or "")
    # the row's album and track number are its film's when it's in a film's folder, so they fill in only for an
    # identity that has none of its own
    if "album" not in d:
        ident.album = row["album"] or ""
    if "track_number" not in d:
        ident.track_number = int(row["track_number"] or 0)
    return ident


def tagged_value(ident: dict, key: str):
    """The value a song's tags carry for an identity field: its film's album name, a single's place after its
    film's album, and the title that tells it apart from a song of the same name in its folder, where it has them.
    `ident` is a row's identity_json, read."""
    keys = ("track_number", "track_total", "disc_number", "disc_total")
    if key == "album":
        return ident.get("film_album") or ident.get("album", "")
    if key == "title":
        return ident.get("shown_title") or ident.get("title", "")
    if key in keys and len(ident.get("film_track") or []) == 4:
        return ident["film_track"][keys.index(key)]
    return ident.get(key, "")


def read_file_extras(path: Path) -> tuple[tuple[bytes, str] | None, str]:
    """Cover and lyrics currently embedded in a library file."""
    try:
        from .library import read_extras
        return read_extras(path)
    except Exception as e:
        log.warning("could not read %s: %s", path.name, e)
        return None, ""


def lyrics_state_of(text: str) -> str:
    """`synced` when `text` has a `[` in its first 12 characters as LRC text does, or `plain` for other text. With no
    text at all, it's `none`."""
    if not text:
        return "none"
    return "synced" if "[" in text[:12] else "plain"


def _match_again(cfg: Config, store: Store, row, meta: dict, path: Path, ident: Identity) -> tuple[Identity, str]:
    """Match a filed song afresh, from its file and what the player showed when it was recorded, since the names it
    has now may be the wrong match's. When nothing matches, `ident` stays, unless its title is another song's. Then
    the player's own names replace it, as they do for a new take."""
    played = {"title": store.played_title(row), "artist": store.played_artist(row), "album": store.played_album(row)}
    if not played["title"]:
        return ident, ""
    from_spotify = (row["source_uri"] or "").startswith("spotify:track:")
    extra = meta.get("extra") or {}
    info = extra.get("track_info") or {}
    number = str(info.get("track_number") or (extra.get("track_metadata") or {}).get("album_track_number") or "")
    hints = dict(hint_album="" if identify.looks_like_count(played["album"]) else played["album"],
                 hint_track=int(number) if number.isdigit() else 0, hint_artist=played["artist"],
                 hint_title=played["title"], title_known=from_spotify)
    found, note = identify.lookup_song(cfg.identify.acoustid_key.strip(), str(path), hints, info.get("isrc") or "")
    if found is None:
        if from_spotify and not identify.same_song(played["title"], ident.title):
            return identify.from_tags({**meta, **played, "track_number": hints["hint_track"]}), note
        return ident, note
    if (found.mb_recording_id, found.mb_release_id) == (ident.mb_recording_id, ident.mb_release_id):
        return ident, note                      # the same match, which already has its details
    if identify.same_song(found.title, ident.title) and identify.shares_artist(ident.artist, found.artists):
        # credits found elsewhere, such as JioSaavn's, are the song's own, whichever release it's on
        found.lyricists, found.composers = list(ident.lyricists), list(ident.composers)
        found.credits_from = ident.credits_from
    return found, note


def refresh_track(cfg: Config, store: Store, row, lookup: bool = True, manual: dict | None = None,
                  new_cover: tuple[bytes, str] | None = None, new_lyrics: str | None = None,
                  move: bool = True, rematch: bool = False) -> dict:
    """Re-identify (optional), apply manual edits, re-tag, maybe move, and recompute what's missing.

    A lookup keeps the MusicBrainz recording a song already has and fills in its details. With `rematch`, it finds
    the recording afresh, which is how a song matched to the wrong one gets the right one.

    Returns a summary dict with 'missing', 'path'.
    """
    path = Path(row["file_path"] or "")
    if not path.exists():
        raise FileNotFoundError(path)
    ident = identity_from_row(row)
    manual_all = json.loads(row["manual_json"] or "{}") if "manual_json" in row.keys() else {}
    if manual:
        manual_all.update({k: v for k, v in manual.items() if v not in (None, "")})
        for k, v in list(manual.items()):
            if v in (None, ""):
                manual_all.pop(k, None)
    meta = json.loads(row["meta_json"] or "{}")
    meta.update({"source_uri": row["source_uri"] or "", "quality_tier": row["quality_tier"] or ""})

    note = ""
    if lookup:
        try:
            can_match = bool(cfg.identify.acoustid_key.strip() and tools.fpcalc())
            if can_match and rematch and store.played_title(row):
                ident, note = _match_again(cfg, store, row, meta, path, ident)
            elif can_match and not ident.mb_recording_id:
                hints = dict(hint_album="" if identify.looks_like_count(ident.album) else ident.album,
                             hint_track=ident.track_number, hint_artist=ident.artist, hint_title=ident.title,
                             title_known=(row["source_uri"] or "").startswith("spotify:track:"))
                isrc = ((meta.get("extra") or {}).get("track_info") or {}).get("isrc") or ""
                found, note = identify.lookup_song(cfg.identify.acoustid_key.strip(), str(path), hints, isrc)
                if found is not None:
                    ident = found
            src = row["source_uri"] or ""
            if (not ident.mb_recording_id and src.startswith("youtube:video:")
                    and ident.source in ("youtube", "tags", "none")):
                extra = meta.setdefault("extra", {})
                extra.setdefault("youtube", {}).setdefault("video_id", src.rsplit(":", 1)[-1])
                yt = identify.from_youtube(meta)
                if yt is not None and (yt.artist or yt.album):
                    ident = yt
                    note = note or "YouTube credits and catalogue"
            if ident.mb_recording_id or ident.mb_release_id:
                identify.enrich_from_musicbrainz(ident, cfg.identify.musicbrainz_contact, store.played_artist(row),
                                                 store.played_album(row))
            if not ident.is_soundtrack and identify.looks_like_soundtrack(ident.album, ident.title):
                ident.secondary_types.append("Soundtrack")
            identify.apply_spotify(ident, meta)
        except Exception as e:
            note = f"lookup failed: {e}"
            log.info("refresh lookup failed for %s: %s", path.name, e)
        genres.resolve(ident, row["artist"] or "", (row["duration_ms"] or 0) / 1000.0, cfg)
    # never let a YouTube view count stand as an album, whatever an older capture stored
    if identify.looks_like_count(ident.album):
        ident.album = ""
        ident.release_type = ident.release_type or "single"
    ident.album_credit = ident.album_credit or ident.album_artist      # its own release's, before an edit or its film's
    ident.release_album = ident.release_album or ident.album          # likewise its release's album, before an edit
    apply_manual(ident, manual_all)

    cover, lyrics_text = read_file_extras(path)
    if new_cover:
        cover = new_cover
    if cover is None and lookup:
        cover = resolve_cover(path, ident, meta.get("cover_url") or "")
    if isinstance(manual_all.get("instrumental"), bool):
        instrumental = manual_all["instrumental"]       # set in the Library editor
    else:
        instrumental = (identify.has_no_words(ident, store.played_title(row))
                        or ("lyrics_state" in row.keys() and row["lyrics_state"] == "instrumental"))
    if new_lyrics is not None:
        lyrics_text = new_lyrics
    elif lookup and not instrumental and lyrics_state_of(lyrics_text) != "synced":
        try:
            got = lyr.fetch(ident.title, ident.artist, ident.album, (row["duration_ms"] or 0) / 1000.0)
            if got and got.best and (got.synced or not lyrics_text):
                lyrics_text = got.best
        except Exception:
            pass
    lyr_state = lyrics_state_of(lyrics_text)
    if lyr_state == "none" and instrumental:
        lyr_state = "instrumental"

    kind = manual_all.get("kind") or classify(ident)
    rows = None
    target = path
    if move:
        pl = place(ident)
        if manual_all.get("kind"):
            pl.kind = manual_all["kind"]
            pl = _place_with_kind(ident, manual_all["kind"])
        if pl.kind == "soundtrack":
            # a song gathered in its film's folder stays there
            rows = films.soundtrack_rows(store)
            into = films.folder_for(cfg.paths.library_dir, rows, ident.album, ident.title, ident.year)
            if into is not None:
                pl = films.in_folder(pl, ident, into)
        target = cfg.paths.library_dir / pl.rel_dir / f"{pl.filename}{path.suffix}"
        if target != path and target.exists() and store.conn.execute(
                "SELECT 1 FROM tracks WHERE file_path=? COLLATE NOCASE AND id<>?", (str(target), row["id"])).fetchone():
            note = (note + "; " if note else "") + "not moved, since another song has that file name"
            target = path
    folder = films.film_folder(cfg.paths.library_dir, target)
    if folder is not None and not manual_all.get("album_artist"):
        # a film's songs share one album artist, so a lookup can't give this one its release's again
        rows = films.soundtrack_rows(store) if rows is None else rows
        films.take_album_artist(ident, films.album_artist_for(cfg.paths.library_dir, rows, folder,
                                                              films.credit_from(ident), int(row["id"])))
    film = None
    if folder is not None:
        # and one album name, with a single numbered after the album's songs; outside a film's folder it has its own
        rows = films.soundtrack_rows(store) if rows is None else rows
        film = films.film_tags_for(cfg.paths.library_dir, rows, folder,
                                   films.song_from(ident, manual_all, int(row["id"])))
    films.take_film_tags(ident, film)
    # a song that shares its title with another in its folder carries a title that tells them apart
    ident.shown_title = titles.title_for(store, target.parent,
                                         titles.titled_from(ident, store.played_title(row), manual_all, int(row["id"])))
    # when and how the take was recorded, and its fingerprint, aren't in the index, so the file keeps its own
    kept = read_kept_tags(path)
    ident.acoustid_fingerprint = kept.get("ACOUSTID_FINGERPRINT") or ident.acoustid_fingerprint
    capture = {"source_app": row["source_app"] or "", "source_uri": row["source_uri"] or "",
               "quality_tier": row["quality_tier"] or "",
               "captured_at": kept.get("MYNAPHONE_CAPTURED_AT") or row["created_at"] or "",
               "capture_format": kept.get("MYNAPHONE_CAPTURE_FORMAT", ""), "kind": kind}
    tag(path, films.tagged_as(ident), cover, lyrics_text, capture)
    write_lyrics_sidecar(path, lyrics_text)
    if lyr_state != "synced":
        try:
            path.with_suffix(".lrc").unlink(missing_ok=True)
        except OSError:
            pass

    new_path = path
    if target != path:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            target.unlink()
        path.rename(target)
        lrc = path.with_suffix(".lrc")
        if lrc.exists():
            lrc.rename(target.with_suffix(".lrc"))
        new_path = target
        _prune_empty(path.parent, cfg.paths.library_dir)

    missing = missing_fields(ident, cover is not None, lyr_state)
    shown = films.tagged_as(ident)          # the index lists a song the way its tags name it
    store.conn.execute(
        "UPDATE tracks SET file_path=?, title=?, artist=?, album=?, album_artist=?, track_number=?, lyrics_state=?, "
        "identity_json=?, manual_json=?, missing_json=?, last_lookup=?, lookup_tries=COALESCE(lookup_tries,0)+? "
        "WHERE id=?",
        (str(new_path), shown.title, ident.artist, shown.album, ident.album_artist, shown.track_number, lyr_state,
         json.dumps(ident.to_json(), ensure_ascii=False), json.dumps(manual_all, ensure_ascii=False),
         json.dumps(missing), dt.datetime.now(dt.timezone.utc).isoformat() if lookup else row["last_lookup"],
         1 if lookup else 0, int(row["id"])))
    store.conn.commit()
    return {"missing": missing, "path": str(new_path), "note": note, "ident": ident}


def _place_with_kind(ident: Identity, kind: str):
    from .library import Placement, safe
    num = f"{ident.track_number:02d} " if ident.track_number else ""
    album = safe(ident.album)
    year = ident.year
    album_dir = f"{album} ({year})" if year and kind != "single" else album
    if kind == "unsorted" or (not ident.artist.strip() and not ident.album_artist.strip()):
        return Placement("unsorted", Path("Unsorted"), safe(ident.title))
    if kind == "soundtrack":
        return Placement(kind, Path("Soundtracks") / album_dir, f"{num}{safe(ident.title)}")
    if kind == "compilation":
        return Placement(kind, Path("Artists") / "Various Artists" / album_dir, f"{num}{safe(ident.title)}")
    artist_dir = safe(ident.album_artist or ident.artist)
    if kind == "single":
        return Placement(kind, Path("Artists") / artist_dir / "Singles", safe(ident.title))
    return Placement(kind, Path("Artists") / artist_dir / album_dir, f"{num}{safe(ident.title)}")


def _prune_empty(d: Path, stop: Path) -> None:
    try:
        while d != stop and d.exists() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent
    except OSError:
        pass
