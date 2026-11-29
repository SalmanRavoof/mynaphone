# Copyright (C) 2026 Salman Ravoof
# SPDX-License-Identifier: GPL-3.0-or-later
"""Songs of one album that share a title: each one's tags carry a title that tells them apart."""
import json

import mynaphone.postprocess as P
from mynaphone import films, titles
from mynaphone.identify import Identity
from mynaphone.postprocess import PostProcessor
from mynaphone.store import Store
from mynaphone.titles import Titled, shown_titles


def test_the_players_names_tell_a_pair_apart_and_a_song_it_names_the_same_keeps_its_own():
    """Rab Ne Bana Di Jodi: MusicBrainz names both songs Tujh Mein Rab Dikhta Hai."""
    first = Titled(1, "Tujh Mein Rab Dikhta Hai", "Tujh Mein Rab Dikhta Hai", "Roopkumar Rathod")
    second = Titled(2, "Tujh Mein Rab Dikhta Hai", "Tujh Mein Rab Dikhta Hai - II", "Shreya Ghoshal")
    other = Titled(3, "Haule Haule", "Haule Haule", "Sukhwinder Singh")
    assert shown_titles([first, second, other]) == {2: "Tujh Mein Rab Dikhta Hai - II"}
    # titles that differ only in their case are the same title
    kishore = Titled(4, "O saathi Re", "O Saathi Re - Kishore Kumar", "Kishore Kumar")
    asha = Titled(5, "O Saathi Re", "O Saathi Re - Asha Bhosle", "Asha Bhosle")
    assert shown_titles([kishore, asha]) == {4: "O Saathi Re - Kishore Kumar", 5: "O Saathi Re - Asha Bhosle"}


def test_a_pair_the_player_names_alike_takes_its_artists():
    sonu = Titled(1, "Falak Dekhun", "Falak Dekhun", "Sonu Nigam")
    udit = Titled(2, "Falak Dekhun", "Falak Dekhun", "Udit Narayan")
    assert shown_titles([sonu, udit]) == {1: "Falak Dekhun - Sonu Nigam", 2: "Falak Dekhun - Udit Narayan"}
    # the same artist twice, with the player's names alike too: nothing tells them apart, so they keep their own
    assert shown_titles([Titled(1, "Interlude", "Interlude", "X"), Titled(2, "Interlude", "Interlude", "X")]) == {}


def test_a_typed_title_stays():
    typed = Titled(1, "Falak Dekhun", "Falak Dekhun", "Sonu Nigam", typed=True)
    udit = Titled(2, "Falak Dekhun", "Falak Dekhun", "Udit Narayan")
    assert shown_titles([typed, udit]) == {2: "Falak Dekhun - Udit Narayan"}


def test_tags_carry_the_shown_title_and_the_file_keeps_its_own():
    ident = Identity(title="Tujh Mein Rab Dikhta Hai", shown_title="Tujh Mein Rab Dikhta Hai - II")
    assert films.tagged_as(ident).title == "Tujh Mein Rab Dikhta Hai - II"
    assert ident.title == "Tujh Mein Rab Dikhta Hai"
    assert films.tagged_as(Identity(title="Haule Haule")).title == "Haule Haule"


def _song(store, folder, title, played, artist, shown=""):
    ident = {"title": title, "artist": artist, **({"shown_title": shown} if shown else {})}
    return store.add_track(artist=artist, title=shown or title, duration_ms=1, file_path=str(folder / f"{title}.m4a"),
                           state="library", identity_json=json.dumps(ident),
                           meta_json=json.dumps({"played_title": played}))


def test_the_plan_lists_each_song_whose_tags_need_another_title(tmp_config):
    store = Store(tmp_config.paths.db_path)
    film = tmp_config.paths.library_dir / "Soundtracks" / "Garam Masala (2005)"
    sonu = _song(store, film, "Falak Dekhun", "Falak Dekhun", "Sonu Nigam")
    _song(store, film, "Falak Dekhun", "Falak Dekhun", "Udit Narayan")
    _song(store, tmp_config.paths.library_dir / "Artists" / "X" / "Singles", "Falak Dekhun", "Falak Dekhun", "X")
    assert sorted(c.new for c in titles.plan(store)) == ["Falak Dekhun - Sonu Nigam", "Falak Dekhun - Udit Narayan"]
    # a song left alone in its folder goes back to its own title
    lone = tmp_config.paths.library_dir / "Soundtracks" / "Dum (2002)"
    single = _song(store, lone, "Dum", "Dum - Version, 2", "Sonu Nigam", shown="Dum - Version, 2")
    plan = {c.track_id: c for c in titles.plan(store)}
    assert (plan[single].old, plan[single].new) == ("Dum - Version, 2", "Dum")
    assert plan[sonu].new == "Falak Dekhun - Sonu Nigam"


def test_share_titles_retags_and_keeps_a_record(tmp_config, monkeypatch):
    store = Store(tmp_config.paths.db_path)
    pp = PostProcessor(tmp_config, store)
    film = tmp_config.paths.library_dir / "Soundtracks" / "Rab Ne Bana Di Jodi (2008)"
    _song(store, film, "Tujh Mein Rab Dikhta Hai", "Tujh Mein Rab Dikhta Hai", "Roopkumar Rathod")
    second = _song(store, film, "Tujh Mein Rab Dikhta Hai", "Tujh Mein Rab Dikhta Hai - II", "Shreya Ghoshal")

    def refresh(cfg, st, row, lookup, move):
        assert (lookup, move) == (False, False)             # tags only: no lookups, and the file keeps its name
        ident = json.loads(row["identity_json"])
        ident["shown_title"] = "Tujh Mein Rab Dikhta Hai - II"
        st.conn.execute("UPDATE tracks SET identity_json=?, title=? WHERE id=?",
                        (json.dumps(ident), ident["shown_title"], row["id"]))
        return {"path": row["file_path"]}

    monkeypatch.setattr(P, "refresh_track", refresh)
    assert pp.share_titles() == 1
    record = json.loads((tmp_config.paths.db_path.parent / "titles.json").read_text(encoding="utf-8"))
    assert [(r["from"], r["to"]) for r in record] == [("Tujh Mein Rab Dikhta Hai", "Tujh Mein Rab Dikhta Hai - II")]
    assert store.track(second)["title"] == "Tujh Mein Rab Dikhta Hai - II"
    assert pp.share_titles() == 0
