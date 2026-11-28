# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
import json
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from mynaphone import tools
from mynaphone.identify import Identity, choose, from_tags, looks_like_soundtrack
from mynaphone.library import classify, file_take, place, safe
from mynaphone.metadata import apply_manual, missing_fields

ACOUSTID = {
    "status": "ok",
    "results": [{
        "id": "acoustid-1", "score": 0.97,
        "recordings": [{
            "id": "rec-1", "title": "Neethanae",
            "artists": [{"id": "ar-1", "name": "A. R. Rahman", "joinphrase": " & "},
                        {"id": "ar-2", "name": "Shreya Ghoshal"}],
            "releasegroups": [{
                "id": "rg-1", "title": "Mersal (Original Motion Picture Soundtrack)", "type": "Album",
                "secondarytypes": ["Soundtrack"], "artists": [{"id": "ar-1", "name": "A. R. Rahman"}],
                "releases": [{
                    "id": "rel-1", "title": "Mersal (Original Motion Picture Soundtrack)",
                    "date": {"year": 2017, "month": 8, "day": 20}, "medium_count": 1,
                    "mediums": [{"position": 1, "track_count": 4,
                                 "tracks": [{"id": "t1", "position": 3, "title": "Neethanae"}]}],
                }],
            }],
        }],
    }],
}


def test_choose_reads_release_track_and_types():
    ident = choose(ACOUSTID, hint_album="Mersal (Original Motion Picture Soundtrack)", hint_title="Neethanae")
    assert ident.source == "acoustid" and ident.score == pytest.approx(0.97)
    assert ident.artist == "A. R. Rahman & Shreya Ghoshal"
    assert ident.album_artist == ident.album_credit == "A. R. Rahman"     # the credit stays when its film's replaces it
    assert ident.year == 2017 and ident.date == "2017-08-20"
    assert ident.track_number == 3 and ident.track_total == 4 and ident.disc_number == 1
    assert ident.is_soundtrack and ident.release_type == "album"
    assert ident.mb_recording_id == "rec-1" and ident.mb_release_id == "rel-1"


def test_choose_rejects_low_scores():
    bad = json.loads(json.dumps(ACOUSTID))
    bad["results"][0]["score"] = 0.2
    assert choose(bad) is None


def test_an_edition_in_another_script_than_the_album_played_ranks_lower():
    """Harder, Better, Faster, Stronger matched a Japanese pressing of Discovery, ディスカバリ / Discovery."""
    from mynaphone.identify import foreign
    assert foreign("ディスカバリ / Discovery", "Discovery") and foreign("ダフト・パンク", "Daft Punk")
    assert not foreign("Discovery", "ディスカバリー")             # English stays fine for an album shown in Japanese
    assert not foreign("Mañana", "Manana") and not foreign("x", "")
    two = json.loads(json.dumps(ACOUSTID))
    group = two["results"][0]["recordings"][0]["releasegroups"][0]
    group["title"] = "Discovery"
    group["releases"] = [dict(group["releases"][0], id="jp", title="ディスカバリ / Discovery"),
                         dict(group["releases"][0], id="fr", title="Discovery Remastered")]
    assert choose(two, hint_album="Discovery").mb_release_id == "fr"


def test_an_edition_in_another_script_takes_its_albums_own_title_and_artist(monkeypatch):
    import mynaphone.musicbrainz as mb
    from mynaphone.identify import enrich_from_musicbrainz

    def fake_get(path, inc="", timeout=20.0):
        if path.startswith("release/"):
            return {"title": "ディスカバリ / Discovery", "country": "JP", "date": "2001-02-26",
                    "artist-credit": [{"name": "ダフト・パンク",
                                       "artist": {"id": "dp", "name": "Daft Punk", "sort-name": "Daft Punk"}}],
                    "release-group": {"id": "rg", "title": "Discovery", "primary-type": "Album",
                                      "first-release-date": "2001-02-26"},
                    "media": [{"position": 1, "track-count": 14, "tracks": [
                        {"position": 4, "title": "Harder, Better, Faster, Stronger", "recording": {"id": "r"}}]}]}
        return None

    monkeypatch.setattr(mb, "_get", fake_get)
    played = Identity(title="Harder, Better, Faster, Stronger", mb_release_id="jp")
    enrich_from_musicbrainz(played, shown_artist="Daft Punk", shown_album="Discovery")
    assert (played.album, played.album_artist, played.track_number) == ("Discovery", "Daft Punk", 4)
    shown_in_japanese = Identity(title="Harder, Better, Faster, Stronger", mb_release_id="jp")
    enrich_from_musicbrainz(shown_in_japanese, shown_artist="ダフト・パンク", shown_album="ディスカバリー")
    assert (shown_in_japanese.album, shown_in_japanese.album_artist) == ("ディスカバリ / Discovery", "ダフト・パンク")


@pytest.mark.parametrize("album,title,expected", [
    ("Bigil (Original Motion Picture Soundtrack)", "x", True),
    ("Pathu Thala", 'Nee Singam Dhan (From "Pathu Thala")', True),
    ("Vettaiyan OST", "x", True),
    ("Random Album", "Random Song", False),
])
def test_soundtrack_heuristic(album, title, expected):
    assert looks_like_soundtrack(album, title) is expected


def test_from_tags_uses_spotify_extras_and_composer_fallback():
    meta = {
        "title": "Unakaga", "artist": "A.R. Rahman", "album": "Bigil (Original Motion Picture Soundtrack)",
        "album_artist": "A.R. Rahman", "track_number": 2, "source_uri": "spotify:track:1",
        "extra": {"album_info": {"release_date": "2019-09-19", "total_tracks": 5,
                                 "album_type": "album", "label": "Sony"},
                  "track_info": {"isrc": "inx", "explicit": False, "popularity": 55}},
    }
    i = from_tags(meta)
    assert i.source == "spotify" and i.year == 2019 and i.track_total == 5
    assert i.is_soundtrack and i.composers == ["A.R. Rahman"] and i.album_credit == "A.R. Rahman"
    assert i.isrc == "INX" and i.explicit is False and i.popularity == 55 and i.label == "Sony"


def test_view_counts_never_become_albums():
    from mynaphone.identify import looks_like_count
    assert looks_like_count("54M views") and looks_like_count("1.2M likes") and looks_like_count("71M views")
    assert not looks_like_count("Dhoom (Original Motion Picture Soundtrack)") and not looks_like_count("")
    i = from_tags({"title": "Genda Phool", "artist": "Shraddha Pandit", "album": "71M views", "album_artist": "YRF"})
    assert i.album == "" and i.release_type == "single"
    assert classify(i) == "single"


def test_classify_and_place():
    i = Identity(title="Song", artist="Singer", album="Film (Original Motion Picture Soundtrack)",
                 album_artist="Composer", year=2020, track_number=4, secondary_types=["Soundtrack"])
    assert classify(i) == "soundtrack"
    p = place(i)
    assert p.rel_dir == Path("Soundtracks") / "Film (Original Motion Picture Soundtrack) (2020)"
    assert p.filename == "04 Song"

    s = Identity(title="Single Song", artist="Artist", album="Single Song", release_type="single")
    assert classify(s) == "single"
    assert place(s).rel_dir == Path("Artists") / "Artist" / "Singles"

    a = Identity(title="Track", artist="Artist", album="Album", album_artist="Artist", year=1999, track_number=2,
                 disc_number=2, disc_total=2, release_type="album")
    assert classify(a) == "album"
    assert place(a).filename == "2-02 Track"

    va = Identity(title="T", artist="X", album="Hits", album_artist="Various Artists", track_number=1)
    assert classify(va) == "compilation"


def test_safe_filenames():
    assert safe('A: "B" / C?') == "A B C"          # reserved characters dropped, runs of spaces collapsed
    assert safe("   ") == "Unknown"
    assert len(safe("x" * 200)) == 90


def test_safe_names_steer_clear_of_device_names():
    assert [safe(s) for s in ("CON", "aux", "Com1", "LPT9", "Nul.Remix")] == ["CON_", "aux_", "Com1_", "LPT9_",
                                                                             "Nul_.Remix"]
    assert [safe(s) for s in ("Con Air", "Console", "Aux Out", "COM10")] == ["Con Air", "Console", "Aux Out", "COM10"]


def test_find_looks_again_for_a_program_it_missed(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "TOOLS", tmp_path)
    assert tools.find("mynaphone-test-tool") is None
    exe = tmp_path / "bin" / "mynaphone-test-tool.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    assert tools.find("mynaphone-test-tool") == str(exe)


def test_find_follows_a_program_that_setup_tools_moves(tmp_path, monkeypatch):
    """setup-tools unpacks each download in tools/dl before it moves it into place, and --force deletes the old copy
    first."""
    monkeypatch.setattr(tools, "TOOLS", tmp_path)
    monkeypatch.setattr(tools.shutil, "which", lambda name: None)
    unpacked = tmp_path / "dl" / "build" / "bin" / "mynaphone-moving-tool.exe"
    unpacked.parent.mkdir(parents=True)
    unpacked.write_bytes(b"")
    assert tools.find("mynaphone-moving-tool") is None
    placed = tmp_path / "ffmpeg" / "bin" / unpacked.name
    placed.parent.mkdir(parents=True)
    unpacked.replace(placed)
    assert tools.find("mynaphone-moving-tool") == str(placed)
    placed.unlink()
    assert tools.find("mynaphone-moving-tool") is None


def test_missing_fields_and_manual_overrides():
    i = Identity(title="T", artist="A", album="B", album_artist="A", year=2001, track_number=1, track_total=10,
                 disc_number=1, composers=["C"], lyricists=["L"], genres=["pop"], isrc="x", label="lab",
                 mb_recording_id="m")
    assert missing_fields(i, has_cover=True, lyrics_state="synced") == []
    assert set(missing_fields(i, has_cover=False, lyrics_state="plain")) == {"cover", "synced_lyrics"}
    assert "lyrics" in missing_fields(i, True, "none")
    apply_manual(i, {"composers": "X; Y", "year": "2005", "track_number": "7", "kind": "soundtrack"})
    assert i.composers == ["X", "Y"] and i.year == 2005 and i.track_number == 7 and i.is_soundtrack
    apply_manual(i, {"kind": "album"})
    assert not i.is_soundtrack


@pytest.mark.skipif(tools.ffmpeg() is None, reason="ffmpeg not installed")
def test_file_take_encodes_tags_and_places(tmp_path):
    rate = 48000
    t = np.arange(rate * 3) / rate
    x = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    src = tmp_path / "in.flac"
    sf.write(str(src), np.stack([x, x], axis=1), rate, subtype="PCM_16")
    ident = Identity(source="acoustid", title="Song", artist="Singer",
                     album="Film (Original Motion Picture Soundtrack)",
                     album_artist="Composer", year=2020, date="2020-01-02", track_number=1, track_total=6,
                     secondary_types=["Soundtrack"], composers=["Composer"], isrc="INABC", label="Lbl",
                     mb_recording_id="rec", genres=["film"])
    lyrics = "[00:01.00]hello\n[00:02.00]world"
    dst = file_take(src, tmp_path / "lib", ident, "aac", 128, lyrics,
                    {"quality_tier": "high", "source_app": "Spotify.exe"},
                    cover=(b"\xff\xd8\xff" + b"\x00" * 100, "image/jpeg"))
    assert dst == tmp_path / "lib" / "Soundtracks" / "Film (Original Motion Picture Soundtrack) (2020)" / "01 Song.m4a"
    assert dst.with_suffix(".lrc").read_text(encoding="utf-8") == lyrics
    from mutagen.mp4 import MP4
    m = MP4(str(dst))
    assert m["\xa9nam"] == ["Song"] and m["\xa9wrt"] == ["Composer"] and m["trkn"] == [(1, 6)]
    assert m["\xa9gen"] == ["Film"] and m["\xa9lyr"] == [lyrics] and "covr" in m
    assert bytes(m["----:com.apple.iTunes:ISRC"][0]) == b"INABC"
    assert 2.8 < m.info.length < 3.2


@pytest.mark.skipif(tools.ffmpeg() is None, reason="ffmpeg not installed")
@pytest.mark.parametrize("fmt,ext", [("mp3", ".mp3"), ("opus", ".opus")])
def test_file_take_other_formats(tmp_path, fmt, ext):
    from mynaphone.library import read_extras, write_lyrics
    rate = 48000
    t = np.arange(rate * 2) / rate
    x = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    src = tmp_path / "in.flac"
    sf.write(str(src), np.stack([x, x], axis=1), rate, subtype="PCM_16")
    ident = Identity(source="spotify", title="Song", artist="Singer", album="Album", album_artist="Singer",
                     year=2021, track_number=2, track_total=9, release_type="album", composers=["C"], isrc="INX")
    lyrics = "[00:01.00]hello\n[00:02.50]world"
    dst = file_take(src, tmp_path / "lib", ident, fmt, 128, lyrics, {"quality_tier": "high"},
                    cover=(b"\x89PNG" + b"\x00" * 64, "image/png"))
    assert dst.suffix == ext and dst.exists()
    cover, text = read_extras(dst)
    assert cover is not None and cover[1] == "image/png" and text == lyrics
    if fmt == "mp3":
        from mutagen.id3 import ID3
        f = ID3(str(dst))
        assert f["TIT2"].text == ["Song"] and f["TRCK"].text == ["2/9"] and f["TSRC"].text == ["INX"]
        assert f.getall("SYLT")[0].text[1] == ("world", 2500)
    else:
        from mutagen.oggopus import OggOpus
        f = OggOpus(str(dst))
        assert f["TITLE"] == ["Song"] and f["TRACKNUMBER"] == ["2"] and f["ISRC"] == ["INX"]
    write_lyrics(dst, "plain words")
    assert read_extras(dst)[1] == "plain words"


def test_lossless_tier_keeps_flac(tmp_path):
    rate = 44100
    x = np.zeros((rate, 2), np.float32)
    src = tmp_path / "in.flac"
    sf.write(str(src), x, rate, subtype="PCM_24")
    ident = Identity(title="S", artist="A", album="S", release_type="single")
    dst = file_take(src, tmp_path / "lib", ident, "aac", 256, "", {"quality_tier": "hifi"}, cover=None)
    assert dst.suffix == ".flac"


YRF_DESC = """Ladies, Beware! Listen to the title track 'Bachna Ae Haseeno'!
► Subscribe Now: https://example.invalid

🎧 Song Credits:
Song: Bachna Ae Haseeno
Music: Vishal and Shekhar
Lyrics: Anvita Dutt Guptan
Singers: Kishore Kumar, Sumeet Kumar, Vishal Dadlani

🎬 Movie Credits:
Movie: Bachna Ae Haseeno
Starring: Ranbir Kapoor, Bipasha Basu
Music: Vishal and Shekhar
Release Date: 15 August 2008
"""
TSERIES_DESC = ("Song - Genda Phool\nFilm - Delhi-6\nSinger - Rekha Bharadwaj, Shraddha Pandit, Sujata Majumdar\n"
                "Lyricist - Prasoon Joshi\nMusic Director - A R Rahman, Rajat Dholakia\n"
                "Artist - Abhishek Bachchan, Sonam Kapoor\nMusic On - T-Series")


def test_video_credits_from_label_descriptions():
    from mynaphone.identify import parse_video_credits
    c = parse_video_credits(YRF_DESC)
    assert c["title"] == "Bachna Ae Haseeno" and c["film"] == "Bachna Ae Haseeno" and c["year"] == 2008
    assert c["singers"] == ["Kishore Kumar", "Sumeet Kumar", "Vishal Dadlani"]
    assert c["composers"] == ["Vishal and Shekhar"] and c["lyricists"] == ["Anvita Dutt Guptan"]
    c = parse_video_credits(TSERIES_DESC)
    assert c["film"] == "Delhi-6" and c["label"] == "T-Series"
    assert c["singers"] == ["Rekha Bharadwaj", "Shraddha Pandit", "Sujata Majumdar"]
    assert c["composers"] == ["A R Rahman", "Rajat Dholakia"] and "actors" not in c
    # the same text with its line breaks collapsed, as a page scrape can deliver it
    assert parse_video_credits(TSERIES_DESC.replace("\n", " "))["film"] == "Delhi-6"
    assert parse_video_credits("Thanks for watching! Subscribe for more.") == {}


def test_clean_video_title():
    from mynaphone.identify import clean_video_title
    assert clean_video_title("A R Rahman : Genda Phool Full Song  | Delhi 6 | Abhishek Bachchan") == "Genda Phool"
    assert clean_video_title("Khuda Jaane (Official Video) | Bachna Ae Haseeno - YouTube") == "Khuda Jaane"
    assert clean_video_title("Dilbara - Lyrical Video") == "Dilbara"


def test_second_fingerprint_fits_short_songs():
    from mynaphone.identify import second_offset
    assert second_offset(240) == 45.0 and second_offset(65) == 45.0      # past a music video's spoken opening
    assert second_offset(46.5) == 15.5                                     # 45 s in left nothing of a 46 s song
    assert second_offset(29) is None


def test_short_song_without_a_match_is_still_filed(monkeypatch):
    """Molaga (45 s) and two other short songs sat in the inbox from 15 October 2026: the second fingerprint started
    45 s in, fpcalc found nothing there, and the error was taken as identification being unavailable."""
    import mynaphone.identify as I
    offsets = []

    def fake_fingerprint(path, offset_s=0.0, length_s=120):
        offsets.append(offset_s)
        if offset_s >= 45.0:
            raise RuntimeError("fpcalc failed: ERROR: Empty fingerprint")
        return 46, "fp"
    monkeypatch.setattr(I, "fingerprint", fake_fingerprint)
    monkeypatch.setattr(I, "acoustid_lookup", lambda key, duration, fp: {"status": "ok", "results": []})
    assert I.lookup_with_retry("key", "Molaga.flac", {}) == (None, "no AcoustID match")
    assert offsets == [0.0, 46 / 3]

    def failing_second(path, offset_s=0.0, length_s=120):
        if offset_s:
            raise RuntimeError("fpcalc failed")
        return 200, "fp"
    monkeypatch.setattr(I, "fingerprint", failing_second)
    assert I.lookup_with_retry("key", "x.flac", {}) == (None, "no AcoustID match")


def test_unidentified_songs_go_to_unsorted():
    i = Identity(title="Some Title", artist="", album="")
    assert classify(i) == "unsorted" and place(i).rel_dir == Path("Unsorted") and place(i).filename == "Some Title"
    from mynaphone.metadata import _place_with_kind
    assert _place_with_kind(i, "single").rel_dir == Path("Unsorted")


def test_singers_shown_as_artist_when_recording_credits_the_composer():
    """MusicBrainz credits Indian film recordings to the music director, while Spotify names the singers."""
    from mynaphone.identify import prefer_vocals
    i = Identity(title="T", artist="A. R. Rahman", artists=["A. R. Rahman"], album_artist="A. R. Rahman",
                 composers=["A. R. Rahman"], vocals=["Sonu Nigam", "Shreya Ghoshal"])
    prefer_vocals(i, "Sonu Nigam, Shreya Ghoshal", ["A. R. Rahman"])
    assert (i.artist == "Sonu Nigam, Shreya Ghoshal" and i.album_artist == "A. R. Rahman"
            and i.composers == ["A. R. Rahman"])
    j = Identity(title="T", artist="Sonu Nigam", artists=["Sonu Nigam"], album_artist="A. R. Rahman",
                 vocals=["Sonu Nigam"])
    prefer_vocals(j, "Sonu Nigam", ["Sonu Nigam"])
    assert j.artist == "Sonu Nigam"


def test_a_bands_singer_is_not_its_artist():
    """Metallica's songs were filed under James Hetfield and Queen's under Brian May and Freddie Mercury: the band
    is both the recording's credit and the album artist, which the old rule took for a music director."""
    from mynaphone.identify import prefer_vocals
    band = Identity(title="Enter Sandman", artist="Metallica", album_artist="Metallica", vocals=["James Hetfield"])
    prefer_vocals(band, "Metallica", ["Metallica"])
    assert band.artist == "Metallica"
    guest = Identity(title="Godzilla", artist="Eminem feat. Juice WRLD", album_artist="Eminem", vocals=["Juice WRLD"])
    prefer_vocals(guest, "Eminem", ["Eminem", "Juice WRLD"])
    assert guest.artist == "Eminem feat. Juice WRLD"
    film = Identity(title="Rote Hue Aate Hai Sab", artist="Laxmikant–Pyarelal", album_artist="Laxmikant–Pyarelal",
                    vocals=["Kishore Kumar", "Kishore Kumar"])
    prefer_vocals(film, "Kishore Kumar", ["Laxmikant–Pyarelal"])
    assert film.artist == "Kishore Kumar"            # once, though MusicBrainz lists him twice
    unknown = Identity(title="T", artist="A. R. Rahman", vocals=["Sonu Nigam"])
    prefer_vocals(unknown)                          # no player artist to go by, so the credit stays
    assert unknown.artist == "A. R. Rahman"


def test_backing_singers_are_kept_apart(monkeypatch):
    """Bowie's “Heroes” was tagged "David Bowie, Tony Visconti": the producer sang backing vocals."""
    import mynaphone.musicbrainz as mb

    def fake_get(path, inc="", timeout=20.0):
        return {"title": "“Heroes”", "artist-credit": [{"name": "David Bowie", "artist": {"id": "b", "name": "Bowie"}}],
                "relations": [
                    {"type": "vocal", "target-type": "artist", "attributes": ["lead vocals"],
                     "artist": {"name": "David Bowie"}},
                    {"type": "vocal", "target-type": "artist", "attributes": ["background vocals"],
                     "artist": {"name": "Tony Visconti"}},
                    {"type": "vocal", "target-type": "artist", "attributes": [], "artist": {"name": "David Bowie"}}]}

    monkeypatch.setattr(mb, "_get", fake_get)
    rec = mb.recording("r")
    assert rec["vocals"] == ["David Bowie"] and rec["backing_vocals"] == ["Tony Visconti"]
    assert rec["artist_names"] == ["David Bowie"]


def test_catalogue_match_rejects_covers():
    from mynaphone.identify import _pick_catalogue_song
    cover = {"title": "Bachna Ae Haseeno", "artists": [{"name": "Arjun Tanwar"}],
             "album": {"name": "Retro Rock & Roll", "id": "c"}, "duration": "3:25"}
    real = {"title": "GENDA PHOOL", "artists": [{"name": "Rekha Bhardwaj"}],
            "album": {"name": "Delhi-6 (Original Motion Picture Soundtrack)", "id": "r"}, "duration": "2:50"}
    singers = ["Kishore Kumar", "Sumeet Kumar", "Vishal Dadlani"]
    assert _pick_catalogue_song([cover], "Bachna Ae Haseeno", "Bachna Ae Haseeno", 201, singers) is None
    assert _pick_catalogue_song([cover], "Bachna Ae Haseeno", "", 201, singers) is None
    assert _pick_catalogue_song([real], "Genda Phool", "Delhi-6", 160, ["Rekha Bharadwaj"])["album"]["id"] == "r"
    assert _pick_catalogue_song([real], "Genda Phool", "", 160, ["Rekha Bharadwaj"])["album"]["id"] == "r"


def test_split_names_keeps_duos_together():
    from mynaphone.identify import same_name, split_names
    assert split_names("Kishore Kumar, Sumeet Kumar & Vishal Dadlani") == [
        "Kishore Kumar", "Sumeet Kumar", "Vishal Dadlani"]
    assert split_names("Vishal and Shekhar") == ["Vishal and Shekhar"]
    assert split_names("Salim-Sulaiman") == ["Salim-Sulaiman"]
    assert split_names("Shreya Ghoshal and Sonu Nigam") == ["Shreya Ghoshal", "Sonu Nigam"]
    assert same_name("Rekha Bhardwaj", "Rekha Bharadwaj") and same_name("Shrradha Pandit", "Shraddha Pandit")
    assert not same_name("Sonu Nigam", "Shreya Ghoshal")


def test_original_year_wins_over_a_reissue():
    """AcoustID matched Wish You Were Here to its 2025 reissue; the album came out in 1975."""
    from mynaphone.identify import prefer_original_year
    i = Identity(year=2025, date="2025-09-12", original_date="1975-09-12")
    prefer_original_year(i)
    assert i.year == 1975 and i.date == "1975-09-12" and i.release_date == "2025-09-12"
    same = Identity(year=1975, date="1975-09-12", original_date="1975-09-12")
    prefer_original_year(same)
    assert same.date == "1975-09-12" and same.release_date == ""
    manual = Identity(year=2025, date="2025", original_date="1975")
    prefer_original_year(manual)
    apply_manual(manual, {"year": "2025"})                     # a typed year still wins
    assert manual.year == 2025


def test_instrumental_choice_in_the_library_editor(tmp_config):
    from mynaphone.metadata import refresh_track
    from mynaphone.store import Store
    rate = 48000
    x = np.zeros(rate, dtype=np.float32)
    path = tmp_config.paths.library_dir / "Track (Instrumental).flac"
    path.parent.mkdir(parents=True)
    sf.write(str(path), np.stack([x, x], axis=1), rate, subtype="PCM_16")
    store = Store(tmp_config.paths.db_path)
    tid = store.add_track(artist="A", title="Theme", album="Score", album_artist="A", duration_ms=1000,
                          file_path=str(path), state="library", meta_json={}, lyrics_state="none")
    res = refresh_track(tmp_config, store, store.track(tid), lookup=False, manual={"instrumental": True}, move=False)
    assert store.track(tid)["lyrics_state"] == "instrumental"
    assert "lyrics" not in res["missing"] and "lyricists" not in res["missing"]
    # the title says Instrumental, but the person says it has vocals
    store.conn.execute("UPDATE tracks SET title='Theme (Instrumental)' WHERE id=?", (tid,))
    res = refresh_track(tmp_config, store, store.track(tid), lookup=False, manual={"instrumental": False}, move=False)
    assert store.track(tid)["lyrics_state"] == "none" and "lyricists" in res["missing"]
    assert json.loads(store.track(tid)["manual_json"])["instrumental"] is False
    refresh_track(tmp_config, store, store.track(tid), lookup=False, manual={"instrumental": ""}, move=False)
    assert "instrumental" not in json.loads(store.track(tid)["manual_json"])


KEPT = {"MYNAPHONE_CAPTURED_AT": "2026-10-06T01:18:59.204381+00:00",
        "MYNAPHONE_CAPTURE_FORMAT": "48000Hz/16bit loopback", "ACOUSTID_FINGERPRINT": "AQADtEmUaEkSRZEGAA"}
ADDED_AT = "2026-10-06T01:25:08.871203+00:00"      # the recorder adds the row once the take is written
needs_ffmpeg = pytest.mark.skipif(tools.ffmpeg() is None, reason="ffmpeg not installed")


def _filed(cfg, tmp_path, fmt, capture, fingerprint="", cover=None):
    """A 2-second song filed in the library as `fmt`, and its row in the index."""
    from mynaphone.store import Store
    rate = 48000
    t = np.arange(rate * 2) / rate
    x = (0.2 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    src = tmp_path / "in.flac"
    sf.write(str(src), np.stack([x, x], axis=1), rate, subtype="PCM_16")
    ident = Identity(source="acoustid", score=0.9, title="Song", artist="Singer", album="Album", album_artist="Singer",
                     year=2021, track_number=2, track_total=9, release_type="album", mb_recording_id="rec-1",
                     acoustid_id="acoustid-1", acoustid_fingerprint=fingerprint)
    dst = file_take(src, cfg.paths.library_dir, ident, fmt, 128, "",
                    dict(capture, source_app="Spotify.exe", quality_tier="high"), cover=cover)
    store = Store(cfg.paths.db_path)
    tid = store.add_track(artist="Singer", title="Song", album="Album", album_artist="Singer", track_number=2,
                          duration_ms=2000, source_app="Spotify.exe", quality_tier="high", file_path=str(dst),
                          state="library", meta_json={}, lyrics_state="none",
                          identity_json=json.dumps(ident.to_json()), created_at=ADDED_AT)
    return store, tid, dst


@pytest.mark.parametrize("fmt", [pytest.param("aac", marks=needs_ffmpeg), "flac",
                                 pytest.param("mp3", marks=needs_ffmpeg), pytest.param("opus", marks=needs_ffmpeg)])
def test_a_retag_keeps_when_and_how_the_song_was_recorded(tmp_config, tmp_path, fmt):
    """A re-tag writes every tag again. The index doesn't have the capture time, the capture format, or the
    fingerprint, so they come from the file."""
    from mutagen import File
    from mutagen.id3 import ID3
    from mutagen.mp4 import MP4

    from mynaphone.library import read_kept_tags
    from mynaphone.metadata import refresh_track
    store, tid, dst = _filed(tmp_config, tmp_path, fmt,
                             {"captured_at": KEPT["MYNAPHONE_CAPTURED_AT"],
                              "capture_format": KEPT["MYNAPHONE_CAPTURE_FORMAT"]},
                             fingerprint=KEPT["ACOUSTID_FINGERPRINT"])
    refresh_track(tmp_config, store, store.track(tid), lookup=False, manual={"album_artist": "Composer"}, move=False)
    assert File(str(dst), easy=True)["albumartist"] == ["Composer"]         # the file was tagged again
    assert read_kept_tags(dst) == KEPT
    # each format keeps them its own way, as iTunes freeform atoms, ID3 TXXX frames, or Vorbis comments
    if fmt == "aac":
        raw = {k: bytes(MP4(str(dst))[f"----:com.apple.iTunes:{k}"][0]).decode() for k in KEPT}
    elif fmt == "mp3":
        raw = {k: ID3(str(dst))[f"TXXX:{k}"].text[0] for k in KEPT}
    else:
        raw = {k: File(str(dst))[k][0] for k in KEPT}
    assert raw == KEPT


def test_a_retag_fills_in_what_the_file_never_had(tmp_config, tmp_path, monkeypatch):
    """A song filed without them gets the time its row was added, and a fingerprint only from a lookup that
    matches it. A fingerprint the file has stays."""
    import mynaphone.metadata as md
    from mynaphone.library import read_kept_tags
    store, tid, dst = _filed(tmp_config, tmp_path, "flac", {})
    assert read_kept_tags(dst) == {}
    md.refresh_track(tmp_config, store, store.track(tid), lookup=False, move=False)
    assert read_kept_tags(dst) == {"MYNAPHONE_CAPTURED_AT": ADDED_AT}

    # the weekly retry finds the song by its fingerprint. The first match gives the file one, and the next leaves it
    fingerprints = ["AQADfirst", "AQADsecond"]
    monkeypatch.setattr(md.identify, "lookup_with_retry", lambda key, path, hints: (
        Identity(source="acoustid", score=0.9, title="Song", artist="Singer", album="Album", album_artist="Singer",
                 acoustid_id="acoustid-1", acoustid_fingerprint=fingerprints.pop(0)), ""))
    monkeypatch.setattr(md.tools, "fpcalc", lambda: "fpcalc.exe")
    monkeypatch.setattr(md.genres, "resolve", lambda *a, **k: None)
    monkeypatch.setattr(md.lyr, "fetch", lambda *a, **k: None)
    monkeypatch.setattr(md, "resolve_cover", lambda *a, **k: None)
    tmp_config.identify.acoustid_key = "key"
    store.conn.execute("UPDATE tracks SET identity_json='{}' WHERE id=?", (tid,))    # no MusicBrainz id yet
    md.refresh_track(tmp_config, store, store.track(tid), lookup=True, move=False)
    assert read_kept_tags(dst) == {"MYNAPHONE_CAPTURED_AT": ADDED_AT, "ACOUSTID_FINGERPRINT": "AQADfirst"}
    md.refresh_track(tmp_config, store, store.track(tid), lookup=True, move=False)
    assert not fingerprints                                                  # it was looked up again
    assert read_kept_tags(dst) == {"MYNAPHONE_CAPTURED_AT": ADDED_AT, "ACOUSTID_FINGERPRINT": "AQADfirst"}


@needs_ffmpeg
@pytest.mark.parametrize("mime", ["image/jpeg", "image/png"])
def test_a_retag_keeps_the_covers_picture_type(tmp_config, tmp_path, mime):
    """A re-tag read an M4A cover's type flag the wrong way round, so each one swapped JPEG and PNG. The picture's
    own bytes decide now, and that also puts back a flag an earlier re-tag swapped."""
    from mutagen.mp4 import MP4, MP4Cover

    from mynaphone.metadata import refresh_track
    data = (b"\xff\xd8\xff" if mime == "image/jpeg" else b"\x89PNG") + b"\x00" * 64
    right, wrong = ((MP4Cover.FORMAT_JPEG, MP4Cover.FORMAT_PNG) if mime == "image/jpeg"
                    else (MP4Cover.FORMAT_PNG, MP4Cover.FORMAT_JPEG))
    store, tid, dst = _filed(tmp_config, tmp_path, "aac", {}, cover=(data, mime))
    for _ in range(2):
        refresh_track(tmp_config, store, store.track(tid), lookup=False, move=False)
        assert MP4(str(dst))["covr"][0].imageformat == right
    f = MP4(str(dst))
    f["covr"] = [MP4Cover(data, wrong)]                  # the flag an odd number of the old re-tags left
    f.save()
    refresh_track(tmp_config, store, store.track(tid), lookup=False, move=False)
    cover = MP4(str(dst))["covr"][0]
    assert cover.imageformat == right and bytes(cover) == data
