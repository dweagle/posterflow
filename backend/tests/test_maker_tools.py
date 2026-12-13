import json
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
import requests

from models.setting import Setting


def _seed_tmdb_key(test_db, key: str = "testkey123") -> None:
    test_db.add(Setting(key="tmdb_api_key", value=key))
    test_db.commit()


# ---------------------------------------------------------------------------
# TMDB search — resolve-by-id (foreign titles + preselect)
# ---------------------------------------------------------------------------

def _tmdb_resp(json_data, status=200):
    m = MagicMock()
    m.status_code = status
    m.json.return_value = json_data
    m.headers = {}
    return m


def test_tmdb_search_resolves_foreign_title_by_tvdb_id(client, test_db):
    """A show whose TVDB English name isn't on TMDB should still resolve via tvdb_id /find."""
    _seed_tmdb_key(test_db)

    def fake_get(url, params=None, timeout=None):
        if "/search/tv" in url:
            return _tmdb_resp({"results": []})  # English name finds nothing
        if "/find/369137" in url:
            return _tmdb_resp({"movie_results": [], "tv_results": [
                {"id": 117057, "name": "Wer stiehlt mir die Show?",
                 "first_air_date": "2017-09-01", "poster_path": "/x.jpg",
                 "overview": "", "popularity": 5.0}
            ]})
        if "/tv/117057/external_ids" in url:
            return _tmdb_resp({"imdb_id": "tt12345", "tvdb_id": 369137})
        return _tmdb_resp({})

    with patch("services.tmdb.requests.get", side_effect=fake_get) as mock_get:
        response = client.get("/api/maker-tools/tmdb/search?q=Who+Steals+the+Show&type=tv&tvdb_id=369137")

    assert response.status_code == 200
    results = response.json()
    assert len(results) == 1
    assert results[0]["tmdb_id"] == 117057
    assert results[0]["media_type"] == "tv"
    assert results[0]["auto_matched"] is True
    assert results[0]["title"] == "Wer stiehlt mir die Show?"
    assert results[0]["tvdb_id"] == 369137
    find_calls = [c for c in mock_get.call_args_list if "/find/369137" in c[0][0]]
    assert find_calls and find_calls[0][1]["params"]["external_source"] == "tvdb_id"


def test_tmdb_search_finds_by_the_imdb_id_first_and_takes_the_wanted_kind_first(client, test_db):
    _seed_tmdb_key(test_db)
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # what is asked, what TMDB finds -> the find asked, the hit pinned and its TVDB id
        ("type=movie&imdb_id=tt1375666&tvdb_id=121361", [movie], [show], ("/find/tt1375666", "imdb_id"), (27205, 121361)),  # the one sent
        ("type=tv&imdb_id=tt0944947", [movie], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),
        ("type=movie&imdb_id=tt0944947", [], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),  # none of the wanted kind: the other one's
        ("type=tv&tvdb_id=121361", [movie], [], ("/find/121361", "tvdb_id"), (27205, None)),  # the one sent is a show's
        ("type=movie&imdb_id=tt0000000", [], [], ("/find/tt0000000", "imdb_id"), None),
    ]
    for asked, movies, shows, (path, source), pinned in cases:
        finds = []

        def fake_get(url, params=None, timeout=None):
            if "/find/" in url:
                finds.append((url.removeprefix("https://api.themoviedb.org/3"), params, timeout))
                return _tmdb_resp({"movie_results": movies, "tv_results": shows})
            return _tmdb_resp({"results": []} if "/search/" in url else {})

        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz&{asked}")

        assert response.status_code == 200
        assert finds == [(path, {"api_key": "testkey123", "external_source": source}, 8)]
        assert [(r["tmdb_id"], r["tvdb_id"]) for r in response.json() if r["auto_matched"]] == ([pinned] if pinned else [])


def test_tmdb_search_lists_a_title_found_as_the_other_kind_as_that_kind(client, test_db):
    """The id belongs to a title TMDB has as the other kind: it is listed as that kind, with its name, its page and its other ids.

    The TVDB id the request carried is the asked kind's, so the hit does not take it."""
    _seed_tmdb_key(test_db)
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    cases = [  # the kind asked for, what TMDB finds -> the hit as it is listed
        ("movie", {"movie_results": [], "tv_results": [show]},
         (1399, "tv", "Game of Thrones", "2011", "https://www.themoviedb.org/tv/1399", "tt0944947", 121361)),
        ("tv", {"movie_results": [movie], "tv_results": []},
         (27205, "movie", "Inception", "2010", "https://www.themoviedb.org/movie/27205", "tt1375666", None)),
    ]
    for asked_kind, found, hit in cases:
        answers = {
            f"/search/{asked_kind}": {"results": [{"id": hit[0], "title": "Zzz", "name": "Zzz"}]},
            "/find/tt0000001": found,
            "/tv/1399/external_ids": {"imdb_id": "tt0944947", "tvdb_id": 121361},
            "/movie/27205/external_ids": {"imdb_id": "tt1375666"},
        }

        def fake_get(url, params=None, timeout=None):
            return _tmdb_resp(answers.get(url.removeprefix("https://api.themoviedb.org/3"), {}))

        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz&type={asked_kind}&imdb_id=tt0000001&tvdb_id=555")

        assert response.status_code == 200
        listed = response.json()
        assert [(r["tmdb_id"], r["media_type"], r["title"], r["year"], r["homepage"], r["imdb_id"], r["tvdb_id"]) for r in listed if r["auto_matched"]] == [hit]
        # The title of the asked kind with the same number is another title, and stays in the list
        assert [(r["tmdb_id"], r["media_type"]) for r in listed if not r["auto_matched"]] == [(hit[0], asked_kind)]


def test_tmdb_search_searches_again_without_the_year_when_it_finds_nothing(client, test_db):
    """A year typed after the title narrows the search; a movie counts when any of its releases was in that year."""
    _seed_tmdb_key(test_db)
    movie = {"id": 116149, "title": "Paddington", "release_date": "2014-11-24"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # the filter, the search it asks, what that finds with the year and without -> the year parameters of each search, what is listed
        ("movie", "/search/movie", [], [movie], [{"year": "1999"}, {}], [116149]),
        ("tv", "/search/tv", [], [show], [{"first_air_date_year": "1999"}, {}], [1399]),
        ("all", "/search/multi", [], [{**movie, "media_type": "movie"}], [{"year": "1999"}, {}], [116149]),
        ("movie", "/search/movie", [movie], [show], [{"year": "1999"}], [116149]),  # found with the year: not asked again
        ("collection", "/search/collection", [], [], [{}], []),  # a collection is never narrowed to a year
    ]
    for kind, search, with_year, without_year, years_asked, listed in cases:
        asked = []

        def fake_get(url, params=None, timeout=None):
            path = url.removeprefix("https://api.themoviedb.org/3")
            if path == search:
                asked.append(params)
                return _tmdb_resp({"results": with_year if {"year", "first_air_date_year", "primary_release_year"} & set(params) else without_year})
            return _tmdb_resp({"results": []} if "/search/" in path else {})

        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.get(f"/api/maker-tools/tmdb/search?q=Zzz+1999&type={kind}")

        assert response.status_code == 200
        assert asked == [{"api_key": "testkey123", "query": "Zzz", "language": "en-US", "page": 1, **year} for year in years_asked]
        assert [r["tmdb_id"] for r in response.json()] == listed


def test_tmdb_search_pins_id_match_and_dedupes(client, test_db):
    """A carried tmdb_id should pin the exact entity first and drop its fuzzy duplicate."""
    _seed_tmdb_key(test_db)

    search_results = [
        {"id": 100, "title": "The Batman", "release_date": "2022-01-01",
         "poster_path": "/p100.jpg", "overview": "", "popularity": 50.0},
        {"id": 200, "title": "Batman Begins", "release_date": "2005-01-01",
         "poster_path": "/p200.jpg", "overview": "", "popularity": 80.0},
    ]

    def fake_get(url, params=None, timeout=None):
        if "/search/movie" in url:
            return _tmdb_resp({"results": search_results})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        if url.rstrip("/").endswith("/movie/100"):
            return _tmdb_resp(search_results[0])
        return _tmdb_resp({})

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/search?q=The+Batman&type=movie&tmdb_id=100")

    assert response.status_code == 200
    results = response.json()
    assert [r["tmdb_id"] for r in results] == [100, 200]
    assert results[0]["auto_matched"] is True
    assert results[0]["media_type"] == "movie"
    assert results[1]["auto_matched"] is False


def test_tmdb_collection_movies_lists_parts_oldest_first(client, test_db):
    """A collection's parts come back as movie cards sorted by release date, with external ids."""
    _seed_tmdb_key(test_db)
    parts = [
        {"id": 302, "title": "Alien 3", "release_date": "1992-05-22", "poster_path": "/a3.jpg", "overview": ""},
        {"id": 301, "title": "Alien", "release_date": "1979-05-25", "poster_path": "/a1.jpg", "overview": ""},
        {"id": 303, "title": "Alien: Untitled", "release_date": "", "poster_path": "", "overview": ""},
    ]

    def fake_get(url, params=None, timeout=None):
        if url.rstrip("/").endswith("/collection/8091"):
            return _tmdb_resp({"id": 8091, "name": "Alien Collection", "parts": parts})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        return _tmdb_resp({})

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8091")

    assert response.status_code == 200
    results = response.json()
    assert [r["tmdb_id"] for r in results] == [301, 302, 303]
    assert all(r["media_type"] == "movie" for r in results)
    assert results[0]["year"] == "1979"
    assert results[0]["imdb_id"] == "tt301"
    assert results[0]["poster_url"].endswith("/a1.jpg")
    assert results[2]["year"] == ""


def test_tmdb_collection_movies_requires_key(client):
    response = client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8091")
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Photoshop open queue
# ---------------------------------------------------------------------------

def _ps_queue_reset():
    from api import maker_tools as mt
    mt._PS_OPEN_QUEUE.clear()


def test_photoshop_queue_enqueue_then_poll_claims_and_empties():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=None):
        resp = mt.enqueue_photoshop_open(
            mt.PhotoshopQueueRequest(filename="Show (2020) {tmdb-1}.psd", style="MM2K", name="Show (2020) {tmdb-1}"),
            db=MagicMock(),
        )
    assert json.loads(resp.body) == {"queued": True, "pending": 1}

    polled = json.loads(mt.poll_photoshop_queue(client="ps-1").body)
    assert len(polled["items"]) == 1
    item = polled["items"][0]
    assert item["filename"] == "Show (2020) {tmdb-1}.psd"
    assert item["style"] == "MM2K"
    assert item["psd_url"].startswith("/api/maker-tools/psd-exports/Show%20%282020%29%20%7Btmdb-1%7D.psd?style=MM2K")
    assert "token=" not in item["psd_url"]   # no password → no signed token

    # the poll CLAIMED the item — a second poll gets nothing
    assert json.loads(mt.poll_photoshop_queue().body) == {"items": []}


def test_photoshop_queue_reenqueue_replaces_pending_entry():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=None):
        for _ in range(2):
            mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="A.psd", style="CL2K"), db=MagicMock())
        resp = mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="B.psd", style="CL2K"), db=MagicMock())
    assert json.loads(resp.body)["pending"] == 2   # A replaced itself; A + B remain
    polled = json.loads(mt.poll_photoshop_queue().body)
    assert [it["filename"] for it in polled["items"]] == ["A.psd", "B.psd"]


def test_photoshop_queue_signs_download_url_when_password_set():
    from api import maker_tools as mt
    _ps_queue_reset()
    with patch.object(mt, "mint_psd_access_token", return_value=("sig123", 1900000000)):
        mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename="A.psd", style=""), db=MagicMock())
    item = json.loads(mt.poll_photoshop_queue().body)["items"][0]
    assert item["style"] == "CL2K"   # blank style normalizes to the default
    assert "token=sig123" in item["psd_url"] and "exp=1900000000" in item["psd_url"]


def test_photoshop_queue_rejects_bad_filenames():
    from api import maker_tools as mt
    from fastapi import HTTPException
    _ps_queue_reset()
    for bad in ("../evil.psd", "x/evil.psd", "notapsd.txt"):
        with pytest.raises(HTTPException):
            mt.enqueue_photoshop_open(mt.PhotoshopQueueRequest(filename=bad), db=MagicMock())


def test_photoshop_plugin_ccx_contains_manifest_and_excludes_tests():
    import zipfile as _zipfile
    from api import maker_tools as mt
    resp = mt.download_photoshop_plugin()
    zf = _zipfile.ZipFile(BytesIO(resp.body))
    names = zf.namelist()
    assert "manifest.json" in names
    assert "main.js" in names and "remote.js" in names
    assert any(n.startswith("icons/") for n in names)
    assert not any(n.startswith("test/") for n in names)
    assert not any(n.endswith(".md") for n in names)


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


# ---------------------------------------------------------------- the addresses TMDB is asked at and linked to


def test_tmdb_search_links_each_result_to_its_tmdb_page_and_small_poster(client, test_db):
    """One result is read by its id and one comes from the search: both link the same way."""
    _seed_tmdb_key(test_db)
    search_results = [
        {"id": 100, "title": "The Batman", "release_date": "2022-01-01", "poster_path": "/p100.jpg", "overview": "", "popularity": 50.0},
        {"id": 200, "title": "Batman Begins", "release_date": "2005-01-01", "poster_path": "/p200.jpg", "overview": "", "popularity": 80.0},
    ]

    def fake_get(url, params=None, timeout=None):
        if "/search/movie" in url:
            return _tmdb_resp({"results": search_results})
        if url.endswith("/external_ids"):
            return _tmdb_resp({"imdb_id": "tt" + url.split("/")[-2], "tvdb_id": None})
        if url.rstrip("/").endswith("/movie/100"):
            return _tmdb_resp(search_results[0])
        return _tmdb_resp({})

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        results = client.get("/api/maker-tools/tmdb/search?q=The+Batman&type=movie&tmdb_id=100").json()

    assert [r["homepage"] for r in results] == ["https://www.themoviedb.org/movie/100", "https://www.themoviedb.org/movie/200"]
    assert [r["poster_url"] for r in results] == ["https://image.tmdb.org/t/p/w185/p100.jpg", "https://image.tmdb.org/t/p/w185/p200.jpg"]


# ---------------------------------------------------------------- what a failed TMDB read tells the page

def test_a_title_tmdb_does_not_have_is_told_as_missing(client, test_db):
    _seed_tmdb_key(test_db)
    missing = MagicMock()
    missing.status_code = 404
    missing.raise_for_status.side_effect = requests.HTTPError("404 Error")  # as the requests library does

    with patch("services.tmdb.requests.get", return_value=missing):
        response = client.get("/api/maker-tools/tmdb/overview?tmdb_id=999&media_type=movie")

    assert (response.status_code, response.json()["detail"]) == (502, "TMDB returned HTTP 404 loading overview. It is not on TMDB.")
