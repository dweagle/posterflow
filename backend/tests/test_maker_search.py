"""The maker tools' title search and the movies of a collection: what TMDB is asked and how its answers are listed."""
from unittest.mock import MagicMock, patch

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


# ---------------------------------------------------------------- more of what the search promises


def _tmdb_at(answers):
    """A stand-in for TMDB that answers by address: {} where nothing is planned, a failure where a status is. Also what it was asked."""
    asked = []

    def fake_get(url, params=None, timeout=None):
        path = url.removeprefix("https://api.themoviedb.org/3")
        asked.append((path, params))
        answer = answers(path) if callable(answers) else answers.get(path, {})
        if isinstance(answer, int):
            failed = _tmdb_resp({}, answer)
            failed.raise_for_status.side_effect = requests.HTTPError(f"{answer} Error")  # as the requests library does
            return failed
        return _tmdb_resp(answer)

    return fake_get, asked


def test_without_a_key_the_search_and_the_collection_movies_say_where_to_add_one_and_ask_tmdb_nothing(client):
    fake_get, asked = _tmdb_at({})

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        nothing_typed = [client.get("/api/maker-tools/tmdb/search", params={"q": typed}) for typed in ("", "   ")]
        refused = [client.get("/api/maker-tools/tmdb/search", params={"q": "Dune"}), client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8091")]

    assert [(r.status_code, r.json()) for r in nothing_typed] == [(200, []), (200, [])]
    assert [(r.status_code, r.json()["detail"]) for r in refused] == [(400, "TMDB API key not configured. Add it in Settings → General → API Keys.")] * 2
    assert asked == []


def test_tmdb_search_asks_the_search_of_the_kind_named_and_both_searches_otherwise(client, test_db):
    _seed_tmdb_key(test_db)
    cases = [  # the kind as sent -> the searches asked
        ("movie", ["/search/movie"]), (" MOVIE ", ["/search/movie"]), ("tv", ["/search/tv"]), ("collection", ["/search/collection"]),
        ("all", ["/search/multi", "/search/collection"]), ("", ["/search/multi", "/search/collection"]), ("banana", ["/search/multi", "/search/collection"]),
    ]
    for kind, searches in cases:
        fake_get, asked = _tmdb_at({path: {"results": []} for path in searches})
        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.get("/api/maker-tools/tmdb/search", params={"q": "Dune", "type": kind})
        assert (response.status_code, [path for path, _ in asked]) == (200, searches)


def test_tmdb_search_lists_each_kind_with_its_name_year_page_poster_and_description(client, test_db):
    """An all search lists movies, shows and collections, and no people. A title without a name goes by its original one."""
    _seed_tmdb_key(test_db)
    answers = {
        "/search/multi": {"results": [
            {"media_type": "movie", "id": 1, "original_title": "Dyuna", "release_date": "1984-12-14", "overview": "Sand."},
            {"media_type": "tv", "id": 2, "name": "Dune: Prophecy", "first_air_date": "2024-11-17", "release_date": "1999-01-01", "poster_path": "/s2.jpg"},
            {"media_type": "tv", "id": 3, "original_name": "Dyuna"},
            {"media_type": "person", "id": 4, "name": "Frank Herbert"},
            {"media_type": "movie", "title": "No id"},
        ]},
        "/search/collection": {"results": [{"id": 5, "name": "Dune Collection", "poster_path": "/c5.jpg"}, {"id": 6, "original_name": "Dyuna Kollektsiya"}]},
    }
    fake_get, _ = _tmdb_at(answers)

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        listed = client.get("/api/maker-tools/tmdb/search", params={"q": "Dune"}).json()

    assert [(r["tmdb_id"], r["media_type"], r["title"], r["year"], r["homepage"], r["poster_url"], r["overview"]) for r in listed] == [
        (1, "movie", "Dyuna", "1984", "https://www.themoviedb.org/movie/1", "", "Sand."),
        (2, "tv", "Dune: Prophecy", "2024", "https://www.themoviedb.org/tv/2", "https://image.tmdb.org/t/p/w185/s2.jpg", ""),
        (3, "tv", "Dyuna", "", "https://www.themoviedb.org/tv/3", "", ""),
        (5, "collection", "Dune Collection", "", "https://www.themoviedb.org/collection/5", "https://image.tmdb.org/t/p/w185/c5.jpg", ""),
        (6, "collection", "Dyuna Kollektsiya", "", "https://www.themoviedb.org/collection/6", "", ""),
    ]
    assert not any(r["auto_matched"] for r in listed)


def test_tmdb_search_fills_in_each_results_other_ids_and_leaves_them_empty_where_that_read_fails(client, test_db):
    _seed_tmdb_key(test_db)
    fake_get, _ = _tmdb_at({"/search/tv": {"results": [{"id": 1, "name": "One"}, {"id": 2, "name": "Two"}]},
                            "/tv/1/external_ids": {"imdb_id": "tt0000001", "tvdb_id": 11}, "/tv/2/external_ids": 500})

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/search", params={"q": "One", "type": "tv"})

    assert response.status_code == 200
    assert [(r["tmdb_id"], r["imdb_id"], r["tvdb_id"]) for r in response.json()] == [(1, "tt0000001", 11), (2, None, None)]


def test_tmdb_search_takes_a_year_typed_last_in_brackets_or_not_and_only_a_likely_year(client, test_db):
    _seed_tmdb_key(test_db)
    cases = [  # what was typed -> the words and the year the search is asked with
        ("The Office 2005", "The Office", "2005"), ("The Office (2005)", "The Office", "2005"),
        ("Blade Runner 2049", "Blade Runner 2049", None), ("Movie 1879", "Movie 1879", None), ("1917", "1917", None),
    ]
    for typed, words, year in cases:
        fake_get, asked = _tmdb_at({"/search/tv": {"results": [{"id": 1, "name": "Found"}]}})
        with patch("services.tmdb.requests.get", side_effect=fake_get):
            client.get("/api/maker-tools/tmdb/search", params={"q": typed, "type": "tv"})
        (_, params), = [ask for ask in asked if ask[0] == "/search/tv"]
        assert (params["query"], params.get("first_air_date_year")) == (words, year)


def test_tmdb_search_lists_a_title_read_by_its_tmdb_id_by_its_kind(client, test_db):
    _seed_tmdb_key(test_db)
    cases = [  # the kind, what TMDB has under the id -> the title pinned
        ("movie", {"id": 100, "original_title": "Dyuna", "release_date": "1984-12-14"}, ("movie", "Dyuna", "1984", "https://www.themoviedb.org/movie/100", "")),
        ("tv", {"id": 100, "name": "Dune: Prophecy", "first_air_date": "2024-11-17", "release_date": "1999-01-01", "poster_path": "/s.jpg"},
         ("tv", "Dune: Prophecy", "2024", "https://www.themoviedb.org/tv/100", "https://image.tmdb.org/t/p/w185/s.jpg")),
        ("collection", {"id": 100, "name": "Dune Collection"}, ("collection", "Dune Collection", "", "https://www.themoviedb.org/collection/100", "")),
    ]
    for kind, detail, pinned in cases:
        fake_get, _ = _tmdb_at({f"/search/{kind}": {"results": []}, f"/{kind}/100": detail})
        with patch("services.tmdb.requests.get", side_effect=fake_get):
            listed = client.get("/api/maker-tools/tmdb/search", params={"q": "Zzz", "type": kind, "tmdb_id": 100}).json()
        assert [(r["media_type"], r["title"], r["year"], r["homepage"], r["poster_url"]) for r in listed if r["auto_matched"]] == [pinned]


def test_tmdb_search_pinned_title_has_tmdbs_other_ids_and_the_carried_ones_where_tmdb_names_none(client, test_db):
    _seed_tmdb_key(test_db)
    cases = [  # what TMDB names for the title -> the ids the pinned title has
        ({"imdb_id": "tt0087182", "tvdb_id": 77}, ("tt0087182", 77)),
        ({}, ("tt9999999", 9)),
    ]
    for named, ids in cases:
        fake_get, _ = _tmdb_at({"/search/movie": {"results": []}, "/movie/100": {"id": 100, "title": "Dune"}, "/movie/100/external_ids": named})
        with patch("services.tmdb.requests.get", side_effect=fake_get):
            listed = client.get("/api/maker-tools/tmdb/search", params={"q": "Dune", "type": "movie", "tmdb_id": 100, "imdb_id": "tt9999999", "tvdb_id": 9}).json()
        assert [(r["imdb_id"], r["tvdb_id"]) for r in listed] == [ids]


def test_tmdb_search_reads_by_id_only_what_the_kind_allows(client, test_db):
    """A TMDB id needs a known kind, a find by another id a movie or show search; an IMDb id is trimmed and a blank one is none."""
    _seed_tmdb_key(test_db)
    cases = [  # what is asked -> the id reads sent
        ({"type": "all", "tmdb_id": 100}, []), ({"tmdb_id": 100}, []), ({"type": "collection", "tmdb_id": 100}, ["/collection/100"]),
        ({"type": "collection", "imdb_id": "tt100"}, []), ({"type": "all", "imdb_id": "tt100"}, []),
        ({"type": "tv", "imdb_id": "  tt100  "}, ["/find/tt100"]), ({"type": "tv", "imdb_id": "   "}, []),
    ]
    for params, reads in cases:
        fake_get, asked = _tmdb_at(lambda path: {"results": []} if path.startswith("/search/") else {})
        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.get("/api/maker-tools/tmdb/search", params={"q": "Dune", **params})
        assert (response.status_code, [path for path, _ in asked if not path.startswith("/search/")]) == (200, reads)


def test_tmdb_search_still_lists_what_it_found_when_the_id_read_fails_or_has_no_number(client, test_db):
    _seed_tmdb_key(test_db)
    for by_id in (404, 500, {"title": "No number"}):
        fake_get, _ = _tmdb_at({"/search/movie": {"results": [{"id": 200, "title": "Batman Begins"}]}, "/movie/100": by_id})
        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.get("/api/maker-tools/tmdb/search", params={"q": "Batman", "type": "movie", "tmdb_id": 100})
        assert (response.status_code, [(r["tmdb_id"], r["auto_matched"]) for r in response.json()]) == (200, [(200, False)])


def test_tmdb_collection_movies_refuses_an_id_of_0_before_asking_tmdb(client, test_db):
    _seed_tmdb_key(test_db)
    fake_get, asked = _tmdb_at({})

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=0")

    assert (response.status_code, response.json()["detail"], asked) == (400, "tmdb_id is required", [])


def test_tmdb_collection_movies_reads_a_collection_once_and_passes_over_parts_that_are_not_titles(client, test_db):
    _seed_tmdb_key(test_db)
    fake_get, asked = _tmdb_at({"/collection/8092": {"id": 8092, "parts": ["junk", None, {"id": 301, "title": "Alien", "release_date": "1979-05-25"}, {"title": "No id"}]}})

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        answers = [client.get("/api/maker-tools/tmdb/collection-movies?tmdb_id=8092") for _ in range(2)]

    assert [(a.status_code, [r["tmdb_id"] for r in a.json()]) for a in answers] == [(200, [301]), (200, [301])]
    assert [path for path, _ in asked].count("/collection/8092") == 1


def test_a_search_result_and_a_collection_movie_are_answered_with_these_fields_and_no_others(client, test_db):
    _seed_tmdb_key(test_db)
    fake_get, _ = _tmdb_at({
        "/search/movie": {"results": [{"id": 200, "title": "Aliens", "release_date": "1986-07-18", "overview": "More of them.", "poster_path": "/a2.jpg"}]},
        "/movie/100": {"id": 100, "title": "Alien", "release_date": "1979-05-25", "overview": "One of them."},
        "/movie/100/external_ids": {"imdb_id": "tt0078748"},
        "/collection/8092": {"id": 8092, "parts": [{"id": 100, "title": "Alien", "release_date": "1979-05-25"}]},
    })

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        found = client.get("/api/maker-tools/tmdb/search", params={"q": "Alien", "type": "movie", "tmdb_id": 100}).json()
        movies = client.get("/api/maker-tools/tmdb/collection-movies", params={"tmdb_id": 8092}).json()

    alien = {"tmdb_id": 100, "media_type": "movie", "title": "Alien", "year": "1979", "overview": "One of them.", "poster_url": "",
             "homepage": "https://www.themoviedb.org/movie/100", "imdb_id": "tt0078748", "tvdb_id": None, "auto_matched": True}
    assert found == [
        alien,
        {"tmdb_id": 200, "media_type": "movie", "title": "Aliens", "year": "1986", "overview": "More of them.", "poster_url": "https://image.tmdb.org/t/p/w185/a2.jpg",
         "homepage": "https://www.themoviedb.org/movie/200", "imdb_id": None, "tvdb_id": None, "auto_matched": False},
    ]
    assert movies == [{**alien, "overview": "", "auto_matched": False}]


def test_tmdb_search_still_lists_a_result_when_filling_in_its_other_ids_goes_wrong(client, test_db):
    _seed_tmdb_key(test_db)
    fake_get, _ = _tmdb_at({"/search/tv": {"results": [{"id": 1, "name": "One"}]}})

    with patch("services.tmdb.requests.get", side_effect=fake_get), \
         patch("services.maker_tmdb.fetch_other_ids", side_effect=RuntimeError("not planned for")):
        response = client.get("/api/maker-tools/tmdb/search", params={"q": "One", "type": "tv"})

    assert response.status_code == 200
    assert [(r["tmdb_id"], r["imdb_id"], r["tvdb_id"]) for r in response.json()] == [(1, None, None)]
