# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""Which recording and release a song is matched to. The cases are songs the library had wrong on December 22, 2026."""
import io
import json
import urllib.error
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

import mynaphone.identify as I
import mynaphone.musicbrainz as mb


def rec(rec_id, title, artists, *releases):
    """A recording in AcoustID's shape. Each release is (its title, its group's title, type, secondary types)."""
    groups = []
    for n, (rel_title, rg_title, kind, *secondary) in enumerate(releases):
        rel = {"id": f"{rec_id}-rel{n}", "date": {"year": 2020}}
        if rel_title is not None:
            rel["title"] = rel_title
        groups.append({"id": f"{rec_id}-rg{n}", "title": rg_title, "type": kind, "secondarytypes": secondary,
                       "artists": [{"name": artists[0]}], "releases": [rel]})
    credit = [{"name": a, "joinphrase": ", " if a != artists[-1] else ""} for a in artists]
    return {"id": rec_id, "title": title, "artists": credit, "releasegroups": groups}


def pick(candidates, title, artist, album, **kw):
    kw.setdefault("title_known", True)
    return I.choose({"results": [{"score": 0.99, "id": "a", "recordings": candidates}]},
                    hint_title=title, hint_artist=artist, hint_album=album, **kw)


DON = rec("don", "Levitating (Don Diablo remix)", ["Dua Lipa"],
          ("Levitating (Don Diablo remix)", "Levitating (Don Diablo remix)", "Single"))
DUA = rec("dua", "Levitating", ["Dua Lipa", "DaBaby"], (None, "Levitating", "Single"))


@pytest.mark.parametrize("order", [(DON, DUA), (DUA, DON)])
def test_a_remix_never_stands_in_for_the_song(order):
    assert pick(order, "Levitating (feat. DaBaby)", "Dua Lipa", "Levitating (feat. DaBaby)").mb_recording_id == "dua"


def test_a_remix_you_played_is_filed_as_the_remix():
    plain = rec("plain", "Goosebumps", ["HVME"], (None, "Goosebumps", "Single"))
    remix = rec("remix", "Goosebumps (remix)", ["Travis Scott", "HVME"], (None, "Goosebumps (remix)", "Single"))
    assert pick([plain, remix], "Goosebumps - Remix", "Travis Scott", "Goosebumps (Remix)").mb_recording_id == "remix"


def test_a_live_album_never_stands_in_for_the_studio_song():
    live = rec("live", "Afraid to Shoot Strangers", ["Iron Maiden"],
               ("Live at Donington", "Live at Donington", "Album", "Live"))
    studio = rec("studio", "Afraid to Shoot Strangers", ["Iron Maiden"],
                 ("Fear of the Dark", "Fear of the Dark", "Album"))
    assert pick([live, studio], "Afraid To Shoot Strangers", "Iron Maiden", "From Fear to Eternity"
                ).mb_recording_id == "studio"


def test_another_artists_recording_ranks_below_the_one_you_played():
    dream = rec("dt", "Welcome Home (Sanitarium)", ["Dream Theater"], (None, "Master of Puppets", "Album"))
    metal = rec("met", "Welcome Home (Sanitarium)", ["Metallica"], (None, "Master of Puppets", "Album"))
    assert pick([dream, metal], "Welcome Home (Sanitarium) - Remastered", "Metallica", "Master Of Puppets"
                ).artist == "Metallica"


def test_a_release_named_like_its_group_counts_as_the_album_you_played():
    """AcoustID leaves out a release's title when it's its group's, so the plain album never matched the one played."""
    song = rec("ts", "Training Season", ["Dua Lipa"],
               ("Radical Optimism Tour - Singapore", "Radical Optimism Tour - Singapore", "Album"),
               (None, "Radical Optimism", "Album"))
    assert pick([song], "Training Season", "Dua Lipa", "Radical Optimism").album == "Radical Optimism"


def test_the_closest_edition_of_the_album_wins():
    song = rec("cn", "Comfortably Numb", ["Pink Floyd"], ("The Wall (Film Soundtrack)", "The Wall", "Album"),
               (None, "The Wall", "Album"))
    assert pick([song], "Comfortably Numb", "Pink Floyd", "The Wall").album == "The Wall"


def test_a_films_single_is_filed_with_its_film():
    song = rec("gm", "God Mode", ["Sai Abhyankkar"], (None, "God Mode", "Single"),
               ("Karuppu (Original Motion Picture Soundtrack)", "Karuppu", "Album", "Soundtrack"))
    ident = pick([song], 'God Mode - From "Karuppu"', "Sai Abhyankkar", 'God Mode (From "Karuppu")')
    assert ident.album == "Karuppu (Original Motion Picture Soundtrack)"


HUM = rec("hum", "Rote Hue Aate Hai Sab", ["Kishore Kumar"], (None, "Hum", "Album"))


def test_a_recording_with_another_name_is_another_song():
    played = ("Muqaddar Ka Sikandar", "Kishore Kumar", "Muqaddar Ka Sikandar")
    assert pick([HUM], *played) is None                                     # Spotify's own tags are used instead
    assert pick([HUM], *played, recordings={"hum"}).album == "Hum"          # unless the ISRC says it's this one
    assert pick([HUM], *played, title_known=False).album == "Hum"           # a video's title isn't the song's name


@pytest.mark.parametrize("a,b,same", [
    ("Guild Wars 2 - Solar Fury", "Solar Fury", True),
    ("Yeh Ladka Hai Deewana", "Yeh Ladkaa Hai Deewana", True),
    ("Guess featuring billie eilish", "Guess", True),
    ("Stateside + Zara Larsson", "Stateside", True),
    ("Las Mañanitas", "Las mananitas", True),
    ("", "Anything", True),
    ("Mujhe Neend Na Aaye", "Dil Kho Gaya", False),
    ('Tiger Muthuvel Pandian (From "Jailer 2")', "One Name", False),
])
def test_same_song(a, b, same):
    assert I.same_song(a, b) is same and I.same_song(b, a) is same


@pytest.mark.parametrize("text,found", [
    ("Prada (Valexus Remix)", {"remix"}), ("Touch (Drumless Edition)", {"drumless"}), ("Levitating", set()),
    ("Murder in My Mind (Sped Up)", {"sped up"}), ("Alive II", set()), ("Song (Original Mix)", set()),
    ("Bahut Pyar Karte Hai - Female Version", {"female"}),
])
def test_versions(text, found):
    assert I.versions(text) == found


# -- the ISRC -------------------------------------------------------------------------------

SEARCH = {"recordings": [
    {"id": "alejandro", "title": "Las mañanitas", "isrcs": ["MXF140100365"],
     "artist-credit": [{"name": "Alejandro Fernández", "artist": {"id": "af", "name": "Alejandro Fernández"}}],
     "releases": [{"id": "r1", "title": "Lo esencial de Alejandro Fernández", "date": "2010-05",
                   "artist-credit": [{"name": "Alejandro Fernández", "artist": {"id": "af"}}],
                   "release-group": {"id": "g1", "title": "Lo esencial", "primary-type": "Album",
                                     "secondary-types": ["Compilation"]}},
                  {"id": "r2", "title": "Lo esencial", "release-group": {"id": "g1", "title": "Lo esencial"}}]},
    {"id": "other", "title": "Las mañanitas", "isrcs": ["XXAAA0000001"]}]}


def test_isrc_gives_recordings_in_acoustids_shape(monkeypatch):
    asked = []
    monkeypatch.setattr(mb, "_get", lambda path, inc="": asked.append(path) or SEARCH)
    found = mb.isrc("mx-f14-01-00365")
    assert asked == ["recording?query=isrc:MXF140100365"]
    assert [r["id"] for r in found] == ["alejandro"]                        # the other has another code
    group, = found[0]["releasegroups"]
    assert (group["title"], group["type"], group["secondarytypes"]) == ("Lo esencial", "Album", ["Compilation"])
    assert [r["date"] for r in group["releases"]] == [{"year": 2010, "month": 5}, {}]
    ident = I.choose({"results": [{"score": 1.0, "recordings": found}]}, hint_album="Lo esencial")
    assert (ident.artist, ident.album, ident.mb_artist_ids) == ("Alejandro Fernández", "Lo esencial", ["af"])


@pytest.mark.parametrize("code", ["", "abc", "MXF14010036", 'MXF140100365" OR title:x'])
def test_only_a_real_isrc_is_looked_up(monkeypatch, code):
    monkeypatch.setattr(mb, "_get", lambda *a: pytest.fail("asked MusicBrainz"))
    assert mb.isrc(code) == []


def test_a_code_musicbrainz_doesnt_know(monkeypatch):
    for reply in (None, {}, {"recordings": []}):
        monkeypatch.setattr(mb, "_get", lambda *a, r=reply: r)
        assert mb.isrc("INA091213294") == []


@pytest.fixture
def listed(monkeypatch):
    """The recordings the ISRC lookup finds, and what the fingerprint matches, both set by the test."""
    state = {"isrc": [], "acoustid": []}
    monkeypatch.setattr(mb, "isrc", lambda code: state["isrc"])
    monkeypatch.setattr(I, "fingerprint", lambda path, offset_s=0.0, length_s=120: (200, "fp"))
    monkeypatch.setattr(I, "acoustid_lookup", lambda key, duration, fp: {
        "status": "ok", "results": [{"id": "a", "score": 0.99, "recordings": state["acoustid"]}]})
    return state


def song_hints(title, artist, album):
    return dict(hint_title=title, hint_artist=artist, hint_album=album, hint_track=0, title_known=True)


def test_the_isrc_settles_which_recording_it_is(listed):
    one, two = (rec(i, "Falak Dekhun", [a], (None, "Garam Masala", "Album"))
                for i, a in (("sonu", "Sonu Nigam"), ("udit", "Udit Narayan")))
    listed["acoustid"] = [one, two]
    for i, r in (("sonu", one), ("udit", two)):
        listed["isrc"] = [r]
        found, note = I.lookup_song("key", "x", song_hints("Falak Dekhun", "Pritam", "Garam Masala"), "INXXX0500001")
        assert (found.mb_recording_id, note) == (i, "")


def test_the_isrc_names_a_song_the_fingerprint_got_wrong(listed):
    vicente = rec("vicente", "Las mañanitas", ["Vicente Fernández"], (None, "Las mañanitas", "Album"))
    alejandro = rec("alejandro", "Las mañanitas", ["Alejandro Fernández"], (None, "Lo esencial", "Album"))
    hints = song_hints("Las Mañanitas", "Alejandro Fernández", "Lo Esencial")
    listed["isrc"] = [alejandro]
    for listed["acoustid"] in ([vicente], []):
        found, note = I.lookup_song("key", "x", hints, "MXF140100365")
        assert (found.artist, found.album, note) == ("Alejandro Fernández", "Lo esencial", "matched by its ISRC")


def test_no_isrc_leaves_the_fingerprints_match(listed):
    listed["acoustid"] = [DUA]
    hints = song_hints("Levitating", "Dua Lipa", "Levitating")
    assert I.lookup_song("key", "x", hints)[0].mb_recording_id == "dua"
    assert I.lookup_song("key", "x", hints, "GBAHT2000942")[0].mb_recording_id == "dua"     # MusicBrainz lacks the code


# -- a busy MusicBrainz ---------------------------------------------------------------------

@pytest.fixture
def web(monkeypatch):
    """MusicBrainz's answers in turn: a status to fail with, or a reply. `waits` has the pauses between tries."""
    state = {"answers": [], "waits": []}

    def urlopen(req, timeout=0):
        answer = state["answers"].pop(0)
        if isinstance(answer, int):
            raise urllib.error.HTTPError(req.full_url, answer, "", {}, io.BytesIO())
        return io.BytesIO(json.dumps(answer).encode())
    monkeypatch.setattr(mb.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(mb.time, "sleep", state["waits"].append)
    monkeypatch.setattr(mb, "_last", -1e9)
    return state


def test_a_busy_musicbrainz_is_asked_again(web):
    web["answers"] = [503, 503, 503, {"id": "x"}]
    assert mb._get("recording/x") == {"id": "x"} and web["waits"] == [2.0, 4.0, 8.0]


def test_musicbrainz_errors_that_wont_pass_are_raised_at_once(web):
    for answers, code in (([503] * 4, 503), ([400], 400)):
        web["answers"] = list(answers)
        with pytest.raises(urllib.error.HTTPError) as e:
            mb._get("recording/x")
        assert e.value.code == code and not web["answers"]
    web["answers"] = [404]
    assert mb._get("recording/x") is None


# -- Look up again --------------------------------------------------------------------------

@pytest.fixture
def filed(listed, monkeypatch, tmp_config):
    """Files a song under a wrong match, and looks it up again. MusicBrainz's own details aren't read."""
    import mynaphone.metadata as md
    from mynaphone.library import file_take
    from mynaphone.store import Store
    monkeypatch.setattr(md.tools, "fpcalc", lambda: "fpcalc.exe")
    monkeypatch.setattr(md.identify, "enrich_from_musicbrainz", lambda *a: None)
    monkeypatch.setattr(md.genres, "resolve", lambda *a, **k: None)
    monkeypatch.setattr(md.lyr, "fetch", lambda *a, **k: None)
    monkeypatch.setattr(md, "resolve_cover", lambda *a, **k: None)
    tmp_config.identify.acoustid_key = "key"
    store = Store(tmp_config.paths.db_path)

    def file(name, played, wrong, isrc=""):
        src = tmp_config.paths.inbox_dir / f"{name}.flac"
        sf.write(str(src), np.full((4800, 2), 0.1, np.float32), 48000, subtype="PCM_16")
        ident = I.choose({"results": [{"score": 0.9, "recordings": [wrong]}]})
        path = file_take(src, tmp_config.paths.library_dir, ident, "flac", 0, "", {}, cover=None)
        title, artist, album = played
        return store.add_track(
            artist=ident.artist, title=ident.title, album=ident.album, album_artist=ident.album_artist,
            track_number=0, duration_ms=100, source_app="Spotify.exe", source_uri=f"spotify:track:{name}",
            quality_tier="high", file_path=str(path), state="library", lyrics_state="none",
            meta_json={"played_title": title, "played_artist": artist, "played_album": album,
                       "extra": {"track_info": {"isrc": isrc}}}, identity_json=json.dumps(ident.to_json()))

    def again(tid, **kw):
        res = md.refresh_track(tmp_config, store, store.track(tid), lookup=True, **{"rematch": True, **kw})
        return res, store.track(tid)
    return listed, file, again


def test_look_up_again_replaces_a_wrong_match(filed):
    """The button kept whatever recording a song had, so a wrong one could never be put right from the window."""
    listed, file, again = filed
    tid = file("lev", ("Levitating (feat. DaBaby)", "Dua Lipa", "Levitating (feat. DaBaby)"), DON, "GBAHT2000942")
    listed["acoustid"], listed["isrc"] = [DON, DUA], [DUA]
    assert again(tid, rematch=False)[1]["title"] == "Levitating (Don Diablo remix)"      # the weekly lookup keeps it
    res, row = again(tid)
    assert (row["title"], row["artist"]) == ("Levitating", "Dua Lipa, DaBaby")
    assert "Don Diablo" not in res["path"] and res["path"] == row["file_path"]


def test_look_up_again_uses_spotifys_names_when_only_another_song_matches(filed):
    listed, file, again = filed
    tid = file("mks", ("Muqaddar Ka Sikandar", "Kishore Kumar", "Muqaddar Ka Sikandar"), HUM)
    listed["acoustid"] = [HUM]
    _, row = again(tid)
    assert (row["title"], row["album"]) == ("Muqaddar Ka Sikandar", "Muqaddar Ka Sikandar")


def test_look_up_again_keeps_a_right_match_and_your_edits(filed):
    listed, file, again = filed
    tid = file("dua", ("Levitating", "Dua Lipa", "Levitating"), DUA)
    listed["acoustid"] = []                                                 # AcoustID has nothing this time
    assert again(tid, manual={"title": "Levitating!"})[1]["title"] == "Levitating!"
    listed["acoustid"] = [DUA]
    assert again(tid)[1]["title"] == "Levitating!"


def test_a_move_never_overwrites_another_song(filed):
    listed, file, again = filed
    first = file("one", ("Levitating", "Dua Lipa", "Levitating"), DUA)
    second = file("two", ("Levitating", "Dua Lipa", "Levitating"), DON)
    listed["acoustid"] = [DUA]
    before = again(first)[1]["file_path"]
    res, row = again(second)
    assert row["file_path"] != before and "another song has that file name" in res["note"]
    assert Path(before).exists() and Path(row["file_path"]).exists()
