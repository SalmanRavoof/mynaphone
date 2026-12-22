# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""Identify a captured file: Chromaprint fingerprint -> AcoustID -> best MusicBrainz release.

AcoustID's lookup with the release/track metadata is enough to get the canonical title, artist,
album, year, track and disc numbers and the release-group type (soundtrack, single...) without a
separate MusicBrainz call. When AcoustID knows nothing (common for Indian film music), the caller
falls back to the provisional Spotify tags.
"""
from __future__ import annotations

import difflib
import json
import logging
import re
import subprocess
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from . import tools
from .store import norm

log = logging.getLogger("mynaphone.identify")

ACOUSTID_URL = "https://api.acoustid.org/v2/lookup"
USER_AGENT = "mynaphone/0.1"


@dataclass
class Identity:
    """What Mynaphone knows about a song. `place` decides the song's folder from it, and `tag` writes the song's tags
    from it. The index keeps it in `identity_json`, all but the fingerprint. `source` names what identified the song,
    such as "acoustid", "spotify", "youtube" or "tags"."""
    source: str = "none"               # acoustid | spotify | tags
    score: float = 0.0
    title: str = ""
    # the title its tags carry when another song in its folder has the same one (titles.shown_titles)
    shown_title: str = ""
    artist: str = ""
    artists: list[str] = field(default_factory=list)
    album: str = ""
    album_artist: str = ""
    album_credit: str = ""              # the album artist its own release credits, before its film's replaces it
    release_album: str = ""             # the album its own release names, before an edit in the Library editor
    film_album: str = ""                # the album name its film's songs share, which its tags carry for its own
    # a single's place after its film's album, [track, tracks, disc, discs], which its tags carry in place of its own
    film_track: list[int] = field(default_factory=list)
    year: int = 0
    date: str = ""
    track_number: int = 0
    track_total: int = 0
    disc_number: int = 0
    disc_total: int = 0
    release_type: str = ""             # album | single | ep | ...
    secondary_types: list[str] = field(default_factory=list)   # soundtrack, compilation, live...
    mb_recording_id: str = ""
    mb_release_id: str = ""
    mb_release_group_id: str = ""
    mb_artist_ids: list[str] = field(default_factory=list)
    mb_album_artist_ids: list[str] = field(default_factory=list)
    acoustid_id: str = ""
    acoustid_fingerprint: str = ""
    # enrichment (MusicBrainz + Spotify)
    artist_sort: str = ""
    album_artist_sort: str = ""
    composers: list[str] = field(default_factory=list)
    lyricists: list[str] = field(default_factory=list)
    vocals: list[str] = field(default_factory=list)
    credit: str = ""                    # the recording's own MusicBrainz artist credit, before singers replace it
    credits_from: str = ""              # where lyricist or composer came from when MusicBrainz had none
    performers: list[str] = field(default_factory=list)
    producers: list[str] = field(default_factory=list)
    isrc: str = ""
    genres: list[str] = field(default_factory=list)
    label: str = ""
    catalog: str = ""
    barcode: str = ""
    country: str = ""
    status: str = ""
    original_date: str = ""
    release_date: str = ""          # the matched edition's own date, when the original year replaced it
    language: str = ""
    media_format: str = ""
    explicit: bool | None = None
    popularity: int | None = None
    copyright: str = ""
    spotify_track_uri: str = ""
    spotify_album_uri: str = ""
    spotify_artist_uris: list[str] = field(default_factory=list)
    spotify_label: str = ""
    spotify_release_date: str = ""

    @property
    def is_soundtrack(self) -> bool:
        """True when one of `secondary_types` is "Soundtrack", whatever its case."""
        return any(t.lower() == "soundtrack" for t in self.secondary_types)

    def to_json(self) -> dict:
        """The identity's fields as a dict, all but `acoustid_fingerprint`, for the index to store as
        `identity_json`. `tag` writes the fingerprint into the song's file."""
        return {k: v for k, v in self.__dict__.items() if k != "acoustid_fingerprint"}


class ToolMissing(RuntimeError):
    """The error for a missing `fpcalc`, or for a missing `ffmpeg` when a fingerprint starts further into the
    recording. When `fpcalc` is missing and the `acoustid_key` setting has a key, `PostProcessor` leaves the take in
    the inbox and tries it again later. Each wait is twice the last, up to an hour."""
    pass


COUNT_RE = re.compile(r"\b\d[\d.,]*\s*[KMB]?\s*(views?|likes?|subscribers?)\b", re.I)


def looks_like_count(text: str) -> bool:
    """True for YouTube byline fragments such as '54M views' that must never become an album name."""
    return bool(text) and bool(COUNT_RE.search(text) or re.fullmatch(r"\s*\d[\d.,]*\s*[KMB]?\s*", text))


def fingerprint(path: str, offset_s: float = 0.0, length_s: int = 120) -> tuple[int, str]:
    """Chromaprint fingerprint of `length_s` seconds starting at `offset_s`.

    A music video often opens with dialogue, so a second attempt from the middle of the recording
    matches where the first did not.
    """
    exe = tools.fpcalc()
    if not exe:
        raise ToolMissing("fpcalc not found")
    src = path
    tmp = None
    if offset_s > 0:
        ff = tools.ffmpeg()
        if not ff:
            raise ToolMissing("ffmpeg not found")
        import tempfile
        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.close()
        cut = subprocess.run([ff, "-y", "-hide_banner", "-loglevel", "error", "-ss", str(offset_s), "-t", str(length_s),
                              "-i", path, "-vn", tmp.name], capture_output=True, text=True, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if cut.returncode != 0:
            raise RuntimeError(f"ffmpeg cut failed: {cut.stderr.strip()[:200]}")
        src = tmp.name
    try:
        out = subprocess.run([exe, "-json", "-length", str(length_s), src], capture_output=True, text=True, timeout=120,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        if tmp is not None:
            try:
                import os
                os.unlink(tmp.name)
            except OSError:
                pass
    if out.returncode != 0:
        raise RuntimeError(f"fpcalc failed: {out.stderr.strip()[:200]}")
    d = json.loads(out.stdout)
    duration = int(round(float(d["duration"])))
    if offset_s > 0:
        # AcoustID wants the whole recording's duration, not the window's
        try:
            from mutagen import File as MFile
            info = MFile(path)
            if info is not None and getattr(info, "info", None) is not None:
                duration = int(round(info.info.length))
        except Exception:
            pass
    return duration, d["fingerprint"]


def second_offset(duration_s: float) -> float | None:
    """Where the second fingerprint starts: 45 s in, past a music video's spoken opening, or a third of the way
    into a shorter recording. 45 s in on a 45 s song left nothing to fingerprint, and the error held the song in
    the inbox for good. None when the recording is too short for a second try."""
    if duration_s >= 45.0 + 20.0:
        return 45.0
    return duration_s / 3 if duration_s >= 30.0 else None


def lookup_song(key: str, path: str, hints: dict, isrc: str = "") -> tuple[Identity | None, str]:
    """Identify the recording at `path` by its fingerprint, with `isrc`, the player's code for the exact recording,
    to settle which one it is. Different mixes of a song often share a fingerprint, so AcoustID alone filed the
    Levitating you played as its Don Diablo remix. When AcoustID finds nothing, or only another artist's recording,
    the one MusicBrainz lists under the ISRC is taken. Raises OSError when MusicBrainz can't be reached."""
    from . import musicbrainz as mb
    listed = mb.isrc(isrc) if isrc else []
    hints = {**hints, "recordings": {r["id"] for r in listed}}
    ident, note = lookup_with_retry(key, path, hints)
    if listed and (ident is None or (ident.mb_recording_id not in hints["recordings"]
                                     and not shares_artist(hints.get("hint_artist", ""), ident.artists))):
        exact = choose({"results": [{"score": 1.0, "recordings": listed}]}, **hints)
        if exact is not None:
            exact.acoustid_fingerprint = ident.acoustid_fingerprint if ident is not None else ""
            return exact, "matched by its ISRC"
    return ident, note


def lookup_with_retry(key: str, path: str, hints: dict) -> tuple[Identity | None, str]:
    """Fingerprint from the start, then from further in, returning the first confident match."""
    dur, fp = fingerprint(path)
    ident = _lookup(key, dur, fp, hints)
    if ident is not None:
        return ident, ""
    later = second_offset(dur)
    if later is not None:
        try:
            dur, fp = fingerprint(path, later)
        except RuntimeError as e:      # the first fingerprint worked, so the song can be filed without a match
            log.info("no second fingerprint for %s: %s", path, e)
        else:
            ident = _lookup(key, dur, fp, hints)
            if ident is not None:
                return ident, "matched from the middle of the recording"
    return None, "no AcoustID match"


def _lookup(key: str, duration: int, fp: str, hints: dict) -> Identity | None:
    res = acoustid_lookup(key, duration, fp)
    if res.get("status") != "ok":
        raise RuntimeError(f"acoustid: {res.get('error', {}).get('message', res.get('status'))}")
    res["_fingerprint"] = fp
    return choose(res, **hints)


def acoustid_lookup(key: str, duration: int, fp: str, timeout: float = 20.0) -> dict:
    """Ask AcoustID for the matches to the fingerprint `fp` of a song `duration` seconds long, with their recordings
    and releases, and return the JSON reply. `key` is the `acoustid_key` setting."""
    data = urllib.parse.urlencode({
        "client": key, "duration": duration, "fingerprint": fp,
        "meta": "recordings releasegroups releases tracks compress",
    }).encode()
    req = urllib.request.Request(ACOUSTID_URL, data=data, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def _artist_names(credits) -> list[str]:
    names = []
    for a in credits or []:
        n = a.get("name") if isinstance(a, dict) else None
        if n:
            names.append(n)
    return names


def _join_artists(credits) -> str:
    names = _artist_names(credits)
    if not names:
        return ""
    joined = ""
    for a in credits:
        joined += a.get("name", "") + (a.get("joinphrase") or "")
    return joined.strip() or ", ".join(names)


def _scripts(text: str) -> set[str]:
    """The writing systems of the letters in `text`, such as LATIN, KATAKANA or DEVANAGARI, from their Unicode
    names."""
    return {unicodedata.name(ch, "?").split(" ")[0] for ch in text if ch.isalpha()}


def foreign(text: str, played: str) -> bool:
    """True when `text` has letters in a writing system that `played`, the name the player showed, has none of, such
    as a Japanese edition's ディスカバリ / Discovery for the Discovery you played. Latin letters never count, so a
    release in English stays fine for an album the player showed in Japanese."""
    if not text or not played:
        return False
    return bool(_scripts(text) - _scripts(played) - {"LATIN"})


FILM_NAMED_RE = re.compile(r"\bfrom\s+[\"\u201c\u201d'\u2018\u2019]+(.+?)[\"\u201c\u201d'\u2018\u2019]+(?!\w)", re.I)


def _film_named(*texts: str) -> str:
    """The film a song's title or album names, normalized: "karuppu" for 'God Mode - From "Karuppu"', or ""."""
    return next((norm(m.group(1)) for t in texts if (m := FILM_NAMED_RE.search(t or ""))), "")


def _score_release(rel: dict, rg: dict, hint_album: str, hint_track: int, hint_artist: str, film: str = "") -> float:
    s = 0.0
    title = norm(rel.get("title", ""))
    if film and rg.get("type", "").lower() == "album" and re.search(rf"\b{re.escape(film)}\b", title):
        s += 7              # a film's single belongs with its film: God Mode (From "Karuppu") goes in Karuppu
    elif hint_album and title == norm(hint_album):
        s += 5
    elif hint_album and norm(hint_album) in title:
        s += 2
    # an edition titled in another writing system than the album you played, such as a Japanese pressing
    if foreign(rel.get("title", ""), hint_album):
        s -= 4
    if hint_artist and foreign(_join_artists(rg.get("artists")), hint_artist):
        s -= 2
    if rg.get("type", "").lower() == "album":
        s += 1
    if "compilation" in [t.lower() for t in rg.get("secondarytypes", [])]:
        s -= 1.5
    for m in rel.get("mediums", []):
        for t in m.get("tracks", []):
            if hint_track and int(t.get("position", 0)) == hint_track:
                s += 1.5
    if rel.get("date", {}).get("year"):
        s += 0.5
    if hint_artist and any(norm(hint_artist) == norm(a) for a in _artist_names(rg.get("artists"))):
        s += 1
    return s


# What sets one version of a song apart from another. norm() drops brackets, so without these "Levitating" and
# "Levitating (Don Diablo remix)" are the same title.
VERSION_RE = re.compile(r"\b(?:(re-?mix|(?<!original )mix)(?:es|ed)?|(live)|(instrumental)s?|(acoustic|unplugged)|"
                        r"(karaoke)|(nightcore)|(sped[ -]?up)|(slowed)|(drumless)|(demo)|(a ?cappella)|(reprise)|"
                        r"(extended)|(female)|(male))\b", re.I)
VERSION_NAMES = ("remix", "live", "instrumental", "acoustic", "karaoke", "nightcore", "sped up", "slowed",
                 "drumless", "demo", "a cappella", "reprise", "extended", "female", "male")


def versions(*texts: str) -> set[str]:
    """The kinds of version that `texts`, a song's title and album, name: {"remix"} for Prada (Valexus Remix)."""
    return {VERSION_NAMES[m.lastindex - 1] for t in texts for m in VERSION_RE.finditer(t or "")}


def _title_forms(title: str) -> set[str]:
    """`title` as letters and digits alone, whole and in the parts that can stand for it: without its brackets, each
    bracket's text, and each side of a dash or a plus. Spotify's "Guild Wars 2 - Solar Fury" is MusicBrainz's "Solar
    Fury". Guest artists named at the end are left out."""
    plain = unicodedata.normalize("NFKD", title or "").casefold().replace("&", "and")
    plain = re.sub(r"(?<=\S)\s+(?:feat\.?|ft\.?|featuring)\s[^()\[\]]*", " ", plain)
    bare = re.sub(r"\(.*?\)|\[.*?\]", " ", plain)
    parts = [plain, bare, *re.findall(r"[(\[](.*?)[)\]]", plain), *re.split(r"\s[-+\u2013\u2014]\s|:\s", bare)]
    return {f for f in (re.sub(r"[\W_]+", "", re.sub(r"[\u0300-\u036f]", "", p)) for p in parts) if f}


def same_song(a: str, b: str) -> bool:
    """True when two titles can name one song, spelling and version aside. Unknown titles agree with anything."""
    if not (a or "").strip() or not (b or "").strip():
        return True
    for x in _title_forms(a):
        for y in _title_forms(b):
            short, long = sorted((x, y), key=len)
            if x == y or (short in long and len(short) * 2 >= len(long)) or \
                    difflib.SequenceMatcher(None, x, y).ratio() >= 0.7:
                return True
    return False


def shares_artist(shown: str, credited: list[str]) -> bool:
    """True when the player's artist `shown` names one of `credited`, or when either is unknown."""
    names = _names_list(shown)
    return not names or not credited or any(same_name(a, b) for a in names for b in credited)


def choose(result: dict, hint_album: str = "", hint_track: int = 0, hint_artist: str = "", hint_title: str = "",
           min_score: float = 0.5, recordings: set[str] | frozenset = frozenset(),
           title_known: bool = False) -> Identity | None:
    """The highest-ranked release in AcoustID's reply `result` as an `Identity`, or None. It skips matches below
    `min_score`, and a release that agrees with the album, track, artist or title hints ranks higher. One of
    `recordings`, the MusicBrainz ids of the song's ISRC, ranks above the rest, and another version of the song, such
    as a remix or a live take, ranks below them. With `title_known`, the title hint is the song's real name and not a
    video's, so a recording with another name is another song and is skipped, unless the ISRC says otherwise."""
    played = versions(hint_title, hint_album)
    film = _film_named(hint_album, hint_title)
    best: Identity | None = None
    best_rank = -1e9
    for res in result.get("results", []):
        score = float(res.get("score", 0))
        if score < min_score:
            continue
        for rec in res.get("recordings", []) or []:
            rec_title = rec.get("title", "")
            exact = rec.get("id", "") in recordings
            if title_known and not exact and not same_song(hint_title, rec_title):
                continue
            title_bonus = 2.0 if hint_title and norm(rec_title) == norm(hint_title) else 0.0
            title_bonus += 8.0 if exact else 0.0
            if not shares_artist(hint_artist, _artist_names(rec.get("artists"))):
                title_bonus -= 2.0
            for rg in rec.get("releasegroups", []) or []:
                for rel in rg.get("releases", []) or []:
                    # AcoustID leaves out a release's title when it's its group's; read as none, the plain album
                    # never matched the one played, and Radical Optimism lost to Radical Optimism Tour - Singapore
                    rel = {**rel, "title": rel.get("title") or rg.get("title", "")}
                    rank = score * 10 + title_bonus + _score_release(rel, rg, hint_album, hint_track, hint_artist,
                                                                              film)
                    if hint_album and norm(rel["title"]) == norm(hint_album) and not foreign(rel["title"], hint_album):
                        # of one album's editions, the closest name wins: The Wall over The Wall (Film Soundtrack)
                        rank += 1.5 * difflib.SequenceMatcher(None, rel["title"].lower(), hint_album.lower()).ratio()
                    if hint_title:
                        live = "Live" if not exact and "Live" in (rg.get("secondarytypes") or []) else ""
                        found = versions(rec_title, rel["title"], live)
                        rank -= 6.0 * bool(found - played) + 2.0 * bool(played - found)
                    if rank <= best_rank:
                        continue
                    ident = Identity(source="acoustid", score=score, acoustid_id=res.get("id", ""),
                                     acoustid_fingerprint=result.get("_fingerprint", ""))
                    ident.title = rec_title
                    ident.artists = _artist_names(rec.get("artists"))
                    ident.artist = _join_artists(rec.get("artists")) or ", ".join(ident.artists)
                    ident.mb_artist_ids = [a.get("id", "") for a in rec.get("artists", []) or [] if a.get("id")]
                    ident.mb_recording_id = rec.get("id", "")
                    ident.album = rel["title"]
                    ident.release_album = ident.album
                    ident.album_artist = _join_artists(rg.get("artists")) or ident.artist
                    ident.album_credit = ident.album_artist
                    d = rel.get("date") or {}
                    if d.get("year"):
                        ident.year = int(d["year"])
                        ident.date = "-".join(str(d[k]).zfill(2 if k != "year" else 4)
                                              for k in ("year", "month", "day") if d.get(k))
                    ident.release_type = (rg.get("type") or "").lower()
                    ident.secondary_types = [t for t in rg.get("secondarytypes", []) or []]
                    ident.mb_release_id = rel.get("id", "")
                    ident.mb_release_group_id = rg.get("id", "")
                    ident.disc_total = int(rel.get("medium_count", 0) or 0)
                    for m in rel.get("mediums", []) or []:
                        for t in m.get("tracks", []) or []:
                            if norm(t.get("title") or rec_title) == norm(rec_title) or t.get("id") == rec.get("id"):
                                ident.track_number = int(t.get("position", 0) or 0)
                                ident.track_total = int(m.get("track_count", 0) or 0)
                                ident.disc_number = int(m.get("position", 0) or 0)
                    best, best_rank = ident, rank
    return best


SOUNDTRACK_RE = re.compile(
    r"original (motion picture|movie|film|television|tv|series|game)?\s*(soundtrack|score)|"
    r"\b(ost|soundtrack|score|from the (motion picture|movie|film|series))\b|"
    r"\(from [\"“']|music from the|"
    r"\b(original|motion picture) soundtrack\b", re.I)


def looks_like_soundtrack(album: str, title: str = "") -> bool:
    """True when `album` has words that mark a soundtrack, such as OST, Soundtrack, Score or "Music from the", or
    when `album` or `title` has "(From" followed by a quote mark."""
    return bool(SOUNDTRACK_RE.search(album or "")) or bool(re.search(r"\(from [\"“']", title or "", re.I))


INSTRUMENTAL_RE = re.compile(r"\binstrumentals?\b", re.I)


def is_instrumental(title: str, album: str = "") -> bool:
    """True when the title or the album says there are no vocals: 'Kyon Hawa (Instrumental)',
    'Romancing The Legend: Veer-Zaara Instrumental'. Such songs have no lyrics or lyricist to look for."""
    return bool(INSTRUMENTAL_RE.search(title or "") or INSTRUMENTAL_RE.search(album or ""))


SCORE_RE = re.compile(r"\b(original|background|film|motion picture|game)\s+score\b", re.I)


def has_no_words(ident: Identity, *titles: str) -> bool:
    """True when something says the recording has no words: MusicBrainz's "no lyrics" language (zxx), a title or
    album that says Instrumental, or an album that is a film's or a game's score ('Karuppu - Side B [Original
    Score]'). `titles` are other names the song went by: Spotify called it 'Soul Of K3G - Instrumental' where
    MusicBrainz says 'Soul of K3G'."""
    if (ident.language or "").lower() == "zxx":
        return True
    if is_instrumental(ident.title, ident.album) or any(is_instrumental(t) for t in titles if t):
        return True
    return bool(SCORE_RE.search(ident.album or ""))


def from_tags(meta: dict) -> Identity:
    """Build an identity from the capture's provisional (Spotify) metadata."""
    ident = Identity(source="spotify" if meta.get("source_uri") else "tags")
    ident.title = meta.get("title", "")
    ident.artist = meta.get("artist", "")
    ident.artists = ([a.strip() for a in re.split(r",|;|&| feat\.? | ft\.? ", ident.artist) if a.strip()]
                     or [ident.artist])
    ident.album = "" if looks_like_count(meta.get("album", "")) else meta.get("album", "")
    ident.release_album = ident.album
    ident.album_artist = meta.get("album_artist", "") or ident.artist
    ident.album_credit = ident.album_artist
    ident.track_number = int(meta.get("track_number") or 0)
    ident.disc_number = int(meta.get("disc_number") or 0)
    if looks_like_soundtrack(ident.album, ident.title):
        ident.secondary_types = ["Soundtrack"]
    if not ident.album:
        ident.release_type = ident.release_type or "single"
    apply_spotify(ident, meta)
    return ident


def apply_spotify(ident: Identity, meta: dict) -> None:
    """Add the Spotify-only facts (uris, explicit flag, popularity, label, copyright, release date)."""
    ident.spotify_track_uri = meta.get("source_uri", "") or ""
    ident.spotify_album_uri = meta.get("album_uri", "") or ""
    ident.spotify_artist_uris = list(meta.get("artist_uris") or [])
    extra = meta.get("extra") or {}
    info = extra.get("album_info") or {}
    date = info.get("release_date") or ""
    ident.spotify_release_date = date
    if date[:4].isdigit() and not ident.year:
        ident.year = int(date[:4])
        ident.date = date
    if not ident.track_total:
        ident.track_total = int(info.get("total_tracks") or 0)
    if not ident.release_type:
        ident.release_type = (info.get("album_type") or "").lower()
    ident.spotify_label = info.get("label") or ""
    if not ident.label:
        ident.label = ident.spotify_label
    cr = info.get("copyrights") or []
    if cr and not ident.copyright:
        ident.copyright = cr[0]
    md = extra.get("track_metadata") or {}
    # Spotify's player reports where the track sits on its album even when the web API refuses
    for attr, k in (("track_number", "album_track_number"), ("track_total", "album_track_count"),
                    ("disc_number", "album_disc_number"), ("disc_total", "album_disc_count")):
        if not getattr(ident, attr) and str(md.get(k) or "").isdigit():
            setattr(ident, attr, int(md[k]))
    ti = extra.get("track_info") or {}
    if ti.get("explicit") is not None:
        ident.explicit = bool(ti["explicit"])
    elif md.get("is_explicit") is not None:
        ident.explicit = str(md.get("is_explicit")).lower() == "true"
    for src in (ti.get("popularity"), md.get("popularity")):
        try:
            if src not in (None, ""):
                ident.popularity = int(src)
                break
        except (TypeError, ValueError):
            pass
    if ti.get("isrc") and not ident.isrc:
        ident.isrc = str(ti["isrc"]).upper()
    if not ident.track_total and ti.get("track_total"):
        ident.track_total = int(ti["track_total"])
    if not ident.disc_number and ti.get("disc_number"):
        ident.disc_number = int(ti["disc_number"])
    # Indian film music: the soundtrack's album artist is the music director, i.e. the composer
    if (ident.is_soundtrack and not ident.composers and ident.album_artist
            and ident.album_artist.lower() not in ("various artists", "various")):
        ident.composers = [ident.album_artist]


# Keys that labels such as T-Series, YRF, Sony Music India and Zee Music put in video descriptions.
# "Artist" and "Starring" are the actors and are ignored on purpose.
CREDIT_KEYS = [
    ("title", r"song|song name|track|title|song title"),
    ("film", r"film|movie|album|film name|movie name|from the (?:film|movie)"),
    ("singers", r"singers?|vocals?|vocalists?|sung by|singer\(s\)|voice|rendered by"),
    ("lyricists", r"lyrics|lyricist|lyrics by|lyricists|written by|lyric"),
    ("composers", r"music|music director|composer|composed by|music by|music composer|music directors?|composers"),
    ("label", r"music on|label|music label|music partner"),
    ("year", r"release date|released|released on|year|release year"),
]
CREDIT_LINE_RE = re.compile(r"^\W*(?P<key>[A-Za-z][A-Za-z()/ ]{1,30}?)\s*[-:\u2013\u2014]+\s*(?P<val>.+?)\s*$")
_KEY_WORDS = (r"(?:Song|Film|Movie|Album|Singers?|Vocals?|Lyrics|Lyricist|Music Director|Music On|Music|Composer|"
              r"Label|Release Date|Starring|Director|Producer|Artist)")
TITLE_NOISE_RE = re.compile(
    r"\s*[\(\[]?\b(full (?:video|audio|song|hd)?\s*(?:song|video)?|"
    r"official (?:video|audio|music video|lyric video|song)?|"
    r"lyrical(?: video)?|video song|audio song|hd video|4k|hd|hq|"
    r"lyrics?(?: video)?|with lyrics|remastered|visualizer)\b[\)\]]?\s*",
    re.I)


def parse_video_credits(text: str) -> dict:
    """Pull song, film, singers, lyricist, music director, label and year out of a video description.

    Returns {} when the text has no such lines. Lists are already split on commas and ampersands.
    """
    if not text:
        return {}
    if text.count("\n") < 2:
        # a description that reached us with its line breaks collapsed
        text = re.sub(r"\s+(?=" + _KEY_WORDS + r"\s*[-:\u2013\u2014])", "\n", text)
    out: dict = {}
    for line in text.splitlines():
        m = CREDIT_LINE_RE.match(line)
        if not m:
            continue
        key = re.sub(r"\s+", " ", m.group("key")).strip().lower()
        val = m.group("val").strip(" .;,")
        if not val or val.lower() in ("na", "n/a", "-"):
            continue
        for name, pat in CREDIT_KEYS:
            if re.fullmatch(pat, key, re.I) and name not in out:
                out[name] = val
                break
    if not out or ("title" not in out and "film" not in out):
        return {}
    for name in ("singers", "lyricists", "composers"):
        if name in out:
            raw = re.sub(r"\b(?:backing vocals?|chorus|rap)\s*[:\-]\s*", "", out[name], flags=re.I)
            out[name] = split_names(raw)
    if "year" in out:
        y = re.search(r"\b(19|20)\d{2}\b", out["year"])
        out["year"] = int(y.group(0)) if y else 0
        if not out["year"]:
            del out["year"]
    if "label" in out:
        out["label"] = re.split(r",|\|", out["label"])[0].strip()
    return out


def split_names(raw: str) -> list[str]:
    """'Kishore Kumar, Sumeet Kumar & Vishal Dadlani' -> three names; 'Vishal and Shekhar' stays one.

    Composer duos are written with "and", "&" or a hyphen between two first names (Vishal and
    Shekhar, Salim-Sulaiman, Sachin-Jigar), so a separator only splits two full names.
    """
    parts = []
    for chunk in re.split(r",|\||;", raw or ""):
        chunk = chunk.strip(" .")
        if not chunk:
            continue
        halves = re.split(r"\s+(?:and|&)\s+", chunk, maxsplit=1, flags=re.I)
        if len(halves) == 2 and all(len(h.split()) >= 2 for h in halves):
            parts.extend(h.strip(" .") for h in halves)
        else:
            parts.append(chunk)
    return [x for x in parts if x]


def same_name(a: str, b: str) -> bool:
    """True for the same person spelt two ways (Rekha Bhardwaj, Rekha Bharadwaj)."""
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return False
    return na == nb or na in nb or nb in na or difflib.SequenceMatcher(None, na, nb).ratio() >= 0.82


def clean_video_title(title: str) -> str:
    """'A R Rahman : Genda Phool Full Song | Delhi 6 | Abhishek...' -> 'Genda Phool'."""
    t = (title or "").replace(" - YouTube Music", "").replace(" - YouTube", "")
    t = re.split(r"\s*[|\u2022]\s*", t)[0]
    if re.match(r"^[A-Za-z .]{2,40}:\s+\S", t):
        t = re.sub(r"^[^:]{1,40}:\s+", "", t)
    t = TITLE_NOISE_RE.sub(" ", t)
    t = re.sub(r"[\(\[]\s*[\)\]]", "", t)
    t = re.sub(r"\s+", " ", t).strip(" -:|")
    return t or (title or "").strip()


def fetch_video_description(video_id: str, timeout: float = 15.0) -> str:
    """The full description of a public YouTube video, read from the watch page."""
    if not video_id:
        return ""
    req = urllib.request.Request(
        f"https://www.youtube.com/watch?v={urllib.parse.quote(video_id)}&hl=en",
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) " + USER_AGENT,
                 "Accept-Language": "en", "Cookie": "CONSENT=YES+1; SOCS=CAI"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        html = r.read().decode("utf-8", "replace")
    m = re.search(r'"shortDescription":"((?:[^"\\]|\\.)*)"', html)
    if not m:
        return ""
    try:
        return json.loads('"' + m.group(1) + '"')
    except Exception:
        return ""


def _pick_catalogue_song(results: list, title: str, film: str, duration_s: float,
                         singers: list | None = None) -> dict | None:
    """The catalogue song that is the same recording as the video, or None.

    A cover with the same title and a similar length is the usual trap, so a film named in the
    credits must appear in the album name, or the credited singers must appear in the artists.
    """
    want = norm(title)
    want_singers = [x for x in (singers or []) if x]
    for r in results or []:
        got = norm(r.get("title", ""))
        got_base = re.sub(r"\s*\(from .*?\)\s*$", "", got).strip()
        if not got or not (got == want or got_base == want or (len(want) > 8 and (want in got or got in want))):
            continue
        alb = (r.get("album") or {}).get("name") or ""
        if not alb:
            continue
        d = r.get("duration_seconds") or 0
        if not d and r.get("duration") and ":" in str(r["duration"]):
            mm, ss = str(r["duration"]).split(":")[-2:]
            d = int(mm) * 60 + int(ss)
        same_length = bool(duration_s and d and abs(d - duration_s) <= 20)
        same_film = bool(film and (norm(film) in norm(alb) or norm(alb) in norm(film)))
        got_artists = [x for a in (r.get("artists") or []) for x in re.split(r"\s*\|\s*", a.get("name", "")) if x]
        same_singers = bool(want_singers and any(same_name(ws, ga) for ws in want_singers for ga in got_artists))
        if film:
            ok = same_film or (same_length and same_singers)
        elif want_singers:
            ok = same_singers and same_length
        else:
            ok = same_length
        if ok:
            return r
    return None


def from_youtube(meta: dict) -> Identity | None:
    """Identity for a capture made in the browser (needs network).

    Sources, best first: the song credits in the video description (song, film, singers, music
    director, lyricist, label), the YouTube Music catalogue (album, year, track number), then the
    YouTube Music player bar. A channel name is never used as the artist.
    """
    info = (meta.get("extra") or {}).get("youtube") or {}
    vid = info.get("video_id")
    if not vid:
        return None
    try:
        from ytmusicapi import YTMusic
        yt = YTMusic()
        song = yt.get_song(vid)
        vd = (song or {}).get("videoDetails") or {}
        official = (vd.get("musicVideoType") or "") in ("MUSIC_VIDEO_TYPE_OMV", "MUSIC_VIDEO_TYPE_ATV")
        duration_s = float(vd.get("lengthSeconds") or info.get("duration_s") or 0)

        desc = info.get("description") or ""
        if not desc:
            try:
                desc = fetch_video_description(vid)
                info["description"] = desc
            except Exception as e:
                log.info("could not read the video description for %s: %s", vid, e)
        credits = parse_video_credits(desc)
        m = info.get("music") or {}

        ident = Identity(source="youtube")
        page_title = vd.get("title") or info.get("page_title") or meta.get("title", "")
        ident.title = credits.get("title") or (m.get("title") or "") or clean_video_title(page_title)
        film = credits.get("film", "")
        singers = list(credits.get("singers") or [])
        ident.composers = list(credits.get("composers") or [])
        ident.lyricists = list(credits.get("lyricists") or [])
        ident.label = credits.get("label", "")
        if credits.get("year"):
            ident.year = int(credits["year"])

        # catalogue: the watch playlist knows the song behind an official video...
        album_id, album_name, cat_artists, cat_title = None, "", [], ""
        try:
            wp = yt.get_watch_playlist(videoId=vid, limit=1)
            for t in wp.get("tracks", []) or []:
                if t.get("videoId") == vid:
                    if t.get("album") and t["album"].get("id"):
                        album_id, album_name = t["album"]["id"], t["album"].get("name") or ""
                    cat_artists = [a.get("name", "") for a in (t.get("artists") or []) if a.get("name")]
                    cat_title = t.get("title") or ""
                    break
        except Exception as e:
            log.debug("ytmusic watch playlist failed: %s", e)
        # ...and a search finds it for a label upload that only carries credits
        if not album_id and ident.title:
            try:
                q = f"{ident.title} {film}".strip()
                hit = _pick_catalogue_song(yt.search(q, filter="songs", limit=8),
                                           ident.title, film, duration_s, singers)
                if hit:
                    album_id, album_name = hit["album"].get("id"), hit["album"].get("name") or ""
                    cat_artists = (cat_artists
                                   or [a.get("name", "") for a in (hit.get("artists") or []) if a.get("name")])
                    cat_title = cat_title or hit.get("title") or ""
            except Exception as e:
                log.debug("ytmusic search failed: %s", e)
        if album_id:
            try:
                alb = yt.get_album(album_id)
                album_name = alb.get("title") or album_name
                ident.album_artist = ", ".join(a.get("name", "") for a in alb.get("artists", []) or [] if a.get("name"))
                if str(alb.get("year", "")).isdigit():
                    ident.year = int(alb["year"])
                ident.release_type = (alb.get("type") or "").lower()
                ident.track_total = int(alb.get("trackCount") or 0)
                for i, t in enumerate(alb.get("tracks", []) or [], start=1):
                    if t.get("videoId") == vid or norm(t.get("title", "")) == norm(ident.title) \
                       or (cat_title and norm(t.get("title", "")) == norm(cat_title)):
                        ident.track_number = int(t.get("trackNumber") or i)
                        break
            except Exception as e:
                log.debug("ytmusic album failed: %s", e)

        # artist: the singers from the credits, else the catalogue, else an artist channel's own video
        if singers:
            ident.artists = singers
        elif cat_artists and not any(looks_like_count(a) for a in cat_artists):
            # some catalogue credits read "Rekha Bharadwaj | Backing Vocal : ..."; keep the lead name
            ident.artists = [re.split(r"\s*\|\s*", a)[0].strip() for a in cat_artists if a.strip()]
        elif m.get("artist") and not looks_like_count(m["artist"]):
            ident.artists = [m["artist"]]
        elif official and vd.get("author"):
            ident.artists = [a.strip() for a in re.split(r",\s*|\s*&\s*", vd["author"].replace(", &", ","))
                             if a.strip()]
        ident.artist = ", ".join(ident.artists)

        # album: the catalogue's release, else the film named in the credits, else the player bar
        ident.album = album_name or film or ("" if looks_like_count(m.get("album") or "") else (m.get("album") or ""))
        if looks_like_count(ident.album):
            ident.album = ""
        if film or looks_like_soundtrack(ident.album, ident.title):
            ident.secondary_types = ["Soundtrack"]
        if ident.is_soundtrack:
            # a film album is filed under its music director
            if ident.composers:
                ident.album_artist = ", ".join(ident.composers)
            elif ident.album_artist:
                ident.composers = [ident.album_artist]
        ident.album_artist = ident.album_artist or ident.artist
        ident.album_credit = ident.album_artist
        ident.release_album = ident.album
        if not ident.year and str(m.get("year") or info.get("year") or "").isdigit():
            ident.year = int(m.get("year") or info.get("year"))
        if ident.year and not ident.date:
            ident.date = str(ident.year)
        if not ident.album:
            ident.release_type = ident.release_type or "single"
        return ident
    except Exception as e:
        log.info("youtube music lookup failed: %s", e)
        return None


def _names_list(text: str) -> list[str]:
    """The people in an artist credit, as written: "Sonu Nigam, Jayesh Gandhi & Amrita Kak" is three."""
    return [n.strip() for n in re.split(r",|&| and | feat\.? | ft\.? | x ", text or "") if n.strip()]


def _names(text: str) -> set[str]:
    """The people in an artist credit, normalized: "Sonu Nigam, Jayesh Gandhi & Amrita Kak" is three."""
    return {norm(n) for n in re.split(r",|&| and | feat\.? | ft\.? | x ", text or "") if norm(n)}


def prefer_vocals(ident: Identity, shown: str = "", credited: list[str] | None = None) -> None:
    """Show the singers as the artist when the player names one of them and none of the recording's credited artists.

    Indian film releases on MusicBrainz often credit the music director on the recording and name the singers only
    as vocal performers, while Spotify shows the singers. The composer keeps the album-artist and composer tags.
    When the player agrees with the credit, it stays: a band's singer isn't the band (James Hetfield isn't
    Metallica), and a guest on a track isn't its artist. `shown` is the player's artist, `credited` the names in the
    recording's credit. Without the player's artist nothing changes.
    """
    if not ident.vocals:
        return
    player = _names(shown)
    names = {norm(n) for n in credited or [] if norm(n)} | _names(ident.artist)
    if not player or player & names or not player & {norm(v) for v in ident.vocals}:
        return
    if not ident.composers and ident.artist:
        ident.composers = [ident.artist]
    ident.artists = list(dict.fromkeys(ident.vocals))
    ident.artist = ", ".join(ident.artists)


def prefer_original_year(ident: Identity) -> None:
    """Date the song by its album's first release, not by the edition the fingerprint matched.

    AcoustID matched Wish You Were Here to its 2025 reissue; people know it as 1975. The matched
    edition's date stays in release_date. A year typed in the Library editor still wins.
    """
    orig = ident.original_date or ""
    if not orig[:4].isdigit() or (ident.year and int(orig[:4]) >= ident.year):
        return
    ident.release_date = ident.release_date or ident.date
    ident.year = int(orig[:4])
    ident.date = orig


def enrich_from_musicbrainz(ident: Identity, contact: str = "", shown_artist: str = "", shown_album: str = "") -> None:
    """Fill composer/lyricist/singers/ISRC/label/genres/... from MusicBrainz. Best effort. `shown_artist` is the
    artist the player named, which decides whether the singers stand in for the recording's credit. With
    `shown_album`, the album the player named, an edition titled in another writing system gives way to its album's
    own title, and the album artist to the artists' own names: Discovery by Daft Punk, where a Japanese pressing says
    ディスカバリ / Discovery by ダフト・パンク."""
    from . import musicbrainz as mb
    mb.set_contact(contact)
    if ident.mb_release_id:
        rel = mb.release(ident.mb_release_id)
        if rel:
            title, artist = rel["title"], rel["artist"]
            if foreign(title, shown_album) and rel.get("rg_title") and not foreign(rel["rg_title"], shown_album):
                title = rel["rg_title"]
            if foreign(artist, shown_artist or shown_album) and rel.get("artist_own"):
                artist = rel["artist_own"]
            ident.album = title or ident.album
            ident.release_album = title or ident.release_album
            ident.album_artist = artist or ident.album_artist
            ident.album_credit = artist or ident.album_credit
            ident.album_artist_sort = rel["artist_sort"]
            ident.mb_album_artist_ids = rel["artist_ids"]
            ident.date = rel["date"] or ident.date
            if ident.date[:4].isdigit():
                ident.year = int(ident.date[:4])
            ident.country = rel["country"]
            ident.status = rel["status"]
            ident.barcode = rel["barcode"]
            ident.label = rel["label"] or ident.label
            ident.catalog = rel["catalog"]
            ident.original_date = rel["original_date"]
            prefer_original_year(ident)
            ident.release_type = rel["rg_type"] or ident.release_type
            if rel["rg_secondary"]:
                ident.secondary_types = list(dict.fromkeys(ident.secondary_types + rel["rg_secondary"]))
            ident.genres = rel["genres"] or ident.genres
            ident.disc_total = rel["disc_total"] or ident.disc_total
            for m in rel["media"]:
                for t in m["tracks"]:
                    if (ident.mb_recording_id and t["recording_id"] == ident.mb_recording_id) or \
                       (not ident.mb_recording_id and norm(t["title"]) == norm(ident.title)):
                        ident.track_number = t["position"] or ident.track_number
                        ident.track_total = m["track_count"] or ident.track_total
                        ident.disc_number = m["position"] or ident.disc_number
                        ident.media_format = m["format"]
                        if t["artist"]:
                            ident.artist = t["artist"]
    if ident.mb_recording_id:
        rec = mb.recording(ident.mb_recording_id)
        if rec:
            ident.artist = rec["artist"] or ident.artist
            ident.artist_sort = rec["artist_sort"]
            ident.mb_artist_ids = rec["artist_ids"] or ident.mb_artist_ids
            ident.isrc = rec["isrcs"][0] if rec["isrcs"] else ident.isrc
            ident.credit = rec["artist"] or ""
            ident.vocals = list(dict.fromkeys(rec["vocals"]))
            ident.performers = rec["performers"]
            prefer_vocals(ident, shown_artist, rec.get("artist_names"))
            ident.producers = rec["producers"]
            if not ident.genres:
                ident.genres = rec["genres"]
            for wid in rec["works"][:2]:
                w = mb.work(wid)
                if w:
                    ident.composers = list(dict.fromkeys(ident.composers + w["composers"]))
                    ident.lyricists = list(dict.fromkeys(ident.lyricists + w["lyricists"] + w["writers"]))
                    ident.language = w["language"] or ident.language
