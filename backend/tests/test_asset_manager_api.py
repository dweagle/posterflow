import json
from datetime import datetime, timezone, timedelta
from unittest.mock import patch, MagicMock

import pytest

from models.setting import Setting
from models.job import Job
from util.poster_settings import DEFAULT_POSTER_DESTINATION


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _tmdb_movie_result(tmdb_id: int, title: str, year: int, popularity: float = 10.0) -> dict:
    return {
        "id": tmdb_id,
        "title": title,
        "release_date": f"{year}-01-01",
        "poster_path": f"/poster{tmdb_id}.jpg",
        "overview": f"Overview of {title}",
        "popularity": popularity,
    }


# ---------------------------------------------------------------------------
# TMDB search endpoint tests
# ---------------------------------------------------------------------------

def test_poster_stats_keeps_item_lists_off_the_summary(client, test_db):
    test_db.add(Setting(key="asset_renamer_stats", value=json.dumps({
        "total_matched": 2,
        "style_counts": {"CL2K": 2},
        "style_fallbacks": {"MM2K": [{"title": "A", "year": 2020, "type": "movie"}]},
        "drive_usage": [{"drive_id": "d1", "name": "Drive 1", "count": 2}],
        "drive_outranked": {"d1": []},
        "artwork_drive_items": {"d2": [{"title": "B", "year": None, "type": "show"}]},
        "artwork_drive_outranked": {},
    })))
    test_db.commit()

    summary = client.get("/api/posterflow/stats").json()
    assert summary["matched_posters"] == 2
    assert summary["style_counts"] == {"CL2K": 2}
    assert summary["drive_usage"][0]["drive_id"] == "d1"
    for key in ("style_fallbacks", "drive_outranked", "artwork_drive_items", "artwork_drive_outranked"):
        assert key not in summary

    items = client.get("/api/posterflow/stats/items").json()
    assert items["style_fallbacks"]["MM2K"][0]["title"] == "A"
    assert items["artwork_drive_items"]["d2"][0]["title"] == "B"
    assert items["drive_outranked"] == {"d1": []}
    assert items["artwork_drive_outranked"] == {}


def test_poster_stats_items_without_a_rename_yet(client):
    items = client.get("/api/posterflow/stats/items").json()
    assert items == {"style_fallbacks": {}, "drive_outranked": {}, "artwork_drive_items": {}, "artwork_drive_outranked": {}}


def test_unmatched_tmdb_search_rejects_missing_api_key(client):
    """Should return 400 when TMDB API key is not configured."""
    response = client.post(
        "/api/posterflow/unmatched-tmdb-search",
        json={"title": "The Batman", "year": 2022, "type": "movie"},
    )
    assert response.status_code == 400
    assert "TMDB API key is not configured" in response.json()["detail"]


def test_unmatched_tmdb_search_rejects_empty_title(client, test_db):
    """Should return 400 when title is empty."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    response = client.post(
        "/api/posterflow/unmatched-tmdb-search",
        json={"title": "   ", "year": None, "type": "movie"},
    )
    assert response.status_code == 400
    assert "title is required" in response.json()["detail"]


def test_unmatched_tmdb_search_rejects_invalid_type(client, test_db):
    """Should return 400 when type is not movie/show/collection."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    response = client.post(
        "/api/posterflow/unmatched-tmdb-search",
        json={"title": "Avatar", "year": 2009, "type": "episode"},
    )
    assert response.status_code == 400
    assert "type must be one of" in response.json()["detail"]


def test_unmatched_tmdb_search_strips_language_region_tags(client, test_db):
    """Should strip parenthetical 2-3 letter language/region tags (e.g. (NL), (UK)) before searching."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"results": [
        {"id": 55, "name": "Foute Vrienden", "first_air_date": "2015-01-01",
         "poster_path": "/fv.jpg", "overview": "", "popularity": 20.0}
    ]}
    mock_resp.raise_for_status = MagicMock()

    mock_ext = MagicMock()
    mock_ext.json.return_value = {"tvdb_id": None, "imdb_id": None}
    mock_ext.raise_for_status = MagicMock()

    with patch("services.tmdb.requests.get") as mock_get:
        mock_get.side_effect = [mock_resp, mock_ext]

        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Foute Vrienden (NL)", "year": 2015, "type": "show"},
        )

    assert response.status_code == 200
    # Verify the query used the cleaned title without "(NL)"
    search_call_params = mock_get.call_args_list[0][1]["params"]
    assert search_call_params["query"] == "Foute Vrienden"
    candidates = response.json()["candidates"]
    assert len(candidates) == 1
    assert candidates[0]["title"] == "Foute Vrienden"


def _no_tmdb_results():
    resp = MagicMock()
    resp.status_code = 200
    resp.json.return_value = {"results": []}
    resp.raise_for_status = MagicMock()
    return resp


def test_unmatched_tmdb_search_falls_back_to_tvdb_for_shows(client, test_db):
    """A show TMDB doesn't know comes back from a TVDB title search when the caller opts in."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()
    row = {"tvdb_id": "361753", "name": "Foute Vrienden", "year": "2015",
           "image_url": "https://artworks.thetvdb.com/banners/posters/361753-1.jpg",
           "overview": "Dutch prank show", "remote_ids": [{"id": "tt4567890", "sourceName": "IMDB"}]}

    with patch("services.tmdb.requests.get", return_value=_no_tmdb_results()), \
         patch("services.tvdb.search_series", return_value=[row]) as mock_search:
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Foute Vrienden", "year": 2015, "type": "show", "tvdb_fallback": True},
        )

    assert response.status_code == 200
    candidates = response.json()["candidates"]
    assert len(candidates) == 1
    assert candidates[0]["tmdb_id"] is None
    assert candidates[0]["tvdb_id"] == 361753
    assert candidates[0]["imdb_id"] == "tt4567890"
    assert candidates[0]["year"] == 2015
    assert candidates[0]["source"] == "tvdb"
    assert candidates[0]["auto_matched"] is False
    assert candidates[0]["poster_url"].startswith("https://artworks.thetvdb.com/")
    assert mock_search.call_args.kwargs["title"] == "Foute Vrienden"


def test_unmatched_tmdb_search_tvdb_fallback_pins_carried_id(client, test_db):
    """A carried tvdb_id resolves the exact series and is pre-selected."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()
    record = {"id": 361753, "name": "Foute Vrienden", "year": "2015", "image": "/banners/posters/361753-1.jpg",
              "remoteIds": [{"id": "tt4567890", "sourceName": "IMDB"}]}

    # The TMDB /find on the tvdb id comes back empty too.
    with patch("services.tmdb.requests.get", return_value=_no_tmdb_results()), \
         patch("services.tvdb.fetch_series", return_value=record), \
         patch("services.tvdb.search_series") as mock_search:
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Foute Vrienden", "year": 2015, "type": "show", "tvdb_id": 361753, "tvdb_fallback": True},
        )

    assert response.status_code == 200
    candidates = response.json()["candidates"]
    assert len(candidates) == 1
    assert candidates[0]["auto_matched"] is True
    assert candidates[0]["match_reason"] == "tvdb_id_exact"
    assert candidates[0]["poster_url"] == "https://artworks.thetvdb.com/banners/posters/361753-1.jpg"
    mock_search.assert_not_called()


def _tmdb_tv_get(results):
    """TMDB stub: the /search/tv page, empty external ids, and an empty /find."""
    def fake_get(url, params=None, timeout=None):
        resp = MagicMock()
        resp.status_code = 200
        resp.raise_for_status = MagicMock()
        if "/search/tv" in url:
            resp.json.return_value = {"results": results}
        elif url.endswith("/external_ids"):
            resp.json.return_value = {"imdb_id": None, "tvdb_id": None}
        else:
            resp.json.return_value = {"tv_results": [], "movie_results": []}
        return resp
    return fake_get


LOOSE_TMDB = [{"id": 900, "name": "Zelda's Diary", "first_air_date": "2010-01-01",
               "poster_path": "/zd.jpg", "overview": "", "popularity": 3.0}]


def test_unmatched_tmdb_search_tvdb_rows_join_loose_tmdb_matches(client, test_db):
    """TMDB only has loose hits → the TVDB title search runs and its exact hit ranks first."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()
    row = {"tvdb_id": "77770", "name": "The Legend of Zelda", "year": "1989",
           "image_url": "https://artworks.thetvdb.com/banners/posters/77770-1.jpg", "overview": ""}

    with patch("services.tmdb.requests.get", side_effect=_tmdb_tv_get(LOOSE_TMDB)), \
         patch("services.tvdb.search_series", return_value=[row]):
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "The Legend of Zelda", "year": 1989, "type": "show", "tvdb_fallback": True},
        )

    assert response.status_code == 200
    candidates = response.json()["candidates"]
    assert [(c["source"] if c.get("source") else "tmdb", c["title"]) for c in candidates] == [
        ("tvdb", "The Legend of Zelda"), ("tmdb", "Zelda's Diary"),
    ]
    assert candidates[0]["match_reason"] == "exact"
    assert candidates[0]["auto_matched"] is False


def test_unmatched_tmdb_search_carried_tvdb_id_beats_loose_tmdb_matches(client, test_db):
    """A Sonarr tvdb_id TMDB can't resolve is pinned from TVDB above TMDB's loose rows, no title search."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()
    record = {"id": 77770, "name": "The Legend of Zelda", "year": "1989", "image": "/banners/posters/77770-1.jpg"}

    with patch("services.tmdb.requests.get", side_effect=_tmdb_tv_get(LOOSE_TMDB)), \
         patch("services.tvdb.fetch_series", return_value=record), \
         patch("services.tvdb.search_series") as mock_search:
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "The Legend of Zelda", "year": 1989, "type": "show", "tvdb_id": 77770, "tvdb_fallback": True},
        )

    assert response.status_code == 200
    candidates = response.json()["candidates"]
    assert [c["title"] for c in candidates] == ["The Legend of Zelda", "Zelda's Diary"]
    assert candidates[0]["auto_matched"] is True
    assert candidates[0]["tvdb_id"] == 77770
    mock_search.assert_not_called()


def test_unmatched_tmdb_search_skips_tvdb_when_tmdb_match_is_confident(client, test_db):
    """An exact TMDB title hit is trusted — TVDB is not consulted."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()
    exact = [{"id": 901, "name": "The Legend of Zelda", "first_air_date": "1989-09-08",
              "poster_path": "/lz.jpg", "overview": "", "popularity": 9.0}]

    with patch("services.tmdb.requests.get", side_effect=_tmdb_tv_get(exact)), \
         patch("services.tvdb.search_series") as mock_search:
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "The Legend of Zelda", "year": 1989, "type": "show", "tvdb_fallback": True},
        )

    assert response.status_code == 200
    assert [c["tmdb_id"] for c in response.json()["candidates"]] == [901]
    mock_search.assert_not_called()


def test_unmatched_tmdb_search_tvdb_fallback_is_opt_in(client, test_db):
    """Without the flag (or without a TVDB key) an unknown show is simply no results."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.add(Setting(key="tvdb_api_key", value="tvdb-key"))
    test_db.commit()

    with patch("services.tmdb.requests.get", return_value=_no_tmdb_results()), \
         patch("services.tvdb.search_series") as mock_search:
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Foute Vrienden", "year": 2015, "type": "show"},
        )

    assert response.status_code == 200
    assert response.json()["candidates"] == []
    mock_search.assert_not_called()


def test_unmatched_tmdb_search_returns_scored_candidates(client, test_db):
    """Should return candidates sorted by score with correct fields."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    mock_results = [
        _tmdb_movie_result(100, "The Batman", 2022, popularity=50.0),
        _tmdb_movie_result(200, "Batman Begins", 2005, popularity=80.0),
    ]

    mock_search_resp = MagicMock()
    mock_search_resp.status_code = 200
    mock_search_resp.json.return_value = {"results": mock_results}
    mock_search_resp.raise_for_status = MagicMock()

    mock_ext_resp = MagicMock()
    mock_ext_resp.status_code = 200
    mock_ext_resp.json.return_value = {"imdb_id": "tt1234567", "tvdb_id": None}
    mock_ext_resp.raise_for_status = MagicMock()

    with patch("services.tmdb.requests.get") as mock_get:
        mock_get.side_effect = [mock_search_resp, mock_ext_resp, mock_ext_resp]

        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "The Batman", "year": 2022, "type": "movie"},
        )

    assert response.status_code == 200
    data = response.json()
    assert "candidates" in data
    candidates = data["candidates"]
    assert len(candidates) == 2

    # Exact title + year match should be first
    assert candidates[0]["title"] == "The Batman"
    assert candidates[0]["year"] == 2022
    assert candidates[0]["tmdb_id"] == 100
    assert candidates[0]["media_type"] == "movie"
    assert candidates[0]["match_reason"] == "exact"
    assert "poster_url" in candidates[0]
    assert candidates[0]["poster_url"].startswith("https://image.tmdb.org")


def test_unmatched_tmdb_search_show_maps_to_tv_endpoint(client, test_db):
    """Should call /search/tv endpoint for show type."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"results": [
        {"id": 1, "name": "Breaking Bad", "first_air_date": "2008-01-20",
         "poster_path": "/bb.jpg", "overview": "", "popularity": 99.0}
    ]}
    mock_resp.raise_for_status = MagicMock()

    mock_ext = MagicMock()
    mock_ext.json.return_value = {"tvdb_id": 81189, "imdb_id": "tt0903747"}
    mock_ext.raise_for_status = MagicMock()

    with patch("services.tmdb.requests.get") as mock_get:
        mock_get.side_effect = [mock_resp, mock_ext]

        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Breaking Bad", "year": 2008, "type": "show"},
        )

    assert response.status_code == 200
    # Verify the search URL used the /search/tv path
    search_call_url = mock_get.call_args_list[0][0][0]
    assert "/search/tv" in search_call_url
    candidates = response.json()["candidates"]
    assert candidates[0]["tvdb_id"] == 81189


def test_unmatched_tmdb_search_returns_502_on_tmdb_failure(client, test_db):
    """Should return 502 when TMDB API call fails."""
    import requests as real_requests
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    with patch("services.tmdb.requests.get") as mock_get:
        mock_get.side_effect = real_requests.RequestException("connection refused")

        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Inception", "year": 2010, "type": "movie"},
        )

    assert response.status_code == 502
    assert response.json()["detail"].startswith("TMDB could not be reached.")


def test_unmatched_tmdb_search_searches_again_without_the_year_when_it_finds_nothing(client, test_db):
    import requests as real_requests
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    movie = {"id": 116149, "title": "Paddington", "release_date": "2014-11-24"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # what is sent, the search it asks, what that finds with the year and without -> the year parameters of each search, what is listed
        ({"type": "movie", "year": 1999}, "/search/movie", [], [movie], [{"year": 1999}, {}], [116149]),
        ({"type": "show", "year": 1999}, "/search/tv", [], [show], [{"first_air_date_year": 1999}, {}], [1399]),
        ({"type": "movie", "year": 1999}, "/search/movie", [movie], [show], [{"year": 1999}], [116149]),  # found with the year: not asked again
        ({"type": "movie"}, "/search/movie", [], [], [{}], []),  # no year sent: nothing to leave out
        ({"type": "collection", "year": 1999}, "/search/collection", [], [], [{}], []),  # a collection is never narrowed to a year
        ({"type": "movie", "year": 1999}, "/search/movie", [], real_requests.ConnectionError("down"), [{"year": 1999}, {}], None),
    ]
    for sent, search, with_year, without_year, years_asked, listed in cases:
        asked = []

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            resp.json.return_value = {}
            if url.removeprefix("https://api.themoviedb.org/3") == search:
                asked.append(params)
                found = with_year if {"year", "first_air_date_year"} & set(params) else without_year
                if isinstance(found, Exception):
                    raise found
                resp.json.return_value = {"results": found}
            return resp

        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Zzz", **sent})

        assert asked == [{"api_key": "fake_key", "query": "Zzz", "include_adult": "false", **year} for year in years_asked]
        if listed is None:  # the second search failing is told like the first
            assert response.status_code == 502 and response.json()["detail"].startswith("TMDB could not be reached.")
        else:
            assert response.status_code == 200 and [c["tmdb_id"] for c in response.json()["candidates"]] == listed


def test_unmatched_tmdb_search_collection_skips_external_ids(client, test_db):
    """Collections should not call /external_ids endpoint."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"results": [
        {"id": 10, "name": "Avengers Collection", "poster_path": "/av.jpg",
         "overview": "", "popularity": 30.0}
    ]}
    mock_resp.raise_for_status = MagicMock()

    with patch("services.tmdb.requests.get") as mock_get:
        mock_get.return_value = mock_resp

        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Avengers Collection", "type": "collection"},
        )

    assert response.status_code == 200
    # Only 1 call: the search. No external_ids call for collections.
    assert mock_get.call_count == 1
    candidates = response.json()["candidates"]
    assert candidates[0]["tvdb_id"] is None
    assert candidates[0]["imdb_id"] is None
    assert candidates[0]["media_type"] == "collection"


def test_unmatched_tmdb_search_resolves_foreign_title_by_tvdb_id(client, test_db):
    """A show whose TVDB English name isn't on TMDB should still resolve via tvdb_id /find."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    def fake_get(url, params=None, timeout=None):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        if "/search/tv" in url:
            resp.json.return_value = {"results": []}  # English name finds nothing
        elif "/find/" in url:
            resp.json.return_value = {"movie_results": [], "tv_results": [
                {"id": 117057, "name": "Wer stiehlt mir die Show?",
                 "first_air_date": "2017-09-01", "poster_path": "/x.jpg",
                 "overview": "", "popularity": 5.0}
            ]}
        elif "/external_ids" in url:
            resp.json.return_value = {"tvdb_id": 369137, "imdb_id": "tt12345"}
        else:
            resp.json.return_value = {}
        return resp

    with patch("services.tmdb.requests.get", side_effect=fake_get) as mock_get:
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "Who Steals the Show", "year": 2017, "type": "show", "tvdb_id": 369137},
        )

    assert response.status_code == 200
    candidates = response.json()["candidates"]
    assert len(candidates) == 1
    assert candidates[0]["tmdb_id"] == 117057
    assert candidates[0]["auto_matched"] is True
    assert candidates[0]["match_reason"] == "id_exact"
    assert candidates[0]["title"] == "Wer stiehlt mir die Show?"
    # /find was hit with the numeric tvdb_id as the external source
    find_calls = [c for c in mock_get.call_args_list if "/find/369137" in c[0][0]]
    assert find_calls
    assert find_calls[0][1]["params"]["external_source"] == "tvdb_id"


def test_unmatched_tmdb_search_finds_by_the_imdb_id_first_and_takes_the_wanted_kind_first(client, test_db):
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    cases = [  # what is sent, what TMDB finds -> the find asked, the hit pinned and its TVDB id
        ({"type": "movie", "imdb_id": "tt1375666", "tvdb_id": 121361}, [movie], [show], ("/find/tt1375666", "imdb_id"), (27205, 121361)),  # the one sent
        ({"type": "show", "imdb_id": "tt0944947"}, [movie], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),
        ({"type": "movie", "imdb_id": "tt0944947"}, [], [show], ("/find/tt0944947", "imdb_id"), (1399, None)),  # none of the wanted kind: the other one's
        ({"type": "show", "tvdb_id": 121361}, [movie], [], ("/find/121361", "tvdb_id"), (27205, None)),  # the one sent is a show's
        ({"type": "movie", "imdb_id": "tt0000000"}, [], [], ("/find/tt0000000", "imdb_id"), None),
    ]
    for sent, movies, shows, (path, source), pinned in cases:
        finds = []

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            resp.json.return_value = {"results": []} if "/search/" in url else {}
            if "/find/" in url:
                finds.append((url.removeprefix("https://api.themoviedb.org/3"), params, timeout))
                resp.json.return_value = {"movie_results": movies, "tv_results": shows}
            return resp

        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Zzz", **sent})

        assert response.status_code == 200
        assert finds == [(path, {"api_key": "fake_key", "external_source": source}, 12)]
        assert [(c["tmdb_id"], c["tvdb_id"]) for c in response.json()["candidates"] if c["auto_matched"]] == ([pinned] if pinned else [])


def test_unmatched_tmdb_search_lists_a_title_found_as_the_other_kind_as_that_kind(client, test_db):
    """The id belongs to a title TMDB has as the other kind: it is listed as that kind, with that title's other ids.

    The TVDB id the request carried is the asked kind's, so the hit does not take it."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    show = {"id": 1399, "name": "Game of Thrones", "first_air_date": "2011-04-17"}
    movie = {"id": 27205, "title": "Inception", "release_date": "2010-07-15"}
    cases = [  # the kind asked for, what TMDB finds -> the hit as it is listed, and the title of the asked kind with the same number
        ("movie", {"movie_results": [], "tv_results": [show]}, (1399, "show", "Game of Thrones", 2011, "tt0944947", 121361), (1399, "movie")),
        ("show", {"movie_results": [movie], "tv_results": []}, (27205, "movie", "Inception", 2010, "tt1375666", None), (27205, "show")),
    ]
    for asked_kind, found, hit, same_number in cases:
        number, searched = hit[0], "/search/tv" if asked_kind == "show" else "/search/movie"
        answers = {
            searched: {"results": [{"id": number, "title": "Zzz", "name": "Zzz", "release_date": "1999-01-01", "first_air_date": "1999-01-01"}]},
            "/find/tt0000001": found,
            "/tv/1399/external_ids": {"imdb_id": "tt0944947", "tvdb_id": 121361},
            "/movie/27205/external_ids": {"imdb_id": "tt1375666"},
        }

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            resp.json.return_value = answers.get(url.removeprefix("https://api.themoviedb.org/3"), {})
            return resp

        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Zzz", "year": 1999, "type": asked_kind, "imdb_id": "tt0000001", "tvdb_id": 555})

        assert response.status_code == 200
        listed = response.json()["candidates"]
        assert [(c["tmdb_id"], c["media_type"], c["title"], c["year"], c["imdb_id"], c["tvdb_id"]) for c in listed if c["auto_matched"]] == [hit]
        # The title of the asked kind with the same number is another title, and stays in the list
        assert [(c["tmdb_id"], c["media_type"]) for c in listed if not c["auto_matched"]] == [same_number]


def test_unmatched_tmdb_search_reads_a_titles_other_ids_by_the_clients_rule(client, test_db):
    """Ids TMDB gives in an odd shape are tidied, and empty ones are none: the pinned title then keeps the ids that were sent."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    cases = [  # what TMDB gives as other ids -> the ids of the pinned title, the ids of the searched one
        ({"imdb_id": " tt1375666 ", "tvdb_id": "121361"}, ("tt1375666", 121361), ("tt1375666", 121361)),
        ({"imdb_id": "", "tvdb_id": 0}, ("tt0000001", 555), (None, None)),
    ]
    for other_ids, pinned, searched in cases:
        answers = {
            "/search/movie": {"results": [{"id": 200, "title": "Zzz", "release_date": "1999-01-01"}]},
            "/find/tt0000001": {"movie_results": [{"id": 100, "title": "Zzz", "release_date": "1999-01-01"}], "tv_results": []},
            "/movie/100/external_ids": other_ids,
            "/movie/200/external_ids": other_ids,
        }

        def fake_get(url, params=None, timeout=None):
            resp = MagicMock()
            resp.json.return_value = answers.get(url.removeprefix("https://api.themoviedb.org/3"), {})
            return resp

        with patch("services.tmdb.requests.get", side_effect=fake_get):
            response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Zzz", "year": 1999, "type": "movie", "imdb_id": "tt0000001", "tvdb_id": 555})

        assert response.status_code == 200
        assert {c["tmdb_id"]: (c["imdb_id"], c["tvdb_id"]) for c in response.json()["candidates"]} == {100: pinned, 200: searched}


def test_unmatched_tmdb_search_pins_id_match_and_dedupes(client, test_db):
    """A carried tmdb_id should pin the exact entity first and drop its fuzzy duplicate."""
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    def fake_get(url, params=None, timeout=None):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        if "/search/movie" in url:
            resp.json.return_value = {"results": [
                _tmdb_movie_result(100, "The Batman", 2022, popularity=50.0),
                _tmdb_movie_result(200, "Batman Begins", 2005, popularity=80.0),
            ]}
        elif "/external_ids" in url:
            resp.json.return_value = {"imdb_id": "tt0", "tvdb_id": None}
        elif url.rstrip("/").endswith("/movie/100"):
            resp.json.return_value = _tmdb_movie_result(100, "The Batman", 2022)
        else:
            resp.json.return_value = {}
        return resp

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.post(
            "/api/posterflow/unmatched-tmdb-search",
            json={"title": "The Batman", "year": 2022, "type": "movie", "tmdb_id": 100},
        )

    assert response.status_code == 200
    candidates = response.json()["candidates"]
    # id match pinned first, deduped from the fuzzy results (id 100 not repeated)
    assert candidates[0]["tmdb_id"] == 100
    assert candidates[0]["auto_matched"] is True
    assert candidates[0]["match_reason"] == "id_exact"
    assert [c["tmdb_id"] for c in candidates] == [100, 200]
    assert candidates[1]["auto_matched"] is False


def test_border_replacer_falls_back_to_default_destination(client):
    """An unconfigured destination resolves to the default rather than erroring as unset.

    The only remaining failure is that the path doesn't exist yet, which names the
    default so the user can see where it looked. os.path.exists is pinned so the result
    doesn't depend on whether /config exists wherever the suite runs.
    """
    with patch("api.asset_manager.os.path.exists", return_value=False):
        response = client.post("/api/posterflow/border-replacer/run", json={})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert "Destination directory does not exist" in detail
    assert DEFAULT_POSTER_DESTINATION in detail


def test_border_replacer_falls_back_when_destination_blank(client, test_db):
    """A blank destination means the default too, matching what the UI documents."""
    test_db.add(Setting(key="poster_destination", value=""))
    test_db.commit()

    with patch("api.asset_manager.os.path.exists", return_value=False):
        response = client.post("/api/posterflow/border-replacer/run", json={})

    assert response.status_code == 400
    assert DEFAULT_POSTER_DESTINATION in response.json()["detail"]


def test_border_replacer_rejects_when_destination_path_missing(client, test_db):
    """Border replacer should fail when destination setting path does not exist."""
    missing_path = "/tmp/posterflow-test-path-does-not-exist"
    test_db.add(Setting(key="poster_destination", value=missing_path))
    test_db.commit()

    response = client.post("/api/posterflow/border-replacer/run", json={})
    assert response.status_code == 400
    assert "Destination directory does not exist" in response.json()["detail"]


def test_border_replacer_starts_successfully(client, test_db, monkeypatch, tmp_path):
    """Border replacer should start and create a job when destination exists."""
    test_db.add(Setting(key="poster_destination", value=str(tmp_path)))
    test_db.commit()

    response = client.post(
        "/api/posterflow/border-replacer/run",
        json={"dry_run": True},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert isinstance(data["job_id"], int)

    job = test_db.query(Job).filter(Job.id == data["job_id"]).first()
    assert job is not None
    assert job.job_type == "border_replacer"
    # the waiting job's own record says what it runs and with what
    assert (job.status, job.runner) == ("pending", "modules.border:run_border_replacer_background_job")
    assert json.loads(job.args) == {"args": [job.id, True, "incremental"], "kwargs": {}}


def test_flow_config_round_trip(client):
    """Flow config should save and then load with updated values."""
    payload = {
        "sync_drives": {"enabled": True, "stop_on_error": False},
        "rename_posters": {"enabled": True, "stop_on_error": True},
        "detect_unmatched": {"enabled": False, "stop_on_error": False},
        "border_replacer": {"enabled": True, "stop_on_error": False},
        "asset_upload": {"enabled": False, "stop_on_error": False},
    }

    save_response = client.post("/api/posterflow/flow/config", json=payload)
    assert save_response.status_code == 200
    assert save_response.json()["success"] is True

    get_response = client.get("/api/posterflow/flow/config")
    assert get_response.status_code == 200
    data = get_response.json()
    assert data["border_replacer"]["enabled"] is True
    assert data["detect_unmatched"]["enabled"] is False


def _flow_runs_queued(monkeypatch):
    """The workflow jobs the Run button hands to the queue, as (job id, dry run, config)."""
    queued = []
    monkeypatch.setattr(
        "api.asset_manager.job_queue.submit",
        lambda _run, job_id, _job_id, dry_run, **kwargs: queued.append((job_id, dry_run, kwargs.get("config_override"))),
    )
    return queued


def test_flow_run_rejects_when_already_running(client, test_db, monkeypatch):
    """A second Run is refused while the first one's job is waiting or running."""
    queued = _flow_runs_queued(monkeypatch)

    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 200
    for status in ("pending", "running"):
        test_db.query(Job).filter(Job.id == queued[0][0]).update({"status": status})
        test_db.commit()

        response = client.post("/api/posterflow/flow/run", json={"dry_run": False})
        assert response.status_code == 409
        assert "Workflow is already running" in response.json()["detail"]
    assert len(queued) == 1


@pytest.mark.parametrize("ended", ["completed", "failed", "cancelled"])
def test_flow_run_starts_again_once_its_last_job_has_ended(client, test_db, monkeypatch, ended):
    """Nothing has to release the Run button: its last job's own record says the job is over."""
    queued = _flow_runs_queued(monkeypatch)

    assert client.post("/api/posterflow/flow/run", json={"dry_run": True}).status_code == 200
    test_db.query(Job).filter(Job.id == queued[0][0]).update({"status": ended})
    test_db.commit()

    response = client.post("/api/posterflow/flow/run", json={"dry_run": True})
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert [job_id for job_id, _dry_run, _config in queued] == [queued[0][0], data["job_id"]]
    assert all(dry_run is True for _job_id, dry_run, _config in queued)

    job = test_db.query(Job).filter(Job.id == data["job_id"]).first()
    assert job is not None
    assert job.job_type == "workflow"
    assert job.status == "pending"


def test_flow_run_is_not_held_by_a_workflow_it_did_not_start(client, test_db, monkeypatch):
    """A scheduled workflow that is running does not stop the Run button from queueing its own."""
    queued = _flow_runs_queued(monkeypatch)
    test_db.add(Job(job_type="workflow", status="running", progress=10, message="Running"))
    test_db.commit()

    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 200
    assert len(queued) == 1


def test_flow_run_is_not_held_by_a_later_job_that_got_its_last_jobs_id(client, test_db, monkeypatch):
    """A deleted job's id can be given out again: the Run button's hold goes by the job's start too."""
    queued = _flow_runs_queued(monkeypatch)

    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 200
    job_id = queued[0][0]
    test_db.query(Job).filter(Job.id == job_id).delete()
    test_db.add(Job(id=job_id, job_type="workflow", status="running", message="Scheduled", started_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    test_db.commit()

    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 200
    assert len(queued) == 2


def test_flow_run_forces_release_after_long_lock_age(client, test_db, monkeypatch):
    """A Run whose job has been going for more than 15 minutes no longer holds the button."""
    import api.asset_manager as asset_manager_module

    queued = _flow_runs_queued(monkeypatch)

    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 200
    long_ago = datetime.now(timezone.utc) - timedelta(minutes=16)
    test_db.query(Job).filter(Job.id == queued[0][0]).update({"status": "running", "started_at": long_ago})
    test_db.commit()
    asset_manager_module._flow_job = (queued[0][0], long_ago)

    response = client.post("/api/posterflow/flow/run", json={"dry_run": False})
    assert response.status_code == 200
    data = response.json()
    assert data["success"] is True
    assert isinstance(data["job_id"], int)
    assert len(queued) == 2

    # the newer job holds the button from here on
    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 409


def test_flow_module_delegates_to_module_runners(test_db, monkeypatch):
    """Flow runner should orchestrate by delegating each enabled step to module runner entrypoints."""
    import modules.flow as flow_module

    call_order: list[str] = []
    rename_config: dict = {}

    monkeypatch.setattr("modules.flow.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.flow.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.flow.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "modules.flow._promote_child_progress_to_parent",
        lambda _db, _parent_job, child_job_id, _start, _end, _fallback, runner, *runner_args: runner(child_job_id, *runner_args),
    )

    def _complete_child(child_job_id: int, step_name: str) -> None:
        child = test_db.query(Job).filter(Job.id == child_job_id).first()
        assert child is not None
        child.status = "completed"
        child.progress = 100
        child.message = f"{step_name} completed"
        test_db.commit()

    def _sync_runner(child_job_id: int, skip_discord: bool = False, **kwargs):
        call_order.append("sync_drives")
        _complete_child(child_job_id, "sync")
        return {"success": True}

    def _rename_runner(child_job_id: int, _config_data: dict, skip_discord: bool = False, **kwargs):
        call_order.append("rename_posters")
        rename_config.update(_config_data)
        _complete_child(child_job_id, "rename")

    def _border_runner(child_job_id: int, _dry_run: bool, _mode: str, **kwargs):
        call_order.append("border_replacer")
        _complete_child(child_job_id, "border")

    def _unmatched_runner(child_job_id: int, skip_discord: bool = False, **kwargs):
        call_order.append("detect_unmatched")
        _complete_child(child_job_id, "unmatched")

    monkeypatch.setattr("modules.flow.run_sync_all_job", _sync_runner)
    monkeypatch.setattr("modules.flow.run_rename_background_job", _rename_runner)
    monkeypatch.setattr("modules.flow.run_border_replacer_background_job", _border_runner)
    monkeypatch.setattr("modules.flow.run_unmatched_detection_background_job", _unmatched_runner)

    flow_config = {
        "sync_drives": {"enabled": True, "stop_on_error": True},
        "rename_assets": {"enabled": True, "stop_on_error": True},
        "border_replacer": {"enabled": True, "stop_on_error": True},
        "detect_unmatched": {"enabled": True, "stop_on_error": True},
    }
    test_db.add(Setting(key="poster_flow_config", value=json.dumps(flow_config)))

    workflow_job = Job(
        job_type="workflow",
        status="pending",
        progress=0,
        message="Queued",
    )
    test_db.add(workflow_job)
    test_db.commit()
    test_db.refresh(workflow_job)
    workflow_job_id = workflow_job.id

    flow_module.run_flow_background_job(workflow_job_id, dry_run=False)

    refreshed = test_db.query(Job).filter(Job.id == workflow_job_id).first()
    assert refreshed is not None
    assert refreshed.status == "completed"
    assert call_order == [
        "sync_drives",
        "rename_posters",
        "border_replacer",
        "detect_unmatched",
    ]
    assert rename_config.get("auto_run_border") is False
    assert rename_config.get("skip_border_post_processing") is True


def test_flow_forward_maps_legacy_rename_posters_config(test_db, monkeypatch):
    """A raw poster_flow_config with the legacy rename_posters key still runs the rename step."""
    import modules.flow as flow_module

    call_order: list[str] = []

    monkeypatch.setattr("modules.flow.SessionLocal", lambda: test_db)
    monkeypatch.setattr("modules.flow.add_job_log_handler", lambda *args, **kwargs: 1)
    monkeypatch.setattr("modules.flow.remove_job_log_handler", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "modules.flow._promote_child_progress_to_parent",
        lambda _db, _parent_job, child_job_id, _start, _end, _fallback, runner, *runner_args: runner(child_job_id, *runner_args),
    )

    def _complete(child_job_id: int) -> None:
        child = test_db.query(Job).filter(Job.id == child_job_id).first()
        child.status = "completed"
        child.progress = 100
        test_db.commit()

    def _rename_runner(child_job_id: int, _config_data: dict, skip_discord: bool = False, **kwargs):
        call_order.append("rename_posters")
        _complete(child_job_id)

    monkeypatch.setattr("modules.flow.run_rename_background_job", _rename_runner)

    # Legacy config: rename_posters enabled, NO rename_assets key.
    legacy = {"rename_posters": {"enabled": True, "stop_on_error": True}}
    test_db.add(Setting(key="poster_flow_config", value=json.dumps(legacy)))
    job = Job(job_type="workflow", status="pending", progress=0, message="Queued")
    test_db.add(job)
    test_db.commit()
    test_db.refresh(job)

    flow_module.run_flow_background_job(job.id, dry_run=False)

    # Forward-map made rename_assets enabled → poster rename ran (default include = posters).
    assert "rename_posters" in call_order


def test_flow_config_save_returns_500_when_storage_fails(client, monkeypatch):
    """Flow config save should return 500 when persistence layer raises."""
    import api.asset_manager as asset_manager_module

    def _fail_upsert(*_args, **_kwargs):
        raise RuntimeError("simulated storage failure")

    monkeypatch.setattr(asset_manager_module, "upsert_setting", _fail_upsert)

    payload = {
        "sync_drives": {"enabled": True, "stop_on_error": False},
        "rename_posters": {"enabled": True, "stop_on_error": True},
        "detect_unmatched": {"enabled": True, "stop_on_error": False},
        "border_replacer": {"enabled": False, "stop_on_error": False},
        "asset_upload": {"enabled": False, "stop_on_error": False},
    }

    response = client.post("/api/posterflow/flow/config", json=payload)
    assert response.status_code == 500
    assert "Error saving flow config" in response.json()["detail"]


def test_flow_run_returns_500_and_releases_lock_when_create_job_fails(client, monkeypatch):
    """Flow run should release lock and return 500 when job creation fails."""
    import api.asset_manager as asset_manager_module

    def _fail_create_job(*_args, **_kwargs):
        raise RuntimeError("simulated job creation failure")

    monkeypatch.setattr(asset_manager_module, "create_job", _fail_create_job)

    response = client.post("/api/posterflow/flow/run", json={"dry_run": False})
    assert response.status_code == 500
    assert "Failed to start workflow" in response.json()["detail"]

    assert asset_manager_module._flow_job is None


def test_flow_run_lets_go_of_a_job_the_queue_would_not_take(client, test_db, monkeypatch):
    """A job that never reached the queue does not hold the Run button."""
    import api.asset_manager as asset_manager_module

    def _refuse(*_args, **_kwargs):
        raise RuntimeError("simulated queue failure")

    monkeypatch.setattr("api.asset_manager.job_queue.submit", _refuse)

    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 500
    assert asset_manager_module._flow_job is None
    assert test_db.query(Job).filter(Job.job_type == "workflow", Job.status == "pending").count() == 1

    queued = _flow_runs_queued(monkeypatch)
    assert client.post("/api/posterflow/flow/run", json={"dry_run": False}).status_code == 200
    assert len(queued) == 1


# ---------------------------------------------------------------------------
# Border preview endpoint test
# ---------------------------------------------------------------------------

def test_border_preview_renders_png(client):
    """The preview endpoint renders a PNG (placeholder base when no default/drive poster)."""
    preview = client.get(
        "/api/posterflow/border-replacer/preview",
        params={"style": "solid", "color": "#112233", "border_width": 26},
    )
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"


def test_border_preview_passthrough_returns_original(client):
    """With passthrough=true the preview returns the untouched sample poster (no border)."""
    preview = client.get(
        "/api/posterflow/border-replacer/preview",
        params={"style": "solid", "border_width": 26, "passthrough": "true"},
    )
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"


def _overlay_png_bytes(mode: str, size=(1000, 1500), transparent: bool = True) -> bytes:
    import io as _io
    from PIL import Image

    if mode == "RGBA":
        img = Image.new("RGBA", size, (255, 0, 0, 0 if transparent else 255))
    elif mode == "P":
        img = Image.new("P", size, 0)  # opaque palette, no transparency info
    else:
        img = Image.new(mode, size, (255, 0, 0))
    buf = _io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_upload_overlay_accepts_transparent_png(client):
    resp = client.post(
        "/api/posterflow/border-replacer/overlays/upload",
        files={"file": ("test_frame_rgba.png", _overlay_png_bytes("RGBA"), "image/png")},
    )
    assert resp.status_code == 200
    assert resp.json()["source"] == "user"


def test_upload_overlay_rejects_opaque_palette_png(client):
    # An opaque palette PNG has no real transparency and must be rejected.
    resp = client.post(
        "/api/posterflow/border-replacer/overlays/upload",
        files={"file": ("test_frame_opaque.png", _overlay_png_bytes("P"), "image/png")},
    )
    assert resp.status_code == 400
    assert "transparency" in resp.json()["detail"].lower()


def test_upload_overlay_rejects_wrong_size(client):
    resp = client.post(
        "/api/posterflow/border-replacer/overlays/upload",
        files={"file": ("test_frame_small.png", _overlay_png_bytes("RGBA", size=(500, 500)), "image/png")},
    )
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# Saving the destination
# ---------------------------------------------------------------------------


def _saved_destination(test_db):
    setting = test_db.query(Setting).filter(Setting.key == "poster_destination").first()
    return setting.value if setting else None


def test_save_config_stores_the_destination(client, test_db):
    response = client.post("/api/posterflow/config", json={"destination": "/kometa/config/assets"})

    assert response.status_code == 200
    assert _saved_destination(test_db) == "/kometa/config/assets"


def test_save_config_stores_default_for_blank_destination(client, test_db):
    """Blank means the default. Previously the write was dropped, so a cleared field
    silently kept the old path while reporting success."""
    test_db.add(Setting(key="poster_destination", value="/old/path"))
    test_db.commit()

    response = client.post("/api/posterflow/config", json={"destination": ""})

    assert response.status_code == 200
    assert _saved_destination(test_db) == DEFAULT_POSTER_DESTINATION


def test_save_config_leaves_destination_alone_when_omitted(client, test_db):
    """Saving only other fields must not touch the destination."""
    test_db.add(Setting(key="poster_destination", value="/kometa/config/assets"))
    test_db.commit()

    response = client.post("/api/posterflow/config", json={"action_type": "move"})

    assert response.status_code == 200
    assert _saved_destination(test_db) == "/kometa/config/assets"


def test_save_config_accepts_the_legacy_destination_dir_alias(client, test_db):
    response = client.post("/api/posterflow/config", json={"destination_dir": "/legacy/path"})

    assert response.status_code == 200
    assert _saved_destination(test_db) == "/legacy/path"


def test_border_preview_corner_radius_clips_outer_corners(client):
    """corner_radius makes the preview's own corners transparent by that radius (what a client
    that rounds poster corners shows) and fills the art corners with the band."""
    import io as _io
    from PIL import Image

    preview = client.get(
        "/api/posterflow/border-replacer/preview",
        params={"style": "solid", "color": "#ffffff", "border_width": 26, "corner_radius": 80},
    )
    assert preview.status_code == 200
    with Image.open(_io.BytesIO(preview.content)) as img:
        rgba = img.convert("RGBA")
        assert rgba.getpixel((0, 0))[3] == 0                  # clipped outer corner
        assert rgba.getpixel((500, 0))[3] == 255              # straight edge stays opaque
        assert rgba.getpixel((26, 26))[:3] == (255, 255, 255)  # art corner filled with the band


# ---------------------------------------------------------------------------
# Match report job endpoints
# ---------------------------------------------------------------------------

def test_match_report_start_queues_a_job(client, test_db, monkeypatch):
    """POST returns at once with a job id; the build itself runs through the job queue."""
    from models.job import JOB_TYPE_MATCH_REPORT

    submitted = []
    monkeypatch.setattr("api.asset_manager.job_queue.submit", lambda fn, jid, *a, **k: submitted.append((fn.__name__, jid, a)))

    response = client.post(
        "/api/posterflow/unmatched-match-report",
        json={"media_type": "shows", "title": "Wonder Man", "year": 2026, "tvdb_id": 428629},
    )
    assert response.status_code == 200
    body = response.json()
    job = test_db.query(Job).filter(Job.id == body["job_id"]).first()
    assert job is not None and job.job_type == JOB_TYPE_MATCH_REPORT
    assert "Wonder Man (2026)" in job.message
    assert submitted and submitted[0][0] == "run_match_report_background_job"
    assert submitted[0][1] == job.id
    assert submitted[0][2][1]["tvdb_id"] == 428629


def test_match_report_status_reports_progress_result_and_expiry(client, test_db):
    from models.job import JOB_STATUS_COMPLETED, JOB_STATUS_RUNNING, JOB_TYPE_MATCH_REPORT, create_job, update_job_state
    from services import match_report_store as store

    running = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="Scanning drive 2/44: Solen",
                         status=JOB_STATUS_RUNNING, progress=42)
    body = client.get(f"/api/posterflow/unmatched-match-report/{running.id}").json()
    assert body["status"] == "running" and body["progress"] == 42 and body["result"] is None
    assert body["message"] == "Scanning drive 2/44: Solen"

    done = create_job(test_db, job_type=JOB_TYPE_MATCH_REPORT, message="ready", status=JOB_STATUS_COMPLETED, progress=100)
    # Completed but no report on its record: the payload aged out.
    assert client.get(f"/api/posterflow/unmatched-match-report/{done.id}").json()["status"] == "expired"
    store.store_report(test_db, done, {"report": {}, "report_text": "txt", "filename": "f.txt"})
    update_job_state(test_db, done, completed_at=datetime.now(timezone.utc))
    body = client.get(f"/api/posterflow/unmatched-match-report/{done.id}").json()
    assert body["status"] == "completed" and body["result"]["report_text"] == "txt"
    # An hour on, the same record no longer hands it out.
    update_job_state(test_db, done, completed_at=datetime.now(timezone.utc) - timedelta(seconds=store.REPORT_TTL_SECONDS + 1))
    body = client.get(f"/api/posterflow/unmatched-match-report/{done.id}").json()
    assert body["status"] == "expired" and body["result"] is None


def test_match_report_status_404s_for_other_jobs(client, test_db):
    from models.job import JOB_TYPE_UNMATCHED_ASSETS, create_job

    other = create_job(test_db, job_type=JOB_TYPE_UNMATCHED_ASSETS, message="x")
    assert client.get(f"/api/posterflow/unmatched-match-report/{other.id}").status_code == 404
    assert client.get("/api/posterflow/unmatched-match-report/999999").status_code == 404


def test_unmatched_tmdb_search_asks_for_the_title_then_for_each_hits_other_ids(client, test_db):
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    asked = []

    def fake_get(url, params=None, timeout=None):
        asked.append((url, dict(params or {}), timeout))
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        if "/search/movie" in url:
            resp.json.return_value = {"results": [_tmdb_movie_result(200, "Batman Begins", 2005)]}
        elif "/external_ids" in url:
            resp.json.return_value = {"imdb_id": "tt0372784", "tvdb_id": None}
        else:
            resp.json.return_value = {}
        return resp

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Batman Begins", "year": 2005, "type": "movie"})

    assert response.status_code == 200 and response.json()["candidates"][0]["imdb_id"] == "tt0372784"
    assert asked == [
        ("https://api.themoviedb.org/3/search/movie", {"api_key": "fake_key", "query": "Batman Begins", "include_adult": "false", "year": 2005}, 20),
        ("https://api.themoviedb.org/3/movie/200/external_ids", {"api_key": "fake_key"}, 12),
    ]


def test_unmatched_tmdb_search_shows_a_persons_picture(client, test_db):
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    people = MagicMock()
    people.raise_for_status = MagicMock()
    people.json.return_value = {"results": [{"id": 31, "name": "Tom Hanks", "profile_path": "/th.jpg", "popularity": 50.0}]}

    with patch("services.tmdb.requests.get", return_value=people) as get:
        response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Tom Hanks", "type": "person"})

    assert response.status_code == 200
    assert get.call_args[0] == ("https://api.themoviedb.org/3/search/person",)
    assert response.json()["candidates"][0]["poster_url"] == "https://image.tmdb.org/t/p/w185/th.jpg"


def test_unmatched_tmdb_search_says_why_the_search_failed(client, test_db):
    import requests as real_requests
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()

    def answered(status):
        resp = MagicMock(status_code=status)
        resp.raise_for_status.side_effect = real_requests.HTTPError(f"{status} Error")
        return resp

    cases = [  # what the request to TMDB does -> how the reason told starts
        ({"side_effect": real_requests.ConnectionError("down")}, "TMDB could not be reached."),
        ({"return_value": answered(401)}, "TMDB rejected the API key."),
        ({"return_value": answered(503)}, "The TMDB search failed (status 503)."),
    ]
    for tmdb_does, reason in cases:
        with patch("services.tmdb.requests.get", **tmdb_does), patch("api.asset_manager.log_warning") as warned:
            response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Inception", "year": 2010, "type": "movie"})

        assert response.status_code == 502 and response.json()["detail"].startswith(reason)
        assert warned.call_args[0][1].startswith("TMDB search for 'Inception' (movie) failed: ")


def test_unmatched_tmdb_search_keeps_the_key_out_of_the_error_it_returns_and_logs(client, test_db):
    import requests as real_requests
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    failure = "Max retries exceeded with url: /3/search/movie?api_key=fake_key&query=Inception (Caused by NameResolutionError)"

    with patch("services.tmdb.requests.get", side_effect=real_requests.ConnectionError(failure)), patch("api.asset_manager.log_warning") as warned:
        response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Inception", "year": 2010, "type": "movie"})

    assert response.status_code == 502 and "fake_key" not in response.json()["detail"]
    assert warned.call_args[0][1] == "TMDB search for 'Inception' (movie) failed: " + failure.replace("fake_key", "***")


def test_unmatched_tmdb_search_lists_a_hit_without_what_tmdb_fails_to_give(client, test_db):
    """The search answers, then the other ids and both lookups by a carried id fail: the hit is still listed."""
    import requests as real_requests
    test_db.add(Setting(key="tmdb_api_key", value="fake_key"))
    test_db.commit()
    asked = []

    def fake_get(url, params=None, timeout=None):
        asked.append(url.removeprefix("https://api.themoviedb.org/3"))
        if "/search/movie" not in url:
            raise real_requests.ConnectionError("down")
        resp = MagicMock()
        resp.json.return_value = {"results": [_tmdb_movie_result(200, "Batman Begins", 2005)]}
        return resp

    with patch("services.tmdb.requests.get", side_effect=fake_get):
        response = client.post("/api/posterflow/unmatched-tmdb-search", json={"title": "Batman Begins", "year": 2005, "type": "movie", "tmdb_id": 999, "imdb_id": "tt0372784"})

    assert response.status_code == 200
    assert [(c["tmdb_id"], c["imdb_id"], c["auto_matched"]) for c in response.json()["candidates"]] == [(200, None, False)]
    assert asked == ["/search/movie", "/movie/200/external_ids", "/movie/999", "/find/tt0372784"]
