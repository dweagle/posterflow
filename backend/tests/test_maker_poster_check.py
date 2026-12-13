"""The maker tools' poster check: which titles are told to have a poster on a synced drive already."""


# ---------------------------------------------------------------------------
# API: POST /api/maker-tools/tmdb/poster-check — keyed by tmdb-N, else tvdb-N
# ---------------------------------------------------------------------------


def _seed_drive_posters(test_db, *file_names):
    from datetime import datetime, timezone
    from models.drive import Drive
    from models.poster import Poster
    from util.data.extract import extract_tmdb_id

    test_db.add(Drive(name="CL Drive", drive_id="cl-check", style_type="CL2K", subscribed=True,
                      last_synced=datetime.now(timezone.utc)))
    for name in file_names:
        test_db.add(Poster(drive_id="cl-check", file_name=name, file_path=f"/cl/{name}",
                           tmdb_id=extract_tmdb_id(name)))
    test_db.commit()


def test_poster_check_keys_tmdb_items_by_tmdb_id(client, test_db):
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": 371940, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tmdb-111625": [{"style": "CL2K", "seasons": [1]}]}


def test_poster_check_counts_every_synced_drive_subscribed_or_not(client, test_db):
    # Availability follows the drives the user syncs, not subscription: a group schedule syncs
    # unsubscribed drives and their files are on disk. A drive never synced contributes nothing.
    from datetime import datetime, timezone
    from models.drive import Drive
    from models.poster import Poster

    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")
    now = datetime.now(timezone.utc)
    test_db.add(Drive(name="Group MM", drive_id="mm-group", style_type="MM2K", subscribed=False, last_synced=now))
    test_db.add(Drive(name="Never MM", drive_id="mm-never", style_type="MM2K", subscribed=True, last_synced=None))
    test_db.add(Poster(drive_id="mm-group", file_name="Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 2.jpg",
                       file_path="/mm-group/Dash & Lily (2020) - Season 2.jpg", tmdb_id=111625))
    test_db.add(Poster(drive_id="mm-group", file_name="Popeye the Sailor (1933) - Season 1.jpg",
                       file_path="/mm-group/Popeye the Sailor (1933) - Season 1.jpg"))
    test_db.add(Poster(drive_id="mm-never", file_name="Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 3.jpg",
                       file_path="/mm-never/Dash & Lily (2020) - Season 3.jpg", tmdb_id=111625))
    test_db.commit()

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": 371940, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {
        "tmdb-111625": [{"style": "CL2K", "seasons": [1]}, {"style": "MM2K", "seasons": [2]}],
        "tvdb-78435": [{"style": "MM2K", "seasons": [1]}],
    }


def test_poster_check_matches_a_tvdb_only_show_by_its_tag(client, test_db):
    # A show TMDB doesn't carry: the drive file is tagged {tvdb-N} only, under a different title spelling.
    _seed_drive_posters(test_db, "Educating... (2011) {tvdb-252106}.jpg", "Educating... (2011) {tvdb-252106} - Season 3.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 0, "tvdb_id": 252106, "title": "Educating", "year": "2011", "media_type": "tv"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tvdb-252106": [{"style": "CL2K", "seasons": [3]}]}


def test_poster_check_tvdb_only_show_falls_back_to_title_and_year(client, test_db):
    _seed_drive_posters(test_db, "Popeye the Sailor (1933) - Season 1933.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
    ]})

    assert resp.json() == {"tvdb-78435": [{"style": "CL2K", "seasons": [1933]}]}


def test_poster_check_title_fallback_rejects_a_file_tagged_with_another_tvdb_id(client, test_db):
    _seed_drive_posters(test_db, "Popeye the Sailor (1933) {tvdb-999} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
        {"title": "Custom title with no ids", "year": "", "media_type": "movie"},
    ]})

    assert resp.json() == {}


def test_poster_check_accepts_null_ids_in_the_batch(client, test_db):
    # The pages send an item's ids as-is, so a movie has tvdb_id null and a TheTVDB-only show has
    # tmdb_id null; one such item must not fail the whole batch (every card went blank).
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "tvdb_id": None, "title": "Dash & Lily", "year": "2020", "media_type": "tv"},
        {"tmdb_id": None, "tvdb_id": 78435, "title": "Popeye the Sailor", "year": "1933", "media_type": "tv"},
        {"tmdb_id": None, "tvdb_id": None, "title": "Custom", "year": "", "media_type": "movie"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {"tmdb-111625": [{"style": "CL2K", "seasons": [1]}]}


def test_poster_check_never_attributes_drive_files_to_a_person(client, test_db):
    # TMDB person ids are their own namespace: person 111625 is not the show tagged {tmdb-111625},
    # and the title fallback must not hand a person the movie file with a matching name either.
    _seed_drive_posters(test_db, "Dash & Lily (2020) {tmdb-111625} {tvdb-371940} - Season 1.jpg",
                        "Reservoir Dogs (1992) {tmdb-500}.jpg")

    resp = client.post("/api/maker-tools/tmdb/poster-check", json={"items": [
        {"tmdb_id": 111625, "title": "Dash", "year": "", "media_type": "person"},
        {"tmdb_id": 500, "title": "Reservoir Dogs", "year": "", "media_type": "person"},
    ]})

    assert resp.status_code == 200
    assert resp.json() == {}


# ---------------------------------------------------------------- more of what the check promises


def _seed_drive(test_db, drive_id, style, *file_names, synced=True, custom=False):
    """One more drive, with these files."""
    from datetime import datetime, timezone
    from models.drive import Drive
    from models.poster import Poster
    from util.data.extract import extract_tmdb_id

    test_db.add(Drive(name=drive_id, drive_id=drive_id, style_type=style, is_custom=custom, last_synced=datetime.now(timezone.utc) if synced else None))
    for name in file_names:
        test_db.add(Poster(drive_id=drive_id, file_name=name, file_path=f"/{drive_id}/{name}", tmdb_id=extract_tmdb_id(name)))
    test_db.commit()


def _check(client, *items):
    response = client.post("/api/maker-tools/tmdb/poster-check", json={"items": list(items)})
    assert response.status_code == 200
    return response.json()


def test_poster_check_looks_a_title_up_by_name_without_the_signs_a_file_name_cannot_hold(client, test_db):
    # Files synced before they carried an id are found by title and year, whatever the capitals
    _seed_drive_posters(test_db, "Mission Impossible (1996).jpg", "Face Off (1997).jpg", "lower case (2000).jpg")

    found = _check(client, {"tmdb_id": 954, "title": "Mission: Impossible", "year": "1996", "media_type": "movie"},
                   {"tmdb_id": 754, "title": "Face / Off", "year": "1997", "media_type": "movie"},
                   {"tmdb_id": 1009, "title": "Lower Case", "year": "2000", "media_type": "movie"})

    assert found == {key: [{"style": "CL2K", "seasons": []}] for key in ("tmdb-954", "tmdb-754", "tmdb-1009")}


def test_poster_check_reads_a_season_after_either_dash_in_any_capitals_and_specials_as_season_0(client, test_db):
    _seed_drive_posters(test_db, "Legacy Show (2001) - Season 2.jpg", "Legacy Show (2001) – Season 3.jpg", "Legacy Show (2001) - season 10.jpg",
                        "Legacy Show (2001) - Specials.jpg")

    found = _check(client, {"tmdb_id": 1002, "title": "Legacy Show", "year": "2001", "media_type": "tv"})

    assert found == {"tmdb-1002": [{"style": "CL2K", "seasons": [0, 2, 3, 10]}]}


def test_poster_check_tells_a_show_from_a_movie_of_the_same_number(client, test_db):
    # A show's file has a TVDB tag or a season; an item of no kind takes both, and is told no seasons
    _seed_drive_posters(test_db, "Twin (2010) {tmdb-500}.jpg")
    _seed_drive(test_db, "mm-check", "MM2K", "Twin (2010) {tmdb-500} {tvdb-5}.jpg", "Twin (2010) {tmdb-500} {tvdb-5} - Season 4.jpg")
    asked = {"tmdb_id": 500, "title": "Twin", "year": "2010"}

    assert _check(client, {**asked, "media_type": "movie"}) == {"tmdb-500": [{"style": "CL2K", "seasons": []}]}
    assert _check(client, {**asked, "media_type": "tv"}) == {"tmdb-500": [{"style": "MM2K", "seasons": [4]}]}
    assert _check(client, {**asked, "media_type": ""}) == {"tmdb-500": [{"style": "CL2K", "seasons": []}, {"style": "MM2K", "seasons": []}]}


def test_poster_check_passes_over_a_poster_of_another_year_or_tagged_as_another_title(client, test_db):
    _seed_drive_posters(test_db, "Dune (2021) {tmdb-438631}.jpg", "Tagged Other (2005) {tmdb-42}.jpg")
    dune = {"tmdb_id": 438631, "title": "Dune", "media_type": "movie"}
    other = {"title": "Tagged Other", "year": "2005", "media_type": "movie"}

    assert sorted(_check(client, {**dune, "year": "2021"}, {**other, "tmdb_id": 42})) == ["tmdb-42", "tmdb-438631"]
    assert _check(client, {**dune, "year": "1984"}, {**other, "tmdb_id": 43}) == {}


def test_poster_check_counts_a_users_own_drive_as_custom_and_lists_the_styles_in_order(client, test_db):
    _seed_drive(test_db, "mm-check", "MM2K", "Dune (2021) {tmdb-438631}.jpg")
    _seed_drive(test_db, "own-check", "CL2K", "Dune (2021) {tmdb-438631} mine.jpg", custom=True)
    _seed_drive_posters(test_db, "Dune (2021) {tmdb-438631} {imdb-tt1160419}.jpg")

    found = _check(client, {"tmdb_id": 438631, "title": "Dune", "year": "2021", "media_type": "movie"})

    assert found == {"tmdb-438631": [{"style": "CL2K", "seasons": []}, {"style": "Custom", "seasons": []}, {"style": "MM2K", "seasons": []}]}


def test_poster_check_by_name_leaves_out_a_drive_never_synced(client, test_db):
    _seed_drive(test_db, "never-check", "MM2K", "Legacy Movie (1999).jpg", synced=False)

    assert _check(client, {"tmdb_id": 1001, "title": "Legacy Movie", "year": "1999", "media_type": "movie"}) == {}


def test_poster_check_skips_an_item_with_a_blank_title(client, test_db):
    _seed_drive_posters(test_db, "Dune (2021) {tmdb-438631}.jpg")

    assert _check(client, {"tmdb_id": 438631, "title": "   ", "year": "2021", "media_type": "movie"}) == {}


def test_poster_check_finds_a_show_by_its_tvdb_tag_whatever_its_title_and_the_tags_capitals(client, test_db):
    _seed_drive_posters(test_db, "Educating... (2011) {TVDB-252106}.jpg")

    found = _check(client, {"tvdb_id": 252106, "title": "???", "year": "2011", "media_type": "tv"})

    assert found == {"tvdb-252106": [{"style": "CL2K", "seasons": []}]}


def test_poster_check_does_not_give_a_title_the_files_of_a_longer_title_that_starts_the_same(client, test_db):
    _seed_drive_posters(test_db, "Dune Part Two (2024).jpg")

    found = _check(client, {"tmdb_id": 1, "title": "Dune", "year": "", "media_type": "movie"},
                   {"tmdb_id": 2, "title": "Dune Part Two", "year": "2024", "media_type": "movie"})

    assert found == {"tmdb-2": [{"style": "CL2K", "seasons": []}]}


def test_poster_check_looks_a_title_up_by_name_with_its_percent_sign(client, test_db):
    # The sign is part of the name: "100% Wolf" is not "100 Wolf", and it stands for no other letters
    _seed_drive_posters(test_db, "100% Wolf (2020).jpg", "The 1% Club (2022) - Season 1.jpg")
    _seed_drive(test_db, "mm-check", "MM2K", "100 Wolf (2020).jpg", "100 Bad Wolf (2020).jpg")

    found = _check(client, {"tmdb_id": 520946, "title": "100% Wolf", "year": "2020", "media_type": "movie"},
                   {"tmdb_id": 1011, "title": "The 1% Club", "year": "2022", "media_type": "tv"})

    assert found == {"tmdb-520946": [{"style": "CL2K", "seasons": []}], "tmdb-1011": [{"style": "CL2K", "seasons": [1]}]}


def test_poster_check_finds_a_file_named_with_the_titles_colon_or_question_mark_or_without(client, test_db):
    # Not every drive can hold these signs, so a maker's file may keep them or leave them out
    _seed_drive_posters(test_db, "Ghostbusters: Afterlife (2021).jpg", "Who Is Martin Mull? (2026).jpg",
                        "Law & Order: Special Victims Unit (1999) - Season 28.jpg", "AC\\DC (1980).jpg")
    _seed_drive(test_db, "mm-check", "MM2K", "Ghostbusters Afterlife (2021).jpg")

    found = _check(client, {"tmdb_id": 425909, "title": "Ghostbusters: Afterlife", "year": "2021", "media_type": "movie"},
                   {"tmdb_id": 1012, "title": "Who Is Martin Mull?", "year": "2026", "media_type": "movie"},
                   {"tmdb_id": 2734, "title": "Law & Order: Special Victims Unit", "year": "1999", "media_type": "tv"},
                   {"tmdb_id": 1013, "title": "AC\\DC", "year": "1980", "media_type": "movie"})

    assert found == {"tmdb-425909": [{"style": "CL2K", "seasons": []}, {"style": "MM2K", "seasons": []}],
                     "tmdb-1012": [{"style": "CL2K", "seasons": []}],
                     "tmdb-2734": [{"style": "CL2K", "seasons": [28]}],
                     "tmdb-1013": [{"style": "CL2K", "seasons": []}]}
