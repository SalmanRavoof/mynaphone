# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""Titles that tell apart the songs of one album that share a name. MusicBrainz calls both of Rab Ne Bana Di Jodi's
versions of Tujh Mein Rab Dikhta Hai just that, where Spotify calls the second "Tujh Mein Rab Dikhta Hai - II", so the
second one's tags take Spotify's name. A song keeps its own title for its file name and its lookups, in
`Identity.title`, and its tags carry `Identity.shown_title` when it has one."""
from __future__ import annotations

import collections
import json
import os
from dataclasses import dataclass
from pathlib import Path

from .store import norm


@dataclass
class Titled:
    """One song's say in the titles of its folder's songs."""
    id: int
    title: str                  # its own title: MusicBrainz's, or one typed in the Library editor
    played: str = ""            # the title the player showed while it recorded
    artist: str = ""
    typed: bool = False         # its title was typed in the Library editor


def _json(text) -> dict:
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def shown_titles(songs: list[Titled]) -> dict[int, str]:
    """The title that each song of one folder carries in its tags, by track id, for the songs whose own title another
    song there has too. Each takes the title the player showed while it recorded, when those titles tell the songs
    apart: Tujh Mein Rab Dikhta Hai's second version becomes "Tujh Mein Rab Dikhta Hai - II", and the first keeps its
    own title, since the player named it the same way. When the player named them alike too, each takes its artist
    after a dash, such as "Falak Dekhun - Sonu Nigam", as long as the artists differ. A typed title stays. Songs
    whose title no other song in the folder has aren't in the result, and neither are songs that keep their own."""
    out: dict[int, str] = {}
    groups: dict[str, list[Titled]] = collections.defaultdict(list)
    for s in songs:
        if s.title.strip():
            groups[s.title.strip().casefold()].append(s)
    for group in groups.values():
        if len(group) < 2:
            continue
        if len({norm(s.played or s.title) for s in group}) == len(group):
            for s in group:
                if not s.typed and s.played.strip() and norm(s.played) != norm(s.title):
                    out[s.id] = s.played.strip()
        elif all(s.artist.strip() for s in group) and len({norm(s.artist) for s in group}) == len(group):
            for s in group:
                if not s.typed:
                    out[s.id] = f"{s.title} - {s.artist}"
    return out


def titled_of(store, row) -> Titled:
    """A library row's say in its folder's titles."""
    ident, typed = _json(row["identity_json"]), _json(row["manual_json"])
    return Titled(int(row["id"]), ident.get("title") or row["title"] or "", store.played_title(row),
                  ident.get("artist") or row["artist"] or "", bool(str(typed.get("title") or "").strip()))


def titled_from(ident, played: str, typed: dict | None, track_id: int) -> Titled:
    """A song's say in its folder's titles, read from its identity while it's filed or refreshed. `typed` is what was
    typed for it in the Library editor."""
    return Titled(track_id, ident.title, played, ident.artist, bool(str((typed or {}).get("title") or "").strip()))


def folder_rows(store, folder: Path) -> list:
    """The library rows of the songs right in `folder`, not in a folder inside it."""
    rows = store.conn.execute("SELECT * FROM tracks WHERE state='library' AND file_path LIKE ?",
                              (str(folder) + os.sep + "%",)).fetchall()
    return [r for r in rows if Path(r["file_path"]).parent == folder]


def title_for(store, folder: Path, own: Titled) -> str:
    """The title a song carries in its tags in `folder`, worked out with the folder's other songs, or "" when it
    carries its own. `own.id` is the song's row, or -1 for a song being filed."""
    peers = [titled_of(store, r) for r in folder_rows(store, folder) if int(r["id"]) != own.id]
    return shown_titles(peers + [own]).get(own.id, "") if peers else ""


def tagged_title(row) -> str:
    """The title a library row's tags carry now."""
    ident = _json(row["identity_json"])
    return ident.get("shown_title") or ident.get("title") or row["title"] or ""


@dataclass
class Retitle:
    """A song whose tags carry another title than its folder gives it. `old` is the title its tags carry now, and
    `new` the one they should."""
    track_id: int
    old: str
    new: str


def plan(store) -> list[Retitle]:
    """The library's songs whose tags carry another title than `shown_titles` gives them, or a shown title they no
    longer need, such as when the other song of their pair left the folder."""
    folders: dict[Path, list] = collections.defaultdict(list)
    for r in store.conn.execute("SELECT * FROM tracks WHERE state='library'").fetchall():
        if r["file_path"]:
            folders[Path(r["file_path"]).parent].append(r)
    out = []
    for rows in folders.values():
        songs = [titled_of(store, r) for r in rows]
        want = shown_titles(songs) if len(songs) > 1 else {}
        for r, s in zip(rows, songs):
            new, old = want.get(s.id, s.title), tagged_title(r)
            if new != old:
                out.append(Retitle(s.id, old, new))
    return out
